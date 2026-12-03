ARG REPO_OWNER=dispatcharr
ARG REPO_NAME=dispatcharr
ARG BASE_TAG=base


FROM node:26 AS frontend-builder

WORKDIR /app/frontend
COPY ./frontend /app/frontend
RUN rm -rf node_modules || true; \
    npm install --no-audit --progress=false;
RUN    npm run build && \
    rm -rf node_modules .cache

ARG REPO_OWNER
ARG REPO_NAME
ARG BASE_TAG

FROM ghcr.io/${REPO_OWNER}/${REPO_NAME}:${BASE_TAG} AS final
ENV VIRTUAL_ENV=/dispatcharrpy
ENV PATH="$VIRTUAL_ENV/bin:$PATH"
WORKDIR /app

RUN uv pip install --python /dispatcharrpy/bin/python --no-cache \
    "Django==6.1.4" \
    "lxml==6.2.1" \
    "packaging==26.4" \
    "rapidfuzz==3.14.7" \
    "django-celery-beat @ https://github.com/celery/django-celery-beat/archive/6ede9ff8f0a6b051240d897c1a613b8be0d2b7e7.tar.gz"

COPY . /app
COPY ./docker/nginx.conf /etc/nginx/sites-enabled/default
RUN for f in /app/docker/entrypoint*.sh; do \
    if [ -f "$f" ]; then \
    sed -i 's/\r$//' "$f" && chmod +x "$f"; \
    fi; \
    done
RUN rm -rf /app/frontend
COPY --from=frontend-builder /app/frontend/dist /app/frontend/dist

ARG TIMESTAMP

RUN if [ -n "$TIMESTAMP" ]; then \
    echo "Updating timestamp to ${TIMESTAMP} in version.py" && \
    sed -i "s|__timestamp__ = None.*|__timestamp__ = '${TIMESTAMP}'    # Set during CI/CD build process|" /app/version.py && \
    cat /app/version.py; \
    fi

ENTRYPOINT ["/app/docker/entrypoint.sh"]