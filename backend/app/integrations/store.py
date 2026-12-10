"""Where integration settings live: a config row per kind, and its token encrypted in stored_secrets."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.secret_store import delete_secret, get_secret, get_secret_hint, set_secret
from app.db.models import Integration, utcnow
from app.db.session import session_scope
from app.integrations.github import DEFAULT_API_URL, GitHubClient, git_auth_env, web_host
from app.integrations.jira import JiraClient


class NotConnected(RuntimeError):
    def __init__(self, kind: str):
        label = {"github": "GitHub", "jira": "Jira"}.get(kind, kind)
        super().__init__(f"{label} is not connected. Add a token in Settings → Integrations.")
        self.kind = kind


def secret_name(kind: str) -> str:
    return f"integration:{kind}:token"


def get_config(db: Session, kind: str) -> dict[str, Any] | None:
    row = db.get(Integration, kind)
    return dict(row.config or {}) if row else None


def save(db: Session, kind: str, config: dict[str, Any], token: str | None) -> None:
    row = db.get(Integration, kind)
    if row is None:
        row = Integration(kind=kind, config={})
        db.add(row)
    row.config = config
    row.updated_at = utcnow()
    if token:
        set_secret(db, secret_name(kind), token)


def remove(db: Session, kind: str) -> None:
    row = db.get(Integration, kind)
    if row is not None:
        db.delete(row)
    delete_secret(db, secret_name(kind))


def token_hint(db: Session, kind: str) -> str | None:
    return get_secret_hint(db, secret_name(kind))


def _token(db: Session, kind: str) -> str | None:
    return get_secret(db, secret_name(kind))


def github(db: Session | None = None) -> GitHubClient:
    """A client for the connected GitHub account, or NotConnected."""
    if db is None:
        with session_scope() as own:
            return github(own)
    config, token = get_config(db, "github"), _token(db, "github")
    if not config or not token:
        raise NotConnected("github")
    return GitHubClient(token, config.get("apiUrl") or DEFAULT_API_URL)


def github_host(db: Session) -> str:
    config = get_config(db, "github") or {}
    return web_host(config.get("apiUrl") or DEFAULT_API_URL)


def git_env_for(url: str | None, db: Session | None = None) -> dict[str, str]:
    """Env that authenticates git to the connected GitHub host for https URLs on that host; {} otherwise.

    The token is only ever sent to the host it was saved for, never to another remote.
    """
    from urllib.parse import urlparse

    if db is None:
        with session_scope() as own:
            return git_env_for(url, own)
    parsed = urlparse((url or "").strip())
    if parsed.scheme != "https" or not parsed.hostname:
        return {}
    token = _token(db, "github")
    host = github_host(db)
    if not token or not get_config(db, "github") or parsed.hostname.lower() != host:
        return {}
    return git_auth_env(token, host)


def jira(db: Session | None = None) -> JiraClient:
    if db is None:
        with session_scope() as own:
            return jira(own)
    config, token = get_config(db, "jira"), _token(db, "jira")
    if not config or not token or not config.get("url"):
        raise NotConnected("jira")
    return JiraClient(config["url"], token, config.get("email"))
