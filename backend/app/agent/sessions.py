"""Session lifecycle: create (worktree + branch), delete, rewind."""

from __future__ import annotations

import shutil
from pathlib import Path

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, object_session

from app.agent import gitops, repo_memory, repomap, store
from app.agent.events import append_event
from app.agent.prompts import load_instructions
from app.core.settings import get_mpm_settings
from app.db.models import AgentEvent, AgentMessage, AgentSession, Approval, Checkpoint, LlmModel, Project, new_id
from app.llm.registry import resolve_role_chain


class SessionError(ValueError):
    pass


def _base_ref(project: Project) -> str:
    repo = Path(project.repo_path)
    if project.source == "git":
        # Start from the latest remote state; fall back to the local branch when offline.
        from app.integrations import store as integrations

        auth = integrations.git_env_for(project.remote_url, db=object_session(project))
        gitops.git(repo, "fetch", "--quiet", "origin", project.base_branch, env=auth or None, check=False, timeout=120)
        if gitops.git(repo, "rev-parse", "--verify", "--quiet", f"origin/{project.base_branch}", check=False).strip():
            return f"origin/{project.base_branch}"
    if gitops.branch_exists(repo, project.base_branch):
        return project.base_branch
    return "HEAD"


def _context_window(db: Session, model_ref: str | None) -> int | None:
    """The window of the model this session will most likely use, to size the repo map. None if unknown."""
    try:
        if model_ref:
            model = db.get(LlmModel, model_ref)
        else:
            chain = resolve_role_chain(db, "main")
            model = chain[0].model if chain else None
    except Exception:  # noqa: BLE001 - sizing is best effort
        return None
    return model.context_window if model is not None else None


def create_session(db: Session, project: Project, *, title: str | None, mode: str | None, model_ref: str | None) -> AgentSession:
    repo = Path(project.repo_path)
    if not repo.is_dir():
        raise SessionError(f"The project folder {repo} is missing. Is the projects folder mounted?")
    session_id = new_id()
    branch = f"mpm/{gitops.slugify(title or 'session')}-{session_id[:6]}"
    worktree = get_mpm_settings().resolved_workspaces_dir / "worktrees" / session_id
    try:
        base_commit = gitops.create_worktree(repo, worktree, branch, _base_ref(project))
    except gitops.GitError as exc:
        raise SessionError(str(exc)) from exc
    instructions_file, instructions = load_instructions(worktree)
    settings = dict(project.settings or {})
    context = {
        "repo_map": repomap.build_repo_map(worktree, max_tokens=repomap.map_tokens_for(_context_window(db, model_ref))), "instructions_file": instructions_file, "instructions": instructions,
        "memory": repo_memory.load_index(worktree, settings), "memory_path": repo_memory.index_path(settings),
    }  # fmt: skip
    session = AgentSession(
        id=session_id,
        project_id=project.id,
        title=(title or "New session")[:300],
        mode=mode or project.default_mode,
        model_ref=model_ref,
        worktree_path=str(worktree),
        branch=branch,
        base_commit=base_commit,
        context=context,
    )
    db.add(session)
    db.flush()
    event_id = _append(db, session_id, "session.created", {"branch": branch, "baseCommit": base_commit, "mode": session.mode})
    db.add(
        Checkpoint(
            session_id=session_id, number=0, commit_sha=base_commit, head_sha=base_commit,
            message_id=0, event_id=event_id, label="Session start", files_changed=0,
        )
    )  # fmt: skip
    return session


def _append(db: Session, session_id: str, type_: str, data: dict) -> int:
    event = AgentEvent(session_id=session_id, type=type_, data=data)
    db.add(event)
    db.flush()
    return event.id


def delete_session_files(session: AgentSession, project: Project, *, delete_branch: bool | None) -> None:
    repo = Path(project.repo_path)
    worktree = Path(session.worktree_path)
    unchanged = False
    try:
        unchanged = gitops.head_commit(worktree) == session.base_commit
    except gitops.GitError:
        pass
    branch = session.branch if (delete_branch or (delete_branch is None and unchanged)) else None
    if repo.is_dir():
        from app.agent.cleanroom import room_path

        gitops.remove_worktree(repo, worktree, delete_branch=branch)
        gitops.remove_worktree(repo, room_path(worktree))  # left over if a worker crashed during verification
        gitops.delete_checkpoint_refs(repo, session.id)
    elif worktree.exists():
        shutil.rmtree(worktree, ignore_errors=True)
    from app.agent.context import session_dir

    shutil.rmtree(session_dir(session.id), ignore_errors=True)  # saved outputs, notes


def rewind(db: Session, session: AgentSession, checkpoint: Checkpoint, *, code: bool, conversation: bool) -> None:
    if session.status in store.ACTIVE_STATUSES:
        raise SessionError("Stop the agent before rewinding.")
    worktree = Path(session.worktree_path)
    if code:
        gitops.restore_checkpoint(worktree, checkpoint.commit_sha, checkpoint.head_sha)
    if conversation:
        for summary in db.scalars(
            select(AgentMessage).where(
                AgentMessage.session_id == session.id, AgentMessage.role == "summary", AgentMessage.id > checkpoint.message_id
            )
        ).all():
            covered = [i for entry in (summary.tool_calls or []) for i in entry.get("covers", []) if i <= checkpoint.message_id]
            if covered:
                db.execute(update(AgentMessage).where(AgentMessage.id.in_(covered)).values(compacted=False))
        db.execute(delete(AgentMessage).where(AgentMessage.session_id == session.id, AgentMessage.id > checkpoint.message_id))
        db.execute(delete(AgentEvent).where(AgentEvent.session_id == session.id, AgentEvent.id > checkpoint.event_id))
        remaining_calls = {
            call.get("id")
            for row in db.scalars(select(AgentMessage).where(AgentMessage.session_id == session.id)).all()
            for call in (row.tool_calls or [])
        }
        for approval in db.scalars(select(Approval).where(Approval.session_id == session.id)).all():
            if approval.tool_call_id not in remaining_calls:
                db.delete(approval)
        for later in db.scalars(
            select(Checkpoint).where(Checkpoint.session_id == session.id, Checkpoint.number > checkpoint.number)
        ).all():
            gitops.git(worktree, "update-ref", "-d", gitops.checkpoint_ref(session.id, later.number), check=False)
            db.delete(later)
        # A rewound conversation may end in an assistant message whose calls were never answered.
        store.close_pending_calls(db, session.id, "Not run: the session was rewound.")
        session.status = "idle"
        session.status_detail = None
    db.flush()
    append_event_in(db, session.id, "rewound", {"checkpoint": checkpoint.number, "code": code, "conversation": conversation})


def append_event_in(db: Session, session_id: str, type_: str, data: dict) -> int:
    return _append(db, session_id, type_, data)


__all__ = ["SessionError", "append_event", "create_session", "delete_session_files", "rewind"]
