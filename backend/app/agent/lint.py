"""Fast syntax checks after an edit (the SWE-agent lesson: catch a broken edit at once, not three steps later).

Only parsers, never execution: Python is compiled in-process, JSON and TOML are parsed, and plain JavaScript goes
through `node --check` when node is installed. Anything else is not checked.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tomllib
import warnings
from pathlib import Path

NODE_TIMEOUT_SECONDS = 10
NODE_SUFFIXES = {".js", ".mjs", ".cjs"}


def _python(text: str, rel: str) -> str | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # e.g. invalid escape sequences: not our business here
            compile(text, rel, "exec", dont_inherit=True)
    except SyntaxError as exc:
        where = f"line {exc.lineno}" + (f", column {exc.offset}" if exc.offset else "")
        code = (exc.text or "").rstrip()
        return f"{exc.msg} ({where})" + (f"\n    {code}" if code else "")
    except ValueError as exc:  # null bytes
        return str(exc)
    return None


def _json(text: str) -> str | None:
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:
        return f"{exc.msg} (line {exc.lineno}, column {exc.colno})"
    return None


def _toml(text: str) -> str | None:
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return str(exc)
    return None


def _node(path: Path) -> str | None:
    node = shutil.which("node")
    if not node:
        return None
    try:
        out = subprocess.run(
            [node, "--check", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=NODE_TIMEOUT_SECONDS,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode == 0:
        return None
    lines = [line for line in out.stderr.splitlines() if line.strip() and not line.startswith(("    at ", "Node.js v"))]
    # node prints "file:line", the offending code, a caret, then the error; keep it short and drop the absolute path
    return "\n".join(line.replace(str(path), path.name) for line in lines[:6]) or "syntax error"


def check_text(rel: str, text: str) -> str | None:
    """A syntax error message for this file content, or None (fine, or a type we don't check)."""
    suffix = Path(rel).suffix.lower()
    if suffix in (".py", ".pyi"):
        return _python(text, rel)
    if suffix == ".json" and not rel.endswith(("tsconfig.json", "jsconfig.json")) and "/.vscode/" not in f"/{rel}":
        return _json(text)  # tsconfig and VS Code settings allow comments
    if suffix == ".toml":
        return _toml(text)
    return None


def check_file(path: Path, rel: str, text: str) -> str | None:
    if path.suffix.lower() in NODE_SUFFIXES:
        return _node(path)
    return check_text(rel, text)
