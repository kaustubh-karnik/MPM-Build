"""Context management: keeping a long session inside the model's window, cheaply.

Tiers, cheapest first (see ARCHITECTURE.md / the research notes in the plan):

  0. Restorable output: a long tool result is saved in full under the session's data dir and
     the model sees its head and tail plus a pointer (`read_output`). Nothing is lost.
  1. Masking (at ~55% of the window): bodies of older tool results are replaced by a short
     placeholder, in one step, and recorded on the rows so every later request carries the
     same text (the provider's prompt cache keeps working until the next tier fires).
     Errors and the latest test run are never masked.
  2. Summary (at ~80%, or when the provider says the prompt is too long): the fast model
     summarises the older turns into fixed sections; user messages are kept verbatim within
     a budget, and the current state (plan, changed files, last test result, notes) is
     re-injected so the agent can carry on.

The message log itself is append-only: masked and summarised rows keep their content, so a
rewind can bring them back.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from sqlalchemy import select, update

from app.agent.tools.base import clip
from app.core.settings import get_mpm_settings
from app.db.models import AgentMessage
from app.db.session import session_scope

MODEL_RESULT_CHARS = 12_000  # what the model sees of one tool result before tier 0 kicks in (large windows)
MIN_RESULT_CHARS = 2_000
RESULT_FRACTION = 0.08  # of the window, in characters
MASK_AT = 0.55
COMPACT_AT = 0.80
KEEP_RECENT_FRACTION = 0.30
# Tier 1 masks down well below its trigger (hysteresis), so it fires in occasional steps rather than on every call:
# each masking rewrites history mid-context and costs a prompt-cache miss from that point on.
KEEP_UNMASKED_RESULTS = 10
MIN_UNMASKED_RESULTS = 2
KEEP_UNMASKED_FRACTION = 0.10
MIN_MASKABLE_CHARS = 400
USER_VERBATIM_TOKENS = 8_000
SUMMARY_MAX_TOKENS = 6_000
NOTES_REINJECT_LINES = 40
CHARS_PER_TOKEN = 3.5

_CALL_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")
_CRLF_RE = re.compile(r"\r+\n")


# ---------------------------------------------------------------- session files


def session_dir(session_id: str) -> Path:
    """Per-session files the sandbox never sees (outputs, notes): under the worker's data dir."""
    return get_mpm_settings().data_dir / "sessions" / session_id


def output_path(session_id: str, call_id: str) -> Path | None:
    if not _CALL_ID_RE.match(call_id or ""):
        return None
    return session_dir(session_id) / "outputs" / f"{call_id}.txt"


def notes_path(session_id: str) -> Path:
    return session_dir(session_id) / "notes.md"


def read_notes(session_id: str) -> str:
    try:
        return notes_path(session_id).read_text(encoding="utf-8")
    except OSError:
        return ""


# ---------------------------------------------------------------- tier 0: restorable output


def result_chars_for(context_window: int | None) -> int:
    """How much of one tool result stays in the model's view: about 8% of the window, 2K-12K characters.

    Small windows need a smaller cap, or a single long result fills the recent tail that compaction keeps and every
    new result triggers another compaction (the evals' long_session task caught this with a 12K window).
    """
    if not context_window:
        return MODEL_RESULT_CHARS
    return max(MIN_RESULT_CHARS, min(MODEL_RESULT_CHARS, int(context_window * CHARS_PER_TOKEN * RESULT_FRACTION)))


def offload(session_id: str, call_id: str, name: str, content: str, limit: int = MODEL_RESULT_CHARS) -> str:
    """The text the model sees for a tool result; long ones are saved in full and shortened."""
    if name == "read_output" or len(content) <= limit:
        return content
    # Terminal output (TTY, Windows) ends lines with CRLF or even CR CR LF: save plain lines.
    content = _CRLF_RE.sub("\n", content)
    path = output_path(session_id, call_id)
    if path is None:
        return clip(content, limit)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    lines = content.count("\n") + 1
    head, tail = content[: limit * 2 // 3], content[-limit // 3 :]
    tail_start = content.count("\n", 0, len(content) - len(tail)) + 1
    return (
        f"{head}\n\n… [output shortened: {lines} lines, {len(content)} characters in total. "
        f'The full output is saved: read_output(id="{call_id}", offset=<line>, limit=<lines>). '
        f"The part below starts at line {tail_start}.] …\n\n{tail}"
    )


def full_output(session_id: str, call_id: str) -> str | None:
    """A tool result in full: the saved file, else the stored message (short or masked ones)."""
    path = output_path(session_id, call_id)
    if path is not None and path.is_file():
        return path.read_text(encoding="utf-8", errors="replace")
    with session_scope() as db:
        row = db.scalar(
            select(AgentMessage).where(
                AgentMessage.session_id == session_id, AgentMessage.role == "tool", AgentMessage.tool_call_id == call_id
            )
        )
        return None if row is None else (row.content or "")


# ---------------------------------------------------------------- tier 1: masking


def masked_placeholder(name: str | None, call_id: str | None) -> str:
    return (
        f"[Output of {name or 'this tool'} cleared to save context. "
        f'read_output(id="{call_id}") shows it again; or re-run the tool if things may have changed.]'
    )


def mask_old_results(session_id: str, context_window: int) -> int:
    """Tier 1: mask bodies of older, successful, non-trivial tool results. Returns how many.

    The newest results stay readable: up to KEEP_UNMASKED_RESULTS of them within ~20% of the
    window (at least MIN_UNMASKED_RESULTS, so a small window still keeps the latest few)."""
    keep_chars = context_window * KEEP_UNMASKED_FRACTION * CHARS_PER_TOKEN
    with session_scope() as db:
        rows = db.scalars(
            select(AgentMessage)
            .where(AgentMessage.session_id == session_id, AgentMessage.role == "tool", AgentMessage.compacted.is_(False))
            .order_by(AgentMessage.id)
        ).all()
        kept, used = 0, 0
        for row in reversed(rows):
            size = 0 if row.masked else len(row.content or "")
            if kept >= KEEP_UNMASKED_RESULTS or (kept >= MIN_UNMASKED_RESULTS and used + size > keep_chars):
                break
            kept += 1
            used += size
        last_tests = next((r.id for r in reversed(rows) if r.name == "run_tests"), None)
        candidates = [
            r.id
            for r in rows[: len(rows) - kept]
            if not r.masked and r.ok is not False and r.id != last_tests and len(r.content or "") >= MIN_MASKABLE_CHARS
        ]
        if candidates:
            db.execute(update(AgentMessage).where(AgentMessage.id.in_(candidates)).values(masked=True))
        return len(candidates)


# ---------------------------------------------------------------- tier 2: summary


SUMMARY_INSTRUCTIONS = """You are compacting the history of a coding session so the agent can continue without it.
Write a concise, specific summary with exactly these sections (markdown headings), omitting empty ones:

## Goal
What the user wants, including constraints and preferences they stated.
## Decisions
Choices made and why (approaches taken or ruled out).
## Files
Files read and files changed, with what changed in each.
## Commands and tests
Commands/tests run and their outcomes (pass/fail counts, key errors).
## Open problems
Errors or questions still unresolved.
## Next steps
What the agent was about to do next.

Use exact names, paths, error messages and numbers. Do not invent anything. Do not address the user."""


def transcript(rows: list[AgentMessage], per_result_chars: int = 1500) -> str:
    parts = []
    for row in rows:
        if row.role == "tool":
            parts.append(f"[{row.name} result{' (failed)' if row.ok is False else ''}]\n{clip(row.content or '', per_result_chars)}")
        elif row.role == "assistant":
            calls = ", ".join(f"{c['name']}({json.dumps(c.get('arguments') or {})[:200]})" for c in row.tool_calls or [])
            parts.append(f"ASSISTANT: {row.content or ''}" + (f"\n[calls: {calls}]" if calls else ""))
        elif row.role == "summary":
            parts.append(f"EARLIER SUMMARY:\n{row.content or ''}")
        else:
            parts.append(f"USER: {row.content or ''}")
    return "\n\n".join(parts)


def verbatim_user_messages(rows: list[AgentMessage], budget_tokens: int = USER_VERBATIM_TOKENS) -> list[str]:
    """The user's own words, newest first within the budget, returned oldest first (as Codex does)."""
    budget = int(budget_tokens * CHARS_PER_TOKEN)
    picked: list[str] = []
    for row in reversed(rows):
        if row.role != "user" or not (row.content or "").strip() or (row.content or "").startswith("<"):
            continue
        text = row.content.strip()
        if len(text) > budget:
            if not picked:
                picked.append(text[:budget] + " …")
            break
        picked.append(text)
        budget -= len(text)
    return list(reversed(picked))


def summary_budget_tokens(context_window: int) -> int:
    return max(800, min(int(context_window * 0.05), SUMMARY_MAX_TOKENS))


def state_block(
    *, todos: list, changed_files: list[str], last_test: str | None, recent_reads: list[str], notes: str
) -> str:
    """What the agent needs right after a compaction to pick up where it was."""
    lines = ["## Current state (restored after compaction)"]
    if todos:
        lines.append("Plan:")
        for item in todos:
            mark = {"completed": "x", "in_progress": "~"}.get(str(item.get("status")), " ")
            lines.append(f"- [{mark}] {item.get('content', '')}")
    lines.append("Changed files in the worktree: " + (", ".join(changed_files[:40]) if changed_files else "none yet"))
    if len(changed_files) > 40:
        lines.append(f"(and {len(changed_files) - 40} more)")
    if last_test:
        lines.append(f"Last test run: {last_test}")
    if recent_reads:
        lines.append("Recently read (re-read before editing them): " + ", ".join(recent_reads))
    if notes.strip():
        note_lines = notes.strip().splitlines()
        lines.append("Your notes (notes tool):\n" + "\n".join(note_lines[:NOTES_REINJECT_LINES]))
        if len(note_lines) > NOTES_REINJECT_LINES:
            lines.append(f"(notes continue: {len(note_lines) - NOTES_REINJECT_LINES} more lines, notes(action='read'))")
    return "\n".join(lines)


def recent_reads(rows: list[AgentMessage], limit: int = 5) -> list[str]:
    seen: list[str] = []
    for row in reversed(rows):
        if row.role != "assistant":
            continue
        for call in reversed(row.tool_calls or []):
            if call.get("name") == "read_file":
                path = (call.get("arguments") or {}).get("path")
                if path and path not in seen:
                    seen.append(path)
        if len(seen) >= limit:
            break
    return seen[:limit]


def last_test_line(rows: list[AgentMessage]) -> str | None:
    for row in reversed(rows):
        if row.role == "tool" and row.name == "run_tests":
            text = (row.content or "").strip().splitlines()
            tail = [line for line in text if line.strip()][-1:] if text else []
            return ("passed: " if row.ok else "failed: ") + (tail[0][:200] if tail else "(no output)")
    return None


def render_summary(summary: str) -> str:
    return f"<session-summary>\nThe earlier part of this session was compacted. Summary:\n\n{summary}\n</session-summary>"
