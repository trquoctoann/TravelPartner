# Multi-stage non-root production image for TravelPartner backend (API, worker, and Alembic CLI).
# Build context must be ./backend:
#   docker build -t travel-partner-backend:local ./backend

ARG PYTHON_IMAGE=python:3.14.3-slim-trixie@sha256:5e59aae31ff0e87511226be8e2b94d78c58f05216efda3b07dbbed938ec8583b
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.10.9@sha256:10902f58a1606787602f303954cea099626a4adb02acbac4c69920fe9d278f82

FROM ${UV_IMAGE} AS uv-bin

FROM ${PYTHON_IMAGE} AS builder

COPY --from=uv-bin /uv /usr/local/bin/uv

# Pin uv strictly to the digest-pinned system CPython 3.14.3 binary so /app/.venv links cleanly
# in the runtime stage without downloading a separate managed interpreter.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON_PREFERENCE=only-system

WORKDIR /app

# Install locked runtime dependencies first for reproducible layer caching.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-install-project

# Install the TravelPartner package non-editably into /app/.venv without dev or test tooling.
COPY src ./src
RUN uv sync --locked --no-dev --no-editable


FROM ${PYTHON_IMAGE} AS runtime

LABEL org.opencontainers.image.title="TravelPartner Backend" \
      org.opencontainers.image.description="Non-root Python 3.14 backend image for TravelPartner API, worker, and Alembic migrations." \
      org.opencontainers.image.source="https://github.com/trquoctoann/TravelPartner"

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TP_HTTP_HOST=0.0.0.0 \
    TP_HTTP_PORT=8000 \
    TP_STORAGE_LOCAL_ROOT=/var/lib/travel-partner/objects

# Create an explicit non-root user/group. Application code stays root-owned (read-only to uid 10001),
# while runtime storage and optional log directories are writable by uid 10001.
RUN groupadd --gid 10001 travelpartner \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin travelpartner \
    && mkdir -p /app /var/lib/travel-partner/objects /var/log/travel-partner \
    && chown -R 10001:10001 /var/lib/travel-partner /var/log/travel-partner

WORKDIR /app

COPY --from=builder --chown=root:root /app/.venv /app/.venv
COPY --chown=root:root alembic.ini ./alembic.ini
COPY --chown=root:root migrations ./migrations

USER 10001:10001

EXPOSE 8000

# Probe /health/live only (never DB/external dependencies) using the first configured trusted host
# so the check also succeeds in staging/production when loopback is excluded from TP_TRUSTED_HOSTS.
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import json, os, urllib.request; raw = os.environ.get('TP_TRUSTED_HOSTS', '').strip(); hosts = json.loads(raw) if raw.startswith('[') else [h.strip() for h in raw.split(',') if h.strip()]; host = hosts[0] if hosts else '127.0.0.1'; port = os.environ.get('TP_HTTP_PORT', '8000'); req = urllib.request.Request(f'http://127.0.0.1:{port}/health/live', headers={'Host': host}); resp = urllib.request.urlopen(req, timeout=2); status = resp.status; resp.close(); raise SystemExit(0 if status == 200 else 1)"]

CMD ["travel-partner-api"]
