#!/bin/bash

python manage.py collectstatic --noinput
python manage.py migrate --noinput

cleanup() {
    echo "🔥 Cleanup triggered! Stopping services..."
    for pid in "${pids[@]}"; do
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            echo "⛔ Stopping process (PID: $pid)..."
            kill -TERM "$pid" 2>/dev/null
        else
            echo "✅ Process (PID: $pid) already stopped."
        fi
    done
    wait
}

trap cleanup TERM INT

pids=()

GUNICORN_PORT=9191

if [ "$DISPATCHARR_ENV" = "dev" ]; then
    echo "🚀 Development Mode - Setting up Frontend..."
    GUNICORN_PORT=5656

    apt-get update && apt-get install -y nodejs

    cd /app/frontend && npm install
    cd /app

    echo "🚀 Starting React Dev Server..."
    cd /app/frontend
    PORT=9191 ./node_modules/pm2/bin/pm2 --name test start npm -- start
    ./node_modules/pm2/bin/pm2 logs &
    react_pid=$!
    echo "✅ React started with PID $react_pid"
    pids+=("$react_pid")
    cd /app
fi

if [ "$DISPATCHARR_ENV" = "dev" ] || [ "$DISPATCHARR_ENV" = "aio" ]; then
    echo "🚀 Running Redis and Celery for '$DISPATCHARR_ENV'..."

    echo "🚀 Starting Redis..."
    redis-server --daemonize no &
    sleep 1
    redis_pid=$(pgrep -x redis-server)
    if [ -n "$redis_pid" ]; then
        echo "✅ Redis started with PID $redis_pid"
        pids+=("$redis_pid")
    else
        echo "❌ Redis failed to start!"
    fi

    echo "🚀 Starting Celery..."
    celery -A dispatcharr worker -Q celery,plugins -l info &
    celery_pid=$!
    echo "✅ Celery started with PID $celery_pid"
    pids+=("$celery_pid")
fi

echo "🚀 Starting Gunicorn..."
gunicorn --workers=4 --worker-class=gevent --timeout=300 --bind 0.0.0.0:${GUNICORN_PORT} dispatcharr.wsgi:application &
gunicorn_pid=$!
echo "✅ Gunicorn started with PID $gunicorn_pid"
pids+=("$gunicorn_pid")

echo "📝 Process PIDs: ${pids[*]}"

if [ ${#pids[@]} -gt 0 ]; then
    echo "⏳ Waiting for processes to exit..."
    ps -aux | grep -E 'redis-server|celery|gunicorn|npm'
    wait -n "${pids[@]}"
    echo "🚨 One of the processes exited! Checking which one..."

    for pid in "${pids[@]}"; do
        if ! kill -0 "$pid" 2>/dev/null; then
            process_name=$(ps -p "$pid" -o comm=)
            echo "❌ Process $process_name (PID: $pid) has exited!"
        fi
    done
else
    echo "❌ No processes started. Exiting."
    exit 1
fi

cleanup
