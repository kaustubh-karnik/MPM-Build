"""Starting agent runs.

With Redis configured (compose), runs are arq jobs on the worker, so they survive API
restarts and browser disconnects. Without Redis (local dev, tests) they run as asyncio
tasks inside the API process.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import select, update

from app.core.settings import get_mpm_settings
from app.db.models import AgentSession, TaskQueueItem, new_id, utcnow
from app.db.session import session_scope

log = logging.getLogger(__name__)

_local_tasks: set[asyncio.Task] = set()
_pool = None

STRANDED_AFTER = timedelta(minutes=2)


async def _arq_pool():
    global _pool
    if _pool is None:
        from arq import create_pool
        from arq.connections import RedisSettings

        _pool = await create_pool(RedisSettings.from_dsn(get_mpm_settings().redis_url))
    return _pool


def _mark_queued(session_id: str) -> None:
    with session_scope() as db:
        db.execute(
            update(AgentSession)
            .where(AgentSession.id == session_id, AgentSession.status != "running")
            .values(status="queued", status_detail=None, updated_at=utcnow())
        )


async def dispatch(session_id: str) -> None:
    from app.agent.events import append_event

    await asyncio.to_thread(_mark_queued, session_id)
    await asyncio.to_thread(append_event, session_id, "status", {"status": "queued"})
    if get_mpm_settings().redis_url:
        pool = await _arq_pool()
        await pool.enqueue_job("run_agent_session", session_id, _job_id=f"agent:{session_id}:{new_id()}")
        return
    from app.agent.loop import run_session

    task = asyncio.create_task(run_session(session_id))
    _local_tasks.add(task)
    task.add_done_callback(_local_tasks.discard)


async def requeue_stranded() -> int:
    """Queue sessions again whose job was lost: Redis restarted, or was down when they were queued.

    A session that is merely waiting for a free slot gets a second job, which does nothing: only one job can
    claim a session. The fixed job id keeps it to one. Returns how many jobs were added.
    """
    from app.agent import tasks

    def find() -> tuple[list[str], list[str]]:
        with session_scope() as db:
            sessions = select(AgentSession.id).where(
                AgentSession.status == "queued", AgentSession.updated_at < utcnow() - STRANDED_AFTER
            )
            # Tasks normally start when the one before them ends, which a killed worker never gets to.
            projects = select(TaskQueueItem.project_id).where(TaskQueueItem.status == "queued").distinct()
            return list(db.scalars(sessions)), list(db.scalars(projects))

    session_ids, project_ids = await asyncio.to_thread(find)
    added = 0
    if session_ids:
        pool = await _arq_pool()
        for session_id in session_ids:
            job = await pool.enqueue_job("run_agent_session", session_id, _job_id=f"agent:{session_id}:requeue")
            added += job is not None
    for project_id in project_ids:
        await tasks.start_next(project_id)  # does nothing while a task of the project is active
    if added:
        log.info("queued %d waiting session(s) again", added)
    return added


def request_cancel(session_id: str) -> None:
    with session_scope() as db:
        db.execute(update(AgentSession).where(AgentSession.id == session_id).values(cancel_requested=True))
        # A queued run that never started just stops.
        db.execute(
            update(AgentSession)
            .where(AgentSession.id == session_id, AgentSession.status == "queued")
            .values(status="cancelled", status_detail="Stopped before it started.", updated_at=utcnow())
        )


def recover_interrupted(statuses: tuple[str, ...] = ("running", "queued")) -> int:
    """After a restart, runs that were in flight can't continue by themselves: mark them so the UI offers Resume."""
    with session_scope() as db:
        result = db.execute(
            update(AgentSession)
            .where(AgentSession.status.in_(statuses))
            .values(status="interrupted", status_detail="MPM restarted while this was running. Resume to continue.", updated_at=utcnow())
        )
        return result.rowcount or 0
