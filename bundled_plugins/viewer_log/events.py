"""Turn Dispatcharr event payloads into viewer-log rows.

Pure functions only. Dispatcharr and PostgreSQL stay outside this module so
the mapping can be tested without either one.
"""

from __future__ import annotations

START_EVENTS = {"client_connect", "vod_start"}
STOP_EVENTS = {"client_disconnect", "vod_stop"}
SECURITY_EVENTS = {"login_failed", "m3u_blocked", "epg_blocked"}


def _text(value, limit=500):
    if value is None:
        return None
    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
    text = text.strip()
    if not text:
        return None
    return text[:limit]


def _number(value):
    if value is None or value is False or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _whole(value):
    number = _number(value)
    if number is None or number < 0:
        return None
    return int(number)


def _first(payload, *names, limit=500):
    for name in names:
        text = _text(payload.get(name), limit)
        if text:
            return text
    return None


def session_event(event, payload):
    """Return a session dict, or None when this event is not a viewing."""
    payload = payload or {}
    if event in START_EVENTS:
        phase = "start"
    elif event in STOP_EVENTS:
        phase = "stop"
    else:
        return None

    content_type = "vod" if event.startswith("vod_") else "live"
    username = _first(payload, "username", "user", limit=150)
    client_ip = _first(payload, "client_ip", limit=64)
    channel_name = _first(payload, "channel_name", "content_name", limit=512)
    client_id = _first(payload, "client_id", limit=128)
    content_uuid = _first(payload, "content_uuid", limit=64)

    if client_id:
        token = "id:" + client_id
    elif content_uuid:
        token = "vod:" + content_uuid
    else:
        token = "name:" + (channel_name or "unknown")

    return {
        "phase": phase,
        "session_key": "|".join((
            content_type,
            token,
            username or "",
            client_ip or "",
        )),
        "content_type": content_type,
        "username": username,
        "client_ip": client_ip,
        "user_agent": _first(payload, "user_agent", limit=300),
        "channel_name": channel_name,
        "provider_name": _first(payload, "provider_name", limit=255),
        "profile_name": _first(payload, "profile_used", limit=255),
        "duration_seconds": _number(payload.get("duration")),
        "bytes_sent": _whole(payload.get("bytes_sent")),
    }


def security_event(event, payload):
    """Return a security-event dict, or None when this event is not one."""
    if event not in SECURITY_EVENTS:
        return None
    payload = payload or {}
    return {
        "event_type": event,
        "username": _first(payload, "user", "username", limit=150),
        "client_ip": _first(payload, "client_ip", limit=64),
        "user_agent": _first(payload, "user_agent", limit=300),
        "reason": _first(payload, "reason", limit=500),
        "detail": _first(payload, "profile", "channel_name", limit=255),
    }


def spool_events(event, payload):
    """Rows that say whether one viewer's spinner was the player or the provider.

    A backup switch and a player that stops reading both carry ``side``.
    Events without that field are ignored so ordinary buffering is not logged.
    """
    if event not in ("stream_switch", "channel_buffering"):
        return []
    payload = payload or {}
    side = _first(payload, "side", limit=16)
    if side not in ("client", "server"):
        return []
    note = _first(payload, "vpn", "detail", limit=500)
    channel = _first(payload, "channel_name", limit=255)
    people = payload.get("viewers")
    if not isinstance(people, list) or not people:
        people = [{
            "username": _first(payload, "username", "user", limit=150),
            "client_ip": _first(payload, "client_ip", limit=64),
            "user_agent": _first(payload, "user_agent", limit=300),
        }]
    rows = []
    for person in people:
        if not isinstance(person, dict):
            continue
        username = _text(person.get("username"), 150)
        client_ip = _text(person.get("client_ip"), 64)
        user_agent = _text(person.get("user_agent"), 300)
        if not username and not client_ip and len(people) > 1:
            continue
        rows.append({
            "event_type": "spool-" + side,
            "username": username,
            "client_ip": client_ip,
            "user_agent": user_agent,
            "reason": note,
            "detail": channel,
        })
    return rows
