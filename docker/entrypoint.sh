#!/bin/bash

set -e

_cleanup_done=false

cleanup() {
    if $_cleanup_done; then return; fi
    _cleanup_done=true
    set +e
    stop_log_collector
    echo "🔥 Cleanup triggered! Stopping services..."

    echo "⛔ Stopping uwsgi workers..."
    pkill -TERM -f uwsgi 2>/dev/null || true

    echo "⛔ Stopping celery, daphne, redis..."
    pkill -TERM -f "celery" 2>/dev/null || true
    pkill -TERM -f "daphne" 2>/dev/null || true
    pkill -TERM -f "redis-server" 2>/dev/null || true

    for pid in "${pids[@]}"; do
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            echo "⛔ Stopping process (PID: $pid)..."
            kill -TERM "$pid" 2>/dev/null
        else
            echo "✅ Process (PID: $pid) already stopped."
        fi
    done

    _shutdown_timeout=8
    _shutdown_elapsed=0
    while [ "$_shutdown_elapsed" -lt "$_shutdown_timeout" ]; do
        pgrep -f "uwsgi|celery|daphne|redis-server|postgres" >/dev/null 2>&1 || break
        sleep 1
        _shutdown_elapsed=$((_shutdown_elapsed + 1))
    done

    pkill -KILL -f uwsgi 2>/dev/null || true
    pkill -KILL -f "celery" 2>/dev/null || true
    pkill -KILL -f "daphne" 2>/dev/null || true
    pkill -KILL -f "redis-server" 2>/dev/null || true
    if pgrep -f "postgres" >/dev/null 2>&1; then
        su - "$POSTGRES_USER" -c "$PG_BINDIR/pg_ctl -D ${POSTGRES_DIR} stop -m immediate" 2>/dev/null || true
    fi

    if [ ${#pids[@]} -gt 0 ]; then
        wait "${pids[@]}" 2>/dev/null || true
    fi
    wait_log_collector "${LOG_FILE_DIR:-/data/logs}"
    echo "✅ All processes stopped cleanly."
    exit 0
}

trap cleanup TERM INT

pids=()
declare -A pid_names

echo_with_timestamp() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') - $1"
}

WORKER_COUNT_MIN=1
WORKER_COUNT_MAX=20

validate_worker_count() {
    local name="$1"
    local value="$2"

    if ! [[ "$value" =~ ^[0-9]+$ ]]; then
        echo "ERROR: ${name} must be a positive integer between ${WORKER_COUNT_MIN} and ${WORKER_COUNT_MAX} (got: '${value}')"
        exit 1
    fi
    if [ "$value" -lt "$WORKER_COUNT_MIN" ] || [ "$value" -gt "$WORKER_COUNT_MAX" ]; then
        echo "ERROR: ${name} must be between ${WORKER_COUNT_MIN} and ${WORKER_COUNT_MAX} (got: ${value})"
        exit 1
    fi
}

configure_uwsgi_workers() {
    local default="$1"
    UWSGI_WORKERS="${UWSGI_WORKERS:-$default}"
    validate_worker_count "UWSGI_WORKERS" "$UWSGI_WORKERS"
    export UWSGI_WORKERS
}

configure_celery_autoscale_workers() {
    CELERY_MAX_WORKERS="${CELERY_MAX_WORKERS:-6}"
    CELERY_MIN_WORKERS="${CELERY_MIN_WORKERS:-1}"
    validate_worker_count "CELERY_MAX_WORKERS" "$CELERY_MAX_WORKERS"
    validate_worker_count "CELERY_MIN_WORKERS" "$CELERY_MIN_WORKERS"
    if [ "$CELERY_MIN_WORKERS" -gt "$CELERY_MAX_WORKERS" ]; then
        echo "ERROR: CELERY_MIN_WORKERS (${CELERY_MIN_WORKERS}) cannot exceed CELERY_MAX_WORKERS (${CELERY_MAX_WORKERS})"
        exit 1
    fi
    export CELERY_MAX_WORKERS CELERY_MIN_WORKERS
}

log_line() {
    echo "$(date '+%Y-%m-%d %H:%M:%S,000 %z') $1 entrypoint $2"
}

export POSTGRES_DB=${POSTGRES_DB:-dispatcharr}
export POSTGRES_USER=${POSTGRES_USER:-dispatch}
if [[ "${DISPATCHARR_ENV:-}" == "modular" && "${POSTGRES_SSL:-}" == "true" ]]; then
    export POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-}"
else
    export POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-secret}"
fi
export DISPATCHARR_ENV=${DISPATCHARR_ENV:-aio}
if [[ "$DISPATCHARR_ENV" == "aio" ]]; then
    if [[ -z "$POSTGRES_HOST" || "$POSTGRES_HOST" == "localhost" || "$POSTGRES_HOST" == "127.0.0.1" ]]; then
        export POSTGRES_HOST=/var/run/postgresql
    fi
else
    export POSTGRES_HOST=${POSTGRES_HOST:-localhost}
fi
export POSTGRES_PORT=${POSTGRES_PORT:-5432}
export PG_VERSION=$(ls /usr/lib/postgresql/ | sort -V | tail -n 1)
export PG_BINDIR="/usr/lib/postgresql/${PG_VERSION}/bin"
export REDIS_HOST=${REDIS_HOST:-localhost}
export REDIS_PORT=${REDIS_PORT:-6379}
export REDIS_DB=${REDIS_DB:-0}
export REDIS_PASSWORD=${REDIS_PASSWORD:-}
export REDIS_USER=${REDIS_USER:-}
export REDIS_IDLE_TIMEOUT=${REDIS_IDLE_TIMEOUT:-300}
export REDIS_MAX_CONNECTIONS=${REDIS_MAX_CONNECTIONS:-50}
export DISPATCHARR_PORT=${DISPATCHARR_PORT:-9191}
export SECRET_FILE="/data/jwt"
if [ ! -f "$SECRET_FILE" ]; then
  echo "Generating new Django secret key..."
  old_umask=$(umask)
  umask 077
  tmpfile="$(mktemp "${SECRET_FILE}.XXXXXX")" || { echo "mktemp failed"; exit 1; }
  python3 - <<'PY' >"$tmpfile" || { echo "secret generation failed"; rm -f "$tmpfile"; exit 1; }
import secrets
print(secrets.token_urlsafe(64))
PY
  mv -f "$tmpfile" "$SECRET_FILE" || { echo "move failed"; rm -f "$tmpfile"; exit 1; }
  umask $old_umask
fi
export DJANGO_SECRET_KEY="$(tr -d '\r\n' < "$SECRET_FILE")"

export UWSGI_NICE_LEVEL=${UWSGI_NICE_LEVEL:-0}
CELERY_NICE_ABSOLUTE=${CELERY_NICE_LEVEL:-5}

export CELERY_NICE_LEVEL=$((CELERY_NICE_ABSOLUTE - UWSGI_NICE_LEVEL))

if [ "$DISPATCHARR_DEBUG" = "true" ]; then
    configure_uwsgi_workers 1
else
    configure_uwsgi_workers 4
fi
configure_celery_autoscale_workers

if [ -v LIBVA_DRIVER_NAME ]; then
    export LIBVA_DRIVER_NAME
fi
export DISPATCHARR_VERSION=$(python -c "import sys; sys.path.append('/app'); import version; print(version.__version__)")
export DISPATCHARR_TIMESTAMP=$(python -c "import sys; sys.path.append('/app'); import version; print(version.__timestamp__ or '')")

if [ -n "$DISPATCHARR_TIMESTAMP" ]; then
    echo "📦 Dispatcharr version: ${DISPATCHARR_VERSION} (build: ${DISPATCHARR_TIMESTAMP})"
else
    echo "📦 Dispatcharr version: ${DISPATCHARR_VERSION}"
fi
export DISPATCHARR_LOG_LEVEL
DISPATCHARR_LOG_LEVEL=${DISPATCHARR_LOG_LEVEL:-INFO}
DISPATCHARR_LOG_LEVEL=${DISPATCHARR_LOG_LEVEL^^}


echo "Environment DISPATCHARR_LOG_LEVEL set to: '${DISPATCHARR_LOG_LEVEL}'"


export DISPATCHARR_TIME_ZONE
DISPATCHARR_TIME_ZONE=${DISPATCHARR_TIME_ZONE:-${TZ:-UTC}}

echo "Environment DISPATCHARR_TIME_ZONE set to: '${DISPATCHARR_TIME_ZONE}'"

setup_pg_ssl_env() {
    if [ "${POSTGRES_SSL:-false}" != "true" ]; then
        return 0
    fi
    export PGSSLMODE="${POSTGRES_SSL_MODE:-verify-full}"
    if [ -n "${POSTGRES_SSL_CA_CERT:-}" ]; then export PGSSLROOTCERT="$POSTGRES_SSL_CA_CERT"; fi
    if [ -n "${POSTGRES_SSL_CERT:-}" ];    then export PGSSLCERT="$POSTGRES_SSL_CERT"; fi
    if [ -n "${POSTGRES_SSL_KEY:-}" ];     then export PGSSLKEY="$POSTGRES_SSL_KEY"; fi
}

export POSTGRES_DIR=/data/db

variables=(
    PATH VIRTUAL_ENV
    POSTGRES_DB POSTGRES_USER POSTGRES_PASSWORD POSTGRES_HOST POSTGRES_PORT
    DISPATCHARR_ENV DISPATCHARR_LOG_LEVEL
    REDIS_HOST REDIS_PORT REDIS_DB REDIS_PASSWORD REDIS_USER REDIS_IDLE_TIMEOUT REDIS_MAX_CONNECTIONS POSTGRES_DIR DISPATCHARR_PORT
    DISPATCHARR_VERSION DISPATCHARR_TIMESTAMP
    CELERY_NICE_LEVEL UWSGI_NICE_LEVEL CELERY_MAX_WORKERS CELERY_MIN_WORKERS UWSGI_WORKERS
    DJANGO_SECRET_KEY DISPATCHARR_TIME_ZONE
)

for _opt_var in POSTGRES_SSL POSTGRES_SSL_MODE POSTGRES_SSL_CA_CERT POSTGRES_SSL_CERT POSTGRES_SSL_KEY \
                REDIS_SSL REDIS_SSL_VERIFY REDIS_SSL_CA_CERT REDIS_SSL_CERT REDIS_SSL_KEY \
                DISPATCHARR_SETUP_ALLOWED_IP DISPATCHARR_TRUSTED_PROXIES \
                DJANGO_SETTINGS_MODULE PYTHONUNBUFFERED PYTHONDONTWRITEBYTECODE \
                DISPATCHARR_DEBUG DISPATCHARR_ENABLE_IP_LOOKUP LIBVA_DRIVER_NAME LIBVA_DRIVERS_PATH \
                LD_LIBRARY_PATH DISPATCHARR_LOG_DIR TMDB_API_KEY OMDB_API_KEY; do
    if [ -n "${!_opt_var+x}" ]; then
        variables+=("$_opt_var")
    fi
done

> /etc/profile.d/dispatcharr.sh

for var in "${variables[@]}"; do
    if [ -n "${!var+x}" ]; then
        echo "export ${var}='${!var}'" >> /etc/profile.d/dispatcharr.sh
        sed -i "/^${var}=/d" /etc/environment
        echo "${var}='${!var}'" >> /etc/environment
    else
        echo "Warning: Environment variable $var is not set"
    fi
done

chmod +x /etc/profile.d/dispatcharr.sh

if ! grep -q "profile.d/dispatcharr.sh" /root/.bashrc 2>/dev/null; then
    cat >> /root/.bashrc << 'EOF'

if [ -f /etc/profile.d/dispatcharr.sh ]; then
    . /etc/profile.d/dispatcharr.sh
fi
EOF
fi

echo "Starting user setup..."
. /app/docker/init/01-user-setup.sh

LOG_FILE_DIR=${DISPATCHARR_LOG_DIR:-/data/logs}
. /app/docker/init/05-log-collector.sh
archive_previous_log "$LOG_FILE_DIR"
mkdir -p "$LOG_FILE_DIR/config" 2>/dev/null || true
chown "$PUID:$PGID" "$LOG_FILE_DIR" "$LOG_FILE_DIR"/config \
    "$LOG_FILE_DIR"/dispatcharr.log \
    "$LOG_FILE_DIR"/dispatcharr.log.[0-9]* 2>/dev/null || true
exec 3>&1
exec > >({ supervise_log_collector \
    "$POSTGRES_USER" "$VIRTUAL_ENV/bin/python" "$LOG_FILE_DIR"; } >&3 2>&3) 2>&1

FIXED_KEY_PATH="/data/.pg-client.key"
. /app/docker/init/00-fix-pg-ssl-key.sh
if [ "${POSTGRES_SSL_KEY:-}" = "$FIXED_KEY_PATH" ]; then
    sed -i "/^POSTGRES_SSL_KEY=/d" /etc/environment
    echo "POSTGRES_SSL_KEY='$FIXED_KEY_PATH'" >> /etc/environment
    sed -i "s|export POSTGRES_SSL_KEY=.*|export POSTGRES_SSL_KEY='$FIXED_KEY_PATH'|" /etc/profile.d/dispatcharr.sh
fi

setup_pg_ssl_env

echo "Setting up PostgreSQL..."
. /app/docker/init/02-postgres.sh

echo "Starting init process..."
. /app/docker/init/03-init-dispatcharr.sh

tune_postgres_memory() {
    local mem_kb shared_mb cache_mb maint_mb work_mb parallel conf include
    mem_kb=$(awk '/MemTotal/ {print $2}' /proc/meminfo)
    if [ "$mem_kb" -ge 14680064 ]; then
        shared_mb=2048
        cache_mb=10240
        maint_mb=1024
        work_mb=32
        parallel=2
    else
        shared_mb=$(( mem_kb / 1024 * 12 / 100 ))
        [ "$shared_mb" -lt 256 ] && shared_mb=256
        [ "$shared_mb" -gt 1024 ] && shared_mb=1024
        cache_mb=$(( mem_kb / 1024 / 2 ))
        [ "$cache_mb" -lt 512 ] && cache_mb=512
        maint_mb=256
        work_mb=16
        parallel=1
    fi
    conf="${POSTGRES_DIR}/dispatcharr-memory.conf"
    cat > "$conf" <<EOF
shared_buffers = ${shared_mb}MB
effective_cache_size = ${cache_mb}MB
work_mem = ${work_mb}MB
maintenance_work_mem = ${maint_mb}MB
random_page_cost = 1.1
effective_io_concurrency = 200
max_worker_processes = 8
max_parallel_workers = 4
max_parallel_workers_per_gather = ${parallel}
max_parallel_maintenance_workers = ${parallel}
EOF
    chown "$PUID:$PGID" "$conf"
    include="${POSTGRES_DIR}/postgresql.conf"
    if ! grep -q "dispatcharr-memory.conf" "$include"; then
        echo "include_if_exists = 'dispatcharr-memory.conf'" >> "$include"
    fi
    echo "Postgres memory: shared_buffers=${shared_mb}MB effective_cache_size=${cache_mb}MB (container sees $(( mem_kb / 1024 ))MB)"
}

if [[ "$DISPATCHARR_ENV" != "modular" ]]; then
    tune_postgres_memory
    echo "Starting Postgres..."
    prepare_pg_socket_dir
    su - "$POSTGRES_USER" -c "$PG_BINDIR/pg_ctl -D ${POSTGRES_DIR} start -w -t 300 -o '-c port=${POSTGRES_PORT}'"
    until su - "$POSTGRES_USER" -c "$PG_BINDIR/pg_isready -h ${POSTGRES_HOST} -p ${POSTGRES_PORT} -U ${POSTGRES_USER} -d template1" >/dev/null 2>&1; do
        echo_with_timestamp "Waiting for PostgreSQL to be ready..."
        sleep 1
    done
    postgres_pid=$(su - "$POSTGRES_USER" -c "$PG_BINDIR/pg_ctl -D ${POSTGRES_DIR} status" | sed -n 's/.*PID: \([0-9]\+\).*/\1/p')
    echo "✅ Postgres started with PID $postgres_pid"
    if [ -n "$postgres_pid" ]; then pids+=("$postgres_pid"); pid_names[$postgres_pid]="postgres"; fi

    promote_app_role
    ensure_app_database
else
    echo "🔗 Modular mode: Using external PostgreSQL at ${POSTGRES_HOST}:${POSTGRES_PORT}"
    echo_with_timestamp "Waiting for external PostgreSQL to be ready..."
    until $PG_BINDIR/pg_isready -h "${POSTGRES_HOST}" -p "${POSTGRES_PORT}" -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -q >/dev/null 2>&1; do
        echo_with_timestamp "Waiting for PostgreSQL at ${POSTGRES_HOST}:${POSTGRES_PORT}..."
        sleep 1
    done
    echo "✅ External PostgreSQL is ready"

    check_external_postgres_version || exit 1
fi

if [[ "$DISPATCHARR_ENV" == "modular" ]]; then
    echo "🔗 Modular mode: Using external Redis at ${REDIS_HOST}:${REDIS_PORT}"
    echo_with_timestamp "Waiting for Redis to be ready..."
    python3 /app/scripts/wait_for_redis.py
    echo "✅ Redis is ready"
fi

ensure_utf8_encoding

if [[ "$DISPATCHARR_ENV" = "dev" ]]; then
    . /app/docker/init/99-init-dev.sh
    echo "Starting frontend dev environment"
    su - "$POSTGRES_USER" -c "cd /app/frontend && npm run dev &"
    npm_pid=$(pgrep vite | sort | head -n1)
    echo "✅ vite started with PID $npm_pid"
    if [ -n "$npm_pid" ]; then pids+=("$npm_pid"); pid_names[$npm_pid]="vite"; fi
else
    echo "🚀 Starting nginx..."
    nginx
    nginx_pid=$(pgrep nginx | sort | head -n1)
    echo "✅ nginx started with PID $nginx_pid"
    if [ -n "$nginx_pid" ]; then pids+=("$nginx_pid"); pid_names[$nginx_pid]="nginx"; fi
fi


if [ "$USE_LEGACY_NUMPY" = "true" ]; then
    if "$VIRTUAL_ENV/bin/python" -c "import numpy; numpy.show_config()" 2>&1 | grep -qi "baseline" || [ $? -ne 0 ]; then
        echo_with_timestamp "🔧 Switching to legacy NumPy (no CPU baseline)..."
        uv pip install --python "$VIRTUAL_ENV/bin/python" --no-cache --force-reinstall --no-deps /opt/numpy-*.whl
        echo_with_timestamp "✅ Legacy NumPy installed"
    else
        echo_with_timestamp "✅ Legacy NumPy (no baseline) already installed, skipping reinstallation"
    fi
fi

migrate_env=""
if [[ "$DISPATCHARR_ENV" != "modular" ]]; then
    migrate_env="DISPATCHARR_SKIP_REDIS_CACHE=1 "
fi
su - "$POSTGRES_USER" -c "cd /app && ${migrate_env}python manage.py migrate --noinput"
su - "$POSTGRES_USER" -c "cd /app && ${migrate_env}python /app/docker/seed_bundled_plugins.py"
su - "$POSTGRES_USER" -c "cd /app && python manage.py collectstatic --noinput"

if [ "$DISPATCHARR_ENV" = "dev" ] && [ "$DISPATCHARR_DEBUG" != "true" ]; then
    echo "🚀 Starting uwsgi in dev mode..."
    uwsgi_file="/app/docker/uwsgi.dev.ini"
elif [ "$DISPATCHARR_DEBUG" = "true" ]; then
    echo "🚀 Starting uwsgi in debug mode..."
    uwsgi_file="/app/docker/uwsgi.debug.ini"
elif [ "$DISPATCHARR_ENV" = "modular" ]; then
    echo "🚀 Starting uwsgi in modular mode..."
    uwsgi_file="/app/docker/uwsgi.modular.ini"
else
    echo "🚀 Starting uwsgi in production mode..."
    uwsgi_file="/app/docker/uwsgi.ini"
fi

uwsgi_args="--ini $uwsgi_file"

if [ "$DISPATCHARR_DEBUG" != "true" ]; then
    uwsgi_args+=" --disable-logging"
fi

DISPATCHARR_NOFILE="${DISPATCHARR_NOFILE:-65536}"
nice -n "$UWSGI_NICE_LEVEL" su - "$POSTGRES_USER" -c "ulimit -n $DISPATCHARR_NOFILE 2>/dev/null || true; cd /app && exec $VIRTUAL_ENV/bin/uwsgi $uwsgi_args" & uwsgi_pid=$!
echo "✅ uwsgi started with PID $uwsgi_pid (nice $UWSGI_NICE_LEVEL, nofile $DISPATCHARR_NOFILE)"
pids+=("$uwsgi_pid"); pid_names[$uwsgi_pid]="uwsgi"

echo "⏳ Waiting for services to fully initialize before hardware check..."
sleep 5

echo "🔍 Running hardware acceleration check..."
. /app/docker/init/04-check-hwaccel.sh

if [ ${#pids[@]} -gt 0 ]; then
    echo "⏳ Dispatcharr is running. Monitoring processes..."
    set +e
    while kill -0 "${pids[@]}" 2>/dev/null; do
        sleep 1
    done

    if ! $_cleanup_done; then
        log_line ERROR "🚨 One of the processes exited unexpectedly! Checking which one..."

        for pid in "${pids[@]}"; do
            if ! kill -0 "$pid" 2>/dev/null; then
                process_name=${pid_names[$pid]:-unknown}
                log_line ERROR "❌ Process $process_name (PID: $pid) has exited!"
            fi
        done
    fi
else
    log_line ERROR "❌ No processes started. Exiting."
    exit 1
fi

cleanup
