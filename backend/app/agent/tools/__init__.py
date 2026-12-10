"""The agent's tool set."""

from __future__ import annotations

from app.agent.tools import explore, files, memory, misc, shell
from app.agent.tools.base import Tool, ToolContext, ToolError, ToolResult

ALL_TOOLS: list[Tool] = [*files.TOOLS, *shell.TOOLS, *misc.TOOLS, *memory.TOOLS, *explore.TOOLS]
TOOLS_BY_NAME: dict[str, Tool] = {tool.name: tool for tool in ALL_TOOLS}


def tools_for_mode(mode: str) -> list[Tool]:
    """Every mode gets the same tool list, so switching modes mid-session never changes the cached prompt prefix
    ("mask, don't remove"). Plan mode's limits are enforced by the permission layer, which refuses write and exec
    tools there, and stated in the mode rules of the system prompt."""
    return list(ALL_TOOLS)


__all__ = ["ALL_TOOLS", "TOOLS_BY_NAME", "Tool", "ToolContext", "ToolError", "ToolResult", "tools_for_mode"]
