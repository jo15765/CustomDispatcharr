from django.apps import AppConfig
from django.conf import settings
import logging

TRACE = 5
logging.addLevelName(TRACE, "TRACE")

def trace(self, message, *args, **kwargs):
    """Log a message with TRACE level (more detailed than DEBUG)"""
    if self.isEnabledFor(TRACE):
        self._log(TRACE, message, args, **kwargs)

logging.Logger.trace = trace


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'core'

    def ready(self):
        import core.signals
        from dispatcharr.app_initialization import should_skip_initialization

        from django.conf import settings as django_settings
        from dispatcharr.log_collector import apply_settings

        if should_skip_initialization():
            return

        try:
            from core.models import CoreSettings

            apply_settings(
                getattr(django_settings, "LOG_FILE_DIR", None),
                CoreSettings.get_system_settings(),
            )
        except Exception:
            pass

        self._sync_developer_notifications()

    def _sync_developer_notifications(self):
        """Sync developer notifications from JSON file to database."""
        from django.db import close_old_connections
        import logging

        logger = logging.getLogger(__name__)

        try:
            from core.developer_notifications import sync_developer_notifications
            sync_developer_notifications()
        except Exception as e:
            logger.warning(f"Failed to sync developer notifications on startup: {e}")
        finally:
            close_old_connections()

