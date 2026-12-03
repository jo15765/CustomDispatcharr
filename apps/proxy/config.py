"""Shared configuration between proxy types"""
import time
from django.db import connection

class BaseConfig:
    DEFAULT_USER_AGENT = 'VLC/3.0.20 LibVLC/3.0.20'
    CHUNK_SIZE = 8192
    CLIENT_POLL_INTERVAL = 0.1
    MAX_RETRIES = 3
    STREAM_RETRY_TIMEOUT = 3
    RETRY_WINDOW_SECONDS = 1800
    STABLE_CONNECTION_THRESHOLD = 30
    RETRY_WAIT_INTERVAL = 0.5
    CONNECTION_TIMEOUT = 10
    STREAM_STARTUP_TIMEOUT = 8
    MAX_STREAM_SWITCHES = 10
    FAILOVER_ROTATION_COOLDOWN = 60
    BUFFER_CHUNK_SIZE = 188 * 1361
    BUFFERING_TIMEOUT = 15
    BUFFER_SPEED = 1

    _proxy_settings_cache = None
    _proxy_settings_cache_time = 0
    _proxy_settings_cache_ttl = 10

    @classmethod
    def clear_proxy_settings_cache(cls):
        """Drop process-local proxy settings (called on CoreSettings invalidate)."""
        cls._proxy_settings_cache = None
        cls._proxy_settings_cache_time = 0

    @classmethod
    def get_proxy_settings(cls):
        """Get proxy settings from CoreSettings JSON data with fallback to defaults (cached)"""
        now = time.time()
        if cls._proxy_settings_cache is not None and (now - cls._proxy_settings_cache_time) < cls._proxy_settings_cache_ttl:
            return cls._proxy_settings_cache

        try:
            from core.models import CoreSettings
            settings = CoreSettings.get_proxy_settings()
            cls._proxy_settings_cache = settings
            cls._proxy_settings_cache_time = now
            return settings

        except Exception:
            return {
                "buffering_timeout": 15,
                "buffering_speed": 1.0,
                "redis_chunk_ttl": 60,
                "channel_shutdown_delay": 0,
                "channel_init_grace_period": 60,
                "channel_client_wait_period": 5,
                "new_client_behind_seconds": 5,
                "stream_startup_timeout": 8,
                "connection_timeout": 10,
                "validate_redirect_urls": True,
                "max_retries": 3,
                "stream_retry_timeout": 3,
            }

        finally:
            try:
                connection.close()
            except Exception:
                pass

    @classmethod
    def get_redis_chunk_ttl(cls):
        """Get Redis chunk TTL from database or default"""
        settings = cls.get_proxy_settings()
        return settings.get("redis_chunk_ttl", 60)

    @property
    def REDIS_CHUNK_TTL(self):
        return self.get_redis_chunk_ttl()

class HLSConfig(BaseConfig):
    MIN_SEGMENTS = 12
    MAX_SEGMENTS = 16
    WINDOW_SIZE = 12
    INITIAL_SEGMENTS = 3
    INITIAL_CONNECTION_WINDOW = 10
    CLIENT_TIMEOUT_FACTOR = 1.5
    CLIENT_CLEANUP_INTERVAL = 10
    FIRST_SEGMENT_TIMEOUT = 5.0
    INITIAL_BUFFER_SECONDS = 25.0
    MAX_INITIAL_SEGMENTS = 10
    BUFFER_READY_TIMEOUT = 30.0

class TSConfig(BaseConfig):
    """Configuration settings for TS proxy"""

    INITIAL_BEHIND_CHUNKS = 4
    CHUNK_BATCH_SIZE = 5
    NEW_CLIENT_BEHIND_SECONDS = 5
    KEEPALIVE_INTERVAL = 0.5
    CHUNK_TIMEOUT = 5

    TARGET_BITRATE = 8000000
    STREAM_TIMEOUT = 20
    HEALTH_CHECK_INTERVAL = 5

    CLEANUP_INTERVAL = 60

    CLIENT_RECORD_TTL = 60
    CLEANUP_CHECK_INTERVAL = 1
    CLIENT_HEARTBEAT_INTERVAL = 5
    GHOST_CLIENT_MULTIPLIER = 10.0
    CLIENT_WAIT_TIMEOUT = 60

    HLS_SEGMENT_DURATION = 4
    HLS_WINDOW_SIZE = 10
    HLS_CLIENT_GHOST_SEGMENTS = 3

    MAX_HEALTH_RECOVERY_ATTEMPTS = 2
    MAX_RECONNECT_ATTEMPTS = 3
    MIN_STABLE_TIME_BEFORE_RECONNECT = 30
    FAILOVER_GRACE_PERIOD = 20
    URL_SWITCH_TIMEOUT = 20
    MAX_KEEPALIVE_DURATION = 300



    @classmethod
    def get_channel_shutdown_delay(cls):
        """Get channel shutdown delay from database or default"""
        settings = cls.get_proxy_settings()
        return settings.get("channel_shutdown_delay", 0)

    @classmethod
    def get_buffering_timeout(cls):
        """Get buffering timeout from database or default"""
        settings = cls.get_proxy_settings()
        return settings.get("buffering_timeout", 15)

    @classmethod
    def get_buffering_speed(cls):
        """Get buffering speed threshold from database or default"""
        settings = cls.get_proxy_settings()
        return settings.get("buffering_speed", 1.0)

    @classmethod
    def get_channel_init_grace_period(cls):
        """Max seconds to wait for initial buffer fill during channel startup."""
        settings = cls.get_proxy_settings()
        return settings.get("channel_init_grace_period", 60)

    @classmethod
    def get_channel_client_wait_period(cls):
        """Seconds to keep a ready channel alive waiting for the first client to connect."""
        settings = cls.get_proxy_settings()
        return settings.get("channel_client_wait_period", 5)

    @classmethod
    def get_validate_redirect_urls(cls):
        """Whether Redirect mode probes the provider URL (HEAD/GET) before handing off."""
        settings = cls.get_proxy_settings()
        return bool(settings.get("validate_redirect_urls", True))

    @classmethod
    def get_stream_startup_timeout(cls):
        """Seconds without data from a newly connected stream before failover."""
        settings = cls.get_proxy_settings()
        return settings.get("stream_startup_timeout", cls.STREAM_STARTUP_TIMEOUT)

    @classmethod
    def get_connection_timeout(cls):
        """Seconds without data from an active stream before marking it unhealthy."""
        settings = cls.get_proxy_settings()
        return settings.get("connection_timeout", cls.CONNECTION_TIMEOUT)

    @classmethod
    def get_max_retries(cls):
        """Get maximum retry attempts from database or default"""
        settings = cls.get_proxy_settings()
        return settings.get("max_retries", 3)

    @classmethod
    def get_stream_retry_timeout(cls):
        """Get stream connection retry timeout from database or default"""
        settings = cls.get_proxy_settings()
        return settings.get("stream_retry_timeout", 3)

    @property
    def CHANNEL_SHUTDOWN_DELAY(self):
        return self.get_channel_shutdown_delay()

    @property
    def BUFFERING_TIMEOUT(self):
        return self.get_buffering_timeout()

    @property
    def BUFFERING_SPEED(self):
        return self.get_buffering_speed()

    @property
    def CHANNEL_INIT_GRACE_PERIOD(self):
        return self.get_channel_init_grace_period()

    @property
    def CHANNEL_CLIENT_WAIT_PERIOD(self):
        return self.get_channel_client_wait_period()

    @property
    def VALIDATE_REDIRECT_URLS(self):
        return self.get_validate_redirect_urls()

    @property
    def MAX_RETRIES(self):
        return self.get_max_retries()

    @property
    def STREAM_RETRY_TIMEOUT(self):
        return self.get_stream_retry_timeout()
