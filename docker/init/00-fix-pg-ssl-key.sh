#!/bin/bash

: "${FIXED_KEY_PATH:?FIXED_KEY_PATH must be set before sourcing fix-pg-ssl-key.sh}"

if [ -n "${POSTGRES_SSL_KEY:-}" ] && [ -f "$POSTGRES_SSL_KEY" ]; then
    _key_perms=$(stat -c '%a' "$POSTGRES_SSL_KEY" 2>/dev/null)
    _key_owner=$(stat -c '%u' "$POSTGRES_SSL_KEY" 2>/dev/null)
    _needs_fix=false

    if [ "$_key_perms" != "600" ] && [ "$_key_perms" != "640" ]; then
        _needs_fix=true
    elif [ "$(id -u)" = "0" ] && [ -n "${PUID:-}" ] && [ "$_key_owner" != "$PUID" ]; then
        _needs_fix=true
    fi

    if [ "$_needs_fix" = true ]; then
        cp "$POSTGRES_SSL_KEY" "$FIXED_KEY_PATH"
        chmod 600 "$FIXED_KEY_PATH"
        if [ "$(id -u)" = "0" ] && [ -n "${PUID:-}" ]; then
            chown "${PUID}:${PGID:-$PUID}" "$FIXED_KEY_PATH"
        fi
        export POSTGRES_SSL_KEY="$FIXED_KEY_PATH"
        echo "Fixed PostgreSQL client key (perms: ${_key_perms}, owner: ${_key_owner} → ${PUID:-root}:600)"
    fi

    unset _key_perms _key_owner _needs_fix
fi
