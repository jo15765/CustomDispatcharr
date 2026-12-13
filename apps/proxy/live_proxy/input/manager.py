"""Stream connection management for TS proxy"""

import threading
import time
import socket
import requests
import subprocess
import gevent
import re
from django.db import connection, close_old_connections
from apps.proxy.config import TSConfig as Config
from apps.channels.models import Channel, Stream
from core.utils import log_system_event
from .buffer import StreamBuffer
from ..utils import detect_stream_type, get_logger, signal_process_tree
from ..redis_keys import RedisKeys
from ..constants import ChannelState, EventType, StreamType, ChannelMetadataField, TS_PACKET_SIZE
from ..config_helper import ConfigHelper
from ..url_utils import get_alternate_streams, get_stream_info_for_switch, get_stream_object
from ..utils import resolve_channel_display_name

logger = get_logger()


def _present(**fields):
    """Drop unset fields so system events do not persist (or display) null values."""
    return {key: value for key, value in fields.items() if value is not None}


def _spool_fault(reason, had_picture):
    """Say whether a backup switch was the provider or the player.

    A switch happens because the server gave up on the current source. If no
    picture was sent, the viewer's spinner is waiting on that source. A picture
    already sent, with no provider failure, means the player or the viewer's
    link stopped taking video we already had.
    """
    reason = reason or "unknown"
    server = {
        "no startup data": "server: the provider sent no data",
        "start buffer still empty": "server: bytes arrived but no picture was ready",
        "no picture": "server: no keyframe was sent to the viewer",
        "buffering_timeout": "server: the provider fell behind playback",
        "max_retries_exceeded": "server: the provider connection failed",
        "health_monitor": "server: the upstream was unhealthy",
        "manual": "server: the switch was requested manually",
    }
    if reason in server:
        return "server", server[reason]
    if had_picture:
        return (
            "client",
            "client: a picture was already sent, so the spinner is the player or the viewer's link",
        )
    return "server", "server: no picture had been sent before the backup switch"


def _vpn_note(side):
    """Say whether a VPN on this viewer's player is worth testing."""
    if side == "client":
        return (
            "VPN on this viewer's connection is worth a test. "
            "The server had a picture and the player stopped reading it."
        )
    return (
        "A VPN on this viewer's player will not change this. "
        "The provider did not deliver a picture."
    )


def _redis_text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if value is None:
        return ""
    return str(value)


class StreamManager:
    """Manages a connection to a TS stream without using raw sockets"""

    _NO_BUFFERING_TIMEOUT_ERROR = object()
    _VLC_DB_FLUSH_DELAY = 1.5

    def __init__(
        self,
        channel_id,
        url,
        buffer,
        user_agent=None,
        transcode=False,
        stream_id=None,
        worker_id=None,
        channel_name=None,
    ):
        self.channel_id = channel_id
        redis_client = getattr(buffer, "redis_client", None)
        self.channel_name = resolve_channel_display_name(
            channel_id, channel_name=channel_name, redis_client=redis_client
        )
        self.url = url
        self.buffer = buffer
        self.running = True
        self.connected = False
        self.retry_count = 0
        self.max_retries = ConfigHelper.max_retries()
        self._retry_window_seconds = ConfigHelper.retry_window_seconds()
        self._last_failure_time = None
        self._stable_connection_threshold = ConfigHelper.stable_connection_threshold()
        self.current_response = None
        self.current_session = None
        self.url_switching = False
        self.url_switch_start_time = 0
        self.url_switch_timeout = ConfigHelper.url_switch_timeout()
        self.buffering = False
        self.buffering_timeout = ConfigHelper.buffering_timeout()
        self.buffering_speed = ConfigHelper.buffering_speed()
        self.buffering_start_time = None
        self._buffering_failover_retry_at = 0
        self._stable_noted_connection_start = None
        self.buffering_timeout_error_stream_id = self._NO_BUFFERING_TIMEOUT_ERROR
        self.worker_id = worker_id

        self.socket = None
        self.transcode = transcode
        self.transcode_process = None

        self.user_agent = user_agent or Config.DEFAULT_USER_AGENT

        self.last_data_time = time.time()
        self._connection_awaiting_data = True
        self._startup_failover_exhausted = False
        self.healthy = True
        self.health_check_interval = ConfigHelper.get('HEALTH_CHECK_INTERVAL', 5)
        self.chunk_size = ConfigHelper.chunk_size()

        self.needs_reconnect = False
        self.needs_stream_switch = False
        self.last_health_action_time = 0

        self._buffer_check_timers = []
        self.stopping = False
        self.stop_requested = False

        self.current_stream_id = stream_id
        self.tried_stream_ids = set()

        self._failover_rotation_passes = 0
        self._rotation_cooldown_until = None
        self._had_successful_connection = False

        if stream_id:
            self.tried_stream_ids.add(stream_id)
            logger.info(f"Initialized stream manager for channel {buffer.channel_id} with stream ID {stream_id}")
        else:
            if hasattr(buffer, 'redis_client') and buffer.redis_client:
                try:
                    metadata_key = RedisKeys.channel_metadata(channel_id)

                    metadata = buffer.redis_client.hgetall(metadata_key)
                    if metadata:
                        logger.debug(f"Redis metadata for channel {channel_id}: {metadata}")

                    stream_id_bytes = buffer.redis_client.hget(metadata_key, "stream_id")
                    if stream_id_bytes:
                        self.current_stream_id = int(stream_id_bytes)
                        self.tried_stream_ids.add(self.current_stream_id)
                        logger.info(f"Loaded stream ID {self.current_stream_id} from Redis for channel {buffer.channel_id}")
                    else:
                        logger.warning(f"No stream_id found in Redis for channel {channel_id}. "
                                     f"Stream switching will rely on URL comparison to avoid selecting the same stream.")
                except Exception as e:
                    logger.warning(f"Error loading stream ID from Redis: {e}")
            else:
                logger.warning(f"Unable to get stream ID for channel {channel_id}. "
                             f"Stream switching will rely on URL comparison to avoid selecting the same stream.")

        logger.info(f"Initialized stream manager for channel {buffer.channel_id}")

        self.transcode_process_active = False

        self.stream_command = None
        self.parser_type = None

        self.bytes_processed = 0
        self.last_bytes_update = time.time()

        self._ownership_cache_valid_until = 0.0
        self._ownership_cached = True
        self._OWNERSHIP_CHECK_INTERVAL = 1.0
        self.bytes_update_interval = 5

        self.stderr_reader_thread = None
        self.ffmpeg_input_phase = True
        self._probe_db_stats = {}
        self._probe_stats_flushed = False
        self._probe_stream_id = None
        self._vlc_audio_lang_pending = False
        self._probe_generation = 0
        self._vlc_db_flush_timer = None

        self.http_reader = None

        self._smoothed_output_bitrate = None
        self._last_bitrate_db_save_time = 0
        self._bitrate_db_save_interval = 30
        self._bitrate_warmup_samples = 10

    def _create_session(self):
        """Create and configure requests session with optimal settings"""
        session = requests.Session()

        session.headers.update({
            'User-Agent': self.user_agent,
            'Connection': 'keep-alive'
        })

        adapter = requests.adapters.HTTPAdapter(
            pool_connections=1,
            pool_maxsize=1,
            max_retries=3,
            pool_block=False
        )

        session.mount('http://', adapter)
        session.mount('https://', adapter)

        return session

    def _record_connection_failure(self):
        """Record a failure; reset the counter if the last one was long ago."""
        now = time.time()
        if (
            self._last_failure_time is not None
            and (now - self._last_failure_time) > self._retry_window_seconds
        ):
            self.retry_count = 0
        self._last_failure_time = now
        self.retry_count += 1
        return self.retry_count

    def _clear_connection_failure_history(self):
        self.retry_count = 0
        self._last_failure_time = None

    def _note_stable_connection(self):
        """Reset stream-switch bookkeeping after sustained successful playback."""
        if self.current_stream_id:
            self.tried_stream_ids = {self.current_stream_id}
        else:
            self.tried_stream_ids.clear()
        self._failover_rotation_passes = 0
        self._rotation_cooldown_until = None

    def _note_stable_before_buffering(self):
        """Reset failover rotation if this connection was stable before buffering.

        Same rule as the run loop's post-close path, measured to buffering
        onset. Once per connection so later retries keep their throttle.
        Returns True if the rotation state was reset.
        """
        buffering_start = self.buffering_start_time
        if buffering_start is None:
            return False

        connection_start = getattr(self, 'connection_start_time', 0)
        if not connection_start:
            return False
        if getattr(self, '_stable_noted_connection_start', None) == connection_start:
            return False

        healthy_for = buffering_start - connection_start
        if healthy_for < self._stable_connection_threshold:
            return False

        self._stable_noted_connection_start = connection_start
        logger.info(
            f"Stream was stable for {healthy_for:.1f} seconds before buffering, "
            f"resetting switch rotation state for channel: {self.channel_id}"
        )
        self._note_stable_connection()
        return True

    def _sleep_interruptible(self, seconds):
        """Sleep in short slices so stop/shutdown can abort a cooldown wait."""
        deadline = time.time() + seconds
        while time.time() < deadline:
            if not self.running or self.stop_requested:
                return False
            gevent.sleep(min(0.5, max(0.0, deadline - time.time())))
        return self.running and not self.stop_requested

    def _rotation_cooldown_remaining(self):
        """Seconds left on an armed rotation cooldown, or None if none is pending."""
        cooldown_until = getattr(self, '_rotation_cooldown_until', None)
        if cooldown_until is None:
            return None
        return max(0.0, cooldown_until - time.time())

    def _viewers_watching(self):
        """Accounts currently connected to this channel, for the spool log."""
        redis = getattr(getattr(self, "buffer", None), "redis_client", None)
        if redis is None:
            return []
        try:
            client_ids = redis.smembers(RedisKeys.clients(self.channel_id)) or []
        except Exception:
            return []
        people = []
        for client_id in list(client_ids)[:12]:
            try:
                data = redis.hgetall(RedisKeys.client_metadata(self.channel_id, client_id)) or {}
            except Exception:
                continue
            fields = {_redis_text(key): _redis_text(value) for key, value in data.items()}
            user_id = fields.get("user_id") or ""
            username = None
            if user_id.isdigit() and user_id != "0":
                try:
                    from django.contrib.auth import get_user_model
                    username = (
                        get_user_model()
                        .objects.filter(pk=int(user_id))
                        .values_list("username", flat=True)
                        .first()
                    )
                except Exception:
                    username = None
            people.append({
                "username": username,
                "client_ip": fields.get("ip_address") or None,
                "user_agent": (fields.get("user_agent") or "")[:120] or None,
            })
        return [person for person in people if person["username"] or person["client_ip"]]

    def _spool_people(self):
        """The viewer who hit the spinner, or everyone still connected."""
        viewer = getattr(self, "_switch_viewer", None)
        self._switch_viewer = None
        if isinstance(viewer, dict) and (viewer.get("username") or viewer.get("client_ip")):
            return [viewer]
        return self._viewers_watching()

    def _try_next_stream_with_cooldown(self, reason=None):
        """Try next stream; if a wrap cooldown was armed, wait here then retry once.

        Only call from the stream manager run loop. Do not call from the stderr
        reader / buffering-timeout path, which must stay non-blocking.
        """
        if self._try_next_stream(reason=reason):
            return True

        remaining = self._rotation_cooldown_remaining()
        if remaining is None:
            return False

        stream_before = self.current_stream_id
        if remaining > 0:
            logger.warning(
                f"Waiting {remaining:.1f}s before wrapping failover for channel "
                f"{self.channel_id}"
            )
            if not self._sleep_interruptible(remaining):
                return False

        if self.current_stream_id != stream_before:
            return True

        return self._try_next_stream(reason=reason)

    def _wait_for_existing_processes_to_close(self, timeout=5.0):
        """Wait for existing processes/connections to fully close before establishing new ones"""
        start_time = time.time()

        while time.time() - start_time < timeout:
            if self.transcode_process and self.transcode_process.poll() is None:
                logger.debug(f"Waiting for existing transcode process to terminate for channel {self.channel_id}")
                gevent.sleep(0.1)
                continue

            if self.current_response or self.current_session:
                logger.debug(f"Waiting for existing HTTP connections to close for channel {self.channel_id}")
                gevent.sleep(0.1)
                continue

            if self.socket:
                logger.debug(f"Waiting for existing socket to close for channel {self.channel_id}")
                gevent.sleep(0.1)
                continue

            logger.debug(f"All existing processes closed for channel {self.channel_id}")
            return True

        logger.warning(f"Timeout waiting for existing processes to close for channel {self.channel_id} after {timeout}s")
        return False

    def _invalidate_ownership_cache(self):
        self._ownership_cache_valid_until = 0.0

    @staticmethod
    def _decode_redis_value(value):
        if value is None:
            return None
        if isinstance(value, bytes):
            return value.decode()
        return value

    def _disconnect_shutdown_ready(self, disconnect_value):
        """True when last-client disconnect has passed the configured shutdown delay."""
        if not disconnect_value:
            return False

        shutdown_delay = ConfigHelper.channel_shutdown_delay()
        if shutdown_delay <= 0:
            return True

        disconnect_value = self._decode_redis_value(disconnect_value)
        try:
            disconnect_time = float(disconnect_value)
        except (ValueError, TypeError):
            return False
        return (time.time() - disconnect_time) >= shutdown_delay

    def _evaluate_ownership_from_redis(self, redis_client):
        """Single pipelined Redis round-trip for the full ownership audit."""
        stop_key = RedisKeys.channel_stopping(self.channel_id)
        metadata_key = RedisKeys.channel_metadata(self.channel_id)
        clients_key = RedisKeys.clients(self.channel_id)
        owner_key = RedisKeys.channel_owner(self.channel_id)
        disconnect_key = RedisKeys.last_client_disconnect(self.channel_id)

        pipe = redis_client.pipeline(transaction=False)
        pipe.exists(stop_key)
        pipe.exists(metadata_key)
        pipe.scard(clients_key)
        pipe.get(owner_key)
        pipe.get(disconnect_key)
        pipe.hget(metadata_key, ChannelMetadataField.STATE)
        (
            stop_exists,
            metadata_exists,
            client_count,
            current_owner,
            disconnect_value,
            state_raw,
        ) = pipe.execute()

        if stop_exists:
            return False

        if not metadata_exists:
            logger.warning(
                f"Channel {self.channel_id} metadata removed from Redis - stopping upstream"
            )
            return False

        client_count = client_count or 0
        state = self._decode_redis_value(state_raw)
        current_owner = self._decode_redis_value(current_owner)

        if current_owner and current_owner != self.worker_id:
            logger.warning(
                f"Channel {self.channel_id} is owned by worker {current_owner}, "
                f"not this worker {self.worker_id} - stopping upstream"
            )
            return False

        if not current_owner:
            if client_count == 0 and state not in ChannelState.PRE_ACTIVE:
                logger.warning(
                    f"Channel {self.channel_id} has no owner and no clients - stopping upstream"
                )
                return False
            return True

        if (
            client_count == 0
            and state not in ChannelState.STARTUP
            and self._disconnect_shutdown_ready(disconnect_value)
        ):
            from ..warm_channels import channel_stays_open

            if channel_stays_open(self.channel_id) and state in (
                ChannelState.ACTIVE,
                ChannelState.BUFFERING,
            ):
                return True
            logger.info(
                f"Channel {self.channel_id} disconnect shutdown ready - stopping upstream"
            )
            return False

        return True

    def _still_owner(self, *, force=False):
        """Return True while this worker should keep the upstream connection open."""
        if self.stopping or self.stop_requested:
            return False

        if not self.worker_id:
            return True

        redis_client = getattr(self.buffer, 'redis_client', None)
        if not redis_client:
            return True

        now = time.time()
        if not force and now < self._ownership_cache_valid_until:
            return self._ownership_cached

        try:
            result = self._evaluate_ownership_from_redis(redis_client)
            self._ownership_cached = result
            self._ownership_cache_valid_until = now + self._OWNERSHIP_CHECK_INTERVAL
            return result
        except Exception as e:
            logger.debug(f"Ownership check failed for channel {self.channel_id}: {e}")
            return True

    def _upstream_may_continue(self):
        """
        Per-chunk gate for the hot read path.

        Local stop flags are checked every chunk. The coordinated-teardown Redis
        flag is checked every chunk (one EXISTS). The full ownership audit is
        pipelined and cached for ~1s — enough for loop boundaries while avoiding
        6+ Redis round-trips per chunk during steady streaming.
        """
        if self.stopping or self.stop_requested or not self.running:
            return False
        if self.buffer is not None and self.buffer.stopping:
            return False

        redis_client = getattr(self.buffer, 'redis_client', None)
        if redis_client and self.worker_id:
            try:
                if redis_client.exists(RedisKeys.channel_stopping(self.channel_id)):
                    self._ownership_cached = False
                    self._ownership_cache_valid_until = 0.0
                    return False
            except Exception as e:
                logger.debug(
                    f"Channel stopping check failed for {self.channel_id}: {e}"
                )

        return self._still_owner()

    def _ensure_owner_or_stop(self):
        if self._still_owner(force=True):
            return True

        logger.warning(
            f"Stream manager for channel {self.channel_id} failed its ownership check "
            f"(worker {self.worker_id}) - stopping upstream"
        )
        self.stop()
        return False

    def run(self):
        """Main execution loop using HTTP streaming with improved connection handling and stream switching"""
        self.stop_requested = False
        stream_switch_attempts = 0
        max_stream_switches = ConfigHelper.max_stream_switches()

        try:


            health_thread = threading.Thread(target=self._monitor_health, daemon=True)
            health_thread.start()

            logger.info(f"Starting stream for URL: {self.url} for channel {self.channel_id}")

            while self.running and stream_switch_attempts <= max_stream_switches:
                close_old_connections()
                if not self._ensure_owner_or_stop():
                    break
                if self.url_switching and time.time() - self.url_switch_start_time > self.url_switch_timeout:
                    logger.warning(f"URL switching state appears stuck for channel {self.channel_id} "
                                 f"({time.time() - self.url_switch_start_time:.1f}s > {self.url_switch_timeout}s timeout). "
                                 f"Resetting switching state.")
                    self._reset_url_switching_state()

                if hasattr(self, 'needs_reconnect') and self.needs_reconnect and not self.url_switching:
                    logger.info(f"Health monitor requested reconnect for channel {self.channel_id}")
                    self.needs_reconnect = False

                    if self._attempt_reconnect():
                        logger.info(f"Health-requested reconnect successful for channel {self.channel_id}")
                        self._clear_connection_failure_history()
                        continue
                    else:
                        logger.warning(f"Health-requested reconnect failed, will try stream switch for channel {self.channel_id}")
                        self._switch_reason = "health_monitor"
                        self._switch_had_picture = False
                        self._switch_viewer = None
                        self.needs_stream_switch = True

                if hasattr(self, 'needs_stream_switch') and self.needs_stream_switch and not self.url_switching:
                    switch_reason = getattr(self, "_switch_reason", None) or "health_monitor"
                    self._switch_reason = None
                    logger.info(
                        f"Stream switch requested for channel {self.channel_id} ({switch_reason})"
                    )
                    self.needs_stream_switch = False

                    if self._try_next_stream_with_cooldown(reason=switch_reason):
                        logger.info(f"Health-requested stream switch successful for channel {self.channel_id}")
                        stream_switch_attempts += 1
                        self._clear_connection_failure_history()
                        continue
                    else:
                        logger.error(f"Health-requested stream switch failed for channel {self.channel_id}")
                        self._clear_connection_failure_history()
                        self._startup_failover_exhausted = True

                self.stream_type = detect_stream_type(self.url)
                if self.transcode == False and self.stream_type in (StreamType.HLS, StreamType.RTSP, StreamType.UDP):
                    stream_type_name = "HLS" if self.stream_type == StreamType.HLS else ("RTSP/RTP" if self.stream_type == StreamType.RTSP else "UDP")
                    logger.info(f"Detected {stream_type_name} stream: {self.url} for channel {self.channel_id}")
                    logger.info(f"{stream_type_name} streams require FFmpeg for channel {self.channel_id}")
                    self.transcode = True
                    self.force_ffmpeg = True
                url_failed = False
                if self.url_switching:
                    logger.debug(f"Skipping connection attempt during URL switch for channel {self.channel_id}")
                    gevent.sleep(0.1)
                    continue
                while (
                    self.running
                    and self.retry_count < self.max_retries
                    and not url_failed
                    and not self.needs_stream_switch
                ):
                    if not self._ensure_owner_or_stop():
                        break

                    attempt = self.retry_count + 1
                    logger.info(
                        f"Connection attempt {attempt}/{self.max_retries} "
                        f"for URL: {self.url} for channel {self.channel_id}"
                    )

                    connection_result = False
                    try:
                        if self.transcode:
                            connection_result = self._establish_transcode_connection()
                        else:
                            connection_result = self._establish_http_connection()

                        if connection_result:
                            connection_start_time = time.time()
                            self._had_successful_connection = True

                            if self.retry_count > 0:
                                try:
                                    log_system_event(
                                        'channel_reconnect',
                                        channel_id=self.channel_id,
                                        channel_name=self.channel_name,
                                        attempt=attempt,
                                        max_attempts=self.max_retries,
                                        **_present(stream_id=self.current_stream_id),
                                    )
                                except Exception as e:
                                    logger.error(f"Could not log reconnection event: {e}")

                            self._process_stream_data()

                            connection_duration = time.time() - connection_start_time
                            stable_threshold = self._stable_connection_threshold

                            if self.needs_stream_switch:
                                logger.info(f"Stream needs to switch after {connection_duration:.1f} seconds for channel: {self.channel_id}")
                                break
                            if connection_duration >= stable_threshold:
                                logger.info(
                                    f"Stream was stable for {connection_duration:.1f} seconds, "
                                    f"resetting switch rotation state for channel: {self.channel_id}"
                                )
                                self._note_stable_connection()
                                stream_switch_attempts = 0

                        if self.stop_requested or not self.running:
                            return

                        if self.needs_reconnect:
                            self.needs_reconnect = False
                            logger.info(
                                f"Health monitor requested reconnect for channel: {self.channel_id}"
                            )
                            self._close_socket()

                        self.connected = False
                        failures = self._record_connection_failure()

                        if failures >= self.max_retries:
                            url_failed = True
                            logger.warning(
                                f"Maximum retry attempts ({self.max_retries}) reached for URL: {self.url} "
                                f"for channel: {self.channel_id}"
                            )

                            try:
                                log_system_event(
                                    'channel_error',
                                    channel_id=self.channel_id,
                                    channel_name=self.channel_name,
                                    error_type='connection_failed',
                                    attempts=self.max_retries,
                                    **_present(
                                        stream_id=self.current_stream_id,
                                        url=self.url[:100] if self.url else None,
                                    ),
                                )
                            except Exception as e:
                                logger.error(f"Could not log connection error event: {e}")
                        else:
                            timeout = min(.25 * failures, 3)
                            logger.info(
                                f"Reconnecting in {timeout} seconds... "
                                f"(attempt {failures}/{self.max_retries}) "
                                f"for channel: {self.channel_id}"
                            )
                            gevent.sleep(timeout)

                    except Exception as e:
                        logger.error(f"Connection error on channel: {self.channel_id}: {e}", exc_info=True)
                        self.connected = False
                        failures = self._record_connection_failure()

                        if failures >= self.max_retries:
                            url_failed = True

                            try:
                                log_system_event(
                                    'channel_error',
                                    channel_id=self.channel_id,
                                    channel_name=self.channel_name,
                                    error_type='connection_exception',
                                    attempts=self.max_retries,
                                    **_present(
                                        stream_id=self.current_stream_id,
                                        error_message=str(e)[:200] or None,
                                        url=self.url[:100] if self.url else None,
                                    ),
                                )
                            except Exception as log_error:
                                logger.error(f"Could not log connection error event: {log_error}")
                        else:
                            timeout = min(.25 * failures, 3)
                            logger.info(
                                f"Reconnecting in {timeout} seconds after error... "
                                f"(attempt {failures}/{self.max_retries}) "
                                f"for channel: {self.channel_id}"
                            )
                            gevent.sleep(timeout)

                if url_failed and self.running:
                    logger.info(f"URL {self.url} failed after {self.retry_count} attempts, trying next stream for channel: {self.channel_id}")

                    switch_result = self._try_next_stream_with_cooldown(reason='max_retries_exceeded')
                    if switch_result:
                        stream_switch_attempts += 1
                        logger.info(f"Successfully switched to new URL: {self.url} (switch attempt {stream_switch_attempts}/{max_stream_switches}) for channel: {self.channel_id}")
                        self._clear_connection_failure_history()
                    else:
                        logger.error(f"Failed to find alternative streams after {stream_switch_attempts} attempts for channel: {self.channel_id}")
                        break
                elif not self.running:
                    break

        except Exception as e:
            logger.error(f"Stream error: {e}", exc_info=True)
        finally:
            try:
                from ..server import ProxyServer
                ProxyServer.get_instance()._live_stream_managers.pop(self.channel_id, None)
            except Exception:
                pass

            self.connected = False

            for timer in list(self._buffer_check_timers):
                try:
                    if timer and timer.is_alive():
                        timer.cancel()
                except Exception:
                    pass

            self._buffer_check_timers.clear()

            if self.transcode_process_active:
                logger.info(f"Ensuring transcode process is terminated in finally block for channel: {self.channel_id}")
                self._close_socket()

            self._close_all_connections()

            if not self.stop_requested and getattr(self.buffer, 'redis_client', None):
                try:
                    metadata_key = RedisKeys.channel_metadata(self.channel_id)
                    owner_key = RedisKeys.channel_owner(self.channel_id)
                    current_owner = self._decode_redis_value(
                        self.buffer.redis_client.get(owner_key)
                    )

                    is_owner = (
                        current_owner
                        and self.worker_id
                        and current_owner == self.worker_id
                    )
                    no_owner = current_owner is None

                    should_update = is_owner
                    if not should_update and no_owner:
                        current_state = self._decode_redis_value(
                            self.buffer.redis_client.hget(
                                metadata_key, ChannelMetadataField.STATE
                            )
                        )
                        should_update = current_state in ChannelState.PRE_ACTIVE
                        if not should_update and current_state:
                            logger.info(
                                f"Channel {self.channel_id} has no owner but "
                                f"state is {current_state} — skipping ERROR update"
                            )

                    if should_update:
                        if self.tried_stream_ids and len(self.tried_stream_ids) > 0:
                            error_message = f"All {len(self.tried_stream_ids)} stream options failed"
                        else:
                            error_message = f"Connection failed after {self.max_retries} attempts"

                        update_data = {
                            ChannelMetadataField.STATE: ChannelState.ERROR,
                            ChannelMetadataField.STATE_CHANGED_AT: str(time.time()),
                            ChannelMetadataField.ERROR_MESSAGE: error_message,
                            ChannelMetadataField.ERROR_TIME: str(time.time())
                        }
                        self.buffer.redis_client.hset(metadata_key, mapping=update_data)
                        logger.info(
                            f"Updated channel {self.channel_id} state to ERROR "
                            f"in Redis after stream failure "
                            f"(owner={'self' if is_owner else 'expired'})"
                        )

                        stop_key = RedisKeys.channel_stopping(self.channel_id)
                        self.buffer.redis_client.setex(stop_key, 60, "true")
                except Exception as e:
                    logger.error(f"Failed to update channel state in Redis: {e} for channel {self.channel_id}", exc_info=True)

            try:
                connection.close()
            except Exception:
                pass

            logger.info(f"Stream manager stopped for channel {self.channel_id}")

    def _establish_transcode_connection(self):
        """Establish a connection using transcoding"""
        try:
            logger.debug(f"Building transcode command for channel {self.channel_id}")

            if self.transcode_process and self.transcode_process.poll() is None:
                logger.info(f"Existing transcode process found for channel {self.channel_id}, closing before establishing new connection")
                self._close_socket()

                if not self._wait_for_existing_processes_to_close():
                    logger.error(f"Failed to close existing transcode process for channel {self.channel_id}")
                    return False

            if self.current_response or self.current_session:
                logger.debug(f"Closing existing HTTP connections before establishing transcode connection for channel {self.channel_id}")
                self._close_connection()

            try:
                channel = get_stream_object(self.channel_id)

                if hasattr(self, 'force_ffmpeg') and self.force_ffmpeg:
                    from core.models import FFMPEG_PROFILE_NAME, StreamProfile
                    try:
                        stream_profile = StreamProfile.get_locked(FFMPEG_PROFILE_NAME)
                        logger.info("Using FFmpeg stream profile for unsupported proxy content (HLS/RTSP/UDP)")
                    except StreamProfile.DoesNotExist:
                        stream_profile = channel.get_stream_profile()
                        logger.warning(f"FFmpeg profile not found, using channel default profile for channel: {self.channel_id}")
                else:
                    stream_profile = channel.get_stream_profile()

                if isinstance(channel, Channel):
                    profile_channel_name = channel.get_effective_name()
                    profile_tvg_id = channel.get_effective_tvg_id()
                else:
                    profile_channel_name = channel.name
                    profile_tvg_id = channel.tvg_id
                self.transcode_cmd = stream_profile.build_command(
                    self.url,
                    self.user_agent,
                    channel.id,
                    channel_name=profile_channel_name,
                    tvg_id=profile_tvg_id,
                )

                self.stream_command = stream_profile.command
                command_to_parser = {
                    'ffmpeg': 'ffmpeg',
                    'cvlc': 'vlc',
                    'vlc': 'vlc',
                    'streamlink': 'streamlink'
                }
                self.parser_type = command_to_parser.get(self.stream_command.lower())
                if self.parser_type:
                    logger.debug(f"Using {self.parser_type} parser for log parsing (command: {self.stream_command})")
                else:
                    logger.debug(f"Unknown stream command '{self.stream_command}', will use auto-detection for log parsing")

                if hasattr(self, 'stream_type') and self.stream_type == StreamType.UDP:
                    self.transcode_cmd = [arg for arg in self.transcode_cmd if self.user_agent not in arg and 'user-agent' not in arg.lower() and 'user_agent' not in arg.lower()]
                    logger.debug(f"Removed user_agent parameters from UDP stream command for channel: {self.channel_id}")
            finally:
                close_old_connections()

            logger.debug(f"Starting transcode process: {self.transcode_cmd} for channel: {self.channel_id}")

            import os as _os
            import shutil as _shutil
            import signal as _signal
            import time as _time

            relay_read, relay_write = _os.pipe()
            stderr_read, stderr_write = _os.pipe()
            _os.set_blocking(relay_read, False)
            _os.set_blocking(stderr_read, False)
            self.socket = _os.fdopen(relay_read, 'rb', buffering=0)
            _stderr_read_transferred = False
            try:
                _t0 = _time.monotonic()

                _executable = _shutil.which(self.transcode_cmd[0]) or self.transcode_cmd[0]
                _pid = _os.posix_spawn(
                    _executable,
                    self.transcode_cmd,
                    _os.environ,
                    file_actions=[
                        (_os.POSIX_SPAWN_OPEN, 0, '/dev/null', _os.O_RDONLY, 0),
                        (_os.POSIX_SPAWN_DUP2, relay_write, 1),
                        (_os.POSIX_SPAWN_DUP2, stderr_write, 2),
                        (_os.POSIX_SPAWN_CLOSE, relay_write),
                        (_os.POSIX_SPAWN_CLOSE, stderr_write),
                    ],
                    setsid=True,
                )
                logger.debug(
                    f"posix_spawn completed in {_time.monotonic() - _t0:.3f}s "
                    f"pid={_pid} for channel {self.channel_id}"
                )

                _stderr_file = _os.fdopen(stderr_read, 'rb', buffering=0)
                _stderr_read_transferred = True

                class _SpawnedProcess:
                    """Minimal Popen-compatible wrapper for a posix_spawn'd process."""
                    stdin = None
                    stdout = None

                    def __init__(self):
                        self.pid = _pid
                        self.returncode = None
                        self.stderr = _stderr_file

                    def _reap(self, status):
                        if _os.WIFEXITED(status):
                            self.returncode = _os.WEXITSTATUS(status)
                        elif _os.WIFSIGNALED(status):
                            self.returncode = -_os.WTERMSIG(status)
                        else:
                            self.returncode = -1

                    def poll(self):
                        if self.returncode is not None:
                            return self.returncode
                        try:
                            rpid, status = _os.waitpid(self.pid, _os.WNOHANG)
                            if rpid:
                                self._reap(status)
                        except ChildProcessError:
                            self.returncode = -1
                        return self.returncode

                    def wait(self, timeout=None):
                        if self.returncode is not None:
                            return self.returncode
                        import gevent as _gevent
                        deadline = _time.monotonic() + timeout if timeout is not None else None
                        while True:
                            try:
                                rpid, status = _os.waitpid(self.pid, _os.WNOHANG)
                            except ChildProcessError:
                                self.returncode = -1
                                return self.returncode
                            if rpid:
                                self._reap(status)
                                return self.returncode
                            if deadline is not None and _time.monotonic() >= deadline:
                                raise subprocess.TimeoutExpired(self.pid, timeout)
                            _gevent.sleep(0.01)

                    def kill(self):
                        signal_process_tree(self.pid, _signal.SIGKILL)

                    def terminate(self):
                        signal_process_tree(self.pid, _signal.SIGTERM)

                self.transcode_process = _SpawnedProcess()
            except Exception:
                if not _stderr_read_transferred:
                    _os.close(stderr_read)
                raise
            finally:
                _os.close(relay_write)
                _os.close(stderr_write)

            self._begin_probe()
            self._start_stderr_reader()

            self.transcode_process_active = True

            self._arm_startup_no_data_clock()
            self.connected = True

            self.connection_start_time = time.time()

            self._set_waiting_for_clients()

            return True
        except Exception as e:
            logger.error(f"Error establishing transcode connection for channel: {self.channel_id}: {e}", exc_info=True)
            self._close_socket()
            return False

    def _start_stderr_reader(self):
        """Start a thread to read stderr from the transcode process"""
        if self.transcode_process and self.transcode_process.stderr:
            self.stderr_reader_thread = threading.Thread(
                target=self._read_stderr,
                daemon=True
            )
            self.stderr_reader_thread.start()
            logger.debug(f"Started stderr reader thread for channel {self.channel_id}")

    def _read_stderr(self):
        """Read and log ffmpeg stderr output with real-time stats parsing"""
        import os as _os
        import select as _select
        import gevent

        try:
            stderr = self.transcode_process.stderr
            if not stderr:
                return
            stderr_fd = stderr.fileno()
            buf = b""

            while self.running and self.transcode_process and self.transcode_process.stderr:
                try:
                    ready, _, _ = _select.select([stderr_fd], [], [], 1.0)
                    if not ready:
                        if not self.running or not self.transcode_process:
                            break
                        continue

                    if stderr.closed:
                        break

                    try:
                        chunk = _os.read(stderr_fd, 4096)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        break

                    gevent.sleep(0)

                    buf += chunk

                    while True:
                        cr = buf.find(b'\r')
                        nl = buf.find(b'\n')
                        if cr == -1 and nl == -1:
                            if len(buf) > 1024 and b"frame=" not in buf:
                                line_text = buf.decode('utf-8', errors='ignore').strip()
                                if line_text:
                                    self._log_stderr_content(line_text)
                                buf = b""
                            break
                        if cr != -1 and (nl == -1 or cr < nl):
                            line, buf = buf[:cr], buf[cr + 1:]
                        else:
                            line, buf = buf[:nl], buf[nl + 1:]
                        line_text = line.decode('utf-8', errors='ignore').strip()
                        if not line_text:
                            continue
                        if "frame=" in line_text:
                            self._parse_ffmpeg_stats(line_text)
                        self._log_stderr_content(line_text)

                except Exception as e:
                    logger.error(f"Error reading stderr for channel {self.channel_id}: {e}")
                    break

            if buf.strip():
                try:
                    remaining_text = buf.decode('utf-8', errors='ignore').strip()
                    if remaining_text:
                        if "frame=" in remaining_text:
                            self._parse_ffmpeg_stats(remaining_text)
                        self._log_stderr_content(remaining_text)
                except Exception as e:
                    logger.debug(f"Error processing remaining stderr buffer: {e}")

        except Exception as e:
            try:
                logger.error(f"Error in stderr reader thread for channel {self.channel_id}: {e}")
            except:
                pass
        finally:
            try:
                if threading.current_thread() is self.stderr_reader_thread:
                    self._cancel_vlc_db_flush()
                    if self.parser_type == "vlc":
                        self._write_probe_stats()
                    elif self.ffmpeg_input_phase:
                        self._flush_probe_stats()
            except Exception:
                logger.debug(
                    f"Error flushing probe stats for channel {self.channel_id}",
                    exc_info=True,
                )
            close_old_connections()

    def _begin_probe(self):
        """Reset per-process probe state. Call once for every new process.

        A stream switch or reconnect reuses this manager, so probe state must
        not carry over: a stale flushed flag would skip the next flush, and
        stale fields or Redis audio would be attributed to the new stream.
        """
        from ..services.channel_service import ChannelService

        self._cancel_vlc_db_flush()
        self._probe_generation += 1
        self._probe_db_stats = {}
        self._probe_stats_flushed = False
        self._probe_stream_id = self.current_stream_id
        self._vlc_audio_lang_pending = False
        ChannelService.reset_audio_streams(self.channel_id)

    def _remember_probe_fields(self, parsed_fields):
        """Fold one parsed line into the stats waiting for a DB flush."""
        if not parsed_fields:
            return
        from ..services.channel_service import ChannelService

        if "audio_streams" in parsed_fields:
            for key in ChannelService.AUDIO_SUMMARY_FIELDS:
                self._probe_db_stats.pop(key, None)
        self._probe_db_stats.update(parsed_fields)

    def _write_probe_stats(self):
        """Write the buffered probe fields. Safe to call more than once."""
        stats = dict(self._probe_db_stats)
        stream_id = self._probe_stream_id
        if not stats or not stream_id:
            return
        from ..services.channel_service import ChannelService
        ChannelService.flush_probe_stats(stream_id, stats)

    def _flush_probe_stats(self):
        """Write this FFmpeg probe's fields to the DB at most once."""
        if self._probe_stats_flushed:
            return
        self._probe_stats_flushed = True
        self._write_probe_stats()

    def _cancel_vlc_db_flush(self):
        timer = self._vlc_db_flush_timer
        if timer is not None:
            timer.cancel()
            self._vlc_db_flush_timer = None

    def _schedule_vlc_db_flush(self):
        """Write VLC probe stats once stderr goes quiet.

        VLC has no end-of-probe marker and logs the video size only after the
        first decoded frame, which can be seconds after the PMT lines. So the
        write is repeatable: a late line schedules another one.
        """
        self._cancel_vlc_db_flush()
        generation = self._probe_generation
        timer = threading.Timer(
            self._VLC_DB_FLUSH_DELAY,
            self._flush_vlc_probe_stats,
            args=(generation,),
        )
        timer.daemon = True
        self._vlc_db_flush_timer = timer
        timer.start()

    def _flush_vlc_probe_stats(self, generation):
        """Idle-timer callback. A newer probe owns the buffer, so skip it."""
        if generation != self._probe_generation:
            return
        try:
            self._write_probe_stats()
        except Exception:
            logger.debug(
                f"Error flushing VLC probe stats for channel {self.channel_id}",
                exc_info=True,
            )
        finally:
            close_old_connections()

    def _vlc_language_accepted(self, content_lower, stream_type):
        """True when this line is the `found language` of an audio ES.

        VLC's TS demux logs an ISO-639 language for every elementary stream
        (audio, subtitle, video) on the line after that ES's PMT line
        (`* pid=N type=0x..`). Only the language that follows an audio ES
        belongs to an audio track, so each PMT line opens or closes the window.
        """
        if "found language:" in content_lower:
            accepted = self._vlc_audio_lang_pending
            self._vlc_audio_lang_pending = False
            return accepted
        if "ts demux" in content_lower and "type=" in content_lower and "pid=" in content_lower:
            self._vlc_audio_lang_pending = stream_type == "vlc_audio"
        return False

    def _log_stderr_content(self, content):
        """Log stderr content from FFmpeg with appropriate log levels"""
        try:
            content = content.strip()
            if not content:
                return

            content_lower = content.lower()
            if content_lower.startswith('input #'):
                self.ffmpeg_input_phase = True
            leaving_input_phase = False
            if content_lower.startswith('output #') or 'encoder' in content_lower:
                leaving_input_phase = (
                    self.ffmpeg_input_phase and content_lower.startswith('output #')
                )
                self.ffmpeg_input_phase = False

            from ..services.log_parsers import LogParserFactory
            from ..services.channel_service import ChannelService

            if leaving_input_phase:
                self._flush_probe_stats()

            parse_result = None
            stream_type = None

            if self.parser_type:
                parser = LogParserFactory._parsers.get(self.parser_type)
                if parser:
                    stream_type = parser.can_parse(content)
                    if stream_type == 'vlc_input_failed':
                        logger.warning(
                            f"VLC could not open input for channel {self.channel_id}: {content}"
                        )
                        self.connected = False
                        self._close_socket()
                    elif stream_type:
                        parsed_data = LogParserFactory.parse(stream_type, content)
                        if parsed_data:
                            parse_result = (stream_type, parsed_data)
            else:
                parse_result = LogParserFactory.auto_parse(content)
                if parse_result:
                    stream_type = parse_result[0]

            accept_language = self._vlc_language_accepted(content_lower, stream_type)
            if parse_result and "found language:" in content_lower and not accept_language:
                parse_result = None

            if parse_result:
                stream_type, parsed_data = parse_result
                if stream_type in ('video', 'audio', 'input'):
                    if self.ffmpeg_input_phase:
                        parsed_fields = ChannelService.parse_and_store_stream_info(
                            self.channel_id,
                            content,
                            stream_type,
                            self.current_stream_id,
                            parsed_data=parsed_data,
                            persist_db=False,
                            accept_language=accept_language,
                        )
                        self._remember_probe_fields(parsed_fields)
                elif self.parser_type == 'vlc' and stream_type in ('vlc_audio', 'vlc_video'):
                    parsed_fields = ChannelService.parse_and_store_stream_info(
                        self.channel_id,
                        content,
                        stream_type,
                        self.current_stream_id,
                        parsed_data=parsed_data,
                        persist_db=False,
                        accept_language=accept_language,
                    )
                    self._remember_probe_fields(parsed_fields)
                    self._schedule_vlc_db_flush()
                else:
                    ChannelService.parse_and_store_stream_info(
                        self.channel_id,
                        content,
                        stream_type,
                        self.current_stream_id,
                        parsed_data=parsed_data,
                        persist_db=True,
                        accept_language=accept_language,
                    )

            if any(keyword in content_lower for keyword in ['error', 'failed', 'cannot', 'invalid', 'corrupt']):
                logger.error(f"Stream process error for channel {self.channel_id}: {content}")
            elif any(keyword in content_lower for keyword in ['warning', 'deprecated', 'ignoring']):
                logger.warning(f"Stream process warning for channel {self.channel_id}: {content}")
            elif content.startswith('frame=') or 'fps=' in content or 'speed=' in content:
                logger.trace(f"Stream stats for channel {self.channel_id}: {content}")
            elif any(keyword in content_lower for keyword in ['input', 'output', 'stream', 'video', 'audio']):
                logger.info(f"Stream info for channel {self.channel_id}: {content}")
            else:
                logger.debug(f"Stream process output for channel {self.channel_id}: {content}")

        except Exception as e:
            logger.error(f"Error logging stderr content for channel {self.channel_id}: {e}")

    def _parse_ffmpeg_stats(self, stats_line):
        """Parse FFmpeg stats line and extract speed, fps, and bitrate"""
        try:

            speed_match = re.search(r'speed=\s*([0-9.]+)x?', stats_line)
            ffmpeg_speed = float(speed_match.group(1)) if speed_match else None

            fps_match = re.search(r'fps=\s*([0-9.]+)', stats_line)
            ffmpeg_fps = float(fps_match.group(1)) if fps_match else None

            bitrate_match = re.search(r'bitrate=\s*([0-9.]+(?:\.[0-9]+)?)\s*([kmg]?)bits/s', stats_line, re.IGNORECASE)
            ffmpeg_output_bitrate = None
            if bitrate_match:
                bitrate_value = float(bitrate_match.group(1))
                unit = bitrate_match.group(2).lower()
                if unit == 'm':
                    bitrate_value *= 1000
                elif unit == 'g':
                    bitrate_value *= 1000000
                ffmpeg_output_bitrate = bitrate_value

            actual_fps = None
            if ffmpeg_fps is not None and ffmpeg_speed is not None and ffmpeg_speed > 0:
                actual_fps = ffmpeg_fps / ffmpeg_speed
            if any(x is not None for x in [ffmpeg_speed, ffmpeg_fps, actual_fps, ffmpeg_output_bitrate]):
                self._update_ffmpeg_stats_in_redis(ffmpeg_speed, ffmpeg_fps, actual_fps, ffmpeg_output_bitrate)

                if ffmpeg_output_bitrate is not None and self.current_stream_id:
                    if self._bitrate_warmup_samples > 0:
                        self._bitrate_warmup_samples -= 1
                    else:
                        if self._smoothed_output_bitrate is None:
                            self._smoothed_output_bitrate = ffmpeg_output_bitrate
                        else:
                            self._smoothed_output_bitrate = 0.9 * self._smoothed_output_bitrate + 0.1 * ffmpeg_output_bitrate

                        now = time.time()
                        if now - self._last_bitrate_db_save_time >= self._bitrate_db_save_interval:
                            from ..services.channel_service import ChannelService
                            ChannelService._update_stream_stats_in_db(
                                self.current_stream_id,
                                ffmpeg_output_bitrate=round(self._smoothed_output_bitrate, 1)
                            )
                            self._last_bitrate_db_save_time = now

            actual_fps_str = f"{actual_fps:.1f}" if actual_fps is not None else "N/A"
            ffmpeg_output_bitrate_str = f"{ffmpeg_output_bitrate:.1f}" if ffmpeg_output_bitrate is not None else "N/A"
            logger.debug(f"FFmpeg stats for channel {self.channel_id}: - Speed: {ffmpeg_speed}x, FFmpeg FPS: {ffmpeg_fps}, "
                        f"Actual FPS: {actual_fps_str}, "
                        f"Output Bitrate: {ffmpeg_output_bitrate_str} kbps")
            if ffmpeg_speed is not None and ffmpeg_speed < self.buffering_speed:
                switched_after_buffering_timeout = False
                if self.buffering:
                    if self.buffering_start_time is None:
                        self.buffering_start_time = time.time()
                    else:
                        now = time.time()
                        buffering_duration = now - self.buffering_start_time
                        if (buffering_duration > self.buffering_timeout
                                and now >= getattr(self, '_buffering_failover_retry_at', 0)):
                            logger.error(f"Buffering timeout reached for channel {self.channel_id} after {buffering_duration:.1f} seconds")
                            failed_stream_id = self.current_stream_id
                            previous_stream = {}
                            self._note_stable_before_buffering()
                            if self._try_next_stream(reason='buffering_timeout', previous_stream_info=previous_stream):
                                logger.info(f"Switched to next stream for channel {self.channel_id} after buffering timeout")
                                self.buffering = False
                                self.buffering_start_time = None
                                self.buffering_timeout_error_stream_id = self._NO_BUFFERING_TIMEOUT_ERROR
                                switched_after_buffering_timeout = True

                                if hasattr(self.buffer, 'redis_client') and self.buffer.redis_client:
                                    metadata_key = RedisKeys.channel_metadata(self.channel_id)
                                    self.buffer.redis_client.hset(
                                        metadata_key,
                                        ChannelMetadataField.STATE,
                                        ChannelState.ACTIVE,
                                    )

                                try:
                                    log_system_event(
                                        'channel_failover',
                                        channel_id=self.channel_id,
                                        channel_name=self.channel_name,
                                        reason='buffering_timeout',
                                        duration=buffering_duration,
                                        **_present(
                                            previous_stream_id=failed_stream_id,
                                            previous_stream_name=previous_stream.get('stream_name'),
                                            previous_provider_name=previous_stream.get('provider_name'),
                                            stream_id=self.current_stream_id,
                                        ),
                                    )
                                except Exception as e:
                                    logger.error(f"Could not log failover event: {e}")
                            else:
                                logger.error(f"Failed to switch to next stream for channel {self.channel_id} after buffering timeout")

                                self._buffering_failover_retry_at = now + self.buffering_timeout

                                if self.buffering_timeout_error_stream_id != failed_stream_id:
                                    try:
                                        log_system_event(
                                            'channel_error',
                                            channel_id=self.channel_id,
                                            channel_name=self.channel_name,
                                            error_type='buffering_timeout',
                                            **_present(stream_id=failed_stream_id),
                                        )
                                    except Exception as e:
                                        logger.error(f"Could not log buffering timeout error event: {e}")
                                    self.buffering_timeout_error_stream_id = failed_stream_id
                else:
                    self.buffering = True
                    self.buffering_start_time = time.time()
                    logger.warning(f"Buffering started for channel {self.channel_id} - speed: {ffmpeg_speed}x")

                    self._switch_had_picture = True
                    try:
                        people = self._viewers_watching()
                        log_system_event(
                            'channel_buffering',
                            channel_id=self.channel_id,
                            channel_name=self.channel_name,
                            speed=ffmpeg_speed,
                            side='server',
                            detail='provider fell behind playback speed',
                            vpn=_vpn_note("server"),
                            viewers=people,
                            **_present(
                                stream_id=self.current_stream_id,
                                username=people[0]["username"] if people else None,
                                client_ip=people[0]["client_ip"] if people else None,
                            ),
                        )
                    except Exception as e:
                        logger.error(f"Could not log buffering event: {e}")

                if not switched_after_buffering_timeout:
                    logger.debug(f"FFmpeg speed on channel {self.channel_id} is below {self.buffering_speed} ({ffmpeg_speed}x) - buffering detected")
                    if hasattr(self.buffer, 'redis_client') and self.buffer.redis_client:
                        metadata_key = RedisKeys.channel_metadata(self.channel_id)
                        self.buffer.redis_client.hset(metadata_key, ChannelMetadataField.STATE, ChannelState.BUFFERING)
            elif ffmpeg_speed is not None and ffmpeg_speed >= self.buffering_speed:
                if self.buffering:
                    logger.info(f"Buffering ended for channel {self.channel_id} - speed: {ffmpeg_speed}x")
                    self.buffering = False
                    self.buffering_start_time = None
                    self.buffering_timeout_error_stream_id = self._NO_BUFFERING_TIMEOUT_ERROR
                    if hasattr(self.buffer, 'redis_client') and self.buffer.redis_client:
                        metadata_key = RedisKeys.channel_metadata(self.channel_id)
                        self.buffer.redis_client.hset(metadata_key, ChannelMetadataField.STATE, ChannelState.ACTIVE)

        except Exception as e:
            logger.debug(f"Error parsing FFmpeg stats: {e}")

    def _update_ffmpeg_stats_in_redis(self, speed, fps, actual_fps, output_bitrate):
        """Update FFmpeg performance stats in Redis metadata"""
        try:
            if hasattr(self.buffer, 'redis_client') and self.buffer.redis_client:
                metadata_key = RedisKeys.channel_metadata(self.channel_id)
                update_data = {
                    ChannelMetadataField.FFMPEG_STATS_UPDATED: str(time.time())
                }

                if speed is not None:
                    update_data[ChannelMetadataField.FFMPEG_SPEED] = str(round(speed, 3))

                if fps is not None:
                    update_data[ChannelMetadataField.FFMPEG_FPS] = str(round(fps, 1))

                if actual_fps is not None:
                    update_data[ChannelMetadataField.ACTUAL_FPS] = str(round(actual_fps, 1))

                if output_bitrate is not None:
                    update_data[ChannelMetadataField.FFMPEG_OUTPUT_BITRATE] = str(round(output_bitrate, 1))

                self.buffer.redis_client.hset(metadata_key, mapping=update_data)

        except Exception as e:
            logger.error(f"Error updating FFmpeg stats in Redis: {e}")


    def _establish_http_connection(self):
        """Establish HTTP connection using thread-based reader (same as transcode path)"""
        try:
            logger.debug(f"Using HTTP streamer thread to connect to stream: {self.url}")

            if self.current_response or self.current_session:
                logger.info(f"Existing HTTP connection found for channel {self.channel_id}, closing before establishing new connection")
                self._close_connection()

                if not self._wait_for_existing_processes_to_close():
                    logger.error(f"Failed to close existing HTTP connections for channel {self.channel_id}")
                    return False

            if self.transcode_process and self.transcode_process.poll() is None:
                logger.debug(f"Closing existing transcode process before establishing HTTP connection for channel {self.channel_id}")
                self._close_socket()

            from .http_streamer import HTTPStreamReader

            self.http_reader = HTTPStreamReader(
                url=self.url,
                user_agent=self.user_agent,
                chunk_size=self.chunk_size
            )

            pipe_fd = self.http_reader.start()

            import os
            self.socket = os.fdopen(pipe_fd, 'rb', buffering=0)
            self._arm_startup_no_data_clock()
            self.connected = True
            self.healthy = True

            logger.info(f"Successfully started HTTP streamer thread for channel {self.channel_id}")

            self.connection_start_time = time.time()

            self._set_waiting_for_clients()

            return True

        except Exception as e:
            logger.error(f"Error establishing HTTP connection for channel {self.channel_id}: {e}", exc_info=True)
            self._close_socket()
            return False

    def _update_bytes_processed(self, chunk_size):
        """Update the total bytes processed in Redis metadata"""
        if not self._upstream_may_continue():
            return

        try:
            self.bytes_processed += chunk_size

            now = time.time()
            if now - self.last_bytes_update >= self.bytes_update_interval:
                if hasattr(self.buffer, 'redis_client') and self.buffer.redis_client:
                    metadata_key = RedisKeys.channel_metadata(self.channel_id)

                    self.buffer.redis_client.hincrby(metadata_key, ChannelMetadataField.TOTAL_BYTES, self.bytes_processed)

                    self.bytes_processed = 0
                    self.last_bytes_update = now

                    logger.debug(f"Updated {ChannelMetadataField.TOTAL_BYTES} in Redis for channel {self.channel_id}")
        except Exception as e:
            logger.error(f"Error updating bytes processed: {e}")

    def _process_stream_data(self):
        """Process stream data until disconnect or error - unified path for both transcode and HTTP"""
        try:
            while (self.running and self.connected and not self.stop_requested
                   and not self.needs_stream_switch and not self.needs_reconnect):
                if self.fetch_chunk():
                    self.last_data_time = time.time()
                    if self._connection_is_awaiting_data():
                        self._connection_awaiting_data = False
                        self._startup_failover_exhausted = False
                else:
                    if not self.running:
                        break
                    gevent.sleep(0.1)
        except Exception as e:
            logger.error(f"Error processing stream data for channel {self.channel_id}: {e}", exc_info=True)

        self.connected = False

    def _close_all_connections(self):
        """Close all connection resources"""
        if self.socket or self.transcode_process:
            try:
                self._close_socket()
            except Exception as e:
                logger.debug(f"Error closing socket for channel {self.channel_id}: {e}")

        if self.current_response:
            try:
                self.current_response.close()
            except Exception as e:
                logger.debug(f"Error closing response for channel {self.channel_id}: {e}")

        if self.current_session:
            try:
                self.current_session.close()
            except Exception as e:
                logger.debug(f"Error closing session for channel {self.channel_id}: {e}")

        self.socket = None
        self.current_response = None
        self.current_session = None
        self.transcode_process = None

    def stop(self):
        """Stop the stream manager and cancel all timers"""
        logger.info(f"Stopping stream manager for channel {self.channel_id}")

        self.stopping = True
        self._invalidate_ownership_cache()
        if self.buffer is not None:
            self.buffer.stopping = True

        for timer in list(self._buffer_check_timers):
            try:
                if timer and timer.is_alive():
                    timer.cancel()
            except Exception as e:
                logger.error(f"Error canceling buffer check timer for channel {self.channel_id}: {e}")

        self._buffer_check_timers.clear()

        self.stop_requested = True

        if hasattr(self, 'current_response') and self.current_response:
            try:
                self.current_response.close()
            except Exception:
                pass

        if hasattr(self, 'current_session') and self.current_session:
            try:
                self.current_session.close()
            except Exception:
                pass

        self._close_socket()

        self.running = False

        if self._smoothed_output_bitrate is not None and self.current_stream_id:
            final_bitrate = self._smoothed_output_bitrate
            try:
                from ..services.channel_service import ChannelService
                ChannelService._update_stream_stats_in_db(
                    self.current_stream_id,
                    ffmpeg_output_bitrate=round(final_bitrate, 1)
                )
            except Exception as e:
                logger.debug(f"Error flushing final bitrate to DB for channel {self.channel_id}: {e}")

    def update_url(self, new_url, stream_id=None, m3u_profile_id=None, reason=None,
                   previous_stream_name=None, previous_provider_name=None):
        """Update stream URL and reconnect with proper cleanup for both HTTP and transcode sessions.

        reason (buffering_timeout, max_retries_exceeded, health_monitor or manual;
        recorded as unknown when omitted) is stored on the stream_switch system
        event. previous_stream_name and
        previous_provider_name describe the stream being left; failover passes
        them from the alternate-stream lookup, while manual switches fall back
        to the stream_name still held in the channel metadata hash.
        """
        if new_url == self.url:
            logger.info(f"URL unchanged: {new_url}")
            return False

        if previous_stream_name is None and hasattr(self.buffer, 'redis_client') and self.buffer.redis_client:
            try:
                previous_stream_name = self._decode_redis_value(
                    self.buffer.redis_client.hget(
                        RedisKeys.channel_metadata(self.channel_id),
                        ChannelMetadataField.STREAM_NAME,
                    )
                )
            except Exception:
                previous_stream_name = None

        logger.info(f"Switching stream URL from {self.url} to {new_url} for channel {self.channel_id}")

        from apps.channels.models import Stream, Channel
        from django.db import connection

        if self.current_stream_id and stream_id and self.current_stream_id != stream_id:
            try:
                channel = Channel.objects.get(uuid=self.channel_id)


                if m3u_profile_id:
                    success = channel.update_stream_profile(m3u_profile_id)
                    if success:
                        logger.debug(f"Updated m3u profile for channel {self.channel_id} to use profile from stream {stream_id}")
                    else:
                        logger.warning(f"Failed to update stream profile for channel {self.channel_id}")

            except Exception as e:
                logger.error(f"Error updating stream profile for channel {self.channel_id}: {e}")

            finally:
                try:
                    connection.close()
                except Exception:
                    pass

        self.url_switching = True
        self.url_switch_start_time = time.time()

        try:
            if self.transcode or self.socket:
                logger.debug(f"Closing transcode process before URL change for channel {self.channel_id}")
                self._close_socket()
            else:
                logger.debug(f"Closing HTTP connection before URL change for channel {self.channel_id}")
                self._close_connection()

            old_url = self.url
            self.url = new_url
            self.connected = False
            self._startup_failover_exhausted = False

            self._smoothed_output_bitrate = None
            self._last_bitrate_db_save_time = 0
            self._bitrate_warmup_samples = 10

            previous_stream_id = self.current_stream_id
            if stream_id:
                self.current_stream_id = stream_id
                self.tried_stream_ids.add(stream_id)
                logger.info(
                    f"Updated stream ID from {previous_stream_id} to {stream_id} "
                    f"for channel {self.channel_id}"
                )
                if stream_id != previous_stream_id:
                    self.buffering_timeout_error_stream_id = self._NO_BUFFERING_TIMEOUT_ERROR

            self._clear_connection_failure_history()

            try:
                self.buffer.mark_discontinuity()
            except Exception as e:
                logger.warning(f"Failed to mark buffer discontinuity: {e}")
                try:
                    self.buffer.reset_buffer_position()
                except Exception as e2:
                    logger.warning(f"Failed to reset buffer position: {e2}")

            had_picture = bool(getattr(self, "_switch_had_picture", False))
            self._switch_had_picture = False
            if not had_picture and previous_stream_id:
                from ..silent_streams import remember_silent_stream

                remember_silent_stream(self.channel_id, previous_stream_id)
            side, detail = _spool_fault(reason, had_picture)
            people = self._spool_people()
            who = ", ".join(
                person.get("username") or person.get("client_ip") or "unknown"
                for person in people
            ) or "no viewer recorded"
            logger.warning(
                f"Backup switch on channel {self.channel_id} ({self.channel_name}) "
                f"for {who}: {detail}"
            )
            try:
                log_system_event(
                    'stream_switch',
                    channel_id=self.channel_id,
                    channel_name=self.channel_name,
                    reason=reason or "unknown",
                    side=side,
                    detail=detail,
                    vpn=_vpn_note(side),
                    picture_sent="yes" if had_picture else "no",
                    viewers=people,
                    **_present(
                        username=people[0].get("username") if people else None,
                        client_ip=people[0].get("client_ip") if people else None,
                        user_agent=people[0].get("user_agent") if people else None,
                        previous_stream_id=previous_stream_id,
                        previous_stream_name=previous_stream_name,
                        previous_provider_name=previous_provider_name,
                        stream_id=stream_id,
                        new_url=new_url[:100] if new_url else None,
                    ),
                )
            except Exception as e:
                logger.error(f"Could not log stream switch event: {e}")

            return True
        except Exception as e:
            logger.error(f"Error during URL update for channel {self.channel_id}: {e}", exc_info=True)
            return False
        finally:
            self.url_switching = False
            logger.info(f"Stream switch completed for channel {self.channel_id}")

    def should_retry(self) -> bool:
        """Check if connection retry is allowed"""
        return self.retry_count < self.max_retries

    def _connection_is_awaiting_data(self):
        return getattr(self, '_connection_awaiting_data', True)

    def _startup_switch_enabled(self):
        """True while this connection is silent and another stream may still be tried.

        Once a startup switch finds nowhere to go, the short startup clock is
        off until a new URL is selected or this URL sends data.
        """
        return (
            self._connection_is_awaiting_data()
            and not getattr(self, '_startup_failover_exhausted', False)
        )

    def _arm_startup_no_data_clock(self):
        """Start the per-connection no-data clock.

        Used for a new URL and for a same-URL reconnect. A reconnect that
        stays silent switches at stream_startup_timeout instead of waiting
        out the health-action cooldown.
        """
        self.last_data_time = time.time()
        self._connection_awaiting_data = True
        self.healthy = True
        self.needs_stream_switch = False

    def _startup_no_data_switch_due(self, now=None):
        """True when this connection has sent nothing past stream_startup_timeout."""
        if not self.connected or self.url_switching or not self._startup_switch_enabled():
            return False
        now = time.time() if now is None else now
        return (now - self.last_data_time) > ConfigHelper.stream_startup_timeout()

    def _starting_buffer_ready(self):
        """True once enough video is buffered for the player to leave its spinner."""
        try:
            index = int(getattr(self.buffer, "index", 0) or 0)
        except (TypeError, ValueError):
            index = 0
        return index >= ConfigHelper.initial_behind_chunks()

    def _startup_buffer_switch_due(self, now=None):
        """True when the start buffer is still empty past stream_startup_timeout.

        A trickle of bytes clears the no-data clock while the player circle
        stays up. This deadline is measured from connect time so that circle
        moves the channel to the next stream.
        """
        if (
            not self.connected
            or self.url_switching
            or not self.running
            or self.needs_stream_switch
            or getattr(self, "_startup_failover_exhausted", False)
        ):
            return False
        if self._starting_buffer_ready():
            return False
        now = time.time() if now is None else now
        started = getattr(self, "connection_start_time", 0) or 0
        if started <= 0:
            return False
        return (now - started) > ConfigHelper.stream_startup_timeout()

    def _request_startup_stream_switch(self, now=None, reason="no startup data"):
        """Ask the main loop to try the next stream. One request per attempt."""
        if self.needs_stream_switch or self.url_switching or not self.running:
            return False
        now = time.time() if now is None else now
        timeout = ConfigHelper.stream_startup_timeout()
        if reason == "no startup data":
            elapsed = now - self.last_data_time
            if self.healthy:
                logger.warning(
                    f"Stream unhealthy for channel {self.channel_id} - no data for "
                    f"{elapsed:.1f}s (stream startup timeout {timeout}s)"
                )
                self.healthy = False
        else:
            started = getattr(self, "connection_start_time", 0) or self.last_data_time
            elapsed = now - started
            logger.warning(
                f"Start buffer still empty for channel {self.channel_id} after "
                f"{elapsed:.1f}s (stream startup timeout {timeout}s)"
            )
        logger.info(
            f"Requesting stream switch for channel {self.channel_id} "
            f"after {elapsed:.1f}s with {reason}"
        )
        self._switch_reason = reason
        self._switch_had_picture = False
        self._switch_viewer = None
        self.needs_stream_switch = True
        self.last_health_action_time = now
        return True

    def _health_inactivity_threshold(self):
        """How long without data before marking the stream unhealthy.

        A connection that has not sent data yet uses stream_startup_timeout and
        requests a switch as soon as that elapses. After this connection has
        sent data, connection_timeout applies and the multi-check debounce
        still gates recovery. If no other stream is left to try, an empty
        channel buffer waits the full channel_init_grace_period instead.
        """
        if not self.connected:
            return ConfigHelper.connection_timeout()
        if self._startup_switch_enabled():
            return ConfigHelper.stream_startup_timeout()
        if self._connection_is_awaiting_data() and getattr(self.buffer, 'index', 0) == 0:
            return ConfigHelper.channel_init_grace_period()
        return ConfigHelper.connection_timeout()

    def _health_poll_interval(self, now):
        """Wake at the startup deadline instead of waiting out a full health tick."""
        interval = self.health_check_interval
        if self.connected and not self.needs_stream_switch and not self.url_switching:
            if self._startup_switch_enabled():
                remaining = (self.last_data_time + ConfigHelper.stream_startup_timeout()) - now
                if remaining > 0:
                    interval = min(interval, remaining)
                else:
                    return 0.05
            started = getattr(self, "connection_start_time", 0) or 0
            if (
                started > 0
                and not self._starting_buffer_ready()
                and not getattr(self, "_startup_failover_exhausted", False)
            ):
                remaining = (started + ConfigHelper.stream_startup_timeout()) - now
                if remaining > 0:
                    interval = min(interval, remaining)
                else:
                    return 0.05
        return interval

    def _monitor_health(self):
        """Monitor stream health and set flags for the main loop to handle recovery"""
        consecutive_unhealthy_checks = 0
        max_unhealthy_checks = 3
        action_cooldown = 30

        while self.running:
            try:
                now = time.time()
                inactivity_duration = now - self.last_data_time
                awaiting_startup = self.connected and self._startup_switch_enabled()
                timeout_threshold = self._health_inactivity_threshold()

                if awaiting_startup and inactivity_duration > timeout_threshold:
                    self._request_startup_stream_switch(now)
                    consecutive_unhealthy_checks = 0
                elif self._startup_buffer_switch_due(now):
                    self._request_startup_stream_switch(now, reason="start buffer still empty")
                    consecutive_unhealthy_checks = 0
                elif inactivity_duration > timeout_threshold and self.connected:
                    if self.healthy:
                        logger.warning(f"Stream unhealthy for channel {self.channel_id} - no data for {inactivity_duration:.1f}s")
                        self.healthy = False

                    consecutive_unhealthy_checks += 1

                    if (consecutive_unhealthy_checks >= max_unhealthy_checks and
                        now - self.last_health_action_time > action_cooldown):

                        connection_start_time = getattr(self, 'connection_start_time', 0)
                        stable_time = self.last_data_time - connection_start_time if connection_start_time > 0 else 0

                        if stable_time >= 30:
                            if not self.needs_reconnect:
                                logger.info(f"Setting reconnect flag for stable stream (stable for {stable_time:.1f}s) for channel {self.channel_id}")
                                self.needs_reconnect = True
                                self.last_health_action_time = now
                        else:
                            if not self.needs_stream_switch:
                                logger.info(f"Setting stream switch flag for unstable stream (stable for {stable_time:.1f}s) for channel {self.channel_id}")
                                self._switch_reason = "health_monitor"
                                self._switch_had_picture = False
                                self._switch_viewer = None
                                self.needs_stream_switch = True
                                self.last_health_action_time = now

                        consecutive_unhealthy_checks = 0

                elif self.connected and not self.healthy:
                    logger.info(f"Stream health restored for channel {self.channel_id} - data resumed after {inactivity_duration:.1f}s")
                    self.healthy = True
                    consecutive_unhealthy_checks = 0
                    self.needs_reconnect = False
                    self.needs_stream_switch = False

                if self.healthy:
                    consecutive_unhealthy_checks = 0

            except Exception as e:
                logger.error(f"Error in health monitor: {e}")

            gevent.sleep(self._health_poll_interval(time.time()))

    def _attempt_reconnect(self):
        """Attempt to reconnect to the current stream"""
        try:
            logger.info(f"Attempting reconnect to current stream for channel {self.channel_id}")

            if self.url_switching:
                logger.info(f"URL switching already in progress, skipping reconnect for channel {self.channel_id}")
                return False

            if hasattr(self, 'reconnecting') and self.reconnecting:
                logger.info(f"Reconnect already in progress, skipping for channel {self.channel_id}")
                return False

            self.reconnecting = True

            try:
                if self.transcode or self.socket:
                    logger.debug(f"Closing transcode process before reconnect for channel {self.channel_id}")
                    self._close_socket()
                else:
                    logger.debug(f"Closing HTTP connection before reconnect for channel {self.channel_id}")
                    self._close_connection()

                if not self._wait_for_existing_processes_to_close():
                    logger.warning(f"Some processes may still be running during reconnect for channel {self.channel_id}")

                self.connected = False

                connection_result = False
                if self.transcode:
                    connection_result = self._establish_transcode_connection()
                else:
                    connection_result = self._establish_http_connection()

                if connection_result:
                    self.connection_start_time = time.time()
                    logger.info(f"Reconnect successful for channel {self.channel_id}")

                    try:
                        log_system_event(
                            'channel_reconnect',
                            channel_id=self.channel_id,
                            channel_name=self.channel_name,
                            reason='health_monitor',
                            **_present(stream_id=self.current_stream_id),
                        )
                    except Exception as e:
                        logger.error(f"Could not log reconnection event: {e}")

                    return True
                else:
                    logger.warning(f"Reconnect failed for channel {self.channel_id}")
                    return False

            finally:
                self.reconnecting = False

        except Exception as e:
            logger.error(f"Error in reconnect attempt for channel {self.channel_id}: {e}", exc_info=True)
            self.reconnecting = False
            return False

    def reset_failover_rotation_state(self):
        """Clear tried-stream / wrap bookkeeping after a manual stream change."""
        self.tried_stream_ids = set()
        self._failover_rotation_passes = 0
        self._rotation_cooldown_until = None

    def _close_connection(self):
        """Close HTTP connection resources"""
        if hasattr(self, 'current_response') and self.current_response:
            try:
                self.current_response.close()
            except Exception as e:
                logger.debug(f"Error closing response for channel {self.channel_id}: {e}")
            self.current_response = None

        if hasattr(self, 'current_session') and self.current_session:
            try:
                self.current_session.close()
            except Exception as e:
                logger.debug(f"Error closing session for channel {self.channel_id}: {e}")
            self.current_session = None

    def _close_socket(self):
        """Close socket and transcode resources as needed"""
        if self.current_response or self.current_session:
            self._close_connection()

        if hasattr(self, 'http_reader') and self.http_reader:
            try:
                logger.debug(f"Stopping HTTP reader thread for channel {self.channel_id}")
                self.http_reader.stop()
                self.http_reader = None
            except Exception as e:
                logger.debug(f"Error stopping HTTP reader for channel {self.channel_id}: {e}")

        proc = self.transcode_process
        self.transcode_process = None
        if proc:
            try:
                logger.debug(f"Killing transcode process for channel {self.channel_id}")
                proc.kill()

                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    logger.error(f"Failed to kill transcode process even with force for channel {self.channel_id}")
            except Exception as e:
                logger.debug(f"Error terminating transcode process for channel {self.channel_id}: {e}")

                try:
                    proc.kill()
                except Exception as e:
                    logger.error(f"Final kill attempt failed for channel {self.channel_id}: {e}")

        if self.socket:
            try:
                self.socket.close()
            except Exception as e:
                logger.debug(f"Error closing socket for channel {self.channel_id}: {e}")

        if proc:
            try:
                if proc.stdin:
                    proc.stdin.close()
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()
                logger.debug(f"Closed all subprocess pipes for channel {self.channel_id}")
            except Exception as e:
                logger.debug(f"Error closing subprocess pipes for channel {self.channel_id}: {e}")

            if hasattr(self, 'stderr_reader_thread') and self.stderr_reader_thread and self.stderr_reader_thread.is_alive():
                try:
                    logger.debug(f"Waiting for stderr reader thread to terminate for channel {self.channel_id}")
                    stderr_join_timeout = 0.25 if self.stopping else 2.0
                    self.stderr_reader_thread.join(timeout=stderr_join_timeout)
                    if self.stderr_reader_thread.is_alive():
                        logger.warning(f"Stderr reader thread did not terminate within timeout for channel {self.channel_id}")
                except Exception as e:
                    logger.debug(f"Error joining stderr reader thread for channel {self.channel_id}: {e}")
                finally:
                    self.stderr_reader_thread = None

            self.transcode_process_active = False

            if hasattr(self.buffer, 'redis_client') and self.buffer.redis_client:
                try:
                    transcode_key = RedisKeys.transcode_active(self.channel_id)
                    self.buffer.redis_client.delete(transcode_key)
                    logger.debug(f"Cleared transcode active flag for channel {self.channel_id}")
                except Exception as e:
                    logger.debug(f"Error clearing transcode flag for channel {self.channel_id}: {e}")
        self.socket = None
        self.connected = False
        for timer in list(self._buffer_check_timers):
            try:
                if timer and timer.is_alive():
                    timer.cancel()
                    logger.debug(f"Cancelled buffer check timer during socket close for channel {self.channel_id}")
            except Exception as e:
                logger.debug(f"Error canceling timer during socket close for channel {self.channel_id}: {e}")

        self._buffer_check_timers = []

    def fetch_chunk(self):
        """Fetch data from socket with timeout handling"""
        if not self.connected or not self.socket:
            return False

        try:
            chunk_timeout = ConfigHelper.chunk_timeout()
            if self._startup_switch_enabled() and not self.needs_stream_switch:
                if self._startup_no_data_switch_due():
                    self._request_startup_stream_switch()
                    return False
                remaining = (
                    self.last_data_time + ConfigHelper.stream_startup_timeout()
                ) - time.time()
                if remaining > 0:
                    chunk_timeout = min(chunk_timeout, remaining)

            try:
                if hasattr(self.socket, 'recv'):
                    original_timeout = self.socket.gettimeout()
                    self.socket.settimeout(chunk_timeout)
                    chunk = self.socket.recv(Config.CHUNK_SIZE)
                    self.socket.settimeout(original_timeout)
                else:
                    import select as _select
                    import os as _os

                    sock = self.socket
                    try:
                        fd = sock.fileno()
                    except (ValueError, OSError):
                        self.connected = False
                        return False

                    try:
                        ready, _, _ = _select.select([fd], [], [], chunk_timeout)
                    except (ValueError, OSError):
                        self.connected = False
                        return False

                    if self.socket is not sock or sock.closed:
                        return False

                    if not ready:
                        logger.debug(f"Chunk read timeout ({chunk_timeout}s) for channel {self.channel_id}")
                        return False

                    try:
                        chunk = _os.read(fd, Config.CHUNK_SIZE)
                    except BlockingIOError:
                        return False
                    except OSError as e:
                        logger.warning(f"Read error for channel {self.channel_id}: {e}")
                        self.connected = False
                        return False

            except socket.timeout:
                logger.debug(f"Socket timeout ({chunk_timeout}s) for channel {self.channel_id}")
                return False

            if not chunk:
                logger.warning(f"Server closed connection for channel {self.channel_id}")
                self._close_socket()
                self.connected = False
                return False

            if not self._upstream_may_continue():
                self.stop()
                return False

            chunk_size = len(chunk)
            self._update_bytes_processed(chunk_size)

            success = self.buffer.add_chunk(chunk)

            if success and hasattr(self.buffer, 'redis_client') and self.buffer.redis_client:
                last_data_key = RedisKeys.last_data(self.buffer.channel_id)
                self.buffer.redis_client.set(last_data_key, str(time.time()), ex=60)

            return True

        except (socket.timeout, socket.error) as e:
            logger.error(f"Socket error: {e}")
            self._close_socket()
            self.connected = False
            return False

        except Exception as e:
            logger.error(f"Error in fetch_chunk: {e}")
            return False

    def _set_waiting_for_clients(self):
        """Set channel state to waiting for clients AFTER buffer has enough chunks"""
        try:
            if hasattr(self.buffer, 'channel_id') and hasattr(self.buffer, 'redis_client'):
                channel_id = self.buffer.channel_id
                redis_client = self.buffer.redis_client

                if channel_id and redis_client:
                    current_time = str(time.time())
                    metadata_key = RedisKeys.channel_metadata(channel_id)

                    current_state = None
                    try:
                        metadata = redis_client.hgetall(metadata_key)
                        state_field = ChannelMetadataField.STATE
                        if metadata and state_field in metadata:
                            current_state = metadata[state_field]
                    except Exception as e:
                        logger.error(f"Error checking current state: {e}")

                    if not current_state or current_state in [ChannelState.INITIALIZING, ChannelState.CONNECTING]:
                        buffer_index_key = RedisKeys.buffer_index(channel_id)
                        current_buffer_index = 0
                        try:
                            redis_index = redis_client.get(buffer_index_key)
                            if redis_index:
                                current_buffer_index = int(redis_index)
                        except Exception as e:
                            logger.error(f"Error reading buffer index from Redis: {e}")

                        initial_chunks_needed = ConfigHelper.initial_behind_chunks()

                        if current_buffer_index < initial_chunks_needed:
                            if current_state != ChannelState.CONNECTING:
                                update_data = {
                                    ChannelMetadataField.STATE: ChannelState.CONNECTING,
                                    ChannelMetadataField.STATE_CHANGED_AT: current_time
                                }
                                redis_client.hset(metadata_key, mapping=update_data)
                                logger.info(f"Channel {channel_id} connected but waiting for buffer to fill: {current_buffer_index}/{initial_chunks_needed} chunks")

                            timer = threading.Timer(0.5, self._check_buffer_and_set_state)
                            timer.daemon = True
                            timer.start()
                            return False

                        from ..services.channel_service import ChannelService

                        ChannelService.promote_channel_when_buffer_ready(channel_id)
                    else:
                        logger.debug(f"Not changing state: channel {channel_id} already in {current_state} state")
        except Exception as e:
            logger.error(f"Error setting waiting for clients state for channel {channel_id}: {e}")

    def _check_buffer_and_set_state(self):
        """Check buffer size and set state to waiting_for_clients when ready"""
        try:
            if not self.running or getattr(self, 'stopping', False) or getattr(self, 'reconnecting', False):
                logger.debug(f"Buffer check aborted - channel {self.buffer.channel_id} is stopping or reconnecting")
                return False

            self._buffer_check_timers = [t for t in self._buffer_check_timers if t.is_alive()]

            if hasattr(self.buffer, 'channel_id') and hasattr(self.buffer, 'redis_client'):
                channel_id = self.buffer.channel_id
                redis_client = self.buffer.redis_client

                buffer_index_key = RedisKeys.buffer_index(channel_id)
                current_buffer_index = 0
                try:
                    redis_index = redis_client.get(buffer_index_key)
                    if redis_index:
                        current_buffer_index = int(redis_index)
                except Exception as e:
                    logger.error(f"Error reading buffer index from Redis: {e}")

                initial_chunks_needed = ConfigHelper.initial_behind_chunks()

                if current_buffer_index >= initial_chunks_needed:
                    logger.info(f"Buffer threshold reached for channel {channel_id}: {current_buffer_index}/{initial_chunks_needed} chunks")
                    self._set_waiting_for_clients()
                else:
                    logger.debug(f"Buffer filling for channel {channel_id}: {current_buffer_index}/{initial_chunks_needed} chunks")

                    if self.running and not getattr(self, 'stopping', False):
                        timer = threading.Timer(0.5, self._check_buffer_and_set_state)
                        timer.daemon = True
                        timer.start()
                        self._buffer_check_timers.append(timer)

            return True
        except Exception as e:
            logger.error(f"Error in buffer check for channel {self.channel_id}: {e}")
            return False

    def _try_next_stream(self, reason=None, previous_stream_info=None):
        """
        Try to switch to the next available stream for this channel.
        Will iterate through multiple alternate streams if needed to find one with a different URL.

        Args:
            reason: Why the switch is happening; recorded on the stream_switch
                system event and in the channel metadata hash.
            previous_stream_info: Optional dict that receives the outgoing
                stream's stream_name and provider_name for event attribution.

        Returns:
            bool: True if successfully switched to a new stream, False otherwise
        """
        if previous_stream_info is None:
            previous_stream_info = {}
        try:
            logger.info(f"Trying to find alternative stream for channel {self.channel_id}, current stream ID: {self.current_stream_id}")

            alternate_streams = get_alternate_streams(
                self.channel_id, self.current_stream_id, current_stream_info=previous_stream_info
            )
            logger.info(f"Found {len(alternate_streams)} potential alternate streams for channel {self.channel_id}")

            untried_streams = [s for s in alternate_streams if s['stream_id'] not in self.tried_stream_ids]
            if untried_streams:
                ids_to_try = ', '.join([str(s['stream_id']) for s in untried_streams])
                logger.info(f"Found {len(untried_streams)} untried streams for channel {self.channel_id}: [{ids_to_try}]")
            else:
                logger.warning(f"No untried streams available for channel {self.channel_id}, tried: {self.tried_stream_ids}")

            if not untried_streams:
                if not alternate_streams:
                    return False

                if not getattr(self, '_had_successful_connection', False):
                    logger.warning(
                        f"All alternate streams tried during startup for channel "
                        f"{self.channel_id}; not wrapping"
                    )
                    return False

                max_switches = ConfigHelper.max_stream_switches()
                rotation_passes = getattr(self, '_failover_rotation_passes', 0)
                if rotation_passes >= max_switches:
                    logger.warning(
                        f"All alternate streams exhausted and rotation limit "
                        f"({max_switches}) reached for channel {self.channel_id}"
                    )
                    return False

                now = time.time()
                cooldown_until = getattr(self, '_rotation_cooldown_until', None)
                if cooldown_until is None:
                    cooldown = ConfigHelper.failover_rotation_cooldown()
                    self._failover_rotation_passes = rotation_passes + 1
                    self._rotation_cooldown_until = now + cooldown
                    logger.warning(
                        f"All streams tried for channel {self.channel_id}; "
                        f"arming {cooldown}s wrap cooldown "
                        f"(rotation pass {self._failover_rotation_passes}/{max_switches})"
                    )
                    return False

                if now < cooldown_until:
                    return False

                self._rotation_cooldown_until = None
                if self.current_stream_id:
                    self.tried_stream_ids = {self.current_stream_id}
                else:
                    self.tried_stream_ids.clear()

                untried_streams = [
                    s for s in alternate_streams
                    if s['stream_id'] not in self.tried_stream_ids
                ]
                if not untried_streams:
                    logger.warning(
                        f"No streams available to wrap to for channel {self.channel_id}"
                    )
                    return False

                ids_to_try = ', '.join([str(s['stream_id']) for s in untried_streams])
                logger.info(
                    f"Wrapping failover for channel {self.channel_id}; "
                    f"next untried streams: [{ids_to_try}]"
                )

            for next_stream in untried_streams:
                stream_id = next_stream['stream_id']
                profile_id = next_stream['profile_id']

                self.tried_stream_ids.add(stream_id)

                logger.info(f"Trying next stream ID {stream_id} with profile ID {profile_id} for channel {self.channel_id}")
                stream_info = get_stream_info_for_switch(self.channel_id, stream_id)

                if 'error' in stream_info or not stream_info.get('url'):
                    logger.error(f"Error getting info for stream {stream_id} for channel {self.channel_id}: {stream_info.get('error', 'No URL')}")
                    continue

                new_url = stream_info['url']
                new_user_agent = stream_info['user_agent']
                new_transcode = stream_info['transcode']

                if new_url == self.url:
                    logger.warning(f"Stream ID {stream_id} generates the same URL as current stream ({new_url}). "
                                 f"Skipping this stream and trying next alternative.")
                    continue

                logger.info(f"Switching from URL {self.url} to {new_url} for channel {self.channel_id}")

                switch_result = self.update_url(
                    new_url, stream_id, profile_id, reason=reason,
                    previous_stream_name=previous_stream_info.get('stream_name'),
                    previous_provider_name=previous_stream_info.get('provider_name'),
                )
                if not switch_result:
                    logger.error(f"Failed to update URL for stream ID {stream_id} for channel {self.channel_id}")
                    continue

                self.current_stream_id = stream_id

                self.user_agent = new_user_agent
                self.transcode = new_transcode

                if hasattr(self.buffer, 'redis_client') and self.buffer.redis_client:
                    metadata_key = RedisKeys.channel_metadata(self.channel_id)
                    metadata_update = {
                        ChannelMetadataField.URL: new_url,
                        ChannelMetadataField.USER_AGENT: new_user_agent,
                        ChannelMetadataField.STREAM_PROFILE: stream_info['stream_profile'],
                        ChannelMetadataField.M3U_PROFILE: str(profile_id),
                        ChannelMetadataField.STREAM_ID: str(stream_id),
                        ChannelMetadataField.STREAM_SWITCH_TIME: str(time.time()),
                        ChannelMetadataField.STREAM_SWITCH_REASON: reason or "unknown",
                    }
                    if stream_info.get('stream_name'):
                        metadata_update[ChannelMetadataField.STREAM_NAME] = stream_info['stream_name']
                    self.buffer.redis_client.hset(metadata_key, mapping=metadata_update)

                    logger.info(f"Stream metadata updated for channel {self.channel_id} to stream ID {stream_id} with M3U profile {profile_id}")

                logger.info(f"Successfully switched to stream ID {stream_id} with URL {new_url} for channel {self.channel_id}")
                return True

            logger.error(f"Tried {len(untried_streams)} alternate streams but none were suitable for channel {self.channel_id}")
            return False

        except Exception as e:
            logger.error(f"Error trying next stream for channel {self.channel_id}: {e}", exc_info=True)
            return False

    def _reset_url_switching_state(self):
        """Safely reset the URL switching state if it gets stuck"""
        self.url_switching = False
        self.url_switch_start_time = 0
        logger.info(f"Reset URL switching state for channel {self.channel_id}")
