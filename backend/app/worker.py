"""Background worker (arq on Redis).

Runs agent sessions (`run_agent_session`), and next to them: a heartbeat the API's status page reads,
the sandbox janitor, and a check for queued sessions whose job was lost.

Run with:  arq app.worker.WorkerSettings
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from arq import func
from arq.connections import RedisSettings

from app.api.health import WORKER_HEARTBEAT_KEY
from app.core.settings import get_mpm_settings

log = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 30
REQUEUE_SECONDS = 60
JANITOR_SECONDS = 5 * 60


async def ping(ctx, message: str = "pong") -> str:
    return message


async def run_agent_session(ctx, session_id: str) -> None:
    from app.agent.loop import run_session

    await run_session(session_id)


async def _every(seconds: float, name: str, action: Callable[[], Awaitable[object]]) -> None:
    """Not arq cron jobs: those count towards max_jobs, so they would stop while every run slot is taken."""
    while True:
        try:
            await action()
        except Exception:  # noqa: BLE001 - e.g. Redis restarting; the next round tries again
            log.exception("%s failed", name)
        await asyncio.sleep(seconds)


async def startup(ctx) -> None:
    from app.agent.janitor import sweep_sandboxes
    from app.agent.runner import recover_interrupted, requeue_stranded
    from app.db.session import run_migrations

    if get_mpm_settings().auto_migrate:
        run_migrations()
    # A run that was in flight when the worker stopped can't continue by itself.
    recover_interrupted(("running",))

    async def heartbeat() -> None:
        await ctx["redis"].set(WORKER_HEARTBEAT_KEY, str(time.time()), ex=300)

    ctx["background"] = [
        asyncio.create_task(_every(HEARTBEAT_SECONDS, "heartbeat", heartbeat)),
        asyncio.create_task(_every(REQUEUE_SECONDS, "requeue", requeue_stranded)),
        # Stops idle sessions' sandboxes and removes orphaned ones (app/agent/janitor.py).
        asyncio.create_task(_every(JANITOR_SECONDS, "sandbox janitor", sweep_sandboxes)),
    ]


async def shutdown(ctx) -> None:
    tasks = ctx.get("background", [])
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _redis_settings() -> RedisSettings:
    url = get_mpm_settings().redis_url
    if not url:
        raise RuntimeError("MPM_REDIS_URL must be set to run the worker.")
    return RedisSettings.from_dsn(url)


class WorkerSettings:
    # No stored result: a finished job's result would block a new job with the same id (runner.requeue_stranded).
    functions = [ping, func(run_agent_session, keep_result=0)]
    job_timeout = 6 * 3600  # agent runs can be long; they pause (and end) on approvals
    max_jobs = get_mpm_settings().max_concurrent_runs
    max_tries = 1  # a crashed run is marked interrupted and resumed by the user, not replayed blindly
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = _redis_settings()
