"""Dispatcharr plugin: the guide edits Dispatcharr does not do on its own.

Names, groups, and empty-guide fills for auto-synced channels are stored on
ChannelOverride, so the next playlist refresh does not wipe them. Revert
clears only the values this plugin wrote.
"""

from __future__ import annotations

import json
from pathlib import Path

from .transforms import (
    Rules,
    clean_channel_name,
    clean_group_name,
    guide_programs,
    matches_country,
)

SOURCE_NAME = "Olympus Guide (plugin)"
LEDGER_NAME = "ledger.json"
RESULT_NAME = "last_result.txt"
HOLD_NAME = "reapply_hold"
SCOPES = {
    "all": ("name", "group", "epg", "hidden"),
    "names": ("name",),
    "groups": ("group",),
    "countries": ("hidden",),
    "guide": ("epg",),
}


class Plugin:
    def get_fields(self, context):
        manifest = json.loads(Path(__file__).with_name("plugin.json").read_text())
        fields = manifest["fields"]
        options = _playlist_options()
        for field in fields:
            if field.get("id") == "account_ids":
                field["options"] = options
            elif field.get("id") == "last_result":
                field["description"] = _saved_result(context.get("data_dir"))
        return fields

    def run(self, action, params, context):
        params = params or {}
        try:
            if action == "preview":
                return _finish(context, _run(context, write=False), reload_ui=True)
            if action == "apply":
                return _finish(context, _run(context, write=True), reload_ui=True)
            if action == "revert":
                return _finish(context, _revert(context), reload_ui=True)
            if action == "on_m3u_refresh":
                settings = context.get("settings") or {}
                if _reapply_held(context.get("data_dir")) or not settings.get("reapply_on_refresh"):
                    return {
                        "status": "ok",
                        "message": "Reapply after refresh is off until the next Apply.",
                    }
                if not settings.get("account_ids"):
                    return {
                        "status": "ok",
                        "message": "No playlist is selected, so nothing was reapplied.",
                    }
                return _finish(context, _run(context, write=True), reload_ui=False)
        except Exception as exc:
            logger = context.get("logger")
            if logger:
                logger.exception("Olympus Guide %s failed", action)
            return {"status": "error", "message": str(exc)}
        return {"status": "error", "message": f"Unknown action: {action}"}


def _finish(context, result, reload_ui):
    text = result.get("message") or ""
    data_dir = context.get("data_dir")
    if data_dir and text:
        path = Path(data_dir)
        path.mkdir(parents=True, exist_ok=True)
        (path / RESULT_NAME).write_text(text)
    if reload_ui and result.get("status") != "error":
        result["_dispatcharr"] = {"refresh": "plugin"}
    return result


def _run(context, write):
    settings = context.get("settings") or {}
    rules = Rules.from_settings(settings)
    accounts, missing_accounts = _selected_accounts(settings)
    if not accounts:
        if missing_accounts:
            return {
                "status": "error",
                "message": "None of the selected playlists were found. Reload the plugin and select them again.",
            }
        return {
            "status": "error",
            "message": "Choose at least one playlist, save, and try again.",
        }
    if not rules.any_enabled:
        return {
            "status": "error",
            "message": "Turn on a channel, group, country, or guide option, save, and try again.",
        }

    Channel, ChannelGroup, ChannelOverride, ChannelStream, EPGData, EPGSource, ProgramData = _models()
    ledger = _load_ledger(context.get("data_dir")) if write else {"channels": {}}
    source = _guide_source(EPGSource) if (write and rules.guide_enabled) else None
    now, zone = _now()
    group_cache = {group.name: group for group in ChannelGroup.objects.only("id", "name")}
    stats = {
        "seen": 0,
        "names": 0,
        "groups": 0,
        "hidden": 0,
        "shown": 0,
        "guides": 0,
        "stream_names": 0,
        "stream_groups": 0,
        "examples": [],
    }

    from django.db.models import Exists, OuterRef, Q

    account_ids = [account.id for account in accounts]
    # A lineup channel that uses one CRX stream as its first source still belongs
    # to the other playlist. Touch a channel only when it was created from the
    # selected playlist, or every one of its streams comes from that playlist.
    own_stream = ChannelStream.objects.filter(
        channel_id=OuterRef("pk"),
        stream__m3u_account_id__in=account_ids,
    )
    other_stream = ChannelStream.objects.filter(channel_id=OuterRef("pk")).exclude(
        stream__m3u_account_id__in=account_ids
    )
    ids = list(
        Channel.objects.filter(
            Q(auto_created_by_id__in=account_ids)
            | (Q(Exists(own_stream)) & ~Q(Exists(other_stream)))
        )
        .order_by("id")
        .values_list("id", flat=True)
    )
    report = context.get("report_progress")
    total = len(ids) or 1
    playlist_line = _playlist_line(Channel, accounts, missing_accounts, len(ids))

    from django.db import transaction

    for offset in range(0, len(ids), 2000):
        batch_ids = ids[offset : offset + 2000]
        channels = _load_channels(Channel, ChannelStream, batch_ids, rules.guide_enabled)
        guide_jobs = []
        for channel in channels:
            stats["seen"] += 1
            entry = ledger["channels"].setdefault(str(channel.id), {})
            raw_name, provider_group = _provider(channel)
            changed = False

            if rules.changes_names:
                changed = _plan_name(
                    channel, entry, raw_name, provider_group, rules, stats, write
                ) or changed
            if rules.changes_groups:
                changed = _plan_group(
                    channel,
                    entry,
                    provider_group,
                    rules,
                    stats,
                    group_cache,
                    ChannelGroup,
                    write,
                ) or changed
            if rules.changes_countries:
                changed = _plan_country(
                    channel, entry, provider_group, rules, stats, write
                ) or changed
            if rules.guide_enabled:
                changed = _plan_guide(
                    channel,
                    entry,
                    _guide_name(channel, entry),
                    source,
                    now,
                    zone,
                    stats,
                    write,
                    guide_jobs,
                ) or changed

            if write and not _entry_alive(entry):
                ledger["channels"].pop(str(channel.id), None)

        if write and guide_jobs:
            _flush_guides(guide_jobs, source, EPGData, ProgramData)
        if write:
            new_overrides = []
            dirty_overrides = []
            dirty_channels = []
            for channel in channels:
                row = _override(channel)
                if getattr(row, "_olympus_new", False):
                    new_overrides.append(row)
                elif getattr(row, "_olympus_dirty", False):
                    dirty_overrides.append(row)
                if getattr(channel, "_olympus_dirty", False):
                    dirty_channels.append(channel)
            with transaction.atomic():
                if new_overrides:
                    ChannelOverride.objects.bulk_create(new_overrides, batch_size=1000)
                _bulk_update_changed(
                    ChannelOverride,
                    dirty_overrides,
                    (
                        ("_olympus_name_set", "name"),
                        ("_olympus_group_set", "channel_group"),
                        ("_olympus_epg_set", "epg_data"),
                    ),
                )
                _bulk_update_changed(
                    Channel,
                    dirty_channels,
                    (
                        ("_olympus_name_set", "name"),
                        ("_olympus_group_set", "channel_group"),
                        ("_olympus_epg_set", "epg_data"),
                        ("_olympus_hidden_set", "hidden_from_output"),
                    ),
                )
            _save_ledger(context.get("data_dir"), ledger)
        if report:
            report(min(99, int((offset + len(batch_ids)) * 100 / total)), "Checking channels")

    _clean_playlist_streams(accounts, rules, stats, write, context.get("report_progress"))
    if rules.guide_enabled:
        _fill_stream_guides(
            accounts,
            stats,
            write,
            now,
            zone,
            source,
            EPGData,
            ProgramData,
            Channel,
            ChannelStream,
        )

    if write:
        _prune_ledger(ledger)
        _save_ledger(context.get("data_dir"), ledger)
        _set_reapply_hold(context.get("data_dir"), False)
    return {"status": "ok", "message": _summary(stats, write, playlist_line)}


def _fill_stream_guides(
    accounts, stats, write, now, zone, source, EPGData, ProgramData, Channel, ChannelStream
):
    """Give playlist streams that are not channels yet a guide parsed from the title.

    Streams that already belong to a channel are left here. The channel pass
    updates a guide when its title changed or its listings ran out. Viewer
    profiles are left alone.
    """
    if not accounts:
        return
    from apps.channels.models import Stream

    account_ids = [account.id for account in accounts]
    linked = set(
        ChannelStream.objects.filter(
            stream__m3u_account_id__in=account_ids
        ).values_list("stream_id", flat=True)
    )
    streams = [
        stream
        for stream in Stream.objects.filter(m3u_account_id__in=account_ids)
        .exclude(channel_group__name="_Favorites")
        .only(
            "id",
            "name",
            "channel_group_id",
            "stream_profile_id",
            "stream_chno",
            "is_adult",
            "is_catchup",
            "catchup_days",
            "is_radio",
            "m3u_account_id",
        )
        if stream.id not in linked
    ]
    if not streams:
        return
    group_ids = {stream.channel_group_id for stream in streams}
    used = {}
    for group_id, number in Channel.objects.filter(channel_group_id__in=group_ids).exclude(
        channel_number=None
    ).values_list("channel_group_id", "channel_number"):
        used.setdefault(group_id, set()).add(number)

    fresh = []
    for stream in streams:
        number = _free_channel_number(used, stream.channel_group_id, stream.stream_chno)
        fresh.append(
            Channel(
                channel_number=number,
                name=(stream.name or "No event")[:512],
                channel_group_id=stream.channel_group_id,
                stream_profile_id=stream.stream_profile_id,
                is_adult=bool(stream.is_adult),
                is_catchup=bool(stream.is_catchup),
                catchup_days=stream.catchup_days or 0,
                is_radio=bool(stream.is_radio),
                auto_created=True,
                auto_created_by_id=stream.m3u_account_id,
                user_level=0,
            )
        )
        stream._olympus_new_channel = True
    if not write:
        stats["guides"] += len(fresh)
        return
    if fresh:
        Channel.objects.bulk_create(fresh, batch_size=1000)
        ChannelStream.objects.bulk_create(
            [
                ChannelStream(channel=channel, stream=stream, order=0)
                for channel, stream in zip(fresh, streams)
            ],
            batch_size=1000,
        )
    targets = list(zip(fresh, streams))
    if not targets:
        return
    if source is None:
        return
    pending = []
    for channel, stream in targets:
        guide_name = (stream.name or channel.name or "No event")[:512]
        rows = guide_programs(guide_name, now, zone)
        pending.append(
            {
                "channel": channel,
                "entry": {"epg": {}},
                "guide_name": guide_name,
                "rows": rows,
            }
        )
        stats["guides"] += 1
        _example(stats, f"Guide: {rows[0][2]}")
    for offset in range(0, len(pending), 1000):
        batch = pending[offset : offset + 1000]
        for job in batch:
            # Keep the guide on the channel row. auto_created stays set in the database.
            job["channel"].auto_created = False
        _flush_guides(batch, source, EPGData, ProgramData)
        Channel.objects.bulk_update(
            [job["channel"] for job in batch if getattr(job["channel"], "_olympus_epg_set", False)],
            ["epg_data"],
        )
    try:
        from apps.output.streaming_chunk_cache import invalidate_epg_chunk_cache

        invalidate_epg_chunk_cache()
    except Exception:
        pass


def _free_channel_number(used, group_id, preferred):
    taken = used.setdefault(group_id, set())
    number = None
    if preferred not in (None, ""):
        try:
            number = float(preferred)
        except (TypeError, ValueError):
            number = None
        if number is not None and (number < 1 or number in taken):
            number = None
    if number is None:
        number = 1.0
        while number in taken:
            number += 1.0
    taken.add(number)
    return number


def _clean_playlist_streams(accounts, rules, stats, write, report):
    """Clean the selected playlist's stream titles and group names.

    CRX is a stream list until channels are created from it. Renaming a group
    that another playlist still uses would change that playlist, so a shared
    group is left alone and only the selected streams are pointed at the
    cleaned name.
    """
    if not accounts or not (rules.changes_names or rules.changes_groups):
        return
    from django.db import transaction
    from apps.channels.models import Channel, ChannelGroup, ChannelOverride, Stream

    account_ids = [account.id for account in accounts]
    if rules.changes_groups:
        group_ids = list(
            Stream.objects.filter(m3u_account_id__in=account_ids)
            .exclude(channel_group_id=None)
            .values_list("channel_group_id", flat=True)
            .distinct()
        )
        for group in ChannelGroup.objects.filter(id__in=group_ids):
            source_name = (group.name or "").strip()
            if not source_name or source_name == "_Favorites":
                continue
            desired = clean_group_name(source_name, rules)
            if not desired or desired == source_name:
                continue
            shared = (
                Stream.objects.filter(channel_group=group)
                .exclude(m3u_account_id__in=account_ids)
                .exists()
                or Channel.objects.filter(channel_group=group).exists()
                or ChannelOverride.objects.filter(channel_group=group).exists()
            )
            with transaction.atomic():
                target = ChannelGroup.objects.filter(
                    name=desired, channel_profile__isnull=True
                ).exclude(pk=group.pk).first()
                if target is None and shared:
                    if write:
                        target = ChannelGroup.objects.create(name=desired)
                if target is not None:
                    if write:
                        Stream.objects.filter(
                            m3u_account_id__in=account_ids, channel_group=group
                        ).update(channel_group=target)
                        if (
                            not Stream.objects.filter(channel_group=group).exists()
                            and not Channel.objects.filter(channel_group=group).exists()
                            and not ChannelOverride.objects.filter(channel_group=group).exists()
                        ):
                            try:
                                group.delete()
                            except Exception:
                                pass
                elif write:
                    group.name = desired
                    group.save(update_fields=["name"])
            stats["stream_groups"] += 1
            _example(stats, f"{source_name}  →  {desired}")

    group_names = {}
    if rules.changes_names:
        group_names = dict(ChannelGroup.objects.values_list("id", "name"))

    if not rules.changes_names:
        return
    dirty = []
    queryset = Stream.objects.filter(m3u_account_id__in=account_ids).only(
        "id", "name", "channel_group_id"
    )
    total = queryset.count() or 1
    seen = 0
    for stream in queryset.iterator(chunk_size=1000):
        seen += 1
        original = stream.name or ""
        group_name = group_names.get(stream.channel_group_id)
        desired = clean_channel_name(original, group_name, rules)
        if desired and desired != original:
            stream.name = desired[:512]
            dirty.append(stream)
            stats["stream_names"] += 1
            _example(stats, f"{original}  →  {desired[:512]}")
        if write and len(dirty) >= 1000:
            Stream.objects.bulk_update(dirty, ["name"])
            dirty = []
        if report and seen % 1000 == 0:
            report(min(99, int(seen * 100 / total)), "Cleaning playlist names")
    if write and dirty:
        Stream.objects.bulk_update(dirty, ["name"])


def _plan_name(channel, entry, raw_name, provider_group, rules, stats, write):
    override = _override(channel)
    group_name = provider_group.name if provider_group is not None else None
    desired = clean_channel_name(raw_name, group_name, rules)
    current = override.name if override is not None and override.name else channel.name
    owned = _owns(entry, "name")
    if override is not None and override.name and not owned and override.name != desired:
        return False
    if not desired or desired == current:
        if owned and desired == current:
            entry["name"]["applied"] = desired
        elif (
            write
            and not owned
            and override is not None
            and override.name == desired
            and desired != channel.name
        ):
            entry["name"] = {"kind": "override", "before": None, "applied": desired}
        return False
    kind = "override" if channel.auto_created else "channel"
    before = entry["name"]["before"] if owned else (
        override.name if kind == "override" and override is not None else channel.name
    )
    entry["name"] = {"kind": kind, "before": before, "applied": desired}
    if write:
        if channel.auto_created:
            row = _ensure_override(channel)
            row.name = desired
            row._olympus_name_set = True
        else:
            channel.name = desired
            channel._olympus_name_set = True
            channel._olympus_dirty = True
    stats["names"] += 1
    _example(stats, f"{current}  →  {desired}")
    return True


def _plan_group(channel, entry, provider_group, rules, stats, cache, ChannelGroup, write):
    provider = provider_group if provider_group is not None and (provider_group.name or "").strip() else None
    if provider is None and channel.channel_group_id:
        provider = channel.channel_group
    if provider is None or not (provider.name or "").strip():
        return False
    source_name = provider.name.strip()
    desired = clean_group_name(source_name, rules)
    if not desired:
        return False
    override = _override(channel)
    owned = _owns(entry, "group")
    display = _display_group_name(channel, override) or source_name
    if display.strip() == "_Favorites" and source_name.strip() != "_Favorites":
        return False
    custom = (
        override is not None
        and override.channel_group_id
        and override.channel_group_id != provider.id
        and not owned
        and display != desired
    )
    if custom:
        return False
    on_provider = override is None or not override.channel_group_id or override.channel_group_id == provider.id
    if source_name == desired and on_provider:
        return False
    kind = "override" if channel.auto_created else "channel"
    previous = entry.get("group") or {}
    before_name = previous.get("before_name") or source_name
    before = previous.get("before") if owned else provider.id
    if write:
        target = _keep_group_name(provider, desired, ChannelGroup, cache)
        if channel.auto_created:
            row = _ensure_override(channel)
            row.channel_group = target
            row._olympus_group_set = True
        elif channel.channel_group_id != target.id:
            channel.channel_group = target
            channel._olympus_group_set = True
            channel._olympus_dirty = True
        applied = target.id
    else:
        applied = provider.id
    entry["group"] = {
        "kind": kind,
        "before": before,
        "before_name": before_name,
        "applied": applied,
        "applied_name": desired,
    }
    stats["groups"] += 1
    _example(stats, f"{source_name}  →  {desired}")
    return True


def _keep_group_name(provider, desired, ChannelGroup, cache):
    """Rename the channel's current group. Do not create a second group."""
    renamed = cache.setdefault("_renamed_ids", set())
    if provider.id in renamed and provider.name == desired:
        return provider
    other = ChannelGroup.objects.filter(
        name=desired, channel_profile__isnull=True
    ).exclude(pk=provider.pk).first()
    if other is not None:
        _absorb_group(other, provider)
        cache.pop(other.name, None)
    if provider.name != desired:
        cache.pop(provider.name, None)
        provider.name = desired
        provider.save(update_fields=["name"])
    cache[desired] = provider
    renamed.add(provider.id)
    return provider


def _absorb_group(extra, keeper):
    """Move every reference off a duplicate group so the original row can keep its name."""
    from apps.channels.models import Channel, ChannelOverride

    Channel.objects.filter(channel_group_id=extra.pk).update(channel_group=keeper)
    ChannelOverride.objects.filter(channel_group_id=extra.pk).update(channel_group=keeper)
    try:
        from apps.channels.models import Stream

        Stream.objects.filter(channel_group_id=extra.pk).update(channel_group=keeper)
    except Exception:
        pass
    extra.name = f"olympus-removed-{extra.pk}"
    extra.save(update_fields=["name"])
    try:
        extra.delete()
    except Exception:
        return


def _plan_country(channel, entry, provider_group, rules, stats, write):
    group_name = provider_group.name if provider_group is not None else ""
    matched = matches_country(group_name, rules.countries)
    owned = _owns(entry, "hidden")
    if matched and not channel.hidden_from_output:
        before = entry.get("hidden", {}).get("before", False)
        entry["hidden"] = {"before": before, "applied": True}
        if write:
            channel.hidden_from_output = True
            channel._olympus_hidden_set = True
            channel._olympus_dirty = True
        stats["hidden"] += 1
        _example(stats, f"Hide {channel.name} ({matched})")
        return True
    if not matched and owned and channel.hidden_from_output and entry["hidden"].get("applied") is True:
        if write:
            channel.hidden_from_output = bool(entry["hidden"].get("before"))
            channel._olympus_hidden_set = True
            channel._olympus_dirty = True
        entry.pop("hidden", None)
        stats["shown"] += 1
        _example(stats, f"Show {channel.name}")
        return True
    return False


def _plan_guide(channel, entry, guide_name, source, now, zone, stats, write, pending):
    override = _override(channel)
    current = _effective_epg(channel, override)
    owned = _owns(entry, "epg")
    ours = current is not None and _is_our_epg(current, source)
    if current is not None and not ours:
        return False
    if not guide_name:
        return False
    rows = guide_programs(guide_name, now, zone)
    if ours and not _guide_stale(current, rows, now):
        return False
    kind = "override" if channel.auto_created else "channel"
    before = entry["epg"]["before"] if owned else (
        override.epg_data_id if kind == "override" and override is not None else channel.epg_data_id
    )
    applied = current.id if current is not None else None
    entry["epg"] = {"kind": kind, "before": before, "applied": applied}
    if write:
        pending.append(
            {
                "channel": channel,
                "entry": entry,
                "guide_name": guide_name[:512],
                "rows": rows,
            }
        )
    stats["guides"] += 1
    _example(stats, f"Guide: {rows[0][2]}")
    return True


def _flush_guides(pending, source, EPGData, ProgramData):
    """Write a whole batch of dummy guides in a few queries."""
    if not pending or source is None:
        return
    by_tvg = {f"olympus-{job['channel'].id}": job for job in pending}
    existing = {
        row.tvg_id: row
        for row in EPGData.objects.filter(epg_source=source, tvg_id__in=list(by_tvg))
    }
    missing = [
        EPGData(tvg_id=tvg, epg_source=source, name=job["guide_name"])
        for tvg, job in by_tvg.items()
        if tvg not in existing
    ]
    if missing:
        for row in EPGData.objects.bulk_create(missing, batch_size=1000):
            existing[row.tvg_id] = row
    renamed = []
    for tvg, job in by_tvg.items():
        epg = existing[tvg]
        if epg.name != job["guide_name"]:
            epg.name = job["guide_name"]
            renamed.append(epg)
        job["epg"] = epg
    if renamed:
        EPGData.objects.bulk_update(renamed, ["name"])
    epg_ids = [job["epg"].id for job in by_tvg.values()]
    ProgramData.objects.filter(epg_id__in=epg_ids).delete()
    programs = [
        ProgramData(
            epg=job["epg"],
            start_time=start,
            end_time=end,
            title=title,
            description="Filled from the channel name by Olympus Guide.",
            custom_properties={"olympus_guide": True},
        )
        for job in by_tvg.values()
        for start, end, title in job["rows"]
    ]
    if programs:
        ProgramData.objects.bulk_create(programs, batch_size=2000)
    for job in by_tvg.values():
        epg = job["epg"]
        channel = job["channel"]
        job["entry"]["epg"]["applied"] = epg.id
        if channel.auto_created:
            row = _ensure_override(channel)
            row.epg_data = epg
            row._olympus_epg_set = True
        else:
            channel.epg_data = epg
            channel._olympus_epg_set = True
            channel._olympus_dirty = True


def _guide_name(channel, entry):
    saved = entry.get("name") or {}
    if saved.get("applied"):
        return saved["applied"]
    override = _override(channel)
    if override is not None and override.name:
        return override.name
    return channel.name or ""


def _revert(context):
    settings = context.get("settings") or {}
    scope = SCOPES.get(settings.get("revert_scope") or "all", SCOPES["all"])
    data_dir = context.get("data_dir")
    _pause_reapply(data_dir)
    ledger = _load_ledger(data_dir)
    if not ledger["channels"]:
        return {
            "status": "ok",
            "message": "Nothing to revert. A playlist refresh will not apply these rules again. Press Apply when you want them back on.",
        }

    Channel, ChannelGroup, ChannelOverride, _ChannelStream, EPGData, _EPGSource, ProgramData = _models()
    restored = {"name": 0, "group": 0, "epg": 0, "hidden": 0}
    skipped = 0
    ids = [int(key) for key in ledger["channels"] if str(key).isdigit()]
    from django.db import transaction

    for offset in range(0, len(ids), 2000):
        batch_ids = ids[offset : offset + 2000]
        channels = {
            channel.id: channel
            for channel in Channel.objects.filter(id__in=batch_ids).select_related(
                "override", "channel_group", "epg_data"
            )
        }
        dirty_overrides = []
        delete_overrides = []
        dirty_channels = []
        drop_epg = []
        for channel_id in batch_ids:
            channel = channels.get(channel_id)
            entry = ledger["channels"].get(str(channel_id)) or {}
            if channel is None:
                for key in scope:
                    entry.pop(key, None)
                if not _entry_alive(entry):
                    ledger["channels"].pop(str(channel_id), None)
                continue
            override = _override(channel)
            for key in scope:
                if key == "group" and (entry.get("group") or {}).get("before_name"):
                    outcome = _revert_group_name(channel, override, entry, ChannelGroup)
                else:
                    outcome = _revert_field(channel, override, entry, key, drop_epg)
                if outcome == "restored":
                    restored[key] += 1
                elif outcome == "skipped":
                    skipped += 1
            if override is not None and getattr(override, "_olympus_dirty", False):
                if override.pk and not override.has_any_override():
                    delete_overrides.append(override.pk)
                else:
                    dirty_overrides.append(override)
            if getattr(channel, "_olympus_dirty", False):
                dirty_channels.append(channel)
            if not _entry_alive(entry):
                ledger["channels"].pop(str(channel_id), None)
        with transaction.atomic():
            if dirty_overrides:
                ChannelOverride.objects.bulk_update(
                    dirty_overrides, ["name", "channel_group", "epg_data"]
                )
            if delete_overrides:
                ChannelOverride.objects.filter(pk__in=delete_overrides).delete()
            if dirty_channels:
                Channel.objects.bulk_update(
                    dirty_channels,
                    ["name", "channel_group", "epg_data", "hidden_from_output"],
                )
            if drop_epg and "epg" in scope:
                ProgramData.objects.filter(epg_id__in=drop_epg).delete()
                EPGData.objects.filter(id__in=drop_epg, tvg_id__startswith="olympus-").delete()

    _save_ledger(data_dir, ledger)

    parts = []
    labels = {
        "name": "channel names",
        "group": "groups",
        "hidden": "country hides",
        "epg": "guides",
    }
    for key, label in labels.items():
        if key in scope and restored[key]:
            parts.append(f"{restored[key]} {label}")
    if not parts:
        message = "Nothing was put back."
    else:
        message = "Restored " + ", ".join(parts) + "."
    if skipped:
        message += f" Left {skipped} alone because they were edited after Apply."
    message += " Auto-synced channels that this plugin overrode are showing the provider stream values again."
    message += " A playlist refresh will not apply these rules again. Press Apply when you want them back on."
    return {"status": "ok", "message": message, "restored": restored, "skipped": skipped}


def _revert_group_name(channel, override, entry, ChannelGroup):
    """Put the original group label back on the same group row."""
    saved = entry.get("group") or {}
    before_name = (saved.get("before_name") or "").strip()
    applied_name = (saved.get("applied_name") or "").strip()
    if not before_name:
        return "absent"
    current = _display_group_name(channel, override)
    if applied_name and current and current not in (applied_name, before_name):
        return "skipped"
    group = None
    if override is not None and override.channel_group_id:
        group = override.channel_group
    elif channel.channel_group_id:
        group = channel.channel_group
    if group is None:
        entry.pop("group", None)
        return "restored"
    clash = ChannelGroup.objects.filter(
        name=before_name, channel_profile__isnull=True
    ).exclude(pk=group.pk).first()
    if clash is not None:
        if channel.auto_created and override is not None:
            override.channel_group = clash
            override._olympus_dirty = True
        else:
            channel.channel_group = clash
            channel._olympus_dirty = True
    elif group.name != before_name:
        group.name = before_name
        group.save(update_fields=["name"])
    entry.pop("group", None)
    return "restored"


def _revert_field(channel, override, entry, key, drop_epg):
    saved = entry.get(key)
    if not saved:
        return "absent"
    if key == "hidden":
        if bool(channel.hidden_from_output) != bool(saved.get("applied")):
            return "skipped"
        channel.hidden_from_output = bool(saved.get("before"))
        channel._olympus_dirty = True
        entry.pop("hidden", None)
        return "restored"
    kind = saved.get("kind")
    applied = saved.get("applied")
    before = saved.get("before")
    if key == "name":
        current = override.name if kind == "override" and override is not None else channel.name
        if current != applied:
            return "skipped"
        _write_back(channel, override, kind, "name", before)
    elif key == "group":
        current = (
            override.channel_group_id
            if kind == "override" and override is not None
            else channel.channel_group_id
        )
        if applied is not None and current != applied:
            return "skipped"
        _write_back(channel, override, kind, "channel_group_id", before)
    elif key == "epg":
        current = (
            override.epg_data_id
            if kind == "override" and override is not None
            else channel.epg_data_id
        )
        if applied is not None and current != applied:
            return "skipped"
        _write_back(channel, override, kind, "epg_data_id", before)
        if applied:
            drop_epg.append(applied)
    else:
        return "absent"
    entry.pop(key, None)
    return "restored"


def _write_back(channel, override, kind, field, before):
    if kind == "override":
        row = override
        if row is None:
            return
        setattr(row, field, before)
        row._olympus_dirty = True
        return
    setattr(channel, field, before)
    channel._olympus_dirty = True


def _guide_stale(epg, rows, now):
    cached = getattr(epg, "_prefetched_objects_cache", None) or {}
    if "programs" in cached:
        existing = list(cached["programs"])
    else:
        try:
            existing = list(epg.programs.all())
        except Exception:
            return True
    if not existing:
        return True
    titles = {row[2] for row in rows}
    have = {item.title for item in existing}
    covers = max(item.end_time for item in existing) > now
    return not covers or not titles.issubset(have)


def _is_our_epg(epg, source):
    if getattr(epg, "tvg_id", "") and str(epg.tvg_id).startswith("olympus-"):
        return True
    return source is not None and epg.epg_source_id == source.id


def _effective_epg(channel, override):
    if override is not None and override.epg_data_id:
        return override.epg_data
    return channel.epg_data


def _guide_source(EPGSource):
    source, _created = EPGSource.objects.get_or_create(
        name=SOURCE_NAME,
        defaults={
            "source_type": "dummy",
            "is_active": True,
            "refresh_interval": 0,
            "status": EPGSource.STATUS_SUCCESS,
            "custom_properties": {"olympus_guide": True},
        },
    )
    if source.source_type != "dummy":
        raise RuntimeError(
            f"An EPG source named {SOURCE_NAME} already exists and is not a dummy source. Rename it, then run Apply again."
        )
    return source


def _ensure_override(channel):
    current = _override(channel)
    if current is not None:
        if not getattr(current, "_olympus_new", False):
            current._olympus_dirty = True
        return current
    from apps.channels.models import ChannelOverride

    created = ChannelOverride(channel=channel)
    created._olympus_new = True
    channel._olympus_override = created
    return created


def _override(channel):
    held = getattr(channel, "_olympus_override", None)
    if held is not None:
        return held
    try:
        return channel.override
    except Exception:
        return None


def _provider(channel):
    links = list(channel.channelstream_set.all())
    stream = links[0].stream if links else None
    raw_name = (stream.name if stream is not None and stream.name else channel.name) or ""
    if stream is not None and stream.channel_group_id:
        return raw_name, stream.channel_group
    return raw_name, channel.channel_group


def _display_group_name(channel, override):
    if override is not None and override.channel_group_id:
        return override.channel_group.name
    if channel.channel_group_id:
        return channel.channel_group.name
    return ""


def _load_channels(Channel, ChannelStream, batch_ids, guide=False):
    from django.db.models import Prefetch

    streams = ChannelStream.objects.select_related("stream__channel_group").order_by("order")
    prefetches = [Prefetch("channelstream_set", queryset=streams)]
    if guide:
        from apps.epg.models import ProgramData

        ours = ProgramData.objects.filter(epg__tvg_id__startswith="olympus-")
        prefetches.append(Prefetch("epg_data__programs", queryset=ours))
        prefetches.append(Prefetch("override__epg_data__programs", queryset=ours))
    return list(
        Channel.objects.filter(id__in=batch_ids)
        .select_related(
            "channel_group",
            "override",
            "override__channel_group",
            "override__epg_data",
            "override__epg_data__epg_source",
            "epg_data",
            "epg_data__epg_source",
        )
        .prefetch_related(*prefetches)
    )


def _models():
    try:
        from apps.channels.models import Channel, ChannelGroup, ChannelOverride, ChannelStream
        from apps.epg.models import EPGData, EPGSource, ProgramData
    except Exception as exc:
        raise RuntimeError(
            "Olympus Guide has to run inside Dispatcharr 0.25 or newer."
        ) from exc
    return Channel, ChannelGroup, ChannelOverride, ChannelStream, EPGData, EPGSource, ProgramData


def _now():
    from django.utils import timezone

    current = timezone.localtime()
    return current, timezone.get_current_timezone()


def _owns(entry, key):
    return key in entry


def _entry_alive(entry):
    return any(key in entry for key in ("name", "group", "epg", "hidden"))


def _prune_ledger(ledger):
    stale = [key for key, entry in ledger["channels"].items() if not _entry_alive(entry)]
    for key in stale:
        del ledger["channels"][key]


def _example(stats, text):
    if len(stats["examples"]) < 8:
        stats["examples"].append(text)


def _summary(stats, write, playlist_line):
    verb = "Updated" if write else "Would update"
    parts = [f"{verb} {stats['names']} channel names"]
    parts.append(f"{stats['groups']} groups")
    parts.append(f"{stats.get('stream_names', 0)} playlist titles")
    parts.append(f"{stats.get('stream_groups', 0)} playlist groups")
    if stats["hidden"] or stats["shown"]:
        parts.append(f"hid {stats['hidden']} and showed {stats['shown']}")
    parts.append(f"filled {stats['guides']} empty guides")
    message = f"{playlist_line} {', '.join(parts)}."
    if stats["examples"]:
        message += "\n\n" + "\n".join(stats["examples"])
        extra = (
            stats["names"] + stats["groups"] + stats["hidden"] + stats["shown"] + stats["guides"]
            - len(stats["examples"])
        )
        if extra > 0:
            message += f"\n…and {extra} more."
    elif write:
        message += " Everything selected already matched these rules."
    else:
        message += " Nothing selected would change."
    if stats["groups"]:
        message += " Only the leading USA | was removed. The rest of each group name stays on that same group."
    return message


def _selected_accounts(settings):
    tokens = []
    for item in settings.get("account_ids") or []:
        if isinstance(item, dict):
            item = item.get("value", item.get("id", item.get("label")))
        if item is None:
            continue
        text = str(item).strip()
        if text:
            tokens.append(text)
    if not tokens:
        return [], []
    try:
        from apps.m3u.models import M3UAccount

        rows = list(M3UAccount.objects.all().only("id", "name"))
    except Exception:
        rows = []
    by_id = {str(row.id): row for row in rows}
    by_name = {}
    for row in rows:
        by_name.setdefault(row.name.casefold(), row)
    found = []
    missing = []
    seen = set()
    for token in tokens:
        account = by_id.get(token) or by_name.get(token.casefold())
        if account is None:
            missing.append(token)
            continue
        if account.id in seen:
            continue
        seen.add(account.id)
        found.append(account)
    return found, missing


def _playlist_line(Channel, accounts, missing, total):
    from django.db.models import Q

    bits = []
    for account in accounts:
        count = (
            Channel.objects.filter(
                Q(streams__m3u_account_id=account.id) | Q(auto_created_by_id=account.id)
            )
            .distinct()
            .count()
        )
        bits.append(f"{account.name} ({count})")
    line = "Playlists: " + ", ".join(bits) + f". {total} channels in total."
    if missing:
        line += " Not found: " + ", ".join(missing) + "."
    return line


def _playlist_options():
    try:
        from apps.m3u.models import M3UAccount
    except Exception:
        return []
    return [
        {"value": str(account.id), "label": account.name}
        for account in M3UAccount.objects.order_by("name")
    ]


def _bulk_update_changed(model, rows, flags):
    buckets = {}
    for row in rows:
        fields = [name for flag, name in flags if getattr(row, flag, False)]
        if not fields:
            continue
        buckets.setdefault(tuple(fields), []).append(row)
    for fields, batch in buckets.items():
        model.objects.bulk_update(batch, list(fields))


def _hold_path(data_dir):
    if not data_dir:
        return None
    return Path(data_dir) / HOLD_NAME


def _reapply_held(data_dir):
    path = _hold_path(data_dir)
    return path is not None and path.exists()


def _set_reapply_hold(data_dir, held):
    path = _hold_path(data_dir)
    if path is None:
        return
    if held:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("paused until the next Apply\n")
    elif path.exists():
        path.unlink()


def _pause_reapply(data_dir):
    """Stop the next M3U refresh from writing the rules back after a revert."""
    _set_reapply_hold(data_dir, True)
    try:
        from apps.plugins.context import current_plugin_key
        from apps.plugins.models import PluginConfig

        key = current_plugin_key()
        rows = (
            PluginConfig.objects.filter(key=key)
            if key
            else PluginConfig.objects.filter(name="Olympus Guide")
        )
        for cfg in rows:
            settings = dict(cfg.settings or {})
            if not settings.get("reapply_on_refresh"):
                continue
            settings["reapply_on_refresh"] = False
            cfg.settings = settings
            cfg.save(update_fields=["settings", "updated_at"])
    except Exception:
        return


def _ledger_path(data_dir):
    if not data_dir:
        return None
    return Path(data_dir) / LEDGER_NAME


def _load_ledger(data_dir):
    path = _ledger_path(data_dir)
    if path is None or not path.exists():
        return {"version": 1, "channels": {}}
    try:
        payload = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {"version": 1, "channels": {}}
    payload.setdefault("channels", {})
    return payload


def _save_ledger(data_dir, ledger):
    path = _ledger_path(data_dir)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(ledger))
    temporary.replace(path)


def _saved_result(data_dir):
    if not data_dir:
        return "No preview or apply has been run yet."
    path = Path(data_dir) / RESULT_NAME
    if not path.exists():
        return "No preview or apply has been run yet."
    text = path.read_text().strip()
    return text[:3500] or "No preview or apply has been run yet."
