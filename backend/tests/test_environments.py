"""Project environments: services next to the sandbox, image downloads, and what happens when settings change."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from app.agent import sandbox as sb
from app.agent import services as svc
from app.agent import verify
from app.agent.projects import ProjectError, clean_settings, new_project_settings
from app.agent.prompts import environment_summary
from app.core.settings import reset_mpm_settings_cache
from app.dockergate.main import create_app
from app.dockergate.policy import GateConfig

POSTGRES = svc.clean_services([{"image": "postgres:16-alpine"}])
DEFAULT_IMAGE = "mpm-sandbox:latest"


class FakeDocker:
    """Enough of the Engine API to follow containers through create, start, restart and delete."""

    def __init__(self, images: set[str]):
        self.images, self.containers, self.calls = images, {}, []
        self.clock, self.next_id = 0, 0
        self.healthy_after, self.health_checks, self.dies = 1, 0, False
        self.pull_error: str | None = None
        self.relay_log = b""
        self.preflight = "home:/home/vscode\npath:/usr/local/go/bin:/usr/bin\n"
        self.execs: dict[str, tuple[str, int, bytes]] = {}
        self.exec_bodies: list[dict] = []

    def find(self, ref: str) -> dict | None:
        return next((c for c in self.containers.values() if ref in (c["Id"], c["Name"])), None)

    def start(self, c: dict) -> None:
        self.clock += 1
        running = not (self.dies and c["Config"]["Labels"]["mpm.role"] == "service")
        c["State"] = {"Running": running, "StartedAt": f"2026-12-13T10:00:{self.clock:02d}.5Z", "ExitCode": 0 if running else 1}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        body = json.loads(request.content) if request.content else {}
        if path == "/images/create":
            image = request.url.params["fromImage"]
            self.calls.append(f"pull {image}")
            if self.pull_error:
                return httpx.Response(200, text=json.dumps({"status": "Pulling"}) + "\n" + json.dumps({"error": self.pull_error}) + "\n")
            self.images.add(image)
            return httpx.Response(200, text=json.dumps({"status": "done"}) + "\n")
        if path == "/containers/create":
            if body["Image"] not in self.images:
                return httpx.Response(404, json={"message": "No such image"})
            self.next_id += 1
            c = {"Id": f"{self.next_id:064x}", "Name": request.url.params["name"], "Config": body, "HostConfig": body["HostConfig"],
                 "Image": f"sha256:{body['Image']}", "State": {"Running": False}}  # fmt: skip
            self.containers[c["Id"]] = c
            self.calls.append(f"create {c['Name']}")
            return httpx.Response(201, json={"Id": c["Id"]})
        if path == "/containers/json":
            wanted = [label.split("=", 1) for label in json.loads(request.url.params["filters"])["label"] if "=" in label]
            found = [c for c in self.containers.values() if all(c["Config"]["Labels"].get(k) == v for k, v in wanted)]
            return httpx.Response(200, json=[{"Id": c["Id"], "Labels": c["Config"]["Labels"]} for c in found])
        if path.startswith("/exec/"):
            exec_id = path.split("/")[2]
            container_id, code, output = self.execs[exec_id]
            if path.endswith("/start"):
                return httpx.Response(200, content=b"\x01\0\0\0" + len(output).to_bytes(4, "big") + output)
            return httpx.Response(200, json={"Running": False, "ExitCode": code, "ContainerID": container_id})
        _, _, ref, *action = path.split("/")
        c = self.find(ref)
        if c is None:
            return httpx.Response(404, json={"message": "no such container"})
        if method == "DELETE":
            assert request.url.params["v"] == "true"  # or a database's anonymous volume stays behind
            self.calls.append(f"delete {c['Name']}")
            del self.containers[c["Id"]]
            return httpx.Response(204)
        if action == ["json"]:
            return httpx.Response(200, json=c)
        if action in (["start"], ["restart"]):
            self.calls.append(f"{action[0]} {c['Name']}")
            self.start(c)
            return httpx.Response(204)
        if action == ["logs"]:
            if c["Config"]["Labels"]["mpm.role"] == "relay":
                return httpx.Response(200, content=b"\x01\0\0\0" + len(self.relay_log).to_bytes(4, "big") + self.relay_log)
            return httpx.Response(200, content=b"\x02\0\0\0\0\0\0\x0bdisk is bad")
        if action == ["exec"]:
            self.exec_bodies.append(body)
            text, code, output = " ".join(body["Cmd"]), 0, b""
            if "pg_isready" in text:
                self.health_checks += 1
                code = 0 if self.health_checks >= self.healthy_after else 1
            elif "command -v" in text:
                output = self.preflight.encode()
            exec_id = f"{len(self.exec_bodies):064x}"
            self.execs[exec_id] = (c["Id"], code, output)
            return httpx.Response(201, json={"Id": exec_id})
        return httpx.Response(500, json={"message": f"unexpected {method} {path}"})


@pytest.fixture(params=["directly", "through the gate"])
def docker(monkeypatch, request):
    monkeypatch.setattr(sb, "SERVICE_POLL_SECONDS", 0)
    fake = FakeDocker({DEFAULT_IMAGE, "postgres:16-alpine", "mpm-api:local"})
    transport = httpx.MockTransport(fake)
    if request.param == "through the gate":  # it must allow everything MPM really does
        config = GateConfig(install="mpm", workspaces_volume="mpm_workspaces", sandbox_network="bridge", egress_volume="mpm_egress", egress_image="mpm-api:local")
        transport = httpx.ASGITransport(create_app(config, transport))
    sb.set_docker_transport_override(transport)
    yield fake
    sb.set_docker_transport_override(None)


def _box(**spec) -> sb.DockerSandbox:
    return sb.DockerSandbox(sb.SandboxSpec(**{"session_id": "s1", "image": DEFAULT_IMAGE, "services": POSTGRES, **spec}))


# ---------------------------------------------------------------- services


def test_services_start_after_the_sandbox_and_before_setup(docker):
    docker.healthy_after = 3
    box = _box()
    order: list[str] = []

    async def on_created(_id: str) -> None:
        order.extend([*docker.calls, "setup"])

    box.on_created = on_created
    sandbox_id = asyncio.run(box.ensure_started())
    assert order == [
        "create mpm-sandbox-s1", "start mpm-sandbox-s1", "create mpm-service-s1-postgres", "start mpm-service-s1-postgres", "setup",
    ]  # fmt: skip
    assert docker.health_checks == 3  # setup (migrations) has to wait until the database answers
    service = docker.find("mpm-service-s1-postgres")
    host = service["HostConfig"]
    assert host["NetworkMode"] == f"container:{sandbox_id}"
    assert host["CapDrop"] == ["ALL"] and "Mounts" not in host and "Binds" not in host and "PortBindings" not in host
    assert docker.find(sandbox_id)["HostConfig"]["ExtraHosts"] == ["postgres:127.0.0.1"]

    asyncio.run(box.ensure_started())  # everything runs: nothing more to do
    assert len(docker.calls) == 4


def test_restarted_sandbox_restarts_its_services_and_keeps_them(docker):
    box = _box()
    docker.find(asyncio.run(box.ensure_started()))["State"]["Running"] = False  # the janitor stopped the sandbox only
    docker.calls.clear()
    asyncio.run(box.ensure_started())
    assert docker.calls == ["start mpm-sandbox-s1", "restart mpm-service-s1-postgres"]


def test_recreated_sandbox_gets_new_services(docker):
    box = _box()
    del docker.containers[asyncio.run(box.ensure_started())]  # deleted by hand
    docker.calls.clear()
    new_id = asyncio.run(box.ensure_started())
    assert "delete mpm-service-s1-postgres" in docker.calls
    assert docker.find("mpm-service-s1-postgres")["HostConfig"]["NetworkMode"] == f"container:{new_id}"


def test_dead_service_is_reported_with_its_logs(docker):
    docker.dies = True
    with pytest.raises(sb.SandboxEnvironmentError) as error:
        asyncio.run(_box().ensure_started())
    assert "postgres" in str(error.value) and "exit code 1" in str(error.value) and "disk is bad" in str(error.value)


def test_unhealthy_service_times_out(docker, monkeypatch):
    monkeypatch.setattr(sb, "SERVICE_READY_SECONDS", 0.05)
    docker.healthy_after = 10**9
    with pytest.raises(sb.SandboxEnvironmentError, match="health check"):
        asyncio.run(_box().ensure_started())


def test_stop_removes_the_services_too(docker):
    box = _box()
    asyncio.run(box.ensure_started())
    asyncio.run(box.stop())
    assert docker.containers == {}


# ---------------------------------------------------------------- limited network


@pytest.fixture
def packages(docker, monkeypatch):
    monkeypatch.setenv("MPM_EGRESS_VOLUME", "mpm_egress")
    reset_mpm_settings_cache()
    return docker


def test_a_limited_sandbox_has_no_network_and_a_relay(packages):
    box = _box(network="packages", network_hosts=["github.com"])
    sandbox_id = asyncio.run(box.ensure_started())
    assert packages.calls == [
        "create mpm-sandbox-s1", "start mpm-sandbox-s1", "create mpm-relay-s1", "start mpm-relay-s1",
        "create mpm-service-s1-postgres", "start mpm-service-s1-postgres",
    ]  # fmt: skip
    assert packages.find(sandbox_id)["HostConfig"]["NetworkMode"] == "none"
    relay = packages.find("mpm-relay-s1")
    assert relay["HostConfig"]["NetworkMode"] == f"container:{sandbox_id}"
    assert 'MPM_EGRESS_ALLOW=["github.com"]' in relay["Config"]["Env"]
    asyncio.run(box.stop())
    assert packages.containers == {}


def test_blocked_sites_are_named_in_the_commands_output(packages):
    old, new = ({"at": at, "blocked": f"{name} is not on the list"} for at, name in ((1.0, "old.example"), (9e12, "new.example")))
    packages.relay_log = b"".join(json.dumps(e).encode() + b"\n" for e in (old, new, new)) + b"garbage\n"
    result = asyncio.run(_box(network="packages").exec("pip install x", cwd=Path("/w")))
    assert result.output.count("new.example") == 1 and "old.example" not in result.output
    env = dict(v.split("=", 1) for v in packages.exec_bodies[-2]["Env"])
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:47128" and "postgres" in env["NO_PROXY"].split(",")


def test_an_open_sandbox_gets_neither_relay_nor_proxy_variables(packages):
    asyncio.run(_box(services=[]).exec("true", cwd=Path("/w")))
    assert packages.calls == ["create mpm-sandbox-s1", "start mpm-sandbox-s1"]
    assert not any("PROXY" in v for body in packages.exec_bodies for v in body.get("Env", []))


def test_the_limit_is_never_silently_dropped(docker):
    with pytest.raises(sb.SandboxEnvironmentError, match="Docker Compose"):
        asyncio.run(_box(network="packages").ensure_started())


def test_changing_the_allowed_sites_replaces_the_sandbox_but_old_settings_keep_theirs():
    def key(**spec):
        return sb.SandboxSpec(session_id="s", image="i", **spec).fingerprint()

    assert len({key(), key(network="off"), key(network="packages"), key(network="packages", network_hosts=["a.com"])}) == 4
    assert key(network_hosts=["a.com"]) == key()
    before = hashlib.sha256(json.dumps(["i", True, [], {}, ""], sort_keys=True).encode()).hexdigest()[:16]
    assert key() == before  # upgrading MPM must not replace everyone's sandboxes


def test_network_settings(monkeypatch):
    with pytest.raises(ProjectError, match="Docker Compose"):
        clean_settings({"network": "packages"})
    assert new_project_settings() == {}
    monkeypatch.setenv("MPM_EGRESS_VOLUME", "mpm_egress")
    reset_mpm_settings_cache()
    assert new_project_settings() == {"network": "packages"}
    cleaned = clean_settings({"network": "packages", "network_hosts": ["https://GitHub.com/", "github.com:443", "*.example.com:8443"]})
    assert cleaned == {"network": "packages", "network_hosts": ["github.com", "*.example.com:8443"]}
    for bad in ("localhost", "10.0.0.1", "*", "*.com", "a b.com", "http://x.com", "x.com/path", "x.com:0", "x.com:99999", "[::1]"):
        with pytest.raises(ProjectError):
            clean_settings({"network_hosts": [bad]})
    with pytest.raises(svc.ServiceConfigError, match="47128"):
        svc.clean_services([{"name": "x", "image": "x", "port": 47128}])


# ---------------------------------------------------------------- settings changes


def test_changed_environment_replaces_the_sandbox(docker):
    asyncio.run(_box().ensure_started())
    docker.calls.clear()
    asyncio.run(_box().ensure_started())
    assert docker.calls == []
    asyncio.run(_box(setup_command="npm ci").ensure_started())
    assert docker.calls[:3] == ["delete mpm-service-s1-postgres", "delete mpm-sandbox-s1", "create mpm-sandbox-s1"]


def test_baseline_is_not_reused_after_the_environment_changed(mpm_env):
    broken = {"outcome": "error", "passed": None}
    verify.save_baseline("p1", "abc", "pytest", broken, "env-without-dependencies")
    assert verify.cached_baseline("p1", "abc", "pytest", "env-without-dependencies") == broken
    assert verify.cached_baseline("p1", "abc", "pytest", "env-with-setup-command") is None
    first, second = _box(), _box()
    first.image_id, second.image_id = "sha256:old", "sha256:new"  # the same tag, rebuilt
    assert first.environment_key() != second.environment_key()


# ---------------------------------------------------------------- images


def test_missing_image_is_downloaded_once(docker):
    docker.images.discard("postgres:16-alpine")
    said: list[str] = []
    box = _box()

    async def progress(text: str) -> None:
        said.append(text)

    box.on_progress = progress
    asyncio.run(box.ensure_started())
    assert docker.calls.count("pull postgres:16-alpine") == 1
    assert "Downloading the image postgres:16-alpine" in said[0] and "is ready" in said[-1]


@pytest.mark.parametrize(("raw", "shown"), [
    ("manifest unknown", "manifest unknown"),
    ("no matching manifest for linux/arm64/v8 in the manifest list entries", "processor type"),
])  # fmt: skip
def test_failed_download_says_why(docker, raw, shown):
    docker.images.clear()
    docker.pull_error = raw
    with pytest.raises(sb.SandboxEnvironmentError, match=shown):
        asyncio.run(_box(image="example/dev:1", services=[]).ensure_started())


@pytest.mark.parametrize("image", ["mpm-sandbox:latest", "mpm-env-shop:abc"])
def test_local_images_are_never_downloaded(docker, image):
    docker.images.clear()
    with pytest.raises(sb.SandboxEnvironmentError, match="not found"):
        asyncio.run(_box(image=image, services=[]).ensure_started())
    assert not any(c.startswith("pull") for c in docker.calls)


def test_own_image_uses_its_home_and_path(docker, tmp_path):
    docker.images.add("example/go:1")
    box = _box(image="example/go:1", services=[])
    asyncio.run(box.exec("go test ./...", cwd=Path("/w")))
    env = next(b["Env"] for b in docker.exec_bodies if "MPM_EXEC_COMMAND=go test ./..." in b.get("Env", []))
    assert "HOME=/home/vscode" in env and "MPM_IMAGE_PATH=/usr/local/go/bin:/usr/bin" in env


def test_own_image_without_the_needed_tools_is_refused(docker):
    docker.images.add("example/tiny:1")
    docker.preflight = "missing:bash\nmissing:git\nhome:/tmp\n"
    with pytest.raises(sb.SandboxEnvironmentError, match="bash, git"):
        asyncio.run(_box(image="example/tiny:1", services=[]).ensure_started())
    assert docker.containers == {}  # so a fixed image is picked up next time


# ---------------------------------------------------------------- settings and variables


def test_service_settings_fill_in_presets():
    settings = clean_settings({"services": [{"image": "postgres:16"}, {"image": "redis:7"}, {"name": "mail", "image": "axllent/mailpit", "port": 1025}]})
    assert [(s["name"], s["port"]) for s in settings["services"]] == [("postgres", 5432), ("redis", 6379), ("mail", 1025)]
    assert clean_settings(settings) == settings  # saving the form again changes nothing


@pytest.mark.parametrize(("services", "message"), [
    ([{"image": "postgres:16"}, {"name": "other", "image": "postgres:15"}], "port 5432"),
    ([{"image": "redis:7"}, {"image": "redis:6", "port": 6380}], "name redis"),
    ([{"name": "x", "image": "example/thing"}], "port"),
    ([{"image": "postgres:16 --privileged"}], "valid image"),
    ([{"image": "postgres:16", "privileged": True}], "Unknown"),
    ([{"image": "postgres:16", "volumes": ["/:/host"]}], "Unknown"),
    ([{"image": "postgres:16", "memory_mb": 99999}], "memory_mb"),
    ([{"name": f"r{n}", "image": "redis:7", "port": 7000 + n} for n in range(5)], "At most"),
    ([{"name": f"r{n}", "image": "redis:7", "port": 7000 + n, "memory_mb": 3000} for n in range(2)], "limit"),
    ("postgres", "list"),
])  # fmt: skip
def test_bad_service_settings_are_refused(services, message):
    with pytest.raises(ProjectError, match=message):
        clean_settings({"services": services})


def test_connection_variables():
    services = svc.clean_services([
        {"image": "postgres:16", "env": {"POSTGRES_USER": "shop", "POSTGRES_PASSWORD": "p@ss/word"}}, {"image": "redis:7", "port": 6380},
        {"image": "mysql:8"},
    ])  # fmt: skip
    env = svc.connection_env(services)
    assert env["DATABASE_URL"] == "postgresql://shop:p%40ss%2Fword@127.0.0.1:5432/shop"  # the first SQL database wins
    assert env["REDIS_URL"] == "redis://127.0.0.1:6380/0"
    assert svc.connection_env(services[2:])["DATABASE_URL"] == "mysql://root:mpm@127.0.0.1:3306/app"


def test_commands_get_service_and_project_variables_and_the_project_wins(docker):
    box = _box(env={"DATABASE_URL": "postgresql://custom", "API_TOKEN": "x"})
    asyncio.run(box.exec("pytest", cwd=Path("/w")))
    env = next(b["Env"] for b in docker.exec_bodies if "MPM_EXEC_COMMAND=pytest" in b.get("Env", []))
    assert "DATABASE_URL=postgresql://custom" in env and "PGPASSWORD=mpm" in env
    assert not any(e.startswith("API_TOKEN") for e in env)


def test_agent_is_told_about_the_environment():
    text = environment_summary(POSTGRES, {"how": "exit code 1", "output": "npm ERR! missing lockfile"})
    assert "postgres:16-alpine" in text and "DATABASE_URL" in text and "mpm@" not in text
    assert "exit code 1" in text and "missing lockfile" in text
    assert environment_summary([], None) == ""
