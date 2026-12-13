"""Agent sessions API: create, message, stream events, approve, cancel, diff, files, rewind."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import gitops, repo_memory, runner, store
from app.agent.delivery import delivery_out
from app.agent.events import events_after
from app.agent.permissions import MODES, always_allow_rule
from app.agent.sandbox import SandboxEnvironmentError, resolve_driver, sandbox_for
from app.agent.sessions import SessionError, append_event_in, create_session, delete_session_files, rewind
from app.agent.tasks import task_out
from app.agent.tools.base import is_binary, project_files
from app.api.projects import get_project_or_404
from app.auth.deps import require_user
from app.db.models import AgentSession, Approval, Checkpoint, LlmModel, MemorySuggestion, Project, User, utcnow
from app.db.session import get_db, session_scope

router = APIRouter(tags=["sessions"])

MAX_FILE_BYTES = 1_000_000
MAX_DIFF_LINES_PER_FILE = 3000
SSE_POLL_SECONDS = 0.4
SSE_HEARTBEAT_SECONDS = 15


class SessionOut(BaseModel):
    id: str
    projectId: str
    title: str
    kind: str
    mode: str
    status: str
    statusDetail: str | None
    modelRef: str | None
    branch: str
    baseCommit: str
    todos: list[Any]
    inputTokens: int
    outputTokens: int
    cacheReadTokens: int = 0
    cacheWriteTokens: int = 0
    costUsd: float
    budgetUsd: float | None
    task: dict[str, Any] | None = None
    delivery: dict[str, Any] | None = None
    createdAt: datetime
    updatedAt: datetime


class SessionCreate(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    message: str | None = Field(default=None, max_length=100_000)
    mode: str | None = None
    modelRef: str | None = None
    budgetUsd: float | None = Field(default=None, ge=0)


class SessionUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    mode: str | None = None
    modelRef: str | None = None  # "" clears it (use the Main role)
    budgetUsd: float | None = Field(default=None, ge=0)
    clearBudget: bool = False


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)


class ApprovalDecision(BaseModel):
    decision: str = Field(pattern="^(approve|deny)$")
    always: bool = False
    note: str | None = Field(default=None, max_length=2000)


class RevertIn(BaseModel):
    path: str
    hunkIndex: int | None = None


class RewindIn(BaseModel):
    checkpointId: str
    code: bool = True
    conversation: bool = True


def _out(s: AgentSession) -> SessionOut:
    return SessionOut(
        id=s.id, projectId=s.project_id, title=s.title, kind=s.kind, mode=s.mode, status=s.status,
        statusDetail=s.status_detail, modelRef=s.model_ref, branch=s.branch, baseCommit=s.base_commit,
        todos=s.todos or [], inputTokens=s.input_tokens or 0, outputTokens=s.output_tokens or 0,
        cacheReadTokens=s.cache_read_tokens or 0, cacheWriteTokens=s.cache_write_tokens or 0,
        costUsd=s.cost_usd or 0.0, budgetUsd=s.budget_usd,
        task=task_out(s.task), delivery=delivery_out(s.delivery), createdAt=s.created_at, updatedAt=s.updated_at,
    )  # fmt: skip


def _bad_request(message: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"message": message})


def _conflict(message: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"message": message})


def _get(db: Session, session_id: str) -> AgentSession:
    session = db.get(AgentSession, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail={"message": "Session not found"})
    return session


def _check_model(db: Session, model_ref: str | None) -> None:
    if model_ref:
        model = db.get(LlmModel, model_ref)
        if model is None or not model.enabled:
            raise _bad_request("That model doesn't exist or isn't enabled.")


def _title_from(message: str) -> str:
    line = next((ln.strip() for ln in message.splitlines() if ln.strip()), "New session")
    return line[:80] + ("…" if len(line) > 80 else "")


# ---------------------------------------------------------------- sessions


@router.get("/api/projects/{project_id}/sessions", response_model=list[SessionOut])
def list_sessions(project_id: str, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    get_project_or_404(db, project_id)
    rows = db.scalars(
        select(AgentSession).where(AgentSession.project_id == project_id).order_by(AgentSession.updated_at.desc())
    ).all()
    return [_out(s) for s in rows]


@router.post("/api/projects/{project_id}/sessions", response_model=SessionOut, status_code=201)
async def new_session(project_id: str, payload: SessionCreate, _user: User = Depends(require_user)):
    if payload.mode is not None and payload.mode not in MODES:
        raise _bad_request(f"Mode must be one of {', '.join(MODES)}.")
    title = payload.title or (_title_from(payload.message) if payload.message else None)

    def create():
        with session_scope() as db:
            project = get_project_or_404(db, project_id)
            _check_model(db, payload.modelRef)
            session = create_session(db, project, title=title, mode=payload.mode, model_ref=payload.modelRef)
            session.budget_usd = payload.budgetUsd
            if payload.message:
                store.add_message(session.id, "user", payload.message, db=db)
                append_event_in(db, session.id, "user.message", {"content": payload.message})
            db.flush()
            return _out(session)

    try:
        out = await asyncio.to_thread(create)
    except SessionError as exc:
        raise _bad_request(str(exc)) from exc
    if payload.message:
        await runner.dispatch(out.id)
        out.status = "queued"
    return out


@router.get("/api/sessions/{session_id}", response_model=SessionOut)
def get_session(session_id: str, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    return _out(_get(db, session_id))


@router.patch("/api/sessions/{session_id}", response_model=SessionOut)
def update_session(session_id: str, payload: SessionUpdate, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    session = _get(db, session_id)
    if payload.title is not None and payload.title.strip():
        session.title = payload.title.strip()
    if payload.mode is not None:
        if payload.mode not in MODES:
            raise _bad_request(f"Mode must be one of {', '.join(MODES)}.")
        session.mode = payload.mode
        append_event_in(db, session.id, "mode", {"mode": payload.mode})
    if payload.modelRef is not None:
        _check_model(db, payload.modelRef or None)
        session.model_ref = payload.modelRef or None
    if payload.clearBudget:
        session.budget_usd = None
    elif payload.budgetUsd is not None:
        session.budget_usd = payload.budgetUsd
    db.commit()
    return _out(session)


@router.delete("/api/sessions/{session_id}", status_code=204)
async def delete_session(session_id: str, deleteBranch: bool | None = None, _user: User = Depends(require_user)):
    with session_scope() as db:
        session = _get(db, session_id)
        if session.status in store.ACTIVE_STATUSES:
            raise _conflict("Stop the agent before deleting the session.")
        sandbox_id, project_settings = session.sandbox_id, dict(session.project.settings or {})
    if sandbox_id:
        try:
            await (await sandbox_for(session_id, project_settings, sandbox_id)).stop()
        except Exception:  # noqa: BLE001 - the janitor (agent/janitor.py) removes leftovers
            pass

    def remove():
        with session_scope() as db:
            session = _get(db, session_id)
            delete_session_files(session, session.project, delete_branch=deleteBranch)
            db.delete(session)

    await asyncio.to_thread(remove)
    return Response(status_code=204)


# ---------------------------------------------------------------- conversation


@router.post("/api/sessions/{session_id}/messages", response_model=SessionOut)
async def send_message(session_id: str, payload: MessageIn, _user: User = Depends(require_user)):
    def write():
        with session_scope() as db:
            session = _get(db, session_id)
            if session.status in store.ACTIVE_STATUSES:
                raise _conflict("The agent is working. Wait for it, or stop it first.")
            messages = store.messages_for(session_id)
            pending = store.pending_tool_calls(messages)
            question = next((c for c in pending if c.get("name") == "ask_user"), None)
            if session.status == "awaiting_input" and question is not None:
                # The reply answers the agent's question.
                store.add_message(session_id, "tool", f"The user answered: {payload.content}", tool_call_id=question["id"], name="ask_user", db=db)
                append_event_in(db, session_id, "user.message", {"content": payload.content, "answers": question["id"]})
            else:
                store.close_pending_calls(db, session_id, "Not run: the user sent a new message instead of approving.")
                store.add_message(session_id, "user", payload.content, db=db)
                append_event_in(db, session_id, "user.message", {"content": payload.content})
            if session.title == "New session":
                session.title = _title_from(payload.content)
            db.flush()
            return _out(session)

    out = await asyncio.to_thread(write)
    await runner.dispatch(session_id)
    out.status = "queued"
    return out


@router.post("/api/sessions/{session_id}/approvals/{approval_id}", response_model=SessionOut)
async def decide_approval(session_id: str, approval_id: str, payload: ApprovalDecision, _user: User = Depends(require_user)):
    def write():
        with session_scope() as db:
            session = _get(db, session_id)
            approval = db.get(Approval, approval_id)
            if approval is None or approval.session_id != session_id:
                raise HTTPException(status_code=404, detail={"message": "Approval not found"})
            if approval.status != "pending":
                raise _conflict("This request was already answered.")
            approval.status = "approved" if payload.decision == "approve" else "denied"
            approval.note = payload.note
            approval.decided_at = utcnow()
            if payload.always and payload.decision == "approve":
                project = session.project
                settings = dict(project.settings or {})
                rule = always_allow_rule(approval.tool, approval.arguments or {})
                rules = [r for r in settings.get("permission_rules") or [] if r != rule]
                settings["permission_rules"] = [*rules, rule]
                project.settings = settings
            append_event_in(
                db, session_id, "approval.decided",
                {"approvalId": approval_id, "callId": approval.tool_call_id, "decision": approval.status, "always": payload.always, "note": payload.note},
            )  # fmt: skip
            still_pending = db.scalar(select(Approval).where(Approval.session_id == session_id, Approval.status == "pending", Approval.id != approval_id))
            db.flush()
            return _out(session), still_pending is None

    out, resume = await asyncio.to_thread(write)
    if resume:
        await runner.dispatch(session_id)
        out.status = "queued"
    return out


@router.post("/api/sessions/{session_id}/cancel", response_model=SessionOut)
async def cancel(session_id: str, _user: User = Depends(require_user)):
    def write():
        with session_scope() as db:
            session = _get(db, session_id)
            if session.status in ("awaiting_approval", "awaiting_input"):
                store.close_pending_calls(db, session_id, "Not run: the user stopped the agent.")
                session.status = "cancelled"
                session.status_detail = "Stopped by the user."
                append_event_in(db, session_id, "status", {"status": "cancelled", "detail": "Stopped by the user."})
            db.flush()

    await asyncio.to_thread(write)
    await asyncio.to_thread(runner.request_cancel, session_id)
    with session_scope() as db:
        return _out(_get(db, session_id))


@router.post("/api/sessions/{session_id}/resume", response_model=SessionOut)
async def resume(session_id: str, _user: User = Depends(require_user)):
    with session_scope() as db:
        session = _get(db, session_id)
        if session.status in store.ACTIVE_STATUSES:
            raise _conflict("Already running.")
        if session.status in ("awaiting_approval", "awaiting_input"):
            raise _conflict("Answer the pending request first.")
        out = _out(session)
    await runner.dispatch(session_id)
    out.status = "queued"
    return out


@router.get("/api/sessions/{session_id}/events")
async def stream_events(session_id: str, request: Request, after: int = 0, follow: bool = True, _user: User = Depends(require_user)):
    with session_scope() as db:
        _get(db, session_id)
    header = request.headers.get("last-event-id")
    cursor = int(header) if header and header.isdigit() else after

    if not follow:
        rows = await asyncio.to_thread(events_after, session_id, cursor, 5000)
        return [{"id": r.id, "type": r.type, "data": r.data} for r in rows]

    async def generate():
        nonlocal cursor
        last_sent = time.monotonic()
        yield "retry: 2000\n\n"
        while True:
            if await request.is_disconnected():
                break
            rows = await asyncio.to_thread(events_after, session_id, cursor)
            for row in rows:
                cursor = row.id
                yield f"id: {row.id}\nevent: {row.type}\ndata: {json.dumps(row.data, default=str)}\n\n"
                last_sent = time.monotonic()
            if not rows:
                if time.monotonic() - last_sent > SSE_HEARTBEAT_SECONDS:
                    yield ": keep-alive\n\n"
                    last_sent = time.monotonic()
                await asyncio.sleep(SSE_POLL_SECONDS)

    return StreamingResponse(
        generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


# ---------------------------------------------------------------- code


def _worktree(db: Session, session_id: str) -> tuple[AgentSession, Path]:
    session = _get(db, session_id)
    worktree = Path(session.worktree_path)
    if not worktree.is_dir():
        raise HTTPException(status_code=410, detail={"message": "This session's worktree no longer exists."})
    return session, worktree


@router.get("/api/sessions/{session_id}/diff")
async def get_diff(session_id: str, _user: User = Depends(require_user)):
    with session_scope() as db:
        session, worktree = _worktree(db, session_id)
        base = session.base_commit

    def compute():
        files = gitops.parse_diff(gitops.diff_text(worktree, base))
        out = []
        for f in files:
            truncated = sum(len(h.lines) for h in f.hunks) > MAX_DIFF_LINES_PER_FILE
            out.append(
                {
                    "path": f.path, "oldPath": f.old_path, "status": f.status, "additions": f.additions, "deletions": f.deletions,
                    "truncated": truncated,
                    "hunks": [] if truncated else [{"header": h.header, "lines": h.lines} for h in f.hunks],
                }
            )  # fmt: skip
        return out

    files = await asyncio.to_thread(compute)
    return {
        "baseCommit": base,
        "files": files,
        "additions": sum(f["additions"] for f in files),
        "deletions": sum(f["deletions"] for f in files),
    }


@router.post("/api/sessions/{session_id}/diff/revert")
async def revert(session_id: str, payload: RevertIn, _user: User = Depends(require_user)):
    with session_scope() as db:
        session, worktree = _worktree(db, session_id)
        if session.status in store.ACTIVE_STATUSES:
            raise _conflict("Stop the agent before changing files.")
        base = session.base_commit
    try:
        await asyncio.to_thread(gitops.revert_change, worktree, base, payload.path, payload.hunkIndex)
    except gitops.GitError as exc:
        raise _bad_request(str(exc)) from exc
    with session_scope() as db:
        append_event_in(db, session_id, "diff.reverted", {"path": payload.path, "hunkIndex": payload.hunkIndex})
        # The model should know the user undid part of its work.
        what = f"change #{payload.hunkIndex + 1} in" if payload.hunkIndex is not None else "all changes to"
        store.add_message(session_id, "user", f"[The user reverted {what} {payload.path}.]", db=db)
    return {"ok": True}


@router.get("/api/sessions/{session_id}/files")
async def list_files(session_id: str, _user: User = Depends(require_user)):
    with session_scope() as db:
        session, worktree = _worktree(db, session_id)
        base = session.base_commit

    def compute():
        files = project_files(worktree)
        changed = {}
        for f in gitops.parse_diff(gitops.diff_text(worktree, base)):
            changed[f.path] = f.status
        return files, changed

    files, changed = await asyncio.to_thread(compute)
    return {"files": files[:20000], "truncated": len(files) > 20000, "changed": changed}


@router.get("/api/sessions/{session_id}/file")
async def read_file(session_id: str, path: str, _user: User = Depends(require_user)):
    with session_scope() as db:
        session, worktree = _worktree(db, session_id)
        base = session.base_commit
    root = worktree.resolve()
    target = (root / path).resolve()
    if root not in target.parents or ".git" in target.relative_to(root).parts:
        raise _bad_request("Invalid path.")
    rel = target.relative_to(root).as_posix()
    if not target.is_file():
        original = await asyncio.to_thread(gitops.git, worktree, "show", f"{base}:{rel}", check=False)
        if original:
            return {"path": rel, "deleted": True, "binary": False, "content": original[:MAX_FILE_BYTES], "truncated": len(original) > MAX_FILE_BYTES}
        raise HTTPException(status_code=404, detail={"message": "File not found"})
    if is_binary(target):
        return {"path": rel, "binary": True, "size": target.stat().st_size, "content": None}
    data = target.read_bytes()[:MAX_FILE_BYTES]
    return {
        "path": rel, "binary": False, "deleted": False, "content": data.decode("utf-8", errors="replace"),
        "truncated": target.stat().st_size > MAX_FILE_BYTES,
    }  # fmt: skip


@router.get("/api/sessions/{session_id}/checkpoints")
def list_checkpoints(session_id: str, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    _get(db, session_id)
    rows = db.scalars(select(Checkpoint).where(Checkpoint.session_id == session_id).order_by(Checkpoint.number)).all()
    return [
        {"id": c.id, "number": c.number, "label": c.label, "filesChanged": c.files_changed, "createdAt": c.created_at}
        for c in rows
    ]


@router.post("/api/sessions/{session_id}/rewind", response_model=SessionOut)
async def rewind_session(session_id: str, payload: RewindIn, _user: User = Depends(require_user)):
    if not payload.code and not payload.conversation:
        raise _bad_request("Choose code, conversation, or both.")

    def run():
        with session_scope() as db:
            session = _get(db, session_id)
            checkpoint = db.get(Checkpoint, payload.checkpointId)
            if checkpoint is None or checkpoint.session_id != session_id:
                raise HTTPException(status_code=404, detail={"message": "Checkpoint not found"})
            rewind(db, session, checkpoint, code=payload.code, conversation=payload.conversation)
            db.flush()
            return _out(session)

    try:
        return await asyncio.to_thread(run)
    except (SessionError, gitops.GitError) as exc:
        raise _bad_request(str(exc)) from exc


@router.get("/api/agent/environment")
async def environment(_user: User = Depends(require_user)):
    """What the UI shows about where commands run."""
    try:
        driver, problem = await resolve_driver(), None
    except SandboxEnvironmentError as exc:
        driver, problem = "refused", str(exc)
    with session_scope() as db:
        projects = db.scalar(select(Project.id).limit(1))
    return {"sandbox": driver, "isolated": driver == "docker", "problem": problem, "hasProjects": projects is not None}


# ---------------------------------------------------------------- repo memory suggestions


class MemoryDecision(BaseModel):
    decision: str = Field(pattern="^(accept|reject)$")
    # Optional edits before accepting.
    section: str | None = None
    title: str | None = Field(default=None, max_length=200)
    body: str | None = Field(default=None, max_length=4000)


@router.get("/api/sessions/{session_id}/memory")
def list_memory_suggestions(session_id: str, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    session = _get(db, session_id)
    return {
        "path": repo_memory.index_path(dict(session.project.settings or {})),
        "suggestions": store.list_suggestions(session_id=session_id),
    }


@router.post("/api/sessions/{session_id}/memory/{suggestion_id}")
async def decide_memory(session_id: str, suggestion_id: str, payload: MemoryDecision, _user: User = Depends(require_user)):
    """Accept (write into the session's worktree, so it shows in the diff) or reject a suggestion."""
    with session_scope() as db:
        session, worktree = _worktree(db, session_id)
        row = db.get(MemorySuggestion, suggestion_id)
        if row is None or row.session_id != session_id:
            raise HTTPException(status_code=404, detail={"message": "Suggestion not found."})
        if row.status != "pending":
            raise _conflict(f"This suggestion was already {row.status}.")
        settings = dict(session.project.settings or {})
        changed: list[str] = []
        if payload.decision == "accept":
            try:
                section, title, body = repo_memory.check_suggestion(
                    payload.section or row.section, payload.title or row.title, payload.body or row.body
                )
                changed = await asyncio.to_thread(repo_memory.apply_suggestion, worktree, settings, section, title, body)
            except repo_memory.MemoryRejected as exc:
                raise _bad_request(str(exc)) from exc
            row.section, row.title, row.body = section, title, body
        row.status = "accepted" if payload.decision == "accept" else "rejected"
        row.decided_at = utcnow()
        out = store.suggestion_out(row)
        append_event_in(db, session_id, "memory.decided", {"suggestion": out, "paths": changed})
        if changed:
            append_event_in(db, session_id, "files.changed", {"paths": changed})
    return {"suggestion": out, "paths": changed}
