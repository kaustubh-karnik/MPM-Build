"""The Docker gate's HTTP side. Started by compose:  uvicorn app.dockergate.main:app

Forwards the requests policy.py allows to the Docker socket. Containers are looked up first and then addressed
by their full id, so every action is on a container of this MPM and no other.
"""

from __future__ import annotations

import json
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from app.dockergate import policy
from app.dockergate.policy import GateConfig, Refused

log = logging.getLogger("uvicorn.error")  # so refusals show up in `docker compose logs docker-gate`

MAX_BODY_BYTES = 2 * 1024 * 1024
_BOOL = re.compile(r"true|false|1|0")
_NUMBER = re.compile(r"\d{1,5}")


def config_from_env(env: dict[str, str] | None = None) -> GateConfig:
    env = dict(os.environ if env is None else env)
    projects = env.get("MPM_PROJECTS_DIR")
    return GateConfig(
        install=env["MPM_INSTALL"],
        workspaces_volume=env["MPM_SANDBOX_WORKSPACES_VOLUME"],
        sandbox_network=env["MPM_SANDBOX_NETWORK"],
        host_projects_dir=env.get("MPM_HOST_PROJECTS_DIR", ""),
        projects_dir=Path(projects) if projects else None,
        max_cpus=float(env.get("MPM_SANDBOX_CPUS") or 2),
        max_memory_mb=int(env.get("MPM_SANDBOX_MEMORY_MB") or 4096),
        egress_volume=env.get("MPM_EGRESS_VOLUME", ""),
        egress_image=env.get("MPM_EGRESS_IMAGE") or "mpm-api:local",
    )


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"message": message}, status_code=status)  # the shape of Docker's own errors


class Gate:
    def __init__(self, config: GateConfig, docker: httpx.AsyncClient):
        self.config, self.docker = config, docker

    # ------------------------------------------------------------ helpers

    async def _body(self, request: Request) -> Any:
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_BODY_BYTES:
                raise Refused("request too large")
        try:
            return json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise Refused("body is not valid JSON") from exc

    async def _inspect(self, ref: str) -> dict[str, Any]:
        """A container of this MPM. Someone else's looks like one that doesn't exist."""
        if policy.CONTAINER_REF.fullmatch(ref):
            response = await self.docker.get(f"/containers/{ref}/json")
            if response.status_code == 200:
                info = response.json()
                if policy.owned(info, self.config):
                    return info
                log.warning("docker gate: refused access to a container that isn't this MPM's")
            elif response.status_code != 404:
                raise HTTPException(502, f"Docker answered HTTP {response.status_code}")
        raise HTTPException(404, "No such container")

    async def _exec(self, request: Request) -> tuple[str, httpx.Response]:
        exec_id = request.path_params["exec_id"]
        if policy.FULL_ID.fullmatch(exec_id):
            response = await self.docker.get(f"/exec/{exec_id}/json")
            if response.status_code == 200:
                await self._inspect(response.json().get("ContainerID") or "")
                return exec_id, response
        raise HTTPException(404, "No such exec")

    async def _forward(self, method: str, path: str, *, params: dict | None = None, body: Any = None) -> Response:
        """Pass the answer on as it arrives: command output and downloads are streams without a time limit."""
        upstream = await self.docker.send(
            self.docker.build_request(method, path, params=params, json=body), stream=True
        )
        headers = {"content-type": upstream.headers["content-type"]} if "content-type" in upstream.headers else {}
        if upstream.status_code in (204, 304):
            await upstream.aclose()
            return Response(status_code=upstream.status_code)

        async def content():
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:  # also when the caller hung up
                await upstream.aclose()

        return StreamingResponse(content(), status_code=upstream.status_code, headers=headers)

    # ------------------------------------------------------------ what is allowed

    async def ping(self, _request: Request) -> Response:
        return await self._forward("GET", "/_ping")

    async def list_containers(self, request: Request) -> Response:
        params = policy.query(request.query_params.multi_items(), {"all": _BOOL, "filters": re.compile(r".{1,2000}")})
        try:
            labels = json.loads(params.get("filters", "{}")).get("label", [])
        except (ValueError, AttributeError, RecursionError) as exc:
            raise Refused("filters is not valid") from exc
        filters = {"label": ["mpm.session", *policy._strings(labels, "filters")]}
        response = await self.docker.get("/containers/json", params={**params, "filters": json.dumps(filters)})
        if response.status_code != 200:
            return _error(502, f"Docker answered HTTP {response.status_code}")
        return JSONResponse([c for c in response.json() if policy.owned_labels(c.get("Labels"), self.config)])

    async def create(self, request: Request) -> Response:
        params = policy.query(request.query_params.multi_items(), {"name": policy.CONTAINER_NAME})
        if "name" not in params:
            raise Refused("a container needs a name")
        body = await self._body(request)
        sandbox_id = policy.service_target(body)
        target = await self._inspect(sandbox_id) if sandbox_id else None
        return await self._forward("POST", "/containers/create", params=params, body=policy.create_body(body, self.config, target))

    async def inspect(self, request: Request) -> Response:
        return JSONResponse(await self._inspect(request.path_params["ref"]))

    async def action(self, request: Request) -> Response:
        """start, stop, restart"""
        action = request.url.path.rsplit("/", 1)[-1]
        params = policy.query(request.query_params.multi_items(), {} if action == "start" else {"t": _NUMBER})
        info = await self._inspect(request.path_params["ref"])
        if action != "stop":
            policy.check_before_start(info, self.config)
        return await self._forward("POST", f"/containers/{info['Id']}/{action}", params=params)

    async def remove(self, request: Request) -> Response:
        params = policy.query(request.query_params.multi_items(), {"force": _BOOL, "v": _BOOL})
        info = await self._inspect(request.path_params["ref"])
        return await self._forward("DELETE", f"/containers/{info['Id']}", params=params)

    async def logs(self, request: Request) -> Response:
        params = policy.query(request.query_params.multi_items(), {"stdout": _BOOL, "stderr": _BOOL, "tail": _NUMBER})
        info = await self._inspect(request.path_params["ref"])
        return await self._forward("GET", f"/containers/{info['Id']}/logs", params=params)

    async def create_exec(self, request: Request) -> Response:
        body = policy.exec_body(await self._body(request))
        info = await self._inspect(request.path_params["ref"])
        return await self._forward("POST", f"/containers/{info['Id']}/exec", body=body)

    async def start_exec(self, request: Request) -> Response:
        body = policy.exec_start_body(await self._body(request))
        exec_id, _ = await self._exec(request)
        return await self._forward("POST", f"/exec/{exec_id}/start", body=body)

    async def inspect_exec(self, request: Request) -> Response:
        _, response = await self._exec(request)
        return JSONResponse(response.json())

    async def pull(self, request: Request) -> Response:
        params = policy.query(request.query_params.multi_items(), {"fromImage": policy.IMAGE, "tag": re.compile(r"[\w.-]{1,128}")})
        if "fromImage" not in params:
            raise Refused("only downloading an image is allowed")
        return await self._forward("POST", "/images/create", params=params)

    def routes(self) -> list[Route]:
        return [
            Route("/_ping", self.ping, methods=["GET"]),
            Route("/containers/json", self.list_containers, methods=["GET"]),
            Route("/containers/create", self.create, methods=["POST"]),
            Route("/containers/{ref}/json", self.inspect, methods=["GET"]),
            Route("/containers/{ref}/logs", self.logs, methods=["GET"]),
            Route("/containers/{ref}/start", self.action, methods=["POST"]),
            Route("/containers/{ref}/stop", self.action, methods=["POST"]),
            Route("/containers/{ref}/restart", self.action, methods=["POST"]),
            Route("/containers/{ref}/exec", self.create_exec, methods=["POST"]),
            Route("/containers/{ref}", self.remove, methods=["DELETE"]),
            Route("/exec/{exec_id}/json", self.inspect_exec, methods=["GET"]),
            Route("/exec/{exec_id}/start", self.start_exec, methods=["POST"]),
            Route("/images/create", self.pull, methods=["POST"]),
        ]


async def _refused(request: Request, exc: Exception) -> Response:
    what = f"{request.method} {request.scope['path'][:200]}: {str(exc)[:500]}"
    log.warning("docker gate: refused %s", what.encode("unicode_escape").decode())  # one line, whatever the caller sent
    return _error(403, f"refused by MPM's Docker gate: {exc}")


async def _http_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, HTTPException)
    if exc.status_code == 405 or exc.detail == "Not Found":  # no such route: not something MPM asks for
        return await _refused(request, Refused("this request isn't allowed"))
    return _error(exc.status_code, str(exc.detail))


async def _docker_down(_request: Request, exc: Exception) -> Response:
    return _error(502, f"Docker isn't reachable from the gate ({type(exc).__name__})")


def create_app(config: GateConfig, transport: httpx.AsyncBaseTransport | None = None) -> Starlette:
    # Reads have no time limit (a test run can be silent for an hour); the caller decides when to give up.
    docker = httpx.AsyncClient(
        transport=transport
        or httpx.AsyncHTTPTransport(uds="/var/run/docker.sock", limits=httpx.Limits(max_connections=None, max_keepalive_connections=20)),
        base_url="http://docker", timeout=httpx.Timeout(None, connect=5), trust_env=False,
    )  # fmt: skip

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        yield
        await docker.aclose()

    app = Starlette(
        routes=Gate(config, docker).routes(), lifespan=lifespan,
        exception_handlers={Refused: _refused, HTTPException: _http_error, httpx.TransportError: _docker_down},
    )  # fmt: skip
    app.router.redirect_slashes = False
    return app


def __getattr__(name: str) -> Starlette:
    """`app` is made when uvicorn asks for it, so tests can import this module without the settings."""
    if name == "app":
        return create_app(config_from_env())
    raise AttributeError(name)
