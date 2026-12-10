"""Tool calling for models without native support (many small local models).

The tools are described in the system prompt and the model writes calls as
    <tool_call>{"name": "read_file", "arguments": {"path": "src/app.py"}}</tool_call>
Results go back as user messages wrapped in <tool_result>. Parsing is lenient: code
fences, a missing closing tag at the very end, and trailing commas are tolerated;
anything else becomes a ToolCall with `arguments_error` so the model gets told what was wrong.
"""

from __future__ import annotations

import json
import re
import uuid

from app.llm.types import Message, ToolCall, ToolSpec

_BLOCK = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|$)", re.DOTALL)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def tools_prompt(tools: list[ToolSpec]) -> str:
    lines = [
        "# Tools",
        "You can call tools. To call one, write a block exactly like this (JSON inside the tags):",
        '<tool_call>{"name": "read_file", "arguments": {"path": "src/app.py"}}</tool_call>',
        "You may write several blocks in one reply. After your tool calls, stop and wait: the results "
        "arrive in the next message inside <tool_result> tags. When you are finished, reply without any "
        "<tool_call> block.",
        "",
        "Available tools:",
    ]
    for tool in tools:
        params = json.dumps(tool.parameters.get("properties", {}), separators=(",", ":"))
        required = ",".join(tool.parameters.get("required", []))
        lines.append(f"- {tool.name}: {tool.description}\n  arguments: {params}" + (f"\n  required: {required}" if required else ""))
    return "\n".join(lines)


def _loads(text: str):
    text = _FENCE.sub("", text.strip())
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        repaired = re.sub(r",\s*([}\]])", r"\1", text)
        return json.loads(repaired)


def parse_tool_calls(content: str) -> tuple[str, list[ToolCall]]:
    calls: list[ToolCall] = []
    for match in _BLOCK.finditer(content or ""):
        raw = match.group(1)
        call_id = "call_" + uuid.uuid4().hex[:12]
        try:
            data = _loads(raw)
        except (json.JSONDecodeError, ValueError) as exc:
            calls.append(ToolCall(id=call_id, name="invalid", arguments={}, raw_arguments=raw, arguments_error=f"not valid JSON: {exc}"))
            continue
        if not isinstance(data, dict) or not isinstance(data.get("name"), str):
            calls.append(ToolCall(id=call_id, name="invalid", arguments={}, raw_arguments=raw, arguments_error='expected {"name": ..., "arguments": {...}}'))
            continue
        arguments = data.get("arguments") or data.get("parameters") or {}
        if isinstance(arguments, str):
            try:
                arguments = _loads(arguments)
            except (json.JSONDecodeError, ValueError):
                arguments = None
        if not isinstance(arguments, dict):
            calls.append(ToolCall(id=call_id, name=data["name"], arguments={}, raw_arguments=raw, arguments_error="arguments must be a JSON object"))
            continue
        calls.append(ToolCall(id=call_id, name=data["name"], arguments=arguments, raw_arguments=raw))
    clean = _BLOCK.sub("", content or "").strip()
    return clean, calls


def to_text_protocol(messages: list[Message]) -> list[Message]:
    """Rewrite native tool-call messages into plain text the model understands."""
    out: list[Message] = []
    for message in messages:
        if message.role == "assistant" and message.tool_calls:
            blocks = "\n".join(
                "<tool_call>" + json.dumps({"name": c.name, "arguments": c.arguments}) + "</tool_call>" for c in message.tool_calls
            )
            out.append(Message(role="assistant", content=((message.content or "") + "\n" + blocks).strip()))
        elif message.role == "tool":
            text = f'<tool_result name="{message.name}">\n{message.content or ""}\n</tool_result>'
            if out and out[-1].role == "user" and (out[-1].content or "").startswith("<tool_result"):
                out[-1] = Message(role="user", content=out[-1].content + "\n" + text)
            else:
                out.append(Message(role="user", content=text))
        else:
            out.append(message)
    return out
