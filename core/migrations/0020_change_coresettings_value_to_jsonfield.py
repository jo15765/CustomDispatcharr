
import json
import zoneinfo
from django.conf import settings as django_settings
from django.db import migrations, models


def convert_string_to_json(apps, schema_editor):
    """Convert existing string values to appropriate JSON types before changing column type"""
    CoreSettings = apps.get_model("core", "CoreSettings")

    for setting in CoreSettings.objects.all():
        value = setting.value

        if not value:
            setting.value = json.dumps("")
            setting.save(update_fields=['value'])
            continue

        if value.startswith('{') or value.startswith('['):
            try:
                parsed = json.loads(value)
                setting.value = json.dumps(parsed)
                setting.save(update_fields=['value'])
                continue
            except (json.JSONDecodeError, ValueError):
                pass

        try:
            if '.' not in value and value.lstrip('-').isdigit():
                setting.value = json.dumps(int(value))
                setting.save(update_fields=['value'])
                continue
            float_val = float(value)
            setting.value = json.dumps(float_val)
            setting.save(update_fields=['value'])
            continue
        except (ValueError, AttributeError):
            pass

        if value.lower() in ('true', 'false', '1', '0', 'yes', 'no', 'on', 'off'):
            bool_val = value.lower() in ('true', '1', 'yes', 'on')
            setting.value = json.dumps(bool_val)
            setting.save(update_fields=['value'])
            continue

        setting.value = json.dumps(value)
        setting.save(update_fields=['value'])


def consolidate_settings(apps, schema_editor):
    """Consolidate individual setting rows into grouped JSON objects."""
    CoreSettings = apps.get_model("core", "CoreSettings")

    def get_value(key, default=None):
        try:
            obj = CoreSettings.objects.get(key=key)
            return obj.value if obj.value is not None else default
        except CoreSettings.DoesNotExist:
            return default

    stream_settings = {
        "default_user_agent": get_value("default-user-agent"),
        "default_stream_profile": get_value("default-stream-profile"),
        "m3u_hash_key": get_value("m3u-hash-key", ""),
        "preferred_region": get_value("preferred-region"),
        "auto_import_mapped_files": get_value("auto-import-mapped-files"),
    }
    CoreSettings.objects.update_or_create(
        key="stream_settings",
        defaults={"name": "Stream Settings", "value": stream_settings}
    )

    dvr_settings = {
        "tv_template": get_value("dvr-tv-template", "TV_Shows/{show}/S{season:02d}E{episode:02d}.mkv"),
        "movie_template": get_value("dvr-movie-template", "Movies/{title} ({year}).mkv"),
        "tv_fallback_dir": get_value("dvr-tv-fallback-dir", "TV_Shows"),
        "tv_fallback_template": get_value("dvr-tv-fallback-template", "TV_Shows/{show}/{start}.mkv"),
        "movie_fallback_template": get_value("dvr-movie-fallback-template", "Movies/{start}.mkv"),
        "comskip_enabled": bool(get_value("dvr-comskip-enabled", False)),
        "comskip_custom_path": get_value("dvr-comskip-custom-path", ""),
        "pre_offset_minutes": int(get_value("dvr-pre-offset-minutes", 0) or 0),
        "post_offset_minutes": int(get_value("dvr-post-offset-minutes", 0) or 0),
        "series_rules": get_value("dvr-series-rules", []),
    }
    CoreSettings.objects.update_or_create(
        key="dvr_settings",
        defaults={"name": "DVR Settings", "value": dvr_settings}
    )

    backup_settings = {
        "schedule_enabled": get_value("backup_schedule_enabled") if get_value("backup_schedule_enabled") is not None else True,
        "schedule_frequency": get_value("backup_schedule_frequency") or "daily",
        "schedule_time": get_value("backup_schedule_time") or "03:00",
        "schedule_day_of_week": get_value("backup_schedule_day_of_week") if get_value("backup_schedule_day_of_week") is not None else 0,
        "retention_count": get_value("backup_retention_count") if get_value("backup_retention_count") is not None else 3,
        "schedule_cron_expression": get_value("backup_schedule_cron_expression") or "",
    }
    CoreSettings.objects.update_or_create(
        key="backup_settings",
        defaults={"name": "Backup Settings", "value": backup_settings}
    )

    default_time_zone = (
        getattr(django_settings, "DISPATCHARR_DISPLAY_TZ", None) or "UTC"
    )
    try:
        zoneinfo.ZoneInfo(default_time_zone)
    except Exception:
        default_time_zone = "UTC"
    system_settings = {
        "time_zone": get_value("system-time-zone", default_time_zone),
        "max_system_events": int(get_value("max-system-events", 100) or 100),
    }
    CoreSettings.objects.update_or_create(
        key="system_settings",
        defaults={"name": "System Settings", "value": system_settings}
    )

    try:
        old_proxy = CoreSettings.objects.get(key="proxy-settings")
        old_proxy.key = "proxy_settings"
        old_proxy.save()
    except CoreSettings.DoesNotExist:
        pass

    proxy_obj, proxy_created = CoreSettings.objects.get_or_create(
        key="proxy_settings",
        defaults={
            "name": "Proxy Settings",
            "value": {
                "buffering_timeout": 15,
                "buffering_speed": 1.0,
                "redis_chunk_ttl": 60,
                "channel_shutdown_delay": 0,
                "channel_init_grace_period": 5,
            }
        }
    )

    try:
        old_network = CoreSettings.objects.get(key="network-access")
        old_network.key = "network_access"
        old_network.save()
    except CoreSettings.DoesNotExist:
        pass

    network_obj, network_created = CoreSettings.objects.get_or_create(
        key="network_access",
        defaults={
            "name": "Network Access",
            "value": {}
        }
    )
    grouped_keys = ["stream_settings", "dvr_settings", "backup_settings", "system_settings", "proxy_settings", "network_access"]
    CoreSettings.objects.exclude(key__in=grouped_keys).delete()


def reverse_migration(apps, schema_editor):
    """Reverse migration: split grouped settings and convert JSON back to strings"""
    CoreSettings = apps.get_model("core", "CoreSettings")

    def create_setting(key, name, value):
        if isinstance(value, str):
            str_value = value
        elif isinstance(value, bool):
            str_value = "true" if value else "false"
        elif isinstance(value, (int, float)):
            str_value = str(value)
        elif isinstance(value, (dict, list)):
            str_value = json.dumps(value)
        elif value is None:
            str_value = ""
        else:
            str_value = str(value)

        CoreSettings.objects.update_or_create(
            key=key,
            defaults={"name": name, "value": str_value}
        )

    try:
        stream = CoreSettings.objects.get(key="stream_settings")
        if isinstance(stream.value, dict):
            create_setting("default_user_agent", "Default User Agent", stream.value.get("default_user_agent"))
            create_setting("default_stream_profile", "Default Stream Profile", stream.value.get("default_stream_profile"))
            create_setting("stream_hash_key", "Stream Hash Key", stream.value.get("m3u_hash_key", ""))
            create_setting("preferred_region", "Preferred Region", stream.value.get("preferred_region"))
            create_setting("auto_import_mapped_files", "Auto Import Mapped Files", stream.value.get("auto_import_mapped_files"))
        stream.delete()
    except CoreSettings.DoesNotExist:
        pass

    try:
        dvr = CoreSettings.objects.get(key="dvr_settings")
        if isinstance(dvr.value, dict):
            create_setting("dvr_tv_template", "DVR TV Template", dvr.value.get("tv_template", "TV_Shows/{show}/S{season:02d}E{episode:02d}.mkv"))
            create_setting("dvr_movie_template", "DVR Movie Template", dvr.value.get("movie_template", "Movies/{title} ({year}).mkv"))
            create_setting("dvr_tv_fallback_dir", "DVR TV Fallback Dir", dvr.value.get("tv_fallback_dir", "TV_Shows"))
            create_setting("dvr_tv_fallback_template", "DVR TV Fallback Template", dvr.value.get("tv_fallback_template", "TV_Shows/{show}/{start}.mkv"))
            create_setting("dvr_movie_fallback_template", "DVR Movie Fallback Template", dvr.value.get("movie_fallback_template", "Movies/{start}.mkv"))
            create_setting("dvr_comskip_enabled", "DVR Comskip Enabled", dvr.value.get("comskip_enabled", False))
            create_setting("dvr_comskip_custom_path", "DVR Comskip Custom Path", dvr.value.get("comskip_custom_path", ""))
            create_setting("dvr_pre_offset_minutes", "DVR Pre Offset Minutes", dvr.value.get("pre_offset_minutes", 0))
            create_setting("dvr_post_offset_minutes", "DVR Post Offset Minutes", dvr.value.get("post_offset_minutes", 0))
            create_setting("dvr_series_rules", "DVR Series Rules", dvr.value.get("series_rules", []))
        dvr.delete()
    except CoreSettings.DoesNotExist:
        pass

    try:
        backup = CoreSettings.objects.get(key="backup_settings")
        if isinstance(backup.value, dict):
            create_setting("backup_schedule_enabled", "Backup Schedule Enabled", backup.value.get("schedule_enabled", False))
            create_setting("backup_schedule_frequency", "Backup Schedule Frequency", backup.value.get("schedule_frequency", "weekly"))
            create_setting("backup_schedule_time", "Backup Schedule Time", backup.value.get("schedule_time", "02:00"))
            create_setting("backup_schedule_day_of_week", "Backup Schedule Day of Week", backup.value.get("schedule_day_of_week", 0))
            create_setting("backup_retention_count", "Backup Retention Count", backup.value.get("retention_count", 7))
            create_setting("backup_schedule_cron_expression", "Backup Schedule Cron Expression", backup.value.get("schedule_cron_expression", ""))
        backup.delete()
    except CoreSettings.DoesNotExist:
        pass

    try:
        system = CoreSettings.objects.get(key="system_settings")
        if isinstance(system.value, dict):
            create_setting("system_time_zone", "System Time Zone", system.value.get("time_zone", "UTC"))
            create_setting("max_system_events", "Max System Events", system.value.get("max_system_events", 100))
        system.delete()
    except CoreSettings.DoesNotExist:
        pass


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0019_add_vlc_stream_profile'),
    ]

    operations = [
        migrations.RunPython(convert_string_to_json, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='coresettings',
            name='value',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.RunPython(consolidate_settings, reverse_migration),
    ]
