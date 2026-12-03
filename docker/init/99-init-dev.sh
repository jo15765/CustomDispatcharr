#!/bin/bash

if [ ! -e "/tmp/init" ]; then
    echo "🚀 Development Mode - Setting up Frontend..."

    if ! command -v node 2>&1 >/dev/null
    then
        echo "=== setting up nodejs ==="
        curl -sL https://deb.nodesource.com/setup_24.x -o /tmp/nodesource_setup.sh
        bash /tmp/nodesource_setup.sh
        apt-get update
        apt-get install -y --no-install-recommends \
            nodejs
    fi

    cd /app/frontend && npm install
    chown -R "$PUID:$PGID" /app/frontend/node_modules \
        /app/frontend/package-lock.json /app/frontend/package.json 2>/dev/null || true
    cd /app && uv sync --python $UV_PROJECT_ENVIRONMENT/bin/python --no-install-project --no-dev

    if [ "$DISPATCHARR_DEBUG" = "true" ]; then
        echo "=== setting up debugpy ==="
        uv pip install --python $UV_PROJECT_ENVIRONMENT/bin/python debugpy
    fi

    if [[ "$DISPATCHARR_ENV" = "dev" ]]; then
        touch /tmp/init
    fi
else
    echo "Development mode initialization already done. Skipping dev setup."
fi
