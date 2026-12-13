"""Where agent commands run.

- DockerSandbox: one container per session (MPM's sandbox image or the project's own),
  non-root, CPU/memory/pid limits, optional network limits, talking to Docker through the
  Engine API (normally the Docker gate, app/dockergate, which must allow whatever is sent here). The container mounts the workspaces
  folder and the projects folder at the same paths the worker sees, so file tools
  (which run in the worker) and commands (which run in the container) see the same files.
- LocalSandbox: a subprocess on this machine. No isolation; used for local development
  or when Docker isn't available, and labelled as such in the UI.

Neither ever receives MPM's secrets: the environment is built from an allowlist.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx

from app import egress
from app.agent import services as svc
from app.core.settings import get_mpm_settings

OutputHandler = Callable[[str], "Awaitable[None] | None"]
CancelCheck = Callable[[], "Awaitable[bool]"]

DEFAULT_TIMEOUT_SECONDS = 600
MAX_OUTPUT_CHARS = 200_000
CANCEL_POLL_SECONDS = 1.0
LOG_POLL_SECONDS = 5.0  # after the live stream is lost: how often to read new output from the exec's log file
KILL_GRACE_SECONDS = 3.0
PULL_TIMEOUT_SECONDS = 1200
SERVICE_READY_SECONDS = 120
SERVICE_POLL_SECONDS = 0.5
# Images built on this machine, never in a registry: a pull would fetch whatever a stranger published under the name.
LOCAL_IMAGE_PREFIXES = ("mpm-sandbox", "mpm-env-", "mpm-api")

# Variables a build or test may legitimately need. Everything else (API keys, tokens,
# MPM_*, database URLs) stays out of the sandbox.
_ENV_ALLOWLIST = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TERM", "TZ",
    "TMP", "TEMP", "TMPDIR", "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "WINDIR",
    "APPDATA", "LOCALAPPDATA", "USERPROFILE", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "COMMONPROGRAMFILES", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS",
    "JAVA_HOME", "GOPATH", "GOROOT", "CARGO_HOME", "RUSTUP_HOME", "NVM_DIR", "PYENV_ROOT",
}  # fmt: skip
_ENV_PREFIX_ALLOWLIST = ("LC_",)
_FORCED_ENV = {
    "CI": "1",  # test runners stop prompting and stop watching for changes
    "FORCE_COLOR": "0",
    "NO_COLOR": "1",
    "PYTHONUNBUFFERED": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "GIT_TERMINAL_PROMPT": "0",
    # Docker execs run with a TTY: without these, git/man/psql open a pager and git colours output.
    "GIT_PAGER": "cat",
    "PAGER": "cat",
    "TERM": "dumb",
    "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    "NPM_CONFIG_UPDATE_NOTIFIER": "false",
}


def safe_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() in _ENV_ALLOWLIST or k.upper().startswith(_ENV_PREFIX_ALLOWLIST)}
    env.update(_FORCED_ENV)
    for key, value in (extra or {}).items():
        if _looks_secret(key):
            continue
        env[key] = str(value)
    return env


def _looks_secret(name: str) -> bool:
    upper = name.upper()
    return upper.startswith("MPM_") or any(m in upper for m in ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL"))


@dataclass
class ExecResult:
    exit_code: int | None  # None: killed (timeout or cancel)
    output: str
    duration_ms: int
    timed_out: bool = False
    cancelled: bool = False
    truncated: bool = False


class Sandbox(Protocol):
    kind: str
    isolated: bool

    async def exec(
        self,
        command: str,
        *,
        cwd: Path,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        env: dict[str, str] | None = None,
        on_output: OutputHandler | None = None,
        cancelled: CancelCheck | None = None,
    ) -> ExecResult: ...

    async def stop(self) -> None: ...


class _OutputBuffer:
    """Keeps the head and tail of very long output."""

    def __init__(self, limit: int = MAX_OUTPUT_CHARS):
        self.limit = limit
        self.head: list[str] = []
        self.head_len = 0
        self.tail = ""
        self.truncated = False

    def add(self, text: str) -> None:
        if self.head_len < self.limit // 2:
            room = self.limit // 2 - self.head_len
            self.head.append(text[:room])
            self.head_len += len(text[:room])
            text = text[room:]
        if text:
            self.tail = (self.tail + text)[-(self.limit // 2) :]
            if len(self.tail) >= self.limit // 2:
                self.truncated = True

    def value(self) -> str:
        head = "".join(self.head)
        if self.truncated:
            return f"{head}\n\n… [output truncated] …\n\n{self.tail}"
        return head + self.tail


async def _maybe_await(value) -> None:
    if asyncio.iscoroutine(value) or isinstance(value, asyncio.Future):
        await value


# ---------------------------------------------------------------- local


class LocalSandbox:
    kind = "local"
    isolated = False

    def _argv(self, command: str) -> list[str] | str:
        if sys.platform == "win32":
            bash = _find_bash()
            return [bash, "-lc", command] if bash else command
        return ["/bin/bash", "-lc", command] if Path("/bin/bash").exists() else ["/bin/sh", "-c", command]

    async def exec(self, command, *, cwd, timeout=DEFAULT_TIMEOUT_SECONDS, env=None, on_output=None, cancelled=None):
        started = time.monotonic()
        argv = self._argv(command)
        kwargs: dict = {
            "cwd": str(cwd),
            "env": safe_env(env),
            "stdin": asyncio.subprocess.DEVNULL,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.STDOUT,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        if isinstance(argv, str):
            process = await asyncio.create_subprocess_shell(argv, **kwargs)
        else:
            process = await asyncio.create_subprocess_exec(*argv, **kwargs)

        buffer = _OutputBuffer()
        state = {"timed_out": False, "cancelled": False}

        async def pump():
            assert process.stdout is not None
            while True:
                chunk = await process.stdout.read(4096)
                if not chunk:
                    break
                text = chunk.decode("utf-8", errors="replace")
                buffer.add(text)
                if on_output:
                    await _maybe_await(on_output(text))

        async def watchdog():
            deadline = started + timeout
            while process.returncode is None:
                if time.monotonic() > deadline:
                    state["timed_out"] = True
                    break
                if cancelled and await cancelled():
                    state["cancelled"] = True
                    break
                await asyncio.sleep(CANCEL_POLL_SECONDS)
            if process.returncode is None:
                _kill_tree(process.pid)
                # A grandchild that escaped the kill (it can happen on Windows while bash is
                # still spawning it) would hold the output pipe open; don't wait for it.
                await asyncio.sleep(KILL_GRACE_SECONDS)
                if not pump_task.done():
                    pump_task.cancel()

        pump_task = asyncio.create_task(pump())
        watcher = asyncio.create_task(watchdog())
        try:
            try:
                await pump_task
            except asyncio.CancelledError:
                if not pump_task.cancelled():
                    raise  # we were cancelled ourselves, not just the pump
            try:
                await asyncio.wait_for(process.wait(), timeout=KILL_GRACE_SECONDS)
            except TimeoutError:
                _kill_tree(process.pid)
        finally:
            watcher.cancel()
        killed = state["timed_out"] or state["cancelled"]
        return ExecResult(
            exit_code=None if killed else process.returncode,
            output=buffer.value(),
            duration_ms=int((time.monotonic() - started) * 1000),
            timed_out=state["timed_out"],
            cancelled=state["cancelled"],
            truncated=buffer.truncated,
        )

    async def stop(self) -> None:
        return None


def _find_bash() -> str | None:
    for candidate in (
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files (x86)\Git\bin\bash.exe",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def _kill_tree(pid: int) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=15)
        else:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass


# ---------------------------------------------------------------- docker


class DockerError(RuntimeError):
    pass


class SandboxEnvironmentError(DockerError):
    """The project's environment can't be prepared (image or service): the message says what to fix."""


_transport_override: httpx.AsyncBaseTransport | None = None


def set_docker_transport_override(transport: httpx.AsyncBaseTransport | None) -> None:
    """Tests inject an httpx.MockTransport here."""
    global _transport_override
    _transport_override = transport


def _docker_client(timeout: float | None = 30.0) -> httpx.AsyncClient:
    host = get_mpm_settings().docker_host or os.environ.get("DOCKER_HOST") or "unix:///var/run/docker.sock"
    if _transport_override is not None:
        return httpx.AsyncClient(transport=_transport_override, base_url="http://docker", timeout=timeout)
    if host.startswith("unix://") and not hasattr(socket, "AF_UNIX"):
        # Windows: Docker Desktop listens on a named pipe, which httpx can't use. Run MPM with
        # Docker Compose instead, or point MPM_DOCKER_HOST at a tcp:// endpoint.
        raise DockerError("Docker isn't reachable from Windows Python over a Unix socket; set MPM_DOCKER_HOST=tcp://…")
    if host.startswith("npipe://"):
        raise DockerError("Named-pipe DOCKER_HOST isn't supported; set MPM_DOCKER_HOST=tcp://…")
    if host.startswith("unix://"):
        transport = httpx.AsyncHTTPTransport(uds=host[len("unix://") :])
        return httpx.AsyncClient(transport=transport, base_url="http://docker", timeout=timeout)
    if host.startswith("tcp://"):
        return httpx.AsyncClient(base_url="http://" + host[len("tcp://") :], timeout=timeout)
    if host.startswith(("http://", "https://")):
        return httpx.AsyncClient(base_url=host, timeout=timeout)
    raise DockerError(f"Unsupported DOCKER_HOST: {host}")


async def docker_available() -> bool:
    try:
        async with _docker_client(timeout=3) as client:
            response = await client.get("/_ping")
        return response.status_code == 200
    except Exception:  # noqa: BLE001 - any failure means "no Docker here": fall back to the local driver
        return False


async def _check(response: httpx.Response, what: str) -> httpx.Response:
    if response.status_code >= 400:
        try:
            message = response.json().get("message")
        except ValueError:
            message = response.text
        raise DockerError(f"{what} failed (HTTP {response.status_code}): {message}")
    return response


@dataclass
class SandboxSpec:
    session_id: str
    image: str
    network: str = "on"  # "on", "off", or "packages": only package sites and network_hosts (app/egress)
    network_hosts: list[str] = field(default_factory=list)
    cpus: float = 2.0
    memory_mb: int = 4096
    # What the container may see: the session's worktree (read-write) and the repository's
    # git directory (read-only). Nothing else from the workspaces volume or projects folder.
    worktree: str | None = None
    git_common_dir: str | None = None
    services: list[dict] = field(default_factory=list)  # see app/agent/services.py
    env: dict[str, str] = field(default_factory=dict)  # the project's own variables
    setup_command: str = ""
    purpose: str = "session"  # "verify": the clean copy the verification gate uses

    def fingerprint(self) -> str:
        """Identifies the environment. A container made for a different one is replaced when the next run starts."""
        network: Any = {"on": True, "off": False}.get(self.network) if self.network != "packages" else [egress.VERSION, *self.network_hosts]
        parts = [self.image, network, self.services, self.env, self.setup_command]
        return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


# Bump when the mount layout changes: containers made with an older layout are recreated.
SANDBOX_LAYOUT = "3"


def _host_source(path: Path) -> tuple[str, str | None]:
    """('volume', subpath) or ('bind', host path) for a path the worker sees."""
    settings = get_mpm_settings()
    workspaces = settings.resolved_workspaces_dir.resolve()
    resolved = path.resolve()
    if settings.sandbox_workspaces_volume and resolved.is_relative_to(workspaces):
        return "volume", resolved.relative_to(workspaces).as_posix()
    if settings.projects_dir and settings.host_projects_dir and resolved.is_relative_to(Path(settings.projects_dir).resolve()):
        source = settings.host_projects_dir
        if not (source.startswith("/") or (len(source) > 2 and source[1] == ":")):
            raise DockerError(
                f"MPM_HOST_PROJECTS_DIR must be an absolute host path for sandboxes to mount it (got {source!r})."
            )
        relative = resolved.relative_to(Path(settings.projects_dir).resolve()).as_posix()
        return "bind", source.rstrip("/\\") + "/" + relative
    return "bind", str(resolved)


def _mount(path: Path, *, read_only: bool) -> dict:
    kind, source = _host_source(path)
    target = str(path.resolve()) if os.name != "nt" else path.as_posix()
    if kind == "volume":
        mount = {"Type": "volume", "Source": get_mpm_settings().sandbox_workspaces_volume, "Target": target}
        if source and source != ".":
            mount["VolumeOptions"] = {"Subpath": source}
    else:
        mount = {"Type": "bind", "Source": source, "Target": target}
    if read_only:
        mount["ReadOnly"] = True
    return mount


_SCRIPT_FOOTER = re.compile(r"\n?Script done on [^\n]*\n?\Z")


def _demux(raw: bytes, streams: tuple[int, ...] = (1,)) -> bytes:
    """Docker's multiplexed stream (exec without a TTY): 8-byte frame headers; stdout (1) frames only by default."""
    out = bytearray()
    i = 0
    while i + 8 <= len(raw):
        kind, size = raw[i], int.from_bytes(raw[i + 4 : i + 8], "big")
        if kind not in (1, 2) or raw[i + 1 : i + 4] != b"\0\0\0":
            return raw  # not multiplexed after all
        if kind in streams:
            out += raw[i + 8 : i + 8 + size]
        i += 8 + size
    return bytes(out)


class DockerSandbox:
    kind = "docker"
    isolated = True

    def __init__(self, spec: SandboxSpec, container_id: str | None = None):
        self.spec = spec
        self.container_id = container_id
        # Called with the new id whenever a container is created (first use, or after the old one
        # was deleted): the session runs the project's setup command there, since a fresh container
        # has none of what the last one installed outside the worktree.
        self.on_created: Callable[[str], Awaitable[None]] | None = None
        # Told about slow steps (pulling an image, starting a service), so the user sees what is happening.
        self.on_progress: Callable[[str], Awaitable[None]] | None = None
        self.image_id = ""  # what the container really runs: a tag can point to a newer image later
        self._home: str | None = None  # these two only for a project's own image (see _check_image)
        self._path: str | None = None
        self._checked_image: str | None = None

    def _mounts(self) -> list[dict]:
        mounts = []
        if self.spec.worktree:
            mounts.append(_mount(Path(self.spec.worktree), read_only=False))
        if self.spec.git_common_dir:
            # Read-only: hooks, config and the worktree's admin files can't be changed from inside,
            # so nothing the agent runs can plant code that the worker's git would execute.
            mounts.append(_mount(Path(self.spec.git_common_dir), read_only=True))
        return mounts

    async def ensure_started(self) -> str:
        """Start the session's container, creating it if there is none (then on_created runs)."""
        container_id, created = await self._start_or_create()
        await self._check_image(container_id)
        if self.spec.services or self.spec.network == "packages":
            await self._ensure_services()
        if created and self.on_created is not None:
            await self.on_created(container_id)
        return container_id

    async def _start_or_create(self) -> tuple[str, bool]:
        async with _docker_client() as client:
            name = self._name("sandbox")
            for ref in filter(None, (self.container_id, name)):
                response = await client.get(f"/containers/{ref}/json")
                if response.status_code != 200:
                    continue
                info = response.json()
                labels = info.get("Config", {}).get("Labels") or {}
                if labels.get("mpm.layout") != SANDBOX_LAYOUT or labels.get("mpm.env") != self.spec.fingerprint():
                    # Made with an older mount layout, or before the project's image, services, variables or
                    # setup command changed. The spec is read when a run starts, so this never happens mid-run.
                    await self._remove_services(client)
                    await client.delete(f"/containers/{info['Id']}", params={"force": "true", "v": "true"})
                    continue
                self.container_id, self.image_id = info["Id"], info.get("Image") or ""
                if not info.get("State", {}).get("Running"):
                    await _check(await client.post(f"/containers/{self.container_id}/start"), "start sandbox")
                return self.container_id, False
            body = {
                "Image": self.spec.image,
                # Not Cmd: a project's own image may have an entrypoint that does something else with it.
                "Entrypoint": ["sleep"],
                "Cmd": ["infinity"],
                "User": "1000:1000",
                # Only the CI switches: nothing from the worker's own environment.
                "Env": [f"{k}={v}" for k, v in {**_FORCED_ENV, "HOME": "/home/mpm"}.items()],
                "Labels": {**self._labels(), "mpm.role": "sandbox", "mpm.layout": SANDBOX_LAYOUT, "mpm.env": self.spec.fingerprint()},
                "HostConfig": {
                    "Mounts": self._mounts(),
                    "NanoCpus": int(self.spec.cpus * 1e9),
                    "Memory": self.spec.memory_mb * 1024 * 1024,
                    "PidsLimit": 1024,
                    "NetworkMode": get_mpm_settings().sandbox_network if self.spec.network == "on" else "none",
                    "SecurityOpt": ["no-new-privileges"],
                    "CapDrop": ["ALL"],
                    "Init": True,
                },
            }
            if self.spec.services:  # so that a compose-style host name ("postgres") works as well as localhost
                body["HostConfig"]["ExtraHosts"] = [f"{s['name']}:127.0.0.1" for s in self.spec.services]
            self.container_id = await self._create(client, name, body, "sandbox")
            await _check(await client.post(f"/containers/{self.container_id}/start"), "start sandbox")
            info = await client.get(f"/containers/{self.container_id}/json")
            self.image_id = info.json().get("Image") or "" if info.status_code == 200 else ""
            return self.container_id, True

    # ------------------------------------------------------------ names, images

    def _labels(self) -> dict[str, str]:
        return {"mpm.session": self.spec.session_id, "mpm.purpose": self.spec.purpose}

    def _name(self, what: str) -> str:
        suffix = "" if self.spec.purpose == "session" else f"-{self.spec.purpose}"
        return f"mpm-{what}-{self.spec.session_id[:12]}{suffix}"

    async def _progress(self, text: str) -> None:
        if self.on_progress is not None:
            await self.on_progress(text)

    async def _create(self, client: httpx.AsyncClient, name: str, body: dict, what: str) -> str:
        """Create a container, pulling its image first when this machine doesn't have it."""
        response = await client.post("/containers/create", params={"name": name}, json=body)
        if response.status_code == 404:
            await self._pull(body["Image"])
            response = await client.post("/containers/create", params={"name": name}, json=body)
        await _check(response, f"create {what}")
        return response.json()["Id"]

    async def _pull(self, image: str) -> None:
        if image.startswith(LOCAL_IMAGE_PREFIXES):
            raise SandboxEnvironmentError(
                f"Sandbox image {image} not found. Build it with `make sandbox-image` "
                "or set a different image in the project settings."
            )
        await self._progress(f"Downloading the image {image}…")
        # Without a tag, Docker would download every tag of the image.
        params = {"fromImage": image} if ":" in image.rsplit("/", 1)[-1] else {"fromImage": image, "tag": "latest"}
        error = None
        try:
            async with asyncio.timeout(PULL_TIMEOUT_SECONDS), _docker_client(timeout=None) as client:
                async with client.stream("POST", "/images/create", params=params) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        await _check(response, "download")
                    async for line in response.aiter_lines():  # errors arrive in the stream, after a 200
                        if '"error"' in line:
                            error = json.loads(line).get("error") or error
        except TimeoutError:
            error = f"it took longer than {PULL_TIMEOUT_SECONDS // 60} minutes"
        except (httpx.HTTPError, DockerError, ValueError) as exc:
            error = str(exc) or type(exc).__name__
        if error:
            if "no matching manifest" in error or "does not match the specified platform" in error:
                error = "it isn't published for this machine's processor type. Choose an image that supports it"
            raise SandboxEnvironmentError(f"Couldn't download the image {image}: {error}.")

    async def _check_image(self, container_id: str) -> None:
        """A project's own image needs a few tools and a home folder the sandbox user can write to."""
        if self.spec.image == get_mpm_settings().sandbox_image or self._checked_image == container_id:
            return
        script = (
            "for t in bash git; do command -v $t >/dev/null 2>&1 || echo missing:$t; done; "
            "setsid --wait true >/dev/null 2>&1 || echo 'missing:setsid (package util-linux)'; "
            "h=/home/mpm; [ -w $h ] || h=$(getent passwd 1000 2>/dev/null | cut -d: -f6); "
            '[ -n "$h" ] && [ -w "$h" ] || { h=/tmp/mpm-home; mkdir -p $h; }; echo "home:$h"; echo "path:$PATH"'
        )
        async with _docker_client() as client:
            code, output = await self._capture(client, container_id, ["sh", "-c", script])
            lines = [line.strip() for line in output.splitlines()]
            missing = [line.removeprefix("missing:") for line in lines if line.startswith("missing:")]
            if code != 0:
                missing = missing or ["sh"]
            if missing:
                # Removed, so that a fixed image under the same name is picked up by the next run.
                await client.delete(f"/containers/{container_id}", params={"force": "true", "v": "true"})
                self.container_id = None
                raise SandboxEnvironmentError(f"The sandbox image {self.spec.image} can't be used: it has no {', '.join(missing)}.")
        self._home = next((line.removeprefix("home:") for line in lines if line.startswith("home:")), None)
        self._path = next((line.removeprefix("path:") for line in lines if line.startswith("path:")), None)
        self._checked_image = container_id

    async def _capture(self, client: httpx.AsyncClient, container_id: str, argv: list[str]) -> tuple[int | None, str]:
        """Run a short command in a container of this session and return its exit code and output."""
        body = {"Cmd": argv, "AttachStdout": True, "AttachStderr": True, "Tty": False}
        created = await _check(await client.post(f"/containers/{container_id}/exec", json=body), "exec")
        exec_id = created.json()["Id"]
        started = await client.post(f"/exec/{exec_id}/start", json={"Detach": False, "Tty": False})
        info = await _check(await client.get(f"/exec/{exec_id}/json"), "exec status")
        return info.json().get("ExitCode"), _demux(started.content, (1, 2)).decode("utf-8", errors="replace")

    # ------------------------------------------------------------ services

    async def _ensure_services(self) -> None:
        async with _docker_client() as client:
            sandbox = (await _check(await client.get(f"/containers/{self.container_id}/json"), "inspect sandbox")).json()
            sandbox_started = _timestamp(sandbox.get("State", {}).get("StartedAt"))
            waiting: list[tuple[dict, str]] = []
            relay = [{"name": "relay", "image": get_mpm_settings().egress_image, "port": egress.PORT, "memory_mb": 128, "relay": True}]
            for service in (relay if self.spec.network == "packages" else []) + self.spec.services:
                is_relay = "relay" in service
                name = self._name("relay") if is_relay else self._name("service") + f"-{service['name']}"
                response = await client.get(f"/containers/{name}/json")
                info = response.json() if response.status_code == 200 else None
                if info and info.get("HostConfig", {}).get("NetworkMode") != f"container:{self.container_id}":
                    # Attached to a sandbox that is gone. Its data goes too: setup runs again for the new one.
                    await client.delete(f"/containers/{info['Id']}", params={"force": "true", "v": "true"})
                    info = None
                if info is None:
                    body = self._relay_body() if is_relay else svc.container_body(service, self.container_id, self._labels())
                    service_id, action = await self._create(client, name, body, f"service {service['name']}"), "start"
                elif not info.get("State", {}).get("Running"):
                    service_id, action = info["Id"], "start"
                elif _timestamp(info["State"].get("StartedAt")) < sandbox_started:
                    # A restarted sandbox has a new network namespace; the service still sits in the old one.
                    service_id, action = info["Id"], "restart"
                else:
                    continue
                await _check(await client.post(f"/containers/{service_id}/{action}"), f"start service {service['name']}")
                waiting.append((service, service_id))
            for service, service_id in waiting:
                await self._wait_ready(client, service, service_id)

    def _relay_body(self) -> dict:
        settings = get_mpm_settings()
        if not settings.egress_volume:
            raise SandboxEnvironmentError(
                "This project's network is limited to package sites, which needs MPM's Docker Compose setup. "
                "Choose another network setting for the project."
            )
        return svc.relay_body(
            self.container_id, self._labels(), image=settings.egress_image, volume=settings.egress_volume, allow=self.spec.network_hosts
        )

    async def _blocked_since(self, client: httpx.AsyncClient, since: float) -> list[str]:
        """What the network limit stopped since a moment in time. Tools often hide the reason or don't print it at all."""
        try:
            response = await client.get(f"/containers/{self._name('relay')}/logs", params={"stdout": "true", "tail": "200"})
            lines = _demux(response.content).decode("utf-8", errors="replace").splitlines() if response.status_code == 200 else []
            entries = [json.loads(line) for line in lines if line.startswith("{")]
            return list(dict.fromkeys(e["blocked"] for e in entries if e["at"] >= since))
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return []  # a hint, not worth failing a command for

    async def _wait_ready(self, client: httpx.AsyncClient, service: dict, service_id: str) -> None:
        began = time.monotonic()
        # The port is checked from the sandbox, which is where the tests connect from.
        port_open = ["bash", "-c", f"exec 3<>/dev/tcp/127.0.0.1/{service['port']}"]
        problem = f"port {service['port']} didn't open"
        while time.monotonic() - began < SERVICE_READY_SECONDS:
            info = (await _check(await client.get(f"/containers/{service_id}/json"), "inspect service")).json()
            if not info.get("State", {}).get("Running"):
                problem = f"it stopped with exit code {info.get('State', {}).get('ExitCode')}"
                if info["State"].get("OOMKilled"):
                    problem += f" because it needs more than {service['memory_mb']} MB of memory"
                break
            code, _ = await self._capture(client, self.container_id, port_open)
            if code == 0 and service.get("health"):
                code, output = await self._capture(client, service_id, ["sh", "-c", service["health"]])
                problem = f"its health check fails: {output.strip()[-200:] or f'exit code {code}'}"
            if code == 0:
                if "relay" in service:
                    return
                await self._progress(f"{service['name']} ({service['image']}) is ready after {time.monotonic() - began:.1f} s.")
                return
            await asyncio.sleep(SERVICE_POLL_SECONDS)
        response = await client.get(f"/containers/{service_id}/logs", params={"stdout": "true", "stderr": "true", "tail": "20"})
        logs = _demux(response.content, (1, 2)).decode("utf-8", errors="replace").strip() if response.status_code == 200 else ""
        raise SandboxEnvironmentError(
            f"The service {service['name']} ({service['image']}) didn't start: {problem}."
            + (f"\nLast log lines:\n{logs[-2000:]}" if logs else "")
        )

    async def _remove_services(self, client: httpx.AsyncClient) -> None:
        """Everything next to the sandbox: services and the relay."""
        filters = {"label": [f"mpm.session={self.spec.session_id}", f"mpm.purpose={self.spec.purpose}"]}
        response = await client.get("/containers/json", params={"all": "true", "filters": json.dumps(filters)})
        for container in response.json() if response.status_code == 200 else []:
            if (container.get("Labels") or {}).get("mpm.role") not in ("service", "relay"):
                continue
            await client.delete(f"/containers/{container['Id']}", params={"force": "true", "v": "true"})

    # ------------------------------------------------------------ commands

    async def _exec_once(
        self, client: httpx.AsyncClient, argv: list[str], cwd: str | None, env: dict[str, str], *, tty: bool = True
    ) -> str:
        # tty=False for reading bytes back unchanged: a terminal would turn every "\n" into "\r\n" again.
        body = {"Cmd": argv, "AttachStdout": True, "AttachStderr": True, "Tty": tty, "Env": [f"{k}={v}" for k, v in env.items()]}
        if cwd:
            body["WorkingDir"] = cwd
        response = await _check(await client.post(f"/containers/{self.container_id}/exec", json=body), "exec")
        return response.json()["Id"]

    async def exec(self, command, *, cwd, timeout=DEFAULT_TIMEOUT_SECONDS, env=None, on_output=None, cancelled=None):
        started = time.monotonic()
        await self.ensure_started()
        began = time.time()
        marker = uuid.uuid4().hex[:12]
        pidfile, childpid, logfile = (f"/tmp/mpm-exec-{marker}.{ext}" for ext in ("pid", "child", "log"))
        # setsid gives the command its own process group so a cancel/timeout kills all of it.
        # --wait matters: an exec'd process is already a group leader, so setsid forks, and
        # without --wait the exec would end at once with exit code 0 and no output.
        # `script` keeps the command on a terminal and also writes its output to a log file, so output printed after
        # the live stream drops (see _wait_detached) isn't lost. It runs the command in a session of its own, whose
        # pid goes to `childpid` so a kill reaches it too. Without `script` in the image, run the command directly.
        # The command travels in an env var: script copies its -c argument into the log's first line, which
        # must stay one line (a multi-line command would break reading the log past it).
        login = 'exec bash -lc "$MPM_EXEC_COMMAND"'
        if self._path:
            # A login shell resets PATH, which hides tools the project's image put somewhere else (/usr/local/go/bin).
            login = """exec bash -lc 'export PATH="$MPM_IMAGE_PATH:$PATH"; eval "$MPM_EXEC_COMMAND"'"""
        inner = f"echo $$ > {childpid}; {login}"
        wrapped = (
            "find /tmp -maxdepth 1 -name 'mpm-exec-*' -mmin +120 -delete 2>/dev/null; "
            f"echo $$ > {pidfile}; "
            f"if command -v script >/dev/null 2>&1; then exec script -qfec {shlex.quote(inner)} {logfile}; "
            f"else {login}; fi"
        )
        argv = ["setsid", "--wait", "bash", "-c", wrapped]
        own = {**self.spec.env, **(env or {})}
        proxy = egress.proxy_env([s["name"] for s in self.spec.services]) if self.spec.network == "packages" else {}
        extra = {**proxy, **svc.connection_env(self.spec.services), **{k: v for k, v in safe_env(own).items() if k in _FORCED_ENV or k in own}}
        if self._home:
            extra.setdefault("HOME", self._home)
        if self._path:
            extra["MPM_IMAGE_PATH"] = self._path
        extra["MPM_EXEC_COMMAND"] = command
        buffer = _OutputBuffer()
        state = {"timed_out": False, "cancelled": False, "received": 0}

        async with _docker_client(timeout=None) as client:
            exec_id = await self._exec_once(client, argv, str(cwd), extra)

            async def kill():
                try:
                    kill_id = await self._exec_once(
                        client,
                        ["bash", "-c", f"for f in {pidfile} {childpid}; do [ -s $f ] && kill -KILL -- -$(cat $f) 2>/dev/null; done; "
                                       f"rm -f {pidfile} {childpid}"],
                        None, {},
                    )  # fmt: skip
                    await client.post(f"/exec/{kill_id}/start", json={"Detach": True, "Tty": True})
                except (httpx.HTTPError, DockerError):
                    pass

            async def stream():
                async with client.stream("POST", f"/exec/{exec_id}/start", json={"Detach": False, "Tty": True}) as response:
                    await _check(response, "exec start")
                    async for chunk in response.aiter_bytes():
                        state["received"] += len(chunk)
                        text = chunk.decode("utf-8", errors="replace")
                        buffer.add(text)
                        if on_output:
                            await _maybe_await(on_output(text))

            async def watchdog(task: asyncio.Task):
                deadline = started + timeout
                while not task.done():
                    if time.monotonic() > deadline:
                        state["timed_out"] = True
                        break
                    if cancelled and await cancelled():
                        state["cancelled"] = True
                        break
                    await asyncio.sleep(CANCEL_POLL_SECONDS)
                if not task.done():
                    await kill()

            stream_task = asyncio.create_task(stream())
            watcher = asyncio.create_task(watchdog(stream_task))
            try:
                await stream_task
            except httpx.TransportError as exc:
                # The attach stream can drop while the command still runs: the gate restarted, or a proxy in between
                # closes silent connections (a hung test run prints nothing). Losing the stream mustn't
                # fail the session: follow the exec by polling, and keep the timeout and cancel working.
                note = f"\n[mpm: lost the live output ({type(exc).__name__}); following the command's log]\n"
                buffer.add(note)
                if on_output:
                    await _maybe_await(on_output(note))

                async def catch_up(final: bool = False) -> None:
                    text = await self._read_log(client, logfile, state["received"], final=final)
                    if text:
                        state["received"] += len(text.encode("utf-8"))
                        buffer.add(text)
                        if on_output:
                            await _maybe_await(on_output(text))

                await self._wait_detached(client, exec_id, started + timeout, cancelled, state, kill, catch_up)
                await catch_up(final=True)
            finally:
                watcher.cancel()
            info = (await client.get(f"/exec/{exec_id}/json")).json()
            if self.spec.network == "packages" and (blocked := await self._blocked_since(client, began)):
                note = "\n[mpm: blocked by this project's network limit: " + "; ".join(blocked[:5])
                note += f"; and {len(blocked) - 5} more" if len(blocked) > 5 else ""
                note += ". Only package sites can be reached; an admin can add sites in the project settings.]\n"
                buffer.add(note)
                if on_output:
                    await _maybe_await(on_output(note))
            try:  # the log only matters while the command may still be running; don't let them pile up in /tmp
                cleanup_id = await self._exec_once(client, ["rm", "-f", pidfile, childpid, logfile], None, {})
                await client.post(f"/exec/{cleanup_id}/start", json={"Detach": True, "Tty": True})
            except (httpx.HTTPError, DockerError):
                pass  # the wrapper's own sweep removes leftovers after two hours

        killed = state["timed_out"] or state["cancelled"]
        return ExecResult(
            exit_code=None if killed else info.get("ExitCode"),
            output=buffer.value(),
            duration_ms=int((time.monotonic() - started) * 1000),
            timed_out=state["timed_out"],
            cancelled=state["cancelled"],
            truncated=buffer.truncated,
        )

    @staticmethod
    async def _wait_detached(
        client: httpx.AsyncClient, exec_id: str, deadline: float, cancelled, state: dict, kill, catch_up
    ) -> None:
        """Poll an exec whose output stream was lost until it ends, times out or is cancelled (then kill it),
        reading new output from its log file every LOG_POLL_SECONDS meanwhile."""
        next_read = time.monotonic() + LOG_POLL_SECONDS
        while not (state["timed_out"] or state["cancelled"]):
            info = (await _check(await client.get(f"/exec/{exec_id}/json"), "exec status")).json()
            if not info.get("Running"):
                return
            if time.monotonic() > deadline:
                state["timed_out"] = True
            elif cancelled and await cancelled():
                state["cancelled"] = True
            else:
                if time.monotonic() >= next_read:
                    await catch_up()
                    next_read = time.monotonic() + LOG_POLL_SECONDS
                await asyncio.sleep(CANCEL_POLL_SECONDS)
        await kill()

    async def _read_log(self, client: httpx.AsyncClient, logfile: str, offset: int, *, final: bool) -> str:
        """Output the command wrote to its `script` log past `offset` bytes of output (the log's first line is
        script's header, which isn't output). With final, drop script's closing line. "" if there is no log."""
        read = f"[ -f {logfile} ] && h=$(head -n1 {logfile} | wc -c) && tail -c +$((h + {offset} + 1)) {logfile}"
        if final:
            read += f"; rm -f {logfile}"
        try:
            exec_id = await self._exec_once(client, ["bash", "-c", read], None, {}, tty=False)
            response = await _check(await client.post(f"/exec/{exec_id}/start", json={"Detach": False, "Tty": False}), "read log")
        except (httpx.HTTPError, DockerError):
            return ""
        text = _demux(response.content).decode("utf-8", errors="replace")
        if final:
            text = _SCRIPT_FOOTER.sub("", text)
        return text

    async def stop(self) -> None:
        # By name when the id isn't known: the container exists, but the run that created it didn't get to report it.
        container = self.container_id or self._name("sandbox")
        async with _docker_client() as client:
            await self._remove_services(client)
            await client.delete(f"/containers/{container}", params={"force": "true", "v": "true"})
        self.container_id = None

    def environment_key(self) -> str:
        """For caching test results: the settings plus the exact image the container runs."""
        return hashlib.sha256(f"{self.spec.fingerprint()}|{self.image_id}".encode()).hexdigest()[:16]


def describe_environment(sandbox: Any) -> dict[str, Any]:
    """For the evidence file. Names of variables only: their values can be secrets."""
    if not isinstance(sandbox, DockerSandbox):
        return {"driver": "local"}
    spec = sandbox.spec
    return {
        "driver": "docker", "key": sandbox.environment_key(), "image": spec.image, "imageId": sandbox.image_id or None, "network": spec.network, "networkHosts": spec.network_hosts,
        "services": [{"name": s.get("name"), "image": s.get("image")} for s in spec.services], "variables": sorted(spec.env),
    }  # fmt: skip


def _timestamp(value: str | None) -> tuple[str, str]:
    """A Docker time that sorts correctly: the fraction has a varying number of digits."""
    seconds, _, fraction = (value or "").rstrip("Z").partition(".")
    return seconds, fraction.ljust(9, "0")


# ---------------------------------------------------------------- selection


async def resolve_driver() -> str:
    """'docker' or 'local' for the configured MPM_SANDBOX_DRIVER (auto: docker if reachable).

    When other people can reach this MPM, commands never run outside a container unless the admin says so:
    "local" is refused, and "auto" means docker, so an unreachable Docker is an error instead of no isolation.
    """
    settings = get_mpm_settings()
    configured = settings.sandbox_driver.lower()
    if settings.is_public and not settings.allow_unsandboxed:
        if configured == "local":
            raise SandboxEnvironmentError(
                "Refusing to run commands without a sandbox: MPM_SANDBOX_DRIVER=local gives no isolation, and other people "
                "can reach this MPM (MPM_PUBLIC_URL, MPM_DOMAIN or a bind address is set). Use MPM_SANDBOX_DRIVER=docker, "
                "or set MPM_ALLOW_UNSANDBOXED=true if you accept the risk."
            )
        return "docker"
    if configured in ("docker", "local"):
        return configured
    return "docker" if await docker_available() else "local"


async def sandbox_for(
    session_id: str,
    project_settings: dict,
    container_id: str | None = None,
    *,
    worktree: Path | None = None,
    repo_path: Path | None = None,
    purpose: str = "session",
) -> Sandbox:
    settings = get_mpm_settings()
    if await resolve_driver() == "docker":
        common_dir = None
        if repo_path is not None:
            from app.agent import gitops

            common_dir = await asyncio.to_thread(gitops.git_common_dir, repo_path)
        spec = SandboxSpec(
            session_id=session_id,
            image=project_settings.get("sandbox_image") or settings.sandbox_image,
            network=project_settings.get("network", "on"),
            network_hosts=list(project_settings.get("network_hosts") or []),
            cpus=settings.sandbox_cpus,
            memory_mb=settings.sandbox_memory_mb,
            worktree=str(worktree) if worktree else None,
            git_common_dir=common_dir,
            services=list(project_settings.get("services") or []),
            env={k: str(v) for k, v in (project_settings.get("env") or {}).items()},
            setup_command=(project_settings.get("setup_command") or "").strip(),
            purpose=purpose,
        )
        return DockerSandbox(spec, container_id)
    return LocalSandbox()
