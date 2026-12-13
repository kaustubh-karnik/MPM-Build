"""Phase 3 API: publish a session to GitHub, follow its pull request, and run tasks from a queue."""

from __future__ import annotations

import asyncio
import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent import delivery, evidence, tasks
from app.agent.permissions import MODES
from app.api.projects import get_project_or_404
from app.auth.deps import require_user
from app.db.models import AgentSession, LlmModel, User
from app.db.session import get_db
from app.integrations import store as integrations
from app.integrations.github import GitHubError, parse_remote
from app.integrations.jira import JiraError, valid_key

router = APIRouter(tags=["delivery"])

MAX_BATCH = 20


def _bad_request(message: str) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, message)


def _session_or_404(db: Session, session_id: str) -> AgentSession:
    s = db.get(AgentSession, session_id)
    if s is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found.")
    return s


@router.get("/api/sessions/{session_id}/evidence")
def evidence_file(session_id: str, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    """What the task's verdict is based on, as a JSON file."""
    record = (_session_or_404(db, session_id).task or {}).get("evidence")
    if not record:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This session has no evidence file: that comes with a finished task.")
    headers = {"Content-Disposition": f'attachment; filename="{evidence.file_name(session_id)}"', "Cache-Control": "no-store"}
    return Response(evidence.to_bytes(record), media_type="application/json", headers=headers)


# ---------------------------------------------------------------- publishing


class PublishIn(BaseModel):
    title: str = Field(default="", max_length=300)
    body: str = Field(default="", max_length=60_000)
    commitMessage: str = Field(default="", max_length=5_000)
    draft: bool = False


class AddressIn(BaseModel):
    commentIds: list[str] = Field(min_length=1, max_length=100)


@router.get("/api/sessions/{session_id}/publish")
async def publish_preview(session_id: str, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    """What publishing would do: target repo, branch, the PR text MPM suggests, and anything blocking it."""
    _session_or_404(db, session_id)
    try:
        return await delivery.preview(session_id)
    except delivery.DeliveryError as exc:
        raise _bad_request(str(exc)) from exc


@router.post("/api/sessions/{session_id}/publish")
async def publish(session_id: str, payload: PublishIn, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Commit, push and open (or update) the pull request. Always an explicit user action, in every mode."""
    _session_or_404(db, session_id)
    try:
        return await delivery.publish(
            session_id, title=payload.title, body=payload.body, commit_message=payload.commitMessage, draft=payload.draft
        )
    except delivery.DeliveryError as exc:
        raise _bad_request(str(exc)) from exc


@router.get("/api/sessions/{session_id}/pr")
async def pull_request(session_id: str, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    """The session's pull request with its review comments, for following up."""
    s = _session_or_404(db, session_id)
    if not (s.delivery or {}).get("prNumber"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This session has no pull request yet.")
    try:
        return await delivery.feedback(session_id)
    except delivery.DeliveryError as exc:
        raise _bad_request(str(exc)) from exc


@router.post("/api/sessions/{session_id}/pr/address")
async def address_comments(session_id: str, payload: AddressIn, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Give the chosen review comments to the agent and run it. Pushing the result is a separate click."""
    _session_or_404(db, session_id)
    try:
        await delivery.address(session_id, payload.commentIds)
    except delivery.DeliveryError as exc:
        raise _bad_request(str(exc)) from exc
    return {"ok": True}


# ---------------------------------------------------------------- tasks


class TaskSourceIn(BaseModel):
    kind: Literal["manual", "github_issue", "jira"] = "manual"
    text: str | None = Field(default=None, max_length=100_000)
    number: int | None = Field(default=None, ge=1)
    key: str | None = Field(default=None, max_length=50)


class TasksIn(BaseModel):
    sources: list[TaskSourceIn] = Field(min_length=1, max_length=MAX_BATCH)
    instructions: str | None = Field(default=None, max_length=20_000)
    mode: str | None = None
    modelRef: str | None = None
    budgetUsd: float | None = Field(default=None, ge=0)


@router.get("/api/projects/{project_id}/tasks")
def list_tasks(project_id: str, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    get_project_or_404(db, project_id)
    return tasks.list_queue(project_id)


@router.post("/api/projects/{project_id}/tasks", status_code=201)
async def create_tasks(project_id: str, payload: TasksIn, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Queue one task per source. They run one at a time, each on a fresh branch from the latest base."""
    get_project_or_404(db, project_id)
    if payload.mode is not None and payload.mode not in MODES:
        raise _bad_request(f"Unknown mode {payload.mode!r}.")
    if payload.modelRef:
        model = db.get(LlmModel, payload.modelRef)
        if model is None or not model.enabled:
            raise _bad_request("That model doesn't exist or isn't enabled.")
    try:
        return await tasks.enqueue(
            project_id, [s.model_dump() for s in payload.sources], instructions=payload.instructions,
            mode=payload.mode, model_ref=payload.modelRef or None, budget_usd=payload.budgetUsd,
        )  # fmt: skip
    except tasks.TaskError as exc:
        raise _bad_request(str(exc)) from exc


@router.delete("/api/tasks/{item_id}")
async def cancel_task(item_id: str, _user: User = Depends(require_user)):
    try:
        return await asyncio.to_thread(tasks.cancel_item, item_id)
    except tasks.TaskError as exc:
        raise _bad_request(str(exc)) from exc


# ---------------------------------------------------------------- issue pickers


@router.get("/api/projects/{project_id}/github/issues")
async def github_issues(
    project_id: str, labels: str | None = None, state: Literal["open", "closed", "all"] = "open",
    _user: User = Depends(require_user), db: Session = Depends(get_db),
):  # fmt: skip
    project = get_project_or_404(db, project_id)
    ref = parse_remote(project.remote_url)
    if ref is None:
        raise _bad_request("This project has no GitHub remote.")
    try:
        client = integrations.github(db)
        rows = await client.list_issues(ref, labels=labels or None, state=state)
    except (integrations.NotConnected, GitHubError) as exc:
        raise _bad_request(str(exc)) from exc
    return [_issue_out(i) for i in rows if "pull_request" not in i]


def _issue_out(issue: dict[str, Any]) -> dict[str, Any]:
    return {
        "number": issue.get("number"), "title": issue.get("title"), "url": issue.get("html_url"), "state": issue.get("state"),
        "labels": [lbl.get("name") for lbl in issue.get("labels") or []], "author": (issue.get("user") or {}).get("login"),
        "comments": issue.get("comments") or 0, "updatedAt": issue.get("updated_at"),
    }  # fmt: skip


_JQL_HINT = re.compile(r"[=~<>]|\b(order by|and|or|in|is)\b", re.IGNORECASE)


def jql_for(query: str | None) -> str:
    """A search box value to JQL: empty → my open issues, an issue key → that issue, JQL → as is, else full text."""
    q = (query or "").strip()
    if not q:
        return "assignee = currentUser() AND resolution = Unresolved ORDER BY updated DESC"
    if valid_key(q.upper()):
        return f"key = {q.upper()}"
    if _JQL_HINT.search(q):
        return q
    escaped = q.replace("\\", "\\\\").replace('"', '\\"')
    return f'text ~ "{escaped}" ORDER BY updated DESC'


@router.get("/api/integrations/jira/search")
async def jira_search(q: str | None = None, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    try:
        client = integrations.jira(db)
        default = (integrations.get_config(db, "jira") or {}).get("defaultJql")
        return await client.search(default if default and not (q or "").strip() else jql_for(q))
    except (integrations.NotConnected, JiraError) as exc:
        raise _bad_request(str(exc)) from exc
