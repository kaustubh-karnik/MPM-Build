"""Who decides whether a tool call runs: the mode, the project's rules, and a danger list.

Modes (per project, overridable per session):
  plan       read-only: the agent investigates and proposes; edits and commands are refused.
  review     default. Reads and edits inside the session worktree run freely (they are
             reversible: diff, revert, checkpoints). Commands ask unless allowlisted.
  auto       edits and commands run freely.
  full_auto  like auto; from Phase 3 also pushes and opens PRs without asking.
Dangerous commands ask in every mode unless a project rule explicitly allows them.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from typing import Literal

MODES = ("plan", "review", "auto", "full_auto")
Risk = Literal["none", "read", "write", "exec", "publish"]
Decision = Literal["allow", "ask", "deny"]

# Commands that run freely in review mode. Matching is on the whole command line, and
# never applies to compound commands (see _COMPOUND).
DEFAULT_COMMAND_ALLOWLIST = [
    "pytest", "pytest *", "python -m pytest*", "python3 -m pytest*", "uv run pytest*",
    "npm test*", "npm run test*", "npm run lint*", "npm run typecheck*", "npx jest*", "npx vitest*",
    "npx tsc --noEmit*", "yarn test*", "pnpm test*", "pnpm run test*", "go test*", "go vet*",
    "cargo test*", "cargo check*", "mvn -q test*", "./gradlew test*", "ruff check*", "mypy *",
    "ls", "ls *", "pwd", "cat *", "head *", "tail *", "wc *", "rg *", "grep *", "tree*",
    "git status*", "git diff*", "git log*", "git show*", "git branch", "which *",
    "python --version", "python3 --version", "node --version", "npm --version",
]  # fmt: skip

# Shell features that chain or redirect: an allowlisted prefix proves nothing about the rest.
_COMPOUND = re.compile(r"[;&|`<>]|\$\(|\n")

_DANGEROUS = [
    (re.compile(r"\brm\s+(-[a-zA-Z]*\s+)*-[a-zA-Z]*[rR][a-zA-Z]*\s+(-[a-zA-Z]+\s+)*(/|~|\*|\.\.?)(\s|/?$)"), "recursive delete of a top-level path"),
    (re.compile(r"\bgit\s+push\b"), "pushes to a remote"),
    (re.compile(r"--force\b|\s-f\s.*\bpush\b"), "force operation"),
    (re.compile(r"\bgit\s+(reset\s+--hard|clean\s+-[a-zA-Z]*f)"), "discards work"),
    (re.compile(r"\b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z)?sh\b"), "pipes a download into a shell"),
    (re.compile(r"\bsudo\b"), "runs as root"),
    (re.compile(r"\b(mkfs|fdisk|shutdown|reboot|halt|poweroff)\b"), "system operation"),
    (re.compile(r"\bdd\s+if="), "raw disk write"),
    (re.compile(r":\(\)\s*\{"), "fork bomb"),
    (re.compile(r"\bchmod\s+-R\s+777\b"), "opens permissions recursively"),
    (re.compile(r"\b(npm|yarn|pnpm)\s+publish\b|\btwine\s+upload\b|\bcargo\s+publish\b"), "publishes a package"),
]  # fmt: skip


@dataclass
class PermissionResult:
    decision: Decision
    reason: str


def dangerous_reason(command: str) -> str | None:
    for pattern, reason in _DANGEROUS:
        if pattern.search(command):
            return reason
    return None


def _rule_matches(rule: dict, tool: str, subject: str) -> bool:
    if rule.get("tool") not in (tool, "*"):
        return False
    pattern = rule.get("pattern") or "*"
    return fnmatch.fnmatchcase(subject.strip(), pattern)


def subject_for(tool: str, arguments: dict) -> str:
    """The string rules match against: the command for shell tools, the path for file tools."""
    if tool == "run_command":
        return str(arguments.get("command") or "")
    if tool == "run_tests":
        return str(arguments.get("command") or arguments.get("target") or "")
    return str(arguments.get("path") or "")


def decide(tool: str, risk: Risk, arguments: dict, mode: str, rules: list[dict] | None = None) -> PermissionResult:
    rules = rules or []
    subject = subject_for(tool, arguments)

    for rule in rules:
        if rule.get("action") == "deny" and _rule_matches(rule, tool, subject):
            return PermissionResult("deny", f"blocked by project rule {rule.get('pattern')!r}")

    if risk in ("none", "read"):
        return PermissionResult("allow", "read-only")

    if mode == "plan":
        return PermissionResult("deny", "Plan mode is read-only. Describe the change instead, or ask the user to switch modes.")

    explicit_allow = any(r.get("action") == "allow" and _rule_matches(r, tool, subject) for r in rules)

    runs_custom_command = tool == "run_command" or (tool == "run_tests" and bool(arguments.get("command")))
    if runs_custom_command:
        danger = dangerous_reason(subject)
        if danger and not explicit_allow:
            return PermissionResult("ask", f"Potentially dangerous: {danger}.")

    if risk == "publish":
        # Every push and pull request is a user click, in every mode and whatever the project rules say.
        return PermissionResult("ask", "Publishing leaves this machine.")

    if risk == "write":
        return PermissionResult("allow", "edits stay in the session worktree")

    # exec
    if mode in ("auto", "full_auto") or explicit_allow:
        return PermissionResult("allow", "auto mode" if not explicit_allow else "project rule")
    if tool == "run_tests" and not runs_custom_command:
        return PermissionResult("allow", "running the project's tests")
    if not _COMPOUND.search(subject) and any(fnmatch.fnmatchcase(subject.strip(), p) for p in DEFAULT_COMMAND_ALLOWLIST):
        return PermissionResult("allow", "allowlisted command")
    return PermissionResult("ask", "Commands need approval in review mode.")


def always_allow_rule(tool: str, arguments: dict) -> dict:
    """The rule 'Always allow' adds: the exact command or path, never a broad prefix."""
    return {"tool": tool, "pattern": subject_for(tool, arguments).strip() or "*", "action": "allow"}
