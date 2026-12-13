"""Command tools: run_command and run_tests, both executed in the session sandbox."""

from __future__ import annotations

import re
import shlex

from app.agent.tools.base import FULL_OUTPUT_CHARS, Tool, ToolContext, ToolError, ToolResult, clip, schema

DEFAULT_COMMAND_TIMEOUT = 300
MAX_COMMAND_TIMEOUT = 1800
DEFAULT_TEST_TIMEOUT = 900


async def _run(ctx: ToolContext, command: str, cwd_arg: str | None, timeout: int):
    cwd = ctx.resolve(cwd_arg, must_exist=True)
    if not cwd.is_dir():
        raise ToolError(f"{ctx.rel(cwd)} is not a directory.")

    async def on_output(text: str) -> None:
        await ctx.emit("tool.output", {"callId": ctx.call_id, "text": text})

    env = {k: str(v) for k, v in (ctx.project_settings.get("env") or {}).items()}
    return await ctx.sandbox.exec(command, cwd=cwd, timeout=timeout, env=env, on_output=on_output, cancelled=ctx.cancelled)


def _describe_exit(result) -> str:
    if result.cancelled:
        return "cancelled by the user"
    if result.timed_out:
        return "killed: timed out"
    return f"exit code {result.exit_code}"


async def run_command(ctx: ToolContext, args: dict) -> ToolResult:
    command = str(args.get("command") or "").strip()
    if not command:
        raise ToolError("command is required.")
    timeout = max(5, min(int(args.get("timeout_seconds") or DEFAULT_COMMAND_TIMEOUT), MAX_COMMAND_TIMEOUT))
    result = await _run(ctx, command, args.get("cwd"), timeout)
    status = _describe_exit(result)
    output = result.output.strip() or "(no output)"
    ok = result.exit_code == 0
    hint = ""
    if result.timed_out:
        hint = "\nIf this is a server or watch process, it never exits on its own; don't start long-running processes."
    return ToolResult(
        f"$ {command}\n{clip(output, FULL_OUTPUT_CHARS)}\n[{status}, {result.duration_ms} ms]{hint}",
        ok=ok,
        summary=f"{status} in {result.duration_ms / 1000:.1f}s",
        data={"command": command, "exitCode": result.exit_code, "durationMs": result.duration_ms, "timedOut": result.timed_out},
    )


# ---------------------------------------------------------------- tests


def default_test_command(profile: dict, settings: dict) -> str | None:
    if settings.get("test_command"):
        return str(settings["test_command"])
    for service in profile.get("services") or []:
        runner = (service.get("test_runner") or "").lower()
        root = service.get("root") or "."
        command = {
            "pytest": "python -m pytest -q",
            "unittest": "python -m unittest",
            "jest": "npx jest --ci",
            "vitest": "npx vitest run",
            "mocha": "npx mocha",
            "npm": "npm test --silent",
            "go": "go test ./...",
            "cargo": "cargo test",
        }.get(runner)
        if command is None and service.get("language") == "python":
            command = "python -m pytest -q"
        if command is None and service.get("language") == "javascript":
            command = "npm test --silent"
        if command:
            return command if root in (".", "") else f"cd {shlex.quote(root)} && {command}"
    return None


_PYTEST_SUMMARY = re.compile(r"^=+ (.+?) in [\d.]+s", re.MULTILINE)
_PYTEST_SHORT = re.compile(r"^(?:=+ )?(\d+ (?:passed|failed|errors?|skipped)(?:, \d+ \w+)*)(?: in [\d.]+s)?\s*=*\s*$", re.MULTILINE)
_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected)")
_PYTEST_FAILED = re.compile(r"^(?:FAILED|ERROR) (\S+)", re.MULTILINE)
_JEST_TESTS = re.compile(r"^Tests:\s+(.*)$", re.MULTILINE)
_JEST_FAILED = re.compile(r"^\s*●\s+(.+?)\s*$", re.MULTILINE)
_VITEST_TESTS = re.compile(r"^\s*Tests\s+(.*)$", re.MULTILINE)
_GO_FAIL = re.compile(r"^--- FAIL: (\S+)", re.MULTILINE)
_GO_PASS = re.compile(r"^--- PASS: (\S+)", re.MULTILINE)
_CARGO = re.compile(r"test result: \w+\. (\d+) passed; (\d+) failed; \d+ ignored")


def _add(counts: dict, key: str, number: int) -> None:
    counts[key] = (counts[key] or 0) + number


def parse_test_output(output: str, exit_code: int | None) -> dict:
    """Best-effort structured result. `passed`/`failed` are None when the runner wasn't recognised.

    One command may run several suites (`pytest ...; npx jest ...` in a repo with two services): the counts of
    every pytest and jest/vitest summary in the output are added up and their failing tests listed together,
    so a regression in any of them reaches the verification gate. `runner` is then e.g. "pytest+jest".
    """
    counts = {"passed": None, "failed": None, "errors": None, "skipped": None}
    failing: list[str] = []
    runners: list[str] = []

    summaries = [s for s in (_PYTEST_SUMMARY.findall(output) or _PYTEST_SHORT.findall(output)) if _COUNT.search(s)]
    if summaries:
        runners.append("pytest")
        for summary in summaries:
            for number, label in _COUNT.findall(summary):
                key = {"error": "errors", "errors": "errors"}.get(label, label)
                if key in counts:
                    _add(counts, key, int(number))
        failing += _PYTEST_FAILED.findall(output)
    js_lines = _JEST_TESTS.findall(output) or _VITEST_TESTS.findall(output)
    if js_lines:
        runners.append("jest" if _JEST_TESTS.search(output) else "vitest")
        for line in js_lines:
            for number, label in re.findall(r"(\d+) (passed|failed|skipped|todo)", line):
                if label in counts:
                    _add(counts, label, int(number))
        failing += [name for name in _JEST_FAILED.findall(output) if "›" in name or "." in name][:50]
    failing = list(dict.fromkeys(failing))  # jest repeats failures in its end-of-run summary
    runner = "+".join(runners) or "unknown"
    if runners:
        pass  # Go and Cargo below are only tried when no pytest/jest summary was found.
    elif _GO_FAIL.search(output) or _GO_PASS.search(output) or re.search(r"^(ok|FAIL)\s+\S+", output, re.MULTILINE):
        runner = "go"
        failing = _GO_FAIL.findall(output)
        counts["failed"] = len(failing)
        counts["passed"] = len(_GO_PASS.findall(output))
    elif _CARGO.search(output):
        runner = "cargo"
        passed = failed = 0
        for p, f in _CARGO.findall(output):
            passed, failed = passed + int(p), failed + int(f)
        counts["passed"], counts["failed"] = passed, failed

    for key in ("failed", "errors"):
        counts[key] = counts[key] or (0 if counts["passed"] is not None else None)
    if exit_code == 0:
        outcome = "passed"
    elif exit_code is None:
        outcome = "aborted"
    elif counts["passed"] is None and counts["failed"] is None:
        outcome = "error"  # didn't even get to run tests (missing deps, syntax error, ...)
    else:
        outcome = "failed"
    if runner == "pytest" and exit_code == 5:
        outcome = "no_tests"
    return {"runner": runner, "outcome": outcome, **counts, "failingTests": failing[:50]}


def command_with_target(base: str, target: str) -> str:
    """The test command plus a target, quoted so that the target can only ever be arguments."""
    try:
        words = shlex.split(target)
    except ValueError as exc:
        raise ToolError(f"target has unbalanced quotes: {exc}") from exc
    return f"{base} {shlex.join(words)}" if words else base


async def run_tests(ctx: ToolContext, args: dict) -> ToolResult:
    base = default_test_command(ctx.project_profile, ctx.project_settings)
    target = str(args.get("target") or "").strip()
    if args.get("command"):
        command = str(args["command"]).strip()
    elif base:
        command = command_with_target(base, target)
    else:
        raise ToolError(
            "No test command is known for this project. Pass `command` (for example 'python -m pytest -q'), "
            "and the user can save it in the project settings."
        )
    timeout = max(10, min(int(args.get("timeout_seconds") or DEFAULT_TEST_TIMEOUT), MAX_COMMAND_TIMEOUT))
    result = await _run(ctx, command, None, timeout)
    parsed = parse_test_output(result.output, result.exit_code)
    parsed.update({"command": command, "durationMs": result.duration_ms, "exitCode": result.exit_code})
    if parsed["passed"] is not None:
        summary = f"{parsed['passed']} passed, {parsed['failed'] or 0} failed" + (
            f", {parsed['errors']} errors" if parsed.get("errors") else ""
        )
    else:
        summary = f"tests {parsed['outcome']} ({_describe_exit(result)})"
    await ctx.emit("test.result", {"callId": ctx.call_id, **parsed})
    return ToolResult(
        f"$ {command}\n{clip(result.output.strip() or '(no output)', FULL_OUTPUT_CHARS)}\n[{_describe_exit(result)}; {summary}]",
        ok=parsed["outcome"] in ("passed",),
        summary=summary,
        data=parsed,
    )


TOOLS = [
    Tool(
        "run_command",
        "Run a shell command in the project's sandbox (bash, repo root as working directory unless cwd is given). "
        "Output is returned when it exits. Don't start servers or watch modes; they never finish.",
        schema({"command": {"type": "string"}, "cwd": {"type": "string", "description": "Folder relative to the repo root"},
                "timeout_seconds": {"type": "integer", "description": f"Default {DEFAULT_COMMAND_TIMEOUT}, max {MAX_COMMAND_TIMEOUT}"}},
               ["command"]),
        "exec", run_command,
    ),
    Tool(
        "run_tests",
        "Run the project's tests (the configured or detected test command) and get structured pass/fail results. "
        "Pass `target` to run a subset (a test file, or a pytest node id like tests/test_x.py::test_y), "
        "or `command` to use a different test command.",
        schema({"target": {"type": "string"}, "command": {"type": "string"}, "timeout_seconds": {"type": "integer"}}),
        "exec", run_tests,
    ),
]  # fmt: skip
