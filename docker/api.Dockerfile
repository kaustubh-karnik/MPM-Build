# MPM API + worker image (same image, different command).
# Build context: repository root.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MPM_DATA_DIR=/data

# git: clone/commit/push. nodejs/npm: JS projects' tests when the local sandbox driver is used.
# ripgrep: fast code search for the agent's tools.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates curl nodejs npm ripgrep \
    && rm -rf /var/lib/apt/lists/* \
    # Bind-mounted repos are owned by the host user; don't let git refuse them.
    && git config --system --add safe.directory '*'

RUN useradd --create-home --uid 1000 mpm \
    && mkdir -p /data /workspaces /projects /app \
    && chown -R mpm:mpm /data /workspaces /app

WORKDIR /app/backend

COPY backend/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt

COPY --chown=mpm:mpm backend/ ./

USER mpm
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8000/healthz || exit 1

# --proxy-headers: trust X-Forwarded-* from the web proxy / Caddy for client IPs.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
