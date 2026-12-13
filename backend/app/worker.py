"""Background worker (arq on Redis).

Runs agent sessions (`run_agent_session`), a heartbeat the API's status page reads, and the
sandbox janitor (`sweep_sandboxes`).

Run with:  arq app.worker.WorkerSettings
"""

from __future__ import annotations

import time

from arq import cron
from arq.connections import RedisSettings

from app.api.health import WORKER_HEARTBEAT_KEY
from app.core.settings import get_mpm_settings


async def heartbeat(ctx) -> None:
    await ctx["redis"].set(WORKER_HEARTBEAT_KEY, str(time.time()), ex=300)


async def ping(ctx, message: str = "pong") -> str:
    return message


async def sweep_sandboxes(ctx) -> None:
    from app.agent.janitor import sweep_sandboxes as sweep

    await sweep()


async def run_agent_session(ctx, session_id: str) -> None:
    from app.agent.loop import run_session

    await run_session(session_id)


async def startup(ctx) -> None:
    from app.agent.runner import recover_interrupted
    from app.db.session import run_migrations

    if get_mpm_settings().auto_migrate:
        run_migrations()
    # A run that was in flight when the worker stopped can't continue by itself.
    recover_interrupted(("running",))
    await heartbeat(ctx)


def _redis_settings() -> RedisSettings:
    url = get_mpm_settings().redis_url
    if not url:
        raise RuntimeError("MPM_REDIS_URL must be set to run the worker.")
    return RedisSettings.from_dsn(url)


class WorkerSettings:
    functions = [ping, run_agent_session]
    job_timeout = 6 * 3600  # agent runs can be long; they pause (and end) on approvals
    max_jobs = 8
    max_tries = 1  # a crashed run is marked interrupted and resumed by the user, not replayed blindly
    cron_jobs = [
        cron(heartbeat, second={0, 30}, run_at_startup=False),
        # Stops idle sessions' sandboxes and removes orphaned ones (app/agent/janitor.py).
        cron(sweep_sandboxes, minute=set(range(0, 60, 5)), second=15, run_at_startup=True),
    ]
    on_startup = startup
    redis_settings = _redis_settings()
