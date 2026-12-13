"""Playlist-scoped channel groups.

A group with no owner and no visible-profile list is shared. A group with
``visible_profiles`` is shown under that name only on those playlists. A group
with ``channel_profile`` belongs to that playlist alone, so another playlist
can have its own group with the same name.

Hiding a group never removes the channel. On a playlist that does not show
the group, the channel stays and is listed under the group its M3U stream
already uses.
"""

import importlib.util
import sys
import time
from pathlib import Path

from django.db.models import (
    Case,
    CharField,
    Exists,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    When,
)
from django.db.models.functions import Coalesce

from apps.channels.models import (
    Channel,
    ChannelGroup,
    ChannelOverride,
    ChannelProfileMembership,
    ChannelStream,
)

_ALIAS_CACHE = {"at": 0.0, "map": None}


def hidden_group_ids_for_profiles(profile_ids):
    """Group ids whose name must not be used on any of *profile_ids*."""
    allowed = {int(profile_id) for profile_id in profile_ids or []}
    hidden = []
    groups = (
        ChannelGroup.objects.filter(
            Q(channel_profile__isnull=False) | Q(visible_profiles__isnull=False)
        )
        .distinct()
        .prefetch_related("visible_profiles")
    )
    for group in groups:
        if group.channel_profile_id:
            if group.channel_profile_id not in allowed:
                hidden.append(group.id)
            continue
        visible = {profile.id for profile in group.visible_profiles.all()}
        if visible and not visible.intersection(allowed):
            hidden.append(group.id)
    return hidden


def annotate_profile_group(queryset, profile_ids):
    """Label a channel with the group chosen for one of these playlists."""
    if not profile_ids or "_profile_group_id" in queryset.query.annotations:
        return queryset

    membership = ChannelProfileMembership.objects.filter(
        channel_id=OuterRef("pk"),
        channel_profile_id__in=list(profile_ids),
        enabled=True,
        profile_group_id__isnull=False,
    ).order_by("channel_profile_id")
    return queryset.annotate(
        _profile_group_id=Subquery(membership.values("profile_group_id")[:1]),
        _profile_group_name=Subquery(membership.values("profile_group__name")[:1]),
    )


def exclude_unlisted_hidden_group_channels(queryset, profile_ids):
    """Leave out channels a playlist does not contain when their group is reserved.

    The filter is an alias, not a selected column, so counting and id lookups
    do not compute a display group for every channel.
    """
    profile_ids = [int(profile_id) for profile_id in profile_ids or []]
    if not profile_ids:
        return queryset
    hidden = hidden_group_ids_for_profiles(profile_ids)
    if not hidden:
        return queryset
    on_profile = ChannelProfileMembership.objects.filter(
        channel_profile_id__in=profile_ids,
        channel_id=OuterRef("pk"),
    )
    return queryset.alias(
        _base_group_id=Coalesce("override__channel_group_id", "channel_group_id")
    ).exclude(~Exists(on_profile) & Q(_base_group_id__in=hidden))


def annotate_playlist_group(queryset, profile_ids):
    """Annotate the group name this playlist should display.

    A playlist-specific group wins. Otherwise the channel's own group is used
    when this playlist is allowed to show it. When that group is reserved for
    other playlists, the channel remains and takes the group from its M3U
    stream.
    """
    queryset = annotate_profile_group(queryset, profile_ids)
    if not profile_ids or "_output_group_id" in queryset.query.annotations:
        return queryset

    hidden = hidden_group_ids_for_profiles(profile_ids)
    stream_links = ChannelStream.objects.filter(
        channel_id=OuterRef("pk"),
        stream__channel_group__isnull=False,
    )
    if hidden:
        stream_links = stream_links.exclude(stream__channel_group_id__in=hidden)
    stream_links = stream_links.order_by("order")
    pending = {
        "_stream_group_id": Subquery(
            stream_links.values("stream__channel_group_id")[:1]
        ),
        "_stream_group_name": Subquery(
            stream_links.values("stream__channel_group__name")[:1]
        ),
        "_base_group_id": Coalesce("override__channel_group_id", "channel_group_id"),
        "_base_group_name": Coalesce(
            "override__channel_group__name", "channel_group__name"
        ),
    }
    existing = queryset.query.annotations
    pending = {
        name: expression
        for name, expression in pending.items()
        if name not in existing
    }
    if pending:
        queryset = queryset.annotate(**pending)
    id_whens = [
        When(_profile_group_id__isnull=False, then=F("_profile_group_id")),
    ]
    name_whens = [
        When(_profile_group_id__isnull=False, then=F("_profile_group_name")),
    ]
    if hidden:
        use_stream_group = Q(_base_group_id__in=hidden) & Q(
            _stream_group_id__isnull=False
        )
        id_whens.append(When(use_stream_group, then=F("_stream_group_id")))
        name_whens.append(When(use_stream_group, then=F("_stream_group_name")))
    return queryset.annotate(
        _output_group_id=Case(
            *id_whens,
            default=F("_base_group_id"),
            output_field=IntegerField(),
        ),
        _output_group_name=Case(
            *name_whens,
            default=F("_base_group_name"),
            output_field=CharField(),
        ),
    )


def playlist_membership_group_counts(profile_id):
    """Count enabled channels on one playlist by the group that playlist shows.

    A playlist folder wins. Otherwise the channel group is used, unless that
    group is reserved for other playlists, in which case the stream group is
    used. Groups with no channels on this playlist count as zero.
    """
    from collections import defaultdict

    hidden = set(hidden_group_ids_for_profiles([profile_id]))
    counts = defaultdict(int)
    needs_stream = []
    memberships = (
        ChannelProfileMembership.objects.filter(
            channel_profile_id=profile_id,
            enabled=True,
        )
        .annotate(
            base_id=Coalesce(
                "channel__override__channel_group_id",
                "channel__channel_group_id",
            )
        )
        .values_list("channel_id", "profile_group_id", "base_id")
    )
    for channel_id, folder_id, base_id in memberships.iterator(chunk_size=2000):
        if folder_id:
            counts[folder_id] += 1
            continue
        if base_id and base_id not in hidden:
            counts[base_id] += 1
            continue
        needs_stream.append(channel_id)
    if not needs_stream:
        return dict(counts)
    seen = set()
    stream_rows = (
        ChannelStream.objects.filter(
            channel_id__in=needs_stream,
            stream__channel_group__isnull=False,
        )
        .exclude(stream__channel_group_id__in=hidden)
        .order_by("channel_id", "order", "id")
        .values_list("channel_id", "stream__channel_group_id")
    )
    for channel_id, group_id in stream_rows.iterator(chunk_size=2000):
        if channel_id in seen or not group_id:
            continue
        seen.add(channel_id)
        counts[group_id] += 1
    return dict(counts)


def _olympus_cleaner():
    candidates = [
        Path("/app/bundled_plugins/olympus-guide/transforms.py"),
        Path(__file__).resolve().parents[2]
        / "bundled_plugins"
        / "olympus-guide"
        / "transforms.py",
    ]
    path = next((item for item in candidates if item.is_file()), None)
    if path is None:
        return None
    module_name = "dispatcharr_olympus_transforms"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        return None
    module = sys.modules.get(module_name)
    if module is None:
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
    return module


def group_aliases():
    """Map a leftover group id to the cleaned group the lineup already uses.

    Stream rows can still point at an older group such as ``USA | Sports``.
    The channels themselves live in ``Sports``. A playlist that cannot show
    ``_Favorites`` should file the channel with that existing group.
    """
    now = time.monotonic()
    cached = _ALIAS_CACHE["map"]
    if cached is not None and now - _ALIAS_CACHE["at"] < 30:
        return cached
    alias = {}
    try:
        from django.db.models import Count

        from apps.plugins.models import PluginConfig

        module = _olympus_cleaner()
        if module is None:
            _ALIAS_CACHE["map"] = alias
            _ALIAS_CACHE["at"] = now
            return alias
        config = (
            PluginConfig.objects.filter(name="Olympus Guide").only("settings").first()
        )
        rules = module.Rules.from_settings(config.settings if config else {})
        groups = list(
            ChannelGroup.objects.filter(channel_profile__isnull=True).only("id", "name")
        )
        used_ids = set(
            Channel.objects.exclude(channel_group_id=None)
            .values_list("channel_group_id", flat=True)
            .distinct()
        )
        used_ids.update(
            ChannelOverride.objects.exclude(channel_group_id=None)
            .values_list("channel_group_id", flat=True)
            .distinct()
        )
        by_name = {}
        for group in groups:
            by_name.setdefault(group.name, group)
        for group in groups:
            if group.id in used_ids:
                continue
            cleaned = module.clean_group_name(group.name, rules)
            target = by_name.get(cleaned)
            if target is not None and target.id != group.id and target.id in used_ids:
                alias[group.id] = (target.id, target.name)
    except Exception:
        alias = {}
    _ALIAS_CACHE["map"] = alias
    _ALIAS_CACHE["at"] = now
    return alias


def preferred_group(group_id, group_name):
    if not group_id:
        return group_id, group_name
    aliased = group_aliases().get(group_id)
    if aliased is None:
        return group_id, group_name
    return aliased


def output_group_name(channel, fallback="Default"):
    name = getattr(channel, "_output_group_name", None)
    group_id = getattr(channel, "_output_group_id", None)
    if not name:
        name = getattr(channel, "_profile_group_name", None)
        group_id = getattr(channel, "_profile_group_id", None)
    if not name:
        group = channel.effective_channel_group_obj
        if group is None:
            return fallback
        group_id, name = group.id, group.name
    _preferred_id, preferred_name = preferred_group(group_id, name)
    return preferred_name or fallback


def annotate_profile_epg(queryset, profile_ids):
    """Annotate the guide this playlist uses, when it has its own."""
    profile_ids = [int(profile_id) for profile_id in profile_ids or []]
    if not profile_ids or "_profile_epg_id" in queryset.query.annotations:
        return queryset
    membership = ChannelProfileMembership.objects.filter(
        channel_id=OuterRef("pk"),
        channel_profile_id__in=profile_ids,
        profile_epg_id__isnull=False,
    ).order_by("channel_profile_id")
    return queryset.annotate(
        _profile_epg_id=Subquery(membership.values("profile_epg_id")[:1])
    )


def attach_profile_epg(channels, profile_ids):
    """Use this playlist's guide on loaded channels.

    The channel row itself is not changed, so another playlist keeps its guide.
    """
    profile_ids = [int(profile_id) for profile_id in profile_ids or []]
    if not profile_ids:
        return channels
    if not ChannelProfileMembership.objects.filter(
        channel_profile_id__in=profile_ids,
        profile_epg_id__isnull=False,
    ).exists():
        return channels
    if not isinstance(channels, list):
        channels = list(channels)
    if not channels:
        return channels
    rows = (
        ChannelProfileMembership.objects.filter(
            channel_profile_id__in=profile_ids,
            channel_id__in=[channel.id for channel in channels],
            profile_epg_id__isnull=False,
        )
        .select_related("profile_epg__epg_source")
        .order_by("channel_profile_id")
    )
    by_channel = {}
    for row in rows:
        by_channel.setdefault(row.channel_id, row.profile_epg)
    for channel in channels:
        epg = by_channel.get(channel.id)
        if epg is None:
            continue
        channel._profile_epg_obj = epg
        channel.effective_epg_data_id = epg.id
    return channels


def selected_group_names(value):
    """Split the group filter without breaking a group name that contains a comma."""
    text = (value or "").strip()
    if not text:
        return []
    known = set(ChannelGroup.objects.values_list("name", flat=True))
    if text in known:
        return [text]
    parts = [part for part in text.split(",") if part]
    if not parts:
        return []
    if all(part in known for part in parts) or not any("," in name for name in known):
        return parts
    ordered = sorted(known, key=len, reverse=True)
    chosen = []
    remaining = text
    while remaining:
        match = next(
            (
                name
                for name in ordered
                if remaining.startswith(name)
                and (
                    len(remaining) == len(name)
                    or remaining[len(name) : len(name) + 1] == ","
                )
            ),
            None,
        )
        if match is None:
            piece, _sep, remaining = remaining.partition(",")
            if piece:
                chosen.append(piece)
            continue
        chosen.append(match)
        remaining = remaining[len(match) :]
        if remaining.startswith(","):
            remaining = remaining[1:]
    return chosen


def playlist_group_filter_q(profile_id, names):
    """Channels whose group name on this playlist is one of *names*.

    Matches the Group column: a playlist folder wins, a group reserved for
    other playlists falls through to the stream's group, and a cleaned-up
    leftover group matches the name the table shows. The lookup is a few
    indexed queries, not a display annotation on every channel.
    """
    names = [name for name in names if name]
    if not names:
        return Q(pk__in=[])
    name_set = set(names)
    hidden = set(hidden_group_ids_for_profiles([profile_id]))
    aliases = group_aliases()
    named_groups = ChannelGroup.objects.filter(name__in=name_set).values_list(
        "id", "channel_profile_id"
    )
    owned_ids = [
        group_id
        for group_id, owner_id in named_groups
        if owner_id == profile_id
    ]
    shared_ids = {
        group_id
        for group_id, owner_id in named_groups
        if owner_id is None and group_id not in hidden
    }
    alias_source_ids = {
        source_id
        for source_id, (_target_id, target_name) in aliases.items()
        if target_name in name_set and source_id not in hidden
    }
    query = Q()
    if owned_ids:
        query |= Q(
            id__in=ChannelProfileMembership.objects.filter(
                channel_profile_id=profile_id,
                profile_group_id__in=owned_ids,
            ).values("channel_id")
        )

    has_folder = ChannelProfileMembership.objects.filter(
        channel_profile_id=profile_id,
        channel_id=OuterRef("pk"),
        profile_group_id__isnull=False,
    )
    visible_base_ids = (shared_ids | alias_source_ids) - hidden
    if visible_base_ids:
        base_channels = (
            Channel.objects.annotate(
                _gid=Coalesce("override__channel_group_id", "channel_group_id")
            )
            .filter(_gid__in=visible_base_ids)
            .values("id")
        )
        query |= Q(id__in=base_channels) & ~Exists(has_folder)

    stream_group_ids = shared_ids | {
        source_id
        for source_id, (_target_id, target_name) in aliases.items()
        if target_name in name_set and source_id not in hidden
    }
    if hidden and stream_group_ids:
        first_stream_group = Subquery(
            ChannelStream.objects.filter(
                channel_id=OuterRef("pk"),
                stream__channel_group__isnull=False,
            )
            .exclude(stream__channel_group_id__in=hidden)
            .order_by("order", "id")
            .values("stream__channel_group_id")[:1]
        )
        hidden_base = (
            Channel.objects.annotate(
                _gid=Coalesce("override__channel_group_id", "channel_group_id"),
                _stream_gid=first_stream_group,
            )
            .filter(_gid__in=hidden, _stream_gid__in=stream_group_ids)
            .values("id")
        )
        query |= Q(id__in=hidden_base) & ~Exists(has_folder)
    if not query:
        return Q(pk__in=[])
    return query


def output_group_id(channel, default_id):
    group_id = getattr(channel, "_output_group_id", None)
    if not group_id:
        group_id = getattr(channel, "_profile_group_id", None)
    if not group_id:
        group = channel.effective_channel_group_obj
        group_id = group.id if group else default_id
    preferred_id, _preferred_name = preferred_group(group_id, None)
    return preferred_id or default_id
