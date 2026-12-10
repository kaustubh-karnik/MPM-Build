"""A small GitHub REST client: the calls MPM needs to deliver work and read issues.

Authentication is a token (a fine-grained personal access token for now; a GitHub App later). The token only ever
goes to the GitHub API host and, for git, into the worker's environment (see `git_auth_env`); never into a sandbox.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlparse

import httpx

DEFAULT_API_URL = "https://api.github.com"
TIMEOUT_SECONDS = 30.0
USER_AGENT = "mpm-agent"
MAX_PAGES = 5

_transport_override: httpx.AsyncBaseTransport | None = None


def set_transport_override(transport: httpx.AsyncBaseTransport | None) -> None:
    """Tests: route GitHub calls to a mock transport."""
    global _transport_override
    _transport_override = transport


class GitHubError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class RepoRef:
    owner: str
    name: str
    host: str = "github.com"

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"


_SSH_RE = re.compile(r"^(?:ssh://)?git@(?P<host>[^:/]+)[:/](?P<owner>[^/]+)/(?P<name>[^/]+?)(?:\.git)?/?$")


def parse_remote(url: str | None) -> RepoRef | None:
    """owner/name from an https or ssh remote URL, or None if it doesn't look like a GitHub-style repo URL."""
    if not url:
        return None
    url = url.strip()
    match = _SSH_RE.match(url)
    if match:
        return RepoRef(match["owner"], match["name"], match["host"].lower())
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        return None
    name = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    return RepoRef(parts[0], name, parsed.hostname.lower())


def web_host(api_url: str) -> str:
    """github.com for the public API; the server's own host for GitHub Enterprise (https://ghe.example/api/v3)."""
    host = (urlparse(api_url).hostname or "").lower()
    return "github.com" if host in ("api.github.com", "") else host


def git_auth_env(token: str, host: str = "github.com") -> dict[str, str]:
    """Environment that makes git send the token to `host` only, without putting it in argv or a file.

    Uses git's GIT_CONFIG_COUNT mechanism (git >= 2.31) to set an http.<url>.extraHeader for this one process.
    """
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.https://{host}/.extraHeader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
        "GIT_TERMINAL_PROMPT": "0",
    }


def redact(text: str, token: str) -> str:
    if not token:
        return text
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return text.replace(token, "[token]").replace(basic, "[token]")


class GitHubClient:
    def __init__(self, token: str, api_url: str = DEFAULT_API_URL):
        self.token = token
        self.api_url = api_url.rstrip("/")

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.api_url,
            timeout=TIMEOUT_SECONDS,
            transport=_transport_override,
            follow_redirects=False,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": USER_AGENT,
            },
        )

    async def request(self, method: str, path: str, *, json: Any = None, params: dict | None = None) -> httpx.Response:
        try:
            async with self._client() as client:
                response = await client.request(method, path, json=json, params=params)
        except httpx.HTTPError as exc:
            raise GitHubError(f"Could not reach GitHub ({self.api_url}): {type(exc).__name__}") from exc
        if response.status_code >= 400:
            raise GitHubError(_error_message(response), response.status_code)
        return response

    async def _json(self, method: str, path: str, **kwargs) -> Any:
        response = await self.request(method, path, **kwargs)
        return response.json() if response.content else None

    async def _paged(self, path: str, params: dict | None = None, limit: int = 100) -> list[dict]:
        items: list[dict] = []
        for page in range(1, MAX_PAGES + 1):
            batch = await self._json("GET", path, params={**(params or {}), "per_page": min(100, limit), "page": page})
            if not isinstance(batch, list) or not batch:
                break
            items.extend(batch)
            if len(batch) < min(100, limit) or len(items) >= limit:
                break
        return items[:limit]

    # ------------------------------------------------------------ account

    async def viewer(self) -> dict:
        """The token's user, plus the scopes header classic tokens send (fine-grained tokens send none)."""
        response = await self.request("GET", "/user")
        data = response.json()
        scopes = [s.strip() for s in (response.headers.get("x-oauth-scopes") or "").split(",") if s.strip()]
        return {"login": data.get("login"), "name": data.get("name"), "avatarUrl": data.get("avatar_url"), "scopes": scopes}

    async def repo(self, ref: RepoRef) -> dict:
        return await self._json("GET", f"/repos/{_q(ref.owner)}/{_q(ref.name)}")

    # ------------------------------------------------------------ pull requests

    async def create_pull(self, ref: RepoRef, *, head: str, base: str, title: str, body: str, draft: bool = False) -> dict:
        return await self._json(
            "POST", f"/repos/{_q(ref.owner)}/{_q(ref.name)}/pulls",
            json={"head": head, "base": base, "title": title, "body": body, "draft": draft, "maintainer_can_modify": True},
        )  # fmt: skip

    async def find_open_pull(self, ref: RepoRef, head_branch: str) -> dict | None:
        pulls = await self._json(
            "GET", f"/repos/{_q(ref.owner)}/{_q(ref.name)}/pulls", params={"head": f"{ref.owner}:{head_branch}", "state": "open"}
        )
        return pulls[0] if isinstance(pulls, list) and pulls else None

    async def pull(self, ref: RepoRef, number: int) -> dict:
        return await self._json("GET", f"/repos/{_q(ref.owner)}/{_q(ref.name)}/pulls/{int(number)}")

    async def review_comments(self, ref: RepoRef, number: int) -> list[dict]:
        """Inline comments on the diff."""
        return await self._paged(f"/repos/{_q(ref.owner)}/{_q(ref.name)}/pulls/{int(number)}/comments", limit=300)

    async def reviews(self, ref: RepoRef, number: int) -> list[dict]:
        return await self._paged(f"/repos/{_q(ref.owner)}/{_q(ref.name)}/pulls/{int(number)}/reviews", limit=100)

    # ------------------------------------------------------------ issues

    async def issue(self, ref: RepoRef, number: int) -> dict:
        return await self._json("GET", f"/repos/{_q(ref.owner)}/{_q(ref.name)}/issues/{int(number)}")

    async def issue_comments(self, ref: RepoRef, number: int, limit: int = 100) -> list[dict]:
        return await self._paged(f"/repos/{_q(ref.owner)}/{_q(ref.name)}/issues/{int(number)}/comments", limit=limit)

    async def list_issues(self, ref: RepoRef, *, labels: str | None = None, state: str = "open", limit: int = 50) -> list[dict]:
        params = {"state": state, "sort": "created", "direction": "desc"}
        if labels:
            params["labels"] = labels
        items = await self._paged(f"/repos/{_q(ref.owner)}/{_q(ref.name)}/issues", params, limit=limit)
        return [i for i in items if "pull_request" not in i]  # the issues API also lists PRs

    async def comment(self, ref: RepoRef, number: int, body: str) -> dict:
        """A comment on an issue or a pull request's conversation."""
        return await self._json("POST", f"/repos/{_q(ref.owner)}/{_q(ref.name)}/issues/{int(number)}/comments", json={"body": body})


def _q(part: str) -> str:
    return quote(str(part), safe="")


def _error_message(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        data = {}
    message = str(data.get("message") or response.text[:300] or response.reason_phrase)
    details = "; ".join(str(e.get("message") or e.get("code") or "") for e in data.get("errors") or [] if isinstance(e, dict))
    if details:
        message = f"{message} ({details})"
    hints = {
        401: "The GitHub token is invalid or expired. Update it in Settings → GitHub.",
        403: "The GitHub token lacks permission for this (or a rate limit was hit).",
        404: "Not found. For a private repository, the token needs access to it.",
    }
    hint = hints.get(response.status_code)
    return f"GitHub: {message}" + (f" {hint}" if hint else "")
