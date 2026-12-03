#!/bin/bash


export PUID=${PUID:-1000}
export PGID=${PGID:-1000}

if ! [[ "$PUID" =~ ^[0-9]+$ ]] || ! [[ "$PGID" =~ ^[0-9]+$ ]]; then
    echo ""
    echo "================================================================"
    echo "ERROR: PUID and PGID must be positive integers."
    echo "  PUID=$PUID  PGID=$PGID"
    echo "  Please set valid numeric values (default: 1000)."
    echo "================================================================"
    echo ""
    exit 1
fi

if [ "$PUID" = "0" ] || [ "$PGID" = "0" ]; then
    echo ""
    echo "================================================================"
    echo "ERROR: PUID=0 or PGID=0 is not supported."
    echo "  PostgreSQL cannot run as root (UID 0)."
    echo "  Please set PUID and PGID to a non-zero value (default: 1000)."
    echo "================================================================"
    echo ""
    exit 1
fi

if getent group "$PGID" >/dev/null 2>&1; then
    existing_group=$(getent group "$PGID" | cut -d: -f1)
    if [ "$existing_group" != "$POSTGRES_USER" ]; then
        groupmod -n "$POSTGRES_USER" "$existing_group"
        echo "Group $existing_group with GID $PGID renamed to $POSTGRES_USER"
    fi
else
    groupadd -g "$PGID" "$POSTGRES_USER"
    echo "Group $POSTGRES_USER with GID $PGID created"
fi

if ! getent passwd "$PUID" > /dev/null 2>&1; then
    useradd -u "$PUID" -g "$PGID" -m "$POSTGRES_USER"
else
    existing_user=$(getent passwd "$PUID" | cut -d: -f1)
    if [ "$existing_user" != "$POSTGRES_USER" ]; then
        usermod -l "$POSTGRES_USER" -g "$PGID" "$existing_user"
    fi
fi

if [ -e "/dev/dri/renderD128" ]; then
    HOST_RENDER_GID=$(stat -c '%g' /dev/dri/renderD128)

    VIDEO_GID=$(getent group video 2>/dev/null | cut -d: -f3)

    if [ "$HOST_RENDER_GID" = "$VIDEO_GID" ]; then
        echo "RenderD128 GID ($HOST_RENDER_GID) matches video group GID. Using video group for GPU access."
        if ! id -nG "$POSTGRES_USER" | grep -qw "video"; then
            usermod -a -G video "$POSTGRES_USER"
            echo "Added user $POSTGRES_USER to video group for GPU access"
        fi
    else
        if getent group render >/dev/null; then
            CURRENT_RENDER_GID=$(getent group render | cut -d: -f3)
            if [ "$CURRENT_RENDER_GID" != "$HOST_RENDER_GID" ]; then
                if getent group "$HOST_RENDER_GID" >/dev/null 2>&1; then
                    EXISTING_GROUP=$(getent group "$HOST_RENDER_GID" | cut -d: -f1)
                    echo "Warning: Cannot change render group GID to $HOST_RENDER_GID as it's already used by group '$EXISTING_GROUP'"
                    if ! id -nG "$POSTGRES_USER" | grep -qw "$EXISTING_GROUP"; then
                        usermod -a -G "$EXISTING_GROUP" "$POSTGRES_USER" || echo "Warning: Failed to add user to $EXISTING_GROUP group"
                        echo "Added user $POSTGRES_USER to $EXISTING_GROUP group for GPU access"
                    fi
                else
                    echo "Changing render group GID from $CURRENT_RENDER_GID to $HOST_RENDER_GID"
                    groupmod -g "$HOST_RENDER_GID" render || echo "Warning: Failed to change render group GID. Continuing anyway..."
                fi
            fi
        else
            echo "Creating render group with GID $HOST_RENDER_GID"
            groupadd -g "$HOST_RENDER_GID" render
        fi

        if ! id -nG "$POSTGRES_USER" | grep -qw "render"; then
            usermod -a -G render "$POSTGRES_USER"
            echo "Added user $POSTGRES_USER to render group for GPU access"
        fi
    fi
else
    echo "ℹ️ /dev/dri/renderD128 not found. GPU acceleration may not be available."
fi

if getent group video >/dev/null 2>&1; then
    if ! id -nG "$POSTGRES_USER" | grep -qw "video"; then
        usermod -a -G video "$POSTGRES_USER"
        echo "Added user $POSTGRES_USER to video group for hardware acceleration access"
    fi
fi

sed -i "1s/^user .*/user $POSTGRES_USER;/" /etc/nginx/nginx.conf
