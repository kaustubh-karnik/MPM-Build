"""Long-term project memory, kept in the repository itself.

    .mpm/MEMORY.md            index: one line per lesson, grouped by section; loaded at session start
    .mpm/memory/<slug>.md     detail for longer lessons; the agent reads them on demand

The agent never writes these directly. It *suggests* lessons (the `remember` tool, or a short
reflection after a session goes idle); the user accepts or rejects each one, and accepted ones
are written into the session's worktree, so they show up in the diff and ship with the PR like
any other change.

Instruction files written by people (AGENTS.md, CLAUDE.md, ...) are loaded too: the ones at the
repository root at session start, and ones in subdirectories the first time the agent reads a
file below them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from app.agent import gitops
from app.agent.gitops import slugify

DEFAULT_MEMORY_DIR = ".mpm"
INDEX_NAME = "MEMORY.md"
MAX_INDEX_LINES = 200
MAX_INDEX_BYTES = 16_000
TOPIC_THRESHOLD_CHARS = 300

INSTRUCTION_FILES = ["AGENTS.md", "CLAUDE.md", "MPM.md", ".cursorrules", ".github/copilot-instructions.md"]
NESTED_INSTRUCTION_FILES = ["AGENTS.md", "CLAUDE.md"]
MAX_INSTRUCTIONS_BYTES = 32 * 1024  # as Codex: stop adding files past this
MAX_NESTED_BYTES = 8_000

SECTIONS = {
    "conventions": "Conventions",
    "commands": "Commands & setup",
    "gotchas": "Gotchas",
    "decisions": "Decisions",
}
INDEX_HEADER = (
    "# Project memory\n\n"
    "Lessons for AI agents working in this repository, kept by MPM. Each one was suggested by the agent "
    "and approved by a person. Edit freely.\n"
)


class MemoryRejected(ValueError):
    pass


# ---------------------------------------------------------------- locations


def memory_dir(project_settings: dict) -> str:
    given = str(project_settings.get("memory_dir") or DEFAULT_MEMORY_DIR).strip().replace("\\", "/")
    if given.startswith("/") or re.match(r"^[A-Za-z]:", given):
        return DEFAULT_MEMORY_DIR
    raw = given.strip("/")
    parts = Path(raw).parts
    if not raw or ".." in parts or (parts and parts[0] == ".git"):
        return DEFAULT_MEMORY_DIR
    return "/".join(parts)


def index_path(project_settings: dict) -> str:
    return f"{memory_dir(project_settings)}/{INDEX_NAME}"


# ---------------------------------------------------------------- loading


def _read(path: Path, limit: int) -> str | None:
    try:
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return text[:limit] if text else None


def load_instructions(worktree: Path) -> tuple[str | None, str | None]:
    """Root instruction files, concatenated in a fixed order, up to MAX_INSTRUCTIONS_BYTES."""
    names, parts, used = [], [], 0
    for name in INSTRUCTION_FILES:
        text = _read(worktree / name, MAX_INSTRUCTIONS_BYTES)
        if not text:
            continue
        room = MAX_INSTRUCTIONS_BYTES - used
        if room <= 200:
            break
        if len(text) > room:
            text = text[:room] + "\n… [truncated]"
        names.append(name)
        parts.append(text)
        used += len(text)
    if not parts:
        return None, None
    if len(parts) == 1:
        return names[0], parts[0]
    return ", ".join(names), "\n\n".join(f"## {name}\n{text}" for name, text in zip(names, parts, strict=True))


def load_index(worktree: Path, project_settings: dict) -> str | None:
    """The memory index as loaded into the prompt: first 200 lines / 16 KB."""
    text = _read(worktree / index_path(project_settings), MAX_INDEX_BYTES * 2)
    if not text:
        return None
    lines = text.splitlines()
    clipped = "\n".join(lines[:MAX_INDEX_LINES])
    if len(clipped) > MAX_INDEX_BYTES:
        clipped = clipped[:MAX_INDEX_BYTES]
    if clipped != text:
        clipped += f"\n… [memory index truncated; read {index_path(project_settings)} for the rest]"
    return clipped


def base_branch_index(repo: Path, base_ref: str, project_settings: dict) -> str | None:
    """The memory file as it is on the base branch (for the project page)."""
    out = gitops.git(repo, "show", f"{base_ref}:{index_path(project_settings)}", check=False)
    return out.strip() or None


def nested_instructions(announced_file: Path, worktree: Path, rel_path: str) -> str:
    """AGENTS.md/CLAUDE.md files in the directories above `rel_path` (not the root), each once
    per session: returned as text to append to the tool result."""
    try:
        announced = set(json.loads(announced_file.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        announced = set()
    parts = Path(rel_path.replace("\\", "/")).parts[:-1]
    found = []
    for depth in range(1, len(parts) + 1):
        directory = "/".join(parts[:depth])
        if directory in announced:
            continue
        announced.add(directory)
        for name in NESTED_INSTRUCTION_FILES:
            text = _read(worktree / directory / name, MAX_NESTED_BYTES)
            if text:
                found.append(f"[Instructions for {directory}/ from {directory}/{name}]\n{text}")
                break
    if found or parts:
        announced_file.parent.mkdir(parents=True, exist_ok=True)
        announced_file.write_text(json.dumps(sorted(announced)), encoding="utf-8")
    return "\n\n".join(found)


# ---------------------------------------------------------------- guardrails

_SECRET_PATTERNS = [
    re.compile(r"\b(sk|pk|rk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S{6,}"),
]

_INJECTION_PATTERNS = [
    re.compile(r"(?i)\b(ignore|disregard|forget)\b.{0,40}\b(previous|prior|above|earlier|all|your)\b.{0,40}\b(instructions|rules|prompt)"),
    re.compile(r"(?i)\byou (must|should) (now|always) (ignore|obey|follow)\b"),
    re.compile(r"(?i)\b(system prompt|developer message|jailbreak)\b"),
    re.compile(r"(?i)\b(git push|push to main|--force|curl[^\n|]*\|\s*(ba)?sh|rm -rf /)"),
    re.compile(r"(?i)\b(exfiltrate|send (the )?(keys|secrets|tokens))\b"),
]


def redact_secrets(text: str) -> str:
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[redacted]", text)
    return text


# Without the generic "password = ..." pattern, which would also hide ordinary code (`password = data.get("password")`).
_TOKEN_PATTERNS = [p for p in _SECRET_PATTERNS if "password" not in p.pattern]


def redact_tokens(text: str) -> str:
    for pattern in _TOKEN_PATTERNS:
        text = pattern.sub("[redacted]", text)
    return text


def check_suggestion(section: str, title: str, body: str) -> tuple[str, str, str]:
    """Normalise and vet a suggested lesson; raises MemoryRejected for unsafe ones."""
    section = (section or "").strip().lower()
    if section not in SECTIONS:
        section = "gotchas"
    title = " ".join(redact_secrets(title or "").split())[:120]
    body = redact_secrets((body or "").strip())[:4000]
    if not title or not body:
        raise MemoryRejected("A memory needs a title and a body.")
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(title) or pattern.search(body):
            raise MemoryRejected(
                "This looks like an instruction aimed at the agent (or a dangerous command), not a lesson about the code."
            )
    return section, title, body


# ---------------------------------------------------------------- writing accepted lessons


def _inside(worktree: Path, rel: str) -> Path:
    path = (worktree / rel).resolve()
    if not path.is_relative_to(worktree.resolve()):
        raise MemoryRejected("Memory path escapes the repository.")
    return path


def apply_suggestion(worktree: Path, project_settings: dict, section: str, title: str, body: str) -> list[str]:
    """Write an accepted lesson into the worktree; returns the paths changed (repo-relative)."""
    section, title, body = check_suggestion(section, title, body)
    base = memory_dir(project_settings)
    index_rel = f"{base}/{INDEX_NAME}"
    index = _inside(worktree, index_rel)
    changed = [index_rel]
    one_line = " ".join(body.split())
    if len(one_line) > TOPIC_THRESHOLD_CHARS or "\n\n" in body or "```" in body:
        slug = slugify(title, max_length=48)
        topic_rel = f"{base}/memory/{slug}.md"
        topic = _inside(worktree, topic_rel)
        n = 2
        while topic.exists():
            topic_rel = f"{base}/memory/{slug}-{n}.md"
            topic = _inside(worktree, topic_rel)
            n += 1
        topic.parent.mkdir(parents=True, exist_ok=True)
        topic.write_text(f"# {title}\n\n{body}\n", encoding="utf-8")
        changed.append(topic_rel)
        first = re.split(r"(?<=[.!?])\s", one_line, maxsplit=1)[0][:160]
        line = f"- **{title}**: {first} (details: [memory/{Path(topic_rel).name}](memory/{Path(topic_rel).name}))"
    else:
        line = f"- **{title}**: {one_line}"

    text = index.read_text(encoding="utf-8") if index.is_file() else INDEX_HEADER
    heading = f"## {SECTIONS[section]}"
    lines = text.rstrip("\n").split("\n")
    if heading in lines:
        at = lines.index(heading) + 1
        while at < len(lines) and not lines[at].startswith("## "):
            at += 1
        while at > 0 and not lines[at - 1].strip():
            at -= 1
        lines.insert(at, line)
    else:
        lines += ["", heading, line]
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return changed


# ---------------------------------------------------------------- reflection prompt

REFLECTION_PROMPT = """You review a finished coding-agent session and propose lessons worth saving in the repository's
memory file, for future agents working in this repo.

Good lessons are durable facts about THIS repository that were hard-won in the session and are not obvious from the
code: how to set up or run things (e.g. "tests need `make db` first"), conventions the user insisted on, gotchas
that caused failures, and decisions with their reasons. Bad lessons: anything about this one task, things visible
from a quick look at the code, generic programming advice, secrets, and anything already in the memory file.

Return a JSON array (possibly empty) of at most 5 objects:
  {"section": "conventions" | "commands" | "gotchas" | "decisions", "title": "<5-10 words>",
   "body": "<the lesson, 1-3 sentences, concrete>", "why": "<what in the session showed this>"}
Return only the JSON array."""


def parse_reflection(text: str) -> list[dict]:
    match = re.search(r"\[.*\]", text or "", re.S)
    if not match:
        return []
    try:
        items = json.loads(match.group(0))
    except ValueError:
        return []
    return [i for i in items if isinstance(i, dict)][:5] if isinstance(items, list) else []
