"""Viewer-log storage for SQLite and PostgreSQL.

SQLite is a single file in the plugin data directory. PostgreSQL is an
external database. Both use the same tables. Retention numbers differ.
"""

from __future__ import annotations

import datetime as dt
import os
import sqlite3

SQLITE_SESSION_DAYS = 14
SQLITE_SECURITY_DAYS = 14
SQLITE_MONTHLY_DAYS = 180
SQLITE_MAX_BYTES = 64 * 1024 * 1024

POSTGRES_SESSION_DAYS = 730
POSTGRES_SECURITY_DAYS = 90

_SCHEMA = {
    "sqlite": """
        CREATE TABLE IF NOT EXISTS viewer_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_key TEXT NOT NULL,
            content_type TEXT NOT NULL,
            username TEXT,
            client_ip TEXT,
            user_agent TEXT,
            channel_name TEXT,
            program_title TEXT,
            provider_name TEXT,
            profile_name TEXT,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            duration_seconds REAL,
            bytes_sent INTEGER,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );
        CREATE UNIQUE INDEX IF NOT EXISTS viewer_sessions_one_open
            ON viewer_sessions (session_key) WHERE ended_at IS NULL;
        CREATE INDEX IF NOT EXISTS viewer_sessions_user_started
            ON viewer_sessions (username, started_at);
        CREATE INDEX IF NOT EXISTS viewer_sessions_ip_started
            ON viewer_sessions (client_ip, started_at);
        CREATE TABLE IF NOT EXISTS viewer_monthly (
            month TEXT NOT NULL,
            username TEXT NOT NULL,
            channel_name TEXT NOT NULL,
            content_type TEXT NOT NULL,
            sessions INTEGER NOT NULL,
            seconds REAL NOT NULL,
            bytes_sent INTEGER NOT NULL,
            PRIMARY KEY (month, username, channel_name, content_type)
        );
        CREATE TABLE IF NOT EXISTS viewer_ips (
            username TEXT NOT NULL,
            client_ip TEXT NOT NULL,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            PRIMARY KEY (username, client_ip)
        );
        CREATE TABLE IF NOT EXISTS viewer_security (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            username TEXT,
            client_ip TEXT,
            user_agent TEXT,
            reason TEXT,
            detail TEXT,
            occurred_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS viewer_security_occurred
            ON viewer_security (occurred_at);
    """,
    "postgres": """
        CREATE TABLE IF NOT EXISTS viewer_sessions (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            session_key text NOT NULL,
            content_type text NOT NULL,
            username text,
            client_ip text,
            user_agent text,
            channel_name text,
            program_title text,
            provider_name text,
            profile_name text,
            started_at timestamptz NOT NULL,
            ended_at timestamptz,
            duration_seconds numeric(12, 2),
            bytes_sent bigint,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE UNIQUE INDEX IF NOT EXISTS viewer_sessions_one_open
            ON viewer_sessions (session_key) WHERE ended_at IS NULL;
        CREATE INDEX IF NOT EXISTS viewer_sessions_user_started
            ON viewer_sessions (username, started_at DESC);
        CREATE INDEX IF NOT EXISTS viewer_sessions_ip_started
            ON viewer_sessions (client_ip, started_at DESC);
        CREATE TABLE IF NOT EXISTS viewer_monthly (
            month date NOT NULL,
            username text NOT NULL,
            channel_name text NOT NULL,
            content_type text NOT NULL,
            sessions integer NOT NULL,
            seconds numeric(14, 2) NOT NULL,
            bytes_sent bigint NOT NULL,
            PRIMARY KEY (month, username, channel_name, content_type)
        );
        CREATE TABLE IF NOT EXISTS viewer_ips (
            username text NOT NULL,
            client_ip text NOT NULL,
            first_seen timestamptz NOT NULL,
            last_seen timestamptz NOT NULL,
            PRIMARY KEY (username, client_ip)
        );
        CREATE TABLE IF NOT EXISTS viewer_security (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            event_type text NOT NULL,
            username text,
            client_ip text,
            user_agent text,
            reason text,
            detail text,
            occurred_at timestamptz NOT NULL
        );
        CREATE INDEX IF NOT EXISTS viewer_security_occurred
            ON viewer_security (occurred_at);
    """,
}

_READY = set()


def _adapt_datetime(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


sqlite3.register_adapter(dt.datetime, _adapt_datetime)


def days(value, default):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    if number < 1:
        return default
    return number


def as_datetime(value):
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=dt.timezone.utc)
        return value.astimezone(dt.timezone.utc)
    if isinstance(value, dt.date):
        return dt.datetime(value.year, value.month, value.day, tzinfo=dt.timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        parsed = dt.datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def data_directory(preferred=None):
    if preferred:
        os.makedirs(preferred, exist_ok=True)
        return preferred
    roots = []
    for name in ("PLUGINS_DIR", "DISPATCHARR_PLUGINS_DIR"):
        if os.environ.get(name):
            roots.append(os.environ[name])
    roots.extend(["/data/plugins", "/app/data/plugins"])
    for root in roots:
        path = os.path.join(root, "_data", "viewer_log")
        if os.path.isdir(path):
            return path
    for root in roots:
        if os.path.isdir(root):
            path = os.path.join(root, "_data", "viewer_log")
            os.makedirs(path, exist_ok=True)
            return path
    path = os.path.join("/data/plugins/_data/viewer_log")
    os.makedirs(path, exist_ok=True)
    return path


def sqlite_path(preferred=None):
    return os.path.join(data_directory(preferred), "viewer_log.sqlite3")


def normalize(settings):
    settings = settings or {}
    storage = (settings.get("storage") or "sqlite").strip().lower()
    if storage not in {"sqlite", "postgres"}:
        storage = "sqlite"
    sslmode = (settings.get("pg_sslmode") or "prefer").strip().lower()
    if sslmode not in {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}:
        sslmode = "prefer"
    if storage == "sqlite":
        session_days = days(settings.get("sqlite_session_days"), SQLITE_SESSION_DAYS)
        security_days = days(settings.get("sqlite_security_days"), SQLITE_SECURITY_DAYS)
        monthly_days = days(settings.get("sqlite_monthly_days"), SQLITE_MONTHLY_DAYS)
        max_bytes = days(settings.get("sqlite_max_mb"), SQLITE_MAX_BYTES // (1024 * 1024)) * 1024 * 1024
    else:
        session_days = days(settings.get("session_days"), POSTGRES_SESSION_DAYS)
        security_days = days(settings.get("security_days"), POSTGRES_SECURITY_DAYS)
        monthly_days = None
        max_bytes = None
    return {
        "storage": storage,
        "host": (settings.get("pg_host") or "").strip(),
        "port": days(settings.get("pg_port"), 5432),
        "dbname": (settings.get("pg_database") or "").strip(),
        "user": (settings.get("pg_user") or "").strip(),
        "password": settings.get("pg_password") or "",
        "sslmode": sslmode,
        "session_days": session_days,
        "security_days": security_days,
        "monthly_days": monthly_days,
        "max_bytes": max_bytes,
        "view_username": (settings.get("view_username") or "").strip(),
    }


class LogDB:
    def __init__(self, kind, raw, path=None):
        self.kind = kind
        self.raw = raw
        self.path = path
        self._depth = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.raw.close()

    def execute(self, sql, params=()):
        if self.kind == "sqlite":
            sql = sql.replace("%s", "?")
        return self.raw.execute(sql, params)

    def transaction(self):
        return _Transaction(self)


class _Transaction:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        self.db._depth += 1
        name = f"viewer_log_{self.db._depth}"
        self.name = name
        if self.db.kind == "sqlite":
            self.db.raw.execute(f"SAVEPOINT {name}")
        else:
            self._ctx = self.db.raw.transaction()
            self._ctx.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.db.kind == "sqlite":
                if exc_type is None:
                    self.db.raw.execute(f"RELEASE {self.name}")
                else:
                    self.db.raw.execute(f"ROLLBACK TO {self.name}")
                    self.db.raw.execute(f"RELEASE {self.name}")
            else:
                self._ctx.__exit__(exc_type, exc, tb)
        finally:
            self.db._depth -= 1
        return False


def connect(settings, data_dir=None):
    cfg = normalize(settings)
    if cfg["storage"] == "sqlite":
        path = sqlite_path(data_dir)
        raw = sqlite3.connect(path, timeout=30, isolation_level=None)
        raw.execute("PRAGMA journal_mode=WAL")
        raw.execute("PRAGMA busy_timeout=5000")
        return LogDB("sqlite", raw, path)
    missing = [name for name in ("host", "dbname", "user") if not cfg[name]]
    if missing:
        raise ValueError("PostgreSQL settings missing: " + ", ".join(missing))
    import psycopg

    raw = psycopg.connect(
        host=cfg["host"],
        port=cfg["port"],
        dbname=cfg["dbname"],
        user=cfg["user"],
        password=cfg["password"],
        sslmode=cfg["sslmode"],
        connect_timeout=5,
        application_name="dispatcharr-viewer-log",
        options="-c statement_timeout=10000",
        autocommit=True,
    )
    return LogDB("postgres", raw, None)


def ensure_schema(conn):
    key = conn.path or "postgres"
    if key in _READY:
        return
    for statement in _SCHEMA[conn.kind].split(";"):
        statement = statement.strip()
        if statement:
            conn.execute(statement)
    _READY.add(key)


def _unique(exc):
    if isinstance(exc, sqlite3.IntegrityError):
        return "UNIQUE" in str(exc).upper()
    return type(exc).__name__ == "UniqueViolation"


def _seen_ip(conn, username, client_ip, when):
    if not username or not client_ip:
        return None
    row = conn.execute(
        "SELECT last_seen FROM viewer_ips WHERE username = %s AND client_ip = %s",
        (username, client_ip),
    ).fetchone()
    if row is None:
        conn.execute(
            """
            INSERT INTO viewer_ips (username, client_ip, first_seen, last_seen)
            VALUES (%s, %s, %s, %s)
            """,
            (username, client_ip, when, when),
        )
        return True
    if when > as_datetime(row[0]):
        conn.execute(
            "UPDATE viewer_ips SET last_seen = %s WHERE username = %s AND client_ip = %s",
            (when, username, client_ip),
        )
    return False


def _rollup(conn, started_at, username, channel_name, content_type, seconds, byte_count):
    started_at = as_datetime(started_at)
    if not username or not channel_name or started_at is None:
        return
    month = started_at.date().replace(day=1).isoformat()
    conn.execute(
        """
        INSERT INTO viewer_monthly (
            month, username, channel_name, content_type, sessions, seconds, bytes_sent
        )
        VALUES (%s, %s, %s, %s, 1, %s, %s)
        ON CONFLICT (month, username, channel_name, content_type)
        DO UPDATE SET
            sessions = viewer_monthly.sessions + 1,
            seconds = viewer_monthly.seconds + EXCLUDED.seconds,
            bytes_sent = viewer_monthly.bytes_sent + EXCLUDED.bytes_sent
        """,
        (month, username, channel_name, content_type, seconds or 0, byte_count or 0),
    )


def _close_open(conn, session_key, when):
    rows = conn.execute(
        """
        SELECT id, username, channel_name, content_type, started_at, bytes_sent
        FROM viewer_sessions
        WHERE session_key = %s AND ended_at IS NULL
        """,
        (session_key,),
    ).fetchall()
    closed = []
    for row in rows:
        started = as_datetime(row[4])
        duration = max(0, (when - started).total_seconds()) if started else 0
        conn.execute(
            """
            UPDATE viewer_sessions
            SET ended_at = %s, duration_seconds = %s, updated_at = %s
            WHERE id = %s
            """,
            (when, duration, when, row[0]),
        )
        closed.append((row[1], row[2], row[3], started, duration, row[5]))
    return closed


def record_start(conn, session, when, program_title=None):
    with conn.transaction():
        for row in _close_open(conn, session["session_key"], when):
            _rollup(conn, row[3], row[0], row[1], row[2], row[4], row[5])
        try:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO viewer_sessions (
                        session_key, content_type, username, client_ip, user_agent,
                        channel_name, program_title, provider_name, profile_name,
                        started_at, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        session["session_key"], session["content_type"], session["username"],
                        session["client_ip"], session["user_agent"], session["channel_name"],
                        program_title, session["provider_name"], session["profile_name"],
                        when, when,
                    ),
                )
        except Exception as exc:
            if not _unique(exc):
                raise
            return {"new_ip": None, "duplicate": True}
        new_ip = _seen_ip(conn, session["username"], session["client_ip"], when)
    return {"new_ip": new_ip}


def record_stop(conn, session, when):
    with conn.transaction():
        open_row = conn.execute(
            """
            SELECT id, username, channel_name, content_type, started_at, bytes_sent, client_ip
            FROM viewer_sessions
            WHERE session_key = %s AND ended_at IS NULL
            ORDER BY started_at DESC
            LIMIT 1
            """,
            (session["session_key"],),
        ).fetchone()
        if open_row:
            started = as_datetime(open_row[4])
            duration = session["duration_seconds"]
            if duration is None and started is not None:
                duration = max(0, (when - started).total_seconds())
            conn.execute(
                """
                UPDATE viewer_sessions
                SET ended_at = %s,
                    duration_seconds = %s,
                    bytes_sent = COALESCE(%s, bytes_sent),
                    user_agent = COALESCE(user_agent, %s),
                    provider_name = COALESCE(provider_name, %s),
                    profile_name = COALESCE(profile_name, %s),
                    channel_name = COALESCE(channel_name, %s),
                    username = COALESCE(username, %s),
                    client_ip = COALESCE(client_ip, %s),
                    updated_at = %s
                WHERE id = %s
                """,
                (
                    when, duration, session["bytes_sent"], session["user_agent"],
                    session["provider_name"], session["profile_name"], session["channel_name"],
                    session["username"], session["client_ip"], when, open_row[0],
                ),
            )
            username = open_row[1] or session["username"]
            channel = open_row[2] or session["channel_name"]
            _rollup(conn, started, username, channel, open_row[3], duration, session["bytes_sent"] or open_row[5])
            new_ip = _seen_ip(conn, username, open_row[6] or session["client_ip"], when)
            return {"closed": True, "new_ip": new_ip}

        cutoff = when - dt.timedelta(minutes=2)
        duplicate = conn.execute(
            """
            SELECT 1 FROM viewer_sessions
            WHERE session_key = %s AND ended_at IS NOT NULL AND ended_at > %s
            LIMIT 1
            """,
            (session["session_key"], cutoff),
        ).fetchone()
        if duplicate:
            return {"closed": False, "duplicate": True}
        duration = session["duration_seconds"]
        started = when - dt.timedelta(seconds=duration) if duration else when
        conn.execute(
            """
            INSERT INTO viewer_sessions (
                session_key, content_type, username, client_ip, user_agent,
                channel_name, provider_name, profile_name,
                started_at, ended_at, duration_seconds, bytes_sent, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                session["session_key"], session["content_type"], session["username"],
                session["client_ip"], session["user_agent"], session["channel_name"],
                session["provider_name"], session["profile_name"], started, when,
                duration, session["bytes_sent"], when,
            ),
        )
        _rollup(conn, started, session["username"], session["channel_name"], session["content_type"], duration, session["bytes_sent"])
        new_ip = _seen_ip(conn, session["username"], session["client_ip"], when)
    return {"closed": True, "inserted": True, "new_ip": new_ip}


def record_security(conn, event, when):
    conn.execute(
        """
        INSERT INTO viewer_security (
            event_type, username, client_ip, user_agent, reason, detail, occurred_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (
            event["event_type"], event["username"], event["client_ip"],
            event["user_agent"], event["reason"], event["detail"], when,
        ),
    )


def _file_bytes(path):
    total = 0
    if not path:
        return 0
    for suffix in ("", "-wal", "-shm"):
        candidate = path + suffix
        if os.path.exists(candidate):
            total += os.path.getsize(candidate)
    return total


def purge(conn, cfg, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    session_cutoff = now - dt.timedelta(days=cfg["session_days"])
    security_cutoff = now - dt.timedelta(days=cfg["security_days"])
    sessions = conn.execute(
        "DELETE FROM viewer_sessions WHERE started_at < %s",
        (session_cutoff,),
    ).rowcount or 0
    security = conn.execute(
        "DELETE FROM viewer_security WHERE occurred_at < %s",
        (security_cutoff,),
    ).rowcount or 0
    monthly = 0
    if cfg["monthly_days"]:
        month_cutoff = (now - dt.timedelta(days=cfg["monthly_days"])).date().replace(day=1).isoformat()
        monthly = conn.execute(
            "DELETE FROM viewer_monthly WHERE month < %s",
            (month_cutoff,),
        ).rowcount or 0
    trimmed = 0
    if cfg["max_bytes"] and conn.path:
        for _ in range(40):
            if _file_bytes(conn.path) <= cfg["max_bytes"]:
                break
            ids = conn.execute(
                "SELECT id FROM viewer_sessions ORDER BY started_at ASC LIMIT 200"
            ).fetchall()
            if not ids:
                break
            marks = ",".join("%s" for _ in ids)
            conn.execute(
                f"DELETE FROM viewer_sessions WHERE id IN ({marks})",
                tuple(row[0] for row in ids),
            )
            trimmed += len(ids)
        if trimmed and conn.kind == "sqlite":
            conn.raw.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return {
        "sessions": sessions,
        "security": security,
        "monthly": monthly,
        "trimmed": trimmed,
        "bytes": _file_bytes(conn.path),
    }


def summary(conn):
    counts = {}
    for table in ("viewer_sessions", "viewer_monthly", "viewer_ips", "viewer_security"):
        counts[table] = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    shared = conn.execute(
        """
        SELECT username, count(DISTINCT client_ip)
        FROM viewer_sessions
        WHERE ended_at IS NULL AND username IS NOT NULL
        GROUP BY username
        HAVING count(DISTINCT client_ip) > 1
        ORDER BY username
        """
    ).fetchall()
    return {"counts": counts, "shared": shared, "bytes": _file_bytes(conn.path)}


def _username_clause(username):
    if not username:
        return "", ()
    return " AND lower(username) = lower(%s)", (username,)


def close_absent(conn, live_starts, now, slack_seconds=120, min_age_seconds=180):
    """Close live rows whose player is gone.

    A missed disconnect leaves the football title in Watching now after the
    stream has already stopped. A row stays open only when a live client
    connected within two minutes of its start. ``live_starts`` is None when
    the check could not be made, and nothing is closed in that case.
    """
    if live_starts is None:
        return 0
    now = as_datetime(now)
    if now is None:
        return 0
    rows = conn.execute(
        """
        SELECT id, username, channel_name, content_type, started_at, bytes_sent
        FROM viewer_sessions
        WHERE ended_at IS NULL
        """
    ).fetchall()
    closed = 0
    with conn.transaction():
        for row in rows:
            if (row[3] or "live") != "live":
                continue
            started = as_datetime(row[4])
            if started is None:
                continue
            if (now - started).total_seconds() < min_age_seconds:
                continue
            stamp = started.timestamp()
            if any(abs(stamp - live) <= slack_seconds for live in live_starts):
                continue
            duration = max(0.0, (now - started).total_seconds())
            conn.execute(
                """
                UPDATE viewer_sessions
                SET ended_at = %s, duration_seconds = %s, updated_at = %s
                WHERE id = %s AND ended_at IS NULL
                """,
                (now, duration, now, row[0]),
            )
            _rollup(conn, started, row[1], row[2], row[3] or "live", duration, row[5])
            closed += 1
    return closed


def watching(conn, username=None, limit=40):
    clause, params = _username_clause(username)
    return conn.execute(
        f"""
        SELECT username, channel_name, client_ip, user_agent, content_type,
               started_at, program_title, provider_name
        FROM viewer_sessions
        WHERE ended_at IS NULL{clause}
        ORDER BY started_at DESC
        LIMIT {int(limit)}
        """,
        params,
    ).fetchall()


def recent(conn, username=None, limit=40):
    clause, params = _username_clause(username)
    where = f"WHERE 1 = 1{clause}" if clause else ""
    return conn.execute(
        f"""
        SELECT username, channel_name, client_ip, user_agent, content_type,
               started_at, ended_at, duration_seconds, bytes_sent, program_title
        FROM viewer_sessions
        {where}
        ORDER BY started_at DESC
        LIMIT {int(limit)}
        """,
        params,
    ).fetchall()


def security_rows(conn, username=None, limit=40, prefix=None, exclude_prefix=None):
    clause, params = _username_clause(username)
    params = list(params)
    extra = ""
    if prefix:
        extra += " AND event_type LIKE %s"
        params.append(prefix + "%")
    if exclude_prefix:
        extra += " AND event_type NOT LIKE %s"
        params.append(exclude_prefix + "%")
    where = f"WHERE 1 = 1{clause}{extra}"
    return conn.execute(
        f"""
        SELECT occurred_at, event_type, username, client_ip, user_agent, reason, detail
        FROM viewer_security
        {where}
        ORDER BY occurred_at DESC
        LIMIT {int(limit)}
        """,
        params,
    ).fetchall()


def accounts(conn):
    """One summary row per Xtream Codes username that has been recorded."""
    session_rows = conn.execute(
        """
        SELECT username,
               count(*),
               count(DISTINCT channel_name),
               count(DISTINCT client_ip),
               coalesce(sum(duration_seconds), 0),
               max(started_at),
               sum(CASE WHEN ended_at IS NULL THEN 1 ELSE 0 END)
        FROM viewer_sessions
        WHERE username IS NOT NULL AND trim(username) != ''
        GROUP BY username
        """
    ).fetchall()
    security_names = {
        row[0]
        for row in conn.execute(
            """
            SELECT DISTINCT username FROM viewer_security
            WHERE username IS NOT NULL AND trim(username) != ''
            """
        ).fetchall()
        if row[0]
    }
    found = {row[0] for row in session_rows}
    combined = list(session_rows)
    for name in sorted(security_names - found):
        combined.append((name, 0, 0, 0, 0, None, 0))
    combined.sort(key=lambda row: (row[5] is not None, str(row[5] or "")), reverse=True)
    return combined


def monthly_rows(conn, username=None, limit=40):
    clause, params = _username_clause(username)
    where = f"WHERE 1 = 1{clause}" if clause else ""
    return conn.execute(
        f"""
        SELECT month, username, channel_name, content_type, sessions, seconds, bytes_sent
        FROM viewer_monthly
        {where}
        ORDER BY month DESC, seconds DESC
        LIMIT {int(limit)}
        """,
        params,
    ).fetchall()
