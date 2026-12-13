from django.db import models
from django.core.exceptions import ValidationError
from django.conf import settings
from core.models import StreamProfile, CoreSettings
from core.utils import RedisClient, custom_properties_as_dict
from apps.proxy.live_proxy.redis_keys import RedisKeys
from apps.proxy.live_proxy.constants import ChannelMetadataField, ChannelState
from apps.proxy.live_proxy.slot_release import (
    claim_and_release_profile_slot,
    redis_getdel,
)
import logging
import time
import uuid
from django.utils import timezone
import hashlib
import json
from apps.epg.models import EPGData
from apps.accounts.models import User

logger = logging.getLogger(__name__)

from apps.m3u.models import M3UAccount
from apps.m3u.connection_pool import (
    pool_has_capacity_for_profile,
    release_profile_slot,
    reserve_profile_slot,
)


def get_total_viewers(channel_id):
    """Get viewer count from Redis or return 0 if Redis isn't available"""
    redis_client = RedisClient.get_client()

    try:
        return int(redis_client.get(f"channel:{channel_id}:viewers") or 0)
    except Exception:
        return 0


class ChannelGroupManager(models.Manager):
    def mark_custom(self, group):
        custom_account = M3UAccount.get_custom_account()
        return ChannelGroupM3UAccount.objects.get_or_create(
            channel_group=group,
            m3u_account=custom_account,
        )

    def get_or_create_manual(self, defaults=None, **kwargs):
        kwargs.setdefault("channel_profile", None)
        group, created = super().get_or_create(defaults=defaults, **kwargs)
        self.mark_custom(group)
        return group, created

    def create_manual(self, **kwargs):
        return self.get_or_create_manual(**kwargs)[0]

    def bulk_create_provider_groups(self, names):
        names = list(names)
        self.bulk_create(
            [
                self.model(name=name)
                for name in names
            ]
        )
        return self.filter(name__in=names, channel_profile__isnull=True)


class ChannelGroup(models.Model):
    name = models.TextField(db_index=True)
    channel_profile = models.ForeignKey(
        "ChannelProfile",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="owned_groups",
        help_text="When set, this group exists only on that playlist.",
    )
    visible_profiles = models.ManyToManyField(
        "ChannelProfile",
        blank=True,
        related_name="limited_groups",
        help_text="When set on a shared group, only these playlists show it.",
    )

    objects = ChannelGroupManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["name"],
                condition=models.Q(channel_profile__isnull=True),
                name="unique_global_channel_group_name",
            ),
            models.UniqueConstraint(
                fields=["name", "channel_profile"],
                condition=models.Q(channel_profile__isnull=False),
                name="unique_profile_channel_group_name",
            ),
        ]

    def provider_m3u_accounts(self):
        return self.m3u_accounts.exclude(m3u_account__locked=True)

    @property
    def provider_m3u_account_relations(self):
        return getattr(
            self,
            "_provider_m3u_account_relations",
            self.provider_m3u_accounts(),
        )

    def related_channels(self):
        return Channel.objects.filter(channel_group=self)

    def __str__(self):
        return self.name

class Stream(models.Model):
    """
    Represents a single stream (e.g. from an M3U source or custom URL).
    """

    name = models.CharField(max_length=512, default="Default Stream", db_index=True)
    url = models.URLField(max_length=8192, blank=True, null=True)
    m3u_account = models.ForeignKey(
        M3UAccount,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="streams",
    )
    logo_url = models.TextField(blank=True, null=True)
    tvg_id = models.CharField(max_length=255, blank=True, null=True)
    local_file = models.FileField(upload_to="uploads/", blank=True, null=True)
    current_viewers = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)
    channel_group = models.ForeignKey(
        ChannelGroup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="streams",
    )
    stream_profile = models.ForeignKey(
        StreamProfile,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="streams",
    )
    is_custom = models.BooleanField(
        default=False,
        help_text="Whether this is a user-created stream or from an M3U account",
    )
    stream_hash = models.CharField(
        max_length=255,
        null=True,
        unique=True,
        help_text="Unique hash for this stream from the M3U account",
        db_index=True,
    )
    last_seen = models.DateTimeField(db_index=True, default=timezone.now)
    is_stale = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether this stream is stale (not seen in recent refresh, pending deletion)"
    )
    is_adult = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether this stream contains adult content"
    )
    custom_properties = models.JSONField(default=dict, blank=True, null=True)

    stream_id = models.IntegerField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Provider stream ID (e.g., XC stream_id) for stable identity across credential changes"
    )
    stream_chno = models.FloatField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Provider channel number (XC num or M3U tvg-chno) for ordering - supports decimals like 2.1"
    )

    stream_stats = models.JSONField(
        null=True,
        blank=True,
        help_text="JSON object containing stream statistics like video codec, resolution, etc."
    )
    stream_stats_updated_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When stream statistics were last updated",
        db_index=True
    )

    is_catchup = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether this stream supports catch-up/timeshift (tv_archive=1)",
    )
    catchup_days = models.PositiveIntegerField(
        default=0,
        help_text="Number of days of catch-up archive available (tv_archive_duration)",
    )

    is_radio = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether this stream is a radio (audio-only) stream, per the provider",
    )

    class Meta:
        verbose_name = "Stream"
        verbose_name_plural = "Streams"
        ordering = ["-updated_at"]

    def __str__(self):
        return self.name or self.url or f"Stream ID {self.id}"

    @classmethod
    def generate_hash_key(cls, name, url, tvg_id, keys=None, m3u_id=None, group=None,
                          account_type=None, stream_id=None):
        """Build a stable stream hash from the selected field list.

        ``keys`` must be a parsed field list (for example from
        ``get_effective_hash_keys()``). When omitted, the global M3U Hash
        Key CSV is parsed once here.
        """
        from apps.m3u.utils import parse_m3u_hash_keys

        if keys is None:
            keys = parse_m3u_hash_keys(CoreSettings.get_m3u_hash_key())

        effective_url = url
        use_stream_id = account_type == 'XC' and stream_id and 'url' in keys
        if use_stream_id:
            effective_url = stream_id

        stream_parts = {"name": name, "url": effective_url, "tvg_id": tvg_id, "m3u_id": m3u_id, "group": group}

        hash_parts = {key: stream_parts[key] for key in keys if key in stream_parts}

        if use_stream_id and 'm3u_id' not in hash_parts:
            hash_parts['m3u_id'] = m3u_id

        serialized_obj = json.dumps(
            hash_parts, sort_keys=True
        )
        hash_object = hashlib.sha256(serialized_obj.encode())
        return hash_object.hexdigest()

    @classmethod
    def update_or_create_by_hash(cls, hash_value, **fields_to_update):
        try:
            stream = cls.objects.get(stream_hash=hash_value)
            for field, value in fields_to_update.items():
                setattr(stream, field, value)
            stream.save()
            return stream, False
        except cls.DoesNotExist:
            fields_to_update["stream_hash"] = (
                hash_value
            )
            stream = cls.objects.create(**fields_to_update)
            return stream, True

    def get_stream_profile(self):
        """
        Get the stream profile for this stream.
        Uses the stream's own profile if set, otherwise returns the default.
        """
        if self.stream_profile:
            return self.stream_profile

        stream_profile = StreamProfile.objects.get(
            id=CoreSettings.get_default_stream_profile_id()
        )

        return stream_profile

    @staticmethod
    def preview_profile_key(stream_id) -> str:
        """Redis key for a default (stream_hash) preview's M3U profile slot.

        Kept separate from ``stream_profile:{id}`` (channel assignments) so a
        preview never adopts or frees a live channel's provider reservation.
        """
        return f"stream_profile:{stream_id}:preview"

    def get_stream(self, requester=None, preferred_profile_id=None):
        """
        Finds an available profile for this stream and reserves a connection slot.

        preferred_profile_id: when set (profile-scoped preview worker), only that
        M3U account profile is considered, and Redis keys are scoped with
        ``:p{id}`` so another profile on the same stream can run separately.
        The live worker id itself uses ``{stream_hash}.p{id}`` (no colon) so it
        does not break ``live:channel:{id}:…`` key parsers.

        Default previews (no preferred_profile_id) use
        ``stream_profile:{id}:preview`` and never touch channel assignment keys
        (``stream_profile:{id}`` / ``channel_stream:{id}``).

        Returns:
            Tuple[Optional[int], Optional[int], Optional[str], bool]:
            (stream_id, profile_id, error_reason, slot_reserved)
        """
        redis_client = RedisClient.get_client()

        if preferred_profile_id is not None:
            try:
                preferred_profile_id = int(preferred_profile_id)
            except (TypeError, ValueError):
                return None, None, "Invalid M3U profile id", False

            scoped_key = f"stream_profile:{self.id}:p{preferred_profile_id}"
            if redis_client.get(scoped_key):
                if self._scoped_preview_assignment_is_reusable(
                    redis_client, preferred_profile_id
                ):
                    return self.id, preferred_profile_id, None, False
                logger.info(
                    "Stream %s: releasing stale profile-scoped assignment "
                    "(profile=%s, preview worker not active)",
                    self.id,
                    preferred_profile_id,
                )
                worker_id = (
                    f"{self.stream_hash}.p{preferred_profile_id}"
                    if self.stream_hash
                    else None
                )
                metadata_key, meta_profile_id = self._peek_preview_metadata_profile(
                    redis_client, worker_id
                )
                if redis_getdel(redis_client, scoped_key):
                    claim_and_release_profile_slot(
                        redis_client,
                        metadata_key,
                        meta_profile_id,
                        preferred_profile_id,
                        log_label=f"Stream {self.id}",
                    )

            m3u_account = self.m3u_account
            if not m3u_account:
                return None, None, "Stream has no M3U account", False

            profile = m3u_account.profiles.filter(
                id=preferred_profile_id, is_active=True
            ).first()
            if profile is None:
                return None, None, "Requested M3U profile is unavailable", False

            reserved, _count, _failure_reason = reserve_profile_slot(
                profile, redis_client
            )
            if reserved:
                redis_client.set(scoped_key, preferred_profile_id)
                return self.id, preferred_profile_id, None, True
            return (
                None,
                None,
                "All active M3U profiles have reached maximum connection limits",
                False,
            )

        preview_key = self.preview_profile_key(self.id)
        existing_profile_id = redis_client.get(preview_key)
        if existing_profile_id:
            existing_profile_id = int(existing_profile_id)
            if self._preview_assignment_is_reusable(redis_client):
                return self.id, existing_profile_id, None, False
            logger.info(
                "Stream %s: releasing stale preview assignment "
                "(profile=%s, preview worker not active)",
                self.id,
                existing_profile_id,
            )
            metadata_key, meta_profile_id = self._peek_preview_metadata_profile(
                redis_client, self.stream_hash
            )
            if redis_getdel(redis_client, preview_key):
                claim_and_release_profile_slot(
                    redis_client,
                    metadata_key,
                    meta_profile_id,
                    existing_profile_id,
                    log_label=f"Stream {self.id}",
                )

        m3u_account = self.m3u_account
        m3u_profiles = m3u_account.profiles.all()
        default_profile = next((obj for obj in m3u_profiles if obj.is_default), None)
        profiles = [default_profile] + [
            obj for obj in m3u_profiles if not obj.is_default
        ]

        for profile in profiles:
            logger.debug("Evaluating profile %s for stream %s", profile.id, self.id)
            if profile.is_active == False:
                continue

            reserved, _count, _failure_reason = reserve_profile_slot(
                profile, redis_client
            )

            if reserved:
                redis_client.set(preview_key, profile.id)
                return self.id, profile.id, None, True

        return None, None, "All active M3U profiles have reached maximum connection limits", False

    def _peek_preview_metadata_profile(self, redis_client, worker_id):
        """Return (metadata key, m3u_profile) before the preview key is claimed."""
        if not worker_id:
            return None, None
        metadata_key = RedisKeys.channel_metadata(worker_id)
        return metadata_key, redis_client.hget(
            metadata_key, ChannelMetadataField.M3U_PROFILE
        )

    def _preview_worker_is_reusable(self, redis_client, worker_id: str) -> bool:
        """True when a stream-preview worker assignment should be reused.

        Mirrors Channel._stream_assignment_is_reusable: a key with no metadata
        yet is the gap between reserve and initialize, so it stays reusable.
        Metadata that exists but is not an active state is a leftover slot.
        """
        if not worker_id:
            return False
        metadata_key = RedisKeys.channel_metadata(worker_id)
        if not redis_client.exists(metadata_key):
            return True
        state = redis_client.hget(metadata_key, ChannelMetadataField.STATE)
        if state is None:
            return False
        if isinstance(state, bytes):
            state = state.decode()
        return state in (
            ChannelState.ACTIVE,
            ChannelState.WAITING_FOR_CLIENTS,
            ChannelState.BUFFERING,
            ChannelState.INITIALIZING,
            ChannelState.CONNECTING,
        )

    def _preview_assignment_is_reusable(self, redis_client) -> bool:
        """Reuse a default stream_hash preview slot only while that worker is live."""
        return self._preview_worker_is_reusable(redis_client, self.stream_hash)

    def _scoped_preview_assignment_is_reusable(self, redis_client, m3u_profile_id):
        """Reuse a .p{id} worker slot only while that preview worker is still live."""
        if not self.stream_hash:
            return False
        worker_id = f"{self.stream_hash}.p{int(m3u_profile_id)}"
        return self._preview_worker_is_reusable(redis_client, worker_id)

    def release_stream(self, m3u_profile_id=None):
        """
        Called when a stream is finished to release the lock.

        m3u_profile_id: when set, release the profile-scoped preview assignment
        (``stream_profile:{id}:p{profile_id}``). Otherwise release the default
        preview assignment (``stream_profile:{id}:preview``). Never deletes a
        channel's bare ``stream_profile:{id}`` key.

        Returns:
            bool: True if stream was successfully released, False if
                  no profile info could be found for cleanup.
        """
        redis_client = RedisClient.get_client()

        stream_id = self.id
        if m3u_profile_id is not None:
            try:
                m3u_profile_id = int(m3u_profile_id)
            except (TypeError, ValueError):
                return False
            scoped_key = f"stream_profile:{stream_id}:p{m3u_profile_id}"
            worker_id = (
                f"{self.stream_hash}.p{m3u_profile_id}" if self.stream_hash else None
            )
            metadata_key, meta_profile_id = self._peek_preview_metadata_profile(
                redis_client, worker_id
            )
            if not redis_getdel(redis_client, scoped_key):
                logger.debug(
                    f"Stream {stream_id}: no profile found in {scoped_key}"
                )
                return False
            return claim_and_release_profile_slot(
                redis_client,
                metadata_key,
                meta_profile_id,
                m3u_profile_id,
                log_label=f"Stream {stream_id}",
            )

        preview_key = self.preview_profile_key(stream_id)
        metadata_key, meta_profile_id = self._peek_preview_metadata_profile(
            redis_client, self.stream_hash
        )
        profile_id = redis_getdel(redis_client, preview_key)
        if not profile_id:
            logger.debug(
                f"Stream {stream_id}: no profile found in {preview_key}"
            )
            return False

        profile_id = int(profile_id)
        logger.debug(
            f"Stream {stream_id}: found preview profile_id={profile_id}"
        )
        return claim_and_release_profile_slot(
            redis_client,
            metadata_key,
            meta_profile_id,
            profile_id,
            log_label=f"Stream {stream_id}",
        )


class ChannelManager(models.Manager):
    def active(self):
        return self.all()

    def with_effective_values(self, select_related_fks=False):
        """
        Chainable shortcut for the override-aware queryset annotations,
        delegating to the canonical helper in ``apps.channels.managers``
        so the function form (``with_effective_values(qs)``) and the
        manager form (``Channel.objects.with_effective_values()``) are
        both valid entry points and stay in sync.
        """
        from apps.channels.managers import with_effective_values

        return with_effective_values(
            self.get_queryset(), select_related_fks=select_related_fks
        )


class Channel(models.Model):
    channel_number = models.FloatField(db_index=True, null=True, blank=True)
    name = models.CharField(max_length=512)
    logo = models.ForeignKey(
        "Logo",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="channels",
    )

    streams = models.ManyToManyField(
        Stream, blank=True, through="ChannelStream", related_name="channels"
    )

    channel_group = models.ForeignKey(
        "ChannelGroup",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="channels",
        help_text="Channel group this channel belongs to.",
    )
    tvg_id = models.CharField(max_length=255, blank=True, null=True)
    tvc_guide_stationid = models.CharField(max_length=255, blank=True, null=True)

    epg_data = models.ForeignKey(
        EPGData,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="channels",
    )

    stream_profile = models.ForeignKey(
        StreamProfile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="channels",
    )

    uuid = models.UUIDField(
        default=uuid.uuid4, editable=False, unique=True, db_index=True
    )

    user_level = models.IntegerField(default=0)

    is_adult = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether this channel contains adult content"
    )

    auto_created = models.BooleanField(
        default=False,
        help_text="Whether this channel was automatically created via M3U auto channel sync"
    )
    auto_created_by = models.ForeignKey(
        "m3u.M3UAccount",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="auto_created_channels",
        help_text="The M3U account that auto-created this channel"
    )

    is_catchup = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether any stream on this channel supports catch-up (tv_archive=1)",
    )
    catchup_days = models.PositiveIntegerField(
        default=0,
        help_text="Max catch-up archive days across all streams on this channel",
    )

    is_radio = models.BooleanField(
        default=False,
        help_text="Whether this channel is a radio channel, copied from its source stream",
    )

    hidden_from_output = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Exclude this channel from downstream client output (HDHR, M3U, EPG, XC). Auto-sync still updates provider metadata."
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        help_text="Timestamp when this channel was created"
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        help_text="Timestamp when this channel was last updated"
    )

    objects = ChannelManager()

    def clean(self):
        existing = Channel.objects.filter(
            channel_number=self.channel_number, channel_group=self.channel_group
        ).exclude(id=self.id)
        if existing.exists():
            raise ValidationError(
                f"Channel number {self.channel_number} already exists in group {self.channel_group}."
            )

    def __str__(self):
        return f"{self.channel_number} - {self.name}"

    @classmethod
    def get_next_available_channel_number(cls, starting_from=1):
        from apps.channels.compact_numbering import build_reserved_set
        from apps.m3u.tasks import _next_available_number

        reserved = build_reserved_set()
        return _next_available_number(reserved, starting_from)

    def _resolved_override(self):
        """Return the related ChannelOverride or None, tolerant of no row."""
        try:
            return self.override
        except ChannelOverride.DoesNotExist:
            return None

    def _resolve_effective_field(self, field_name):
        """Pick the override value when set, otherwise the channel's own."""
        override = self._resolved_override()
        if override is not None:
            override_val = getattr(override, field_name, None)
            if override_val is not None:
                return override_val
        return getattr(self, field_name)

    def _resolve_effective_fk(self, field_name):
        """Pick the override's FK object if set, otherwise the channel's own."""
        return self._resolve_effective_field(field_name)

    def get_effective_name(self):
        """Override name when set, otherwise the channel name.

        A method, not a property: ``with_effective_values()`` already
        annotates ``effective_name``, and a same-named property has no
        setter so Django cannot apply that annotation.
        """
        return self._resolve_effective_field("name")

    def get_effective_tvg_id(self):
        """Override tvg_id when set, otherwise the channel tvg_id.

        Same constraint as ``get_effective_name``: the annotation name
        ``effective_tvg_id`` must stay assignable.
        """
        return self._resolve_effective_field("tvg_id")

    @property
    def effective_logo_obj(self):
        return self._resolve_effective_fk("logo")

    @property
    def effective_channel_group_obj(self):
        return self._resolve_effective_fk("channel_group")

    @property
    def effective_epg_data_obj(self):
        profile_epg = getattr(self, "_profile_epg_obj", None)
        if profile_epg is not None:
            return profile_epg
        return self._resolve_effective_fk("epg_data")

    @property
    def effective_stream_profile_obj(self):
        return self._resolve_effective_fk("stream_profile")

    def get_stream_profile(self):
        stream_profile = self.effective_stream_profile_obj
        if not stream_profile:
            stream_profile = StreamProfile.objects.get(
                id=CoreSettings.get_default_stream_profile_id()
            )

        return stream_profile

    def _pick_channel_to_preempt(
        self,
        profile_id,
        requester_level,
        redis_client,
        exclude_channel_ids=None,
        cooldown_seconds=30,
    ):
        """
        Pick the lowest-impact channel to terminate on the given profile.
        Returns: Optional[int] channel_id to preempt
        """
        exclude_channel_ids = set(exclude_channel_ids or [])
        candidates = []

        ch_set_key = f"live:profile:{profile_id}:channels"
        try:
            ch_ids = { (int(x) if not isinstance(x, int) else x) for x in (redis_client.smembers(ch_set_key) or set()) }
        except Exception:
            ch_ids = set()

        if not ch_ids:
            cursor = 0
            pattern = "live:channel:*:metadata"
            while True:
                cursor, keys = redis_client.scan(cursor=cursor, match=pattern, count=500)
                if keys:
                    pipe = redis_client.pipeline()
                    for k in keys:
                        pipe.hget(k, "m3u_profile")
                    prof_vals = pipe.execute()
                    for k, prof_val in zip(keys, prof_vals):
                        try:
                            pid = int(prof_val) if prof_val is not None else None
                        except Exception:
                            pid = None

                        if pid == profile_id:
                            parts = k.split(":")
                            if len(parts) >= 4:
                                try:
                                    ch_ids.add(int(parts[2]))
                                except Exception:
                                    pass
                if cursor == 0:
                    break

        if not ch_ids:
            return None

        logger.debug(
            "Preemption candidates for profile %s: %s",
            profile_id,
            sorted(ch_ids),
        )
        for ch_id in ch_ids:
            if ch_id in exclude_channel_ids:
                continue

            last_preempt_key = f"live:channel:{ch_id}:last_preempt"
            try:
                last_preempt = float(redis_client.get(last_preempt_key) or 0.0)
            except Exception:
                last_preempt = 0.0
            if last_preempt and (time.time() - last_preempt) < cooldown_seconds:
                continue

            clients_key = f"live:channel:{ch_id}:clients"
            member_ids = list(redis_client.smembers(clients_key) or [])
            viewer_count = len(member_ids)
            max_viewer_level = 0
            if viewer_count:
                pipe = redis_client.pipeline()
                for cid in member_ids:
                    pipe.hget(f"live:channel:{ch_id}:clients:{cid}", "user_level")
                levels_raw = pipe.execute()
                levels = []
                for lv in levels_raw:
                    try:
                        levels.append(int(lv or 0))
                    except Exception:
                        levels.append(0)
                max_viewer_level = max(levels or [0])

            if requester_level <= max_viewer_level:
                continue

            meta_key = f"live:channel:{ch_id}:metadata"
            try:
                protected, recording, started_at_ts = redis_client.hmget(
                    meta_key, "protected", "recording", "started_at_ts"
                )
            except Exception:
                protected = recording = started_at_ts = None

            protected = str(protected or "0") in ("1", "true", "True")
            recording = str(recording or "0") in ("1", "true", "True")
            if protected or recording:
                continue

            try:
                started_at_ts = float(started_at_ts) if started_at_ts is not None else None
            except Exception:
                started_at_ts = None
            if started_at_ts is None:
                started_at_ts = time.time()

            has_viewers = 1 if viewer_count > 0 else 0
            score = (has_viewers, max_viewer_level, viewer_count, started_at_ts)
            candidates.append((score, ch_id))

        logger.debug("Candidate channels after scoring:")
        logger.debug(candidates)

        if not candidates:
            return None

        candidates.sort(key=lambda x: x[0])
        victim_id = candidates[0][1]

        try:
            redis_client.set(f"live:channel:{victim_id}:last_preempt", str(time.time()), ex=3600)
        except Exception:
            pass

        return victim_id

    def _channel_proxy_is_active(self, redis_client) -> bool:
        """True when live proxy metadata shows this channel is still running."""
        metadata_key = RedisKeys.channel_metadata(str(self.uuid))
        if not redis_client.exists(metadata_key):
            return False
        state = redis_client.hget(metadata_key, ChannelMetadataField.STATE)
        if state is None:
            return False
        if isinstance(state, bytes):
            state = state.decode()
        return state in (
            ChannelState.ACTIVE,
            ChannelState.WAITING_FOR_CLIENTS,
            ChannelState.BUFFERING,
            ChannelState.INITIALIZING,
            ChannelState.CONNECTING,
        )

    def _stream_assignment_is_reusable(self, redis_client, stream_id: int) -> bool:
        """
        Return True when an existing channel_stream assignment should be reused.

        Reuse when the proxy is active, or when metadata is not written yet
        (between get_stream() reserving slots and initialize_channel() starting).
        When metadata exists but the proxy is inactive, the assignment is stale.
        """
        if self._channel_proxy_is_active(redis_client):
            return True

        metadata_key = RedisKeys.channel_metadata(str(self.uuid))
        if not redis_client.exists(metadata_key):
            return redis_client.get(f"stream_profile:{stream_id}") is not None

        return False

    def _release_stale_stream_assignment(self, redis_client, stream_id: int) -> None:
        """Release pool counters and remove stale channel/stream assignment keys.

        Uses the same m3u_profile claim as release_stream so a stop that is
        already under way (state STOPPING) cannot decrement the slot again.
        """
        metadata_key = RedisKeys.channel_metadata(str(self.uuid))
        meta_profile_id = redis_client.hget(
            metadata_key, ChannelMetadataField.M3U_PROFILE
        )

        profile_id = None
        profile_id_bytes = redis_getdel(
            redis_client, f"stream_profile:{stream_id}"
        )
        if profile_id_bytes:
            try:
                profile_id = int(profile_id_bytes)
            except (ValueError, TypeError):
                logger.debug(
                    "Invalid profile ID for stale assignment on stream %s: %s",
                    stream_id,
                    profile_id_bytes,
                )

        if profile_id is None and meta_profile_id:
            try:
                profile_id = int(meta_profile_id)
            except (ValueError, TypeError):
                logger.debug(
                    "Invalid profile ID in metadata for stale assignment on "
                    "channel %s: %s",
                    self.uuid,
                    meta_profile_id,
                )

        redis_getdel(redis_client, f"channel_stream:{self.id}")

        if profile_id is None:
            logger.warning(
                "Channel %s: releasing stale stream %s assignment without profile "
                "info - profile_connections may leak",
                self.uuid,
                stream_id,
            )
            return

        claim_and_release_profile_slot(
            redis_client,
            metadata_key,
            meta_profile_id,
            profile_id,
            log_label=f"Channel {self.uuid}",
        )

    def get_stream(self, requester=None, allowed_m3u_profiles=None):
        """
        Finds an available stream for the requested channel and returns the selected stream and profile.

        Returns:
            Tuple[Optional[int], Optional[int], Optional[str], bool]:
            (stream_id, profile_id, error_reason, slot_reserved)
        """
        redis_client = RedisClient.get_client()
        error_reason = None

        ordered_streams = list(self.streams.all().order_by("channelstream__order"))
        if not ordered_streams:
            error_reason = "No streams assigned to channel"
            return None, None, error_reason, False

        from apps.proxy.live_proxy.silent_streams import prefer_streams, silent_stream_ids

        silent_ids = silent_stream_ids(
            redis_client, self.uuid, [stream.id for stream in ordered_streams]
        )
        candidate_streams = prefer_streams(ordered_streams, silent_ids)

        if requester and self.get_stream_profile().is_redirect():
            from apps.m3u.utils import get_allowed_m3u_profiles

            if allowed_m3u_profiles is None:
                allowed_m3u_profiles = get_allowed_m3u_profiles(requester)

            if allowed_m3u_profiles is not None:
                for stream in candidate_streams:
                    for profile in allowed_m3u_profiles.get(stream.m3u_account_id, []):
                        if pool_has_capacity_for_profile(profile, redis_client):
                            return stream.id, profile.id, None, False
                return None, None, "No compatible active profile found for any assigned stream", False

        stream_id_bytes = redis_client.get(f"channel_stream:{self.id}")
        if stream_id_bytes:
            try:
                stream_id = int(stream_id_bytes)
            except (ValueError, TypeError):
                logger.debug(
                    f"Invalid stream ID retrieved from Redis: {stream_id_bytes}"
                )
                stream_id = None

            if stream_id is not None and stream_id not in {stream.id for stream in candidate_streams}:
                logger.info(
                    f"Channel {self.uuid}: stream {stream_id} sent no picture, "
                    f"choosing the next backup"
                )
                self._release_stale_stream_assignment(redis_client, stream_id)
                stream_id = None

            if stream_id is not None:
                if self._stream_assignment_is_reusable(redis_client, stream_id):
                    profile_id_bytes = redis_client.get(f"stream_profile:{stream_id}")
                    if profile_id_bytes:
                        try:
                            profile_id = int(profile_id_bytes)
                            logger.debug(
                                f"Channel {self.uuid}: reusing stream assignment "
                                f"stream={stream_id} profile={profile_id}"
                            )
                            return stream_id, profile_id, None, False
                        except (ValueError, TypeError):
                            logger.debug(
                                f"Invalid profile ID retrieved from Redis: {profile_id_bytes}"
                            )
                else:
                    logger.info(
                        f"Channel {self.uuid}: releasing stale stream assignment "
                        f"(stream={stream_id}, proxy not active)"
                    )
                    self._release_stale_stream_assignment(redis_client, stream_id)

        has_streams_but_maxed_out = False
        has_active_profiles = False

        for stream in candidate_streams:
            m3u_account = stream.m3u_account
            if not m3u_account:
                logger.debug(f"Stream {stream.id} has no M3U account")
                continue
            if m3u_account.is_active == False:
                logger.debug(f"M3U account {m3u_account.id} is inactive, skipping.")
                continue

            m3u_profiles = m3u_account.profiles.filter(is_active=True)
            default_profile = next(
                (obj for obj in m3u_profiles if obj.is_default), None
            )

            if not default_profile:
                logger.debug(f"M3U account {m3u_account.id} has no active default profile")
                continue

            profiles = [default_profile] + [
                obj for obj in m3u_profiles if not obj.is_default
            ]

            for profile in profiles:
                has_active_profiles = True

                reserved, current_count, failure_reason = reserve_profile_slot(
                    profile, redis_client
                )

                if reserved:
                    redis_client.set(f"channel_stream:{self.id}", stream.id)
                    redis_client.set(f"stream_profile:{stream.id}", profile.id)
                    logger.info(
                        f"Channel {self.uuid}: assigned stream {stream.id} "
                        f"profile {profile.id} ({profile.name})"
                    )

                    return (
                        stream.id,
                        profile.id,
                        None,
                        True,
                    )
                else:
                    victim_channel_id = self._pick_channel_to_preempt(
                        profile_id=profile.id,
                        requester_level=requester.user_level if requester else 100,
                        redis_client=redis_client,
                        exclude_channel_ids=None,
                    )
                    if victim_channel_id:
                        logger.info(f"Preempting channel {victim_channel_id} for new stream on profile {profile.id}")

                    has_streams_but_maxed_out = True
                    if failure_reason == "profile_full":
                        logger.info(
                            f"Profile {profile.id} at max connections: "
                            f"{current_count}/{profile.max_streams}, trying next profile"
                        )
                    elif failure_reason == "credential_full":
                        logger.info(
                            f"Profile {profile.id} shared login pool full, trying next profile"
                        )
                    else:
                        logger.debug(
                            f"Profile {profile.id} reservation failed: "
                            f"{current_count}/{profile.max_streams}"
                        )

        if has_streams_but_maxed_out:
            error_reason = "All active M3U profiles have reached maximum connection limits"
        elif has_active_profiles:
            error_reason = "No compatible active profile found for any assigned stream"
        else:
            error_reason = "No active profiles found for any assigned stream"

        return None, None, error_reason, False

    def release_stream(self):
        """
        Called when a stream is finished to release the lock.

        Returns:
            bool: True if stream was successfully released, False if
                  no stream/profile info could be found for cleanup.
        """
        redis_client = RedisClient.get_client()
        metadata_key = RedisKeys.channel_metadata(str(self.uuid))

        stream_id = redis_getdel(redis_client, f"channel_stream:{self.id}")
        if not stream_id:
            meta_stream_id = redis_client.hget(
                metadata_key, ChannelMetadataField.STREAM_ID
            )
            meta_profile_id = redis_client.hget(
                metadata_key, ChannelMetadataField.M3U_PROFILE
            )

            if meta_stream_id and meta_profile_id:
                stream_id = int(meta_stream_id)
                profile_id = int(meta_profile_id)
                logger.debug(
                    f"Channel {self.uuid}: recovered stream_id={stream_id}, "
                    f"profile_id={profile_id} from metadata fallback"
                )
                redis_client.delete(f"channel_stream:{self.id}")
                redis_client.delete(f"stream_profile:{stream_id}")
                return claim_and_release_profile_slot(
                    redis_client,
                    metadata_key,
                    meta_profile_id,
                    profile_id,
                    log_label=f"Channel {self.uuid}",
                )

            logger.debug(
                f"Channel {self.uuid}: no stream info found in primary keys "
                f"or metadata fallback"
            )
            return False

        stream_id = int(stream_id)
        logger.debug(
            f"Channel {self.uuid}: found stream_id={stream_id} for "
            f"channel_stream:{self.id}"
        )

        meta_profile_id = redis_client.hget(
            metadata_key, ChannelMetadataField.M3U_PROFILE
        )
        profile_id = redis_getdel(redis_client, f"stream_profile:{stream_id}")
        if profile_id:
            profile_id = int(profile_id)
        elif meta_profile_id:
            profile_id = int(meta_profile_id)
            logger.debug(
                f"Channel {self.uuid}: recovered profile_id={profile_id} "
                f"from metadata fallback (stream_profile:{stream_id} was missing)"
            )
        else:
            logger.warning(
                f"Channel {self.uuid}: no profile found for "
                f"stream_profile:{stream_id} or in metadata fallback"
            )
            return False
        logger.debug(
            f"Channel {self.uuid}: found profile_id={profile_id} for "
            f"stream {stream_id}"
        )

        return claim_and_release_profile_slot(
            redis_client,
            metadata_key,
            meta_profile_id,
            profile_id,
            log_label=f"Channel {self.uuid}",
        )

    def update_stream_profile(self, new_profile_id):
        """
        Updates the profile for the current stream and adjusts connection counts.

        Args:
            new_profile_id: The ID of the new stream profile to use

        Returns:
            bool: True if successful, False otherwise
        """
        redis_client = RedisClient.get_client()

        stream_id_bytes = redis_client.get(f"channel_stream:{self.id}")
        if not stream_id_bytes:
            logger.debug("No active stream found for channel")
            return False

        stream_id = int(stream_id_bytes)

        current_profile_id_bytes = redis_client.get(f"stream_profile:{stream_id}")
        if not current_profile_id_bytes:
            logger.debug("No profile found for current stream")
            return False

        current_profile_id = int(current_profile_id_bytes)

        if current_profile_id == new_profile_id:
            return True

        from apps.m3u.connection_pool import (
            move_credential_slot_on_profile_switch,
            profile_connections_key,
        )
        from apps.m3u.models import M3UAccountProfile

        old_profile = M3UAccountProfile.objects.select_related(
            "m3u_account__server_group"
        ).get(id=current_profile_id)
        new_profile = M3UAccountProfile.objects.select_related(
            "m3u_account__server_group"
        ).get(id=new_profile_id)

        if not move_credential_slot_on_profile_switch(
            old_profile, new_profile, redis_client
        ):
            logger.warning(
                "Shared login pool full for profile %s during stream profile switch",
                new_profile_id,
            )
            return False

        old_profile_connections_key = profile_connections_key(current_profile_id)
        new_profile_connections_key = profile_connections_key(new_profile_id)
        old_count = int(redis_client.get(old_profile_connections_key) or 0)

        pipe = redis_client.pipeline()
        if old_count > 0:
            pipe.decr(old_profile_connections_key)
        pipe.set(f"stream_profile:{stream_id}", new_profile_id)
        pipe.incr(new_profile_connections_key)
        pipe.execute()
        logger.info(
            f"Updated stream {stream_id} profile from {current_profile_id} to {new_profile_id}"
        )
        return True


class ChannelOverride(models.Model):
    """
    Per-field user overrides for auto-synced channels.

    Each nullable column represents a user-provided value that takes precedence
    over the matching field on the related Channel. Sync writes only to
    Channel.* fields and never to this table, so provider metadata keeps
    flowing while user customizations persist across refreshes. Output
    querysets resolve the effective value via
    `apps.channels.managers.with_effective_values`.
    """
    channel = models.OneToOneField(
        Channel,
        on_delete=models.CASCADE,
        related_name="override",
    )
    name = models.CharField(max_length=512, null=True, blank=True)
    channel_number = models.FloatField(null=True, blank=True)
    channel_group = models.ForeignKey(
        ChannelGroup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    logo = models.ForeignKey(
        "Logo",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    tvg_id = models.CharField(max_length=255, null=True, blank=True)
    tvc_guide_stationid = models.CharField(max_length=255, null=True, blank=True)
    epg_data = models.ForeignKey(
        EPGData,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    stream_profile = models.ForeignKey(
        StreamProfile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    is_radio = models.BooleanField(
        null=True,
        blank=True,
        help_text="User override for is_radio; null follows the channel value",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Override for channel {self.channel_id}"

    def has_any_override(self) -> bool:
        return any(
            getattr(self, field) is not None
            for field in (
                "name",
                "channel_number",
                "channel_group_id",
                "logo_id",
                "tvg_id",
                "tvc_guide_stationid",
                "epg_data_id",
                "stream_profile_id",
                "is_radio",
            )
        )


class ChannelProfile(models.Model):
    name = models.CharField(max_length=100, unique=True)


class ChannelProfileMembership(models.Model):
    channel_profile = models.ForeignKey(ChannelProfile, on_delete=models.CASCADE)
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE)
    enabled = models.BooleanField(
        default=True
    )
    profile_group = models.ForeignKey(
        "ChannelGroup",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="profile_memberships",
        help_text="Group name used on this playlist when it differs from the channel group.",
    )
    profile_epg = models.ForeignKey(
        EPGData,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Guide used on this playlist when it differs from the channel guide.",
    )

    class Meta:
        unique_together = ("channel_profile", "channel")


class ChannelStream(models.Model):
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE)
    stream = models.ForeignKey(Stream, on_delete=models.CASCADE)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order"]
        constraints = [
            models.UniqueConstraint(
                fields=["channel", "stream"], name="unique_channel_stream"
            )
        ]


class ChannelGroupM3UAccount(models.Model):
    channel_group = models.ForeignKey(
        ChannelGroup, on_delete=models.CASCADE, related_name="m3u_accounts"
    )
    m3u_account = models.ForeignKey(
        M3UAccount, on_delete=models.CASCADE, related_name="channel_group"
    )
    custom_properties = models.JSONField(default=dict, blank=True, null=True)
    enabled = models.BooleanField(default=True)
    auto_channel_sync = models.BooleanField(
        default=False,
        help_text='Automatically create/delete channels to match streams in this group'
    )
    auto_sync_channel_start = models.FloatField(
        null=True,
        blank=True,
        help_text='Starting channel number for auto-created channels in this group'
    )
    auto_sync_channel_end = models.FloatField(
        null=True,
        blank=True,
        help_text='Optional upper bound for auto-created channel numbers in this group. Leave blank for unlimited fill. Overflow streams are skipped and reported in the completion notification.'
    )
    last_seen = models.DateTimeField(
        default=timezone.now,
        db_index=True,
        help_text='Last time this group was seen in the M3U source during a refresh'
    )
    is_stale = models.BooleanField(
        default=False,
        db_index=True,
        help_text='Whether this group relationship is stale (not seen in recent refresh, pending deletion)'
    )

    class Meta:
        unique_together = ("channel_group", "m3u_account")

    def __str__(self):
        return f"{self.channel_group.name} - {self.m3u_account.name} (Enabled: {self.enabled})"

    def save(self, *args, **kwargs):
        if self.custom_properties is not None and not isinstance(
            self.custom_properties, dict
        ):
            self.custom_properties = custom_properties_as_dict(self.custom_properties)
        super().save(*args, **kwargs)


class LogoQuerySet(models.QuerySet):
    def bulk_create(self, objs, *args, **kwargs):
        from core.utils import truncate_with_warning

        max_length = self.model._meta.get_field("name").max_length
        for obj in objs:
            obj.name = truncate_with_warning(
                obj.name, max_length=max_length, label="Logo name"
            )
        return super().bulk_create(objs, *args, **kwargs)


class Logo(models.Model):
    name = models.CharField(max_length=255)
    url = models.TextField(unique=True)

    objects = LogoQuerySet.as_manager()

    def save(self, *args, **kwargs):
        from core.utils import truncate_with_warning

        self.name = truncate_with_warning(
            self.name,
            max_length=self._meta.get_field("name").max_length,
            label="Logo name",
        )
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Recording(models.Model):
    channel = models.ForeignKey(
        "Channel", on_delete=models.CASCADE, related_name="recordings"
    )
    start_time = models.DateTimeField()
    end_time = models.DateTimeField()
    task_id = models.CharField(max_length=255, null=True, blank=True)
    custom_properties = models.JSONField(default=dict, blank=True, null=True)

    def __str__(self):
        return f"{self.channel.name} - {self.start_time} to {self.end_time}"


class RecurringRecordingRule(models.Model):
    """Rule describing a recurring manual DVR schedule."""

    channel = models.ForeignKey(
        "Channel",
        on_delete=models.CASCADE,
        related_name="recurring_rules",
    )
    days_of_week = models.JSONField(default=list)
    start_time = models.TimeField()
    end_time = models.TimeField()
    enabled = models.BooleanField(default=True)
    name = models.CharField(max_length=255, blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["channel", "start_time"]

    def __str__(self):
        channel_name = getattr(self.channel, "name", str(self.channel_id))
        return f"Recurring rule for {channel_name}"

    def cleaned_days(self):
        try:
            return sorted({int(d) for d in (self.days_of_week or []) if 0 <= int(d) <= 6})
        except Exception:
            return []
