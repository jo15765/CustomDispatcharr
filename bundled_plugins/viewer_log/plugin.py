"""Dispatcharr plugin: record viewing sessions in SQLite or PostgreSQL.

The forked server opens this log from the Plugin Pages menu. The view
buttons still return the same rows as a notification.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import os
import sys
from zoneinfo import ZoneInfo

FIELDS = [
    {
        "id": "how_to_view",
        "label": "How to view the log",
        "type": "info",
        "description": (
            "On the forked server, open Plugin Pages in the left menu and choose "
            "Viewer Log. The username box on that page filters the table. The "
            "buttons below still open the same rows as a notification."
        ),
    },
    {
        "id": "view_username",
        "label": "Filter views to username",
        "type": "string",
        "placeholder": "blank shows everyone",
        "help_text": "Used only by the view buttons. Leave blank to show every account.",
    },
    {"id": "storage_section", "label": "Where to store the log", "type": "section"},
    {
        "id": "storage",
        "label": "Storage",
        "type": "select",
        "default": "sqlite",
        "section": "storage_section",
        "options": [
            {"value": "sqlite", "label": "Built-in SQLite (no setup)"},
            {"value": "postgres", "label": "External PostgreSQL"},
        ],
        "help_text": (
            "Built-in SQLite needs no connection. Choose External PostgreSQL to "
            "enter the database host, user, and retention."
        ),
    },
    {
        "id": "sqlite_section",
        "label": "Built-in SQLite retention",
        "type": "section",
        "visible_when": {"storage": "sqlite"},
    },
    {
        "id": "sqlite_session_days",
        "label": "SQLite viewing sessions (days)",
        "type": "number",
        "default": 14,
        "section": "sqlite_section",
        "help_text": "Default 14 days. The file is also kept under the size cap by dropping the oldest sessions.",
    },
    {
        "id": "sqlite_security_days",
        "label": "SQLite security events (days)",
        "type": "number",
        "default": 14,
        "section": "sqlite_section",
    },
    {
        "id": "sqlite_monthly_days",
        "label": "SQLite monthly totals (days)",
        "type": "number",
        "default": 180,
        "section": "sqlite_section",
    },
    {
        "id": "sqlite_max_mb",
        "label": "SQLite size cap (MB)",
        "type": "number",
        "default": 64,
        "section": "sqlite_section",
        "help_text": "When the file passes this size, the oldest viewing sessions are deleted. Default 64 MB.",
    },
    {
        "id": "connection",
        "label": "External PostgreSQL",
        "type": "section",
        "visible_when": {"storage": "postgres"},
    },
    {
        "id": "pg_host",
        "label": "Host",
        "type": "string",
        "section": "connection",
        "placeholder": "192.168.1.10",
        "help_text": "Used only when Storage is External PostgreSQL. localhost means the Dispatcharr container, not the database machine.",
    },
    {"id": "pg_port", "label": "Port", "type": "number", "default": 5432, "section": "connection"},
    {"id": "pg_database", "label": "Database", "type": "string", "default": "viewer_log", "section": "connection"},
    {"id": "pg_user", "label": "User", "type": "string", "default": "viewer_log", "section": "connection"},
    {
        "id": "pg_password",
        "label": "Password",
        "type": "string",
        "input_type": "password",
        "section": "connection",
    },
    {
        "id": "pg_sslmode",
        "label": "SSL mode",
        "type": "select",
        "default": "prefer",
        "section": "connection",
        "options": [
            {"value": "disable", "label": "disable"},
            {"value": "allow", "label": "allow"},
            {"value": "prefer", "label": "prefer"},
            {"value": "require", "label": "require"},
            {"value": "verify-ca", "label": "verify-ca"},
            {"value": "verify-full", "label": "verify-full"},
        ],
    },
    {
        "id": "retention",
        "label": "External PostgreSQL retention",
        "type": "section",
        "visible_when": {"storage": "postgres"},
    },
    {
        "id": "session_days",
        "label": "PostgreSQL viewing sessions (days)",
        "type": "number",
        "default": 730,
        "section": "retention",
        "help_text": "Default 24 months. Monthly totals and the IP ledger are kept.",
    },
    {
        "id": "security_days",
        "label": "PostgreSQL security events (days)",
        "type": "number",
        "default": 90,
        "section": "retention",
    },
]

ACTIONS = [
    {"id": "accounts", "label": "XC accounts", "hidden": True},
    {"id": "watching", "label": "Watching now", "hidden": True},
    {"id": "recent", "label": "Recent sessions", "hidden": True},
    {"id": "security_log", "label": "Security events", "hidden": True},
    {"id": "spool_log", "label": "Spool checks", "hidden": True},
    {"id": "monthly", "label": "Monthly totals", "hidden": True},
    {"id": "test_connection", "label": "Test storage", "button_label": "Test"},
    {"id": "apply_schedule", "label": "Apply retention schedule", "button_label": "Apply"},
    {
        "id": "purge",
        "label": "Run retention now",
        "button_label": "Purge",
        "button_color": "orange",
        "confirm": {
            "required": True,
            "title": "Delete expired rows?",
            "message": "This applies the retention for the storage option you selected.",
        },
    },
    {
        "id": "on_session",
        "label": "Record a viewing",
        "events": ["client_connect", "client_disconnect", "vod_start", "vod_stop"],
    },
    {
        "id": "on_security",
        "label": "Record a security event",
        "events": ["login_failed", "m3u_blocked", "epg_blocked"],
    },
    {
        "id": "on_spool",
        "label": "Record a spool check",
        "events": ["stream_switch", "channel_buffering"],
    },
]


def _load(name):
    module_name = "viewer_log_" + name
    loaded = sys.modules.get(module_name)
    if loaded is not None:
        return loaded
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


events = _load("events")
store = _load("store")
tasks = _load("tasks")


def _now():
    return dt.datetime.now(dt.timezone.utc)


def _program_title(channel_name, when):
    if not channel_name:
        return None
    try:
        from apps.channels.models import Channel
        from apps.epg.models import ProgramData
    except Exception:
        return None
    try:
        epg_id = (
            Channel.objects.filter(name=channel_name)
            .exclude(epg_data=None)
            .values_list("epg_data_id", flat=True)
            .first()
        )
        if not epg_id:
            return None
        return (
            ProgramData.objects.filter(epg_id=epg_id, start_time__lte=when, end_time__gt=when)
            .order_by("-start_time")
            .values_list("title", flat=True)
            .first()
        )
    except Exception:
        return None


def _size(value):
    number = float(value or 0)
    for unit, scale in (("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if number >= scale:
            return f"{number / scale:.1f} {unit}"
    return f"{int(number)} B"


try:
    EASTERN = ZoneInfo("America/New_York")
except Exception:
    EASTERN = dt.timezone(dt.timedelta(hours=-5), name="EST")


def _when(value):
    parsed = store.as_datetime(value)
    if parsed is None:
        return "still watching"
    local = parsed.astimezone(EASTERN)
    label = "EDT" if local.dst() else "EST"
    return f"{local.strftime('%Y-%m-%d %H:%M')} {label}"


def _with_username(settings, params):
    settings = dict(settings)
    username = (params or {}).get("username")
    if isinstance(username, str):
        settings["view_username"] = username.strip()
    return settings


def _length(seconds, ended):
    if seconds is None and not ended:
        return "open"
    if seconds is None:
        return "-"
    seconds = float(seconds)
    if seconds < 90:
        return f"{seconds:.0f}s"
    return f"{seconds / 60:.0f}m"


class Plugin:
    name = "Viewer Log"
    version = "1.3.0"
    description = "Record streamer viewing sessions in built-in SQLite or external PostgreSQL."
    author = "local"
    license = "MIT"
    manifest_version = 2
    min_dispatcharr_version = "v0.34.0"
    capabilities = ["outbound_network", "background_tasks"]
    fields = FIELDS
    actions = ACTIONS

    def run(self, action, params, context):
        settings = {field["id"]: field.get("default") for field in FIELDS if field["type"] != "section"}
        settings.update((context or {}).get("settings") or {})
        self._context = context or {}
        logger = self._context.get("logger")
        try:
            if action == "test_connection":
                return self._test(settings)
            if action == "accounts":
                return self._accounts(settings)
            if action in ("watching", "recent", "security_log", "spool_log", "monthly"):
                settings = _with_username(settings, params)
                settings["_limit"] = 400 if settings.get("view_username") else 80
            if action == "watching":
                return self._watching(settings)
            if action == "recent":
                return self._recent(settings)
            if action == "security_log":
                return self._security_log(settings)
            if action == "spool_log":
                return self._spool_log(settings)
            if action == "monthly":
                return self._monthly(settings)
            if action == "apply_schedule":
                return {"status": "ok", "message": tasks.apply_schedule()}
            if action == "purge":
                return self._purge(settings)
            if action == "on_session":
                return self._session(params or {}, settings, logger)
            if action == "on_security":
                return self._security(params or {}, settings, logger)
            if action == "on_spool":
                return self._spool(params or {}, settings, logger)
        except Exception as exc:
            if logger:
                logger.exception("Viewer Log %s failed", action)
            return {"status": "error", "message": str(exc)}
        return {"status": "error", "message": f"Unknown action: {action}"}

    def _open(self, settings):
        conn = store.connect(settings, self._context.get("data_dir"))
        store.ensure_schema(conn)
        return conn

    def _test(self, settings):
        cfg = store.normalize(settings)
        with self._open(settings) as conn:
            counts = store.summary(conn)["counts"]
            if cfg["storage"] == "sqlite":
                where = f"SQLite file {conn.path} ({_size(store._file_bytes(conn.path))})"
            else:
                version = conn.execute("SELECT version()").fetchone()[0].split(",")[0]
                where = f"PostgreSQL {cfg['host']}:{cfg['port']}/{cfg['dbname']} as {cfg['user']} ({version})"
        return {
            "status": "ok",
            "message": (
                f"Ready. {where}. Tables are in place. "
                f"Sessions {counts['viewer_sessions']}, monthly {counts['viewer_monthly']}, "
                f"IPs {counts['viewer_ips']}, security {counts['viewer_security']}. "
                f"Viewing rows are kept {cfg['session_days']} days"
                + (f", file cap {_size(cfg['max_bytes'])}." if cfg["max_bytes"] else ".")
            ),
        }

    def _accounts(self, settings):
        with self._open(settings) as conn:
            rows = store.accounts(conn)
        table = []
        for username, sessions, channels, addresses, seconds, last_seen, watching in rows:
            table.append({
                "username": username,
                "sessions": int(sessions or 0),
                "channels": int(channels or 0),
                "addresses": int(addresses or 0),
                "watched": _length(seconds, True),
                "last_seen": _when(last_seen) if last_seen else "",
                "watching": int(watching or 0),
            })
        return {"status": "ok", "message": f"{len(table)} accounts", "rows": table}

    def _live_starts(self):
        try:
            from core.utils import RedisClient

            client = RedisClient.get_client()
            starts = []
            for key in client.scan_iter("live:channel:*:clients", count=200):
                parts = str(key).split(":")
                if len(parts) < 3:
                    continue
                channel_id = parts[2]
                for member in client.smembers(key):
                    meta = client.hgetall(f"live:channel:{channel_id}:clients:{member}") or {}
                    raw = meta.get("connected_at")
                    if raw:
                        starts.append(float(raw))
            return starts
        except Exception:
            return None

    def _watching(self, settings):
        cfg = store.normalize(settings)
        with self._open(settings) as conn:
            store.close_absent(conn, self._live_starts(), _now())
            rows = store.watching(conn, cfg["view_username"], settings.get("_limit", 80))
            shared = store.summary(conn)["shared"]
        lines = ["Watching now"]
        if shared:
            lines.append("More than one IP:")
            lines.extend(f"  {name}: {ips} addresses" for name, ips in shared)
        if not rows:
            lines.append("Nobody is watching.")
        for row in rows:
            user, channel, ip, agent, kind, started, title, provider = row
            title_bit = f" — {title}" if title else ""
            lines.append(
                f"{_when(started)}  {user or 'anonymous'}  {ip or '-'}  {agent or '-'}  "
                f"{kind}  {channel or '-'}{title_bit}  {provider or ''}"
            )
        table = []
        for row in rows:
            user, channel, ip, agent, kind, started, title, provider = row
            table.append({
                "started": _when(started),
                "username": user or "anonymous",
                "client_ip": ip or "",
                "user_agent": agent or "",
                "content_type": kind,
                "channel": channel or "",
                "program": title or "",
                "provider": provider or "",
            })
        return {"status": "ok", "message": "\n".join(lines), "rows": table}

    def _recent(self, settings):
        cfg = store.normalize(settings)
        with self._open(settings) as conn:
            rows = store.recent(conn, cfg["view_username"], settings.get("_limit", 80))
        lines = ["Recent sessions"]
        if not rows:
            lines.append("No viewing sessions recorded yet.")
        for row in rows:
            user, channel, ip, agent, kind, started, ended, duration, byte_count, title = row
            title_bit = f" — {title}" if title else ""
            lines.append(
                f"{_when(started)}  {user or 'anonymous'}  {ip or '-'}  {agent or '-'}  "
                f"{kind}  {channel or '-'}{title_bit}  {_length(duration, ended)}  {_size(byte_count)}  "
                f"ended {_when(ended) if ended else 'still watching'}"
            )
        table = []
        for row in rows:
            user, channel, ip, agent, kind, started, ended, duration, byte_count, title = row
            table.append({
                "started": _when(started),
                "ended": _when(ended) if ended else "still watching",
                "username": user or "anonymous",
                "client_ip": ip or "",
                "user_agent": agent or "",
                "content_type": kind,
                "channel": channel or "",
                "program": title or "",
                "duration": _length(duration, ended),
                "bytes": _size(byte_count),
            })
        return {"status": "ok", "message": "\n".join(lines), "rows": table}

    def _security_log(self, settings):
        cfg = store.normalize(settings)
        with self._open(settings) as conn:
            rows = store.security_rows(
                conn, cfg["view_username"], settings.get("_limit", 80), exclude_prefix="spool-",
            )
        lines = ["Security events"]
        if not rows:
            lines.append("No security events recorded yet.")
        for occurred, event_type, user, ip, agent, reason, detail in rows:
            lines.append(
                f"{_when(occurred)}  {event_type}  {user or '-'}  {ip or '-'}  "
                f"{reason or detail or '-'}  {agent or ''}"
            )
        table = []
        for occurred, event_type, user, ip, agent, reason, detail in rows:
            table.append({
                "occurred": _when(occurred),
                "event_type": event_type,
                "username": user or "",
                "client_ip": ip or "",
                "user_agent": agent or "",
                "reason": reason or "",
                "detail": detail or "",
            })
        return {"status": "ok", "message": "\n".join(lines), "rows": table}

    def _spool_log(self, settings):
        cfg = store.normalize(settings)
        with self._open(settings) as conn:
            rows = store.security_rows(
                conn, cfg["view_username"], settings.get("_limit", 80), prefix="spool-",
            )
        lines = ["Spool checks"]
        if not rows:
            lines.append("No spool checks yet. A row is written when a backup stream is used or a player stops reading.")
        table = []
        for occurred, event_type, user, ip, agent, reason, detail in rows:
            side = event_type.replace("spool-", "", 1)
            lines.append(
                f"{_when(occurred)}  {side}  {user or '-'}  {ip or '-'}  "
                f"{detail or '-'}  {reason or ''}"
            )
            table.append({
                "occurred": _when(occurred),
                "side": side,
                "username": user or "",
                "client_ip": ip or "",
                "user_agent": agent or "",
                "channel": detail or "",
                "note": reason or "",
            })
        return {"status": "ok", "message": "\n".join(lines), "rows": table}

    def _monthly(self, settings):
        cfg = store.normalize(settings)
        with self._open(settings) as conn:
            rows = store.monthly_rows(conn, cfg["view_username"], settings.get("_limit", 80))
        lines = ["Monthly totals"]
        if not rows:
            lines.append("No finished sessions yet. Totals are written when a viewing ends.")
        for month, user, channel, kind, sessions, seconds, byte_count in rows:
            lines.append(
                f"{month}  {user}  {channel}  {kind}  {sessions} sessions  "
                f"{float(seconds or 0) / 60:.0f}m  {_size(byte_count)}"
            )
        table = []
        for month, user, channel, kind, sessions, seconds, byte_count in rows:
            table.append({
                "month": str(month),
                "username": user or "",
                "channel": channel or "",
                "content_type": kind,
                "sessions": sessions,
                "minutes": f"{float(seconds or 0) / 60:.0f}",
                "bytes": _size(byte_count),
            })
        return {"status": "ok", "message": "\n".join(lines), "rows": table}

    def _purge(self, settings):
        cfg = store.normalize(settings)
        with self._open(settings) as conn:
            removed = store.purge(conn, cfg)
        cap = f" Size is {_size(removed['bytes'])}." if cfg["storage"] == "sqlite" else ""
        return {
            "status": "ok",
            "message": (
                f"Removed {removed['sessions']} viewing sessions older than {cfg['session_days']} days, "
                f"{removed['security']} security events older than {cfg['security_days']} days, "
                f"{removed['monthly']} old monthly totals, and {removed['trimmed']} extra sessions to stay under the size cap.{cap}"
            ),
        }

    def _session(self, params, settings, logger):
        event = params.get("event") or ""
        session = events.session_event(event, params.get("payload") or {})
        if session is None:
            return {"status": "ok", "message": "ignored"}
        when = _now()
        title = _program_title(session["channel_name"], when) if session["phase"] == "start" else None
        with self._open(settings) as conn:
            if session["phase"] == "start":
                result = store.record_start(conn, session, when, title)
            else:
                result = store.record_stop(conn, session, when)
        if logger and result.get("new_ip"):
            logger.info("Viewer Log new IP for %s", session["username"] or "anonymous")
        return {"status": "ok", "message": session["phase"]}

    def _security(self, params, settings, logger):
        event_name = params.get("event") or ""
        event = events.security_event(event_name, params.get("payload") or {})
        if event is None:
            return {"status": "ok", "message": "ignored"}
        with self._open(settings) as conn:
            store.record_security(conn, event, _now())
        if logger:
            logger.info("Viewer Log recorded %s", event_name)
        return {"status": "ok", "message": event_name}

    def _spool(self, params, settings, logger):
        event_name = params.get("event") or ""
        rows = events.spool_events(event_name, params.get("payload") or {})
        if not rows:
            return {"status": "ok", "message": "ignored"}
        with self._open(settings) as conn:
            now = _now()
            for event in rows:
                store.record_security(conn, event, now)
        if logger:
            logger.info("Viewer Log recorded %s spool check(s) for %s", len(rows), event_name)
        return {"status": "ok", "message": event_name}
