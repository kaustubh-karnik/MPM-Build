"""File tools: list, find, read, search, write, edit, delete — all confined to the worktree."""

from __future__ import annotations

import asyncio
import difflib
import fnmatch
import re
import shutil
import subprocess
from pathlib import Path

from app.agent import lint
from app.agent.tools.base import (
    NOISE_DIRS,
    Tool,
    ToolContext,
    ToolError,
    ToolResult,
    clip,
    is_binary,
    project_files,
    schema,
)

MAX_READ_LINES = 2000
DEFAULT_READ_LINES = 400
MAX_READ_BYTES = 400_000
MAX_LINE_CHARS = 2000
MAX_GREP_RESULTS = 100


# ---------------------------------------------------------------- edit engine
# Ported from the v0.1 patcher (`_find_unique_block`): exact match first, then a match that
# ignores trailing whitespace per line; zero or several matches are errors, never guesses.


def _normalize_lines(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def find_unique_block(content: str, target: str) -> tuple[tuple[int, int] | None, str]:
    if not target.strip():
        return None, "old_text is empty"
    count = content.count(target)
    if count == 1:
        start = content.index(target)
        return (start, start + len(target)), "exact"
    if count > 1:
        return None, f"old_text appears {count} times; include more surrounding lines so it is unique (or set replace_all)"

    file_lines = content.splitlines(keepends=True)
    target_lines = target.splitlines()
    wanted = _normalize_lines(target)
    offsets, total = [], 0
    for line in file_lines:
        offsets.append(total)
        total += len(line)
    matches = []
    size = len(target_lines)
    for index in range(0, max(0, len(file_lines) - size + 1)):
        if _normalize_lines("".join(file_lines[index : index + size])) == wanted:
            matches.append(index)
    if len(matches) == 1:
        start_line = matches[0]
        end_line = start_line + size
        end = offsets[end_line] if end_line < len(offsets) else len(content)
        # Keep the file's own final newline handling: don't swallow the line break after the block
        block = content[offsets[start_line] : end]
        if block.endswith("\n") and not target.endswith("\n"):
            end -= 2 if block.endswith("\r\n") else 1
        return (offsets[start_line], end), "whitespace-insensitive"
    if len(matches) > 1:
        return None, f"old_text matches {len(matches)} places (ignoring whitespace); include more context"
    return None, "old_text was not found"


def nearest_matches(content: str, target: str, limit: int = 3) -> str:
    """Help the model re-anchor: show the file regions most similar to what it expected."""
    lines = content.splitlines()
    first = next((line.strip() for line in target.splitlines() if line.strip()), "")
    if not first or not lines:
        return ""
    scored = sorted(
        ((difflib.SequenceMatcher(None, first, line.strip()).ratio(), index) for index, line in enumerate(lines)),
        reverse=True,
    )
    shown, out = set(), []
    for ratio, index in scored:
        if ratio < 0.5 or len(out) >= limit:
            break
        if any(abs(index - s) < 4 for s in shown):
            continue
        shown.add(index)
        start, end = max(0, index - 2), min(len(lines), index + max(3, len(target.splitlines()) + 1))
        snippet = "\n".join(f"{n + 1:>5}| {lines[n]}" for n in range(start, end))
        out.append(f"Near line {index + 1} (similarity {ratio:.0%}):\n{snippet}")
    return "\n\n".join(out)


def _read_text(path: Path) -> tuple[str, bool]:
    """Returns (text with \\n line endings, file used CRLF)."""
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    crlf = "\r\n" in text
    return (text.replace("\r\n", "\n") if crlf else text), crlf


def _write_text(path: Path, text: str, crlf: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.replace("\r\n", "\n")
    if crlf:
        data = data.replace("\n", "\r\n")
    path.write_bytes(data.encode("utf-8"))


def _mini_diff(rel: str, before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True), after.splitlines(keepends=True), f"a/{rel}", f"b/{rel}", n=2
        )
    )


def _apply_edits(content: str, edits: list[dict]) -> tuple[str, list[str]]:
    strategies = []
    for number, edit in enumerate(edits, start=1):
        old = str(edit.get("old_text", "")).replace("\r\n", "\n")
        new = str(edit.get("new_text", "")).replace("\r\n", "\n")
        if old == new:
            raise ToolError(f"Edit {number}: old_text and new_text are identical.")
        if edit.get("replace_all"):
            if old not in content:
                raise ToolError(f"Edit {number}: old_text was not found.\n{nearest_matches(content, old)}")
            content = content.replace(old, new)
            strategies.append("replace_all")
            continue
        span, how = find_unique_block(content, old)
        if span is None:
            hint = nearest_matches(content, old) if "not found" in how else ""
            raise ToolError(f"Edit {number}: {how}." + (f"\n\n{hint}\n\nRe-read the file and retry." if hint else ""))
        content = content[: span[0]] + new + content[span[1] :]
        strategies.append(how)
    return content, strategies


# ---------------------------------------------------------------- handlers


async def list_dir(ctx: ToolContext, args: dict) -> ToolResult:
    root = ctx.resolve(args.get("path"), must_exist=True)
    if not root.is_dir():
        raise ToolError(f"{ctx.rel(root)} is a file; use read_file.")
    depth = max(1, min(int(args.get("depth") or 2), 4))
    files = await asyncio.to_thread(project_files, ctx.worktree)
    prefix = "" if ctx.rel(root) == "." else ctx.rel(root) + "/"
    entries: dict[str, int] = {}
    for rel in files:
        if not rel.startswith(prefix):
            continue
        parts = rel[len(prefix) :].split("/")
        for level in range(1, min(len(parts), depth) + 1):
            key = "/".join(parts[:level]) + ("/" if level < len(parts) else "")
            entries[key] = entries.get(key, 0) + 1
    lines = []
    for key in sorted(entries)[:800]:
        indent = "  " * (key.rstrip("/").count("/"))
        name = key.rstrip("/").split("/")[-1]
        lines.append(f"{indent}{name}/  ({entries[key]} files)" if key.endswith("/") else f"{indent}{name}")
    hidden = sorted(d for d in NOISE_DIRS if (root / d).is_dir())
    if hidden:
        lines.append(f"(not shown: {', '.join(hidden)})")
    text = "\n".join(lines) or "(empty)"
    return ToolResult(clip(text), summary=f"{len(entries)} entries in {ctx.rel(root)}")


async def glob_files(ctx: ToolContext, args: dict) -> ToolResult:
    pattern = str(args.get("pattern") or "").strip()
    if not pattern:
        raise ToolError("pattern is required, e.g. **/*.py or src/**/test_*.ts")
    files = await asyncio.to_thread(project_files, ctx.worktree)
    simple = "/" not in pattern
    matched = [
        f for f in files if fnmatch.fnmatch(f, pattern) or (simple and fnmatch.fnmatch(f.rsplit("/", 1)[-1], pattern))
    ]
    if pattern.startswith("**/"):
        matched += [f for f in files if fnmatch.fnmatch(f, pattern[3:]) and f not in matched]
    shown = matched[:500]
    text = "\n".join(shown) + (f"\n… {len(matched) - 500} more" if len(matched) > 500 else "")
    return ToolResult(text or "No files match.", summary=f"{len(matched)} files match {pattern}")


async def read_file(ctx: ToolContext, args: dict) -> ToolResult:
    path = ctx.resolve(args.get("path"), must_exist=True, allow_dir=False)
    if is_binary(path):
        return ToolResult(f"{ctx.rel(path)} is a binary file ({path.stat().st_size} bytes).", summary="binary file")
    text, _ = await asyncio.to_thread(_read_text, path)
    lines = text.splitlines()
    start = max(1, int(args.get("start_line") or 1))
    end_arg = args.get("end_line")
    # A window by default (SWE-agent's lesson: whole big files drown the model); explicit ranges up to 2000 lines.
    span = min(MAX_READ_LINES, max(1, int(end_arg) - start + 1)) if end_arg else DEFAULT_READ_LINES
    end = min(len(lines), start + span - 1)
    out, size = [], 0
    for number in range(start, end + 1):
        line = lines[number - 1]
        if len(line) > MAX_LINE_CHARS:
            line = line[:MAX_LINE_CHARS] + " … [line truncated]"
        size += len(line)
        if size > MAX_READ_BYTES:
            end = number - 1
            break
        out.append(f"{number:>6}| {line}")
    note = ""
    if end < len(lines):
        note = f"\n\n[Showing lines {start}-{end} of {len(lines)}. Use start_line/end_line to read more.]"
    if not lines:
        note = "(empty file)"
    return ToolResult("\n".join(out) + note, summary=f"{ctx.rel(path)} lines {start}-{end} of {len(lines)}")


def _rg_available() -> bool:
    return shutil.which("rg") is not None


def _grep_sync(ctx: ToolContext, pattern: str, root: Path, glob: str | None, ignore_case: bool) -> list[str]:
    if _rg_available():
        cmd = ["rg", "--line-number", "--no-heading", "--color", "never", "--max-columns", "300", "--max-count", "50"]
        for noise in NOISE_DIRS:
            cmd += ["--glob", f"!{noise}/"]
        if ignore_case:
            cmd.append("-i")
        if glob:
            cmd += ["--glob", glob]
        cmd += ["-e", pattern, str(root)]
        out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        if out.returncode == 2:
            raise ToolError(f"Invalid search: {out.stderr.strip()[:500]}")
        results = []
        for line in out.stdout.splitlines():
            path, _, rest = line.partition(":")
            results.append(f"{ctx.rel(Path(path))}:{rest}")
        return results
    try:
        regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as exc:
        raise ToolError(f"Invalid regular expression: {exc}") from exc
    prefix = "" if ctx.rel(root) == "." else ctx.rel(root).rstrip("/") + "/"
    results = []
    for rel in project_files(ctx.worktree):
        if not rel.startswith(prefix) or (glob and not fnmatch.fnmatch(rel.rsplit("/", 1)[-1], glob) and not fnmatch.fnmatch(rel, glob)):
            continue
        path = ctx.worktree / rel
        if is_binary(path):
            continue
        try:
            for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
                if regex.search(line):
                    results.append(f"{rel}:{number}:{line[:300]}")
        except OSError:
            continue
        if len(results) > MAX_GREP_RESULTS * 2:
            break
    return results


async def grep(ctx: ToolContext, args: dict) -> ToolResult:
    pattern = str(args.get("pattern") or "")
    if not pattern:
        raise ToolError("pattern is required (a regular expression).")
    root = ctx.resolve(args.get("path"), must_exist=True)
    results = await asyncio.to_thread(
        _grep_sync, ctx, pattern, root, args.get("glob"), bool(args.get("case_insensitive"))
    )
    shown = results[:MAX_GREP_RESULTS]
    text = "\n".join(shown)
    if len(results) > MAX_GREP_RESULTS:
        text += f"\n… {len(results) - MAX_GREP_RESULTS} more matches; narrow the pattern or path."
    files = {r.split(":", 1)[0] for r in results}
    return ToolResult(clip(text) or "No matches.", summary=f"{len(results)} matches in {len(files)} files")


async def _syntax_note(path: Path, rel: str, before: str, after: str) -> tuple[str, str | None]:
    """Text to add to an edit's result when the file no longer parses, and the error itself."""
    error = await asyncio.to_thread(lint.check_file, path, rel, after)
    if not error:
        return "", None
    if before and lint.check_text(rel, before):
        return f"\nNote: the file still doesn't parse (it already had a syntax error before this change):\n{error}", error
    return f"\nSyntax check failed after this change (the change was kept; fix it now):\n{error}", error


async def write_file(ctx: ToolContext, args: dict) -> ToolResult:
    path = ctx.resolve(args.get("path"), allow_dir=False)
    content = str(args.get("content") if args.get("content") is not None else "")
    before, crlf = ("", False)
    existed = path.exists()
    if existed:
        if is_binary(path):
            raise ToolError("Refusing to overwrite a binary file.")
        before, crlf = await asyncio.to_thread(_read_text, path)
    await asyncio.to_thread(_write_text, path, content, crlf)
    rel = ctx.rel(path)
    lines = content.count("\n") + (0 if content.endswith("\n") or not content else 1)
    note, error = await _syntax_note(path, rel, before, content)
    return ToolResult(
        f"{'Overwrote' if existed else 'Created'} {rel} ({lines} lines).{note}",
        summary=f"{'updated' if existed else 'created'} {rel}" + (" (syntax error)" if error else ""),
        data={"path": rel, "diff": clip(_mini_diff(rel, before, content), 20_000), "syntaxError": error},
        changed_files=[rel],
    )


async def _edit(ctx: ToolContext, path_arg: str, edits: list[dict]) -> ToolResult:
    path = ctx.resolve(path_arg, must_exist=True, allow_dir=False)
    if is_binary(path):
        raise ToolError("Can't edit a binary file.")
    rel = ctx.rel(path)
    before, crlf = await asyncio.to_thread(_read_text, path)
    after, strategies = _apply_edits(before, edits)
    await asyncio.to_thread(_write_text, path, after, crlf)
    diff = _mini_diff(rel, before, after)
    added = sum(1 for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff.splitlines() if line.startswith("-") and not line.startswith("---"))
    note, error = await _syntax_note(path, rel, before, after)
    return ToolResult(
        f"Edited {rel}: {len(edits)} change(s), +{added} -{removed}.{note}",
        summary=f"edited {rel} (+{added} -{removed})" + (" (syntax error)" if error else ""),
        data={"path": rel, "diff": clip(diff, 20_000), "strategies": strategies, "syntaxError": error},
        changed_files=[rel],
    )


async def edit_file(ctx: ToolContext, args: dict) -> ToolResult:
    return await _edit(
        ctx,
        args.get("path"),
        [{"old_text": args.get("old_text", ""), "new_text": args.get("new_text", ""), "replace_all": args.get("replace_all")}],
    )


async def multi_edit(ctx: ToolContext, args: dict) -> ToolResult:
    edits = args.get("edits")
    if not isinstance(edits, list) or not edits:
        raise ToolError("edits must be a non-empty list of {old_text, new_text}.")
    return await _edit(ctx, args.get("path"), edits)


async def delete_file(ctx: ToolContext, args: dict) -> ToolResult:
    path = ctx.resolve(args.get("path"), must_exist=True, allow_dir=False)
    rel = ctx.rel(path)
    before = "" if is_binary(path) else (await asyncio.to_thread(_read_text, path))[0]
    path.unlink()
    return ToolResult(
        f"Deleted {rel}.", summary=f"deleted {rel}", data={"path": rel, "diff": clip(_mini_diff(rel, before, ""), 20_000)}, changed_files=[rel]
    )


TOOLS = [
    Tool(
        "list_dir",
        "List files and folders (respects .gitignore). Use to orient yourself in the repository.",
        schema({"path": {"type": "string", "description": "Folder relative to the repo root (default '.')"},
                "depth": {"type": "integer", "description": "Levels to expand, 1-4 (default 2)"}}),
        "read", list_dir,
    ),
    Tool(
        "glob",
        "Find files by glob pattern, e.g. '**/*.py', 'src/**/test_*.ts', 'package.json'.",
        schema({"pattern": {"type": "string"}}, ["pattern"]),
        "read", glob_files,
    ),
    Tool(
        "read_file",
        "Read a text file with line numbers. Read before editing. For long files pass start_line/end_line.",
        schema({"path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}, ["path"]),
        "read", read_file,
    ),
    Tool(
        "grep",
        "Search file contents with a regular expression (ripgrep). Returns path:line:text.",
        schema({"pattern": {"type": "string"}, "path": {"type": "string", "description": "Folder or file to search (default '.')"},
                "glob": {"type": "string", "description": "Only files matching, e.g. '*.py'"},
                "case_insensitive": {"type": "boolean"}}, ["pattern"]),
        "read", grep,
    ),
    Tool(
        "edit_file",
        "Replace old_text with new_text in a file. old_text must match exactly one place (copy it from read_file "
        "output without the line-number prefix, with enough context to be unique). Set replace_all to change every occurrence.",
        schema({"path": {"type": "string"}, "old_text": {"type": "string"}, "new_text": {"type": "string"},
                "replace_all": {"type": "boolean"}}, ["path", "old_text", "new_text"]),
        "write", edit_file,
    ),
    Tool(
        "multi_edit",
        "Several edit_file changes to one file, applied in order, all or nothing.",
        schema({"path": {"type": "string"},
                "edits": {"type": "array", "items": schema({"old_text": {"type": "string"}, "new_text": {"type": "string"},
                                                              "replace_all": {"type": "boolean"}}, ["old_text", "new_text"])}},
               ["path", "edits"]),
        "write", multi_edit,
    ),
    Tool(
        "write_file",
        "Create a file, or overwrite one completely. Prefer edit_file for changes to existing files.",
        schema({"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
        "write", write_file,
    ),
    Tool(
        "delete_file",
        "Delete a file.",
        schema({"path": {"type": "string"}}, ["path"]),
        "write", delete_file,
    ),
]  # fmt: skip
