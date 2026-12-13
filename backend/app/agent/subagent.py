"""Subagents: read-only work in a clean context that ends in a short report.

`run_loop` is the nested loop. Two things use it: the `explore` tool below and the reviewer (reviewer.py).

The main agent calls `explore(task)`. A nested loop then runs on its own in-memory history with read-only tools
and a fixed budget, and its final answer (at most ~1,500 tokens) becomes the tool result. The main context only
ever sees that report, not the dozens of files the explorer read to write it. That's the pattern Anthropic, Claude
Code and Codex use for broad searches.

Nothing here is stored as session messages: the explorer's steps are streamed to the UI as `subagent.*` events
(nested under the parent call by `parentCallId`) and its token use is added to the session's totals. One level
only: the explorer has no explore tool.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.agent import repomap, store
from app.agent.textproto import parse_tool_calls, to_text_protocol, tools_prompt
from app.agent.tools.base import Tool, ToolContext, ToolError, ToolResult, clip
from app.db.models import LlmModel
from app.db.session import session_scope
from app.llm import gateway
from app.llm.errors import LlmError
from app.llm.registry import resolve_role_chain
from app.llm.types import ChatRequest, Message, ToolCall

log = logging.getLogger(__name__)

EXPLORE_TOOL_NAMES = (
    "list_dir", "glob", "grep", "read_file", "find_relevant_files", "repo_map", "read_output", "git_log", "git_diff",
    "git_status",
)  # fmt: skip
MAX_CALLS = 25  # tool-using model calls before the explorer must report
MAX_REPORT_TOKENS = 1500
CHARS_PER_TOKEN = 4
RESULT_CHARS = 8_000  # each tool result, in the explorer's own context
CONTEXT_BUDGET_TOKENS = 40_000  # the explorer's working context, whatever the model's window
DEFAULT_WINDOW = 32_768
REPEAT_LIMIT = 2
ROLE = "fast"  # falls back to the main chain when no fast model is set

SYSTEM = """You are a read-only code explorer working for another AI engineer, who gave you the task below.
Investigate the repository with your tools: you cannot change anything or run commands. Be efficient: search
(grep, glob, find_relevant_files, repo_map) before reading, and read only what answers the task. You have at most
{max_calls} tool calls.

When you know enough, stop calling tools and reply with your report, at most about {report_tokens} tokens:
- The direct answer first.
- The key places, as path:line references with a few words each.
- Short code excerpts only when they are essential.
- What you could not determine, if anything.
Don't describe your search process. The engineer sees only this report, not the files you read.

Repository:
{repo_map}"""

FINAL_NUDGE = (
    "You've used your tool budget. Write your report now from what you found, without calling tools. "
    "Say clearly what you could not check."
)


@dataclass
class _Model:
    window: int
    native_tools: bool


def resolve_model(role: str, model_ref: str | None = None) -> _Model:
    with session_scope() as db:
        if model_ref:
            model: LlmModel | None = db.get(LlmModel, model_ref)
        else:
            chain = resolve_role_chain(db, role) or resolve_role_chain(db, "main")
            model = chain[0].model if chain else None
        if model is None:
            raise gateway.NoModelConfigured("main")
        return _Model(model.context_window or DEFAULT_WINDOW, model.supports_tools is not False)


def _tools(names: tuple[str, ...]) -> list[Tool]:
    from app.agent.tools import TOOLS_BY_NAME

    return [TOOLS_BY_NAME[name] for name in names if name in TOOLS_BY_NAME]


def _trim(history: list[Message], budget_chars: int) -> None:
    """Keep the explorer within its budget: shorten the oldest tool results first (in memory; nothing to cache)."""
    total = sum(len(m.content or "") for m in history)
    for message in history:
        if total <= budget_chars:
            return
        if message.role == "tool" and message.content and len(message.content) > 300:
            total -= len(message.content) - 120
            message.content = message.content[:100] + "\n… [shortened: re-run the tool if you need this again]"


async def run_explore(ctx: ToolContext, task: str, focus: list[str] | None = None) -> ToolResult:
    map_text = await asyncio.to_thread(repomap.build_repo_map, ctx.worktree, max_tokens=600, focus=focus or None)
    system = SYSTEM.format(max_calls=MAX_CALLS, report_tokens=MAX_REPORT_TOKENS, repo_map=map_text)
    brief = task + (f"\n\nStart from: {', '.join(focus)}" if focus else "")
    report, stats = await run_loop(
        ctx, kind="explore", title=task, system=system, brief=brief, tool_names=EXPLORE_TOOL_NAMES, max_calls=MAX_CALLS,
        report_tokens=MAX_REPORT_TOKENS, final_nudge=FINAL_NUDGE, role=ROLE,
    )  # fmt: skip
    report = report or "The explorer finished without a report. Investigate directly instead."
    return ToolResult(
        report, summary=f"explored: {stats['toolCalls']} tool calls, {stats['modelCalls']} model calls", data={"report": report, **stats}
    )


async def run_loop(
    ctx: ToolContext, *, kind: str, title: str, system: str, brief: str, tool_names: tuple[str, ...], max_calls: int,
    report_tokens: int, final_nudge: str, role: str, model_ref: str | None = None, check: Callable[[str], str | None] | None = None,
) -> tuple[str, dict[str, Any]]:  # fmt: skip
    """Run the nested loop until the model reports. `check` may complain about the report once; the model then rewrites it."""
    tools = _tools(tool_names)
    by_name = {tool.name: tool for tool in tools}
    specs = [tool.spec() for tool in tools]
    model = await asyncio.to_thread(resolve_model, role, model_ref)
    window_tokens = min(model.window, CONTEXT_BUDGET_TOKENS)
    if not model.native_tools:
        system += "\n\n" + tools_prompt(specs)
    history: list[Message] = [Message.system(system), Message.user(brief)]
    parent = ctx.call_id
    await ctx.emit("subagent.start", {"parentCallId": parent, "kind": kind, "task": title})

    tool_calls_made = 0
    model_calls = 0
    tokens_in = tokens_out = 0
    answered_by = None
    cost = 0.0
    seen: dict[str, int] = {}
    report = ""
    final = False
    while True:
        if await ctx.cancelled():
            report = report or "(stopped by the user before it finished)"
            break
        final = final or tool_calls_made >= max_calls
        _trim(history, int(window_tokens * 0.75 * CHARS_PER_TOKEN))
        messages = history if model.native_tools else to_text_protocol(history)
        if final:
            messages = [*messages, Message.user(final_nudge)]
        request = ChatRequest(
            messages=messages, tools=[] if final or not model.native_tools else specs,
            max_output_tokens=report_tokens + 500 if final else None,
        )  # fmt: skip
        try:
            result = await gateway.chat(request, role=None if model_ref else role, model_ref=model_ref, purpose=kind)
        except LlmError as exc:
            if exc.kind == "context_length" and not final:
                final = True
                continue
            raise
        model_calls += 1
        answered_by = f"{result.provider_name}/{result.model}"
        if result.usage:
            tokens_in += result.usage.input_tokens
            tokens_out += result.usage.output_tokens
            await asyncio.to_thread(
                store.add_usage, ctx.session_id, result.usage.input_tokens, result.usage.output_tokens, result.cost_usd,
                result.usage.cache_read_tokens, result.usage.cache_write_tokens,
            )  # fmt: skip
        cost += result.cost_usd or 0.0
        content, calls = result.content or "", list(result.tool_calls)
        if not model.native_tools:
            content, calls = parse_tool_calls(content)
        if final or not calls:
            report = content.strip()
            complaint = check(report) if check else None
            if complaint is None:
                break
            check, final, final_nudge = None, True, complaint
            history.append(Message(role="assistant", content=report or "(empty)"))
            continue
        history.append(Message(role="assistant", content=content or None, tool_calls=calls, reasoning=result.reasoning))
        for call in calls:
            output = await _run_tool(ctx, by_name, call, seen)
            tool_calls_made += 1
            history.append(Message(role="tool", content=output, tool_call_id=call.id, name=call.name))

    limit = report_tokens * CHARS_PER_TOKEN
    if kind == "explore" and len(report) > limit:
        report = report[:limit] + "\n… [report cut to its size limit]"
    stats = {"modelCalls": model_calls, "toolCalls": tool_calls_made, "inputTokens": tokens_in, "outputTokens": tokens_out, "costUsd": round(cost, 6), "model": answered_by}
    await ctx.emit("subagent.end", {"parentCallId": parent, "kind": kind, "report": report, **stats})
    return report, stats


async def _run_tool(ctx: ToolContext, by_name: dict[str, Tool], call: ToolCall, seen: dict[str, int]) -> str:
    parent = ctx.call_id
    sub_id = f"{parent}.{call.id}"
    tool = by_name.get(call.name)
    if call.arguments_error:
        return f"Invalid arguments ({call.arguments_error}). Send valid JSON matching the tool schema."
    if tool is None:
        return f"There is no tool called {call.name!r} here. You can use: {', '.join(by_name)}."
    signature = call.name + json.dumps(call.arguments, sort_keys=True)
    seen[signature] = seen.get(signature, 0) + 1
    if seen[signature] > REPEAT_LIMIT:
        return "You already made this exact call; the result is the same. Use what you have or try something else."
    await ctx.emit("subagent.tool.start", {"parentCallId": parent, "callId": sub_id, "name": call.name, "arguments": call.arguments})
    child = ToolContext(
        session_id=ctx.session_id, worktree=ctx.worktree, base_commit=ctx.base_commit,
        project_settings=ctx.project_settings, project_profile=ctx.project_profile, sandbox=ctx.sandbox,
        emit=_quiet, cancelled=ctx.cancelled, call_id=sub_id,
    )  # fmt: skip
    try:
        result = await tool.handler(child, dict(call.arguments))
    except ToolError as exc:
        result = ToolResult(str(exc), ok=False, summary=str(exc).splitlines()[0][:160])
    except (OSError, ValueError, TypeError) as exc:
        result = ToolResult(f"{call.name} failed: {type(exc).__name__}: {exc}", ok=False, summary=f"failed: {exc}"[:160])
    await ctx.emit(
        "subagent.tool.result",
        {"parentCallId": parent, "callId": sub_id, "name": call.name, "ok": result.ok, "summary": result.summary},
    )
    return clip(result.content, RESULT_CHARS)


async def _quiet(_type: str, _data: dict) -> int:
    """Read-only tools don't need to stream anything; the parent emits the explorer's own events."""
    return 0
