"""The explore tool: delegate research to a read-only subagent (see app.agent.subagent)."""

from __future__ import annotations

from app.agent.tools.base import Tool, ToolContext, ToolError, ToolResult, schema


async def explore(ctx: ToolContext, args: dict) -> ToolResult:
    task = str(args.get("task") or "").strip()
    if not task:
        raise ToolError("task is required: say what to find out, e.g. 'how are prices computed, and where is tax applied?'")
    focus = args.get("focus") or []
    if isinstance(focus, str):
        focus = [focus]
    from app.agent.subagent import run_explore  # the subagent imports the tool registry

    return await run_explore(ctx, task[:4000], [str(f) for f in focus][:10])


TOOLS = [Tool(
    "explore",
    "Delegate a research question to a read-only explorer that works in its own context and returns a short report "
    "with path:line references. Use it for broad questions that would take many searches and reads (how a feature "
    "works end to end, where something is used, which files a change touches) to keep your own context small. "
    "Not for reading one known file.",
    schema({"task": {"type": "string", "description": "What to find out, with any detail that helps"},
            "focus": {"type": "array", "items": {"type": "string"}, "description": "Paths or symbols to start from"}},
           ["task"]),
    "read", explore,
)]  # fmt: skip
