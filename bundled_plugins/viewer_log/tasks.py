"""Daily retention. Imported by plugin.py so the worker registers the task."""

from celery import shared_task

TASK = "viewer_log.purge"


def plugin_settings():
    from apps.plugins.models import PluginConfig

    cfg = PluginConfig.objects.filter(key="viewer_log").first()
    if not cfg or not cfg.enabled:
        return None
    return cfg.settings or {}


def _store():
    import importlib.util
    import os
    import sys

    name = "viewer_log_store"
    loaded = sys.modules.get(name)
    if loaded is not None:
        return loaded
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "store.py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@shared_task(name=TASK)
def scheduled_purge():
    store = _store()
    saved = plugin_settings()
    if saved is None:
        return "disabled"
    cfg = store.normalize(saved)
    with store.connect(saved) as conn:
        store.ensure_schema(conn)
        return store.purge(conn, cfg)


def apply_schedule():
    from django_celery_beat.models import CrontabSchedule, PeriodicTask

    cron, _ = CrontabSchedule.objects.get_or_create(
        minute="15",
        hour="4",
        day_of_week="*",
        day_of_month="*",
        month_of_year="*",
        timezone="UTC",
    )
    PeriodicTask.objects.update_or_create(
        name="Viewer Log retention",
        defaults={
            "task": TASK,
            "crontab": cron,
            "interval": None,
            "solar": None,
            "clocked": None,
            "enabled": True,
            "queue": "plugins",
        },
    )
    return "Retention runs daily at 04:15 UTC."
