"""Publishing a session's work: commit, push the branch, open (or update) a pull request, and follow up on review.

Nothing here runs on the agent's initiative: every push and pull request starts from a click in the UI (the user's
standing rule, in every mode). Git runs in the worker with the GitHub token in its environment only for that one
push; the sandbox never sees it. Pushes are never forced.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.agent import evidence, gitops, reviewer, risks, store
from app.agent.events import append_event
from app.core.settings import get_mpm_settings
from app.db.models import AgentEvent, AgentMessage, AgentSession, LlmModel, utcnow
from app.db.session import session_scope
from app.integrations import store as integrations
from app.integrations.github import GitHubError, RepoRef, git_auth_env, parse_remote, redact
from app.integrations.jira import JiraError
from app.llm import gateway
from app.llm.types import ChatRequest, Message

log = logging.getLogger(__name__)

PUSH_TIMEOUT_SECONDS = 300
MPM_MARKER = "<!-- mpm -->"  # on comments MPM writes, so review follow-ups skip them
MAX_SUMMARY_CHARS = 4000
MAX_FILES_LISTED = 40


class DeliveryError(RuntimeError):
    pass


@dataclass
class Target:
    """Where a session's branch goes."""

    repo: RepoRef
    base: str


def push_url(ref: RepoRef) -> str:
    """Always https (the token header is scoped to it), whatever URL the local origin uses. Tests patch this."""
    return f"https://{ref.host}/{ref.owner}/{ref.name}.git"


# ---------------------------------------------------------------- reading the session


def _load(session_id: str) -> tuple[AgentSession, dict[str, Any]]:
    with session_scope() as db:
        session = db.get(AgentSession, session_id)
        if session is None:
            raise DeliveryError("Session not found.")
        project = session.project
        info = {
            "id": session.id, "title": session.title, "branch": session.branch, "base_commit": session.base_commit,
            "worktree": Path(session.worktree_path), "status": session.status, "task": dict(session.task or {}),
            "delivery": dict(session.delivery or {}), "model_ref": session.model_ref, "cost": session.cost_usd or 0.0,
            "input_tokens": session.input_tokens or 0, "output_tokens": session.output_tokens or 0,
            "remote_url": project.remote_url, "base_branch": project.base_branch, "project_id": project.id,
            "repo_path": Path(project.repo_path),
        }  # fmt: skip
        return session, info


def target_for(info: dict[str, Any]) -> Target:
    ref = parse_remote(info["remote_url"])
    if ref is None:
        raise DeliveryError("This project has no GitHub remote (origin). Add one to the repository to open pull requests.")
    with session_scope() as db:
        host = integrations.github_host(db)
    if ref.host != host:
        raise DeliveryError(f"The project's origin is on {ref.host}, but the connected GitHub account is on {host}.")
    return Target(ref, info["base_branch"])


def _final_summary(session_id: str) -> str:
    """The agent's last substantial answer: usually its summary of what it did."""
    with session_scope() as db:
        rows = db.scalars(
            select(AgentMessage)
            .where(AgentMessage.session_id == session_id, AgentMessage.role == "assistant", AgentMessage.content.is_not(None))
            .order_by(AgentMessage.id.desc())
            .limit(5)
        ).all()
    for row in rows:
        text = (row.content or "").strip()
        if len(text) > 40:
            return text[:MAX_SUMMARY_CHARS]
    return ""


def _last_test_result(session_id: str) -> dict | None:
    with session_scope() as db:
        row = db.scalar(
            select(AgentEvent).where(AgentEvent.session_id == session_id, AgentEvent.type == "test.result").order_by(AgentEvent.id.desc())
        )
        return dict(row.data or {}) if row else None


def _model_label(model_ref: str | None) -> str | None:
    with session_scope() as db:
        model = db.get(LlmModel, model_ref) if model_ref else None
        if model is None:
            from app.llm.registry import resolve_role_chain

            chain = resolve_role_chain(db, "main")
            model = chain[0].model if chain else None
        return f"{model.provider.name}/{model.model_id}" if model else None


def _status_porcelain(worktree: Path) -> str:
    return gitops.git(worktree, "status", "--porcelain", "--untracked-files=all")


def changes(info: dict[str, Any]) -> list[dict]:
    """Files changed since the session started, committed or not. Also notes the risky ones in `info["risks"]`."""
    worktree = info["worktree"]
    tree = gitops.snapshot_tree(worktree)
    files = gitops.parse_diff(gitops.diff_text(worktree, info["base_commit"], tree))
    info["risks"] = risks.risky_changes(files)  # from the diff as it is now: also for chats, and edits after the gate
    if record := (info["task"] or {}).get("evidence"):
        info["untested"] = evidence.changed_since(record, worktree, tree)
    return [{"path": f.path, "status": f.status, "additions": f.additions, "deletions": f.deletions} for f in files]


# ---------------------------------------------------------------- the pull request text


def _tests_section(info: dict[str, Any]) -> str:
    gate = (info["task"] or {}).get("gate") or {}
    baseline = (info["task"] or {}).get("baseline") or {}
    if gate.get("after"):
        after = gate["after"]

        def cell(run: dict) -> str:
            if not run:
                return "not run"
            if run.get("passed") is None:
                return str(run.get("outcome") or "?")
            return f"{run.get('passed')} passed, {run.get('failed') or 0} failed"

        lines = [
            f"**Verification: {gate.get('verdict', '?')}.** {gate.get('reason') or ''}".strip(),
            "",
            "| | Before | After |",
            "|---|---|---|",
            f"| `{after.get('command', 'tests')}` | {cell(baseline)} | {cell(after)} |",
        ]
        for label, part in (("Clean environment", gate.get("clean")), ("Proof", gate.get("proof"))):
            if part and part.get("reason"):
                lines.append(f"\n**{label}:** {part['reason']}")
        if gate.get("fixed"):
            lines.append("\nNow passing: " + ", ".join(f"`{t}`" for t in gate["fixed"][:15]))
        return "\n".join(lines)
    last = _last_test_result(info["id"])
    if last:
        result = f"{last.get('passed')} passed, {last.get('failed') or 0} failed" if last.get("passed") is not None else last.get("outcome")
        return f"Last test run in the session: `{last.get('command', 'tests')}`: {result}."
    return "No tests were run in this session."


def _plain(text: str) -> str:
    """A model's words in a pull request: no @mentions, and no "Fixes #1" that would close an issue."""
    return re.sub(r"(?<=#)(?=\d)", "\u200b", text.replace("@", "@\u200b"))


def _review_section(info: dict[str, Any]) -> str:
    review = ((info["task"] or {}).get("gate") or {}).get("review")
    lines = []
    if review:
        lines.append(_plain(reviewer.headline(review)))
        if review.get("declined"):
            lines.append("The agent was asked about these points and left the code as it is.")
        marks = {"met": "x", "not_met": " ", "unclear": " "}
        notes = {"met": "", "not_met": "**Not met:** ", "unclear": "**Unclear:** "}
        lines.append("\n".join(
            f"- [{marks[r['status']]}] {notes[r['status']]}{_plain(r['requirement'])}" + (f" — {_plain(r['reason'])}" if r["status"] != "met" and r["reason"] else "")
            for r in review["requirements"]
        ))  # fmt: skip
        lines.append("\n".join(f"- **{f['severity']}** `{f['file']}{':' + str(f['line']) if f.get('line') else ''}`: {_plain(f['reason'])}" for f in review["findings"]))
    if info.get("risks"):
        lines.append("**Look at these before merging:**\n" + "\n".join(f"- {risks.describe(r)}" for r in info["risks"]))
    return "\n\n".join(line for line in lines if line)


def _evidence_line(info: dict[str, Any]) -> str:
    record = (info["task"] or {}).get("evidence")
    if not record:
        return ""
    if untested := info.get("untested"):
        return _untested(untested)
    return (
        f"The tested code is git tree `{record['code']['tree']}` (compare with `git rev-parse HEAD^{{tree}}`). "
        f"Evidence file: `{evidence.file_name(info['id'])}`, SHA-256 `{evidence.digest(record)}`."
    )


def _untested(paths: list[str]) -> str:
    more = f" and {len(paths) - 5} more" if len(paths) > 5 else ""
    return f"The code changed after the verification, so its result doesn't cover: {', '.join(paths[:5])}{more}."


def _source_section(info: dict[str, Any]) -> tuple[str, str]:
    """(line for the body, closing keyword line) for the task's source."""
    source = (info["task"] or {}).get("source") or {}
    if source.get("kind") == "github_issue":
        return f"Issue: #{source.get('number')}", f"Fixes #{source.get('number')}"
    if source.get("kind") == "jira":
        return f"Jira: [{source.get('key')}]({source.get('url')})", ""
    return "", ""


def build_body(info: dict[str, Any], files: list[dict]) -> str:
    summary = _final_summary(info["id"]) or info["title"]
    source_line, closes = _source_section(info)
    listed = files[:MAX_FILES_LISTED]
    file_lines = [f"- `{f['path']}` ({f['status']}, +{f['additions']} −{f['deletions']})" for f in listed]
    if len(files) > len(listed):
        file_lines.append(f"- … and {len(files) - len(listed)} more")
    model = _model_label(info["model_ref"])
    public = (get_mpm_settings().public_url or "").rstrip("/")
    details = [f"Model: {model}" if model else None, f"Cost: ${info['cost']:.4f}" if info["cost"] else None,
               f"Tokens: {info['input_tokens']:,} in / {info['output_tokens']:,} out",
               f"[MPM session]({public}/projects/{info['project_id']}?session={info['id']})" if public else None]  # fmt: skip
    parts = [
        "## Summary", summary,
        *([source_line] if source_line else []),
        "## Changes", "\n".join(file_lines) or "(no file changes)",
        "## Tests", _tests_section(info), *([line] if (line := _evidence_line(info)) else []),
        *(["## Review", review] if (review := _review_section(info)) else []),
        "## Details", " · ".join(d for d in details if d),
        *([closes] if closes else []),
        f"\n<sub>Opened with MPM. Review the diff and the test evidence before merging.</sub>\n{MPM_MARKER}",
    ]  # fmt: skip
    return "\n\n".join(parts)


async def suggest_commit_message(info: dict[str, Any], files: list[dict]) -> str:
    """A conventional one-line subject (fast model), falling back to the session title."""
    fallback = info["title"][:72]
    if not files:
        return fallback
    prompt = (
        "Write a git commit message for this change: one subject line in the imperative mood, at most 72 "
        "characters, no trailing period, no quotes; then optionally a blank line and up to 3 short body lines. "
        "Reply with the message only.\n\n"
        f"Task: {info['title']}\n\nWhat was done:\n{_final_summary(info['id'])[:2000]}\n\nFiles:\n"
        + "\n".join(f"{f['status']} {f['path']} (+{f['additions']} -{f['deletions']})" for f in files[:30])
    )
    try:
        result = await asyncio.wait_for(
            gateway.chat(ChatRequest(messages=[Message.user(prompt)], max_output_tokens=200), role="fast", purpose="commit_message"),
            timeout=60,
        )
    except Exception:  # noqa: BLE001 - a suggestion; the title is fine too
        return fallback
    text = (result.content or "").strip().strip("`").strip()
    subject = text.splitlines()[0].strip().strip('"') if text else ""
    return text if subject and len(subject) <= 100 else fallback


# ---------------------------------------------------------------- publishing


async def preview(session_id: str) -> dict[str, Any]:
    """What 'Create pull request' will do, with editable defaults."""
    _session, info = await asyncio.to_thread(_load, session_id)
    problems: list[str] = []
    target = None
    try:
        target = await asyncio.to_thread(target_for, info)
        await asyncio.to_thread(integrations.github)
    except (DeliveryError, integrations.NotConnected) as exc:
        problems.append(str(exc))
    files = await asyncio.to_thread(changes, info)
    if not files:
        problems.append("There are no changes to publish.")
    if info["status"] in store.ACTIVE_STATUSES:
        problems.append("The agent is still working.")
    gate = (info["task"] or {}).get("gate") or {}
    warnings = []
    if gate and gate.get("verdict") not in ("passed", None):
        warnings.append(f"Verification {gate.get('verdict')}: {gate.get('reason') or ''}".strip())
    elif (gate.get("proof") or {}).get("level") in ("weak", "unproven"):
        warnings.append(gate["proof"]["reason"])
    if problems_found := reviewer.blocking(gate.get("review")):
        warnings.append("The reviewer still objects. " + " ".join(problems_found))
    elif (gate.get("review") or {}).get("status") == "unavailable":
        warnings.append(reviewer.headline(gate["review"]))
    if info.get("untested"):
        warnings.insert(0, _untested(info["untested"]))
    warnings += [risks.describe(r) for r in info["risks"]]
    delivery = info["delivery"]
    existing = bool(delivery.get("prNumber"))
    return {
        "repo": target.repo.full_name if target else None,
        "base": target.base if target else info["base_branch"],
        "branch": info["branch"],
        "existingPr": {"number": delivery.get("prNumber"), "url": delivery.get("prUrl")} if existing else None,
        "title": info["title"],
        "body": await asyncio.to_thread(build_body, info, files),
        "commitMessage": await suggest_commit_message(info, files) if files else info["title"],
        "uncommitted": bool((await asyncio.to_thread(_status_porcelain, info["worktree"])).strip()),
        "files": files,
        "problems": problems,
        "warnings": warnings,
    }


def _commit_and_push(info: dict[str, Any], target: Target, token: str, message: str) -> str:
    worktree = info["worktree"]
    if _status_porcelain(worktree).strip():
        gitops.git(worktree, "add", "-A")
        gitops.git(worktree, "commit", "-q", "-m", message)
    ahead = int(gitops.git(worktree, "rev-list", "--count", f"{info['base_commit']}..HEAD").strip() or 0)
    if ahead == 0:
        raise DeliveryError("There are no commits to publish on this branch.")
    head = gitops.head_commit(worktree)
    branch = info["branch"]
    try:
        gitops.git(
            worktree, "push", "--porcelain", push_url(target.repo), f"HEAD:refs/heads/{branch}",
            env=git_auth_env(token, target.repo.host), timeout=PUSH_TIMEOUT_SECONDS,
        )  # fmt: skip
    except gitops.GitError as exc:
        text = redact(str(exc), token)
        if "non-fast-forward" in text or "rejected" in text or "fetch first" in text:
            raise DeliveryError(
                f"GitHub refused the push: the branch {branch} has commits MPM doesn't have. MPM never force-pushes; "
                "pull those changes into the session or delete the remote branch."
            ) from None
        if "403" in text or "denied" in text.lower() or "Authentication failed" in text:
            raise DeliveryError(
                "GitHub refused the push. The token needs 'Contents: read and write' on this repository."
            ) from None
        raise DeliveryError(f"Push failed: {text[:1500]}") from None
    return head


def _save_delivery(session_id: str, delivery: dict[str, Any]) -> None:
    with session_scope() as db:
        session = db.get(AgentSession, session_id)
        session.delivery = delivery


async def publish(
    session_id: str, *, title: str, body: str, commit_message: str, draft: bool = False
) -> dict[str, Any]:
    """Commit what's uncommitted, push the branch and open the pull request (or update the open one)."""
    _session, info = await asyncio.to_thread(_load, session_id)
    if info["status"] in store.ACTIVE_STATUSES:
        raise DeliveryError("The agent is still working. Wait for it, or stop it first.")
    target = await asyncio.to_thread(target_for, info)
    try:
        client = await asyncio.to_thread(integrations.github)
    except integrations.NotConnected as exc:
        raise DeliveryError(str(exc)) from exc
    message = (commit_message or "").strip() or info["title"]
    head = await asyncio.to_thread(_commit_and_push, info, target, client.token, message)
    delivery = dict(info["delivery"])
    warnings: list[str] = []
    try:
        pr = None
        if delivery.get("prNumber"):
            pr = await client.pull(target.repo, int(delivery["prNumber"]))
            if pr.get("state") != "open":
                pr = None  # closed or merged: open a new one
        if pr is None:
            pr = await client.find_open_pull(target.repo, info["branch"])
        created = pr is None
        if created:
            pr = await client.create_pull(target.repo, head=info["branch"], base=target.base, title=title.strip() or info["title"], body=body, draft=draft)
        elif delivery.get("pushedCommit") and delivery.get("pushedCommit") != head:
            subject = message.splitlines()[0]
            await client.comment(target.repo, int(pr["number"]), f"Pushed `{head[:8]}`: {subject}\n{MPM_MARKER}")
    except GitHubError as exc:
        delivery.update({"pushedCommit": head, "pushedAt": utcnow().isoformat(), "repo": target.repo.full_name})
        await asyncio.to_thread(_save_delivery, session_id, delivery)
        raise DeliveryError(f"The branch was pushed, but the pull request failed: {exc}") from exc
    delivery.update({
        "repo": target.repo.full_name, "branch": info["branch"], "base": target.base, "prNumber": pr["number"],
        "prUrl": pr.get("html_url"), "prState": pr.get("state"), "draft": bool(pr.get("draft")),
        "pushedCommit": head, "pushedAt": utcnow().isoformat(),
        "handledComments": delivery.get("handledComments") or [],
    })  # fmt: skip
    if created:
        warnings += await _notify_source(info, target, client, pr)
    await asyncio.to_thread(_save_delivery, session_id, delivery)
    await asyncio.to_thread(append_event, session_id, "delivery", {**delivery, "created": created, "warnings": warnings})
    return {**delivery, "created": created, "warnings": warnings}


async def _notify_source(info: dict[str, Any], target: Target, client, pr: dict) -> list[str]:
    """Tell the task's source (GitHub issue in another repo is skipped; Jira gets a comment) about the PR."""
    source = (info["task"] or {}).get("source") or {}
    link = pr.get("html_url")
    try:
        if source.get("kind") == "github_issue" and source.get("repo") == target.repo.full_name:
            await client.comment(target.repo, int(source["number"]), f"MPM opened {link} for this issue.\n{MPM_MARKER}")
        elif source.get("kind") == "jira":
            jira = await asyncio.to_thread(integrations.jira)
            await jira.comment(source["key"], f"MPM opened a pull request for this ticket: {link}")
    except (GitHubError, JiraError, integrations.NotConnected, KeyError, ValueError) as exc:
        return [f"Couldn't comment on the source ticket: {exc}"]
    return []


# ---------------------------------------------------------------- review follow-up


async def feedback(session_id: str) -> dict[str, Any]:
    """The pull request's state and the review comments MPM hasn't handled yet."""
    _session, info = await asyncio.to_thread(_load, session_id)
    delivery = info["delivery"]
    if not delivery.get("prNumber"):
        raise DeliveryError("No pull request has been opened for this session yet.")
    target = await asyncio.to_thread(target_for, info)
    client = await asyncio.to_thread(integrations.github)
    number = int(delivery["prNumber"])
    try:
        pr = await client.pull(target.repo, number)
        inline = await client.review_comments(target.repo, number)
        conversation = await client.issue_comments(target.repo, number)
        reviews = await client.reviews(target.repo, number)
    except GitHubError as exc:
        raise DeliveryError(str(exc)) from exc
    handled = set(delivery.get("handledComments") or [])
    items: list[dict] = []
    for c in inline:
        items.append({"id": f"r{c['id']}", "kind": "inline", "author": (c.get("user") or {}).get("login"), "body": c.get("body") or "",
                      "path": c.get("path"), "line": c.get("line") or c.get("original_line"), "url": c.get("html_url"),
                      "createdAt": c.get("created_at")})  # fmt: skip
    for c in conversation:
        items.append({"id": f"c{c['id']}", "kind": "comment", "author": (c.get("user") or {}).get("login"), "body": c.get("body") or "",
                      "url": c.get("html_url"), "createdAt": c.get("created_at")})  # fmt: skip
    for r in reviews:
        if (r.get("body") or "").strip():
            items.append({"id": f"v{r['id']}", "kind": "review", "author": (r.get("user") or {}).get("login"), "body": r.get("body") or "",
                          "state": r.get("state"), "url": r.get("html_url"), "createdAt": r.get("submitted_at")})  # fmt: skip
    items = [i for i in items if MPM_MARKER not in i["body"]]
    for item in items:
        item["handled"] = item["id"] in handled
    items.sort(key=lambda i: i.get("createdAt") or "")
    state = "merged" if pr.get("merged") else pr.get("state")
    if delivery.get("prState") != state:
        delivery["prState"] = state
        await asyncio.to_thread(_save_delivery, session_id, delivery)
    return {"number": number, "url": pr.get("html_url"), "state": state, "draft": bool(pr.get("draft")), "comments": items}


async def address(session_id: str, comment_ids: list[str]) -> None:
    """Hand selected review comments to the agent as a new message, then run it."""
    from app.agent import runner

    data = await feedback(session_id)
    chosen = [c for c in data["comments"] if c["id"] in set(comment_ids)]
    if not chosen:
        raise DeliveryError("Pick at least one comment to address.")
    lines = [f"Review feedback on pull request #{data['number']}. Address each point, run the tests, and summarise what you changed. "
             "If you disagree with a comment, explain why instead of changing the code.", ""]  # fmt: skip
    for c in chosen:
        where = f"{c['path']}:{c['line']}" if c.get("path") else c["kind"]
        lines.append(f"- [{where}] @{c.get('author')}: {c['body'].strip()[:3000]}")
    text = "\n".join(lines)

    def write():
        with session_scope() as db:
            session = db.get(AgentSession, session_id)
            if session.status in store.ACTIVE_STATUSES:
                raise DeliveryError("The agent is working. Wait for it, or stop it first.")
            store.close_pending_calls(db, session_id, "Not run: the user sent review feedback instead.")
            store.add_message(session_id, "user", text, db=db)
            from app.agent.sessions import append_event_in

            append_event_in(db, session_id, "user.message", {"content": text, "reviewComments": [c["id"] for c in chosen]})
            delivery = dict(session.delivery or {})
            delivery["handledComments"] = sorted(set(delivery.get("handledComments") or []) | {c["id"] for c in chosen})
            session.delivery = delivery

    await asyncio.to_thread(write)
    await runner.dispatch(session_id)


def delivery_out(delivery: dict | None) -> dict | None:
    if not delivery:
        return None
    keys = ("repo", "branch", "base", "prNumber", "prUrl", "prState", "draft", "pushedCommit", "pushedAt")
    return {k: delivery.get(k) for k in keys}


__all__ = ["DeliveryError", "address", "build_body", "delivery_out", "feedback", "preview", "publish", "push_url"]
