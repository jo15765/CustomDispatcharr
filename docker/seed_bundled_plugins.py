"""Copy the bundled plugins into the data volume and enable them on first boot."""

import os
import shutil
import sys
from pathlib import Path

BUNDLED = Path("/app/bundled_plugins")
DEST = Path(os.environ.get("DISPATCHARR_PLUGINS_DIR", "/data/plugins"))
PLUGINS = {
    "viewer_log": {
        "name": "Viewer Log",
        "capabilities": ["outbound_network", "background_tasks"],
    },
    "olympus-guide": {
        "name": "Olympus Guide",
        "capabilities": ["background_tasks"],
    },
}


def install_files():
    if not BUNDLED.is_dir():
        return
    DEST.mkdir(parents=True, exist_ok=True)
    for key in PLUGINS:
        source = BUNDLED / key
        if not source.is_dir():
            continue
        destination = DEST / key
        destination.mkdir(parents=True, exist_ok=True)
        for item in source.iterdir():
            if item.name == "__pycache__" or not item.is_file():
                continue
            shutil.copy2(item, destination / item.name)


def enable_defaults(force=False):
    """Turn the bundled plugins on.

    A normal boot only does this the first time, so a plugin you later
    switch off stays off. After a backup restore, force replaces the
    restored row for the same plugin key and leaves its saved settings.
    """
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "dispatcharr.settings")
    sys.path.insert(0, "/app")
    import django

    django.setup()
    from apps.plugins.models import PluginConfig

    for key, meta in PLUGINS.items():
        if not (DEST / key / "plugin.json").is_file():
            continue
        cfg, created = PluginConfig.objects.get_or_create(
            key=key,
            defaults={
                "name": meta["name"],
                "enabled": True,
                "ever_enabled": True,
                "acknowledged_capabilities": meta["capabilities"],
            },
        )
        if force or created or not cfg.ever_enabled:
            cfg.name = meta["name"]
            cfg.enabled = True
            cfg.ever_enabled = True
            cfg.acknowledged_capabilities = meta["capabilities"]
            cfg.save()


if __name__ == "__main__":
    install_files()
    enable_defaults(force="--after-restore" in sys.argv)
