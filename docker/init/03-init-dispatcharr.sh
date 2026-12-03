#!/bin/bash

if [ -d /data/logo_cache ] && [ ! -e /data/cache/logos ]; then
    mkdir -p /data/cache
    if mv /data/logo_cache /data/cache/logos; then
        echo "Moved nginx logo cache from /data/logo_cache to /data/cache/logos"
    else
        echo "⚠️  Warning: could not move /data/logo_cache to /data/cache/logos"
    fi
fi

DATA_DIRS=(
    "/data/backups"
    "/data/logos"
    "/data/cache"
    "/data/cache/logos"
    "/data/cache/sd_posters"
    "/data/recordings"
    "/data/uploads/m3us"
    "/data/uploads/epgs"
    "/data/m3us"
    "/data/epgs"
    "/data/plugins"
    "/data/models"
    "/data/scripts"
    "/data/logs"
)

APP_DIRS=(
    "/app/media"
    "/app/static"
)

for dir in "${APP_DIRS[@]}"; do
    mkdir -p "$dir"
done

_failed_mkdir=()
_failed_chown=()
for dir in "${DATA_DIRS[@]}"; do
    _mkdir_err=$(mkdir -p "$dir" 2>&1) || _failed_mkdir+=("$dir ($_mkdir_err)")
done

if [ "$(id -u)" = "0" ] && [ -d "/app" ]; then
    if [ "$(stat -c '%u:%g' /app)" != "$PUID:$PGID" ]; then
        echo "Fixing ownership for /app (non-recursive)"
        chown "$PUID:$PGID" /app
    fi
fi
if ! [[ "$DISPATCHARR_PORT" =~ ^[0-9]+$ ]]; then
    echo "⚠️  Warning: DISPATCHARR_PORT is not a valid integer, using default port 9191"
    DISPATCHARR_PORT=9191
fi
sed -i "s/NGINX_PORT/${DISPATCHARR_PORT}/g" /etc/nginx/sites-enabled/default

if ip -6 addr show | grep -q "inet6"; then
    echo "✅ IPv6 is available, enabling IPv6 in nginx"
else
    echo "⚠️  IPv6 not available, disabling IPv6 in nginx"
    sed -i '/listen \[::\]:/d' /etc/nginx/sites-enabled/default
fi

if [ "$(id -u)" = "0" ]; then
    for dir in "${DATA_DIRS[@]}"; do
        if [ -d "$dir" ] && [ "$(stat -c '%u:%g' "$dir" 2>/dev/null)" != "$PUID:$PGID" ]; then
            _chown_err=$(chown "$PUID:$PGID" "$dir" 2>&1) || {
                _current_owner=$(stat -c '%u:%g' "$dir" 2>/dev/null || echo "unknown")
                _failed_chown+=("$dir (current: $_current_owner, error: $_chown_err)")
            }
        fi
    done

    for dir in "${APP_DIRS[@]}"; do
        if [ -d "$dir" ] && [ "$(stat -c '%u:%g' "$dir")" != "$PUID:$PGID" ]; then
            echo "Fixing ownership for $dir (recursive)"
            chown -R "$PUID:$PGID" "$dir"
        fi
    done


    if [ -d "/data" ] && [ "$(stat -c '%u:%g' /data 2>/dev/null)" != "$PUID:$PGID" ]; then
        _chown_err=$(chown "$PUID:$PGID" /data 2>&1) || {
            _current_owner=$(stat -c '%u:%g' /data 2>/dev/null || echo "unknown")
            _failed_chown+=("/data (current: $_current_owner, error: $_chown_err)")
        }
    fi

    chmod +x /data 2>/dev/null || true
fi

if [ ${#_failed_mkdir[@]} -gt 0 ] || [ ${#_failed_chown[@]} -gt 0 ]; then
    echo ""
    echo "================================================================"
    echo "WARNING: Some data directories could not be created or updated."
    echo "  This typically occurs with NFS, SMB/CIFS, or other external"
    echo "  mounts that restrict ownership changes."
    echo ""
    if [ ${#_failed_mkdir[@]} -gt 0 ]; then
        echo "  Could not create:"
        for entry in "${_failed_mkdir[@]}"; do
            echo "    - $entry"
        done
        echo ""
    fi
    if [ ${#_failed_chown[@]} -gt 0 ]; then
        echo "  Could not set ownership to $PUID:$PGID:"
        for entry in "${_failed_chown[@]}"; do
            echo "    - $entry"
        done
        echo ""
    fi
    echo "  To fix, either:"
    echo "    1. Set PUID/PGID to match your mount's owner"
    echo "    2. Fix ownership on the host/NAS:"
    echo "       sudo chown $PUID:$PGID <path>"
    echo "    3. For SMB/CIFS: set uid=$PUID,gid=$PGID in mount options"
    echo "================================================================"
    echo ""
fi
