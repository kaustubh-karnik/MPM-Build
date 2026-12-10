"""A minimal Jira REST client: read tickets for tasks and comment back when a PR is opened.

Jira Cloud uses an account email plus an API token (basic auth); Jira Server/Data Center uses a personal access
token (bearer) and no email. Issue reads and comments use REST v2, whose fields are plain text on both.
"""

from __future__ import annotations

import base64
import re
from typing import Any
from urllib.parse import quote

import httpx

TIMEOUT_SECONDS = 30.0
MAX_COMMENTS = 30
_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]+-\d+$")

_transport_override: httpx.AsyncBaseTransport | None = None


def set_transport_override(transport: httpx.AsyncBaseTransport | None) -> None:
    global _transport_override
    _transport_override = transport


class JiraError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def valid_key(key: str) -> bool:
    return bool(_KEY_RE.match(key or ""))


class JiraClient:
    def __init__(self, url: str, token: str, email: str | None = None):
        self.url = url.rstrip("/")
        self.token = token
        self.email = (email or "").strip() or None

    def _headers(self) -> dict[str, str]:
        if self.email:
            auth = "Basic " + base64.b64encode(f"{self.email}:{self.token}".encode()).decode()
        else:
            auth = f"Bearer {self.token}"
        return {"Authorization": auth, "Accept": "application/json", "User-Agent": "mpm-agent"}

    async def request(self, method: str, path: str, *, json: Any = None, params: dict | None = None) -> httpx.Response:
        try:
            async with httpx.AsyncClient(
                base_url=self.url, timeout=TIMEOUT_SECONDS, transport=_transport_override, follow_redirects=False,
                headers=self._headers(),
            ) as client:  # fmt: skip
                response = await client.request(method, path, json=json, params=params)
        except httpx.HTTPError as exc:
            raise JiraError(f"Could not reach Jira at {self.url}: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            raise JiraError(_error_message(response), response.status_code)
        return response

    async def myself(self) -> dict:
        data = (await self.request("GET", "/rest/api/2/myself")).json()
        return {"name": data.get("displayName") or data.get("name"), "email": data.get("emailAddress")}

    async def search(self, jql: str, limit: int = 50) -> list[dict]:
        fields = "summary,status,issuetype,priority,labels,updated"
        params = {"jql": jql, "maxResults": min(limit, 100), "fields": fields}
        try:  # Jira Cloud's current search endpoint
            data = (await self.request("GET", "/rest/api/3/search/jql", params=params)).json()
        except JiraError as exc:
            if exc.status not in (404, 405, 410):
                raise
            data = (await self.request("GET", "/rest/api/2/search", params=params)).json()  # Server / Data Center
        return [_summary(issue, self.url) for issue in data.get("issues") or []][:limit]

    async def issue(self, key: str) -> dict:
        if not valid_key(key):
            raise JiraError(f"{key!r} is not a Jira issue key (like ST-12).")
        data = (await self.request("GET", f"/rest/api/2/issue/{quote(key)}", params={"fields": "summary,description,status,issuetype,priority,labels,comment"})).json()
        fields = data.get("fields") or {}
        comments = ((fields.get("comment") or {}).get("comments") or [])[-MAX_COMMENTS:]
        return {
            **_summary(data, self.url),
            "description": fields.get("description") or "",
            "comments": [{"author": (c.get("author") or {}).get("displayName"), "body": c.get("body") or ""} for c in comments],
        }

    async def comment(self, key: str, body: str) -> None:
        if not valid_key(key):
            raise JiraError(f"{key!r} is not a Jira issue key.")
        await self.request("POST", f"/rest/api/2/issue/{quote(key)}/comment", json={"body": body})


def _summary(issue: dict, base_url: str) -> dict:
    fields = issue.get("fields") or {}
    key = issue.get("key") or ""
    return {
        "key": key,
        "title": fields.get("summary") or "",
        "status": (fields.get("status") or {}).get("name"),
        "type": (fields.get("issuetype") or {}).get("name"),
        "priority": (fields.get("priority") or {}).get("name"),
        "labels": fields.get("labels") or [],
        "url": f"{base_url}/browse/{key}",
    }


def _error_message(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        data = {}
    parts = list(data.get("errorMessages") or []) + [f"{k}: {v}" for k, v in (data.get("errors") or {}).items()]
    message = "; ".join(str(p) for p in parts) or response.text[:300] or response.reason_phrase
    if response.status_code in (401, 403):
        message += " Check the Jira URL, email and API token in Settings → Integrations."
    return f"Jira: {message}"
