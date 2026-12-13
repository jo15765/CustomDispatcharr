"""
Stream generation and client-side handling for TS streams.
This module handles generating and delivering video streams to clients.
"""

import time
import gevent
from apps.proxy.config import TSConfig as Config
from django.db import close_old_connections
from core.utils import log_system_event
from ...server import ProxyServer
from ...utils import create_ts_packet, get_logger, resolve_channel_display_name
from ...redis_keys import RedisKeys
from ...constants import ChannelMetadataField
from ...config_helper import ConfigHelper
from ..hls.segmenter import packet_random_access, starts_keyframe

logger = get_logger()

_TS_PACKET = 188


def _chunk_opens_picture(data):
    """True when this MPEG-TS chunk contains a video keyframe the player can show."""
    if not data or len(data) < _TS_PACKET:
        return False
    start = 0 if data[0] == 0x47 else data.find(b"\x47")
    if start < 0:
        return False
    for offset in range(start, len(data) - (_TS_PACKET - 1), _TS_PACKET):
        if data[offset] != 0x47:
            continue
        packet = data[offset:offset + _TS_PACKET]
        if packet_random_access(packet):
            return True
        if not (packet[1] & 0x40):
            continue
        for stream_type in (0x1B, 0x24, 0x01, 0x02):
            if starts_keyframe(packet, stream_type):
                return True
    return False


def _warm_join(channel_id):
    """True when this channel keeps a picture in the buffer between viewers."""
    from ...warm_channels import channel_stays_open

    return channel_stays_open(channel_id)


def _latest_picture_index(buffer):
    """Newest buffered chunk that already contains a picture, or None."""
    head = getattr(buffer, "index", 0) or 0
    if head <= 0 or not hasattr(buffer, "_get_chunks_exact_indexed"):
        return None
    lookback = 6
    start = max(0, head - lookback)
    try:
        indexed = buffer._get_chunks_exact_indexed(start, head - start)
    except Exception:
        return None
    if not indexed:
        return None
    for index, data in reversed(indexed):
        if _chunk_opens_picture(data):
            return index
    return None


class StreamGenerator:
    """
    Handles generating streams for clients, including initialization,
    data delivery, and cleanup.
    """

    def __init__(
        self,
        channel_id,
        client_id,
        client_ip,
        client_user_agent,
        channel_initializing=False,
        user=None,
        buffer=None,
        channel_name=None,
    ):
        """
        Initialize the stream generator with client and channel details.

        Args:
            channel_id: The UUID of the channel to stream
            client_id: Unique ID for this client connection
            client_ip: Client's IP address
            client_user_agent: User agent string from client
            channel_initializing: Whether the channel is still initializing
            user: Authenticated user making the request
            buffer: Source StreamBuffer to read from. Resolved via ProxyServer.get_buffer()
                    before construction; passed in so the generator is buffer-agnostic.
            channel_name: Optional display name (avoids ORM during construction)
        """
        self.channel_id = channel_id
        self.client_id = client_id
        self.client_ip = client_ip
        self.client_user_agent = client_user_agent
        self.channel_initializing = channel_initializing
        self.user = user
        self._source_buffer = buffer
        self.channel_name = resolve_channel_display_name(channel_id, channel_name=channel_name)

        self.stream_start_time = time.time()
        self.bytes_sent = 0
        self.chunks_sent = 0
        self.local_index = 0
        self.consecutive_empty = 0

        self.last_stats_time = time.time()
        self.last_stats_bytes = 0
        self.current_rate = 0.0

        self.last_ttl_refresh = time.time()
        self.ttl_refresh_interval = 3

        self.last_stats_write = 0.0
        self.stats_write_interval = 1.0

        self.proxy_server = None

        self._last_health_check_time = 0.0
        self._last_health_check_result = False
        self._health_check_interval = 2.0

        self._last_resource_check_time = 0.0
        self._resource_check_interval = 1.0

    def generate(self):
        """
        Generator function that produces the stream content for the client.
        Handles initialization state, data delivery, and client disconnection.

        Yields:
            bytes: Chunks of TS stream data
        """
        self.stream_start_time = time.time()
        self.bytes_sent = 0
        self.chunks_sent = 0
        self._last_picture_at = None
        self._spinner_started_at = self.stream_start_time

        try:
            logger.info(f"[{self.client_id}] Stream generator started, channel_ready={not self.channel_initializing}")

            if self.channel_initializing:
                channel_ready = yield from self._wait_for_initialization()
                if not channel_ready:
                    return

            logger.info(f"[{self.client_id}] Channel {self.channel_id} ready, starting normal streaming")

            self.stream_start_time = time.time()

            if not self._setup_streaming():
                return

            try:
                log_system_event(
                    'client_connect',
                    channel_id=self.channel_id,
                    channel_name=self.channel_name,
                    client_ip=self.client_ip,
                    client_id=self.client_id,
                    user_agent=self.client_user_agent[:100] if self.client_user_agent else None,
                    username=self.user.username if self.user else None
                )
            except Exception as e:
                logger.error(f"Could not log client connect event: {e}")

            self._stall_stop = False
            stall_watch = gevent.spawn(self._watch_client_stall)
            try:
                for chunk in self._stream_data_generator():
                    yield chunk
            finally:
                self._stall_stop = True
                stall_watch.kill(block=False)

        except Exception as e:
            logger.error(f"[{self.client_id}] Stream error: {e}", exc_info=True)
        finally:
            self._stall_stop = True
            self._cleanup()

    def _init_wait_abort_reason(self, proxy_server, initialization_start):
        """Return a reason string when init wait should end early, else None."""
        from ...services.channel_service import ChannelService

        if ChannelService.is_channel_teardown_active(self.channel_id):
            return "stopping"

        client_mgr = proxy_server.client_managers.get(self.channel_id)
        if client_mgr is not None:
            if self.client_id not in client_mgr.clients:
                return "client_gone"
        elif proxy_server.redis_client:
            client_key = RedisKeys.client_metadata(self.channel_id, self.client_id)
            if not proxy_server.redis_client.exists(client_key):
                total = proxy_server.redis_client.scard(RedisKeys.clients(self.channel_id)) or 0
                if total == 0:
                    return "client_gone"

        elapsed = time.time() - initialization_start
        init_grace_period = ConfigHelper.channel_init_grace_period()
        if elapsed < init_grace_period or not proxy_server.redis_client:
            return None

        metadata_key = RedisKeys.channel_metadata(self.channel_id)
        state_raw = proxy_server.redis_client.hget(metadata_key, 'state')
        if not state_raw:
            return None

        state = state_raw.decode() if isinstance(state_raw, bytes) else state_raw
        if state not in ('connecting', 'initializing', 'buffering'):
            return None

        buffer = proxy_server.stream_buffers.get(self.channel_id)
        if buffer is not None and buffer.index > 0:
            return None

        if proxy_server.redis_client.get(RedisKeys.last_data(self.channel_id)):
            return None

        return "stalled"

    def _wait_for_initialization(self):
        initialization_start = time.time()
        max_init_wait = ConfigHelper.client_wait_timeout()
        proxy_server = ProxyServer.get_instance()

        while time.time() - initialization_start < max_init_wait:
            abort_reason = self._init_wait_abort_reason(proxy_server, initialization_start)
            if abort_reason == "stopping":
                logger.error(
                    f"[{self.client_id}] Channel {self.channel_id} teardown active during initialization"
                )
                yield create_ts_packet('error', "Error: Channel is stopping")
                return False
            if abort_reason == "client_gone":
                logger.info(
                    f"[{self.client_id}] Client disconnected during initialization wait, aborting"
                )
                yield create_ts_packet('error', "Error: Client disconnected")
                return False
            if abort_reason == "stalled":
                logger.warning(
                    f"[{self.client_id}] Channel {self.channel_id} stalled in connecting state "
                    f"with no buffer data after "
                    f"{ConfigHelper.channel_init_grace_period()}s, aborting init wait"
                )
                yield create_ts_packet('error', "Error: Connection stalled")
                return False

            if proxy_server.redis_client:
                metadata_key = RedisKeys.channel_metadata(self.channel_id)
                metadata = proxy_server.redis_client.hgetall(metadata_key)

                if metadata and 'state' in metadata:
                    state = metadata['state']
                    if state in ['waiting_for_clients', 'active']:
                        logger.info(f"[{self.client_id}] Channel {self.channel_id} now ready (state={state})")
                        return True
                    elif state in ['error', 'stopped', 'stopping']:
                        error_message = metadata.get('error_message', 'Unknown error')
                        logger.error(f"[{self.client_id}] Channel {self.channel_id} in error state: {state}, message: {error_message}")
                        yield create_ts_packet('error', f"Error: {error_message}")
                        return False

                stop_key = RedisKeys.channel_stopping(self.channel_id)
                if proxy_server.redis_client.exists(stop_key):
                    logger.error(f"[{self.client_id}] Channel {self.channel_id} stopping flag detected during initialization")
                    yield create_ts_packet('error', "Error: Channel is stopping")
                    return False

            self._release_stuck_spinner()
            gevent.sleep(0.1)

        logger.warning(f"[{self.client_id}] Timed out waiting for initialization")
        yield create_ts_packet('error', "Error: Initialization timeout")
        return False

    def _setup_streaming(self):
        """Setup streaming parameters and check resources."""
        proxy_server = ProxyServer.get_instance()

        buffer = self._source_buffer
        stream_manager = proxy_server.stream_managers.get(self.channel_id)

        if not buffer:
            logger.error(f"[{self.client_id}] No buffer found for channel {self.channel_id}")
            return False

        behind_seconds = ConfigHelper.new_client_behind_seconds()
        current_buffer_index = buffer.index
        picture_index = _latest_picture_index(buffer) if _warm_join(self.channel_id) else None

        if picture_index is not None:
            self.local_index = max(0, picture_index - 1)
            logger.info(
                f"[{self.client_id}] Starting at a picture already in the buffer: "
                f"index {picture_index} (buffer head at {current_buffer_index})"
            )
        elif behind_seconds > 0:
            time_index = buffer.find_chunk_index_by_time(behind_seconds)
            if time_index is not None:
                self.local_index = max(0, time_index)
                logger.info(
                    f"[{self.client_id}] Time-based positioning: "
                    f"{behind_seconds}s behind -> index {self.local_index} "
                    f"(buffer head at {current_buffer_index})"
                )
            else:
                oldest = buffer.find_oldest_available_chunk(0)
                if oldest is not None:
                    self.local_index = max(0, oldest)
                    logger.info(
                        f"[{self.client_id}] Buffer shorter than {behind_seconds}s, "
                        f"starting at oldest available chunk {self.local_index} "
                        f"(buffer head at {current_buffer_index})"
                    )
                else:
                    self.local_index = current_buffer_index
                    logger.info(
                        f"[{self.client_id}] No timestamp data, starting at live: "
                        f"index {self.local_index} (buffer head at {current_buffer_index})"
                    )
        else:
            self.local_index = current_buffer_index
            logger.info(
                f"[{self.client_id}] Starting at live (behind_seconds=0): "
                f"index {self.local_index} (buffer head at {current_buffer_index})"
            )

        self.proxy_server = proxy_server
        self.buffer = buffer
        self.stream_manager = stream_manager
        self.last_yield_time = time.time()
        self.empty_reads = 0
        self.consecutive_empty = 0
        self.is_owner_worker = proxy_server.am_i_owner(self.channel_id) if hasattr(proxy_server, 'am_i_owner') else True

        logger.info(f"[{self.client_id}] Starting stream at index {self.local_index} (buffer at {buffer.index})")
        return True

    def _stream_data_generator(self):
        """Generate stream data chunks based on buffer contents."""
        keepalive_start_time = None

        while True:
            if not self._check_resources():
                break

            chunks, next_index = self.buffer.get_optimized_client_data(self.local_index)

            if chunks:
                keepalive_start_time = None
                if any(_chunk_opens_picture(chunk) for chunk in chunks):
                    self._last_picture_at = time.time()
                else:
                    self._release_stuck_spinner()
                yield from self._process_chunks(chunks, next_index)
                self.local_index = next_index
                self.last_yield_time = time.time()
                self.empty_reads = 0
                self.consecutive_empty = 0
            else:
                self.empty_reads += 1
                self.consecutive_empty += 1

                chunks_behind = self.buffer.index - self.local_index
                if chunks_behind > 0:
                    new_index = self.buffer.find_oldest_available_chunk(self.local_index)

                    if new_index is not None:
                        skipped = new_index - self.local_index
                        logger.warning(
                            f"[{self.client_id}] Next chunk expired (index {self.local_index + 1}), "
                            f"jumping to oldest available: {new_index + 1} "
                            f"(skipped {skipped} chunks, buffer head at {self.buffer.index})"
                        )
                        self.local_index = new_index
                    else:
                        initial_behind = ConfigHelper.initial_behind_chunks()
                        new_index = max(self.local_index, self.buffer.index - initial_behind)
                        logger.warning(
                            f"[{self.client_id}] No chunks available in buffer, "
                            f"jumping to near buffer head: {new_index} "
                            f"(buffer head at {self.buffer.index})"
                        )
                        self.local_index = new_index

                    self.consecutive_empty = 0
                    continue

                if self._should_send_keepalive(self.local_index):
                    if keepalive_start_time is None:
                        keepalive_start_time = time.time()

                    max_keepalive = getattr(Config, 'MAX_KEEPALIVE_DURATION', 300)
                    if time.time() - keepalive_start_time > max_keepalive:
                        logger.warning(
                            f"[{self.client_id}] Keepalive duration exceeded {max_keepalive}s "
                            f"with no stream recovery, disconnecting"
                        )
                        break

                    keepalive_packet = create_ts_packet('keepalive')
                    logger.debug(f"[{self.client_id}] Sending keepalive packet while waiting at buffer head")
                    yield keepalive_packet
                    self.bytes_sent += len(keepalive_packet)
                    self.last_yield_time = time.time()
                    self.consecutive_empty = 0
                    proxy_server = ProxyServer.get_instance()
                    if proxy_server and proxy_server.redis_client:
                        client_key = RedisKeys.client_metadata(self.channel_id, self.client_id)
                        proxy_server.redis_client.hset(client_key, "last_active", str(time.time()))
                    gevent.sleep(Config.KEEPALIVE_INTERVAL)
                    self._release_stuck_spinner()
                else:
                    sleep_time = min(0.1 * self.consecutive_empty, 1.0)
                    gevent.sleep(sleep_time)
                    self._release_stuck_spinner()

                if self.empty_reads % 50 == 0:
                    stream_status = "healthy" if (self.stream_manager and self.stream_manager.healthy) else "unknown"
                    logger.debug(f"[{self.client_id}] Waiting for chunks beyond {self.local_index} for channel: {self.channel_id} (buffer at {self.buffer.index}, stream: {stream_status})")

                if self._is_ghost_client(self.local_index):
                    logger.warning(f"[{self.client_id}] Possible ghost client: buffer has advanced {self.buffer.index - self.local_index} chunks ahead but client stuck at {self.local_index}")
                    break

                if self._is_timeout():
                    break

    def _check_resources(self):
        """Check if required resources still exist."""
        proxy_server = self.proxy_server or ProxyServer.get_instance()
        if self.buffer is None:
            logger.info(f"[{self.client_id}] Channel buffer no longer exists, terminating stream")
            return False

        if self.channel_id not in proxy_server.client_managers:
            logger.info(f"[{self.client_id}] Client manager no longer exists, terminating stream")
            return False

        client_manager = proxy_server.client_managers[self.channel_id]
        if self.client_id not in client_manager.clients:
            logger.info(f"[{self.client_id}] Client no longer in client manager, terminating stream")
            return False

        if not proxy_server.redis_client:
            return True

        now = time.time()
        if now - self._last_resource_check_time < self._resource_check_interval:
            return True

        self._last_resource_check_time = now

        stop_key = RedisKeys.channel_stopping(self.channel_id)
        if proxy_server.redis_client.exists(stop_key):
            logger.info(f"[{self.client_id}] Detected channel stop signal, terminating stream")
            return False

        metadata_key = RedisKeys.channel_metadata(self.channel_id)
        metadata = proxy_server.redis_client.hgetall(metadata_key)
        if metadata and 'state' in metadata:
            state = metadata['state']
            if state in ['error', 'stopped', 'stopping']:
                logger.info(f"[{self.client_id}] Channel in {state} state, terminating stream")
                return False

        client_stop_key = RedisKeys.client_stop(self.channel_id, self.client_id)
        if proxy_server.redis_client.exists(client_stop_key):
            logger.info(f"[{self.client_id}] Detected client stop signal, terminating stream")
            return False

        return True

    def _process_chunks(self, chunks, next_index):
        """Process and yield chunks to the client."""
        total_size = sum(len(c) for c in chunks)
        logger.debug(f"[{self.client_id}] Retrieved {len(chunks)} chunks ({total_size} bytes) from index {self.local_index+1} to {next_index}")
        proxy_server = self.proxy_server or ProxyServer.get_instance()

        for chunk in chunks:
            try:
                yield chunk
                self.bytes_sent += len(chunk)
                self.chunks_sent += 1
                logger.debug(f"[{self.client_id}] Sent chunk {self.chunks_sent} ({len(chunk)} bytes) for channel {self.channel_id} to client")

                current_time = time.time()

                elapsed_total = current_time - self.stream_start_time
                avg_rate = self.bytes_sent / elapsed_total / 1024 if elapsed_total > 0 else 0

                elapsed_current = current_time - self.last_stats_time
                bytes_since_last = self.bytes_sent - self.last_stats_bytes

                if elapsed_current > 0:
                    self.current_rate = bytes_since_last / elapsed_current / 1024

                self.last_stats_time = current_time
                self.last_stats_bytes = self.bytes_sent
                if self.chunks_sent % 10 == 0:
                    logger.debug(f"[{self.client_id}] Stats: {self.chunks_sent} chunks, {self.bytes_sent/1024:.1f} KB, "
                                f"avg: {avg_rate:.1f} KB/s, current: {self.current_rate:.1f} KB/s")

                if proxy_server.redis_client and (current_time - self.last_stats_write) >= self.stats_write_interval:
                    try:
                        self.last_stats_write = current_time
                        client_key = RedisKeys.client_metadata(self.channel_id, self.client_id)
                        stats = {
                            ChannelMetadataField.CHUNKS_SENT: str(self.chunks_sent),
                            ChannelMetadataField.BYTES_SENT: str(self.bytes_sent),
                            ChannelMetadataField.AVG_RATE_KBPS: str(round(avg_rate, 1)),
                            ChannelMetadataField.CURRENT_RATE_KBPS: str(round(self.current_rate, 1)),
                            ChannelMetadataField.STATS_UPDATED_AT: str(current_time),
                            "last_active": str(current_time)
                        }
                        proxy_server.redis_client.hset(client_key, mapping=stats)

                        if current_time - self.last_ttl_refresh > self.ttl_refresh_interval:
                            try:
                                proxy_server.redis_client.expire(client_key, Config.CLIENT_RECORD_TTL)
                                client_set_key = f"live:channel:{self.channel_id}:clients"
                                proxy_server.redis_client.expire(client_set_key, Config.CLIENT_RECORD_TTL)
                                self.last_ttl_refresh = current_time
                                logger.debug(f"[{self.client_id}] Refreshed client TTL (active streaming)")
                            except Exception as ttl_error:
                                logger.debug(f"[{self.client_id}] Failed to refresh TTL: {ttl_error}")
                    except Exception as e:
                        logger.warning(f"[{self.client_id}] Failed to store stats in Redis: {e}")

            except Exception as e:
                logger.error(f"[{self.client_id}] Error sending chunk to client: {e}")
                raise

    def _viewer(self):
        user = self.user
        agent = self.client_user_agent or ""
        return {
            "username": user.username if user else None,
            "client_ip": self.client_ip,
            "user_agent": agent[:120] or None,
        }

    def _watch_client_stall(self):
        """Log when the player stops reading after a picture is already waiting.

        The generator only advances when the player reads. If chunks are
        sitting in the buffer and nothing has been pulled for a few seconds,
        the spinner is on the player or the viewer's link, not the provider.
        """
        announced = False
        while not getattr(self, "_stall_stop", False):
            gevent.sleep(1)
            try:
                if not self._last_picture_at or self.buffer is None:
                    announced = False
                    continue
                idle = time.time() - (self.last_yield_time or 0)
                behind = self.buffer.index - self.local_index
                if idle < 3 or behind < 1:
                    announced = False
                    continue
                if announced:
                    continue
                announced = True
                viewer = self._viewer()
                logger.warning(
                    f"[{self.client_id}] {viewer['username'] or viewer['client_ip'] or 'viewer'} "
                    f"stopped reading on channel {self.channel_id}: "
                    f"a picture is ready and {behind} chunks are waiting, unread for {idle:.1f}s"
                )
                log_system_event(
                    'channel_buffering',
                    channel_id=self.channel_id,
                    channel_name=self.channel_name,
                    side='client',
                    detail='player stopped reading while a picture was waiting',
                    vpn=(
                        "VPN on this viewer's connection is worth a test. "
                        "The server had a picture and the player stopped reading it."
                    ),
                    idle_seconds=round(idle, 1),
                    chunks_waiting=behind,
                    viewers=[viewer],
                    username=viewer["username"],
                    client_ip=viewer["client_ip"],
                    user_agent=viewer["user_agent"],
                )
            except Exception as e:
                logger.error(f"[{self.client_id}] Could not record client stall: {e}")

    def _release_stuck_spinner(self):
        """Move to the next city when the player still has no picture.

        The blue circle stays up until a keyframe arrives. Bytes and keepalive
        packets do not clear it, and the no-data timer never fires. This uses
        the same 3 second startup timeout and keeps the viewer's connection.
        """
        if self._last_picture_at:
            return
        now = time.time()
        anchor = getattr(self, "_spinner_started_at", None)
        if not anchor:
            return
        limit = ConfigHelper.stream_startup_timeout()
        if now - anchor <= limit:
            return
        manager = self.stream_manager
        if manager is None:
            proxy_server = self.proxy_server or ProxyServer.get_instance()
            manager = proxy_server.stream_managers.get(self.channel_id) if proxy_server else None
            self.stream_manager = manager
        if manager is None or not getattr(manager, "running", False):
            return
        if manager.url_switching or manager.needs_stream_switch:
            self._spinner_started_at = now
            return
        logger.warning(
            f"[{self.client_id}] No picture for {now - anchor:.1f}s on channel "
            f"{self.channel_id}, switching to the next stream"
        )
        manager._switch_reason = "no picture"
        manager._switch_had_picture = False
        manager._switch_viewer = self._viewer()
        manager.needs_stream_switch = True
        self._spinner_started_at = now

    def _should_send_keepalive(self, local_index):
        """Determine if a keepalive packet should be sent."""
        at_buffer_head = local_index >= self.buffer.index
        if not at_buffer_head or self.consecutive_empty < 5:
            return False

        if self.stream_manager is not None:
            return not self.stream_manager.healthy
        else:
            now = time.time()
            if now - self._last_health_check_time < self._health_check_interval:
                return self._last_health_check_result
            try:
                proxy_server = self.proxy_server or ProxyServer.get_instance()
                if proxy_server.redis_client:
                    raw = proxy_server.redis_client.get(RedisKeys.last_data(self.channel_id))
                    if raw:
                        age = now - float(raw)
                        timeout_threshold = ConfigHelper.connection_timeout()
                        result = age >= timeout_threshold
                    else:
                        result = True
                    self._last_health_check_time = now
                    self._last_health_check_result = result
                    return result
            except Exception:
                pass
            return False

    def _is_ghost_client(self, local_index):
        """Check if this appears to be a ghost client (stuck but buffer advancing)."""
        return self.consecutive_empty > 100 and self.buffer.index > local_index + 50

    def _is_timeout(self):
        """Check if the stream has timed out."""
        stream_timeout = ConfigHelper.stream_timeout()
        failover_grace_period = ConfigHelper.failover_grace_period()
        total_timeout = stream_timeout + failover_grace_period

        if time.time() - self.last_yield_time > total_timeout:
            if self.stream_manager and not self.stream_manager.healthy:
                if (hasattr(self.stream_manager, 'url_switching') and self.stream_manager.url_switching):
                    logger.info(f"[{self.client_id}] Stream switching in progress, giving more time")
                    return False

                logger.warning(f"[{self.client_id}] No data for {total_timeout}s and stream unhealthy, disconnecting")
                return True
            elif not self.is_owner_worker and self.consecutive_empty > 100:
                logger.warning(f"[{self.client_id}] Non-owner worker with no data for {total_timeout}s, disconnecting")
                return True
        return False

    def _cleanup(self):
        """Clean up resources and report final statistics."""
        try:
            elapsed = time.time() - self.stream_start_time
            local_clients = 0
            total_clients = 0
            proxy_server = ProxyServer.get_instance()

            stream_released = False
            if proxy_server.redis_client:
                try:
                    if self.channel_id in proxy_server.client_managers:
                        client_count = proxy_server.client_managers[self.channel_id].get_total_client_count()
                        if (
                            client_count <= 1
                            and ConfigHelper.channel_shutdown_delay() <= 0
                            and not _warm_join(self.channel_id)
                        ):
                            try:
                                from ...url_utils import release_worker_stream

                                stream_released = release_worker_stream(self.channel_id)
                                if stream_released:
                                    logger.debug(f"[{self.client_id}] Released stream for channel {self.channel_id}")
                                else:
                                    logger.warning(f"[{self.client_id}] release_stream found no keys for channel {self.channel_id}")
                            except Exception as e:
                                logger.error(f"[{self.client_id}] Error releasing stream for channel {self.channel_id}: {e}")
                except Exception as e:
                    logger.error(f"[{self.client_id}] Error checking stream data for release: {e}")

            if self.channel_id in proxy_server.client_managers:
                client_manager = proxy_server.client_managers[self.channel_id]
                if self.client_id in client_manager.clients:
                    local_clients = client_manager.remove_client(self.client_id)
                else:
                    local_clients = client_manager.get_client_count()
                total_clients = client_manager.get_total_client_count()
                logger.info(f"[{self.client_id}] Disconnected after {elapsed:.2f}s (local: {local_clients}, total: {total_clients})")

                try:
                    log_system_event(
                        'client_disconnect',
                        channel_id=self.channel_id,
                        channel_name=self.channel_name,
                        client_ip=self.client_ip,
                        client_id=self.client_id,
                        user_agent=self.client_user_agent[:100] if self.client_user_agent else None,
                        duration=round(elapsed, 2),
                        bytes_sent=self.bytes_sent,
                        username=self.user.username if self.user else None
                    )
                except Exception as e:
                    logger.error(f"Could not log client disconnect event: {e}")
        finally:
            close_old_connections()


def create_stream_generator(
    channel_id,
    client_id,
    client_ip,
    client_user_agent,
    channel_initializing=False,
    user=None,
    buffer=None,
    channel_name=None,
):
    """
    Factory function to create a new stream generator.
    Returns a function that can be passed to StreamingHttpResponse.
    """
    generator = StreamGenerator(
        channel_id,
        client_id,
        client_ip,
        client_user_agent,
        channel_initializing,
        user=user,
        buffer=buffer,
        channel_name=channel_name,
    )
    return generator.generate
