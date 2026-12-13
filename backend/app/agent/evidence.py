"""The evidence file: what a task's verdict is based on, in one JSON document that can leave MPM.

Written when the verification gate finishes, so it describes the code that was tested, not whatever the branch holds
later. The code is named by its git tree ID. Anyone with the branch can compare it with `git rev-parse HEAD^{tree}`,
and MPM warns before publishing when the two differ.

It holds the names of the project's variables, never their values, and token-shaped strings are removed. It is a
record, not a signature: the SHA-256 in the pull request shows that a file is the one MPM wrote for it, but whoever
can edit the pull request can change that too.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app import __version__
from app.agent import gitops, repo_memory
from app.db.models import AgentEvent, AgentSession
from app.db.session import session_scope

SCHEMA = "mpm-evidence/1"
MAX_CHECKS = 40
MAX_FAILING = 100
RUN_KEYS = ("command", "outcome", "passed", "failed", "errors", "skipped", "exitCode", "durationMs")


def run_record(run: dict | None) -> dict[str, Any] | None:
    if not run:
        return None
    failing = run.get("failingTests") or []
    return {**{k: run.get(k) for k in RUN_KEYS}, "failingTests": failing[:MAX_FAILING], "failingTestsTotal": len(failing)}


def add_check(task: dict[str, Any], step: str, run: dict[str, Any]) -> None:
    """Every run counts, also the ones that failed before a recovery round or a repeat."""
    entry = {"step": step, "finishedAt": _now(), **(run_record(run) or {})}
    task["checks"] = [*(task.get("checks") or []), entry][-MAX_CHECKS:]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _models(db, session_id: str) -> list[dict[str, Any]]:
    """The models that answered, with the number of answers each: a fallback shows up here."""
    counts: dict[str, int] = {}
    for data in db.scalars(select(AgentEvent.data).where(AgentEvent.session_id == session_id, AgentEvent.type == "assistant.message").order_by(AgentEvent.id)):
        name = (data or {}).get("model") or "unknown"
        counts[name] = counts.get(name, 0) + 1
    return [{"model": name, "answers": n} for name, n in counts.items()]


def build(
    session_id: str, *, task: dict[str, Any], tree: str, files: list[Any], environment: dict[str, Any], test_command: str | None, setup_command: str
) -> dict[str, Any]:
    gate = task.get("gate") or {}
    source = task.get("source") or {}
    clean = gate.get("clean")
    with session_scope() as db:
        session = db.get(AgentSession, session_id)
        base, branch, title = session.base_commit, session.branch, session.title
        usage = {"inputTokens": session.input_tokens or 0, "outputTokens": session.output_tokens or 0, "costUsd": round(session.cost_usd or 0.0, 6)}
        models = _models(db, session_id)
    record = {
        "schema": SCHEMA, "createdAt": _now(), "mpmVersion": __version__,
        "task": {"session": session_id, "title": title, "source": {k: source[k] for k in ("kind", "repo", "number", "key", "url") if source.get(k)}},
        "code": {
            "branch": branch, "baseCommit": base, "tree": tree,
            "files": [{"path": f.path, "status": f.status, "additions": f.additions, "deletions": f.deletions} for f in files],
        },
        "environment": environment,
        "commands": {"setup": repo_memory.redact_secrets(setup_command) or None, "test": repo_memory.redact_secrets(test_command or "") or None},
        "result": {
            "verdict": gate.get("verdict"), "reason": gate.get("reason"), "recoveryRounds": task.get("rounds") or 0,
            "reviewRounds": task.get("reviewRounds") or 0, "fixed": gate.get("fixed") or [], "newFailures": gate.get("newFailures") or [],
        },
        "before": run_record(task.get("baseline")), "after": run_record(gate.get("after")),
        "cleanEnvironment": {**clean, "after": run_record(clean.get("after"))} if clean else None,
        "proof": gate.get("proof"), "review": gate.get("review"), "riskyChanges": gate.get("risks") or [], "warnings": gate.get("warnings") or [],
        "checks": task.get("checks") or [],
        "agent": {"models": models, "usage": usage},
    }  # fmt: skip
    return _redact(record)


def _redact(value: Any) -> Any:
    if isinstance(value, str):
        return repo_memory.redact_tokens(value)
    if isinstance(value, list):
        return [_redact(v) for v in value]
    if isinstance(value, dict):
        return {k: _redact(v) for k, v in value.items()}
    return value


def to_bytes(record: dict[str, Any]) -> bytes:
    """Always the same bytes for the same record: the pull request quotes their SHA-256."""
    return (json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()


def digest(record: dict[str, Any]) -> str:
    return hashlib.sha256(to_bytes(record)).hexdigest()


def file_name(session_id: str) -> str:
    return f"mpm-evidence-{session_id[:12]}.json"


def changed_since(record: dict[str, Any], worktree: Path, tree: str) -> list[str]:
    """Files that differ from the code the record is about."""
    tested = record["code"]["tree"]
    if tested == tree:
        return []
    try:
        return gitops.git(worktree, "diff", "--name-only", "--no-renames", tested, tree).splitlines() or ["(unknown)"]
    except gitops.GitError:  # git has cleaned up the tested tree: nothing refers to it once the branch moves on
        return ["(unknown)"]
