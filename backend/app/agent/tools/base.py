"""Tool definitions, the context a tool runs in, and the worktree path guard."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.agent.permissions import Risk
from app.agent.sandbox import Sandbox
from app.llm.types import ToolSpec

# Directories never listed or searched, even when not git-ignored.
NOISE_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", ".next", "dist", "build", ".tox", ".ruff_cache", "target", ".gradle", ".idea", ".mpm"}  # fmt: skip

MAX_TOOL_RESULT_CHARS = 30_000
FULL_OUTPUT_CHARS = 200_000  # command/test/diff output; the loop saves it in full and shows the model less


class ToolError(Exception):
    """Expected failure the model can recover from; the message goes back to it verbatim."""


@dataclass
class ToolResult:
    content: str  # what the model sees
    ok: bool = True
    summary: str = ""  # one line for the UI card
    data: dict[str, Any] = field(default_factory=dict)  # structured payload for the UI (diff, tests...)
    changed_files: list[str] = field(default_factory=list)
    # ask_user: the loop pauses instead of continuing.
    pause_for_input: bool = False


Emit = Callable[[str, dict], Awaitable[None]]
CancelCheck = Callable[[], Awaitable[bool]]


@dataclass
class ToolContext:
    session_id: str
    worktree: Path
    base_commit: str
    project_settings: dict[str, Any]
    project_profile: dict[str, Any]
    sandbox: Sandbox
    emit: Emit
    cancelled: CancelCheck
    call_id: str = ""

    def resolve(self, raw: str | None, *, must_exist: bool = False, allow_dir: bool = True) -> Path:
        """Map a model-supplied path to a real path inside the worktree, or refuse."""
        value = (raw or ".").strip().replace("\\", "/")
        root = self.worktree.resolve()
        candidate = Path(value)
        if candidate.is_absolute():
            target = candidate.resolve()
        else:
            target = (root / value).resolve()
        if target != root and root not in target.parents:
            raise ToolError(f"Path {raw!r} is outside the project. Use paths relative to the repository root.")
        if ".git" in target.relative_to(root).parts:
            raise ToolError("The .git directory is off limits; use the git tools.")
        if must_exist and not target.exists():
            raise ToolError(f"{self.rel(target)} does not exist.")
        if not allow_dir and target.is_dir():
            raise ToolError(f"{self.rel(target)} is a directory.")
        return target

    def rel(self, path: Path) -> str:
        try:
            rel = path.resolve().relative_to(self.worktree.resolve()).as_posix()
        except ValueError:
            return str(path)
        return rel or "."


Handler = Callable[[ToolContext, dict[str, Any]], Awaitable[ToolResult]]


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    risk: Risk
    handler: Handler

    def spec(self) -> ToolSpec:
        return ToolSpec(name=self.name, description=self.description, parameters=self.parameters)


def schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


def clip(text: str, limit: int = MAX_TOOL_RESULT_CHARS) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n\n… [{len(text) - limit} characters omitted] …\n\n{text[-half:]}"


def project_files(worktree: Path) -> list[str]:
    """Tracked + untracked files, honouring .gitignore (falls back to a walk without git)."""
    from app.agent import gitops  # hardened git (no hooks/fsmonitor, trusted git dir)

    try:
        out = gitops.git(worktree, "ls-files", "--cached", "--others", "--exclude-standard", timeout=60)
        files = [line for line in out.splitlines() if line]
        return [f for f in files if not NOISE_DIRS.intersection(Path(f).parts[:-1]) and (worktree / f).is_file()]
    except gitops.GitError:
        pass
    result = []
    for path in worktree.rglob("*"):
        if path.is_file() and not NOISE_DIRS.intersection(path.relative_to(worktree).parts):
            result.append(path.relative_to(worktree).as_posix())
    return sorted(result)


def is_binary(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return b"\0" in handle.read(8192)
    except OSError:
        return False
