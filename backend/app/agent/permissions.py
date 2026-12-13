"""Who decides whether a tool call runs: the mode, the project's rules, and a danger list.

Modes (per project, overridable per session):
  plan       read-only: the agent investigates and proposes; edits and commands are refused.
  review     default. Reads and edits inside the session worktree run freely (they are
             reversible: diff, revert, checkpoints). Commands ask unless allowlisted.
  auto       edits and commands run freely.
  full_auto  like auto; from Phase 3 also pushes and opens PRs without asking.
Dangerous commands ask in every mode unless a project rule allows that exact command.

Approvals are a convenience for the user, not a security boundary: running the tests already runs
code the agent wrote. The sandbox is the boundary.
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

# Redirection, substitution and subshells: what runs can't be judged from the text, so always ask.
_OPAQUE = re.compile(r"[`<>(){}]|\$\(")
_SEPARATORS = re.compile(r"&&|\|\||[;&|\n]")

# Allowlisted tools with options that run another program or write a file.
_UNSAFE_OPTIONS = re.compile(
    r"^rg\b.*\s--(pre|hostname-bin)\b|^git\b.*\s--(output|ext-diff|textconv)\b"
    r"|^go\b.*\s--?(exec|toolexec|vettool|o)\b|^tree\b.*\s-o",
    re.DOTALL,
)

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
    if rule.get("match") == "exact":
        return subject.strip() == pattern
    return fnmatch.fnmatchcase(subject.strip(), pattern)


def _is_exact(rule: dict) -> bool:
    """Names one command. Rules saved before `match` existed count when they hold no wildcard."""
    return rule.get("match") == "exact" or not any(c in (rule.get("pattern") or "*") for c in "*?[")


def command_parts(command: str) -> list[str]:
    """The commands in a chain. Separators inside quotes split too, which can only lead to asking."""
    return [part.strip() for part in _SEPARATORS.split(command) if part.strip()]


def _free_command(command: str) -> bool:
    return not _UNSAFE_OPTIONS.search(command) and any(fnmatch.fnmatchcase(command, p) for p in DEFAULT_COMMAND_ALLOWLIST)


def _command_allowed(command: str, tool: str, rules: list[dict]) -> bool:
    """A wildcard rule speaks for one command, never for whatever is chained behind it: every part needs its own."""
    if _OPAQUE.search(command):
        return False
    parts = command_parts(command)
    return bool(parts) and all(_free_command(p) or any(_rule_matches(r, tool, p) for r in rules) for p in parts)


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
        if rule.get("action") != "deny":
            continue
        # A blocked command stays blocked when it's chained behind another one.
        parts = command_parts(subject) if tool in ("run_command", "run_tests") else []
        if any(_rule_matches(rule, tool, s) for s in (subject, *parts)):
            return PermissionResult("deny", f"blocked by project rule {rule.get('pattern')!r}")

    if risk in ("none", "read"):
        return PermissionResult("allow", "read-only")

    if mode == "plan":
        return PermissionResult("deny", "Plan mode is read-only. Describe the change instead, or ask the user to switch modes.")

    allow_rules = [r for r in rules if r.get("action") == "allow"]
    exact_allow = any(_is_exact(r) and _rule_matches(r, tool, subject) for r in allow_rules)

    # A test target is appended to the test command, so shell syntax in it makes it a command of its own.
    target = str(arguments.get("target") or "")
    runs_custom_command = tool == "run_command" or (
        tool == "run_tests" and (bool(arguments.get("command")) or bool(_COMPOUND.search(target)))
    )
    if runs_custom_command:
        danger = dangerous_reason(subject)
        if danger and not exact_allow:
            return PermissionResult("ask", f"Potentially dangerous: {danger}.")

    if risk == "publish":
        # Every push and pull request is a user click, in every mode and whatever the project rules say.
        return PermissionResult("ask", "Publishing leaves this machine.")

    if risk == "write":
        return PermissionResult("allow", "edits stay in the session worktree")

    # exec
    if mode in ("auto", "full_auto"):
        return PermissionResult("allow", "auto mode")
    if exact_allow:
        return PermissionResult("allow", "project rule")
    if tool == "run_tests" and not runs_custom_command:
        return PermissionResult("allow", "running the project's tests")
    if runs_custom_command:
        if not _COMPOUND.search(subject) and _free_command(subject.strip()):
            return PermissionResult("allow", "allowlisted command")
        if _command_allowed(subject, tool, allow_rules):
            return PermissionResult("allow", "project rule")
    elif any(_rule_matches(r, tool, subject) for r in allow_rules):
        return PermissionResult("allow", "project rule")
    return PermissionResult("ask", "Commands need approval in review mode.")


def always_allow_rule(tool: str, arguments: dict) -> dict:
    """The rule 'Always allow' adds: this command or path and nothing else, even if it contains `*`."""
    return {"tool": tool, "pattern": subject_for(tool, arguments).strip(), "action": "allow", "match": "exact"}
