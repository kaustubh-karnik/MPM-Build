"""Git, planning, user-question and code-search tools."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from app.agent import gitops
from app.agent.tools.base import (
    FULL_OUTPUT_CHARS,
    Tool,
    ToolContext,
    ToolError,
    ToolResult,
    clip,
    project_files,
    schema,
)

# ---------------------------------------------------------------- git


async def git_status(ctx: ToolContext, args: dict) -> ToolResult:
    out = await asyncio.to_thread(gitops.git, ctx.worktree, "status", "--short", "--branch")
    return ToolResult(out.strip() or "Clean.", summary="git status")


async def git_diff(ctx: ToolContext, args: dict) -> ToolResult:
    paths = [args["path"]] if args.get("path") else None
    if paths:
        ctx.resolve(paths[0])
    text = await asyncio.to_thread(gitops.diff_text, ctx.worktree, ctx.base_commit, None, paths)
    files = gitops.parse_diff(text)
    summary = f"{len(files)} files changed since the session started"
    return ToolResult(clip(text, FULL_OUTPUT_CHARS) or "No changes since the session started.", summary=summary)


async def git_log(ctx: ToolContext, args: dict) -> ToolResult:
    count = max(1, min(int(args.get("count") or 15), 100))
    cmd = ["log", f"-n{count}", "--date=short", "--format=%h %ad %an  %s"]
    if args.get("path"):
        cmd += ["--", str(ctx.resolve(args["path"]).relative_to(ctx.worktree.resolve()))]
    out = await asyncio.to_thread(gitops.git, ctx.worktree, *cmd)
    return ToolResult(out.strip() or "No commits.", summary=f"last {count} commits")


async def git_commit(ctx: ToolContext, args: dict) -> ToolResult:
    message = str(args.get("message") or "").strip()
    if not message:
        raise ToolError("message is required.")

    def commit():
        gitops.git(ctx.worktree, "add", "-A")
        if not gitops.git(ctx.worktree, "diff", "--cached", "--name-only").strip():
            raise ToolError("Nothing to commit.")
        gitops.git(ctx.worktree, "commit", "-q", "-m", message)
        return gitops.git(ctx.worktree, "log", "-1", "--format=%h %s").strip()

    line = await asyncio.to_thread(commit)
    return ToolResult(f"Committed on the session branch: {line}", summary=f"commit {line}")


# ---------------------------------------------------------------- planning & questions

TODO_STATUSES = ("pending", "in_progress", "done")


async def todo_write(ctx: ToolContext, args: dict) -> ToolResult:
    items = args.get("items")
    if not isinstance(items, list):
        raise ToolError("items must be a list of {content, status}.")
    todos = []
    for item in items[:50]:
        content = str((item or {}).get("content") or "").strip()
        status = (item or {}).get("status") or "pending"
        if content:
            todos.append({"content": content[:300], "status": status if status in TODO_STATUSES else "pending"})
    done = sum(1 for t in todos if t["status"] == "done")
    return ToolResult(f"Plan updated ({done}/{len(todos)} done).", summary=f"plan {done}/{len(todos)}", data={"todos": todos})


async def ask_user(ctx: ToolContext, args: dict) -> ToolResult:
    question = str(args.get("question") or "").strip()
    if not question:
        raise ToolError("question is required.")
    options = [str(o)[:200] for o in (args.get("options") or [])][:6]
    return ToolResult("", summary="waiting for the user", data={"question": question, "options": options}, pause_for_input=True)


# ---------------------------------------------------------------- code search

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_STOP = {"the", "and", "for", "with", "that", "this", "when", "from", "into", "not", "are", "fix", "bug", "wrong", "should", "does", "make", "file", "code", "test", "tests"}  # fmt: skip


def _terms(query: str) -> list[str]:
    words = []
    for raw in _WORD.findall(query):
        parts = [raw] + re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", raw) + raw.split("_")
        for part in parts:
            low = part.lower()
            if len(low) >= 3 and low not in _STOP and low not in words:
                words.append(low)
    return words[:20]


def rank_files(worktree: Path, query: str, profile: dict, limit: int = 15) -> list[dict]:
    """Path, symbol and content matches, plus a boost for files that import or are imported by hits.

    A lighter, worktree-aware version of the v0.1 context bundle ranking, using its symbol graph.
    """
    from app.retrieval.symbol_graph import build_symbol_graph

    terms = _terms(query)
    if not terms:
        return []
    try:
        graph = build_symbol_graph(worktree, profile or {"services": []}, None)
        files_info: dict = graph.get("files") or {}
    except Exception:  # noqa: BLE001 - ranking still works from paths and contents
        files_info = {}
    scores: dict[str, float] = {}
    reasons: dict[str, list[str]] = {}

    def add(path: str, score: float, reason: str) -> None:
        scores[path] = scores.get(path, 0.0) + score
        if reason not in reasons.setdefault(path, []) and len(reasons[path]) < 4:
            reasons[path].append(reason)

    for rel in project_files(worktree)[:20000]:
        low = rel.lower()
        hits = [t for t in terms if t in low]
        if hits:
            add(rel, 3.0 * len(hits), f"path matches {', '.join(hits[:3])}")
        info = files_info.get(rel) or {}
        for symbol in info.get("symbols") or []:
            name = str(symbol.get("name") or "").lower()
            matched = [t for t in terms if t in name]
            if matched:
                add(rel, 4.0 * len(matched), f"defines {symbol.get('name')} (line {symbol.get('start_line')})")
        path = worktree / rel
        try:
            if path.stat().st_size > 300_000:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
        except OSError:
            continue
        content_hits = sum(min(text.count(t), 10) for t in terms)
        if content_hits:
            add(rel, min(content_hits, 30) * 0.5, f"{content_hits} mentions")

    top = sorted(scores, key=scores.get, reverse=True)[:limit]
    for rel in top[:5]:
        info = files_info.get(rel) or {}
        for neighbour in (info.get("imports") or [])[:5] + (info.get("imported_by") or [])[:5]:
            if neighbour in files_info:
                add(neighbour, 1.5, f"related to {rel}")
    ranked = sorted(scores, key=scores.get, reverse=True)[:limit]
    return [{"path": p, "score": round(scores[p], 1), "reasons": reasons.get(p, [])} for p in ranked]


async def find_relevant_files(ctx: ToolContext, args: dict) -> ToolResult:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("query is required: describe the bug or feature, or paste an error / stack trace.")
    ranked = await asyncio.to_thread(rank_files, ctx.worktree, query, ctx.project_profile)
    if not ranked:
        return ToolResult("No likely files found; try grep with specific identifiers.", summary="no matches")
    lines = [f"{r['path']}  (score {r['score']}: {'; '.join(r['reasons'])})" for r in ranked]
    return ToolResult("\n".join(lines), summary=f"{len(ranked)} candidate files", data={"files": ranked})


async def repo_map(ctx: ToolContext, args: dict) -> ToolResult:
    from app.agent import repomap

    focus = args.get("focus") or []
    if isinstance(focus, str):
        focus = [part for part in re.split(r"[,\s]+", focus) if part]
    if not isinstance(focus, list):
        raise ToolError("focus must be a list of file paths, folders or symbol names.")
    tokens = int(args.get("max_tokens") or repomap.DEFAULT_MAP_TOKENS)
    text = await asyncio.to_thread(repomap.build_repo_map, ctx.worktree, max_tokens=tokens, focus=[str(f) for f in focus][:20])
    label = ", ".join(str(f) for f in focus[:3]) + ("…" if len(focus) > 3 else "")
    return ToolResult(text, summary=f"repo map{' for ' + label if label else ''}")


TOOLS = [
    Tool("git_status", "Show changed files on the session branch.", schema({}), "read", git_status),
    Tool(
        "git_diff",
        "Show everything changed since the session started (or for one path), as a unified diff.",
        schema({"path": {"type": "string"}}), "read", git_diff,
    ),
    Tool(
        "git_log",
        "Recent commits, optionally for one path. Useful to see how code got this way.",
        schema({"count": {"type": "integer"}, "path": {"type": "string"}}), "read", git_log,
    ),
    Tool(
        "git_commit",
        "Commit all current changes on the session branch (never pushes). Use when the user asks for commits.",
        schema({"message": {"type": "string"}}, ["message"]), "write", git_commit,
    ),
    Tool(
        "todo_write",
        "Keep a short visible plan for multi-step work. Send the full list each time; mark items in_progress/done as you go.",
        schema({"items": {"type": "array", "items": schema(
            {"content": {"type": "string"}, "status": {"type": "string", "enum": list(TODO_STATUSES)}}, ["content", "status"])}},
            ["items"]),
        "none", todo_write,
    ),
    Tool(
        "ask_user",
        "Ask the user a question and wait for the answer. Only when you are genuinely blocked on a decision "
        "that is theirs to make; otherwise make a sensible choice and say so.",
        schema({"question": {"type": "string"}, "options": {"type": "array", "items": {"type": "string"}}}, ["question"]),
        "none", ask_user,
    ),
    Tool(
        "find_relevant_files",
        "Rank the files most likely involved in a bug or feature, from a description, error message or stack trace. "
        "A good first step before reading code.",
        schema({"query": {"type": "string"}}, ["query"]), "read", find_relevant_files,
    ),
    Tool(
        "repo_map",
        "A map of the code's classes and functions with line numbers, ranked by how much other code depends on them. "
        "With focus (file paths, folders or symbol names) it shows those first, then the code that uses or is used by them.",
        schema({"focus": {"type": "array", "items": {"type": "string"}},
                "max_tokens": {"type": "integer", "description": "Size of the map, 200-4096 (default 1024)"}}),
        "read", repo_map,
    ),
]  # fmt: skip
