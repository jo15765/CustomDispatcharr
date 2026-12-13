import logging
import re
import regex
import requests
import os
import gc
import gzip, zipfile
import lzma
from concurrent.futures import ThreadPoolExecutor, as_completed
from celery import shared_task
from apps.plugins.internal_tasks import plugin_callable_task
from django.conf import settings
from django.db import models, transaction
from .models import CUSTOM_M3U_ACCOUNT_NAME, M3UAccount
from apps.channels.models import (
    Stream,
    ChannelGroup,
    ChannelGroupM3UAccount,
    ChannelStream,
)
from django.utils import timezone
import time
import json
from core.utils import (
    acquire_task_lock,
    release_task_lock,
    TaskLockRenewer,
    natural_sort_key,
    log_system_event,
    ensure_custom_properties_dict,
    truncate_with_warning,
)
from core.models import CoreSettings
from core.xtream_codes import Client as XCClient
from core.utils import send_websocket_update
from apps.m3u.credentials import get_transformed_credentials
from .utils import (
    convert_js_numbered_backreferences,
    normalize_stream_url,
    parse_is_adult,
)

logger = logging.getLogger(__name__)

BATCH_SIZE = 1500
m3u_dir = os.path.join(settings.MEDIA_ROOT, "cached_m3u")

_NON_TERMINAL_REFRESH_STATUSES = frozenset({
    M3UAccount.Status.FETCHING,
    M3UAccount.Status.PARSING,
})


def _delete_channels_stopping_streams(channels):
    """Delete channels after stopping any active live proxy sessions.

    Automated sync deletes must tear down proxy sessions before the DB row
    goes away so streams do not hang with no channel left to stop from Stats.
    Manual UI deletes leave this optional via the stop_stream API flag.
    """
    from apps.channels.models import Channel
    from apps.proxy.live_proxy.services.channel_service import ChannelService

    channel_list = list(channels)
    if not channel_list:
        return 0
    try:
        ChannelService.stop_channels(
            getattr(channel, "uuid", None) for channel in channel_list
        )
    except Exception as e:
        logger.warning("Failed stopping proxy sessions before channel delete: %s", e)
    channel_ids = [channel.id for channel in channel_list]
    Channel.objects.filter(id__in=channel_ids).delete()
    return len(channel_ids)


def _release_task_db_connection():
    """Return the Celery worker's DB connection to a clean state after ORM errors."""
    from django.db import close_old_connections
    close_old_connections()


def _db_query_with_retry(fn, *, label="DB query", max_retries=2):
    """
    Run an ORM read with one connection reset + retry on transient failures.

    Poisoned Celery worker connections often surface as OperationalError or as
    ``IndexError: list index out of range`` inside Django's row converters.
    """
    from django.db import DatabaseError, InterfaceError, OperationalError

    transient_errors = (OperationalError, InterfaceError, IndexError, DatabaseError)
    for attempt in range(max_retries):
        try:
            return fn()
        except transient_errors as exc:
            if attempt + 1 >= max_retries:
                raise
            logger.warning(
                "%s failed (%s), resetting DB connection (%s/%s)",
                label,
                exc,
                attempt + 1,
                max_retries,
            )
            _release_task_db_connection()


def _get_active_m3u_account(account_id):
    return _db_query_with_retry(
        lambda: M3UAccount.objects.select_related("user_agent").get(id=account_id, is_active=True),
        label=f"load active M3U account {account_id}",
    )


def _set_m3u_account_status(
    account_id,
    status,
    last_message=None,
    *,
    account_name=None,
    notify_error=False,
    ws_action="parsing",
    ws_error=None,
):
    """Update account status using a fresh connection (safe after DB failures)."""
    _release_task_db_connection()
    update = {"status": status}
    if last_message is not None:
        update["last_message"] = last_message
    try:
        M3UAccount.objects.filter(id=account_id).update(**update)
        if notify_error:
            error_msg = ws_error or last_message
            send_m3u_update(
                account_id,
                ws_action,
                100,
                status="error",
                error=error_msg,
            )
            name = account_name or str(account_id)
            log_system_event(
                event_type="m3u_error",
                account_name=name,
                message=error_msg,
            )
    except Exception as e:
        logger.error(
            f"Failed to set account {account_id} status to {status}: {e}"
        )


def _ensure_m3u_refresh_terminal_status(account_id):
    """Mark refresh as failed when the task exits while still in progress."""
    _release_task_db_connection()
    try:
        account_data = (
            M3UAccount.objects.filter(id=account_id)
            .values("status", "name")
            .first()
        )
        if account_data and account_data.get("status") in _NON_TERMINAL_REFRESH_STATUSES:
            message = "Refresh did not complete successfully"
            _set_m3u_account_status(
                account_id,
                M3UAccount.Status.ERROR,
                message,
                account_name=account_data.get("name") or None,
                notify_error=True,
                ws_error=message,
            )
    except Exception as e:
        logger.debug(
            f"Could not verify terminal refresh status for account {account_id}: {e}"
        )

_EXTINF_ATTR_RE = re.compile(r'([^\s=]+)\s*=\s*(["\'])(.*?)\2')


def _open_m3u_text_source(source_path):
    """Open an on-disk M3U (or .m3u.gz / .m3u.xz) file for line-by-line parsing."""
    if source_path.endswith(".gz"):
        return gzip.open(source_path, "rt", encoding="utf-8", errors="ignore")
    if source_path.endswith(".xz"):
        return lzma.open(source_path, "rt", encoding="utf-8", errors="ignore")
    return open(source_path, "r", encoding="utf-8", errors="ignore")


def fetch_m3u_lines(account, use_cache=False):
    """Fetch M3U source for parsing.

    On success returns ``(source, True)`` where *source* is either a filesystem
    path (streamed during parse) or, for ZIP uploads only, an in-memory line
    list. Failures return ``(None, False)``.
    """
    os.makedirs(m3u_dir, exist_ok=True)
    file_path = os.path.join(m3u_dir, f"{account.id}.m3u")

    if account.server_url:
        if not use_cache or not os.path.exists(file_path):
            try:
                user_agent = account.get_user_agent_string()

                logger.debug(
                    f"Using user agent: {user_agent} for M3U account: {account.name}"
                )
                headers = {"User-Agent": user_agent}
                logger.info(f"Fetching from URL {account.server_url}")

                account.status = M3UAccount.Status.FETCHING
                account.last_message = "Starting download..."
                account.save(update_fields=["status", "last_message"])

                response = requests.get(
                    account.server_url, headers=headers, stream=True,
                    timeout=(30, 60),
                )

                logger.debug(f"HTTP Response: {response.status_code} from {account.server_url}")
                logger.debug(f"Content-Type: {response.headers.get('content-type', 'Not specified')}")
                logger.debug(f"Content-Length: {response.headers.get('content-length', 'Not specified')}")
                logger.debug(f"Response headers: {dict(response.headers)}")

                if hasattr(response, 'url') and response.url != account.server_url:
                    logger.warning(f"Request was redirected from {account.server_url} to {response.url}")

                if response.status_code < 200 or response.status_code >= 300:
                    try:
                        response_content = response.text[:1000]
                        logger.error(f"Error response content: {response_content!r}")
                    except Exception as e:
                        logger.error(f"Could not read error response content: {e}")
                        response_content = "Could not read error response content"

                    if response.status_code == 884:
                        error_msg = f"Server returned HTTP 884 (authentication/authorization failure) from URL: {account.server_url}. Server message: {response_content}"
                    elif response.status_code >= 800:
                        error_msg = f"Server returned non-standard HTTP status {response.status_code} from URL: {account.server_url}. Server message: {response_content}"
                    elif response.status_code == 404:
                        error_msg = f"M3U file not found (404) at URL: {account.server_url}. Server message: {response_content}"
                    elif response.status_code == 403:
                        error_msg = f"Access forbidden (403) to M3U file at URL: {account.server_url}. Server message: {response_content}"
                    elif response.status_code == 401:
                        error_msg = f"Authentication required (401) for M3U file at URL: {account.server_url}. Server message: {response_content}"
                    elif response.status_code == 500:
                        error_msg = f"Server error (500) while fetching M3U file from URL: {account.server_url}. Server message: {response_content}"
                    else:
                        error_msg = f"HTTP error ({response.status_code}) while fetching M3U file from URL: {account.server_url}. Server message: {response_content}"

                    logger.error(error_msg)
                    _set_m3u_account_status(
                        account.id,
                        M3UAccount.Status.ERROR,
                        error_msg,
                        account_name=account.name,
                        notify_error=True,
                        ws_action="downloading",
                        ws_error=error_msg,
                    )
                    return None, False

                response.raise_for_status()

                total_size = int(response.headers.get("Content-Length", 0))
                downloaded = 0
                start_time = time.time()
                last_update_time = start_time
                progress = 0
                has_content = False

                temp_path = file_path + ".tmp"
                try:
                    send_m3u_update(account.id, "downloading", 0)
                    with open(temp_path, "wb") as tmp_file:
                        for chunk in response.iter_content(chunk_size=8192):
                            if chunk:
                                tmp_file.write(chunk)
                                has_content = True

                                downloaded += len(chunk)
                                elapsed_time = time.time() - start_time

                                speed = downloaded / elapsed_time / 1024

                                if total_size and total_size > 0:
                                    progress = (downloaded / total_size) * 100

                                time_remaining = (
                                    (total_size - downloaded) / (speed * 1024)
                                    if speed > 0
                                    else 0
                                )

                                current_time = time.time()
                                if current_time - last_update_time >= 0.5:
                                    last_update_time = current_time
                                    if progress > 0:
                                        progress_msg = f"Downloading: {progress:.1f}% - {speed:.1f} KB/s - {time_remaining:.1f}s remaining"
                                        account.last_message = progress_msg
                                        account.save(update_fields=["last_message"])

                                        send_m3u_update(
                                            account.id,
                                            "downloading",
                                            progress,
                                            speed=speed,
                                            elapsed_time=elapsed_time,
                                            time_remaining=time_remaining,
                                            message=progress_msg,
                                        )

                    logger.info(f"Download completed. Has content: {has_content}, Content length: {downloaded} bytes")
                    if not has_content or downloaded == 0:
                        error_msg = f"Server responded successfully (HTTP {response.status_code}) but provided empty M3U file from URL: {account.server_url}"
                        logger.error(error_msg)
                        _set_m3u_account_status(
                            account.id,
                            M3UAccount.Status.ERROR,
                            error_msg,
                            account_name=account.name,
                            notify_error=True,
                            ws_action="downloading",
                            ws_error=error_msg,
                        )
                        return None, False

                    VALIDATION_READ_SIZE = 32768
                    try:
                        with open(temp_path, "rb") as vf:
                            head_bytes = vf.read(VALIDATION_READ_SIZE)
                        head_str = head_bytes.decode('utf-8', errors='ignore')
                        head_lines = head_str.strip().split('\n')

                        with open(temp_path, "rb") as vf:
                            total_lines = sum(1 for _ in vf)

                        preview_lines = head_lines[:5]
                        logger.info(f"Content preview (first 5 lines): {preview_lines}")
                        logger.info(f"Total lines in content: {total_lines}")

                        is_valid_m3u = False

                        head_lower = head_str.lower()
                        if any(error_indicator in head_lower for error_indicator in [
                            '<html', '<!doctype html', 'error', 'not found', '404', '403', '500',
                            'access denied', 'unauthorized', 'forbidden', 'invalid', 'expired'
                        ]):
                            logger.warning(f"Content appears to be an error response disguised as HTTP 200: {head_str[:200]!r}")

                        if head_lines and head_lines[0].strip().upper().startswith('#EXTM3U'):
                            is_valid_m3u = True
                            logger.info("Content validated as M3U: starts with #EXTM3U")
                        elif any(line.strip().startswith('#EXTINF:') for line in head_lines):
                            is_valid_m3u = True
                            logger.info("Content validated as M3U: contains #EXTINF entries")
                        elif any(line.strip().startswith('http') for line in head_lines):
                            is_valid_m3u = True
                            logger.info("Content validated as M3U: contains HTTP URLs")
                        elif any(line.strip().startswith(('rtsp', 'rtp', 'udp')) for line in head_lines):
                            is_valid_m3u = True
                            logger.info("Content validated as M3U: contains RTSP/RTP/UDP URLs")

                        if not is_valid_m3u:
                            logger.error(f"Invalid M3U content received. First 200 characters: {head_str[:200]!r}")

                            if '<html' in head_lower or '<!doctype html' in head_lower:
                                error_msg = f"Server returned HTML page instead of M3U file from URL: {account.server_url}. This usually indicates an error or authentication issue."
                            elif 'error' in head_lower or 'not found' in head_lower:
                                error_msg = f"Server returned an error message instead of M3U file from URL: {account.server_url}. Content: {head_str[:100]}"
                            elif len(head_str.strip()) == 0:
                                error_msg = f"Server returned completely empty response from URL: {account.server_url}"
                            else:
                                error_msg = f"Server provided invalid M3U content from URL: {account.server_url}. Content does not appear to be a valid M3U file."
                            logger.error(error_msg)
                            _set_m3u_account_status(
                                account.id,
                                M3UAccount.Status.ERROR,
                                error_msg,
                                account_name=account.name,
                                notify_error=True,
                                ws_action="downloading",
                                ws_error=error_msg,
                            )
                            return None, False

                    except UnicodeDecodeError:
                        with open(temp_path, "rb") as vf:
                            first_bytes = vf.read(200)
                        logger.error(f"Non-text content received. First 200 bytes: {first_bytes!r}")
                        error_msg = f"Server provided non-text content from URL: {account.server_url}. Unable to process as M3U file."
                        logger.error(error_msg)
                        _set_m3u_account_status(
                            account.id,
                            M3UAccount.Status.ERROR,
                            error_msg,
                            account_name=account.name,
                            notify_error=True,
                            ws_action="downloading",
                            ws_error=error_msg,
                        )
                        return None, False

                    os.replace(temp_path, file_path)

                    dl_size = downloaded / 1024 / 1024
                    final_msg = f"Download complete. Size: {dl_size:.2f} MB, Time: {time.time() - start_time:.1f}s"
                    account.last_message = final_msg
                    account.save(update_fields=["last_message"])
                    send_m3u_update(account.id, "downloading", 100, message=final_msg)

                finally:
                    if os.path.exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            pass
            except requests.exceptions.HTTPError as e:
                status_code = e.response.status_code if e.response else "unknown"

                response_content = ""
                if e.response:
                    try:
                        response_content = e.response.text[:500]
                        logger.error(f"HTTP error response content: {response_content!r}")
                    except Exception as content_error:
                        logger.error(f"Could not read HTTP error response content: {content_error}")
                        response_content = "Could not read error response content"

                if status_code == 404:
                    error_msg = f"M3U file not found (404) at URL: {account.server_url}. Server message: {response_content}"
                elif status_code == 403:
                    error_msg = f"Access forbidden (403) to M3U file at URL: {account.server_url}. Server message: {response_content}"
                elif status_code == 401:
                    error_msg = f"Authentication required (401) for M3U file at URL: {account.server_url}. Server message: {response_content}"
                elif status_code == 500:
                    error_msg = f"Server error (500) while fetching M3U file from URL: {account.server_url}. Server message: {response_content}"
                else:
                    error_msg = f"HTTP error ({status_code}) while fetching M3U file from URL: {account.server_url}. Server message: {response_content}"

                logger.error(error_msg)
                _set_m3u_account_status(
                    account.id,
                    M3UAccount.Status.ERROR,
                    error_msg,
                    account_name=account.name,
                    notify_error=True,
                    ws_action="downloading",
                    ws_error=error_msg,
                )
                return None, False
            except requests.exceptions.RequestException as e:
                if "timeout" in str(e).lower():
                    error_msg = f"Timeout while fetching M3U file from URL: {account.server_url}"
                elif "connection" in str(e).lower():
                    error_msg = f"Connection error while fetching M3U file from URL: {account.server_url}"
                else:
                    error_msg = f"Network error while fetching M3U file from URL: {account.server_url} - {str(e)}"

                logger.error(error_msg)
                _set_m3u_account_status(
                    account.id,
                    M3UAccount.Status.ERROR,
                    error_msg,
                    account_name=account.name,
                    notify_error=True,
                    ws_action="downloading",
                    ws_error=error_msg,
                )
                return None, False
            except Exception as e:
                error_msg = f"Unexpected error while fetching M3U file from URL: {account.server_url} - {str(e)}"
                logger.error(error_msg)
                _set_m3u_account_status(
                    account.id,
                    M3UAccount.Status.ERROR,
                    error_msg,
                    account_name=account.name,
                    notify_error=True,
                    ws_action="downloading",
                    ws_error=error_msg,
                )
                return None, False

        if not os.path.exists(file_path) or os.path.getsize(file_path) == 0:
            error_msg = f"M3U file is unexpectedly missing or empty after validation: {file_path}"
            logger.error(error_msg)
            _set_m3u_account_status(
                account.id,
                M3UAccount.Status.ERROR,
                error_msg,
                account_name=account.name,
                notify_error=True,
                ws_action="downloading",
                ws_error=error_msg,
            )
            return None, False

        return file_path, True

    elif account.file_path:
        try:
            if account.file_path.endswith(".gz"):
                return account.file_path, True

            elif account.file_path.endswith(".xz"):
                return account.file_path, True

            elif account.file_path.endswith(".zip"):
                with zipfile.ZipFile(account.file_path, "r") as zip_file:
                    for name in zip_file.namelist():
                        if name.endswith(".m3u"):
                            with zip_file.open(name) as f:
                                return [
                                    line.decode("utf-8", errors="ignore") for line in f.readlines()
                                ], True

                    error_msg = (
                        f"No .m3u file found in ZIP archive: {account.file_path}"
                    )
                    logger.warning(error_msg)
                    _set_m3u_account_status(
                        account.id,
                        M3UAccount.Status.ERROR,
                        error_msg,
                        account_name=account.name,
                        notify_error=True,
                        ws_action="downloading",
                        ws_error=error_msg,
                    )
                    return None, False

            else:
                return account.file_path, True

        except (IOError, OSError, zipfile.BadZipFile, gzip.BadGzipFile, lzma.LZMAError) as e:
            error_msg = f"Error opening file {account.file_path}: {e}"
            logger.error(error_msg)
            _set_m3u_account_status(
                account.id,
                M3UAccount.Status.ERROR,
                error_msg,
                account_name=account.name,
                notify_error=True,
                ws_action="downloading",
                ws_error=error_msg,
            )
            return None, False

    error_msg = "No M3U source available (missing URL and file)"
    logger.error(error_msg)
    _set_m3u_account_status(
        account.id,
        M3UAccount.Status.ERROR,
        error_msg,
        account_name=account.name,
        notify_error=True,
        ws_action="downloading",
        ws_error=error_msg,
    )
    return None, False


def get_case_insensitive_attr(attributes, key, default=""):
    """Get attribute value using case-insensitive key lookup."""
    for attr_key, attr_value in attributes.items():
        if attr_key.lower() == key.lower():
            return attr_value
    return default


def parse_extinf_line(line: str) -> dict:
    """
    Parse an EXTINF line from an M3U file.
    This function removes the "#EXTINF:" prefix, then extracts all key="value" attributes,
    and treats everything after the last attribute as the display name.

    Returns a dictionary with:
      - 'attributes': a dict of attribute key/value pairs (e.g. tvg-id, tvg-logo, group-title)
      - 'display_name': the text after the attributes (the fallback display name)
      - 'name': the value from tvg-name (if present) or the display name otherwise.
    """
    if not line.startswith("#EXTINF:"):
        return None
    content = line[len("#EXTINF:") :].strip()

    attrs = {}
    last_attr_end = 0

    for match in _EXTINF_ATTR_RE.finditer(content):
        attrs[match.group(1).lower()] = match.group(3)
        last_attr_end = match.end()

    if last_attr_end > 0:
        remaining = content[last_attr_end:].strip()
        if remaining.startswith(','):
            remaining = remaining[1:].strip()
        display_name = remaining
    else:
        parts = content.split(',', 1)
        if len(parts) == 2:
            display_name = parts[1].strip()
        else:
            display_name = content.strip()

    name = display_name or attrs.get("tvc-guide-title") or attrs.get("tvg-name") or content.strip()
    return {"attributes": attrs, "display_name": display_name, "name": name}


def iter_m3u_entries(lines):
    """
    Generator that yields fully-assembled M3U stream entries from raw lines.

    Each yielded dict is guaranteed to contain a ``url`` key in addition to the
    fields produced by :func:`parse_extinf_line` (``attributes``, ``display_name``,
    ``name``).  Recognised extended-tag lines that appear *between* an ``#EXTINF``
    and its URL are accumulated into the pending entry so they are available for
    downstream processing:

    - ``#EXTGRP`` — sets ``attributes["group-title"]`` when no ``group-title``
      attribute was present on the ``#EXTINF`` line (explicit attribute wins).
    - ``#EXTVLCOPT`` — stored as a list under the ``vlc_opts`` key.

    Unknown directives (``#KODIPROP``, etc.) and blank lines are
    silently skipped while keeping the pending entry intact.  A second ``#EXTINF``
    before a URL discards the first entry with a warning.  A trailing ``#EXTINF``
    at end-of-file with no URL is also discarded.

    Adding support for a new directive requires only a new ``elif`` branch here;
    no other code needs to change.
    """
    pending = None
    pending_line_num = None
    for line_num, raw_line in enumerate(lines, 1):
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("#EXTINF"):
            if pending is not None:
                logger.warning(
                    f"Line {pending_line_num}: #EXTINF had no URL (next #EXTINF at line {line_num}); "
                    f"discarding entry: {list(pending['attributes'].items())[:3]}"
                )
            parsed = parse_extinf_line(line)
            if parsed is None:
                logger.warning(f"Line {line_num}: Failed to parse #EXTINF: {line[:200]}")
            pending = parsed
            pending_line_num = line_num

        elif line.startswith("#EXTGRP:"):
            if pending is not None and "group-title" not in pending["attributes"]:
                pending["attributes"]["group-title"] = line[len("#EXTGRP:"):].strip()

        elif line.startswith("#EXTVLCOPT:"):
            if pending is not None:
                pending.setdefault("vlc_opts", []).append(line[len("#EXTVLCOPT:"):])

        elif pending is not None and line.startswith(("http", "rtsp", "rtp", "udp")):
            pending["url"] = normalize_stream_url(line) if line.startswith("udp") else line
            yield pending
            pending = None
            pending_line_num = None


    if pending is not None:
        logger.warning(
            f"Line {pending_line_num}: #EXTINF at end of file had no URL; "
            f"discarding entry: {list(pending['attributes'].items())[:3]}"
        )


@shared_task
def refresh_m3u_accounts():
    """Queue background parse for all active M3UAccounts."""
    active_accounts = M3UAccount.objects.filter(is_active=True)
    count = 0
    for account in active_accounts:
        refresh_single_m3u_account.delay(account.id)
        count += 1

    msg = f"Queued M3U refresh for {count} active account(s)."
    logger.info(msg)
    return msg


def check_field_lengths(streams_to_create):
    for stream in streams_to_create:
        for field, value in stream.__dict__.items():
            if isinstance(value, str) and len(value) > 255:
                print(f"{field} --- {value}")

        print("")
        print("")


@shared_task
def process_groups(account, groups, scan_start_time=None):
    """Process groups and update their relationships with the M3U account.

    Args:
        account: M3UAccount instance
        groups: Dict of group names to custom properties
        scan_start_time: Timestamp when the scan started (for consistent last_seen marking)
    """
    if scan_start_time is None:
        scan_start_time = timezone.now()

    existing_groups = {
        group.name: group
        for group in ChannelGroup.objects.filter(
            name__in=groups.keys(), channel_profile__isnull=True
        )
    }
    logger.info(f"Currently {len(existing_groups)} existing groups")

    account_custom_props = ensure_custom_properties_dict(account.custom_properties)
    auto_enable_new_groups_live = account_custom_props.get("auto_enable_new_groups_live", True)

    existing_group_objs = []
    groups_to_create = []

    for group_name, custom_props in groups.items():
        if group_name in existing_groups:
            existing_group_objs.append(existing_groups[group_name])
        else:
            groups_to_create.append(ChannelGroup(name=group_name))

    if groups_to_create:
        logger.info(f"Creating {len(groups_to_create)} new groups for account {account.id}")
        newly_created_group_objs = list(
            ChannelGroup.objects.bulk_create_provider_groups(
                group.name for group in groups_to_create
            )
        )
        logger.debug(f"Successfully created {len(newly_created_group_objs)} new groups")
    else:
        newly_created_group_objs = []

    all_group_objs = existing_group_objs + newly_created_group_objs

    existing_relationships = _db_query_with_retry(
        lambda: {
            rel.channel_group.name: rel
            for rel in ChannelGroupM3UAccount.objects.filter(
                m3u_account=account,
                channel_group__name__in=groups.keys(),
            ).select_related("channel_group")
        },
        label=f"process_groups relationships for account {account.id}",
    )

    relations_to_create = []
    relations_to_update = []

    for group in all_group_objs:
        custom_props = groups.get(group.name, {})

        if group.name in existing_relationships:
            existing_rel = existing_relationships[group.name]

            existing_custom_props = ensure_custom_properties_dict(
                existing_rel.custom_properties
            )

            new_xc_id = custom_props.get("xc_id")
            existing_xc_id = existing_custom_props.get("xc_id")

            if new_xc_id != existing_xc_id:
                updated_custom_props = existing_custom_props.copy()
                if new_xc_id is not None:
                    updated_custom_props["xc_id"] = new_xc_id
                elif "xc_id" in updated_custom_props:
                    del updated_custom_props["xc_id"]

                existing_rel.custom_properties = updated_custom_props
                existing_rel.last_seen = scan_start_time
                existing_rel.is_stale = False
                relations_to_update.append(existing_rel)
                logger.debug(f"Updated xc_id for group '{group.name}' from '{existing_xc_id}' to '{new_xc_id}' - account {account.id}")
            else:
                if isinstance(existing_rel.custom_properties, str):
                    existing_rel.custom_properties = existing_custom_props
                existing_rel.last_seen = scan_start_time
                existing_rel.is_stale = False
                relations_to_update.append(existing_rel)
                logger.debug(f"xc_id unchanged for group '{group.name}' - account {account.id}")
        else:
            if not auto_enable_new_groups_live:
                logger.info(f"Group '{group.name}' is new to account {account.id} - creating relationship but DISABLED (auto_enable_new_groups_live=False)")

            relations_to_create.append(
                ChannelGroupM3UAccount(
                    channel_group=group,
                    m3u_account=account,
                    custom_properties=custom_props,
                    enabled=auto_enable_new_groups_live,
                    last_seen=scan_start_time,
                    is_stale=False,
                )
            )

    if relations_to_create:
        ChannelGroupM3UAccount.objects.bulk_create(relations_to_create, ignore_conflicts=True)
        logger.debug(f"Created {len(relations_to_create)} new group relationships for account {account.id}")

    if relations_to_update:
        ChannelGroupM3UAccount.objects.bulk_update(relations_to_update, ['custom_properties', 'last_seen', 'is_stale'])
        logger.info(f"Updated {len(relations_to_update)} existing group relationships for account {account.id}")


def cleanup_stale_group_relationships(account, scan_start_time):
    """
    Remove group relationships that haven't been seen since the stale retention period.
    This follows the same logic as stream cleanup for consistency.
    """
    if account.locked and account.name == CUSTOM_M3U_ACCOUNT_NAME:
        return 0

    stale_cutoff = scan_start_time - timezone.timedelta(days=account.stale_stream_days)
    logger.info(
        f"Removing group relationships not seen since {stale_cutoff} for M3U account {account.id}"
    )

    stale_relationships = ChannelGroupM3UAccount.objects.filter(
        m3u_account=account,
        last_seen__lt=stale_cutoff
    ).select_related('channel_group')

    relations_to_delete = list(stale_relationships)
    deleted_count = len(relations_to_delete)

    if deleted_count > 0:
        logger.info(
            f"Found {deleted_count} stale group relationships for account {account.id}: "
            f"{[rel.channel_group.name for rel in relations_to_delete]}"
        )

        stale_relationships.delete()

        orphaned_group_ids = []
        for rel in relations_to_delete:
            group = rel.channel_group

            remaining_m3u_relationships = ChannelGroupM3UAccount.objects.filter(
                channel_group=group
            ).exists()

            has_direct_channels = group.related_channels().exists()

            if not remaining_m3u_relationships and not has_direct_channels:
                orphaned_group_ids.append(group.id)
                logger.debug(f"Group '{group.name}' has no remaining associations and will be deleted")

        if orphaned_group_ids:
            orphaned_groups = ChannelGroup.objects.filter(
                id__in=orphaned_group_ids,
                m3u_accounts__isnull=True,
                channels__isnull=True,
            )
            deleted_groups = list(orphaned_groups.values_list('name', flat=True))
            orphaned_groups.delete()
            logger.info(
                f"Deleted {len(deleted_groups)} orphaned groups that had no remaining associations: {deleted_groups}"
            )
    else:
        logger.debug(f"No stale group relationships found for account {account.id}")

    return deleted_count


def collect_xc_streams(account_id, enabled_groups):
    """Collect all XC streams in a single API call and filter by enabled groups."""
    account = M3UAccount.objects.select_related("user_agent").get(id=account_id)
    all_streams = []
    filtered_count = 0

    enabled_category_ids = {}
    for group_name, props in enabled_groups.items():
        if "xc_id" in props:
            enabled_category_ids[str(props["xc_id"])] = {
                "name": group_name,
                "props": props
            }

    try:
        with XCClient(
            account.server_url,
            account.username,
            account.password,
            account.get_user_agent_string(),
        ) as xc_client:

            stream_url_prefix = (
                f"{xc_client.server_url.rstrip('/')}/live/"
                f"{xc_client.username}/{xc_client.password}/"
            )

            logger.info("Fetching ALL live streams from XC provider...")
            all_xc_streams = xc_client.get_all_live_streams()

            if not all_xc_streams:
                logger.warning("No live streams returned from XC provider")
                return []

            logger.info(f"Retrieved {len(all_xc_streams)} total live streams from provider")

            for stream in all_xc_streams:
                category_id = str(stream.get("category_id", ""))
                if category_id not in enabled_category_ids:
                    continue

                group_info = enabled_category_ids[category_id]
                stream_name = stream.get("name") or (
                    f"{account.name} - {stream.get('stream_id', 'Unknown')}"
                )
                if not stream.get("name"):
                    logger.warning(
                        "XC stream has null/empty name; using generated name '%s' "
                        "(stream_id=%s)",
                        stream_name, stream.get("stream_id", "unknown"),
                    )

                stream_id = stream.get("stream_id")
                attributes = {
                    "tvg-id": stream.get("epg_channel_id", ""),
                    "tvg-logo": stream.get("stream_icon", ""),
                    "group-title": group_info["name"],
                    "stream_id": str(stream.get("stream_id", "")),
                    "num": stream.get("num"),
                    "category_id": category_id,
                    "stream_type": stream.get("stream_type", ""),
                    "added": stream.get("added", ""),
                    "is_adult": str(stream.get("is_adult", "0")),
                    "custom_sid": stream.get("custom_sid", ""),
                    **{
                        k: str(v)
                        for k, v in stream.items()
                        if k not in [
                            "name", "stream_id", "epg_channel_id", "stream_icon",
                            "category_id", "stream_type", "added", "is_adult",
                            "custom_sid", "num",
                        ] and v is not None
                    },
                }
                all_streams.append({
                    "name": stream_name,
                    "url": f"{stream_url_prefix}{stream_id}.ts",
                    "attributes": attributes,
                })
                filtered_count += 1

            del all_xc_streams
            gc.collect()

    except Exception as e:
        logger.error(f"Failed to fetch XC streams: {str(e)}")
        return []

    logger.info(
        f"Filtered {filtered_count} streams from {len(enabled_category_ids)} enabled categories"
    )
    return all_streams


def _compile_m3u_stream_filters(filter_queryset):
    """Compile account M3UFilter rows once per refresh for batch workers."""
    compiled = []
    for filter_obj in filter_queryset:
        flags = (
            re.IGNORECASE
            if (filter_obj.custom_properties or {}).get("case_sensitive", True) is False
            else 0
        )
        compiled.append((re.compile(filter_obj.regex_pattern, flags), filter_obj))
    return compiled


def _stream_passes_m3u_filters(name, url, group_title, compiled_filters):
    """Return False when the first matching filter excludes the stream."""
    for pattern, filter_obj in compiled_filters:
        logger.trace("Checking filter pattern %s", pattern.pattern)
        if filter_obj.filter_type == "url":
            target = url
        elif filter_obj.filter_type == "group":
            target = group_title
        else:
            target = name

        if pattern.search(target or ""):
            logger.debug(
                "Stream %s - %s matches filter pattern %s",
                name, url, filter_obj.regex_pattern,
            )
            return not filter_obj.exclude
    return True


_STREAM_TOUCH_FIELDS = ("last_seen", "is_stale")
_STREAM_CHANGED_FIELDS = (
    "name", "url", "logo_url", "tvg_id", "custom_properties", "is_adult",
    "last_seen", "updated_at", "is_stale", "stream_id", "stream_chno",
    "channel_group_id", "is_catchup", "catchup_days", "is_radio",
)


def _bulk_update_stream_refresh_batches(changed_streams, touch_streams, *, batch_size):
    """Unchanged streams only need last_seen/is_stale; changed rows get the full set."""
    if touch_streams:
        Stream.objects.bulk_update(
            touch_streams, list(_STREAM_TOUCH_FIELDS), batch_size=batch_size,
        )
    if changed_streams:
        Stream.objects.bulk_update(
            changed_streams, list(_STREAM_CHANGED_FIELDS), batch_size=batch_size,
        )


def _batch_stream_count_message(created, updated, unchanged):
    """Human-readable batch summary; unchanged = last_seen touch only."""
    return (
        f"{created} created, {updated} updated, {unchanged} unchanged."
    )


def _parse_batch_stream_counts(result):
    """Extract (created, updated, unchanged) from a batch processing result string."""
    if not isinstance(result, str):
        return 0, 0, 0
    try:
        created = int(re.search(r"(\d+) created", result).group(1))
        updated = int(re.search(r"(\d+) updated", result).group(1))
        unchanged = int(re.search(r"(\d+) unchanged", result).group(1))
        return created, updated, unchanged
    except (AttributeError, ValueError):
        return 0, 0, 0


def process_xc_category_direct(account_id, batch, groups, hash_keys):
    from django.db import connections

    connections.close_all()

    account = M3UAccount.objects.select_related("user_agent").get(id=account_id)

    streams_to_create = []
    streams_to_update = []
    streams_to_touch = []
    stream_hashes = {}

    try:
        with XCClient(
            account.server_url,
            account.username,
            account.password,
            account.get_user_agent_string(),
        ) as xc_client:
            logger.debug(f"Processing XC batch: {batch}")

            for group_name, props in batch.items():
                if "xc_id" not in props:
                    logger.error(
                        f"Missing xc_id for group {group_name} in batch {batch}"
                    )
                    continue

                group_id = groups.get(group_name)
                if not group_id:
                    logger.error(f"Group {group_name} not found in enabled groups")
                    continue

                try:
                    logger.debug(
                        f"Fetching streams for XC category: {group_name} (ID: {props['xc_id']})"
                    )
                    streams = xc_client.get_live_category_streams(props["xc_id"])

                    if not streams:
                        logger.warning(
                            f"No streams found for XC category {group_name} (ID: {props['xc_id']})"
                        )
                        continue

                    logger.debug(
                        f"Found {len(streams)} streams for category {group_name}"
                    )

                    for stream in streams:
                        name = stream.get("name") or f"{account.name} - {stream.get('stream_id', 'Unknown')}"
                        if not stream.get("name"):
                            logger.warning(
                                f"XC stream has null/empty name in category {group_name}; "
                                f"using generated name '{name}' (stream_id={stream.get('stream_id', 'unknown')})"
                            )
                        raw_stream_id = stream.get("stream_id", "")
                        provider_stream_id = None
                        if raw_stream_id:
                            try:
                                provider_stream_id = int(raw_stream_id)
                            except (ValueError, TypeError):
                                pass
                        url = xc_client.get_stream_url(stream["stream_id"])
                        tvg_id = stream.get("epg_channel_id", "")
                        tvg_logo = stream.get("stream_icon", "")
                        group_title = group_name
                        stream_chno = stream.get("num")
                        if stream_chno is not None:
                            try:
                                stream_chno = float(stream_chno)
                            except (ValueError, TypeError):
                                stream_chno = None

                        stream_hash = Stream.generate_hash_key(
                            name, url, tvg_id, hash_keys, m3u_id=account_id, group=group_title,
                            account_type='XC', stream_id=provider_stream_id
                        )
                        _tv_archive = str(stream.get("tv_archive", "0"))
                        _is_catchup = _tv_archive in ("1", "True")
                        try:
                            _catchup_days = int(stream.get("tv_archive_duration", 0) or 0)
                        except (TypeError, ValueError):
                            _catchup_days = 0

                        stream_props = {
                            "name": name,
                            "url": url,
                            "logo_url": tvg_logo,
                            "tvg_id": tvg_id,
                            "m3u_account": account,
                            "channel_group_id": int(group_id),
                            "stream_hash": stream_hash,
                            "custom_properties": stream,
                            "is_adult": parse_is_adult(stream.get("is_adult", 0)),
                            "is_stale": False,
                            "stream_id": provider_stream_id,
                            "stream_chno": stream_chno,
                            "is_catchup": _is_catchup,
                            "catchup_days": _catchup_days,
                        }

                        if stream_hash not in stream_hashes:
                            stream_hashes[stream_hash] = stream_props
                except Exception as e:
                    logger.error(
                        f"Error processing XC category {group_name} (ID: {props['xc_id']}): {str(e)}"
                    )
                    continue

        existing_streams = {
            s.stream_hash: s
            for s in Stream.objects.filter(stream_hash__in=stream_hashes.keys()).select_related('m3u_account').only(
                'id', 'stream_hash', 'name', 'url', 'logo_url', 'tvg_id', 'custom_properties', 'last_seen', 'updated_at', 'm3u_account', 'stream_id', 'stream_chno', 'channel_group_id', 'is_catchup', 'catchup_days'
            )
        }

        for stream_hash, stream_props in stream_hashes.items():
            if stream_hash in existing_streams:
                obj = existing_streams[stream_hash]
                changed = (
                    obj.name != stream_props["name"] or
                    obj.url != stream_props["url"] or
                    obj.logo_url != stream_props["logo_url"] or
                    obj.tvg_id != stream_props["tvg_id"] or
                    obj.custom_properties != stream_props["custom_properties"] or
                    obj.is_adult != stream_props["is_adult"] or
                    obj.stream_id != stream_props["stream_id"] or
                    obj.stream_chno != stream_props["stream_chno"] or
                    obj.channel_group_id != stream_props["channel_group_id"] or
                    obj.is_catchup != stream_props["is_catchup"] or
                    obj.catchup_days != stream_props["catchup_days"]
                )

                if changed:
                    for key, value in stream_props.items():
                        setattr(obj, key, value)
                    obj.last_seen = timezone.now()
                    obj.updated_at = timezone.now()
                    obj.is_stale = False
                    streams_to_update.append(obj)
                else:
                    obj.last_seen = timezone.now()
                    obj.is_stale = False
                    streams_to_touch.append(obj)

                del existing_streams[stream_hash]
            else:
                stream_props["last_seen"] = timezone.now()
                stream_props["updated_at"] = (
                    timezone.now()
                )
                stream_props["is_stale"] = False
                streams_to_create.append(Stream(**stream_props))

        try:
            with transaction.atomic():
                if streams_to_create:
                    Stream.objects.bulk_create(streams_to_create, ignore_conflicts=True)

                _bulk_update_stream_refresh_batches(
                    streams_to_update, streams_to_touch, batch_size=150,
                )

                if len(existing_streams.keys()) > 0:
                    Stream.objects.bulk_update(existing_streams.values(), ["last_seen"])
        except Exception as e:
            logger.error(f"Bulk operation failed for XC streams: {str(e)}")

        retval = (
            "Batch processed: "
            + _batch_stream_count_message(
                len(streams_to_create),
                len(streams_to_update),
                len(streams_to_touch),
            )
        )

    except Exception as e:
        logger.error(f"XC category processing error: {str(e)}")
        retval = f"Error processing XC batch: {str(e)}"
    finally:
        connections.close_all()

    del streams_to_create, streams_to_update, streams_to_touch, stream_hashes, existing_streams
    gc.collect()

    return retval


def process_m3u_batch_direct(account_id, batch, groups, hash_keys, compiled_filters=None):
    """Processes a batch of M3U streams using bulk operations with thread-safe DB connections.

    ``compiled_filters`` should be pre-built once per account refresh and shared
    across batch workers. Pass an empty list when the account has no filters.
    """
    from django.db import connections

    connections.close_all()

    account = M3UAccount.objects.select_related("user_agent").get(id=account_id)

    if compiled_filters is None:
        compiled_filters = _compile_m3u_stream_filters(account.filters.order_by("order"))

    streams_to_create = []
    streams_to_update = []
    streams_to_touch = []
    stream_hashes = {}

    name_max_length = Stream._meta.get_field('name').max_length
    url_max_length = Stream._meta.get_field('url').max_length

    logger.debug(f"Processing batch of {len(batch)} for M3U account {account_id}")
    if compiled_filters:
        logger.debug(
            "Using compiled filters: %s",
            [filter_obj.regex_pattern for _, filter_obj in compiled_filters],
        )
    for stream_info in batch:
        try:
            name, url = stream_info["name"], stream_info["url"]

            if url and len(url) > url_max_length:
                logger.warning(
                    f"Skipping stream '{name}': URL too long "
                    f"({len(url)} characters, max {url_max_length})"
                )
                continue

            name = truncate_with_warning(
                name, max_length=name_max_length, label="Stream name"
            )

            tvg_id, tvg_logo = get_case_insensitive_attr(
                stream_info["attributes"], "tvg-id", ""
            ), get_case_insensitive_attr(stream_info["attributes"], "tvg-logo", "")
            group_title = get_case_insensitive_attr(
                stream_info["attributes"], "group-title", "Default Group"
            )
            logger.trace("Processing stream: %s - %s in group %s", name, url, group_title)

            if compiled_filters and not _stream_passes_m3u_filters(
                name, url, group_title, compiled_filters,
            ):
                logger.debug("Stream excluded by filter, skipping.")
                continue

            if group_title not in groups:
                logger.debug(
                    f"Skipping stream in disabled or excluded group: {group_title}"
                )
                continue

            provider_stream_id = None
            channel_num = None
            account_type_for_hash = None

            if account.account_type == M3UAccount.Types.XC:
                account_type_for_hash = 'XC'
                raw_stream_id = stream_info["attributes"].get("stream_id", "")
                if raw_stream_id:
                    try:
                        provider_stream_id = int(raw_stream_id)
                    except (ValueError, TypeError):
                        pass
                raw_num = stream_info["attributes"].get("num")
                if raw_num is not None:
                    try:
                        channel_num = float(raw_num)
                    except (ValueError, TypeError):
                        pass
            else:
                tvg_chno = get_case_insensitive_attr(stream_info["attributes"], "tvg-chno", None)
                if tvg_chno is None:
                    tvg_chno = get_case_insensitive_attr(stream_info["attributes"], "channel-number", None)
                if tvg_chno is not None:
                    try:
                        channel_num = float(tvg_chno)
                    except (ValueError, TypeError):
                        pass

            stream_hash = Stream.generate_hash_key(
                name, url, tvg_id, hash_keys, m3u_id=account_id, group=group_title,
                account_type=account_type_for_hash, stream_id=provider_stream_id
            )

            _attrs = stream_info["attributes"]
            _tv_archive_m3u = str(_attrs.get("tv_archive", "0"))
            _is_catchup_m3u = _tv_archive_m3u in ("1", "True")
            try:
                _catchup_days_m3u = int(_attrs.get("tv_archive_duration", 0) or 0)
            except (TypeError, ValueError):
                _catchup_days_m3u = 0
            _is_radio_m3u = (
                str(get_case_insensitive_attr(_attrs, "radio", "")).lower() in ("1", "true")
                or str(_attrs.get("stream_type", "")).lower() == "radio_streams"
            )

            stream_props = {
                "name": name,
                "url": url,
                "logo_url": tvg_logo,
                "tvg_id": tvg_id,
                "m3u_account": account,
                "channel_group_id": int(groups.get(group_title)),
                "stream_hash": stream_hash,
                "custom_properties": {**_attrs, "vlc_opts": stream_info["vlc_opts"]} if "vlc_opts" in stream_info else _attrs,
                "is_adult": parse_is_adult(_attrs.get("is_adult", 0)),
                "is_stale": False,
                "stream_id": provider_stream_id,
                "stream_chno": channel_num,
                "is_catchup": _is_catchup_m3u,
                "catchup_days": _catchup_days_m3u,
                "is_radio": _is_radio_m3u,
            }

            if stream_hash not in stream_hashes:
                stream_hashes[stream_hash] = stream_props
        except Exception as e:
            logger.error(f"Failed to process stream {name}: {e}")
            logger.error(json.dumps(stream_info))

    existing_streams = {
        s.stream_hash: s
        for s in Stream.objects.filter(stream_hash__in=stream_hashes.keys()).select_related('m3u_account').only(
            'id', 'stream_hash', 'name', 'url', 'logo_url', 'tvg_id', 'custom_properties', 'last_seen', 'updated_at', 'm3u_account', 'stream_id', 'stream_chno', 'channel_group_id', 'is_catchup', 'catchup_days', 'is_radio'
        )
    }

    for stream_hash, stream_props in stream_hashes.items():
        if stream_hash in existing_streams:
            obj = existing_streams[stream_hash]
            changed = (
                obj.name != stream_props["name"] or
                obj.url != stream_props["url"] or
                obj.logo_url != stream_props["logo_url"] or
                obj.tvg_id != stream_props["tvg_id"] or
                obj.custom_properties != stream_props["custom_properties"] or
                obj.is_adult != stream_props["is_adult"] or
                obj.stream_id != stream_props["stream_id"] or
                obj.stream_chno != stream_props["stream_chno"] or
                obj.channel_group_id != stream_props["channel_group_id"] or
                obj.is_catchup != stream_props["is_catchup"] or
                obj.catchup_days != stream_props["catchup_days"] or
                obj.is_radio != stream_props["is_radio"]
            )

            obj.last_seen = timezone.now()
            obj.is_stale = False

            if changed:
                obj.name = stream_props["name"]
                obj.url = stream_props["url"]
                obj.logo_url = stream_props["logo_url"]
                obj.tvg_id = stream_props["tvg_id"]
                obj.custom_properties = stream_props["custom_properties"]
                obj.is_adult = stream_props["is_adult"]
                obj.stream_id = stream_props["stream_id"]
                obj.stream_chno = stream_props["stream_chno"]
                obj.channel_group_id = stream_props["channel_group_id"]
                obj.is_catchup = stream_props["is_catchup"]
                obj.catchup_days = stream_props["catchup_days"]
                obj.is_radio = stream_props["is_radio"]
                obj.updated_at = timezone.now()
                streams_to_update.append(obj)
            else:
                streams_to_touch.append(obj)
        else:
            stream_props["last_seen"] = timezone.now()
            stream_props["updated_at"] = timezone.now()
            stream_props["is_stale"] = False
            streams_to_create.append(Stream(**stream_props))

    try:
        with transaction.atomic():
            if streams_to_create:
                Stream.objects.bulk_create(streams_to_create, ignore_conflicts=True)

            _bulk_update_stream_refresh_batches(
                streams_to_update, streams_to_touch, batch_size=200,
            )
    except Exception as e:
        logger.error(f"Bulk operation failed: {str(e)}")
        connections.close_all()
        raise

    retval = (
        f"M3U account: {account_id}, Batch processed: "
        + _batch_stream_count_message(
            len(streams_to_create),
            len(streams_to_update),
            len(streams_to_touch),
        )
    )

    connections.close_all()

    del streams_to_create, streams_to_update, streams_to_touch, stream_hashes, existing_streams
    gc.collect()

    return retval


def _retry_failed_batches(account_id, failed_batches, groups, hash_keys, compiled_filters):
    """Retry batches that failed in the thread pool once, sequentially.

    Returns (created, updated, unchanged, failed) counts.
    """
    created = updated = unchanged = failed = 0
    for batch_idx, batch in failed_batches:
        try:
            result = process_m3u_batch_direct(
                account_id, batch, groups, hash_keys, compiled_filters
            )
        except Exception as e:
            logger.error(f"Batch {batch_idx} failed again on retry: {str(e)}")
            failed += 1
            continue
        created_count, updated_count, unchanged_count = _parse_batch_stream_counts(result)
        created += created_count
        updated += updated_count
        unchanged += unchanged_count
        logger.info(f"Batch {batch_idx} succeeded on retry")
    return created, updated, unchanged, failed


def _process_stream_batches_with_retry(
    account_id,
    batches,
    groups,
    hash_keys,
    compiled_filters,
    *,
    max_workers,
    start_time,
    error_label="thread batch",
    progress_label="Thread batch",
):
    """Run stream batches in a thread pool, then retry write failures once.

    Batches that raise before returning a result are queued for one sequential
    retry after the pool finishes. A failure after a successful write (for
    example a progress notification) does not requeue that committed batch.

    Returns (created, updated, unchanged, failed_batch_count).
    """
    streams_created = streams_updated = streams_unchanged = 0
    failed_batches = []

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_batch = {
            executor.submit(
                process_m3u_batch_direct,
                account_id,
                batch,
                groups,
                hash_keys,
                compiled_filters,
            ): i
            for i, batch in enumerate(batches)
        }

        completed_batches = 0
        total_batches = len(batches)

        for future in as_completed(future_to_batch):
            batch_idx = future_to_batch[future]
            result = None
            try:
                result = future.result()
                completed_batches += 1

                created_count, updated_count, unchanged_count = (
                    _parse_batch_stream_counts(result)
                )
                if created_count or updated_count or unchanged_count:
                    streams_created += created_count
                    streams_updated += updated_count
                    streams_unchanged += unchanged_count

                progress = int((completed_batches / total_batches) * 100)
                current_elapsed = time.time() - start_time

                if progress > 0:
                    estimated_total = (current_elapsed / progress) * 100
                    time_remaining = max(0, estimated_total - current_elapsed)
                else:
                    time_remaining = 0

                send_m3u_update(
                    account_id,
                    "parsing",
                    progress,
                    elapsed_time=current_elapsed,
                    time_remaining=time_remaining,
                    streams_processed=streams_created + streams_updated + streams_unchanged,
                )

                logger.debug(
                    f"{progress_label} {completed_batches}/{total_batches} completed"
                )

            except Exception as e:
                logger.error(f"Error in {error_label} {batch_idx}: {str(e)}")
                if result is None:
                    completed_batches += 1
                    failed_batches.append((batch_idx, batches[batch_idx]))
            finally:
                batches[batch_idx] = None

    created_count, updated_count, unchanged_count, failed_batch_count = (
        _retry_failed_batches(
            account_id, failed_batches, groups, hash_keys, compiled_filters,
        )
    )
    streams_created += created_count
    streams_updated += updated_count
    streams_unchanged += unchanged_count
    return streams_created, streams_updated, streams_unchanged, failed_batch_count


def _delete_streams_by_ids(stream_ids):
    """Delete streams and their channel links under row locks.

    ``ChannelStream.stream`` FKs are DEFERRABLE INITIALLY DEFERRED. Django's
    collector snapshots related links before deleting, so a concurrent
    ``ChannelStream`` insert after collect and before commit fails the cleanup
    COMMIT with ForeignKeyViolation. ``select_for_update`` on the stream rows
    blocks those inserts (they need KEY SHARE on the stream) until we commit.

    Links are removed with ``_raw_delete`` so cascaded per-row catch-up signals
    do not hold the lock open. Catch-up is rolled up in the same transaction as
    the deletes: a rollup failure rolls the batch back instead of leaving streams
    gone with stale channel flags. Deadlock retry is unavailable inside that
    atomic block; a deadlock fails the batch and the next refresh retries it.
    """
    from apps.channels.utils import rollup_catchup_for_channels

    ids = list(stream_ids)
    if not ids:
        return 0

    deleted = 0
    using = Stream.objects.db

    for offset in range(0, len(ids), BATCH_SIZE):
        batch = ids[offset : offset + BATCH_SIZE]
        with transaction.atomic():
            locked_ids = list(
                Stream.objects.select_for_update()
                .filter(id__in=batch)
                .order_by("id")
                .values_list("id", flat=True)
            )
            if not locked_ids:
                continue
            affected_channel_ids = list(
                ChannelStream.objects.filter(stream_id__in=locked_ids)
                .values_list("channel_id", flat=True)
                .distinct()
            )
            ChannelStream.objects.filter(stream_id__in=locked_ids)._raw_delete(using)
            Stream.objects.filter(id__in=locked_ids)._raw_delete(using)
            if affected_channel_ids:
                rollup_catchup_for_channels(affected_channel_ids)
            deleted += len(locked_ids)

    return deleted


def cleanup_streams(account_id, scan_start_time=timezone.now):
    account = M3UAccount.objects.get(id=account_id, is_active=True)
    existing_groups = ChannelGroup.objects.filter(
        m3u_accounts__m3u_account=account,
        m3u_accounts__enabled=True,
    ).values_list("id", flat=True)
    logger.info(
        f"Found {len(existing_groups)} active groups for M3U account {account_id}"
    )

    stale_cutoff = scan_start_time - timezone.timedelta(days=account.stale_stream_days)
    logger.info(
        f"Removing streams not seen since {stale_cutoff} for M3U account {account_id}"
    )

    group_filtered_ids = list(
        Stream.objects.filter(m3u_account=account)
        .exclude(channel_group__in=existing_groups)
        .values_list("id", flat=True)
    )

    stale_ids = list(
        Stream.objects.filter(
            m3u_account=account, last_seen__lt=stale_cutoff
        ).values_list("id", flat=True)
    )

    deleted_count = len(group_filtered_ids)
    stale_count = len(stale_ids)

    stream_ids = list(dict.fromkeys(group_filtered_ids + stale_ids))
    total_deleted = _delete_streams_by_ids(stream_ids)

    logger.info(
        f"Cleanup for M3U account {account_id} complete: {total_deleted} streams removed "
        f"({deleted_count} matched the group filter, {stale_count} matched the stale cutoff)"
    )

    return total_deleted


@shared_task
def refresh_m3u_groups(account_id, use_cache=False, full_refresh=False, scan_start_time=None):
    """Refresh M3U groups for an account.

    Args:
        account_id: ID of the M3U account
        use_cache: Whether to use cached M3U file
        full_refresh: Whether this is part of a full refresh
        scan_start_time: Timestamp when the scan started (for consistent last_seen marking)
    """
    if not acquire_task_lock("refresh_m3u_account_groups", account_id):
        return f"Task already running for account_id={account_id}.", None

    lock_renewer = TaskLockRenewer("refresh_m3u_account_groups", account_id)
    lock_renewer.start()

    try:
        account = M3UAccount.objects.select_related("user_agent").get(id=account_id, is_active=True)
    except M3UAccount.DoesNotExist:
        lock_renewer.stop()
        release_task_lock("refresh_m3u_account_groups", account_id)
        return f"M3UAccount with ID={account_id} not found or inactive.", None

    extinf_data = []
    groups = {"Default Group": {}}

    if account.account_type == M3UAccount.Types.XC:
        logger.info(
            f"Processing XC account {account_id} with URL: {account.server_url}"
        )
        logger.debug(
            f"Username: {account.username}, Has password: {'Yes' if account.password else 'No'}"
        )

        if not account.server_url:
            error_msg = "Missing server URL for Xtream Codes account"
            logger.error(error_msg)
            _set_m3u_account_status(
                account_id,
                M3UAccount.Status.ERROR,
                error_msg,
                account_name=account.name,
                notify_error=True,
                ws_action="processing_groups",
                ws_error=error_msg,
            )
            lock_renewer.stop()
            release_task_lock("refresh_m3u_account_groups", account_id)
            return error_msg, None

        if not account.username or not account.password:
            error_msg = "Missing username or password for Xtream Codes account"
            logger.error(error_msg)
            _set_m3u_account_status(
                account_id,
                M3UAccount.Status.ERROR,
                error_msg,
                account_name=account.name,
                notify_error=True,
                ws_action="processing_groups",
                ws_error=error_msg,
            )
            lock_renewer.stop()
            release_task_lock("refresh_m3u_account_groups", account_id)
            return error_msg, None

        try:
            server_url = account.server_url.rstrip("/")
            if not (
                server_url.startswith("http://") or server_url.startswith("https://")
            ):
                server_url = f"http://{server_url}"

            try:
                logger.debug(f"Getting user agent for account {account.id}")
                user_agent_string = account.get_user_agent_string()
                logger.debug(f"Final user agent string: {user_agent_string}")
            except Exception as e:
                user_agent_string = (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
                )
                logger.warning(
                    f"Exception in user agent handling, using fallback: {str(e)}"
                )

            logger.info(
                f"Creating XCClient with URL: {account.server_url}, Username: {account.username}, User-Agent: {user_agent_string}"
            )

            try:
                with XCClient(
                    account.server_url, account.username, account.password, user_agent_string
                ) as xc_client:
                    logger.info(f"XCClient instance created successfully")

                    try:
                        logger.info(f"Queueing background profile refresh for account {account.name}")
                        refresh_account_profiles.delay(account.id)
                    except Exception as e:
                        logger.warning(f"Failed to queue profile refresh task: {str(e)}")

                    try:
                        logger.info(f"Getting live categories from XC server")
                        xc_categories = xc_client.get_live_categories()
                        logger.info(
                            f"Found {len(xc_categories)} categories: {xc_categories}"
                        )

                        if not isinstance(xc_categories, list):
                            error_msg = (
                                f"Unexpected response from XC server: {xc_categories}"
                            )
                            logger.error(error_msg)
                            _set_m3u_account_status(
                                account_id,
                                M3UAccount.Status.ERROR,
                                error_msg,
                                account_name=account.name,
                                notify_error=True,
                                ws_action="processing_groups",
                                ws_error=error_msg,
                            )
                            lock_renewer.stop()
                            release_task_lock("refresh_m3u_account_groups", account_id)
                            return error_msg, None

                        if len(xc_categories) == 0:
                            logger.warning("No categories found in XC server response")

                        for category in xc_categories:
                            cat_name = category.get("category_name", "Unknown Category")
                            cat_id = category.get("category_id", "0")
                            logger.info(f"Adding category: {cat_name} (ID: {cat_id})")
                            groups[cat_name] = {
                                "xc_id": cat_id,
                            }
                    except Exception as e:
                        error_str = str(e).lower()
                        is_auth_error = any(keyword in error_str for keyword in [
                            'auth', 'credential', 'login', 'unauthorized', 'forbidden',
                            '401', '403', '512', '513'
                        ])

                        if is_auth_error:
                            error_msg = f"Failed to authenticate with XC server: {str(e)}"
                        else:
                            error_msg = f"Failed to get categories from XC server: {str(e)}"

                        logger.error(error_msg)
                        _set_m3u_account_status(
                            account_id,
                            M3UAccount.Status.ERROR,
                            error_msg,
                            account_name=account.name,
                            notify_error=True,
                            ws_action="processing_groups",
                            ws_error=error_msg,
                        )
                        lock_renewer.stop()
                        release_task_lock("refresh_m3u_account_groups", account_id)
                        return error_msg, None

            except Exception as e:
                error_msg = f"Failed to create XC Client: {str(e)}"
                logger.error(error_msg)
                _set_m3u_account_status(
                    account_id,
                    M3UAccount.Status.ERROR,
                    error_msg,
                    account_name=account.name,
                    notify_error=True,
                    ws_action="processing_groups",
                    ws_error=error_msg,
                )
                lock_renewer.stop()
                release_task_lock("refresh_m3u_account_groups", account_id)
                return error_msg, None
        except Exception as e:
            error_msg = f"Unexpected error occurred in XC Client: {str(e)}"
            logger.error(error_msg)
            _set_m3u_account_status(
                account_id,
                M3UAccount.Status.ERROR,
                error_msg,
                account_name=account.name,
                notify_error=True,
                ws_action="processing_groups",
                ws_error=error_msg,
            )
            lock_renewer.stop()
            release_task_lock("refresh_m3u_account_groups", account_id)
            return error_msg, None
    else:
        source, success = fetch_m3u_lines(account, use_cache)
        if not success:
            lock_renewer.stop()
            release_task_lock("refresh_m3u_account_groups", account_id)
            return account.last_message or f"Failed to fetch M3U data for account_id={account_id}.", None

        valid_stream_count = 0

        if isinstance(source, str):
            logger.debug(f"Streaming M3U parse from {source}")
            with _open_m3u_text_source(source) as m3u_file:
                entry_iter = iter_m3u_entries(m3u_file)
                for entry in entry_iter:
                    valid_stream_count += 1
                    group_title_attr = get_case_insensitive_attr(entry["attributes"], "group-title", "")
                    if group_title_attr and group_title_attr not in groups:
                        logger.debug(f"Found new group for M3U account {account_id}: '{group_title_attr}'")
                        groups[group_title_attr] = {}
                    extinf_data.append(entry)

                    if valid_stream_count % 1000 == 0:
                        logger.debug(
                            f"Processed {valid_stream_count} valid streams so far for M3U account: {account_id}"
                        )
        else:
            logger.debug(f"Processing {len(source)} in-memory M3U lines (zip upload)")
            try:
                for entry in iter_m3u_entries(source):
                    valid_stream_count += 1
                    group_title_attr = get_case_insensitive_attr(entry["attributes"], "group-title", "")
                    if group_title_attr and group_title_attr not in groups:
                        logger.debug(f"Found new group for M3U account {account_id}: '{group_title_attr}'")
                        groups[group_title_attr] = {}
                    extinf_data.append(entry)

                    if valid_stream_count % 1000 == 0:
                        logger.debug(
                            f"Processed {valid_stream_count} valid streams so far for M3U account: {account_id}"
                        )
            finally:
                del source
                gc.collect()

        logger.info(f"M3U parsing complete - Valid streams: {valid_stream_count}")

        logger.info(
            f"Found {len(groups)} groups in M3U file: {', '.join(list(groups.keys())[:20])}"
            + ("..." if len(groups) > 20 else "")
        )

        cache_path = os.path.join(m3u_dir, f"{account_id}.json")
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "extinf_data": extinf_data,
                    "groups": groups,
                },
                f,
            )
            logger.debug(f"Cached parsed M3U data to {cache_path}")

    send_m3u_update(account_id, "processing_groups", 0)

    process_groups(account, groups, scan_start_time)

    lock_renewer.stop()
    release_task_lock("refresh_m3u_account_groups", account_id)

    if not full_refresh:
        M3UAccount.objects.filter(id=account_id).update(
            status=M3UAccount.Status.PENDING_SETUP,
            last_message="M3U groups loaded. Please select groups or refresh M3U to complete setup.",
        )
        send_m3u_update(
            account_id,
            "processing_groups",
            100,
            status="pending_setup",
            message="M3U groups loaded. Please select groups or refresh M3U to complete setup.",
        )

    return extinf_data, groups


def delete_m3u_refresh_task_by_id(account_id):
    """
    Delete the periodic task associated with an M3U account ID.
    Can be called directly or from the post_delete signal.
    Returns True if a task was found and deleted, False otherwise.
    """
    try:
        task = None
        task_name = f"m3u_account-refresh-{account_id}"

        try:
            from django_celery_beat.models import PeriodicTask, IntervalSchedule

            task = PeriodicTask.objects.get(name=task_name)
            logger.debug(f"Found task by name: {task.id} for M3UAccount {account_id}")
        except PeriodicTask.DoesNotExist:
            logger.warning(f"No PeriodicTask found with name {task_name}")
            return False

        if task:
            interval_id = None
            if hasattr(task, "interval") and task.interval:
                interval_id = task.interval.id

                tasks_with_same_interval = PeriodicTask.objects.filter(
                    interval_id=interval_id
                ).count()
                logger.debug(
                    f"Interval {interval_id} is used by {tasks_with_same_interval} tasks total"
                )

            task_id = task.id
            task.delete()
            logger.debug(f"Successfully deleted periodic task {task_id}")

            if interval_id and tasks_with_same_interval == 1:
                try:
                    interval = IntervalSchedule.objects.get(id=interval_id)
                    logger.debug(
                        f"Deleting interval schedule {interval_id} (not shared with other tasks)"
                    )
                    interval.delete()
                    logger.debug(f"Successfully deleted interval {interval_id}")
                except IntervalSchedule.DoesNotExist:
                    logger.warning(f"Interval {interval_id} no longer exists")
            elif interval_id:
                logger.debug(
                    f"Not deleting interval {interval_id} as it's shared with {tasks_with_same_interval-1} other tasks"
                )

            return True
        return False
    except Exception as e:
        logger.error(
            f"Error deleting periodic task for M3UAccount {account_id}: {str(e)}",
            exc_info=True,
        )
        return False


def _next_available_number(used_numbers, start, end=None):
    """
    Return the smallest integer >= start that is not present in `used_numbers`.

    When `end` is provided (inclusive upper bound for range-constrained groups),
    returns None if the search exceeds that bound instead of running
    indefinitely. The search is O(cluster size) per call against the set;
    maintaining the cursor monotonically across calls keeps the
    "next_available" numbering mode from becoming O(N^2) on large groups.
    """
    n = start
    while n in used_numbers:
        n += 1
        if end is not None and n > end:
            return None
    if end is not None and n > end:
        return None
    return n


def _pick_target_number(
    mode,
    stream,
    used_numbers,
    fixed_cursor,
    fallback_start,
    end_number=None,
):
    """
    Return the channel number a stream should claim under the group's numbering
    mode, or None if the range is exhausted. Shared by the renumber and create
    passes. Each mode reads only the fields its UI exposes:

    - provider: the provider number is authoritative and used as-is when free.
      Start (`channel_numbering_fallback`) and End bound only the fallback for
      streams with no provider number; `auto_sync_channel_start` does not apply.
    - next_available: lowest free number from 1; End does not apply (its UI has
      no range, so a stale End must not cap it).
    - fixed: sequential from the cursor, bounded by End.
    """
    if mode == "provider":
        chno = stream.stream_chno
        if chno is not None and chno not in used_numbers:
            return chno
        return _next_available_number(used_numbers, fallback_start, end=end_number)
    if mode == "next_available":
        return _next_available_number(used_numbers, 1)
    return _next_available_number(used_numbers, fixed_cursor, end=end_number)


def _range_exhausted_error(mode, start_number, end_number, fallback_start):
    """User-facing range text for RANGE_EXHAUSTED failures."""
    range_start = (
        int(fallback_start) if mode == "provider" else int(start_number)
    )
    return f"Channel number range {range_start}-{int(end_number)} is full"


def _classify_sync_failure(exc):
    """
    Map an exception raised during per-stream sync to a coarse typed
    reason used by the completion notification's grouped failure list.
    Keeps the bucket count small so the modal stays readable; the
    underlying exception text is preserved verbatim in ``error``.
    """
    from django.db import IntegrityError

    if isinstance(exc, IntegrityError):
        return "INTEGRITY_ERROR"
    return "OTHER"


def rollup_channel_catchup_fields(account_id):
    """Compat wrapper around ``rollup_catchup_for_account`` for existing callers."""
    from apps.channels.utils import rollup_catchup_for_account

    rollup_catchup_for_account(account_id)


@shared_task
def sync_auto_channels(account_id, scan_start_time=None):
    """
    Automatically create/update/delete channels to match streams in groups with auto_channel_sync enabled.
    Preserves existing channel UUIDs to maintain M3U link integrity.
    Called after M3U refresh completes successfully.
    """
    from apps.channels.models import (
        Channel,
        ChannelGroup,
        ChannelGroupM3UAccount,
        Stream,
        ChannelStream,
    )
    from apps.channels.tasks import validate_logo_url
    from apps.epg.models import EPGData
    from django.utils import timezone

    channel_name_max_len = Channel._meta.get_field("name").max_length
    rename_regex_timeout = 0.1

    try:
        account = M3UAccount.objects.select_related("user_agent").get(id=account_id)
        logger.info(f"Starting auto channel sync for M3U account {account.name}")

        if scan_start_time is not None:
            if isinstance(scan_start_time, str):
                scan_start_time = timezone.datetime.fromisoformat(scan_start_time)
        else:
            scan_start_time = timezone.now()

        auto_sync_groups = ChannelGroupM3UAccount.objects.filter(
            m3u_account=account, enabled=True, auto_channel_sync=True
        ).select_related("channel_group")

        channels_created = 0
        channels_updated = 0
        channels_deleted = 0
        channels_failed = 0
        failed_stream_details = []
        FAILURE_LOG_LIMIT = 1000
        rejected_logo_urls = set()
        rejected_logo = object()

        used_numbers = set(
            Channel.objects.exclude(
                auto_created=True,
                auto_created_by=account,
                hidden_from_output=False,
            ).values_list("channel_number", flat=True)
        )
        from apps.channels.models import ChannelOverride

        used_numbers.update(
            ChannelOverride.objects.filter(
                channel_number__isnull=False
            ).values_list("channel_number", flat=True)
        )
        used_numbers.discard(None)

        for group_relation in auto_sync_groups:
            channel_group = group_relation.channel_group
            start_number = group_relation.auto_sync_channel_start or 1.0
            end_number = group_relation.auto_sync_channel_end

            group_custom_props = {}
            force_dummy_epg = False
            override_group_id = None
            name_regex_pattern = None
            name_replace_pattern = None
            name_match_regex = None
            name_match_exclude_regex = None
            channel_profile_ids = None
            channel_sort_order = None
            channel_sort_reverse = False
            stream_profile_id = None
            custom_logo_id = None
            custom_epg_id = None
            channel_numbering_mode = "fixed"
            channel_numbering_fallback = 1
            group_custom_props = ensure_custom_properties_dict(
                group_relation.custom_properties
            )
            if group_custom_props:
                force_dummy_epg = group_custom_props.get("force_dummy_epg", False)
                override_group_id = group_custom_props.get("group_override")
                name_regex_pattern = group_custom_props.get("name_regex_pattern")
                name_replace_pattern = group_custom_props.get(
                    "name_replace_pattern"
                )
                name_match_regex = group_custom_props.get("name_match_regex")
                name_match_exclude_regex = group_custom_props.get(
                    "name_match_exclude_regex"
                )
                channel_profile_ids = group_custom_props.get("channel_profile_ids")
                custom_epg_id = group_custom_props.get("custom_epg_id")
                channel_sort_order = group_custom_props.get("channel_sort_order")
                channel_sort_reverse = group_custom_props.get(
                    "channel_sort_reverse", False
                )
                stream_profile_id = group_custom_props.get("stream_profile_id")
                custom_logo_id = group_custom_props.get("custom_logo_id")
                channel_numbering_mode = group_custom_props.get("channel_numbering_mode", "fixed")
                channel_numbering_fallback = group_custom_props.get("channel_numbering_fallback", 1)

            skip_profile_memberships = (
                group_custom_props.get("skip_channel_profile_memberships") is True
            )

            target_group = channel_group
            if override_group_id:
                try:
                    target_group = ChannelGroup.objects.get(id=override_group_id)
                    logger.info(
                        f"Using override group '{target_group.name}' instead of '{channel_group.name}' for auto-created channels"
                    )
                except ChannelGroup.DoesNotExist:
                    logger.warning(
                        f"Override group with ID {override_group_id} not found, using original group '{channel_group.name}'"
                    )

            logger.info(
                f"Processing auto sync for group: {channel_group.name} (mode: {channel_numbering_mode}, start: {start_number})"
            )

            current_streams = Stream.objects.filter(
                m3u_account=account,
                channel_group=channel_group,
                last_seen__gte=scan_start_time,
            )

            streams_is_list = False
            if name_match_regex:
                try:
                    match_re = regex.compile(name_match_regex, regex.IGNORECASE)
                    current_streams = [s for s in current_streams if match_re.search(s.name)]
                    streams_is_list = True
                except regex.error as e:
                    logger.warning(
                        f"Invalid name_match_regex '{name_match_regex}' for group '{channel_group.name}': {e}. Skipping name filter."
                    )

            if name_match_exclude_regex:
                try:
                    exclude_re = regex.compile(name_match_exclude_regex, regex.IGNORECASE)
                    current_streams = [s for s in current_streams if not exclude_re.search(s.name)]
                    streams_is_list = True
                except regex.error as e:
                    logger.warning(
                        f"Invalid name_match_exclude_regex '{name_match_exclude_regex}' for group '{channel_group.name}': {e}. Skipping exclude filter."
                    )

            if channel_sort_order and channel_sort_order != "":
                if channel_sort_order == "name":
                    if not streams_is_list:
                        current_streams = list(current_streams)
                        streams_is_list = True
                    current_streams.sort(
                        key=lambda stream: natural_sort_key(stream.name),
                        reverse=channel_sort_reverse,
                    )
                elif channel_sort_order == "tvg_id":
                    if streams_is_list:
                        current_streams.sort(
                            key=lambda s: (s.tvg_id or ""),
                            reverse=channel_sort_reverse,
                        )
                    else:
                        order_prefix = "-" if channel_sort_reverse else ""
                        current_streams = current_streams.order_by(f"{order_prefix}tvg_id")
                elif channel_sort_order == "updated_at":
                    if streams_is_list:
                        current_streams.sort(
                            key=lambda s: (s.updated_at or ""),
                            reverse=channel_sort_reverse,
                        )
                    else:
                        order_prefix = "-" if channel_sort_reverse else ""
                        current_streams = current_streams.order_by(
                            f"{order_prefix}updated_at"
                        )
                else:
                    logger.warning(
                        f"Unknown channel_sort_order '{channel_sort_order}' for group '{channel_group.name}'. Using provider order."
                    )
                    if streams_is_list:
                        current_streams.sort(
                            key=lambda s: s.id,
                            reverse=channel_sort_reverse,
                        )
                    else:
                        order_prefix = "-" if channel_sort_reverse else ""
                        current_streams = current_streams.order_by(f"{order_prefix}id")
            else:
                if streams_is_list:
                    current_streams.sort(
                        key=lambda s: s.id,
                        reverse=channel_sort_reverse,
                    )
                else:
                    order_prefix = "-" if channel_sort_reverse else ""
                    current_streams = current_streams.order_by(f"{order_prefix}id")

            existing_channel_map = {}
            existing_channels_by_id = {}
            existing_channel_streams = (
                ChannelStream.objects.filter(
                    channel__auto_created=True,
                    channel__auto_created_by=account,
                    stream__m3u_account=account,
                    stream__channel_group=channel_group,
                )
                .select_related("channel")
            )
            for cs in existing_channel_streams:
                if cs.stream_id and cs.channel_id:
                    canonical = existing_channels_by_id.setdefault(
                        cs.channel_id, cs.channel
                    )
                    existing_channel_map[cs.stream_id] = canonical

            processed_stream_ids = set()

            has_streams = (
                len(current_streams) > 0
                if streams_is_list
                else current_streams.exists()
            )

            from apps.channels.models import Logo
            from apps.epg.models import EPGSource

            custom_epg_source = None
            custom_dummy_epg_data = None
            if custom_epg_id:
                try:
                    custom_epg_source = EPGSource.objects.get(id=custom_epg_id)
                    if custom_epg_source.source_type == "dummy":
                        custom_dummy_epg_data = (
                            EPGData.objects.filter(
                                epg_source=custom_epg_source
                            ).first()
                        )
                        if not custom_dummy_epg_data:
                            logger.warning(
                                f"No EPGData found for dummy EPG source "
                                f"{custom_epg_source.name} (ID: {custom_epg_id})"
                            )
                except EPGSource.DoesNotExist:
                    logger.warning(
                        f"Custom EPG source with ID {custom_epg_id} not found "
                        f"for group '{channel_group.name}', falling back to "
                        f"auto-match"
                    )

            custom_logo = None
            if custom_logo_id:
                try:
                    custom_logo = Logo.objects.get(id=custom_logo_id)
                except Logo.DoesNotExist:
                    logger.warning(
                        f"Custom logo with ID {custom_logo_id} not found for "
                        f"group '{channel_group.name}', falling back to stream "
                        f"logos"
                    )

            logo_cache_by_url = {}
            epg_cache_by_tvg_id = {}
            valid_logo_urls = set()
            if has_streams:
                stream_iter = (
                    current_streams
                    if streams_is_list
                    else list(
                        current_streams.values("logo_url", "tvg_id", "name")
                    )
                )
                logo_context_by_url = {}
                for stream_data in stream_iter:
                    if isinstance(stream_data, dict):
                        logo_url = stream_data.get("logo_url")
                        stream_name = stream_data.get("name")
                    else:
                        logo_url = getattr(stream_data, "logo_url", None)
                        stream_name = getattr(stream_data, "name", None)
                    if logo_url:
                        logo_context_by_url.setdefault(
                            logo_url, f"stream '{stream_name or 'Unknown'}'"
                        )
                for logo_url, logo_context in logo_context_by_url.items():
                    if logo_url in rejected_logo_urls:
                        continue
                    validated_logo_url = validate_logo_url(
                        logo_url, context=logo_context
                    )
                    if validated_logo_url is None:
                        rejected_logo_urls.add(logo_url)
                    else:
                        valid_logo_urls.add(validated_logo_url)
                if valid_logo_urls:
                    logo_cache_by_url = {
                        lg.url: lg
                        for lg in Logo.objects.filter(url__in=valid_logo_urls)
                    }

                unique_tvg_ids = {
                    s.get("tvg_id") if isinstance(s, dict) else getattr(s, "tvg_id", None)
                    for s in stream_iter
                }
                unique_tvg_ids.discard(None)
                unique_tvg_ids.discard("")
                want_epg_cache = unique_tvg_ids and (
                    not force_dummy_epg or custom_epg_id
                )
                if want_epg_cache:
                    epg_q = EPGData.objects.filter(tvg_id__in=unique_tvg_ids)
                    if (
                        custom_epg_source is not None
                        and custom_epg_source.source_type != "dummy"
                    ):
                        epg_q = epg_q.filter(epg_source=custom_epg_source)
                    epg_cache_by_tvg_id = {d.tvg_id: d for d in epg_q}

            def _resolve_logo_for_stream(stream):
                """Return a Logo for stream.logo_url, creating it once if needed.

                Group warmup already validated unique provider URLs and filled
                rejected_logo_urls / valid_logo_urls / logo_cache_by_url. The
                common path is therefore set/cache lookup only. Validate again
                only for a URL that never appeared in the warmup set, so an
                oversized value still cannot reach the uniquely indexed
                Logo.url column.
                """
                url = getattr(stream, "logo_url", None)
                if not url:
                    return None
                if url in rejected_logo_urls:
                    return rejected_logo

                cached = logo_cache_by_url.get(url)
                if cached is not None:
                    return cached

                if url in valid_logo_urls:
                    created, _ = Logo.objects.get_or_create(
                        url=url,
                        defaults={
                            "name": stream.name or stream.tvg_id or "Unknown"
                        },
                    )
                    logo_cache_by_url[url] = created
                    return created

                validated_url = validate_logo_url(
                    url,
                    context=f"stream '{stream.name or 'Unknown'}'",
                )
                if validated_url is None:
                    rejected_logo_urls.add(url)
                    return rejected_logo

                created, _ = Logo.objects.get_or_create(
                    url=validated_url,
                    defaults={
                        "name": stream.name or stream.tvg_id or "Unknown"
                    },
                )
                logo_cache_by_url[validated_url] = created
                return created

            def _resolve_epg_for_stream(stream):
                """Return the EPGData row that should be assigned to this
                stream's channel. Encodes all four group-level EPG modes:

                  1. custom dummy source:           single shared EPGData
                  2. custom non-dummy source:       cache lookup, scoped to
                                                    that source
                  3. force_dummy_epg with no custom: None (clear EPG)
                  4. default auto-match:            cache lookup, any source

                The cache (epg_cache_by_tvg_id) is built once above with the
                correct scope so the per-stream lookup is a dict access.
                """
                if custom_epg_source is not None:
                    if custom_epg_source.source_type == "dummy":
                        return custom_dummy_epg_data
                    tvg_id = getattr(stream, "tvg_id", None)
                    if not tvg_id:
                        return None
                    return epg_cache_by_tvg_id.get(tvg_id)
                if force_dummy_epg:
                    return None
                tvg_id = getattr(stream, "tvg_id", None)
                if not tvg_id:
                    return None
                return epg_cache_by_tvg_id.get(tvg_id)

            if not has_streams:
                logger.debug(f"No streams found in group {channel_group.name}")
                channels_to_delete = [
                    ch
                    for ch in existing_channel_map.values()
                    if not ch.hidden_from_output
                ]
                if channels_to_delete:
                    deleted_count = _delete_channels_stopping_streams(channels_to_delete)
                    channels_deleted += deleted_count
                    logger.debug(
                        f"Deleted {deleted_count} auto channels (no streams remaining)"
                    )
                continue

            from apps.channels.models import ChannelProfile, ChannelProfileMembership

            profiles_to_assign = []
            if not skip_profile_memberships:
                if (
                    channel_profile_ids
                    and isinstance(channel_profile_ids, list)
                    and len(channel_profile_ids) > 0
                ):
                    try:
                        profile_ids = [int(pid) for pid in channel_profile_ids]
                    except Exception:
                        profile_ids = []
                    profiles_to_assign = list(
                        ChannelProfile.objects.filter(id__in=profile_ids)
                    )
                else:
                    profiles_to_assign = list(ChannelProfile.objects.all())

            from core.models import StreamProfile
            stream_profile_to_assign = None
            if stream_profile_id:
                try:
                    stream_profile_to_assign = StreamProfile.objects.get(id=int(stream_profile_id))
                    logger.info(
                        f"Will assign stream profile '{stream_profile_to_assign.name}' to auto-synced streams in group '{channel_group.name}'"
                    )
                except (StreamProfile.DoesNotExist, ValueError, TypeError):
                    logger.warning(
                        f"Stream profile with ID {stream_profile_id} not found for group '{channel_group.name}', streams will use default profile"
                    )
                    stream_profile_to_assign = None

            current_channel_number = start_number

            compact_mode = bool(group_custom_props.get("compact_numbering"))
            channels_to_renumber = []
            temp_channel_number = start_number

            for stream in current_streams if not compact_mode else []:
                if stream.id in existing_channel_map:
                    channel = existing_channel_map[stream.id]

                    target_number = _pick_target_number(
                        channel_numbering_mode,
                        stream,
                        used_numbers,
                        temp_channel_number,
                        channel_numbering_fallback,
                        end_number=end_number,
                    )

                    if target_number is None:
                        if channel.channel_number is not None:
                            used_numbers.add(channel.channel_number)
                        continue

                    used_numbers.add(target_number)

                    if channel.channel_number != target_number:
                        channel.channel_number = target_number
                        channels_to_renumber.append(channel)
                        logger.debug(
                            f"Will renumber channel '{channel.name}' to {target_number}"
                        )

                    if channel_numbering_mode == "fixed":
                        temp_channel_number += 1.0
                        if temp_channel_number % 1 != 0:
                            temp_channel_number = int(temp_channel_number) + 1.0

            if channels_to_renumber:
                Channel.objects.bulk_update(
                    channels_to_renumber, ["channel_number"], batch_size=500
                )
                logger.info(
                    f"Renumbered {len(channels_to_renumber)} channels to maintain sort order"
                )

            if end_number is not None and channel_numbering_mode == "fixed":
                overflow_delete_ids = []
                for stream_id, ch in list(existing_channel_map.items()):
                    if ch.hidden_from_output:
                        continue
                    num = ch.channel_number
                    if num is None:
                        continue
                    if num < start_number or num > end_number:
                        overflow_delete_ids.append(ch.id)
                        existing_channel_map.pop(stream_id, None)
                        used_numbers.discard(num)
                if overflow_delete_ids:
                    overflow_channels = list(
                        Channel.objects.filter(id__in=overflow_delete_ids)
                    )
                    removed_count = _delete_channels_stopping_streams(
                        overflow_channels
                    )
                    channels_deleted += removed_count
                    logger.info(
                        f"Deleted {removed_count} channels outside the "
                        f"range {int(start_number)}-{int(end_number)} for "
                        f"group '{channel_group.name}'"
                    )

            current_channel_number = start_number

            existing_dirty_channels = []
            existing_dirty_ids = set()
            existing_dirty_field_set = set()
            epg_dirty_channel_ids = set()

            new_channels_pending = []

            for stream in current_streams:
                processed_stream_ids.add(stream.id)
                try:
                    stream_custom_props = stream.custom_properties or {}
                    tvc_guide_stationid = stream_custom_props.get("tvc-guide-stationid")

                    original_name = stream.name
                    new_name = original_name
                    if name_regex_pattern is not None:
                        replace = (
                            name_replace_pattern
                            if name_replace_pattern is not None
                            else ""
                        )
                        try:
                            safe_replace_pattern = convert_js_numbered_backreferences(replace)
                            new_name = regex.sub(
                                name_regex_pattern,
                                safe_replace_pattern,
                                original_name,
                                timeout=rename_regex_timeout,
                            )
                        except (regex.error, TimeoutError) as e:
                            logger.warning(
                                f"Regex error for group '{channel_group.name}': {e}. Using original name."
                            )
                            new_name = original_name

                    new_name = new_name[:channel_name_max_len]

                    existing_channel = existing_channel_map.get(stream.id)

                    if existing_channel:
                        dirty_fields = []

                        if existing_channel.name != new_name:
                            existing_channel.name = new_name
                            dirty_fields.append("name")

                        if existing_channel.tvg_id != stream.tvg_id:
                            existing_channel.tvg_id = stream.tvg_id
                            dirty_fields.append("tvg_id")

                        if existing_channel.tvc_guide_stationid != tvc_guide_stationid:
                            existing_channel.tvc_guide_stationid = tvc_guide_stationid
                            dirty_fields.append("tvc_guide_stationid")

                        if existing_channel.channel_group_id != target_group.id:
                            existing_channel.channel_group = target_group
                            dirty_fields.append("channel_group")

                        current_logo = (
                            custom_logo
                            if custom_logo_id and custom_logo is not None
                            else _resolve_logo_for_stream(stream)
                        )
                        if current_logo is not rejected_logo:
                            current_logo_id = (
                                current_logo.id if current_logo else None
                            )
                            if existing_channel.logo_id != current_logo_id:
                                existing_channel.logo = current_logo
                                dirty_fields.append("logo")

                        current_epg_data = _resolve_epg_for_stream(stream)
                        current_epg_id = (
                            current_epg_data.id if current_epg_data else None
                        )
                        if existing_channel.epg_data_id != current_epg_id:
                            existing_channel.epg_data = current_epg_data
                            dirty_fields.append("epg_data")
                            if current_epg_id is not None:
                                epg_dirty_channel_ids.add(existing_channel.id)

                        if (
                            stream_profile_to_assign is not None
                            and existing_channel.stream_profile_id
                            != stream_profile_to_assign.id
                        ):
                            existing_channel.stream_profile = stream_profile_to_assign
                            dirty_fields.append("stream_profile")

                        if existing_channel.is_radio != stream.is_radio:
                            existing_channel.is_radio = stream.is_radio
                            dirty_fields.append("is_radio")

                        if dirty_fields:
                            if existing_channel.id not in existing_dirty_ids:
                                existing_dirty_channels.append(existing_channel)
                                existing_dirty_ids.add(existing_channel.id)
                                channels_updated += 1
                            existing_dirty_field_set.update(dirty_fields)

                    else:
                        target_number = _pick_target_number(
                            channel_numbering_mode,
                            stream,
                            used_numbers,
                            current_channel_number,
                            channel_numbering_fallback,
                            end_number=end_number,
                        )

                        if target_number is None:
                            channels_failed += 1
                            if len(failed_stream_details) < FAILURE_LOG_LIMIT:
                                failed_stream_details.append({
                                    "stream_name": stream.name,
                                    "stream_id": stream.id,
                                    "group": channel_group.name,
                                    "reason": "RANGE_EXHAUSTED",
                                    "error": _range_exhausted_error(
                                        channel_numbering_mode,
                                        start_number,
                                        end_number,
                                        channel_numbering_fallback,
                                    ),
                                })
                            processed_stream_ids.add(stream.id)
                            continue

                        used_numbers.add(target_number)

                        new_logo = (
                            custom_logo
                            if custom_logo_id and custom_logo is not None
                            else _resolve_logo_for_stream(stream)
                        )
                        if new_logo is rejected_logo:
                            new_logo = None
                        new_epg_data = _resolve_epg_for_stream(stream)

                        new_channels_pending.append(
                            (
                                Channel(
                                    channel_number=target_number,
                                    name=new_name,
                                    tvg_id=stream.tvg_id,
                                    tvc_guide_stationid=tvc_guide_stationid,
                                    channel_group=target_group,
                                    user_level=0,
                                    auto_created=True,
                                    auto_created_by=account,
                                    logo=new_logo,
                                    epg_data=new_epg_data,
                                    stream_profile=stream_profile_to_assign,
                                    is_radio=stream.is_radio,
                                ),
                                stream,
                            )
                        )

                    if channel_numbering_mode == "fixed":
                        current_channel_number += 1.0
                        if current_channel_number % 1 != 0:
                            current_channel_number = int(current_channel_number) + 1.0

                except Exception as e:
                    logger.error(
                        f"Error processing auto channel for stream {stream.name}: {str(e)}"
                    )
                    channels_failed += 1
                    if len(failed_stream_details) < FAILURE_LOG_LIMIT:
                        failed_stream_details.append({
                            "stream_name": stream.name,
                            "stream_id": stream.id,
                            "group": channel_group.name,
                            "reason": _classify_sync_failure(e),
                            "error": str(e),
                        })
                    continue

            if new_channels_pending:
                channel_objs = [pair[0] for pair in new_channels_pending]
                streams_for_new = [pair[1] for pair in new_channels_pending]
                Channel.objects.bulk_create(channel_objs, batch_size=500)

                ChannelStream.objects.bulk_create(
                    [
                        ChannelStream(
                            channel_id=channel_objs[i].id,
                            stream_id=streams_for_new[i].id,
                            order=0,
                        )
                        for i in range(len(channel_objs))
                    ],
                    batch_size=500,
                )

                if profiles_to_assign:
                    ChannelProfileMembership.objects.bulk_create(
                        [
                            ChannelProfileMembership(
                                channel_id=ch.id,
                                channel_profile_id=profile.id,
                                enabled=True,
                            )
                            for ch in channel_objs
                            for profile in profiles_to_assign
                        ],
                        ignore_conflicts=True,
                        batch_size=500,
                    )

                channels_created += len(channel_objs)

                from apps.epg.tasks import dispatch_program_refresh_for_epg_ids

                unique_epg_ids = {
                    ch.epg_data_id for ch in channel_objs if ch.epg_data_id
                }
                parse_dispatched = dispatch_program_refresh_for_epg_ids(unique_epg_ids)

                logger.debug(
                    f"Bulk created {len(channel_objs)} channels in group "
                    f"'{channel_group.name}'; dispatched "
                    f"{parse_dispatched} EPG refresh task(s) for "
                    f"{len(unique_epg_ids)} unique EPG id(s)"
                )

            if existing_dirty_channels:
                Channel.objects.bulk_update(
                    existing_dirty_channels,
                    fields=list(existing_dirty_field_set),
                    batch_size=500,
                )
                if epg_dirty_channel_ids:
                    from apps.epg.tasks import dispatch_program_refresh_for_epg_ids

                    unique_epg_ids = {
                        ch.epg_data_id
                        for ch in existing_dirty_channels
                        if ch.id in epg_dirty_channel_ids and ch.epg_data_id
                    }
                    dispatch_program_refresh_for_epg_ids(unique_epg_ids)
                logger.debug(
                    f"Bulk updated {len(existing_dirty_channels)} existing "
                    f"channels (fields: {sorted(existing_dirty_field_set)})"
                )

            if not skip_profile_memberships:
                existing_channel_ids = [
                    c.id for c in existing_channel_map.values()
                ]
                target_profile_ids = {p.id for p in profiles_to_assign}
                if existing_channel_ids:
                    membership_rows = list(
                        ChannelProfileMembership.objects.filter(
                            channel_id__in=existing_channel_ids
                        ).only("id", "channel_id", "channel_profile_id", "enabled")
                    )
                    memberships_by_channel = {}
                    for m in membership_rows:
                        memberships_by_channel.setdefault(m.channel_id, []).append(m)

                    rows_to_flip = []
                    rows_to_create = []
                    for ch_id in existing_channel_ids:
                        rows = memberships_by_channel.get(ch_id, [])
                        have_for_target = set()
                        for m in rows:
                            if m.channel_profile_id in target_profile_ids:
                                have_for_target.add(m.channel_profile_id)
                                if not m.enabled:
                                    m.enabled = True
                                    rows_to_flip.append(m)
                            else:
                                if m.enabled:
                                    m.enabled = False
                                    rows_to_flip.append(m)
                        missing = target_profile_ids - have_for_target
                        for pid in missing:
                            rows_to_create.append(
                                ChannelProfileMembership(
                                    channel_id=ch_id,
                                    channel_profile_id=pid,
                                    enabled=True,
                                )
                            )

                    if rows_to_flip:
                        ChannelProfileMembership.objects.bulk_update(
                            rows_to_flip, ["enabled"], batch_size=500
                        )
                    if rows_to_create:
                        ChannelProfileMembership.objects.bulk_create(
                            rows_to_create, ignore_conflicts=True, batch_size=500
                        )
                    if rows_to_flip or rows_to_create:
                        logger.debug(
                            f"Reconciled memberships for "
                            f"{len(existing_channel_ids)} channels "
                            f"({len(rows_to_flip)} flipped, "
                            f"{len(rows_to_create)} created)"
                        )

            channel_streams_in_group = {}
            for stream_id, channel in existing_channel_map.items():
                channel_streams_in_group.setdefault(channel.id, []).append(
                    (stream_id, channel)
                )
            channels_to_delete = []
            for ch_id, pairs in channel_streams_in_group.items():
                channel = pairs[0][1]
                if channel.hidden_from_output:
                    continue
                stream_ids = {sid for sid, _ in pairs}
                if not (stream_ids & processed_stream_ids):
                    channels_to_delete.append(channel)

            if channels_to_delete:
                deleted_count = _delete_channels_stopping_streams(channels_to_delete)
                channels_deleted += deleted_count
                logger.debug(
                    f"Deleted {deleted_count} auto channels for removed streams"
                )

            if compact_mode:
                from apps.channels.compact_numbering import repack_group

                pack_result = repack_group(group_relation)
                if pack_result["failed"]:
                    channels_failed += pack_result["failed"]
                    if (
                        len(failed_stream_details) < FAILURE_LOG_LIMIT
                    ):
                        failed_stream_details.append(
                            {
                                "stream_name": None,
                                "stream_id": None,
                                "group": channel_group.name,
                                "reason": "RANGE_EXHAUSTED",
                                "error": (
                                    f"Compact pack: {pack_result['failed']} "
                                    f"visible channel(s) could not fit in range "
                                    f"{int(start_number)}"
                                    + (
                                        f"-{int(end_number)}"
                                        if end_number
                                        else "+"
                                    )
                                ),
                            }
                        )
                logger.debug(
                    f"Compact pack for group '{channel_group.name}': "
                    f"{pack_result['assigned']} assigned, "
                    f"{pack_result['released']} released, "
                    f"{pack_result['failed']} failed"
                )

            del (
                current_streams,
                logo_cache_by_url,
                epg_cache_by_tvg_id,
                existing_channel_map,
                existing_channels_by_id,
                existing_channel_streams,
                processed_stream_ids,
            )

        cleanup_mode = ensure_custom_properties_dict(account.custom_properties).get(
            "orphan_channel_cleanup", "always"
        )
        if cleanup_mode != "never":
            orphaned_channels = Channel.objects.filter(
                auto_created=True,
                auto_created_by=account,
                hidden_from_output=False,
            ).exclude(
                id__in=ChannelStream.objects.filter(
                    stream__m3u_account=account,
                    stream__isnull=False,
                ).values_list("channel_id", flat=True)
            )
            if cleanup_mode == "preserve_customized":
                orphaned_channels = orphaned_channels.filter(override__isnull=True)

            orphan_list = list(orphaned_channels)
            deleted_channels = _delete_channels_stopping_streams(orphan_list)
            if deleted_channels:
                channels_deleted += deleted_channels
                logger.info(
                    f"Deleted {deleted_channels} orphaned auto channels with no valid streams (mode={cleanup_mode})"
                )

        logger.info(
            f"Auto channel sync complete for account {account.name}: "
            f"{channels_created} created, {channels_updated} updated, "
            f"{channels_deleted} deleted, {channels_failed} failed"
        )
        result = {
            "status": "ok",
            "channels_created": channels_created,
            "channels_updated": channels_updated,
            "channels_deleted": channels_deleted,
            "channels_failed": channels_failed,
            "failed_stream_details": failed_stream_details,
        }
        del failed_stream_details
        gc.collect()
        return result

    except Exception as e:
        logger.error(f"Error in auto channel sync for account {account_id}: {str(e)}")
        return {
            "status": "error",
            "error": str(e),
            "channels_created": 0,
            "channels_updated": 0,
            "channels_deleted": 0,
            "channels_failed": 0,
            "failed_stream_details": [],
        }


@shared_task
def refresh_account_profiles(account_id):
    """Refresh account information for all active profiles of an XC account.

    This task runs asynchronously in the background after account refresh completes.
    It includes rate limiting delays between profile authentications to prevent provider bans.
    """
    from django.conf import settings
    import time

    try:
        account = M3UAccount.objects.select_related("user_agent").get(id=account_id, is_active=True)

        if account.account_type != M3UAccount.Types.XC:
            logger.debug(f"Account {account_id} is not XC type, skipping profile refresh")
            return f"Account {account_id} is not an XtreamCodes account"

        from apps.m3u.models import M3UAccountProfile

        profiles = M3UAccountProfile.objects.filter(
            m3u_account=account,
            is_active=True
        ).select_related("m3u_account")

        if not profiles.exists():
            logger.info(f"No active profiles found for account {account.name}")
            return f"No active profiles for account {account_id}"

        try:
            user_agent_string = account.get_user_agent_string()
        except Exception as e:
            user_agent_string = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            logger.warning(f"Error getting user agent, using fallback: {str(e)}")
        logger.debug(f"Using user agent for profile refresh: {user_agent_string}")
        profile_delay = getattr(settings, 'XC_PROFILE_REFRESH_DELAY', 2.5)

        profiles_updated = 0
        profiles_failed = 0

        logger.info(f"Starting background refresh for {profiles.count()} profiles of account {account.name}")

        for idx, profile in enumerate(profiles):
            try:
                if idx > 0:
                    logger.info(f"Waiting {profile_delay}s before refreshing next profile to avoid rate limiting")
                    time.sleep(profile_delay)

                profile_url, profile_username, profile_password = get_transformed_credentials(account, profile)
                if not (profile_url and profile_username and profile_password):
                    profiles_failed += 1
                    continue

                with XCClient(
                    profile_url,
                    profile_username,
                    profile_password,
                    user_agent_string
                ) as profile_client:
                    if profile_client.authenticate():
                        profile_account_info = profile_client.get_account_info()
                        if not isinstance(profile_account_info, dict):
                            raise TypeError(
                                f"Unexpected account info type: {type(profile_account_info).__name__}"
                            )

                        profile.custom_properties = {
                            **ensure_custom_properties_dict(
                                profile.custom_properties
                            ),
                            **profile_account_info,
                        }
                        profile.save(update_fields=['custom_properties', 'exp_date'])

                        profiles_updated += 1
                        logger.info(f"Updated account information for profile '{profile.name}' ({profiles_updated}/{profiles.count()})")
                    else:
                        profiles_failed += 1
                        logger.warning(f"Failed to authenticate profile '{profile.name}' with transformed credentials")

            except Exception as profile_error:
                profiles_failed += 1
                logger.error(f"Failed to update account information for profile '{profile.name}': {str(profile_error)}")
                _release_task_db_connection()

        result_msg = f"Profile refresh complete for account {account.name}: {profiles_updated} updated, {profiles_failed} failed"
        logger.info(result_msg)
        return result_msg

    except M3UAccount.DoesNotExist:
        error_msg = f"Account {account_id} not found"
        logger.error(error_msg)
        return error_msg
    except Exception as e:
        error_msg = f"Error refreshing profiles for account {account_id}: {str(e)}"
        logger.error(error_msg)
        return error_msg
    finally:
        _release_task_db_connection()


@shared_task
def refresh_account_info(profile_id):
    """Refresh only the account information for a specific M3U profile."""
    if not acquire_task_lock("refresh_account_info", profile_id):
        return f"Account info refresh task already running for profile_id={profile_id}."

    try:
        from apps.m3u.models import M3UAccountProfile
        import re

        profile = M3UAccountProfile.objects.select_related(
            "m3u_account__user_agent"
        ).get(id=profile_id)
        account = profile.m3u_account

        if account.account_type != M3UAccount.Types.XC:
            release_task_lock("refresh_account_info", profile_id)
            return f"Profile {profile_id} belongs to account {account.id} which is not an XtreamCodes account."

        transformed_url, transformed_username, transformed_password = get_transformed_credentials(account, profile)
        if not (transformed_url and transformed_username and transformed_password):
            error_msg = (
                f"Credential transform failed for profile {profile.name} ({profile_id})"
            )
            release_task_lock("refresh_account_info", profile_id)
            return error_msg

        client = XCClient(
            transformed_url,
            transformed_username,
            transformed_password,
            account.get_user_agent_string(),
        )
        auth_result = client.authenticate()
        if not auth_result:
            error_msg = f"Authentication failed for profile {profile.name} ({profile_id})"
            logger.error(error_msg)

            send_websocket_update(
                "updates",
                "update",
                {
                    "type": "account_info_refresh_error",
                    "profile_id": profile_id,
                    "profile_name": profile.name,
                    "error": "Authentication failed with the provided credentials",
                    "message": f"Failed to authenticate profile '{profile.name}'. Please check the credentials."
                }
            )

            release_task_lock("refresh_account_info", profile_id)
            return error_msg

        account_info = client.get_account_info()

        profile.custom_properties = {
            **ensure_custom_properties_dict(profile.custom_properties),
            **account_info,
        }
        profile.save(update_fields=['custom_properties', 'exp_date'])

        send_websocket_update(
            "updates",
            "update",
            {
                "type": "account_info_refresh_success",
                "profile_id": profile_id,
                "profile_name": profile.name,
                "message": f"Account information successfully refreshed for profile '{profile.name}'"
            }
        )

        release_task_lock("refresh_account_info", profile_id)
        return f"Account info refresh completed for profile {profile_id} ({profile.name})."

    except M3UAccountProfile.DoesNotExist:
        error_msg = f"Profile {profile_id} not found"
        logger.error(error_msg)

        send_websocket_update(
            "updates",
            "update",
            {
                "type": "account_refresh_error",
                "profile_id": profile_id,
                "error": "Profile not found",
                "message": f"Profile {profile_id} not found"
            }
        )

        release_task_lock("refresh_account_info", profile_id)
        return error_msg
    except Exception as e:
        error_msg = f"Error refreshing account info for profile {profile_id}: {str(e)}"
        logger.error(error_msg)

        send_websocket_update(
            "updates",
            "update",
            {
                "type": "account_refresh_error",
                "profile_id": profile_id,
                "error": str(e),
                "message": f"Failed to refresh account info: {str(e)}"
            }
        )

        release_task_lock("refresh_account_info", profile_id)
        return error_msg
@plugin_callable_task
@shared_task(time_limit=3600, soft_time_limit=3500)
def refresh_single_m3u_account(account_id):
    """Splits M3U processing into chunks and dispatches them as parallel tasks."""
    if not acquire_task_lock("refresh_single_m3u_account", account_id):
        return f"Task already running for account_id={account_id}."

    lock_renewer = TaskLockRenewer("refresh_single_m3u_account", account_id)
    lock_renewer.start()

    _release_task_db_connection()

    try:
        return _refresh_single_m3u_account_impl(account_id)
    except Exception as e:
        logger.error(
            f"refresh_single_m3u_account failed for account {account_id}: {e}",
            exc_info=True,
        )
        account_name = None
        try:
            account_name = (
                M3UAccount.objects.filter(id=account_id)
                .values_list("name", flat=True)
                .first()
            )
        except Exception:
            pass
        _set_m3u_account_status(
            account_id,
            M3UAccount.Status.ERROR,
            f"Error processing M3U: {str(e)[:500]}",
            account_name=account_name,
            notify_error=True,
            ws_error=str(e)[:500],
        )
    finally:
        _ensure_m3u_refresh_terminal_status(account_id)
        _release_task_db_connection()
        lock_renewer.stop()
        release_task_lock("refresh_single_m3u_account", account_id)


def _refresh_single_m3u_account_impl(account_id):
    """Implementation of M3U account refresh with guaranteed memory cleanup."""
    refresh_start_timestamp = timezone.now()
    start_time = time.time()
    streams_created = 0
    streams_updated = 0
    streams_unchanged = 0
    streams_stale = 0
    streams_deleted = 0

    try:
        account = _get_active_m3u_account(account_id)
        if not account.is_active:
            logger.debug(f"Account {account_id} is not active, skipping.")
            return

        _set_m3u_account_status(
            account_id,
            M3UAccount.Status.FETCHING,
            "Refresh in progress...",
            account_name=account.name,
        )
        account = _get_active_m3u_account(account_id)

        compiled_stream_filters = _compile_m3u_stream_filters(
            account.filters.order_by("order")
        )
        if compiled_stream_filters:
            logger.debug(
                "Account %s has %s stream filter(s) for this refresh",
                account_id,
                len(compiled_stream_filters),
            )

        vod_enabled = ensure_custom_properties_dict(account.custom_properties).get(
            'enable_vod', False
        )

    except M3UAccount.DoesNotExist:
        logger.warning(
            f"M3U account with ID {account_id} not found, but task was triggered. Cleaning up orphaned task."
        )

        if delete_m3u_refresh_task_by_id(account_id):
            logger.info(
                f"Successfully cleaned up orphaned task for M3U account {account_id}"
            )
        else:
            logger.debug(f"No orphaned task found for M3U account {account_id}")

        return f"M3UAccount with ID={account_id} not found or inactive, task cleaned up"

    extinf_data = []
    groups = None

    cache_path = os.path.join(m3u_dir, f"{account_id}.json")
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r") as file:
                data = json.load(file)

            extinf_data = data["extinf_data"]
            groups = data["groups"]
            del data
        except json.JSONDecodeError as e:
            logger.error(
                f"Error parsing cached M3U data for account {account_id}: {str(e)}"
            )

            backup_path = f"{cache_path}.corrupted"
            try:
                os.rename(cache_path, backup_path)
                logger.info(f"Renamed corrupted cache file to {backup_path}")
            except OSError as rename_err:
                logger.warning(
                    f"Failed to rename corrupted cache file: {str(rename_err)}"
                )

            extinf_data = []
            groups = None
        except Exception as e:
            logger.error(f"Unexpected error reading cached M3U data: {str(e)}")
            extinf_data = []
            groups = None

    if not extinf_data:
        try:
            logger.info(f"Calling refresh_m3u_groups for account {account_id}")
            result = refresh_m3u_groups(account_id, full_refresh=True, scan_start_time=refresh_start_timestamp)
            logger.trace(f"refresh_m3u_groups result: {result}")

            if not result or result[1] is None:
                logger.error(
                    f"Failed to refresh M3U groups for account {account_id}: {result}"
                )
                real_error = (
                    result[0]
                    if (result and isinstance(result[0], str) and result[0])
                    else None
                )
                current_status = (
                    M3UAccount.objects.filter(id=account_id)
                    .values_list("status", flat=True)
                    .first()
                )
                if current_status != M3UAccount.Status.ERROR:
                    error_msg = (
                        real_error
                        or "Failed to refresh M3U groups - download failed or other error"
                    )
                    _set_m3u_account_status(
                        account_id,
                        M3UAccount.Status.ERROR,
                        error_msg,
                        account_name=account.name,
                        notify_error=True,
                        ws_error=error_msg,
                    )
                return "Failed to update m3u account - download failed or other error"

            extinf_data, groups = result

            try:
                account = M3UAccount.objects.select_related("user_agent").get(id=account_id)
                is_xc_account = account.account_type == M3UAccount.Types.XC
            except M3UAccount.DoesNotExist:
                is_xc_account = False

            if not extinf_data and not is_xc_account:
                logger.error(f"No streams found for non-XC account {account_id}")
                error_msg = "No streams found in M3U source"
                _set_m3u_account_status(
                    account_id,
                    M3UAccount.Status.ERROR,
                    error_msg,
                    account_name=account.name,
                    notify_error=True,
                    ws_error=error_msg,
                )
                return "Failed to update m3u account, no streams found"
        except Exception as e:
            logger.error(f"Exception in refresh_m3u_groups: {str(e)}", exc_info=True)
            error_msg = f"Error refreshing M3U groups: {str(e)[:500]}"
            _set_m3u_account_status(
                account_id,
                M3UAccount.Status.ERROR,
                error_msg,
                account_name=account.name,
                notify_error=True,
                ws_error=error_msg,
            )
            return "Failed to update m3u account"

    try:
        is_xc_account = account.account_type == M3UAccount.Types.XC
    except Exception:
        is_xc_account = False

    if (not groups) or (not is_xc_account and not extinf_data):
        logger.error(f"No data to process for account {account_id}")
        error_msg = "No data available for processing"
        current_status = (
            M3UAccount.objects.filter(id=account_id)
            .values_list("status", flat=True)
            .first()
        )
        if current_status != M3UAccount.Status.ERROR:
            _set_m3u_account_status(
                account_id,
                M3UAccount.Status.ERROR,
                error_msg,
                account_name=account.name,
                notify_error=True,
                ws_error=error_msg,
            )
        return "Failed to update m3u account, no data available"

    hash_keys = account.get_effective_hash_keys()

    existing_groups = {
        group.name: group.id
        for group in ChannelGroup.objects.filter(
            m3u_accounts__m3u_account=account,
            m3u_accounts__enabled=True,
        )
    }

    try:
        account.status = M3UAccount.Status.PARSING
        account.save(update_fields=["status"])

        from django.db import transaction
        transaction.commit()

        streams_created = 0
        streams_updated = 0
        streams_unchanged = 0
        failed_batch_count = 0

        if account.account_type == M3UAccount.Types.STADNARD:
            logger.debug(
                f"Processing Standard account ({account_id}) with groups: {existing_groups}"
            )
            batches = [
                extinf_data[i : i + BATCH_SIZE]
                for i in range(0, len(extinf_data), BATCH_SIZE)
            ]

            logger.info(f"Processing {len(extinf_data)} streams in {len(batches)} thread batches")

            max_workers = min(2, len(batches))
            logger.debug(f"Using {max_workers} threads for processing")

            streams_created, streams_updated, streams_unchanged, failed_batch_count = (
                _process_stream_batches_with_retry(
                    account_id,
                    batches,
                    existing_groups,
                    hash_keys,
                    compiled_stream_filters,
                    max_workers=max_workers,
                    start_time=start_time,
                )
            )

            logger.info(f"Thread-based processing completed for account {account_id}")

            del extinf_data, batches
            gc.collect()
        else:
            logger.debug(f"Processing XC account with groups: {existing_groups}")

            channel_group_relationships = ChannelGroupM3UAccount.objects.filter(
                m3u_account=account, enabled=True
            ).select_related("channel_group")

            filtered_groups = {}
            for rel in channel_group_relationships:
                group_name = rel.channel_group.name
                group_id = rel.channel_group.id

                custom_props = ensure_custom_properties_dict(rel.custom_properties)
                if "xc_id" in custom_props:
                    filtered_groups[group_name] = {
                        "xc_id": custom_props["xc_id"],
                        "channel_group_id": group_id,
                    }
                    logger.debug(
                        f"Added group {group_name} with xc_id {custom_props['xc_id']}"
                    )
                else:
                    logger.warning(
                        f"No xc_id found in custom properties for group {group_name}"
                    )

            logger.info(
                f"Filtered {len(filtered_groups)} groups for processing: {filtered_groups}"
            )

            logger.info("Fetching all XC streams from provider and filtering by enabled categories...")
            all_xc_streams = collect_xc_streams(account_id, filtered_groups)

            del channel_group_relationships, filtered_groups

            if not all_xc_streams:
                logger.error(
                    f"No streams collected from XC provider for account "
                    f"{account_id}; aborting refresh to preserve the existing "
                    f"channel lineup."
                )
                error_msg = "No streams returned from Xtream Codes provider"
                _set_m3u_account_status(
                    account_id,
                    M3UAccount.Status.ERROR,
                    error_msg,
                    account_name=account.name,
                    notify_error=True,
                    ws_error=error_msg,
                )
                return "Failed to update m3u account, no streams returned from provider"
            else:
                batches = [
                    all_xc_streams[i : i + BATCH_SIZE]
                    for i in range(0, len(all_xc_streams), BATCH_SIZE)
                ]

                logger.info(f"Processing {len(all_xc_streams)} XC streams in {len(batches)} batches")

                del all_xc_streams

                max_workers = min(4, len(batches))
                logger.debug(f"Using {max_workers} threads for XC stream processing")

                streams_created, streams_updated, streams_unchanged, failed_batch_count = (
                    _process_stream_batches_with_retry(
                        account_id,
                        batches,
                        existing_groups,
                        hash_keys,
                        compiled_stream_filters,
                        max_workers=max_workers,
                        start_time=start_time,
                        error_label="XC thread batch",
                        progress_label="XC thread batch",
                    )
                )

                logger.info(f"XC thread-based processing completed for account {account_id}")

                del batches
                gc.collect()

        if failed_batch_count:
            logger.error(
                f"{failed_batch_count} batch(es) failed for account {account_id}; "
                f"skipping stale marking and cleanup for this incomplete refresh."
            )
            error_msg = (
                f"Refresh incomplete: {failed_batch_count} batch(es) failed to process."
            )
            _set_m3u_account_status(
                account_id,
                M3UAccount.Status.ERROR,
                error_msg,
                account_name=account.name,
                notify_error=True,
                ws_error=error_msg,
            )
            try:
                rollup_channel_catchup_fields(account_id)
            except Exception as e:
                logger.error(f"Error rolling up catch-up fields for account {account_id}: {str(e)}")
            from apps.output.streaming_chunk_cache import (
                invalidate_output_caches_after_m3u_refresh,
            )
            invalidate_output_caches_after_m3u_refresh()
            return "Failed to update m3u account, one or more batches failed to process"

        logger.info(
            f"All thread processing completed, ensuring DB transactions are committed before cleanup"
        )
        Stream.objects.filter(
            id=-1
        ).exists()

        streams_stale = Stream.objects.filter(
            m3u_account=account,
            last_seen__lt=refresh_start_timestamp
        ).update(is_stale=True)
        logger.info(f"Marked {streams_stale} streams as stale for account {account_id}")

        stale_group_count = ChannelGroupM3UAccount.objects.filter(
            m3u_account=account,
            last_seen__lt=refresh_start_timestamp
        ).update(is_stale=True)
        logger.info(f"Marked {stale_group_count} group relationships as stale for account {account_id}")

        streams_deleted = cleanup_streams(account_id, refresh_start_timestamp)

        cleanup_stale_group_relationships(account, refresh_start_timestamp)

        auto_sync_message = ""
        auto_sync_result = {}
        try:
            auto_sync_result = sync_auto_channels(
                account_id, scan_start_time=str(refresh_start_timestamp)
            ) or {}
            logger.info(
                f"Auto channel sync result for account {account_id}: {auto_sync_result}"
            )
            if auto_sync_result.get("status") == "ok":
                created = auto_sync_result.get("channels_created", 0)
                updated = auto_sync_result.get("channels_updated", 0)
                deleted = auto_sync_result.get("channels_deleted", 0)
                failed = auto_sync_result.get("channels_failed", 0)
                if created or updated or deleted or failed:
                    parts = []
                    if created:
                        parts.append(f"{created} channel(s) created")
                    if updated:
                        parts.append(f"{updated} updated")
                    if deleted:
                        parts.append(f"{deleted} deleted")
                    if failed:
                        parts.append(f"{failed} failed")
                    auto_sync_message = f" Auto-sync: {', '.join(parts)}."
            elif auto_sync_result.get("status") == "error":
                auto_sync_message = (
                    f" Auto-sync error: {auto_sync_result.get('error', 'unknown')}."
                )
        except Exception as e:
            logger.error(
                f"Error running auto channel sync for account {account_id}: {str(e)}"
            )

        try:
            rollup_channel_catchup_fields(account_id)
            logger.debug(f"Catch-up field rollup complete for account {account_id}")
        except Exception as e:
            logger.error(f"Error rolling up catch-up fields for account {account_id}: {str(e)}")

        elapsed_time = time.time() - start_time

        streams_processed = streams_created + streams_updated + streams_unchanged

        account.status = M3UAccount.Status.SUCCESS
        account.last_message = (
            f"Processing completed in {elapsed_time:.1f} seconds. "
            f"Streams: {streams_created} created, {streams_updated} updated, "
            f"{streams_stale} marked stale, {streams_deleted} removed. "
            f"Total processed: {streams_processed}.{auto_sync_message}"
        )
        account.updated_at = timezone.now()
        account.save(update_fields=["status", "last_message", "updated_at"])

        from apps.output.streaming_chunk_cache import (
            invalidate_output_caches_after_m3u_refresh,
        )
        invalidate_output_caches_after_m3u_refresh()

        log_system_event(
            event_type='m3u_refresh',
            account_name=account.name,
            elapsed_time=round(elapsed_time, 2),
            streams_created=streams_created,
            streams_updated=streams_updated,
            streams_stale=streams_stale,
            streams_deleted=streams_deleted,
            total_processed=streams_processed,
        )

        send_m3u_update(
            account_id,
            "parsing",
            100,
            status="success",
            elapsed_time=elapsed_time,
            time_remaining=0,
            streams_processed=streams_processed,
            streams_created=streams_created,
            streams_updated=streams_updated,
            streams_stale=streams_stale,
            streams_deleted=streams_deleted,
            channels_created=auto_sync_result.get("channels_created", 0),
            channels_updated=auto_sync_result.get("channels_updated", 0),
            channels_deleted=auto_sync_result.get("channels_deleted", 0),
            channels_failed=auto_sync_result.get("channels_failed", 0),
            failed_stream_details=auto_sync_result.get("failed_stream_details", []),
            message=account.last_message,
        )

        del auto_sync_result
        gc.collect()

        if vod_enabled and account.account_type == M3UAccount.Types.XC:
            logger.info(f"VOD is enabled for account {account_id}, triggering VOD refresh")
            try:
                from apps.vod.tasks import refresh_vod_content
                refresh_vod_content.delay(account_id)
                logger.info(f"VOD refresh task queued for account {account_id}")
            except Exception as e:
                logger.error(f"Failed to queue VOD refresh for account {account_id}: {str(e)}")

    except Exception as e:
        logger.error(f"Error processing M3U for account {account_id}: {str(e)}")
        raise
    finally:
        if 'existing_groups' in locals():
            del existing_groups
        if 'extinf_data' in locals():
            del extinf_data
        if 'groups' in locals():
            del groups
        if 'batches' in locals():
            del batches
        if 'all_xc_streams' in locals():
            del all_xc_streams
        if 'data' in locals():
            del data
        if 'filtered_groups' in locals():
            del filtered_groups
        if 'channel_group_relationships' in locals():
            del channel_group_relationships
        if 'compiled_stream_filters' in locals():
            del compiled_stream_filters

        gc.collect()

        cache_path = os.path.join(m3u_dir, f"{account_id}.json")
        try:
            os.remove(cache_path)
        except OSError:
            pass

    return f"Dispatched jobs complete."


def send_m3u_update(account_id, action, progress, **kwargs):
    data = {
        "progress": progress,
        "type": "m3u_refresh",
        "account": account_id,
        "action": action,
    }

    if "status" not in kwargs or "message" not in kwargs:
        try:
            account = M3UAccount.objects.only("status", "last_message").get(id=account_id)
            if "status" not in kwargs:
                data["status"] = account.status
            if "message" not in kwargs and account.last_message:
                data["message"] = account.last_message
        except Exception:
            pass

    data.update(kwargs)
    send_websocket_update("updates", "update", data, collect_garbage=False)

    data = None


def evaluate_profile_expiration_notification(profile):
    """
    Evaluate a single M3UAccountProfile's expiration date and create, update,
    or delete the corresponding SystemNotification accordingly.

    Returns the notification key that should remain active (warning or expired),
    or None if the profile is not expiring soon and any stale notifications were removed.
    This return value is used by the bulk task to track active keys for stale cleanup.
    """
    from core.models import SystemNotification
    from core.utils import send_websocket_notification, send_notification_dismissed

    exp = profile.exp_date
    if not exp:
        return None

    now = timezone.now()
    warning_threshold = now + timezone.timedelta(days=7)
    warning_key = f"xc-exp-warning-{profile.id}"
    expired_key = f"xc-exp-expired-{profile.id}"

    if exp <= now:
        deleted_warning = list(
            SystemNotification.objects.filter(notification_key=warning_key)
            .values_list("notification_key", flat=True)
        )
        SystemNotification.objects.filter(notification_key=warning_key).delete()
        for key in deleted_warning:
            send_notification_dismissed(key)

        notification, created = SystemNotification.objects.update_or_create(
            notification_key=expired_key,
            defaults={
                "notification_type": SystemNotification.NotificationType.WARNING,
                "priority": SystemNotification.Priority.HIGH,
                "title": f"Account Expired: {profile.name}",
                "message": (
                    f'Profile "{profile.name}" on M3U account '
                    f'"{profile.m3u_account.name}" has expired '
                    f"(expired {exp.strftime('%Y-%m-%d %H:%M UTC')})."
                ),
                "action_data": {
                    "profile_id": profile.id,
                    "account_id": profile.m3u_account.id,
                    "account_name": profile.m3u_account.name,
                    "profile_name": profile.name,
                    "exp_date": exp.isoformat(),
                },
                "is_active": True,
                "admin_only": True,
            },
        )
        send_websocket_notification(notification)
        return expired_key

    elif exp <= warning_threshold:
        deleted_expired = list(
            SystemNotification.objects.filter(notification_key=expired_key)
            .values_list("notification_key", flat=True)
        )
        SystemNotification.objects.filter(notification_key=expired_key).delete()
        for key in deleted_expired:
            send_notification_dismissed(key)

        days_left = (exp - now).days
        if days_left == 0:
            expires_in_str = "today"
        elif days_left == 1:
            expires_in_str = "in 1 day"
        else:
            expires_in_str = f"in {days_left} days"

        notification, created = SystemNotification.objects.update_or_create(
            notification_key=warning_key,
            defaults={
                "notification_type": SystemNotification.NotificationType.WARNING,
                "priority": SystemNotification.Priority.NORMAL,
                "title": f"Account Expiring: {profile.name}",
                "message": (
                    f'Profile "{profile.name}" on M3U account '
                    f'"{profile.m3u_account.name}" expires {expires_in_str} '
                    f"(expires {exp.strftime('%Y-%m-%d %H:%M UTC')})."
                ),
                "action_data": {
                    "profile_id": profile.id,
                    "account_id": profile.m3u_account.id,
                    "account_name": profile.m3u_account.name,
                    "profile_name": profile.name,
                    "exp_date": exp.isoformat(),
                },
                "is_active": True,
                "admin_only": True,
            },
        )
        send_websocket_notification(notification)
        return warning_key

    else:
        deleted_keys = list(
            SystemNotification.objects.filter(
                notification_key__in=[warning_key, expired_key]
            ).values_list("notification_key", flat=True)
        )
        SystemNotification.objects.filter(
            notification_key__in=[warning_key, expired_key]
        ).delete()
        for key in deleted_keys:
            send_notification_dismissed(key)
        return None


@shared_task
def check_account_expirations():
    """
    Daily task: check all account profiles for upcoming expirations.
    Creates/updates SystemNotifications for profiles expiring within 7 days.
    Uses separate notification keys for warning vs expired so users can
    dismiss the 7-day warning and still receive the expired notification.
    """
    from apps.m3u.models import M3UAccountProfile
    from core.models import SystemNotification
    from core.utils import send_notification_dismissed

    expiring_profiles = (
        M3UAccountProfile.objects.filter(
            m3u_account__is_active=True,
            is_active=True,
            exp_date__isnull=False,
        )
        .select_related("m3u_account")
    )

    active_notification_keys = set()

    for profile in expiring_profiles:
        active_key = evaluate_profile_expiration_notification(profile)
        if active_key:
            active_notification_keys.add(active_key)

    stale = SystemNotification.objects.filter(
        is_active=True,
    ).filter(
        models.Q(notification_key__startswith="xc-exp-warning-") |
        models.Q(notification_key__startswith="xc-exp-expired-")
    ).exclude(notification_key__in=active_notification_keys)
    stale_keys = list(stale.values_list("notification_key", flat=True))
    stale.delete()
    for key in stale_keys:
        send_notification_dismissed(key)

    logger.info(
        f"Account expiration check complete: {len(active_notification_keys)} active notifications"
    )
