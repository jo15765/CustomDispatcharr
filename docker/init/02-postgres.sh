#!/bin/bash

if [[ "$DISPATCHARR_ENV" != "modular" ]]; then

    write_ownership_sentinel() {
        echo "$PUID:$PGID" > "${POSTGRES_DIR}/.owner_puid"
        chown "$PUID:$PGID" "${POSTGRES_DIR}/.owner_puid"
    }

    prepare_pg_socket_dir() {
        mkdir -p /var/run/postgresql
        chown "$PUID:$PGID" /var/run/postgresql
        chmod 755 /var/run/postgresql
        rm -f "/var/run/postgresql/.s.PGSQL.${POSTGRES_PORT}" \
              "/var/run/postgresql/.s.PGSQL.${POSTGRES_PORT}.lock" 2>/dev/null || true
    }

    configure_pg_network() {
        local datadir="$1"
        cat > "${datadir}/pg_hba.conf" <<HBAEOF
local   all   all   trust
host    all   all   0.0.0.0/0   md5
host    all   all   ::1/128     md5
HBAEOF
        chown "$PUID:$PGID" "${datadir}/pg_hba.conf"
        sed -Ei '/^[[:space:]]*listen_addresses[[:space:]]*=/d' "${datadir}/postgresql.conf"
        echo "listen_addresses='*'" >> "${datadir}/postgresql.conf"
    }

    if [ -e "/data/postgresql.conf" ]; then
        echo "Migrating PostgreSQL data from /data to $POSTGRES_DIR..."

        mkdir -p /tmp/postgres_migration

        mv /data/* /tmp/postgres_migration/

        mkdir -p "$POSTGRES_DIR"

        mv /tmp/postgres_migration/* "$POSTGRES_DIR/"

        rmdir /tmp/postgres_migration

        chown -R "$PUID:$PGID" "$POSTGRES_DIR"
        chmod 700 "$POSTGRES_DIR"

        echo "Migration completed successfully."
    fi

    PG_VERSION_FILE="${POSTGRES_DIR}/PG_VERSION"

    if [ -f "$PG_VERSION_FILE" ]; then
        CURRENT_VERSION=$(cat "$PG_VERSION_FILE")
    else
        CURRENT_VERSION=""
    fi

    if [ -n "$CURRENT_VERSION" ] && [ -d "$POSTGRES_DIR" ]; then

        OWNERSHIP_SENTINEL="${POSTGRES_DIR}/.owner_puid"
        CURRENT_OWNER=$(stat -c '%u' "$PG_VERSION_FILE")
        _needs_chown=false
        if [ "$CURRENT_OWNER" != "$PUID" ]; then
            _needs_chown=true
        elif [ ! -f "$OWNERSHIP_SENTINEL" ] || [ "$(cat "$OWNERSHIP_SENTINEL" 2>/dev/null)" != "$PUID:$PGID" ]; then
            _deeper_check=$(stat -c '%u:%g' "${POSTGRES_DIR}/base" 2>/dev/null)
            if [ "$_deeper_check" != "$PUID:$PGID" ]; then
                _needs_chown=true
            else
                write_ownership_sentinel
            fi
        fi

        if [ "$_needs_chown" = true ]; then
            echo "Migrating PostgreSQL data ownership from UID $CURRENT_OWNER to $PUID:$PGID..."
            echo "  This may take several minutes for large databases. Do not stop the container."
            if ! chown -R "$PUID:$PGID" "$POSTGRES_DIR" 2>/dev/null; then
                echo ""
                echo "================================================================"
                echo "ERROR: Cannot update ownership of $POSTGRES_DIR"
                echo "  Current owner: UID $CURRENT_OWNER"
                echo "  Target owner:  UID $PUID (GID $PGID)"
                echo ""
                echo "  This typically occurs with rootless Docker or restricted"
                echo "  filesystems (NFS with root_squash, CIFS/SMB)."
                echo ""
                echo "  To fix:"
                echo "    - Local/NFS: sudo chown -R $PUID:$PGID <host_path_to_data>/db"
                echo "    - CIFS/SMB:  set the mount uid=$PUID,gid=$PGID option instead"
                echo "  Then restart the container."
                echo "================================================================"
                echo ""
                exit 1
            fi
            chmod 700 "$POSTGRES_DIR"
            write_ownership_sentinel
            echo "Ownership migration complete."
        elif [ "$(stat -c '%u:%g' "$POSTGRES_DIR")" != "$PUID:$PGID" ]; then
            echo "Fixing ownership for $POSTGRES_DIR (non-recursive)"
            if ! chown "$PUID:$PGID" "$POSTGRES_DIR" 2>/dev/null; then
                if [ "$(stat -c '%u' "$POSTGRES_DIR")" = "$PUID" ]; then
                    echo "WARNING: Could not update group of $POSTGRES_DIR to $PGID. Owner UID is already $PUID, which is all PostgreSQL requires; continuing."
                elif chown "$PUID" "$POSTGRES_DIR" 2>/dev/null; then
                    echo "WARNING: Could not set group of $POSTGRES_DIR to $PGID. Owner UID corrected to $PUID, which is all PostgreSQL requires; continuing."
                else
                    echo "ERROR: Cannot update ownership of $POSTGRES_DIR to $PUID:$PGID"
                    exit 1
                fi
            fi
            _dir_mode=$(stat -c '%a' "$POSTGRES_DIR")
            if [ "$_dir_mode" != "700" ] && [ "$_dir_mode" != "750" ]; then
                chmod 700 "$POSTGRES_DIR" 2>/dev/null || echo "WARNING: Could not set permissions on $POSTGRES_DIR to 700 (currently $_dir_mode)."
            fi
        fi

        configure_pg_network "${POSTGRES_DIR}"
    fi

    if [ -n "$CURRENT_VERSION" ] && [ "$CURRENT_VERSION" != "$PG_VERSION" ]; then
        echo "Detected PostgreSQL data directory version $CURRENT_VERSION, upgrading to $PG_VERSION..."
        OLD_BINDIR="/usr/lib/postgresql/${CURRENT_VERSION}/bin"
        NEW_BINDIR="/usr/lib/postgresql/${PG_VERSION}/bin"
        PG_INSTALLED_BY_SCRIPT=0
        if [ ! -d "$OLD_BINDIR" ]; then
            echo "PostgreSQL binaries for version $CURRENT_VERSION not found. Installing..."
            apt update && apt install -y postgresql-$CURRENT_VERSION postgresql-contrib-$CURRENT_VERSION
            if [ $? -ne 0 ]; then
                echo "Failed to install PostgreSQL version $CURRENT_VERSION. Exiting."
                exit 1
            fi
            PG_INSTALLED_BY_SCRIPT=1
        fi

        echo "Preparing old cluster for upgrade..."
        prepare_pg_socket_dir
        su - "$POSTGRES_USER" -c "$OLD_BINDIR/pg_ctl -D $POSTGRES_DIR start -w -o '-c port=${POSTGRES_PORT}'"
        _promoted=false
        for _role in "postgres" "$POSTGRES_USER"; do
            if su - "$POSTGRES_USER" -c "psql -U $_role -d template1 -p ${POSTGRES_PORT} -tAc 'SELECT 1;'" 2>/dev/null | grep -q 1; then
                if su - "$POSTGRES_USER" -c "psql -U $_role -d template1 -p ${POSTGRES_PORT} -v ON_ERROR_STOP=1" <<UPGEOF
DO \$\$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$POSTGRES_USER') THEN
        CREATE ROLE $POSTGRES_USER WITH SUPERUSER LOGIN;
    ELSE
        ALTER ROLE $POSTGRES_USER WITH SUPERUSER;
    END IF;
END
\$\$;
UPGEOF
                then
                    _promoted=true
                    break
                fi
            fi
        done

        _install_user=$(su - "$POSTGRES_USER" -c "psql -d template1 -p ${POSTGRES_PORT} -tAc \
            \"SELECT rolname FROM pg_authid WHERE oid = 10;\"" 2>/dev/null | tr -d '[:space:]')
        if [ -z "$_install_user" ]; then
            _install_user="postgres"
        fi

        su - "$POSTGRES_USER" -c "$OLD_BINDIR/pg_ctl -D $POSTGRES_DIR stop -w"
        if [ "$_promoted" != true ]; then
            echo "❌ Failed to prepare old cluster for upgrade."
            echo "   Could not promote '$POSTGRES_USER' to superuser in PG $CURRENT_VERSION."
            exit 1
        fi
        echo "Old cluster install user: $_install_user"

        NEW_POSTGRES_DIR="${POSTGRES_DIR}_$PG_VERSION"

        if [ -d "$NEW_POSTGRES_DIR" ]; then
            echo "Warning: $NEW_POSTGRES_DIR already exists. Removing it to avoid upgrade issues."
            rm -rf "$NEW_POSTGRES_DIR"
        fi

        mkdir -p "$NEW_POSTGRES_DIR"
        chown -R "$PUID:$PGID" "$NEW_POSTGRES_DIR"
        chmod 700 "$NEW_POSTGRES_DIR"

        echo "Initializing new PostgreSQL data directory at $NEW_POSTGRES_DIR..."
        su - "$POSTGRES_USER" -c "$NEW_BINDIR/initdb -U $_install_user -D $NEW_POSTGRES_DIR"
        echo "Running pg_upgrade from $OLD_BINDIR to $NEW_BINDIR..."
        su - "$POSTGRES_USER" -c "$NEW_BINDIR/pg_upgrade -U $_install_user -b $OLD_BINDIR -B $NEW_BINDIR -d $POSTGRES_DIR -D $NEW_POSTGRES_DIR"

        mv "$POSTGRES_DIR" "${POSTGRES_DIR}_backup_${CURRENT_VERSION}_$(date +%s)"
        mv "$NEW_POSTGRES_DIR" "$POSTGRES_DIR"

        configure_pg_network "${POSTGRES_DIR}"

        write_ownership_sentinel

        echo "Upgrade complete. Old data directory backed up."

        if [ "$PG_INSTALLED_BY_SCRIPT" -eq 1 ]; then
            echo "Uninstalling temporary PostgreSQL $CURRENT_VERSION packages..."
            apt remove -y postgresql-$CURRENT_VERSION postgresql-contrib-$CURRENT_VERSION
            apt autoremove -y
        fi
    fi

    if [ -z "$(ls -A "$POSTGRES_DIR")" ]; then
        echo "Initializing PostgreSQL database..."
        mkdir -p "$POSTGRES_DIR"
        chown -R "$PUID:$PGID" "$POSTGRES_DIR"
        chmod 700 "$POSTGRES_DIR"

        su - "$POSTGRES_USER" -c "$PG_BINDIR/initdb -D ${POSTGRES_DIR} --encoding=UTF8"

        configure_pg_network "${POSTGRES_DIR}"

        write_ownership_sentinel
    fi

fi

promote_app_role() {
    if [[ "$DISPATCHARR_ENV" == "modular" ]]; then
        return 0
    fi

    echo "Ensuring application role is configured..."

    local CONNECT_ROLE=""
    local CONNECT_DB=""
    for try_db in "postgres" "template1"; do
        for try_role in "$POSTGRES_USER" "postgres"; do
            local _super
            _super=$(su - "$POSTGRES_USER" -c "psql -U $try_role -d $try_db -p ${POSTGRES_PORT} -tAc \
                \"SELECT rolsuper FROM pg_roles WHERE rolname='$try_role';\"" 2>/dev/null | tr -d '[:space:]')
            if [ "$_super" = "t" ]; then
                CONNECT_ROLE="$try_role"
                CONNECT_DB="$try_db"
                break 2
            fi
        done
    done

    if [ -z "$CONNECT_ROLE" ]; then
        echo "❌ Role setup failed: no connectable superuser role found."
        echo "   To recover manually:"
        echo "     su - "$POSTGRES_USER" -c \"psql -d template1 -p $POSTGRES_PORT\""
        echo "     CREATE ROLE $POSTGRES_USER WITH SUPERUSER LOGIN PASSWORD '<your_password>';"
        exit 1
    fi

    local _sql_pw="${POSTGRES_PASSWORD//\'/\'\'}"

    if ! su - "$POSTGRES_USER" -c "psql -U $CONNECT_ROLE -d $CONNECT_DB -p ${POSTGRES_PORT} -v ON_ERROR_STOP=1" <<EOSQL
DO \$\$
BEGIN
    -- Ensure the application role exists with superuser and login.
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$POSTGRES_USER') THEN
        CREATE ROLE $POSTGRES_USER WITH SUPERUSER LOGIN PASSWORD '${_sql_pw}';
    ELSE
        -- Only alter if not already superuser (idempotent).
        IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = '$POSTGRES_USER') THEN
            ALTER ROLE $POSTGRES_USER WITH SUPERUSER LOGIN;
        END IF;
        -- Ensure password is current regardless.
        ALTER ROLE $POSTGRES_USER WITH PASSWORD '${_sql_pw}';
    END IF;

    -- Rollback compatibility: preserve the postgres role as superuser so
    -- older images (which connect as the postgres DB role) continue to work.
    -- This block can be removed once rollback to pre-PUID images is no
    -- longer expected.
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'postgres') THEN
        IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = 'postgres') THEN
            ALTER ROLE postgres WITH SUPERUSER;
        END IF;
    END IF;
END
\$\$;
EOSQL
    then
        echo "❌ Role setup failed. The application may not be able to connect."
        echo "   Check PostgreSQL logs for details."
        echo "   To recover manually:"
        echo "     su - "$POSTGRES_USER" -c \"psql -d template1 -p $POSTGRES_PORT\""
        echo "     ALTER ROLE $POSTGRES_USER WITH SUPERUSER LOGIN PASSWORD '<your_password>';"
        exit 1
    fi

    echo "✅ Application role configured."
}

ensure_app_database() {
    if [[ "$DISPATCHARR_ENV" == "modular" ]]; then
        return 0
    fi

    if su - "$POSTGRES_USER" -c "psql -d template1 -p ${POSTGRES_PORT} -tAc \
        \"SELECT 1 FROM pg_database WHERE datname = '$POSTGRES_DB';\"" 2>/dev/null | grep -q 1; then
        return 0
    fi

    echo "Application database '$POSTGRES_DB' not found — creating..."
    if ! su - "$POSTGRES_USER" -c "createdb -p ${POSTGRES_PORT} --encoding=UTF8 --template=template0 --owner=${POSTGRES_USER} ${POSTGRES_DB}" 2>/dev/null; then
        if su - "$POSTGRES_USER" -c "psql -d template1 -p ${POSTGRES_PORT} -tAc \
            \"SELECT 1 FROM pg_database WHERE datname = '$POSTGRES_DB';\"" 2>/dev/null | grep -q 1; then
            return 0
        fi
        echo "❌ Failed to create database '$POSTGRES_DB'"
        exit 1
    fi
    echo "✅ Database '$POSTGRES_DB' created."
}

ensure_utf8_encoding() {
    echo "Checking database encoding..."

    if [[ "$DISPATCHARR_ENV" == "modular" ]]; then
        CURRENT_ENCODING=$(PGPASSWORD="$POSTGRES_PASSWORD" psql -w -h "$POSTGRES_HOST" -p "$POSTGRES_PORT" -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "SELECT pg_encoding_to_char(encoding) FROM pg_database WHERE datname = current_database();" 2>/dev/null | tr -d ' ')
    else
        CURRENT_ENCODING=$(su - "$POSTGRES_USER" -c "psql -p ${POSTGRES_PORT} -d ${POSTGRES_DB} -tAc \"SELECT pg_encoding_to_char(encoding) FROM pg_database WHERE datname = current_database();\"" | tr -d ' ')
    fi

    if [ "$CURRENT_ENCODING" != "UTF8" ]; then
        echo "Database $POSTGRES_DB encoding is $CURRENT_ENCODING, converting to UTF8..."
        DUMP_FILE="/tmp/${POSTGRES_DB}_utf8_dump_$(date +%s).sql"

        if [[ "$DISPATCHARR_ENV" == "modular" ]]; then
            PGPASSWORD="$POSTGRES_PASSWORD" pg_dump -w -h "$POSTGRES_HOST" -p "$POSTGRES_PORT" -U "$POSTGRES_USER" "$POSTGRES_DB" > "$DUMP_FILE" || { echo "Dump failed"; return 1; }
            PGPASSWORD="$POSTGRES_PASSWORD" dropdb -w -h "$POSTGRES_HOST" -p "$POSTGRES_PORT" -U "$POSTGRES_USER" "$POSTGRES_DB" || { echo "Drop failed"; return 1; }
            PGPASSWORD="$POSTGRES_PASSWORD" createdb -w -h "$POSTGRES_HOST" -p "$POSTGRES_PORT" -U "$POSTGRES_USER" --encoding=UTF8 --template=template0 "$POSTGRES_DB" || { echo "Create failed"; return 1; }
            PGPASSWORD="$POSTGRES_PASSWORD" psql -w -h "$POSTGRES_HOST" -p "$POSTGRES_PORT" -U "$POSTGRES_USER" -d "$POSTGRES_DB" < "$DUMP_FILE" || { echo "Restore failed"; return 1; }
        else
            su - "$POSTGRES_USER" -c "pg_dump -p ${POSTGRES_PORT} ${POSTGRES_DB}" > "$DUMP_FILE" || { echo "Dump failed"; return 1; }
            su - "$POSTGRES_USER" -c "dropdb -p ${POSTGRES_PORT} ${POSTGRES_DB}" || { echo "Drop failed"; return 1; }
            su - "$POSTGRES_USER" -c "createdb -p ${POSTGRES_PORT} --encoding=UTF8 --template=template0 --owner=${POSTGRES_USER} ${POSTGRES_DB}" || { echo "Create failed"; return 1; }
            cat "$DUMP_FILE" | su - "$POSTGRES_USER" -c "psql -p ${POSTGRES_PORT} -d ${POSTGRES_DB}" || { echo "Restore failed"; return 1; }
        fi

        rm -f "$DUMP_FILE"
        echo "✅ Database $POSTGRES_DB converted to UTF8."
    else
        echo "✅ Database encoding is UTF8"
    fi
}

check_external_postgres_version() {
    if [[ "$DISPATCHARR_ENV" != "modular" ]]; then
        return 0
    fi

    echo "🔍 Checking external PostgreSQL version compatibility..."

    MIN_REQUIRED_VERSION=$PG_VERSION

    PG_VERSION_ERR=$(mktemp)
    EXTERNAL_VERSION=$(PGPASSWORD="$POSTGRES_PASSWORD" psql -w -h "$POSTGRES_HOST" -p "$POSTGRES_PORT" -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "SHOW server_version;" 2>"$PG_VERSION_ERR" | grep -oE '^[0-9]+')

    if [ -z "$EXTERNAL_VERSION" ]; then
        echo "❌ ERROR: Unable to determine external PostgreSQL version"
        echo "   Could not connect to database '$POSTGRES_DB' at ${POSTGRES_HOST}:${POSTGRES_PORT} as user '$POSTGRES_USER'"
        echo "   Error: $(cat "$PG_VERSION_ERR")"
        echo "   Please verify your database connection settings."
        rm -f "$PG_VERSION_ERR"
        return 1
    fi
    rm -f "$PG_VERSION_ERR"

    if [[ "$EXTERNAL_VERSION" -lt "$MIN_REQUIRED_VERSION" ]]; then
        echo ""
        echo "❌ ERROR: PostgreSQL version mismatch"
        echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        echo "  External Database: PostgreSQL $EXTERNAL_VERSION"
        echo "  Required Version:  PostgreSQL $MIN_REQUIRED_VERSION or higher"
        echo ""
        echo "  Your external PostgreSQL database is too old for Dispatcharr."
        echo "  Please upgrade to PostgreSQL $MIN_REQUIRED_VERSION or higher."
        echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        echo ""
        return 1

    elif [[ "$EXTERNAL_VERSION" -eq "$MIN_REQUIRED_VERSION" ]]; then
        echo "✅ PostgreSQL version check passed"
        echo "   External Database: PostgreSQL $EXTERNAL_VERSION (matches target version)"

    else
        echo "✅ PostgreSQL version check passed"
        echo "   External Database: PostgreSQL $EXTERNAL_VERSION"
        echo "   Target Version:    PostgreSQL $MIN_REQUIRED_VERSION"
        echo "   ℹ️  Your database is newer than the target version."
        echo "   PostgreSQL version should be compatible with Dispatcharr."
    fi

    return 0
}
