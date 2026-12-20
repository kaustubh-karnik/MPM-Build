# MPM sandbox: where the agent's commands (tests, builds, installs) run.
# One container per session; it mounts the session worktree and holds no secrets.
# Projects can use their own image instead (Project settings → Sandbox image).
#
#   docker compose --profile build build sandbox-image     (make sandbox-image)
FROM node:25-bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_BREAK_SYSTEM_PACKAGES=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CI=1

# Toolchains for the common cases (Python, Node, Go) plus build tools for native
# dependencies. procps provides pkill/ps; util-linux provides setsid (used to kill
# whole command trees on cancel).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash ca-certificates curl git ripgrep procps util-linux build-essential pkg-config \
        python3 python3-pip python3-venv python3-dev python-is-python3 golang-go jq unzip \
    && rm -rf /var/lib/apt/lists/* \
    && pip3 install --no-cache-dir uv pytest \
    && corepack enable \
    && git config --system --add safe.directory '*'

# The node image already has uid 1000 ("node"); MPM's API image uses the same uid, so
# files the agent writes are owned consistently. Give it a writable home and caches.
RUN usermod -l mpm -d /home/mpm -m node && groupmod -n mpm node \
    && mkdir -p /home/mpm/.cache /home/mpm/.npm && chown -R mpm:mpm /home/mpm

USER mpm
ENV HOME=/home/mpm \
    PATH=/home/mpm/.local/bin:$PATH \
    npm_config_cache=/home/mpm/.npm
WORKDIR /home/mpm
CMD ["sleep", "infinity"]
