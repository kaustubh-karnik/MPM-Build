"""The Docker gate must refuse everything MPM doesn't need. (test_environments.py runs MPM's real requests through it.)"""

from __future__ import annotations

import asyncio
import copy
import json
import os
from pathlib import Path

import httpx
import pytest

from app.agent import services as svc
from app.dockergate import policy
from app.dockergate.main import config_from_env, create_app
from app.dockergate.policy import GateConfig, Refused

SANDBOX_ID, SERVICE_ID, OTHER_INSTALL_ID, OLD_ID, POSTGRES_ID = (c * 64 for c in "abcde")
LABELS = {"mpm.session": "s1", "mpm.purpose": "session"}


@pytest.fixture()
def config(tmp_path) -> GateConfig:
    (tmp_path / "shop" / ".git").mkdir(parents=True)
    return GateConfig(
        install="mpm", workspaces_volume="mpm_workspaces", sandbox_network="mpm_sandboxes",
        host_projects_dir="C:/code/", projects_dir=tmp_path,
        egress_volume="mpm_egress", egress_image="mpm-api:local",
    )  # fmt: skip


def sandbox_body() -> dict:
    return {
        "Image": "mpm-sandbox:latest", "Entrypoint": ["sleep"], "Cmd": ["infinity"], "User": "1000:1000", "Env": ["CI=1"],
        "Labels": {**LABELS, "mpm.role": "sandbox", "mpm.layout": "3", "mpm.env": "abc"},
        "HostConfig": {
            "Mounts": [
                {"Type": "volume", "Source": "mpm_workspaces", "Target": "/workspaces/worktrees/s1", "VolumeOptions": {"Subpath": "worktrees/s1"}},
                {"Type": "bind", "Source": "C:/code/shop/.git", "Target": "/projects/shop/.git", "ReadOnly": True},
            ],
            "NanoCpus": 2_000_000_000, "Memory": 4096 * policy.MB, "PidsLimit": 1024, "NetworkMode": "mpm_sandboxes",
            "SecurityOpt": ["no-new-privileges"], "CapDrop": ["ALL"], "Init": True, "ExtraHosts": ["postgres:127.0.0.1"],
        },
    }  # fmt: skip


def service_body() -> dict:
    return svc.container_body(svc.clean_services([{"image": "postgres:16-alpine"}])[0], SANDBOX_ID, dict(LABELS))


def container(id_: str, labels: dict | None) -> dict:
    return {"Id": id_, "Config": {"Labels": labels}}


def relay_body() -> dict:
    return svc.relay_body(SANDBOX_ID, dict(LABELS), image="mpm-api:local", volume="mpm_egress", allow=["github.com"])


OUR_SANDBOX = container(SANDBOX_ID, {**LABELS, "mpm.role": "sandbox", "mpm.install": "mpm"})


# ---------------------------------------------------------------- creating


def test_mpms_own_requests_pass_unchanged_apart_from_the_gates_labels(config):
    for body, target in ((sandbox_body(), None), (service_body(), OUR_SANDBOX), (relay_body(), OUR_SANDBOX)):
        expected = copy.deepcopy(body)
        expected["Labels"]["mpm.install"] = "mpm"
        if target is None:
            expected["Labels"]["mpm.bind"] = "shop/.git"
        assert policy.create_body(body, config, target) == expected


WORKTREE = {"Type": "volume", "Source": "mpm_workspaces", "Target": "/w"}
GIT = {"Type": "bind", "Target": "/g", "ReadOnly": True}


@pytest.mark.parametrize(
    ("where", "value"),
    [
        # Taking over the machine
        ("HostConfig.Privileged", True),
        ("HostConfig.privileged", True),  # Docker ignores the case of field names
        ("HostConfig.Binds", ["/:/host"]),
        ("HostConfig.Devices", [{"PathOnHost": "/dev/sda"}]),
        ("HostConfig.PidMode", "host"),
        ("HostConfig.IpcMode", "host"),
        ("HostConfig.UsernsMode", "host"),
        ("HostConfig.CgroupParent", "/"),
        ("HostConfig.Runtime", "other"),
        ("HostConfig.CapAdd", ["SYS_ADMIN"]),
        ("HostConfig.CapDrop", []),
        ("HostConfig.SecurityOpt", ["seccomp=unconfined"]),
        ("HostConfig.SecurityOpt", ["no-new-privileges", "apparmor=unconfined"]),
        ("hostconfig", {"Privileged": True}),
        ("User", "0:0"),
        ("Entrypoint", ["sh"]),
        ("Volumes", {"/x": {}}),
        ("Healthcheck", {"Test": ["CMD", "x"]}),
        # Networks
        ("HostConfig.NetworkMode", "host"),
        ("HostConfig.NetworkMode", "mpm_default"),  # where Postgres and Redis are
        ("HostConfig.NetworkMode", "mpm_docker-control"),  # where the gate is
        ("HostConfig.NetworkMode", f"container:{SANDBOX_ID}"),
        ("HostConfig.NetworkMode", ["host"]),
        ("HostConfig.PortBindings", {"80/tcp": [{"HostPort": "80"}]}),
        ("HostConfig.ExtraHosts", ["postgres:10.0.0.1"]),
        ("NetworkingConfig", {"EndpointsConfig": {"mpm_default": {}}}),
        # Limits: 0 and -1 mean "none"
        ("HostConfig.Memory", 0),
        ("HostConfig.Memory", -1),
        ("HostConfig.Memory", 4097 * policy.MB),
        ("HostConfig.Memory", True),
        ("HostConfig.NanoCpus", 2_000_000_001),
        ("HostConfig.PidsLimit", -1),
        # Pretending to be something else
        ("Labels", {**LABELS}),
        ("Labels", {**LABELS, "mpm.role": "gate"}),
        ("Labels", {**LABELS, "mpm.role": "sandbox", "mpm.install": "other"}),
        ("Labels", {**LABELS, "mpm.role": "sandbox", "mpm.bind": "shop"}),
        ("Labels", {**LABELS, "mpm.role": "sandbox", "com.docker.compose.project": "mpm"}),
        # Files
        ("HostConfig.Mounts", [{**GIT, "Source": "/"}]),
        ("HostConfig.Mounts", [{**GIT, "Source": "/var/run/docker.sock"}]),
        ("HostConfig.Mounts", [{**GIT, "Source": "C:/code"}]),
        ("HostConfig.Mounts", [{**GIT, "Source": "C:/code-private/x"}]),
        ("HostConfig.Mounts", [{**GIT, "Source": "C:/code/../secrets"}]),
        ("HostConfig.Mounts", [{**GIT, "Source": "C:/code/shop/..\\..\\..\\Windows"}]),
        ("HostConfig.Mounts", [{**GIT, "Source": "C:/code/missing"}]),
        ("HostConfig.Mounts", [{**GIT, "Source": "C:/code/shop/.git", "ReadOnly": False}]),
        ("HostConfig.Mounts", [{**GIT, "Source": "C:/code/shop/.git", "BindOptions": {"Propagation": "rshared"}}]),
        ("HostConfig.Mounts", [{**WORKTREE, "Source": "mpm_mpm-data", "VolumeOptions": {"Subpath": "worktrees/s1"}}]),  # holds the master key
        ("HostConfig.Mounts", [{**WORKTREE, "Source": "mpm_pgdata", "VolumeOptions": {"Subpath": "worktrees/s1"}}]),
        ("HostConfig.Mounts", [WORKTREE]),  # the whole volume
        ("HostConfig.Mounts", [{**WORKTREE, "VolumeOptions": {"Subpath": ""}}]),
        ("HostConfig.Mounts", [{**WORKTREE, "VolumeOptions": {"Subpath": "worktrees"}}]),
        ("HostConfig.Mounts", [{**WORKTREE, "VolumeOptions": {"Subpath": "repos/p1/.git"}}]),  # fine only when read-only
        ("HostConfig.Mounts", [{**WORKTREE, "VolumeOptions": {"Subpath": "worktrees/../repos"}}]),
        ("HostConfig.Mounts", [{**WORKTREE, "VolumeOptions": {"Subpath": "worktrees/s1", "DriverConfig": {"Name": "local"}}}]),
        ("HostConfig.Mounts", [{"Type": "tmpfs", "Source": "", "Target": "/x"}]),
        ("HostConfig.Mounts", [{**GIT, "Source": "C:/code/shop/.git"}, {**GIT, "Source": "C:/code/shop"}]),
        ("HostConfig.Mounts", {}),
        ("HostConfig", None),
        ("Image", "--x"),
        ("Env", "A=B"),
    ],
)
def test_a_sandbox_with_anything_unusual_is_refused(config, where, value):
    body = sandbox_body()
    target = body
    *parents, last = where.split(".")
    for parent in parents:
        target = target[parent]
    target[last] = value
    with pytest.raises(Refused):
        policy.create_body(body, config)


@pytest.mark.parametrize("missing", ["CapDrop", "SecurityOpt", "Memory", "PidsLimit", "NanoCpus", "NetworkMode"])
def test_protections_cannot_be_left_out(config, missing):
    for body, target in ((sandbox_body(), None), (service_body(), OUR_SANDBOX)):
        del body["HostConfig"][missing]
        with pytest.raises(Refused):
            policy.create_body(body, config, target)


def test_a_read_only_git_folder_in_the_workspaces_volume_is_allowed(config):
    body = sandbox_body()
    body["HostConfig"]["Mounts"] = [{**WORKTREE, "VolumeOptions": {"Subpath": "repos/p1/.git"}, "ReadOnly": True}]
    assert policy.create_body(body, config)["HostConfig"]["Mounts"] == body["HostConfig"]["Mounts"]


@pytest.mark.parametrize(
    ("key", "value"),
    [("Mounts", []), ("Privileged", True), ("CapAdd", ["CHOWN", "NET_ADMIN"]), ("NetworkMode", "mpm_sandboxes"),
     ("NetworkMode", "container:mpm-postgres-1"), ("LogConfig", {"Type": "syslog", "Config": {}})],
)  # fmt: skip
def test_a_service_gets_no_files_and_no_extra_rights(config, key, value):
    body = service_body()
    body["HostConfig"][key] = value
    with pytest.raises(Refused):
        policy.create_body(body, config, OUR_SANDBOX)


@pytest.mark.parametrize("change", [{"mpm.session": "s2"}, {"mpm.purpose": "verify"}, {"mpm.role": "service"}, {"mpm.install": "other"}])
def test_a_service_only_joins_its_own_sandbox(config, change):
    with pytest.raises(Refused):
        policy.create_body(service_body(), config, container(SANDBOX_ID, {**OUR_SANDBOX["Config"]["Labels"], **change}))
    with pytest.raises(Refused):
        policy.create_body(service_body(), config, None)


@pytest.mark.parametrize(
    ("where", "value"),
    [("Image", "evil"), ("Cmd", ["sh"]), ("User", "0"), ("Env", ["MPM_EGRESS_SESSION=s2", "MPM_EGRESS_ALLOW=[]"]), ("Env", []),
     ("Env", ["MPM_EGRESS_SESSION=s1", "MPM_EGRESS_ALLOW=[]", "LD_PRELOAD=x"]), ("Env", ["MPM_EGRESS_SESSION=s1", 'MPM_EGRESS_ALLOW=["*"]']),
     ("Entrypoint", ["sh"]), ("HostConfig.Mounts", []), ("HostConfig.Privileged", True), ("HostConfig.ReadonlyRootfs", False),
     ("HostConfig.NetworkMode", "mpm_sandboxes")],
)  # fmt: skip
def test_a_relay_is_always_the_same_container(config, where, value):
    from dataclasses import replace

    body = relay_body()
    *parents, last = where.split(".")
    (body[parents[0]] if parents else body)[last] = value
    with pytest.raises(Refused):
        policy.create_body(body, config, OUR_SANDBOX)
    with pytest.raises(Refused):
        policy.create_body(relay_body(), replace(config, egress_volume=""), OUR_SANDBOX)
    with pytest.raises(Refused):
        policy.create_body(relay_body(), config, container(SANDBOX_ID, {**OUR_SANDBOX["Config"]["Labels"], "mpm.session": "s2"}))


def test_only_relays_get_the_proxys_socket(config):
    body = sandbox_body()
    body["HostConfig"]["Mounts"] = [{"Type": "volume", "Source": "mpm_egress", "Target": "/egress", "ReadOnly": True}]
    with pytest.raises(Refused):
        policy.create_body(body, config)


def test_symlinks_in_the_projects_folder_are_not_followed(config, tmp_path, monkeypatch):
    bind = {**GIT, "Source": "C:/code/shop/.git"}
    policy.mount(bind, config)
    inspect = container(SANDBOX_ID, policy.create_body(sandbox_body(), config)["Labels"])
    policy.check_before_start(inspect, config)
    # Swapped after the container was created. (Faked: making a symlink on Windows needs extra rights.)
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == tmp_path / "shop" or real(self))
    with pytest.raises(Refused, match="symlink"):
        policy.mount(bind, config)
    with pytest.raises(Refused, match="symlink"):
        policy.check_before_start(inspect, config)


# ---------------------------------------------------------------- over HTTP


class Docker:
    """Remembers what reached it."""

    def __init__(self):
        self.seen: list[tuple[str, str, dict]] = []
        compose = {"com.docker.compose.project": "mpm"}
        self.containers = {
            SANDBOX_ID: OUR_SANDBOX,
            SERVICE_ID: container(SERVICE_ID, {**LABELS, "mpm.role": "service", "mpm.install": "mpm"}),
            OTHER_INSTALL_ID: container(OTHER_INSTALL_ID, {**LABELS, "mpm.role": "sandbox", "mpm.install": "second"}),
            OLD_ID: container(OLD_ID, {**LABELS, "mpm.role": "sandbox"}),  # from before the gate
            POSTGRES_ID: container(POSTGRES_ID, compose),
        }
        self.names = {"mpm-postgres-1": POSTGRES_ID, "mpm-sandbox-s1": SANDBOX_ID}
        self.execs = {"1" * 64: SANDBOX_ID, "2" * 64: POSTGRES_ID}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        parts = path.strip("/").split("/")
        if request.method != "GET":
            self.seen.append((request.method, str(request.url.raw_path.decode()), json.loads(request.content or b"null")))
        if path == "/containers/json":
            return httpx.Response(200, json=[{"Id": i, "Labels": c["Config"]["Labels"]} for i, c in self.containers.items()])
        if parts[0] == "exec":
            if request.method == "GET":
                return httpx.Response(200, json={"ContainerID": self.execs[parts[1]], "Running": True})
            return httpx.Response(200, content=b"output", headers={"content-type": "application/vnd.docker.raw-stream"})
        if request.method == "GET" and parts[0] == "containers":
            found = self.containers.get(self.names.get(parts[1], parts[1]))
            return httpx.Response(200, json=found) if found else httpx.Response(404, json={"message": "none"})
        return httpx.Response(200, json={"Id": "f" * 64})


@pytest.fixture()
def docker() -> Docker:
    return Docker()


@pytest.fixture()
def ask(docker, config):
    app = create_app(config, httpx.MockTransport(docker))

    def _ask(method: str, path: str, **kwargs) -> httpx.Response:
        async def go():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://gate") as client:
                return await client.request(method, path, **kwargs)

        return asyncio.run(go())

    return _ask


@pytest.mark.parametrize("ref", [POSTGRES_ID, "mpm-postgres-1", OTHER_INSTALL_ID, "unknown"])
def test_other_containers_cannot_be_touched_or_even_seen(ask, docker, ref):
    body = {"Cmd": ["env"]}
    for method, path in [
        ("GET", "/json"), ("GET", "/logs"), ("POST", "/start"), ("POST", "/stop"), ("POST", "/restart"), ("POST", "/exec"), ("DELETE", ""),
    ]:  # fmt: skip
        response = ask(method, f"/containers/{ref}{path}", json=body if path == "/exec" else None)
        assert response.status_code == 404 and "mpm" not in response.text
    assert ask("POST", f"/exec/{'2' * 64}/start", json={"Detach": False, "Tty": False}).status_code == 404
    assert ask("GET", f"/exec/{'2' * 64}/json").status_code == 404
    assert docker.seen == []
    assert {c["Id"] for c in ask("GET", "/containers/json").json()} == {SANDBOX_ID, SERVICE_ID, OLD_ID}


def test_a_second_install_does_not_claim_unlabelled_containers(config):
    from dataclasses import replace

    second = replace(config, install="second")
    old = container(OLD_ID, {**LABELS})
    assert policy.owned(old, config) and not policy.owned(old, second)
    assert not policy.owned(container(POSTGRES_ID, None), config)


def test_our_containers_are_addressed_by_full_id(ask, docker):
    assert ask("DELETE", "/containers/mpm-sandbox-s1", params={"force": "true", "v": "true"}).status_code == 200
    assert ask("POST", f"/exec/{'1' * 64}/start", json={"Detach": False, "Tty": True}).content == b"output"
    assert docker.seen == [
        ("DELETE", f"/containers/{SANDBOX_ID}?force=true&v=true", None),
        ("POST", f"/exec/{'1' * 64}/start", {"Detach": False, "Tty": True}),
    ]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/info"), ("GET", "/version"), ("GET", "/images/json"), ("GET", "/volumes"), ("GET", "/networks"), ("GET", "/secrets"),
        ("POST", "/build"), ("POST", "/containers/prune"), ("POST", "/volumes/create"), ("POST", "/networks/create"), ("POST", "/commit"),
        ("GET", "/v1.43/containers/json"), ("GET", "/events"), ("DELETE", "/images/mpm-api:local"), ("POST", "/images/load"),
        ("GET", f"/containers/{SANDBOX_ID}/archive"), ("PUT", f"/containers/{SANDBOX_ID}/archive"), ("POST", f"/containers/{SANDBOX_ID}/update"),
        ("GET", f"/containers/{SANDBOX_ID}/export"), ("POST", f"/containers/{SANDBOX_ID}/attach"), ("POST", f"/containers/{SANDBOX_ID}/rename"),
        ("POST", f"/containers/{SANDBOX_ID}/../{POSTGRES_ID}/stop"), ("POST", "/containers/x%2F..%2F..%2Fbuild/start"),
        ("POST", f"/containers/{SANDBOX_ID}/start/"), ("POST", f"/containers/{SANDBOX_ID}/start?detachKeys=x"),
        ("POST", "/images/create?fromSrc=http://x/y.tar"), ("POST", "/images/create?fromImage=a&fromSrc=-"),
        ("POST", "/containers/create?name=mpm-postgres-1"), ("POST", "/containers/create"),
    ],
)  # fmt: skip
def test_every_other_request_stops_at_the_gate(ask, docker, method, path):
    response = ask(method, path)
    assert response.status_code in (403, 404)
    assert docker.seen == []


@pytest.mark.parametrize("extra", [{"Privileged": True}, {"User": "0"}, {"user": "0"}, {"AttachStdin": True}, {"Cmd": "sh"}])
def test_commands_cannot_run_as_root(ask, docker, extra):
    assert ask("POST", f"/containers/{SANDBOX_ID}/exec", json={"Cmd": ["id"], **extra}).status_code == 403
    assert docker.seen == []


def test_duplicate_keys_cannot_smuggle_a_second_value(ask, docker):
    """Parsers disagree on which one counts, so Docker only ever sees the gate's own version."""
    raw = '{"Cmd":["a"],"Tty":true,"Tty":false}'
    assert ask("POST", f"/containers/{SANDBOX_ID}/exec", content=raw).status_code == 200
    assert docker.seen == [("POST", f"/containers/{SANDBOX_ID}/exec", {"Cmd": ["a"], "Tty": False})]


def test_bad_bodies_are_refused(ask, docker):
    for content in (b"", b"[]", b"{", b"null", b"[" * 100_000, b" " * 3_000_000):
        assert ask("POST", "/containers/create?name=mpm-sandbox-s1", content=content).status_code == 403
    assert docker.seen == []


def test_docker_being_down_is_reported(config):
    def down(_request):
        raise httpx.ConnectError("no socket")

    async def go():
        transport = httpx.ASGITransport(create_app(config, httpx.MockTransport(down)))
        async with httpx.AsyncClient(transport=transport, base_url="http://gate") as client:
            return await client.get("/_ping")

    response = asyncio.run(go())
    assert response.status_code == 502 and "reachable" in response.json()["message"]


def test_the_gate_does_not_start_without_knowing_its_install():
    with pytest.raises(KeyError):
        config_from_env({"MPM_SANDBOX_NETWORK": "n", "MPM_SANDBOX_WORKSPACES_VOLUME": "v"})


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra rights on Windows")
def test_real_symlink(config, tmp_path):
    (tmp_path / "evil").symlink_to("/")
    with pytest.raises(Refused, match="symlink"):
        policy.mount({**GIT, "Source": "C:/code/evil/etc"}, config)
