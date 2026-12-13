"""Sandbox janitor: runs in the worker every few minutes.

- Stops the sandbox of a session that has been idle for MPM_SANDBOX_IDLE_MINUTES. Stopping keeps
  the container (and whatever was installed in it); the session's next command starts it again.
  The services next to it (databases) are stopped too and keep their data.
- Removes sandboxes whose session no longer exists (deleted while Docker was unreachable, or
  left over from a database reset).

A sandbox whose session is running or queued is never touched.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import timedelta

import httpx
from sqlalchemy import select

from app.agent import store
from app.agent.sandbox import DockerError, _docker_client, resolve_driver
from app.core.settings import get_mpm_settings
from app.db.models import AgentSession, utcnow
from app.db.session import session_scope

log = logging.getLogger(__name__)

STOP_GRACE_SECONDS = 10


@dataclass
class SweepResult:
    stopped: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


def _sessions(ids: list[str]) -> dict[str, tuple[str, object]]:
    """session id -> (status, updated_at) for the sessions that still exist."""
    if not ids:
        return {}
    with session_scope() as db:
        rows = db.execute(
            select(AgentSession.id, AgentSession.status, AgentSession.updated_at).where(AgentSession.id.in_(ids))
        )
        return {row.id: (row.status, row.updated_at) for row in rows}


async def sweep_sandboxes() -> SweepResult:
    result = SweepResult()
    try:
        if await resolve_driver() != "docker":
            return result
    except DockerError:  # running without a sandbox is refused; sessions report why
        return result
    idle_minutes = get_mpm_settings().sandbox_idle_minutes
    try:
        async with _docker_client() as client:
            response = await client.get(
                "/containers/json", params={"all": "true", "filters": json.dumps({"label": ["mpm.session"]})}
            )
            if response.status_code != 200:
                log.warning("sandbox janitor: listing containers failed (HTTP %s)", response.status_code)
                return result
            containers = [c for c in response.json() if (c.get("Labels") or {}).get("mpm.session")]
            sessions = await asyncio.to_thread(_sessions, sorted({c["Labels"]["mpm.session"] for c in containers}))
            cutoff = utcnow() - timedelta(minutes=idle_minutes)
            for container in containers:
                session_id, container_id = container["Labels"]["mpm.session"], container["Id"]
                if session_id not in sessions:
                    await client.delete(f"/containers/{container_id}", params={"force": "true", "v": "true"})
                    result.removed.append(container_id)
                    continue
                status, updated_at = sessions[session_id]
                if idle_minutes <= 0 or container.get("State") != "running" or status in store.ACTIVE_STATUSES:
                    continue
                if updated_at is not None and updated_at > cutoff:
                    continue
                # Look again just before stopping: the session may have been started meanwhile.
                fresh = (await asyncio.to_thread(_sessions, [session_id])).get(session_id)
                if fresh is None or fresh[0] in store.ACTIVE_STATUSES or (fresh[1] is not None and fresh[1] > cutoff):
                    continue
                response = await client.post(f"/containers/{container_id}/stop", params={"t": STOP_GRACE_SECONDS})
                if response.status_code in (204, 304):
                    result.stopped.append(container_id)
    except (httpx.HTTPError, DockerError) as exc:
        log.warning("sandbox janitor: Docker unreachable (%s)", exc)
    if result.stopped or result.removed:
        log.info("sandbox janitor: stopped %d idle, removed %d orphaned", len(result.stopped), len(result.removed))
    return result
