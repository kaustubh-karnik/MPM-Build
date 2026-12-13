"""Database helpers shared by the agent loop and the API."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db.models import AgentMessage, AgentSession, Approval, Checkpoint, MemorySuggestion, Project, utcnow
from app.db.session import session_scope
from app.llm.types import Message, ToolCall

ACTIVE_STATUSES = ("running", "queued")


@dataclass
class SessionInfo:
    """A detached snapshot of what the loop needs, so no ORM objects cross threads."""

    id: str
    project_id: str
    project_name: str
    repo_path: Path
    base_branch: str
    worktree: Path
    branch: str
    base_commit: str
    mode: str
    model_ref: str | None
    project_settings: dict[str, Any]
    project_profile: dict[str, Any]
    context: dict[str, Any]
    sandbox_id: str | None
    budget_usd: float | None
    cost_usd: float
    todos: list[Any] = field(default_factory=list)
    kind: str = "chat"
    task: dict[str, Any] | None = None


def load_info(session_id: str) -> SessionInfo:
    with session_scope() as db:
        s = db.get(AgentSession, session_id)
        if s is None:
            raise LookupError(f"Session {session_id} not found")
        p = s.project
        return SessionInfo(
            id=s.id,
            project_id=p.id,
            project_name=p.name,
            repo_path=Path(p.repo_path),
            base_branch=p.base_branch,
            worktree=Path(s.worktree_path),
            branch=s.branch,
            base_commit=s.base_commit,
            mode=s.mode,
            model_ref=s.model_ref,
            project_settings=dict(p.settings or {}),
            project_profile=dict(p.profile or {}),
            context=dict(s.context or {}),
            sandbox_id=s.sandbox_id,
            budget_usd=s.budget_usd,
            cost_usd=s.cost_usd or 0.0,
            todos=list(s.todos or []),
            kind=s.kind or "chat",
            task=dict(s.task) if s.task else None,
        )


def claim(session_id: str) -> bool:
    """Atomically mark a session running. False if it isn't waiting to run: another job got
    it first, or it was stopped. That makes a duplicate job harmless."""
    with session_scope() as db:
        result = db.execute(
            update(AgentSession)
            .where(AgentSession.id == session_id, AgentSession.status == "queued")
            .values(status="running", status_detail=None, cancel_requested=False, updated_at=utcnow())
        )
        return result.rowcount == 1


def set_status(session_id: str, status: str, detail: str | None = None) -> None:
    with session_scope() as db:
        db.execute(
            update(AgentSession)
            .where(AgentSession.id == session_id)
            .values(status=status, status_detail=detail, updated_at=utcnow())
        )


def update_session(session_id: str, **values: Any) -> None:
    with session_scope() as db:
        db.execute(update(AgentSession).where(AgentSession.id == session_id).values(**values, updated_at=utcnow()))


def add_usage(
    session_id: str, input_tokens: int, output_tokens: int, cost: float | None, cache_read: int = 0, cache_write: int = 0
) -> tuple[int, int, float, int, int]:
    with session_scope() as db:
        s = db.get(AgentSession, session_id)
        s.input_tokens = (s.input_tokens or 0) + input_tokens
        s.output_tokens = (s.output_tokens or 0) + output_tokens
        s.cost_usd = (s.cost_usd or 0.0) + (cost or 0.0)
        s.cache_read_tokens = (s.cache_read_tokens or 0) + cache_read
        s.cache_write_tokens = (s.cache_write_tokens or 0) + cache_write
        return s.input_tokens, s.output_tokens, s.cost_usd, s.cache_read_tokens, s.cache_write_tokens


def is_cancel_requested(session_id: str) -> bool:
    with session_scope() as db:
        return bool(db.scalar(select(AgentSession.cancel_requested).where(AgentSession.id == session_id)))


# ---------------------------------------------------------------- messages


def add_message(
    session_id: str,
    role: str,
    content: str | None,
    *,
    tool_calls: list[dict] | None = None,
    tool_call_id: str | None = None,
    name: str | None = None,
    ok: bool | None = None,
    reasoning: str | None = None,
    db: Session | None = None,
) -> int:
    def write(session: Session) -> int:
        message = AgentMessage(
            session_id=session_id, role=role, content=content, tool_calls=tool_calls or [], tool_call_id=tool_call_id,
            name=name, ok=ok, reasoning=reasoning or None,
        )  # fmt: skip
        session.add(message)
        session.flush()
        return message.id

    if db is not None:
        return write(db)
    with session_scope() as session:
        return write(session)


def messages_for(session_id: str, *, include_compacted: bool = False) -> list[AgentMessage]:
    with session_scope() as db:
        query = select(AgentMessage).where(AgentMessage.session_id == session_id)
        if not include_compacted:
            query = query.where(AgentMessage.compacted.is_(False))
        rows = db.scalars(query.order_by(AgentMessage.id)).all()
        db.expunge_all()
        return list(rows)


def last_message_id(session_id: str) -> int:
    with session_scope() as db:
        return int(db.scalar(select(func.max(AgentMessage.id)).where(AgentMessage.session_id == session_id)) or 0)


def pending_tool_calls(messages: list[AgentMessage]) -> list[dict]:
    """Calls in the latest assistant message that have no tool result yet."""
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.role == "assistant":
            if not message.tool_calls:
                return []
            answered = {m.tool_call_id for m in messages[index + 1 :] if m.role == "tool"}
            return [c for c in message.tool_calls if c.get("id") not in answered]
        if message.role == "user":
            return []
    return []


def close_pending_calls(db: Session, session_id: str, reason: str) -> int:
    """Give every unanswered tool call a result, so the conversation stays valid for provider APIs
    (each tool call must be followed by its result before the next user message)."""
    rows = db.scalars(
        select(AgentMessage).where(AgentMessage.session_id == session_id, AgentMessage.compacted.is_(False)).order_by(AgentMessage.id)
    ).all()
    closed = 0
    for call in pending_tool_calls(list(rows)):
        add_message(session_id, "tool", reason, tool_call_id=call["id"], name=call.get("name"), db=db)
        closed += 1
    db.execute(
        update(Approval)
        .where(Approval.session_id == session_id, Approval.status == "pending")
        .values(status="denied", note=reason, decided_at=utcnow())
    )
    return closed


def to_llm_messages(rows: list[AgentMessage]) -> list[Message]:
    """Canonical rows → gateway messages.

    Built so consecutive requests share a byte-identical prefix (the provider's prompt cache):
    the active summary comes first (as a user message), masked tool results render as a fixed
    placeholder, and nothing before the newest message changes between calls.
    """
    from app.agent.context import masked_placeholder, render_summary

    messages: list[Message] = []
    open_calls: dict[str, str] = {}
    summaries = [row for row in rows if row.role == "summary"]
    if summaries:
        messages.append(Message.user(render_summary(summaries[-1].content or "")))
    for row in rows:
        if row.role == "summary":
            continue
        if row.role == "user":
            _close_orphans(messages, open_calls)
            messages.append(Message.user(row.content or ""))
        elif row.role == "assistant":
            _close_orphans(messages, open_calls)
            calls = [ToolCall(id=c["id"], name=c["name"], arguments=c.get("arguments") or {}, extra=c.get("extra")) for c in row.tool_calls or []]
            messages.append(Message(role="assistant", content=row.content or None, tool_calls=calls, reasoning=row.reasoning))
            open_calls = {c.id: c.name for c in calls}
        elif row.role == "tool":
            if row.tool_call_id not in open_calls:
                continue  # result whose call was compacted away
            open_calls.pop(row.tool_call_id, None)
            content = masked_placeholder(row.name, row.tool_call_id) if row.masked else (row.content or "")
            messages.append(Message(role="tool", content=content, tool_call_id=row.tool_call_id, name=row.name))
    return messages


def _close_orphans(messages: list[Message], open_calls: dict[str, str]) -> None:
    for call_id, name in list(open_calls.items()):
        messages.append(Message(role="tool", content="(no result: the run was interrupted)", tool_call_id=call_id, name=name))
    open_calls.clear()


# ---------------------------------------------------------------- approvals & checkpoints


def approval_for_call(session_id: str, call_id: str) -> Approval | None:
    with session_scope() as db:
        row = db.scalar(select(Approval).where(Approval.session_id == session_id, Approval.tool_call_id == call_id))
        if row is not None:
            db.expunge(row)
        return row


def create_approval(session_id: str, call: dict, reason: str) -> str:
    with session_scope() as db:
        approval = Approval(
            session_id=session_id, tool_call_id=call["id"], tool=call["name"], arguments=call.get("arguments") or {}, reason=reason
        )
        db.add(approval)
        db.flush()
        return approval.id


def next_checkpoint_number(session_id: str) -> int:
    with session_scope() as db:
        return int(db.scalar(select(func.max(Checkpoint.number)).where(Checkpoint.session_id == session_id)) or 0) + 1


def add_checkpoint(**values: Any) -> str:
    with session_scope() as db:
        checkpoint = Checkpoint(**values)
        db.add(checkpoint)
        db.flush()
        return checkpoint.id


def project_rules(project_id: str) -> list[dict]:
    with session_scope() as db:
        project = db.get(Project, project_id)
        return list((project.settings or {}).get("permission_rules") or []) if project else []


# ---------------------------------------------------------------- memory suggestions


def suggestion_out(row: MemorySuggestion) -> dict[str, Any]:
    return {
        "id": row.id, "sessionId": row.session_id, "section": row.section, "title": row.title, "body": row.body,
        "why": row.why, "source": row.source, "untrusted": row.untrusted, "status": row.status,
        "createdAt": row.created_at.isoformat() if row.created_at else None,
    }  # fmt: skip


def add_suggestion(
    session_id: str, section: str, title: str, body: str, why: str | None, *, source: str, untrusted: bool = False
) -> dict[str, Any]:
    """Store a vetted suggestion (callers run repo_memory.check_suggestion first). Skips duplicates."""
    with session_scope() as db:
        project_id = db.scalar(select(AgentSession.project_id).where(AgentSession.id == session_id))
        duplicate = db.scalar(
            select(MemorySuggestion)
            .join(AgentSession, AgentSession.id == MemorySuggestion.session_id)
            .where(AgentSession.project_id == project_id, func.lower(MemorySuggestion.title) == title.lower())
            .where(MemorySuggestion.status != "rejected")
        )
        if duplicate is not None:
            return suggestion_out(duplicate)
        row = MemorySuggestion(
            session_id=session_id, section=section, title=title, body=body, why=(why or None) and why[:1000],
            source=source, untrusted=untrusted,
        )  # fmt: skip
        db.add(row)
        db.flush()
        return suggestion_out(row)


def list_suggestions(*, session_id: str | None = None, project_id: str | None = None, status: str | None = None) -> list[dict]:
    with session_scope() as db:
        query = select(MemorySuggestion).join(AgentSession, AgentSession.id == MemorySuggestion.session_id)
        if session_id:
            query = query.where(MemorySuggestion.session_id == session_id)
        if project_id:
            query = query.where(AgentSession.project_id == project_id)
        if status:
            query = query.where(MemorySuggestion.status == status)
        return [suggestion_out(r) for r in db.scalars(query.order_by(MemorySuggestion.created_at)).all()]
