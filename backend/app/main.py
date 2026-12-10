"""MPM API entry point.

    uvicorn app.main:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api import auth, delivery, health, integrations, llm, projects, sessions
from app.core.settings import get_mpm_settings
from app.db.session import run_migrations

logger = logging.getLogger("mpm")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_mpm_settings()
    if settings.auto_migrate:
        run_migrations()
    if not settings.redis_url:
        # Without a worker, agent runs live in this process; any that were running died with it.
        from app.agent.runner import recover_interrupted

        recover_interrupted()
    logger.info("MPM %s ready (database: %s)", __version__, settings.resolved_database_url.split(":", 1)[0])
    yield


def create_app() -> FastAPI:
    settings = get_mpm_settings()
    app = FastAPI(title="MPM Build", version=__version__, lifespan=lifespan)

    # The web UI normally proxies API calls (same origin), so CORS only matters
    # for clients that call the API directly from another origin.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(llm.router)
    app.include_router(projects.router)
    app.include_router(sessions.router)
    app.include_router(integrations.router)
    app.include_router(delivery.router)
    return app


app = create_app()
