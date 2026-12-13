"""A clean environment for the verification gate: a fresh checkout of the agent's change with a sandbox of its own.

The agent works in one sandbox for the whole session, so its tests can pass because of something that only exists
there: a package installed by hand, a file git ignores, rows left in a database. Nothing of that is in here.
Without Docker there is only the fresh checkout (`isolated` is False): that still catches files missing from the change.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.agent import gitops
from app.agent.sandbox import DockerError, DockerSandbox, Sandbox, sandbox_for
from app.agent.store import SessionInfo

log = logging.getLogger(__name__)

PURPOSE = "verify"


@dataclass
class Room:
    sandbox: Sandbox
    worktree: Path

    @property
    def isolated(self) -> bool:
        return isinstance(self.sandbox, DockerSandbox)


def room_path(session_worktree: Path) -> Path:
    return session_worktree.with_name(f"{session_worktree.name}-{PURPOSE}")


@asynccontextmanager
async def clean_room(info: SessionInfo, commit: str, progress: Callable[[str], Awaitable[None]]) -> AsyncIterator[Room]:
    """Check `commit` out next to the session's worktree and give it a new sandbox. Everything is removed afterwards."""
    path = room_path(info.worktree)
    sandbox = await sandbox_for(info.id, info.project_settings, worktree=path, repo_path=info.repo_path, purpose=PURPOSE)
    if isinstance(sandbox, DockerSandbox):
        sandbox.on_progress = progress

    async def remove() -> None:
        try:
            await sandbox.stop()
        except (httpx.HTTPError, DockerError):
            log.warning("couldn't remove the verification sandbox of session %s; the janitor will", info.id, exc_info=True)
        await asyncio.to_thread(gitops.remove_worktree, info.repo_path, path)

    await remove()  # a worker that crashed mid-check may have left one
    try:
        await asyncio.to_thread(gitops.add_detached_worktree, info.repo_path, path, commit)
        yield Room(sandbox, path)
    finally:
        await remove()
