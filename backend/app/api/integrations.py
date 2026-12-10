"""Integrations API: connect GitHub (personal access token) and Jira, and check the connection."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.deps import require_admin, require_user
from app.db.models import User
from app.db.session import get_db, session_scope
from app.integrations import store
from app.integrations.github import DEFAULT_API_URL, GitHubClient, GitHubError, web_host
from app.integrations.jira import JiraClient, JiraError
from app.llm.errors import LlmError
from app.llm.net import check_base_url_allowed, normalize_base_url

router = APIRouter(prefix="/api/integrations", tags=["integrations"])


class GitHubIn(BaseModel):
    # Omit to keep the stored token (e.g. when only changing the API URL).
    token: str | None = Field(default=None, max_length=500)
    apiUrl: str | None = Field(default=None, max_length=500)


class JiraIn(BaseModel):
    url: str = Field(max_length=500)
    email: str | None = Field(default=None, max_length=300)
    token: str | None = Field(default=None, max_length=1000)
    defaultJql: str | None = Field(default=None, max_length=2000)


def _bad_request(message: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"message": message})


def _checked_url(raw: str) -> str:
    try:
        url = normalize_base_url(raw)
        check_base_url_allowed(url)
    except LlmError as exc:
        raise _bad_request(exc.detail or str(exc)) from exc
    return url


def _github_out(db: Session) -> dict:
    config = store.get_config(db, "github")
    if not config:
        return {"connected": False, "apiUrl": DEFAULT_API_URL}
    return {
        "connected": True, "apiUrl": config.get("apiUrl") or DEFAULT_API_URL, "host": web_host(config.get("apiUrl") or DEFAULT_API_URL),
        "login": config.get("login"), "name": config.get("name"), "avatarUrl": config.get("avatarUrl"),
        "scopes": config.get("scopes") or [], "tokenHint": store.token_hint(db, "github"),
    }  # fmt: skip


def _jira_out(db: Session) -> dict:
    config = store.get_config(db, "jira")
    if not config:
        return {"connected": False}
    return {
        "connected": True, "url": config.get("url"), "email": config.get("email"), "account": config.get("account"),
        "defaultJql": config.get("defaultJql"), "tokenHint": store.token_hint(db, "jira"),
    }  # fmt: skip


@router.get("")
def list_integrations(_user: User = Depends(require_user), db: Session = Depends(get_db)):
    return {"github": _github_out(db), "jira": _jira_out(db)}


@router.put("/github")
async def connect_github(payload: GitHubIn, _admin: User = Depends(require_admin)):
    with session_scope() as db:
        existing = store.get_config(db, "github") or {}
        token = (payload.token or "").strip() or None
        if token is None:
            try:
                token = store.github(db).token
            except store.NotConnected as exc:
                raise _bad_request("Paste a GitHub personal access token.") from exc
    api_url = _checked_url(payload.apiUrl) if payload.apiUrl else existing.get("apiUrl") or DEFAULT_API_URL
    try:
        viewer = await GitHubClient(token, api_url).viewer()
    except GitHubError as exc:
        raise _bad_request(str(exc)) from exc
    with session_scope() as db:
        store.save(db, "github", {"apiUrl": api_url, **viewer}, token if payload.token else None)
        return _github_out(db)


@router.delete("/github", status_code=status.HTTP_204_NO_CONTENT)
def disconnect_github(_admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    store.remove(db, "github")
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/github/test")
async def test_github(_user: User = Depends(require_user)):
    try:
        client = store.github()
        viewer = await client.viewer()
    except (store.NotConnected, GitHubError) as exc:
        return {"ok": False, "message": str(exc)}
    return {"ok": True, "login": viewer["login"], "scopes": viewer["scopes"]}


@router.put("/jira")
async def connect_jira(payload: JiraIn, _admin: User = Depends(require_admin)):
    url = _checked_url(payload.url)
    with session_scope() as db:
        token = (payload.token or "").strip() or None
        if token is None:
            try:
                token = store.jira(db).token
            except store.NotConnected as exc:
                raise _bad_request("Paste a Jira API token.") from exc
    email = (payload.email or "").strip() or None
    try:
        account = await JiraClient(url, token, email).myself()
    except JiraError as exc:
        raise _bad_request(str(exc)) from exc
    config = {"url": url, "email": email, "account": account.get("name"), "defaultJql": (payload.defaultJql or "").strip() or None}
    with session_scope() as db:
        store.save(db, "jira", config, token if payload.token else None)
        return _jira_out(db)


@router.delete("/jira", status_code=status.HTTP_204_NO_CONTENT)
def disconnect_jira(_admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    store.remove(db, "jira")
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
