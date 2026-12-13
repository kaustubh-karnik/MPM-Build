"""Benchmark snapshots: save the results of real task runs so they can be shown later without re-running them.

A snapshot is one JSON file built from what MPM recorded while the tasks ran: each task session's verdict,
test runs before and after, usage, the final diff and its event log (the same log the workspace UI is built
from, so the web app can replay it). Nothing in it is typed in by hand. A SHA-256 digest of the content is
stored with it, so a later edit to the file is detectable.

    python -m app.benchmarks list
    python -m app.benchmarks export --project shopstack --name "ShopStack incidents" > snapshot.json

With Docker (the API container has the database and the worktrees):

    docker compose exec -T api python -m app.benchmarks export --project shopstack \
        --name "ShopStack incidents" > frontend/nextjs/benchmarks/shopstack.json

The web app reads `frontend/nextjs/benchmarks/*.json` at build time and shows them at /benchmarks.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import gitops
from app.agent.delivery import delivery_out
from app.agent.repo_memory import _SECRET_PATTERNS
from app.agent.tasks import task_out
from app.db.models import AgentEvent, AgentSession, Project
from app.db.session import session_scope

SCHEMA = "mpm-benchmark/1"

# Token-shaped secrets only. The generic "password = ..." pattern would also hide ordinary code
# (`password = data.get("password")`) in diffs and tool output, which is exactly what a reviewer wants to see.
_REDACT = [p for p in _SECRET_PATTERNS if "password" not in p.pattern]

MAX_DIFF_CHARS = 200_000
MAX_TOOL_OUTPUT_CHARS = 30_000
_MERGEABLE = {"assistant.delta", "reasoning.delta"}
_UNFINISHED = {"queued", "running"}
# Pseudo-tools MPM runs itself; they are not the agent's tool calls.
_HARNESS_TOOLS = {"setup", "verify", "review"}


class BenchmarkError(Exception):
    pass


# ---------------------------------------------------------------- helpers


def _redact(value: Any) -> Any:
    if isinstance(value, str):
        for pattern in _REDACT:
            value = pattern.sub("[redacted]", value)
        return value
    if isinstance(value, list):
        return [_redact(v) for v in value]
    if isinstance(value, dict):
        return {k: _redact(v) for k, v in value.items()}
    return value


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat().replace("+00:00", "Z")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "benchmark"


def _js_number(x: float) -> str:
    """A float formatted the way JavaScript's String(x) does, so the web app can recompute the digest."""
    if x != x or x in (float("inf"), float("-inf")):
        return "null"
    if x == int(x) and abs(x) < 1e21:
        return str(int(x))
    mantissa, _, exponent = repr(x).partition("e")
    sign = "-" if mantissa.startswith("-") else ""
    int_part, _, frac = mantissa.lstrip("-").partition(".")
    raw = int_part + frac
    stripped = raw.lstrip("0")
    n = len(int_part) + (int(exponent) if exponent else 0) - (len(raw) - len(stripped))  # x = 0.digits × 10^n
    digits = stripped.rstrip("0")
    k = len(digits)
    if k <= n <= 21:
        return sign + digits + "0" * (n - k)
    if 0 < n <= 21:
        return sign + digits[:n] + "." + digits[n:]
    if -6 < n <= 0:
        return sign + "0." + "0" * -n + digits
    e = n - 1
    return sign + digits[0] + ("." + digits[1:] if k > 1 else "") + "e" + ("+" if e > 0 else "-") + str(abs(e))


def canonical_json(value: Any) -> str:
    """Sorted keys, no spaces, JavaScript number formatting: the same text JSON.parse + a sorted stringify gives."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _js_number(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list | tuple):
        return "[" + ",".join(canonical_json(v) for v in value) + "]"
    if isinstance(value, dict):
        items = sorted((str(k), v) for k, v in value.items())
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + canonical_json(v) for k, v in items) + "}"
    raise TypeError(f"not JSON: {type(value).__name__}")


def digest(snapshot: dict[str, Any]) -> str:
    """SHA-256 of the snapshot without its `digest` field, over canonical JSON (see canonical_json)."""
    body = {k: v for k, v in snapshot.items() if k != "digest"}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def _mpm_commit() -> str | None:
    if os.environ.get("MPM_GIT_COMMIT"):
        return os.environ["MPM_GIT_COMMIT"]
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent, capture_output=True, text=True, timeout=5
        )
        return out.stdout.strip() or None if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


IDLE_GAP_SECONDS = 300


def idle_seconds(rows: list[AgentEvent]) -> float:
    """Wall-clock time left out of the timeline by compact_events (gaps past IDLE_GAP_SECONDS)."""
    total = 0.0
    for a, b in zip(rows, rows[1:], strict=False):
        if a.created_at and b.created_at:
            total += max((b.created_at - a.created_at).total_seconds() - IDLE_GAP_SECONDS, 0.0)
    return round(total, 1)


def compact_events(rows: list[AgentEvent]) -> list[dict[str, Any]]:
    """The session's event log, smaller but replaying to the same timeline.

    Runs of streaming deltas are merged into one event, consecutive output chunks of the same tool call too,
    and a tool's output keeps its last MAX_TOOL_OUTPUT_CHARS characters. `t` is milliseconds of active time since the
    first event: a gap longer than IDLE_GAP_SECONDS (a session that errored and was resumed later) counts as
    IDLE_GAP_SECONDS, so a replay doesn't sit still for hours and durations measure the agent, not the wait.
    """
    if not rows:
        return []
    out: list[dict[str, Any]] = []
    output_size: dict[str, int] = {}
    elapsed_ms = 0
    previous = rows[0].created_at
    for row in rows:
        data = dict(row.data or {})
        if row.created_at and previous:
            gap = (row.created_at - previous).total_seconds()
            elapsed_ms += int(min(max(gap, 0.0), IDLE_GAP_SECONDS) * 1000)
            previous = row.created_at
        t = elapsed_ms
        last = out[-1] if out else None
        if last and row.type in _MERGEABLE and last["type"] == row.type:
            last["data"]["text"] = str(last["data"].get("text", "")) + str(data.get("text", ""))
            last["id"], last["t"] = row.id, t
            continue
        if row.type == "tool.output":
            call = str(data.get("callId", ""))
            text = str(data.get("text", ""))
            output_size[call] = output_size.get(call, 0) + len(text)
            if last and last["type"] == "tool.output" and last["data"].get("callId") == call:
                last["data"]["text"] = (str(last["data"]["text"]) + text)[-MAX_TOOL_OUTPUT_CHARS:]
                last["id"], last["t"] = row.id, t
                continue
            data["text"] = text[-MAX_TOOL_OUTPUT_CHARS:]
        out.append({"id": row.id, "type": row.type, "t": t, "data": data})
    return out


LOCKFILES = {"package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Pipfile.lock",
             "uv.lock", "Cargo.lock", "go.sum", "composer.lock", "Gemfile.lock"}


def collapse_lockfiles(text: str) -> tuple[str, list[str]]:
    """Drop the body of generated lockfiles from a diff (keeping each file's header), so a regenerated
    package-lock.json doesn't bury the code change. Returns the new text and the collapsed paths."""
    out: list[str] = []
    collapsed: list[str] = []
    skipping = False
    for line in text.splitlines(keepends=True):
        if line.startswith("diff --git "):
            path = line.rstrip("\n").rsplit(" b/", 1)[-1]
            skipping = path.rsplit("/", 1)[-1] in LOCKFILES
            if skipping:
                collapsed.append(path)
            out.append(line)
        elif skipping and (line.startswith("@@") or line[:1] in "+- \\") and not line.startswith(("--- ", "+++ ")):
            continue
        else:
            out.append(line)
    return "".join(out), collapsed


def _session_diff(session: AgentSession) -> dict[str, Any] | None:
    worktree = Path(session.worktree_path)
    if not worktree.exists():
        return None
    try:
        text = gitops.diff_text(worktree, session.base_commit)
    except Exception:  # noqa: BLE001 - a missing or broken worktree just means no diff in the snapshot
        return None
    files = [
        {"path": f.path, "oldPath": f.old_path, "status": f.status, "additions": f.additions, "deletions": f.deletions}
        for f in gitops.parse_diff(text)
    ]
    text, collapsed = collapse_lockfiles(text)
    for f in files:
        if f["path"] in collapsed:
            f["collapsed"] = True  # generated lockfile: counted, but its lines aren't in the snapshot
    truncated = len(text) > MAX_DIFF_CHARS
    return {
        "text": text[:MAX_DIFF_CHARS],
        "truncated": truncated,
        "files": files,
        # Totals count code, not regenerated lockfiles (their own counts stay on each file entry).
        "additions": sum(f["additions"] for f in files if not f.get("collapsed")),
        "deletions": sum(f["deletions"] for f in files if not f.get("collapsed")),
    }


def _task_record(db: Session, session: AgentSession) -> dict[str, Any]:
    rows = list(db.scalars(select(AgentEvent).where(AgentEvent.session_id == session.id).order_by(AgentEvent.id)))
    events = compact_events(rows)
    models = sorted({str(e["data"]["model"]) for e in events if e["type"] == "assistant.message" and e["data"].get("model")})
    model_calls = sum(1 for e in events if e["type"] == "usage")
    tool_calls = sum(1 for e in events if e["type"] == "tool.start" and e["data"].get("name") not in _HARNESS_TOOLS)
    started = rows[0].created_at if rows else session.created_at
    ended = rows[-1].created_at if rows else session.updated_at
    task = task_out(session.task)
    return {
        "id": session.id,
        "title": session.title,
        "kind": session.kind,
        "mode": session.mode,
        "status": session.status,
        "statusDetail": session.status_detail,
        "branch": session.branch,
        "baseCommit": session.base_commit,
        "startedAt": _iso(started),
        "endedAt": _iso(ended),
        # Active time: idle gaps (an errored session resumed later) are capped, see compact_events.
        "durationSeconds": round(events[-1]["t"] / 1000, 1) if events else None,
        "idleSecondsExcluded": idle_seconds(rows),
        "models": models,
        "usage": {
            "inputTokens": session.input_tokens or 0,
            "outputTokens": session.output_tokens or 0,
            "cacheReadTokens": session.cache_read_tokens or 0,
            "cacheWriteTokens": session.cache_write_tokens or 0,
            "costUsd": round(session.cost_usd or 0.0, 6),
            "modelCalls": model_calls,
            "toolCalls": tool_calls,
            # False when the model was called but the provider reported no token counts (e.g. Gemini's
            # OpenAI-compatible streaming), so the page says "not reported" instead of showing 0.
            "tokensReported": bool(session.input_tokens or session.output_tokens) or model_calls == 0,
        },
        "task": task,
        "delivery": delivery_out(session.delivery),
        "diff": _session_diff(session),
        "events": events,
    }


def _summary(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    verdicts: dict[str, int] = {}
    for t in tasks:
        verdict = ((t.get("task") or {}).get("gate") or {}).get("verdict") or "none"
        verdicts[verdict] = verdicts.get(verdict, 0) + 1
    gated = sum(n for v, n in verdicts.items() if v not in ("none", "unverified"))
    starts = [t["startedAt"] for t in tasks if t["startedAt"]]
    ends = [t["endedAt"] for t in tasks if t["endedAt"]]
    usage = [t["usage"] for t in tasks]
    return {
        "tasks": len(tasks),
        "verdicts": verdicts,
        "passed": verdicts.get("passed", 0),
        # Share of tasks the gate could judge that it judged "passed".
        "passRate": round(verdicts.get("passed", 0) / gated, 4) if gated else None,
        "recoveryRounds": sum(((t.get("task") or {}).get("rounds") or 0) for t in tasks),
        "pullRequests": sum(1 for t in tasks if (t.get("delivery") or {}).get("prUrl")),
        "tokensReportedFor": sum(1 for u in usage if u["tokensReported"]),
        "inputTokens": sum(u["inputTokens"] for u in usage),
        "outputTokens": sum(u["outputTokens"] for u in usage),
        "cacheReadTokens": sum(u["cacheReadTokens"] for u in usage),
        "costUsd": round(sum(u["costUsd"] for u in usage), 4),
        "modelCalls": sum(u["modelCalls"] for u in usage),
        "toolCalls": sum(u["toolCalls"] for u in usage),
        "agentSeconds": round(sum(t["durationSeconds"] or 0 for t in tasks), 1),
        "startedAt": min(starts) if starts else None,
        "endedAt": max(ends) if ends else None,
    }


# ---------------------------------------------------------------- export


def find_project(db: Session, ref: str) -> Project:
    project = db.get(Project, ref)
    if project:
        return project
    matches = [p for p in db.scalars(select(Project)) if p.name.lower() == ref.lower()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise BenchmarkError(f"No project with id or name {ref!r}. Try: python -m app.benchmarks list")
    raise BenchmarkError(f"Several projects are named {ref!r}; pass the project id instead.")


def build_snapshot(
    db: Session,
    project: Project,
    *,
    name: str,
    snapshot_id: str | None = None,
    description: str | None = None,
    session_ids: list[str] | None = None,
    since: datetime | None = None,
    include_chats: bool = False,
) -> dict[str, Any]:
    query = select(AgentSession).where(AgentSession.project_id == project.id).order_by(AgentSession.created_at)
    sessions = list(db.scalars(query))
    if session_ids:
        wanted = set(session_ids)
        sessions = [s for s in sessions if s.id in wanted]
        missing = wanted - {s.id for s in sessions}
        if missing:
            raise BenchmarkError(f"Not sessions of {project.name}: {', '.join(sorted(missing))}")
    else:
        sessions = [s for s in sessions if include_chats or s.kind == "task"]
    if since:
        sessions = [s for s in sessions if s.created_at and s.created_at >= since.replace(tzinfo=None)]
    unfinished = [s.title for s in sessions if s.status in _UNFINISHED]
    if unfinished:
        raise BenchmarkError(f"Still running; export when they are done: {', '.join(unfinished)}")
    if not sessions:
        raise BenchmarkError(f"No finished task sessions found in {project.name}.")

    tasks = [_task_record(db, s) for s in sessions]
    settings = project.settings or {}
    snapshot: dict[str, Any] = {
        "schema": SCHEMA,
        "id": snapshot_id or _slug(name),
        "name": name,
        "description": description,
        "recordedAt": _iso(datetime.now(UTC)),
        "mpmCommit": _mpm_commit(),
        "project": {
            "name": project.name,
            "remoteUrl": re.sub(r"//[^/@]+@", "//", project.remote_url) if project.remote_url else None,
            "baseBranch": project.base_branch,
            "testCommand": settings.get("test_command"),
            "setupCommand": settings.get("setup_command"),
        },
        "models": sorted({m for t in tasks for m in t["models"]}),
        "summary": _summary(tasks),
        "tasks": tasks,
    }
    snapshot = _redact(snapshot)
    snapshot["digest"] = digest(snapshot)
    return snapshot


# ---------------------------------------------------------------- CLI


def _cmd_list(_args: argparse.Namespace) -> int:
    with session_scope() as db:
        for project in db.scalars(select(Project).order_by(Project.created_at)):
            sessions = list(db.scalars(select(AgentSession).where(AgentSession.project_id == project.id)))
            tasks = [s for s in sessions if s.kind == "task"]
            done = [s for s in tasks if s.status not in _UNFINISHED]
            print(f"{project.id}  {project.name}  ({len(done)}/{len(tasks)} task sessions finished, {len(sessions)} sessions)")
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    since = datetime.fromisoformat(args.since) if args.since else None
    with session_scope() as db:
        project = find_project(db, args.project)
        snapshot = build_snapshot(
            db, project, name=args.name or project.name, snapshot_id=args.id, description=args.description,
            session_ids=args.session or None, since=since, include_chats=args.include_chats,
        )  # fmt: skip
    text = json.dumps(snapshot, ensure_ascii=False, indent=1)
    if args.out and args.out != "-":
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    s = snapshot["summary"]
    print(
        f"Exported {s['tasks']} task(s) from {project.name}: {s['passed']} passed, "
        f"${s['costUsd']:.2f}, digest {snapshot['digest'][:12]}",
        file=sys.stderr,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.benchmarks", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="List projects and how many task sessions they have.")
    export = sub.add_parser("export", help="Write a snapshot of a project's finished task sessions as JSON.")
    export.add_argument("--project", required=True, help="Project id or name.")
    export.add_argument("--name", help="Title shown on the benchmarks page (default: the project name).")
    export.add_argument("--id", help="Snapshot id used in the URL (default: from the name).")
    export.add_argument("--description", help="One or two sentences shown under the title.")
    export.add_argument("--session", action="append", help="Only this session id (repeatable).")
    export.add_argument("--since", help="Only sessions created at or after this ISO date/time (UTC).")
    export.add_argument("--include-chats", action="store_true", help="Include chat sessions, not only tasks.")
    export.add_argument("--out", help="Write to this file instead of stdout.")
    args = parser.parse_args(argv)
    try:
        return _cmd_list(args) if args.command == "list" else _cmd_export(args)
    except BenchmarkError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
