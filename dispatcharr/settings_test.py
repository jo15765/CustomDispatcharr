"""
Django settings for running the backend test suite in isolation.

Always use this module instead of dispatcharr.settings when running tests:

    python manage.py test

`manage.py` selects this module automatically for the ``test`` command.

Django creates a separate empty database (``test_<POSTGRES_DB>``) and runs
migrations — your live data under /data/db is not used.

Why not dispatcharr.settings?
- Production/AIO points at the live ``dispatcharr`` database.
- django-db-geventpool breaks TestCase transaction isolation on pooled connections.

SQLite (``TEST_USE_SQLITE=1``) is an optional fallback for machines without
Postgres; production and CI should use the default Postgres test database.
"""
import os

from dispatcharr.settings import *

TEST_RUNNER = "dispatcharr.test_runner.DispatcharrDiscoverRunner"

TESTING = True

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

CELERY_TASK_ALWAYS_EAGER = False
CELERY_TASK_EAGER_PROPAGATES = False

_use_sqlite = os.environ.get("TEST_USE_SQLITE", "").lower() in ("1", "true", "yes")

if _use_sqlite:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:",
        }
    }
else:
    _pg_name = os.environ.get("POSTGRES_DB", "dispatcharr")
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": _pg_name,
            "USER": os.environ.get("POSTGRES_USER", "dispatch"),
            "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "secret"),
            "HOST": os.environ.get("POSTGRES_HOST", "localhost"),
            "PORT": int(os.environ.get("POSTGRES_PORT", 5432)),
            "TEST": {
                "NAME": "test_" + _pg_name,
                "CHARSET": "UTF8",
                "TEMPLATE": "template0",
            },
        }
    }

LOG_FILE_DIR = None
