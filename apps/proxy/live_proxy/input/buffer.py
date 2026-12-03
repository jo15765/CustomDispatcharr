"""Buffer management for TS streams"""

import threading
import time
from ..discontinuity_sidecar import DiscontinuitySidecarMixin
from ..psi_scan import PsiScanCache
from ..redis_keys import RedisKeys
from ..config_helper import ConfigHelper
from ..constants import TS_PACKET_SIZE
from .ts_discontinuity import stamp_first_packet_per_pid
from ..utils import get_logger
import gevent.event
import gevent

logger = get_logger()


class StreamBuffer(DiscontinuitySidecarMixin):
    """Manages stream data buffering with optimized chunk storage"""

    def __init__(self, channel_id=None, redis_client=None,
                 buffer_index_key=None, buffer_chunk_prefix=None, chunk_timestamps_key=None,
                 discontinuities_key=None):
        self.channel_id = channel_id
        self.redis_client = redis_client
        self.lock = threading.Lock()
        self.index = 0
        self.TS_PACKET_SIZE = TS_PACKET_SIZE

        self.buffer_index_key = buffer_index_key or (RedisKeys.buffer_index(channel_id) if channel_id else "")
        self.buffer_prefix = buffer_chunk_prefix or (RedisKeys.buffer_chunk_prefix(channel_id) if channel_id else "")

        self.chunk_ttl = ConfigHelper.redis_chunk_ttl()

        self.psi_scan_cache = PsiScanCache()

        if self.redis_client and channel_id:
            try:
                current_index = self.redis_client.get(self.buffer_index_key)
                if current_index:
                    self.index = int(current_index)
                    logger.info(f"Initialized buffer from Redis with index {self.index}")
            except Exception as e:
                logger.error(f"Error initializing buffer from Redis: {e}")

        self._write_buffer = bytearray()
        self.target_chunk_size = ConfigHelper.get('BUFFER_CHUNK_SIZE', TS_PACKET_SIZE * 5644)

        self.chunk_timestamps_key = chunk_timestamps_key or (RedisKeys.chunk_timestamps(channel_id) if channel_id else "")
        if discontinuities_key is not None:
            self.discontinuities_key = discontinuities_key
        elif channel_id and buffer_index_key is None:
            self.discontinuities_key = RedisKeys.buffer_discontinuities(channel_id)
        else:
            self.discontinuities_key = ""

        self._disc_stamp_active = False
        self._disc_stamped_pids = set()
        self._disc_mark_index = 0

        if self.redis_client:
            self._find_oldest_chunk_sha = self.redis_client.register_script(
                self._FIND_OLDEST_CHUNK_LUA
            )
            self._find_chunk_by_time_sha = self.redis_client.register_script(
                self._FIND_CHUNK_BY_TIME_LUA
            )
        else:
            self._find_oldest_chunk_sha = None
            self._find_chunk_by_time_sha = None

        self.stopping = False
        self.fill_timers = []
        self.chunk_available = gevent.event.Event()

    def add_chunk(self, chunk):
        """Add data with optimized Redis storage and TS packet alignment"""
        if not chunk or self.stopping:
            return False

        try:
            if not hasattr(self, '_partial_packet'):
                self._partial_packet = bytearray()

            writes_done = 0
            with self.lock:
                combined_data = bytearray(self._partial_packet) + bytearray(chunk)

                complete_packets_size = (len(combined_data) // self.TS_PACKET_SIZE) * self.TS_PACKET_SIZE

                if complete_packets_size == 0:
                    self._partial_packet = combined_data
                    return True

                complete_packets = bytes(combined_data[:complete_packets_size])
                self._partial_packet = bytearray(combined_data[complete_packets_size:])

                if self._disc_stamp_active:
                    complete_packets, _ = stamp_first_packet_per_pid(
                        complete_packets, self._disc_stamped_pids
                    )

                self._write_buffer.extend(complete_packets)

                while len(self._write_buffer) >= self.target_chunk_size:
                    chunk_data = bytes(self._write_buffer[:self.target_chunk_size])
                    del self._write_buffer[:self.target_chunk_size]
                    if self._write_chunk_unlocked(chunk_data):
                        writes_done += 1

            if writes_done > 0:
                logger.debug(f"Added {writes_done} chunks ({self.target_chunk_size} bytes each) to Redis for channel {self.channel_id} at index {self.index}")

            self.chunk_available.set()
            self.chunk_available.clear()

            return True

        except Exception as e:
            logger.error(f"Error adding chunk to buffer: {e}")
            return False

    def _write_chunk_unlocked(self, chunk_data):
        """Write one packet-aligned chunk to Redis. Caller must hold self.lock.

        Index is chosen locally and published only after the chunk write
        succeeds. A prior INCR-first approach could burn an index when the
        subsequent pipeline failed, leaving a permanent hole that every
        positional reader (TS / fMP4 / HLS / profile) treats as contiguous.
        Single-writer under self.lock, so local self.index + 1 is safe.
        """
        if not chunk_data or not self.redis_client:
            return False
        chunk_index = self.index + 1
        chunk_key = f"{self.buffer_prefix}{chunk_index}"

        pipe = self.redis_client.pipeline(transaction=False)
        pipe.setex(chunk_key, self.chunk_ttl, bytes(chunk_data))
        pipe.set(self.buffer_index_key, chunk_index)

        if self.chunk_timestamps_key:
            now = time.time()
            pipe.zadd(self.chunk_timestamps_key, {str(chunk_index): now})
            pipe.zremrangebyscore(self.chunk_timestamps_key, '-inf', now - self.chunk_ttl)
            pipe.expire(self.chunk_timestamps_key, self.chunk_ttl)

        try:
            pipe.execute()
        except Exception as e:
            logger.error(
                f"Failed to write buffer chunk {chunk_index} for channel "
                f"{self.channel_id}: {e}"
            )
            return False

        self.index = chunk_index

        if self._disc_stamp_active and chunk_index > self._disc_mark_index:
            self._disc_stamp_active = False

        return True

    def mark_discontinuity(self):
        """
        Close out the old source in Redis and arm discontinuity handling for
        the next source.

        1. Flush any complete packets still in the write buffer so the last
           old-source Redis chunk ends cleanly.
        2. Drop a trailing partial packet (cannot form a valid TS packet).
        3. Record the next chunk index in the discontinuities sidecar so
           consumers (HLS) can cut before reading it.
        4. Arm in-band stamping: the first packet of each PID in the new
           source gets discontinuity_indicator=1 (ISO 13818-1 / FFmpeg
           initial_discontinuity).

        Must be called after the old input is closed and before new bytes
        are written.
        """
        try:
            with self.lock:
                flushed = self._flush_write_buffer_unlocked()
                if hasattr(self, '_partial_packet'):
                    self._partial_packet = bytearray()

                self._disc_mark_index = self.index
                next_index = self.index + 1
                self._disc_stamp_active = True
                self._disc_stamped_pids = set()
                self._record_discontinuity_unlocked(next_index)

            if flushed:
                self.chunk_available.set()
                self.chunk_available.clear()
            logger.debug(
                f"Marked stream discontinuity for channel {self.channel_id} "
                f"at buffer index {next_index} (flushed={flushed})"
            )
            return next_index
        except Exception as e:
            logger.error(
                f"Error marking discontinuity for channel {self.channel_id}: {e}",
                exc_info=True,
            )
            return None

    def _flush_write_buffer_unlocked(self):
        """Write any pending complete packets even if under target_chunk_size."""
        if not self._write_buffer:
            return False
        aligned = len(self._write_buffer) - (len(self._write_buffer) % self.TS_PACKET_SIZE)
        if aligned <= 0:
            self._write_buffer = bytearray()
            return False
        chunk_data = bytes(self._write_buffer[:aligned])
        self._write_buffer = bytearray(self._write_buffer[aligned:])
        return self._write_chunk_unlocked(chunk_data)

    def reset_buffer_position(self):
        """
        Reset internal buffers for a clean stream transition (failover).

        Prefer mark_discontinuity() on URL switches: it flushes complete
        packets to Redis before clearing. This method remains for callers that
        only need to drop local leftovers (e.g. after mark_discontinuity already
        flushed). Without clearing _partial_packet, bytes from the old FFmpeg
        get concatenated with the first bytes from the new FFmpeg, creating
        corrupted TS packets that break audio decoder sync in the client.
        """
        try:
            with self.lock:
                old_write_size = len(self._write_buffer)
                old_partial_size = len(getattr(self, '_partial_packet', b''))

                self._write_buffer = bytearray()
                if hasattr(self, '_partial_packet'):
                    self._partial_packet = bytearray()

                if old_write_size > 0 or old_partial_size > 0:
                    logger.info(
                        f"Reset buffer position for channel {self.channel_id}: "
                        f"cleared {old_write_size} bytes from write buffer, "
                        f"{old_partial_size} bytes from partial packet"
                    )
                else:
                    logger.debug(
                        f"Reset buffer position for channel {self.channel_id}: "
                        f"buffers were already clean"
                    )
        except Exception as e:
            logger.error(
                f"Error resetting buffer position for channel {self.channel_id}: {e}"
            )

    def _get_chunks_exact_indexed(self, start_index, count):
        """Return [(redis_index, bytes), ...] for the chunks that still exist.

        Missing keys are omitted. The index is the real Redis chunk number, so
        a hole in the middle does not renumber the chunks that follow it.
        Returns None when the read failed, and an empty list when every
        requested key is absent or the range is past the buffer head.
        """
        try:
            if not self.redis_client:
                logger.error("Redis not available, cannot retrieve chunks")
                return None

            start_id = start_index + 1
            end_id = start_id + count

            current_index = int(self.redis_client.get(self.buffer_index_key) or 0)

            if start_id > current_index:
                return []

            end_id = min(end_id, current_index + 1)

            pipe = self.redis_client.pipeline()
            for idx in range(start_id, end_id):
                chunk_key = f"{self.buffer_prefix}{idx}"
                pipe.get(chunk_key)

            results = pipe.execute()

            indexed = [
                (idx, result)
                for idx, result in zip(range(start_id, end_id), results)
                if result is not None
            ]

            if indexed and indexed[-1][0] > self.index:
                self.index = indexed[-1][0]

            return indexed

        except Exception as e:
            logger.error(f"Error getting exact chunks: {e}", exc_info=True)
            return None

    def stop(self):
        """Stop the buffer and cancel all timers"""
        self.stopping = True

        timers_cancelled = 0
        for timer in list(self.fill_timers):
            try:
                if timer and not timer.dead:
                    timer.kill()
                    timers_cancelled += 1
            except Exception as e:
                logger.error(f"Error canceling timer: {e}")

        if timers_cancelled:
            logger.info(f"Cancelled {timers_cancelled} buffer timers for channel {self.channel_id}")

        self.fill_timers.clear()

        try:
            with self.lock:
                if hasattr(self, '_write_buffer') and len(self._write_buffer) > 0:
                    discarded = len(self._write_buffer)
                    self._write_buffer = bytearray()
                    if hasattr(self, '_partial_packet'):
                        self._partial_packet = bytearray()
                    logger.debug(
                        f"Discarded {discarded} bytes from local write buffer "
                        f"for channel {self.channel_id}"
                    )
        except Exception as e:
            logger.error(f"Error during buffer stop: {e}")

    def get_optimized_client_data(self, client_index):
        """Get optimal amount of data for client streaming based on position and target size."""
        indexed, new_index = self.get_optimized_client_data_indexed(client_index)
        return [data for _idx, data in indexed], new_index

    def get_optimized_client_data_indexed(self, client_index):
        """Same batch as get_optimized_client_data, with each chunk's Redis index.

        Returns ([(index, bytes), ...], new_index). ``new_index`` is the end of
        the requested range, including holes, so the caller does not read the
        same gap again. A first batch under about 1MB is followed by more
        batches until that target, the 2MB cap, the per-call chunk ceiling,
        or the buffer head.
        """
        MIN_CHUNKS = 3
        MAX_CHUNKS = 20
        MAX_CHUNKS_PER_CALL = 100
        TARGET_SIZE = 1024 * 1024
        MAX_SIZE = 2 * 1024 * 1024

        chunks_behind = self.index - client_index

        if chunks_behind <= MIN_CHUNKS:
            chunk_count = max(1, chunks_behind)
        elif chunks_behind <= MAX_CHUNKS:
            chunk_count = chunks_behind
        else:
            chunk_count = MAX_CHUNKS

        indexed = self._get_chunks_exact_indexed(client_index, chunk_count)
        if indexed is None:
            return [], client_index

        if not indexed and chunk_count > 3 and chunks_behind > 10:
            logger.debug(f"Chunks missing for client at index {client_index}, buffer at {self.index} ({chunks_behind} behind)")
            return [], client_index

        total_size = sum(len(c) for _idx, c in indexed)

        while (
            total_size < TARGET_SIZE
            and chunks_behind > chunk_count
            and chunk_count < MAX_CHUNKS_PER_CALL
        ):
            additional = min(
                MAX_CHUNKS,
                chunks_behind - chunk_count,
                MAX_CHUNKS_PER_CALL - chunk_count,
            )
            more_chunks = self._get_chunks_exact_indexed(
                client_index + chunk_count, additional
            )
            if more_chunks is None:
                break
            additional_size = sum(len(c) for _idx, c in more_chunks)
            if total_size + additional_size > MAX_SIZE:
                break
            indexed.extend(more_chunks)
            total_size += additional_size
            chunk_count += additional

        return indexed, client_index + chunk_count

    _FIND_OLDEST_CHUNK_LUA = """
    local prefix = ARGV[1]
    local low    = tonumber(ARGV[2])
    local high   = tonumber(ARGV[3])

    if redis.call('EXISTS', prefix .. high) == 0 then
        return -1
    end

    local result = high
    while low <= high do
        local mid = math.floor((low + high) / 2)
        if redis.call('EXISTS', prefix .. mid) == 1 then
            result = mid
            high = mid - 1
        else
            low = mid + 1
        end
    end
    return result
    """

    def find_oldest_available_chunk(self, client_index):
        """Find the oldest (lowest-index) chunk that still exists in Redis.

        Executes an atomic Lua binary search on the Redis server — one
        round-trip, ~log2(N) EXISTS calls, no TOCTOU between steps.

        The actual read attempt (get_optimized_client_data) is what
        authoritatively detects expiration; this method is best-effort
        positioning that self-corrects on the next iteration if the found
        chunk also expires before the client can read it.

        Args:
            client_index: The client's current local_index (last consumed chunk).

        Returns:
            int or None: The local_index value the client should jump to
                         (one before the first available chunk), or None if no
                         chunks are available at all.
        """
        if not self.redis_client:
            return None

        low = client_index + 1
        high = self.index

        if low > high:
            return None

        try:
            result = self._find_oldest_chunk_sha(
                args=[
                    self.buffer_prefix,
                    low,
                    high,
                ],
            )

            if result == -1:
                return None

            return int(result) - 1

        except Exception as e:
            logger.error(f"Error running find_oldest_chunk Lua script for channel {self.channel_id}: {e}")
            return None

    _FIND_CHUNK_BY_TIME_LUA = """
    local ts_key  = KEYS[1]
    local target  = tonumber(ARGV[1])

    -- ZREVRANGEBYSCORE returns members with score <= target, highest first.
    local result = redis.call('ZREVRANGEBYSCORE', ts_key, target, '-inf', 'LIMIT', 0, 1)
    if #result == 0 then
        return -1
    end
    return tonumber(result[1])
    """

    def find_chunk_index_by_time(self, seconds_behind):
        """Find the chunk index that was received approximately *seconds_behind*
        seconds ago.

        Uses an atomic Lua script against the chunk_timestamps sorted set so
        no data can expire between the lookup and the read.

        Returns:
            int or None: The chunk index to position the client at (this is
                         the *last consumed* convention, so the next read
                         starts at index+1).  None if no suitable chunk
                         exists.
        """
        if not self.redis_client or not self.chunk_timestamps_key:
            return None

        target_time = time.time() - seconds_behind

        try:
            result = self._find_chunk_by_time_sha(
                keys=[self.chunk_timestamps_key],
                args=[target_time],
            )
            if result is None or int(result) == -1:
                oldest = self.redis_client.zrange(self.chunk_timestamps_key, 0, 0)
                if oldest:
                    return max(0, int(oldest[0]) - 1)
                return None

            return max(0, int(result) - 1)

        except Exception as e:
            logger.error(f"Error in find_chunk_index_by_time for channel {self.channel_id}: {e}")
            return None

    def schedule_timer(self, delay, callback, *args, **kwargs):
        """Schedule a timer and track it for proper cleanup"""
        if self.stopping:
            return None

        timer = gevent.spawn_later(delay, callback, *args, **kwargs)
        self.fill_timers.append(timer)
        return timer
