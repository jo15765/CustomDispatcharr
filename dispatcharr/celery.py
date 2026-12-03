import os
from celery import Celery
import logging
from celery.signals import task_postrun, task_prerun, worker_process_init, worker_ready, worker_shutdown

from dispatcharr.startup_log import configure_early_logging

logger = logging.getLogger(__name__)

DEFAULT_LOG_LEVEL = 'DEBUG'

def get_effective_log_level():
    env_level = os.environ.get('DISPATCHARR_LOG_LEVEL', '').upper()
    if env_level and not env_level.startswith('$(') and not env_level.startswith('%('):
        return env_level

    try:
        if os.path.exists('/tmp/dispatcharr_log_level'):
            with open('/tmp/dispatcharr_log_level', 'r') as f:
                file_level = f.read().strip().upper()
                if file_level:
                    return file_level
    except:
        pass

    return DEFAULT_LOG_LEVEL

effective_log_level = get_effective_log_level()
configure_early_logging(effective_log_level)

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'dispatcharr.settings')
app = Celery("dispatcharr")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@worker_process_init.connect(weak=False)
def init_worker_process(**_kwargs):
    from django.db import connections

    try:
        connections.close_all()
    except Exception:
        logger.warning("Failed to close inherited DB connections after fork", exc_info=True)

    try:
        from apps.plugins.loader import PluginManager
        PluginManager.get().discover_plugins(sync_db=False)
    except Exception:
        logger.exception("plugin discovery on worker_process_init failed")


@worker_shutdown.connect(weak=False)
def release_plugin_leaderships_on_shutdown(**_kwargs):
    """Best-effort graceful leadership release (see PluginManager
    release_all_leaderships). Not the only safety net for leader-election
    plugins; a hard kill (SIGKILL/OOM) never fires this signal, which is
    why the Redis lease also has a TTL that expires on its own."""
    try:
        from apps.plugins.loader import PluginManager
        PluginManager.get().release_all_leaderships()
    except Exception:
        logger.exception("plugin leadership release on worker_shutdown failed")


app.conf.update(
    worker_log_level=effective_log_level,
    worker_log_format='%(asctime)s %(levelname)s %(name)s: %(message)s',
    beat_log_level=effective_log_level,
    worker_hijack_root_logger=False,
    worker_task_log_format='%(asctime)s %(levelname)s %(task_name)s: %(message)s',
)

app.conf.task_routes = {
    'apps.channels.tasks.run_recording': {'queue': 'dvr'},
}


@task_prerun.connect
def reset_db_connection_before_task(**kwargs):
    """Discard stale DB connections before each task (Celery workers are long-lived)."""
    from django.db import close_old_connections

    try:
        close_old_connections()
    except Exception:
        pass


@task_postrun.connect
def cleanup_task_memory(**kwargs):
    """Clean up memory and database connections after each task completes"""
    from django.db import close_old_connections

    task_name = kwargs.get('task').name if kwargs.get('task') else ''

    try:
        close_old_connections()
    except Exception:
        pass

    memory_intensive_tasks = [
        'apps.m3u.tasks.refresh_single_m3u_account',
        'apps.m3u.tasks.refresh_m3u_accounts',
        'apps.m3u.tasks.refresh_m3u_groups',
        'apps.m3u.tasks.process_m3u_batch',
        'apps.m3u.tasks.process_xc_category',
        'apps.m3u.tasks.sync_auto_channels',
        'apps.epg.tasks.refresh_epg_data',
        'apps.epg.tasks.refresh_all_epg_data',
        'apps.epg.tasks.parse_programs_for_source',
        'apps.epg.tasks.parse_programs_for_tvg_id',
        'apps.epg.tasks.build_programme_index_task',
        'apps.channels.tasks.match_epg_channels',
        'apps.channels.tasks.match_selected_channels_epg',
        'apps.channels.tasks.match_single_channel_epg',
        'core.tasks.rehash_streams',
        'apps.vod.tasks.refresh_vod_content',
        'apps.vod.tasks.batch_refresh_series_episodes',
    ]

    if task_name in memory_intensive_tasks:
        from core.utils import cleanup_memory

        cleanup_memory(log_usage=True, force_collection=True, trim_heap=True)

        try:
            import psutil
            process = psutil.Process()
            if hasattr(process, 'memory_info'):
                mem = process.memory_info().rss / (1024 * 1024)
                logger.info(f"Memory usage after {task_name}: {mem:.2f} MB")
        except (ImportError, Exception):
            pass
    else:
        try:
            import psutil
            process = psutil.Process()
            if hasattr(process, 'memory_info'):
                mem = process.memory_info().rss / (1024 * 1024)
                if mem > 500:
                    logger.warning(f"High memory usage detected in {task_name}: {mem:.2f} MB")
        except (ImportError, Exception):
            pass

@app.on_after_configure.connect
def setup_celery_logging(**kwargs):
    log_level = effective_log_level
    logger.info(f"Celery configuring loggers with level: {log_level}")

    for logger_name in ['celery.app.trace', 'celery.beat', 'celery.worker.strategy', 'celery.beat.Scheduler', 'celery.pool']:
        celery_logger = logging.getLogger(logger_name)

        for filter in celery_logger.filters[:]:
            if hasattr(filter, '__class__') and filter.__class__.__name__ == 'SuppressFilter':
                celery_logger.removeFilter(filter)

        if log_level not in ['TRACE']:
            class SuppressFilter(logging.Filter):
                def filter(self, record):
                    if (
                        "succeeded in" in getattr(record, 'msg', '') or
                        "Scheduler: Sending due task" in getattr(record, 'msg', '') or
                        "received" in getattr(record, 'msg', '') or
                        (logger_name == 'celery.pool' and "Apply" in getattr(record, 'msg', ''))
                    ):
                        return False
                    return True

            celery_logger.addFilter(SuppressFilter())

        try:
            numeric_level = getattr(logging, log_level)
            celery_logger.setLevel(numeric_level)
        except (AttributeError, TypeError):
            celery_logger.setLevel(logging.DEBUG)


@worker_ready.connect
def register_plugin_tasks(sender=None, **kwargs):
    """Fixes #1460/#1244: a prefork worker's *parent* process snapshots
    app.tasks into consumer.strategies at startup and never refreshes it.
    Plugin @shared_task modules are only imported lazily in forked children
    (worker_process_init, above), never in the parent, so plugin tasks
    routed to the default `celery` queue are permanently rejected as
    "unregistered" even though a child process has them registered fine.

    Runs discovery here (in the parent, pre-fork of any *future* autoscale
    children) purely for its @shared_task import side effect, then asks the
    consumer to pick up any newly-registered task names. Must run on every
    worker_ready firing (every process, every boot), unlike on_worker_ready
    below, this must NOT be guarded by the one-shot cluster lock.
    """
    try:
        from apps.plugins.loader import PluginManager
        PluginManager.get().discover_plugins(sync_db=False, use_cache=True)
    except Exception:
        logger.exception("plugin task registration import failed")

    if sender is not None and hasattr(sender, "update_strategies"):
        try:
            sender.update_strategies()
        except Exception:
            logger.exception("update_strategies() failed during plugin task registration")


@worker_ready.connect
def on_worker_ready(**kwargs):
    """Tasks to run once the worker is fully connected and ready.

    NOTE: when multiple Celery worker processes share a container (e.g. the
    `dvr` and `default` workers in the AIO image), this signal fires once per
    worker.  We must guard the one-shot startup tasks with a short-lived
    Redis NX lock so they are dispatched exactly once per cluster startup,
    otherwise `recover_recordings_on_startup` runs twice and re-dispatches
    `run_recording` for any in-flight recording, producing duplicate ffmpeg
    processes that race on the same HLS output directory.
    """
    try:
        from core.utils import RedisClient
        redis_client = RedisClient.get_client()
    except Exception:
        redis_client = None

    def _claim(lock_key, ttl_seconds=300):
        """Return True if this worker should run the one-shot dispatch."""
        if redis_client is None:
            return True
        try:
            claimed = bool(redis_client.set(lock_key, "1", ex=ttl_seconds, nx=True))
            if not claimed:
                logger.debug(
                    f"on_worker_ready: dispatch lock {lock_key!r} held by "
                    f"another worker, skipping one-shot dispatch."
                )
            return claimed
        except Exception:
            return True

    if _claim("dvr:recover_dispatch_lock"):
        from apps.channels.tasks import recover_recordings_on_startup
        recover_recordings_on_startup.delay()

    if _claim("core:version_check_dispatch_lock"):
        from core.tasks import check_for_version_update
        check_for_version_update.delay()
