"""Services a project's tests need (a database, a cache), run as containers next to the session's sandbox.

They join the sandbox's network namespace, like containers in a Kubernetes pod: the tests reach them on
localhost, other sessions can't reach them at all, and it works with the sandbox's network switched off.
This module holds the settings, presets and container definitions; sandbox.py starts and stops them.

The credentials here are throwaway values for a database that only this session can reach, not secrets.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote

from app import egress

MAX_SERVICES = 4
DEFAULT_MEMORY_MB = 512
MEMORY_RANGE_MB = (64, 4096)
MAX_TOTAL_MEMORY_MB = 4096
KEYS = {"name", "image", "port", "env", "health", "memory_mb"}

_NAME = re.compile(r"[a-z][a-z0-9_-]{0,30}")
_IMAGE = re.compile(r"[a-z0-9][a-z0-9._:/-]*(?::[A-Za-z0-9_][A-Za-z0-9._-]*)?(?:@sha256:[a-f0-9]{64})?")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# The entrypoints of the official database images start as root, prepare the data folder and drop to their own user.
CAPABILITIES = ["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"]

# The health checks use 127.0.0.1 on purpose: while these images initialise, a temporary server already answers on
# the local socket, and is then restarted under whoever connected too early.
PRESETS: dict[str, dict[str, Any]] = {
    "postgres": {"port": 5432, "env": {"POSTGRES_PASSWORD": "mpm"}, "health": "pg_isready -h 127.0.0.1"},
    "mysql": {"port": 3306, "env": {"MYSQL_ROOT_PASSWORD": "mpm", "MYSQL_DATABASE": "app"},
              "health": "mysqladmin ping -h 127.0.0.1 --silent"},
    "mariadb": {"port": 3306, "env": {"MARIADB_ROOT_PASSWORD": "mpm", "MARIADB_DATABASE": "app"},
                "health": "mariadb-admin ping -h 127.0.0.1 --silent"},
    "redis": {"port": 6379, "env": {}, "health": "redis-cli -h 127.0.0.1 ping"},
    "mongo": {"port": 27017, "env": {}, "health": None},
}  # fmt: skip
_RANDOM_ROOT = ("ALLOW_EMPTY_PASSWORD", "RANDOM_ROOT_PASSWORD")


class ServiceConfigError(ValueError):
    pass


def kind_of(image: str) -> str | None:
    """The preset for an image: 'postgres' for postgres:16, docker.io/library/postgres:16."""
    base = image.split("@", 1)[0].rsplit("/", 1)[-1].split(":", 1)[0]
    return base if base in PRESETS else None


def clean_services(raw: Any) -> list[dict[str, Any]]:
    """Validate the `services` project setting and fill in preset values."""
    if not isinstance(raw, list):
        raise ServiceConfigError("services must be a list.")
    if len(raw) > MAX_SERVICES:
        raise ServiceConfigError(f"At most {MAX_SERVICES} services per project.")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ServiceConfigError("Each service needs a name and an image.")
        unknown = set(item) - KEYS
        if unknown:
            raise ServiceConfigError(f"Unknown service settings: {', '.join(sorted(map(str, unknown)))}.")
        image = str(item.get("image") or "").strip()
        if len(image) > 300 or not _IMAGE.fullmatch(image):
            raise ServiceConfigError(f"{image or '(empty)'} is not a valid image name (example: postgres:16-alpine).")
        preset = PRESETS.get(kind_of(image) or "", {})
        name = str(item.get("name") or kind_of(image) or "").strip()
        if not _NAME.fullmatch(name) or name == "localhost":
            raise ServiceConfigError(f"Service name {name!r} must be lowercase letters, digits, - and _, starting with a letter.")
        port = _integer(item.get("port") or preset.get("port"), f"{name}: give the port it listens on.")
        if not 1 <= port <= 65535:
            raise ServiceConfigError(f"{name}: port must be between 1 and 65535.")
        if port == egress.PORT:
            raise ServiceConfigError(f"{name}: port {port} is used by MPM's own network proxy.")
        memory = _integer(item.get("memory_mb") or DEFAULT_MEMORY_MB, f"{name}: memory_mb must be a whole number.")
        if not MEMORY_RANGE_MB[0] <= memory <= MEMORY_RANGE_MB[1]:
            raise ServiceConfigError(f"{name}: memory_mb must be between {MEMORY_RANGE_MB[0]} and {MEMORY_RANGE_MB[1]}.")
        env_raw = item.get("env") or {}
        if not isinstance(env_raw, dict) or not all(_ENV_NAME.fullmatch(str(k)) for k in env_raw):
            raise ServiceConfigError(f"{name}: env must be an object of NAME: value.")
        env = {str(k): str(v) for k, v in env_raw.items()}
        for key, value in (preset.get("env") or {}).items():
            # mysql and mariadb accept other ways to set up the root account; don't add a second one.
            if key.endswith("ROOT_PASSWORD") and any(k.endswith(_RANDOM_ROOT) for k in env):
                continue
            env.setdefault(key, value)
        health = str(item.get("health") or preset.get("health") or "").strip()[:1000]
        out.append({"name": name, "image": image, "port": port, "env": env, "health": health or None, "memory_mb": memory})
    for field, label in (("name", "name"), ("port", "port")):
        values = [s[field] for s in out]
        for value in values:
            if values.count(value) > 1:
                raise ServiceConfigError(f"Two services use the {label} {value}. They share one network, so each needs its own.")
    total = sum(s["memory_mb"] for s in out)
    if total > MAX_TOTAL_MEMORY_MB:
        raise ServiceConfigError(f"The services need {total} MB together; the limit is {MAX_TOTAL_MEMORY_MB} MB.")
    return out


def _integer(value: Any, message: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ServiceConfigError(message) from exc


def connection_env(services: list[dict[str, Any]]) -> dict[str, str]:
    """Variables that tell the tests where the services are. The first SQL database gets DATABASE_URL."""
    out: dict[str, str] = {}
    for service in services:
        kind, env, port = kind_of(service["image"]), service.get("env") or {}, service["port"]
        if kind == "postgres":
            user = env.get("POSTGRES_USER") or "postgres"
            password, database = env.get("POSTGRES_PASSWORD", ""), env.get("POSTGRES_DB") or user
            found = {"DATABASE_URL": _url("postgresql", user, password, port, database), "PGHOST": "127.0.0.1",
                     "PGPORT": str(port), "PGUSER": user, "PGPASSWORD": password, "PGDATABASE": database}  # fmt: skip
        elif kind in ("mysql", "mariadb"):
            def get(key: str, env: dict = env, prefix: str = kind.upper()) -> str:
                return env.get(f"{prefix}_{key}") or env.get(f"MYSQL_{key}") or ""

            user = get("USER") or "root"
            password = get("PASSWORD") if get("USER") else get("ROOT_PASSWORD")
            found = {"DATABASE_URL": _url("mysql", user, password, port, get("DATABASE"))}
        elif kind == "redis":
            found = {"REDIS_URL": f"redis://127.0.0.1:{port}/0"}
        elif kind == "mongo":
            user, password = env.get("MONGO_INITDB_ROOT_USERNAME", ""), env.get("MONGO_INITDB_ROOT_PASSWORD", "")
            url = _url("mongodb", user, password, port, "")
            found = {"MONGODB_URI": url, "MONGO_URL": url}
        else:
            found = {}
        for key, value in found.items():
            out.setdefault(key, value)
    return out


def _url(scheme: str, user: str, password: str, port: int, database: str) -> str:
    login = quote(user, safe="") + (f":{quote(password, safe='')}" if password else "")
    return f"{scheme}://{login + '@' if login else ''}127.0.0.1:{port}/{quote(database, safe='')}"


def container_body(service: dict[str, Any], sandbox_id: str, labels: dict[str, str]) -> dict[str, Any]:
    return {
        "Image": service["image"],
        "Env": [f"{k}={v}" for k, v in (service.get("env") or {}).items()],
        "Labels": {**labels, "mpm.role": "service", "mpm.service": service["name"]},
        "HostConfig": {
            "NetworkMode": f"container:{sandbox_id}",
            "Memory": service["memory_mb"] * 1024 * 1024,
            "NanoCpus": int(1e9),
            "PidsLimit": 512,
            "CapDrop": ["ALL"],
            "CapAdd": CAPABILITIES,
            "SecurityOpt": ["no-new-privileges"],
            "LogConfig": {"Type": "json-file", "Config": {"max-size": "5m", "max-file": "1"}},
        },
    }


def relay_body(sandbox_id: str, labels: dict[str, str], *, image: str, volume: str, allow: list[str]) -> dict[str, Any]:
    """The relay that gives a sandbox without a network access to package sites (app/egress)."""
    return {
        "Image": image,
        "Cmd": ["python", "-m", "app.egress.relay"],
        "User": "1000:1000",
        "Env": [f"MPM_EGRESS_SESSION={labels['mpm.session']}", f"MPM_EGRESS_ALLOW={json.dumps(allow)}"],
        "Labels": {**labels, "mpm.role": "relay"},
        "HostConfig": {
            "NetworkMode": f"container:{sandbox_id}",
            "Mounts": [{"Type": "volume", "Source": volume, "Target": "/egress", "ReadOnly": True}],
            "ReadonlyRootfs": True,
            "Memory": 128 * 1024 * 1024,
            "NanoCpus": int(5e8),
            "PidsLimit": 64,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges"],
            "LogConfig": {"Type": "json-file", "Config": {"max-size": "1m", "max-file": "1"}},
        },
    }
