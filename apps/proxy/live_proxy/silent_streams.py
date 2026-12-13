"""Remember a provider feed that sent no picture.

A player that reconnects during failover starts the ladder over. Feeds that
just stayed silent are skipped for a short time so the next open begins on
the following backup. If every feed was silent, the ladder is tried again
from the first one.
"""

from __future__ import annotations

SILENT_SECONDS = 90


def silent_key(channel_id, stream_id):
    return f"channel_silent:{channel_id}:{stream_id}"


def remember_silent_stream(channel_id, stream_id, redis_client=None):
    """Keep this feed out of the next opens for SILENT_SECONDS."""
    if not channel_id or stream_id is None:
        return
    try:
        if redis_client is None:
            from core.utils import RedisClient

            redis_client = RedisClient.get_client()
        redis_client.set(silent_key(channel_id, stream_id), "1", ex=SILENT_SECONDS)
    except Exception:
        return


def silent_stream_ids(redis_client, channel_id, stream_ids):
    """Stream ids marked silent. Empty when Redis cannot be read."""
    if redis_client is None or not channel_id or not stream_ids:
        return set()
    try:
        values = redis_client.mget([silent_key(channel_id, stream_id) for stream_id in stream_ids])
    except Exception:
        return set()
    return {stream_id for stream_id, value in zip(stream_ids, values or []) if value}


def prefer_streams(streams, silent_ids):
    """Streams to try, skipping ones that just sent nothing.

    When every stream is in ``silent_ids``, the original list is returned so
    playback is still attempted.
    """
    ordered = list(streams)
    if not silent_ids:
        return ordered
    preferred = [stream for stream in ordered if _stream_id(stream) not in silent_ids]
    return preferred or ordered


def _stream_id(stream):
    return stream.id if hasattr(stream, "id") else stream
