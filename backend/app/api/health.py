"""Liveness/readiness probes and a detailed system status for the UI."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app import __version__
from app.auth.deps import require_user
from app.core.settings import get_mpm_settings
from app.db.session import check_database

router = APIRouter(tags=["health"])

WORKER_HEARTBEAT_KEY = "mpm:worker:heartbeat"
WORKER_STALE_AFTER_SECONDS = 90


def _check_db() -> dict[str, Any]:
    try:
        check_database()
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001 - report any failure as not ready
        return {"ok": False, "error": type(exc).__name__}


def _check_redis() -> dict[str, Any]:
    url = get_mpm_settings().redis_url
    if not url:
        return {"ok": True, "configured": False}
    try:
        import redis

        client = redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)
        client.ping()
        raw = client.get(WORKER_HEARTBEAT_KEY)
        worker: dict[str, Any]
        if raw is None:
            worker = {"ok": False, "lastSeenSecondsAgo": None}
        else:
            age = max(0.0, time.time() - float(raw))
            worker = {"ok": age <= WORKER_STALE_AFTER_SECONDS, "lastSeenSecondsAgo": round(age, 1)}
        return {"ok": True, "configured": True, "worker": worker}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "configured": True, "error": type(exc).__name__}


@router.get("/healthz")
def healthz():
    """Liveness: the process is up."""
    return {"status": "ok"}


@router.get("/readyz")
def readyz():
    """Readiness: dependencies needed to serve requests are reachable."""
    db = _check_db()
    redis_status = _check_redis()
    ready = db["ok"] and redis_status["ok"]
    body = {"status": "ready" if ready else "not_ready", "database": db["ok"], "redis": redis_status["ok"]}
    return JSONResponse(body, status_code=200 if ready else 503)


@router.get("/api/system/status")
def system_status(_user=Depends(require_user)):
    settings = get_mpm_settings()
    db_url = settings.resolved_database_url
    return {
        "version": __version__,
        "database": {**_check_db(), "backend": db_url.split(":", 1)[0]},
        "redis": _check_redis(),
        "projectsDir": str(settings.projects_dir) if settings.projects_dir else None,
    }
