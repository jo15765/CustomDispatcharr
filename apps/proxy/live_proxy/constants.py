"""
Constants used throughout the TS Proxy application.
Centralizing constants makes it easier to maintain and modify them.
"""

from apps.proxy.ts_psi import TS_PACKET_SIZE

REDIS_KEY_PREFIX = "live"
REDIS_TTL_DEFAULT = 3600
REDIS_TTL_SHORT = 60
REDIS_TTL_MEDIUM = 300

class ChannelState:
    INITIALIZING = "initializing"
    CONNECTING = "connecting"
    WAITING_FOR_CLIENTS = "waiting_for_clients"
    ACTIVE = "active"
    ERROR = "error"
    STOPPING = "stopping"
    STOPPED = "stopped"
    BUFFERING = "buffering"

    PRE_ACTIVE = frozenset([INITIALIZING, CONNECTING, BUFFERING, WAITING_FOR_CLIENTS])

    STARTUP = frozenset([INITIALIZING, CONNECTING, WAITING_FOR_CLIENTS])

class EventType:
    STREAM_SWITCH = "stream_switch"
    STREAM_SWITCHED = "stream_switched"
    CHANNEL_STOP = "channel_stop"
    CHANNEL_STOPPED = "channel_stopped"
    CLIENT_CONNECTED = "client_connected"
    CLIENT_DISCONNECTED = "client_disconnected"
    CLIENT_STOP = "client_stop"
    ENSURE_OUTPUT_FORMAT = "ensure_output_format"
    ENSURE_OUTPUT_PROFILE = "ensure_output_profile"
    HLS_PLAYLIST_READY = "hls_playlist_ready"

class StreamType:
    HLS = "hls"
    RTSP = "rtsp"
    UDP = "udp"
    TS = "ts"
    UNKNOWN = "unknown"

class ChannelMetadataField:
    URL = "url"
    USER_AGENT = "user_agent"
    STATE = "state"
    OWNER = "owner"
    STREAM_ID = "stream_id"
    CHANNEL_NAME = "channel_name"
    STREAM_NAME = "stream_name"
    CHANNEL_ID = "channel_id"
    CHANNEL_UUID = "channel_uuid"
    LOGO_ID = "logo_id"

    STREAM_PROFILE = "stream_profile"
    M3U_PROFILE = "m3u_profile"

    ERROR_MESSAGE = "error_message"
    ERROR_TIME = "error_time"
    STATE_CHANGED_AT = "state_changed_at"
    INIT_TIME = "init_time"
    CONNECTION_READY_TIME = "connection_ready_time"

    BUFFER_CHUNKS = "buffer_chunks"
    TOTAL_BYTES = "total_bytes"

    STREAM_SWITCH_TIME = "stream_switch_time"
    STREAM_SWITCH_REASON = "stream_switch_reason"

    FFMPEG_SPEED = "ffmpeg_speed"
    FFMPEG_FPS = "ffmpeg_fps"
    ACTUAL_FPS = "actual_fps"
    FFMPEG_OUTPUT_BITRATE = "ffmpeg_output_bitrate"
    FFMPEG_BITRATE = "ffmpeg_bitrate"
    FFMPEG_STATS_UPDATED = "ffmpeg_stats_updated"

    VIDEO_CODEC = "video_codec"
    RESOLUTION = "resolution"
    WIDTH = "width"
    HEIGHT = "height"
    SOURCE_FPS = "source_fps"
    PIXEL_FORMAT = "pixel_format"
    VIDEO_BITRATE = "video_bitrate"
    SOURCE_BITRATE = "source_bitrate"

    AUDIO_CODEC = "audio_codec"
    SAMPLE_RATE = "sample_rate"
    AUDIO_CHANNELS = "audio_channels"
    AUDIO_BITRATE = "audio_bitrate"
    AUDIO_LANGUAGE = "audio_language"
    AUDIO_STREAMS = "audio_streams"

    STREAM_TYPE = "stream_type"
    STREAM_INFO_UPDATED = "stream_info_updated"

    CONNECTED_AT = "connected_at"
    LAST_ACTIVE = "last_active"
    OUTPUT_FORMAT = "output_format"
    BYTES_SENT = "bytes_sent"
    AVG_RATE_KBPS = "avg_rate_KBps"
    CURRENT_RATE_KBPS = "current_rate_KBps"
    IP_ADDRESS = "ip_address"
    WORKER_ID = "worker_id"
    CHUNKS_SENT = "chunks_sent"
    STATS_UPDATED_AT = "stats_updated_at"

TS_SYNC_BYTE = 0x47
NULL_PID_HIGH = 0x1F
NULL_PID_LOW = 0xFF
