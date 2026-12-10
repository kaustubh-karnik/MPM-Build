"""Tools for the agent's own memory: full tool outputs, session notes, and memory suggestions."""

from __future__ import annotations

import asyncio

from app.agent import context as ctx_mod
from app.agent.tools.base import Tool, ToolContext, ToolError, ToolResult, schema

READ_OUTPUT_DEFAULT_LINES = 200
READ_OUTPUT_MAX_LINES = 600
MAX_NOTES_CHARS = 20_000


async def read_output(ctx: ToolContext, args: dict) -> ToolResult:
    call_id = str(args.get("id") or "").strip()
    if not call_id:
        raise ToolError("Give the id of the tool call whose output you want (shown in the shortened result).")
    text = await asyncio.to_thread(ctx_mod.full_output, ctx.session_id, call_id)
    if text is None:
        raise ToolError(f"No output found for tool call {call_id!r} in this session.")
    lines = text.splitlines()
    offset = max(1, int(args.get("offset") or 1))
    limit = max(1, min(int(args.get("limit") or READ_OUTPUT_DEFAULT_LINES), READ_OUTPUT_MAX_LINES))
    chunk = lines[offset - 1 : offset - 1 + limit]
    if not chunk:
        return ToolResult(f"(the output has {len(lines)} lines; offset {offset} is past the end)", summary="past the end")
    body = "\n".join(f"{n:>6}| {line}" for n, line in enumerate(chunk, start=offset))
    end = offset + len(chunk) - 1
    more = f"\n… lines {end + 1}-{len(lines)} not shown (read_output offset={end + 1})" if end < len(lines) else ""
    return ToolResult(body + more, summary=f"output {call_id} lines {offset}-{end} of {len(lines)}")


async def notes(ctx: ToolContext, args: dict) -> ToolResult:
    action = (args.get("action") or "read").strip()
    path = ctx_mod.notes_path(ctx.session_id)
    current = ctx_mod.read_notes(ctx.session_id)
    if action == "read":
        return ToolResult(current or "(no notes yet)", summary=f"{len(current.splitlines())} lines of notes")
    text = str(args.get("text") or "")
    if action not in ("write", "append"):
        raise ToolError("action must be read, write (replace all notes) or append.")
    new = text if action == "write" else (current.rstrip("\n") + "\n" + text if current.strip() else text)
    if len(new) > MAX_NOTES_CHARS:
        raise ToolError(f"Notes would be {len(new)} characters; keep them under {MAX_NOTES_CHARS}. Condense them with action='write'.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new.rstrip("\n") + "\n", encoding="utf-8")
    return ToolResult("Notes saved.", summary=f"notes: {len(new.splitlines())} lines")


async def remember(ctx: ToolContext, args: dict) -> ToolResult:
    from app.agent import repo_memory, store

    try:
        section, title, body = repo_memory.check_suggestion(args.get("section") or "", args.get("title") or "", args.get("body") or "")
    except repo_memory.MemoryRejected as exc:
        raise ToolError(f"Not suggested: {exc}") from exc
    suggestion = await asyncio.to_thread(
        store.add_suggestion, ctx.session_id, section, title, body, args.get("why"), source="agent"
    )
    await ctx.emit("memory.suggested", {"suggestions": [suggestion]})
    return ToolResult(
        "Suggested to the user for the project memory file; they will accept or reject it. Carry on with the task.",
        summary=f"suggested memory: {title}",
    )


TOOLS = [
    Tool(
        "read_output",
        "Read a tool result that was shortened or cleared to save context, by its tool call id, in line ranges.",
        schema({"id": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}}, ["id"]),
        "none", read_output,
    ),  # fmt: skip
    Tool(
        "notes",
        "Your scratchpad for this session (not part of the code; survives context compaction). Record findings, "
        "hypotheses and progress on long tasks; read them back when you lose track. action: read | write | append.",
        schema({"action": {"type": "string", "enum": ["read", "write", "append"]}, "text": {"type": "string"}}, ["action"]),
        "none", notes,
    ),  # fmt: skip
    Tool(
        "remember",
        "Propose a durable lesson about this repository for its memory file (.mpm/MEMORY.md), e.g. a setup step, "
        "a convention, a gotcha. The user approves it; it's loaded into future sessions. Not for task progress "
        "(use notes) and never for secrets.",
        schema({"section": {"type": "string", "enum": ["conventions", "commands", "gotchas", "decisions"]},
                "title": {"type": "string"}, "body": {"type": "string"}, "why": {"type": "string"}},
               ["section", "title", "body"]),
        "none", remember,
    ),  # fmt: skip
]
