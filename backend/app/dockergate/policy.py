"""What the api and worker may ask Docker to do. Pure functions: no I/O except looking for symlinks.

Every request is rebuilt from the values checked here and never passed through, so a field this file doesn't
know, or a spelling Docker reads differently than we do, can't get past it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.agent.services import CAPABILITIES, MEMORY_RANGE_MB, relay_body
from app.egress.policy import clean_host

MB = 1024 * 1024
CONTAINER_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
FULL_ID = re.compile(r"[a-f0-9]{64}")
IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,299}")
CONTAINER_NAME = re.compile(r"mpm-(sandbox|service|relay)-[A-Za-z0-9_.-]{1,100}")
LABEL_VALUE = re.compile(r"[A-Za-z0-9_.-]{1,128}")
LOOPBACK_HOST = re.compile(r"[a-z0-9_-]{1,64}:127\.0\.0\.1")
LABELS = {"mpm.session", "mpm.purpose", "mpm.role", "mpm.layout", "mpm.env", "mpm.service"}
LOG_CONFIG = {"Type": "json-file", "Config": {"max-size": "5m", "max-file": "1"}}
# The folder of the projects folder a sandbox mounts. Set here, never by the caller; see check_before_start.
BIND_LABEL = "mpm.bind"
# Installs made before containers carried an install label are all called this.
DEFAULT_INSTALL = "mpm"


class Refused(Exception):
    """The request isn't something MPM needs. The message goes to the caller and the gate's log."""


@dataclass(frozen=True)
class GateConfig:
    install: str  # tells this MPM's containers from those of another MPM on the same Docker
    workspaces_volume: str
    sandbox_network: str
    host_projects_dir: str = ""  # as Docker sees it
    projects_dir: Path | None = None  # the same folder as the gate sees it, read-only
    max_cpus: float = 2.0
    max_memory_mb: int = 4096
    egress_volume: str = ""  # holds the socket of the network proxy; only relays mount it
    egress_image: str = ""


def _fields(value: Any, allowed: set[str], required: set[str], what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise Refused(f"{what} must be an object")
    if unknown := set(value) - allowed:
        raise Refused(f"{what}: {', '.join(sorted(unknown))} not allowed")
    if missing := required - set(value):
        raise Refused(f"{what}: {', '.join(sorted(missing))} missing")
    return value


def _strings(value: Any, what: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise Refused(f"{what} must be a list of strings")
    return list(value)


def _number(value: Any, maximum: int, what: str) -> int:
    if type(value) is not int or not 0 < value <= maximum:  # 0 means "no limit" to Docker; True is an int in Python
        raise Refused(f"{what} must be between 1 and {maximum}")
    return value


def _exactly(value: Any, expected: Any, what: str) -> Any:
    if value != expected or type(value) is not type(expected):
        raise Refused(f"{what} must be {expected!r}")
    return expected


def _match(pattern: re.Pattern[str], value: Any, what: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise Refused(f"{what} is not valid")
    return value


def _flag(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise Refused(f"{what} must be true or false")
    return value


# ---------------------------------------------------------------- ownership


def owned(inspect: dict[str, Any], config: GateConfig) -> bool:
    return owned_labels((inspect.get("Config") or {}).get("Labels"), config)


def owned_labels(labels: dict[str, str] | None, config: GateConfig) -> bool:
    labels = labels or {}
    return bool(labels.get("mpm.session")) and labels.get("mpm.install", DEFAULT_INSTALL) == config.install


# ---------------------------------------------------------------- creating containers


def service_target(body: Any) -> str | None:
    """The id of the sandbox a service wants to join; the caller looks it up for create_body."""
    host = body.get("HostConfig") if isinstance(body, dict) else None
    mode = host.get("NetworkMode") if isinstance(host, dict) else None
    if isinstance(mode, str) and mode.startswith("container:"):
        return _match(FULL_ID, mode.removeprefix("container:"), "NetworkMode")
    return None


def create_body(body: Any, config: GateConfig, target: dict[str, Any] | None = None) -> dict[str, Any]:
    """The request to send to Docker for a container MPM wants to create."""
    labels = body.get("Labels") if isinstance(body, dict) else None
    role = labels.get("mpm.role") if isinstance(labels, dict) else None
    if role == "sandbox":
        return _sandbox(body, config)
    if role == "service":
        return _service(body, config, target)
    if role == "relay":
        return _relay(body, config, target)
    raise Refused("only sandboxes, their services and relays can be created")


def _labels(value: Any, config: GateConfig) -> dict[str, str]:
    labels = _fields(value, LABELS, {"mpm.session", "mpm.purpose", "mpm.role"}, "Labels")
    return {**{k: _match(LABEL_VALUE, v, f"label {k}") for k, v in labels.items()}, "mpm.install": config.install}


def _sandbox(body: Any, config: GateConfig) -> dict[str, Any]:
    keys = {"Image", "Entrypoint", "Cmd", "User", "Env", "Labels", "HostConfig"}
    body = _fields(body, keys, keys, "sandbox")
    required = {"Mounts", "NanoCpus", "Memory", "PidsLimit", "NetworkMode", "SecurityOpt", "CapDrop", "Init"}
    host = _fields(body["HostConfig"], required | {"ExtraHosts"}, required, "HostConfig")
    if host["NetworkMode"] not in (config.sandbox_network, "none"):
        raise Refused("NetworkMode must be the sandbox network or none")
    if not isinstance(host["Mounts"], list) or len(host["Mounts"]) > 2:
        raise Refused("Mounts: at most the worktree and the git folder")
    mounts = [mount(m, config) for m in host["Mounts"]]
    binds = [_bind_path(m["Source"], config) for m in mounts if m["Type"] == "bind"]
    if len(binds) > 1:
        raise Refused("Mounts: at most one project folder")
    labels = {**_labels(body["Labels"], config), **({BIND_LABEL: binds[0]} if binds else {})}
    out_host: dict[str, Any] = {
        "Mounts": mounts,
        "NanoCpus": _number(host["NanoCpus"], int(config.max_cpus * 1e9), "NanoCpus"),
        "Memory": _number(host["Memory"], config.max_memory_mb * MB, "Memory"),
        "PidsLimit": _number(host["PidsLimit"], 1024, "PidsLimit"),
        "NetworkMode": host["NetworkMode"],
        "SecurityOpt": _exactly(host["SecurityOpt"], ["no-new-privileges"], "SecurityOpt"),
        "CapDrop": _exactly(host["CapDrop"], ["ALL"], "CapDrop"),
        "Init": _exactly(host["Init"], True, "Init"),
    }
    if "ExtraHosts" in host:
        out_host["ExtraHosts"] = [_match(LOOPBACK_HOST, h, "ExtraHosts") for h in _strings(host["ExtraHosts"], "ExtraHosts")]
    return {
        "Image": _match(IMAGE, body["Image"], "Image"),
        "Entrypoint": _exactly(body["Entrypoint"], ["sleep"], "Entrypoint"),
        "Cmd": _exactly(body["Cmd"], ["infinity"], "Cmd"),
        "User": _exactly(body["User"], "1000:1000", "User"),
        "Env": _strings(body["Env"], "Env"),
        "Labels": labels,
        "HostConfig": out_host,
    }


def _own_sandbox(body: Any, labels: dict[str, str], config: GateConfig, target: dict[str, Any] | None) -> str:
    sandbox_id = service_target(body)
    joined = ((target or {}).get("Config") or {}).get("Labels") or {}
    if (
        sandbox_id is None
        or target is None
        or target.get("Id") != sandbox_id
        or not owned(target, config)
        or joined.get("mpm.role") != "sandbox"
        or any(joined.get(k) != labels[k] for k in ("mpm.session", "mpm.purpose"))
    ):
        raise Refused("a service can only join the network of its own session's sandbox")
    return sandbox_id


def _relay(body: Any, config: GateConfig, target: dict[str, Any] | None) -> dict[str, Any]:
    """Always the same container apart from the session and the extra hosts, so it is compared as a whole."""
    if not config.egress_volume:
        raise Refused("no network proxy is configured")
    labels = _labels(body.get("Labels"), config)
    sandbox_id = _own_sandbox(body, labels, config, target)
    prefix = "MPM_EGRESS_ALLOW="
    try:
        allow = [clean_host(h) for h in json.loads(next(v for v in _strings(body.get("Env"), "Env") if v.startswith(prefix))[len(prefix) :])]
    except (StopIteration, ValueError, TypeError, RecursionError) as exc:
        raise Refused("relay: Env is not valid") from exc
    given = {k: v for k, v in labels.items() if k != "mpm.install"}
    expected = relay_body(sandbox_id, given, image=config.egress_image, volume=config.egress_volume, allow=allow)
    if body != expected:
        raise Refused("relay: not the container MPM uses")
    return {**expected, "Labels": labels}


def _service(body: Any, config: GateConfig, target: dict[str, Any] | None) -> dict[str, Any]:
    """A database starts as root, so it gets no files from the machine, and only its own sandbox's network."""
    keys = {"Image", "Env", "Labels", "HostConfig"}
    body = _fields(body, keys, keys, "service")
    required = {"NetworkMode", "Memory", "NanoCpus", "PidsLimit", "CapDrop", "CapAdd", "SecurityOpt", "LogConfig"}
    host = _fields(body["HostConfig"], required, required, "HostConfig")
    labels = _labels(body["Labels"], config)
    sandbox_id = _own_sandbox(body, labels, config, target)
    if set(_strings(host["CapAdd"], "CapAdd")) - set(CAPABILITIES):
        raise Refused("CapAdd: more than a database needs")
    return {
        "Image": _match(IMAGE, body["Image"], "Image"),
        "Env": _strings(body["Env"], "Env"),
        "Labels": labels,
        "HostConfig": {
            "NetworkMode": f"container:{sandbox_id}",
            "Memory": _number(host["Memory"], MEMORY_RANGE_MB[1] * MB, "Memory"),
            "NanoCpus": _number(host["NanoCpus"], int(1e9), "NanoCpus"),
            "PidsLimit": _number(host["PidsLimit"], 512, "PidsLimit"),
            "CapDrop": _exactly(host["CapDrop"], ["ALL"], "CapDrop"),
            "CapAdd": list(host["CapAdd"]),
            "SecurityOpt": _exactly(host["SecurityOpt"], ["no-new-privileges"], "SecurityOpt"),
            "LogConfig": _exactly(host["LogConfig"], LOG_CONFIG, "LogConfig"),
        },
    }


# ---------------------------------------------------------------- mounts


def mount(value: Any, config: GateConfig) -> dict[str, Any]:
    """A worktree (read-write), or a repository's git folder (read-only). Never anything else on the machine."""
    m = _fields(value, {"Type", "Source", "Target", "VolumeOptions", "ReadOnly"}, {"Type", "Source", "Target"}, "mount")
    target, read_only = m["Target"], _flag(m.get("ReadOnly", False), "ReadOnly")
    if not isinstance(target, str) or not target.startswith("/") or "\0" in target:
        raise Refused("mount: Target must be an absolute path")
    out: dict[str, Any] = {"Type": m["Type"], "Source": m["Source"], "Target": target}
    if m["Type"] == "volume":
        _exactly(m["Source"], config.workspaces_volume, "mount Source")
        options = _fields(m.get("VolumeOptions"), {"Subpath"}, {"Subpath"}, "VolumeOptions")
        parts = _relative(options["Subpath"])
        if not read_only and (parts[0] != "worktrees" or len(parts) < 2):
            raise Refused("mount: only a session's worktree can be writable")
        out["VolumeOptions"] = {"Subpath": "/".join(parts)}
    elif m["Type"] == "bind":
        if "VolumeOptions" in m:
            raise Refused("mount: VolumeOptions not allowed for a bind")
        if not read_only:
            raise Refused("mount: the projects folder can only be mounted read-only")
        _check_folder(_bind_path(m["Source"], config), config)
    else:
        raise Refused("mount: Type must be volume or bind")
    if read_only:
        out["ReadOnly"] = True
    return out


def _relative(value: Any) -> list[str]:
    """Path segments with nothing that could lead elsewhere (backslash: the host may be Windows)."""
    if not isinstance(value, str) or "\\" in value or "\0" in value:
        raise Refused("mount: not a valid path")
    parts = value.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise Refused("mount: not a valid path")
    return parts


def _bind_path(source: Any, config: GateConfig) -> str:
    """The folder to mount, relative to the projects folder."""
    root = config.host_projects_dir.rstrip("/\\")
    if not root or not isinstance(source, str) or not source.startswith(root + "/"):
        raise Refused("mount: only folders inside the projects folder")
    return "/".join(_relative(source[len(root) + 1 :]))


def _check_folder(relative: str, config: GateConfig) -> None:
    """The worker can write to the projects folder, and Docker would follow a symlink it put there to anywhere
    on the machine, so none is accepted. MPM itself always sends paths with symlinks already resolved."""
    path = config.projects_dir
    if path is None:
        raise Refused("mount: no projects folder is configured")
    for part in _relative(relative):
        path = path / part
        if path.is_symlink():
            raise Refused("mount: the path goes through a symlink")
    if not path.is_dir():
        raise Refused("mount: no such folder in the projects folder")


def check_before_start(inspect: dict[str, Any], config: GateConfig) -> None:
    """Docker resolves bind sources when a container starts, so look again: the folder may have been swapped.

    From our label, not from the container's mounts: Docker Desktop stores Windows paths in another form.
    """
    relative = ((inspect.get("Config") or {}).get("Labels") or {}).get(BIND_LABEL)
    if relative is not None:
        _check_folder(relative, config)


# ---------------------------------------------------------------- everything else


def exec_body(body: Any) -> dict[str, Any]:
    keys = {"Cmd", "AttachStdout", "AttachStderr", "Tty", "Env", "WorkingDir"}
    body = _fields(body, keys, {"Cmd"}, "exec")  # no User (root) and no Privileged
    out: dict[str, Any] = {"Cmd": _strings(body["Cmd"], "Cmd")}
    for key in ("AttachStdout", "AttachStderr", "Tty"):
        if key in body:
            out[key] = _flag(body[key], key)
    if "Env" in body:
        out["Env"] = _strings(body["Env"], "Env")
    if "WorkingDir" in body:
        if not isinstance(body["WorkingDir"], str):
            raise Refused("WorkingDir must be a path")
        out["WorkingDir"] = body["WorkingDir"]
    return out


def exec_start_body(body: Any) -> dict[str, Any]:
    body = _fields(body, {"Detach", "Tty"}, {"Detach", "Tty"}, "exec start")
    return {key: _flag(body[key], key) for key in ("Detach", "Tty")}


def query(params: Any, allowed: dict[str, re.Pattern[str]]) -> dict[str, str]:
    """Query parameters by name and pattern; anything else is refused."""
    out: dict[str, str] = {}
    for key, value in params:
        if key not in allowed or key in out:
            raise Refused(f"parameter {key} not allowed")
        out[key] = _match(allowed[key], value, f"parameter {key}")
    return out
