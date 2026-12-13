"""The verification gate for tasks: a deterministic check, outside the model, of whether a task is done.

Before the agent changes anything, the project's tests run once on the untouched worktree (the baseline, cached per
base commit). When the agent says it's finished, they run again and the two runs are compared:

- passed:     everything passes now, or some tests that failed before pass now and nothing that passed before fails.
- failed:     a test that passed before fails now, the test run broke, fewer tests run than before (a test file
              stopped loading), or nothing that was failing got fixed.
              The agent gets the evidence and another try (at most MAX_RECOVERY_ROUNDS).
- infra:      the tests can't run here at all (they didn't run before the change either): stop and say why,
              instead of burning tokens.
- unverified: the project has no test command; a person has to judge.
- no_changes: the agent finished without changing anything.

Also flags changes that weaken tests (assertions removed, test files deleted) for review; that never passes silently.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.core.settings import get_mpm_settings

MAX_RECOVERY_ROUNDS = 2
TEST_TIMEOUT_SECONDS = 1800
OUTPUT_TAIL_CHARS = 4000
_ASSERT_RE = re.compile(r"\b(assert|expect\(|assertEqual|assertTrue|assertRaises|should\.|t\.Error|require\.)")


def _is_test_path(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    lowered = f"/{path.lower()}"
    return (
        "/tests/" in lowered or "/test/" in lowered or "/__tests__/" in lowered or name.startswith("test_")
        or name.endswith(("_test.py", "_test.go", ".test.js", ".test.ts", ".test.tsx", ".spec.js", ".spec.ts", ".spec.tsx"))
    )  # fmt: skip


# ---------------------------------------------------------------- baseline cache


def _baseline_path(project_id: str, commit: str, command: str, environment: str) -> Path:
    import hashlib

    # The environment is part of the key: after a fix to the image or the setup command, the old result is no longer true.
    key = hashlib.sha1(f"{command}|{environment}".encode()).hexdigest()[:10]
    return get_mpm_settings().data_dir / "baselines" / project_id / f"{commit}-{key}.json"


def cached_baseline(project_id: str, commit: str, command: str, environment: str = "") -> dict | None:
    path = _baseline_path(project_id, commit, command, environment)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_baseline(project_id: str, commit: str, command: str, run: dict, environment: str = "") -> None:
    if run.get("outcome") == "aborted":  # a cancelled or timed-out run says nothing about the code
        return
    path = _baseline_path(project_id, commit, command, environment)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run), encoding="utf-8")


# ---------------------------------------------------------------- the gate


def weakened_tests(diff_files: list[Any]) -> list[str]:
    """Test files that were deleted or lost assertions: shown as a review warning on the task."""
    def get(obj: Any, key: str, default: Any = None) -> Any:
        return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)

    notes = []
    for f in diff_files:
        path = get(f, "path")
        if not path or not _is_test_path(path):
            continue
        if get(f, "status") == "deleted":
            notes.append(f"{path} was deleted")
            continue
        removed = added = 0
        for hunk in get(f, "hunks") or []:
            lines = get(hunk, "lines") or []
            for line in lines:
                if line.startswith("-") and _ASSERT_RE.search(line):
                    removed += 1
                elif line.startswith("+") and _ASSERT_RE.search(line):
                    added += 1
        if removed > added:
            notes.append(f"{path} lost {removed - added} assertion(s)")
    return notes


def _count(run: dict, key: str) -> int | None:
    value = run.get(key)
    return int(value) if isinstance(value, int) else None


def _total(run: dict) -> int | None:
    """Tests that ran (passed + failed + errors), or None when the runner didn't report counts."""
    passed, failed = _count(run, "passed"), _count(run, "failed")
    if passed is None and failed is None:
        return None
    return (passed or 0) + (failed or 0) + (_count(run, "errors") or 0)


def evaluate(baseline: dict | None, after: dict | None, *, changed: int, command: str | None) -> dict:
    """Compare the test runs before and after the change. Returns {verdict, reason, fixed, newFailures, retry}."""
    if changed == 0:
        return {"verdict": "no_changes", "reason": "The agent finished without changing any files.", "retry": False}
    if not command or after is None:
        return {"verdict": "unverified", "reason": "No test command is set for this project, so the change wasn't verified.", "retry": False}
    baseline = baseline or {}
    before_failing = set(baseline.get("failingTests") or [])
    after_failing = set(after.get("failingTests") or [])
    fixed = sorted(before_failing - after_failing)
    new_failures = sorted(after_failing - before_failing)
    result = {"fixed": fixed, "newFailures": new_failures}

    after_outcome, before_outcome = after.get("outcome"), baseline.get("outcome")
    if after_outcome == "aborted":
        return {**result, "verdict": "infra", "reason": "The test run was cancelled or timed out.", "retry": False}
    if after_outcome in ("error", "no_tests"):
        if before_outcome in ("error", "no_tests"):
            return {**result, "verdict": "infra", "retry": False,
                    "reason": f"`{command}` doesn't run in this environment (it didn't before the change either). "
                              "Fix the project's setup or test command."}  # fmt: skip
        return {**result, "verdict": "failed", "retry": True, "reason": "The tests no longer run: the change broke the test run itself."}
    # Tests that stop running are not fixed: a test file that crashes on import (a broken dependency, a syntax error)
    # drops its tests from the count, and a failing test that disappears would otherwise read as a fix.
    before_total, after_total = _total(baseline), _total(after)
    if before_total is not None and after_total is not None and after_total < before_total:
        missing = before_total - after_total
        return {**result, "fixed": [], "verdict": "failed", "retry": True,
                "reason": f"{missing} test(s) that ran before the change no longer run ({before_total} before, {after_total} now): "
                          "a test file probably fails to load. Tests that stop running don't count as fixed."}  # fmt: skip
    if after_outcome == "passed":
        reason = "All tests pass." + (f" Fixed: {len(fixed)} test(s) that failed before." if fixed else "")
        return {**result, "verdict": "passed", "reason": reason, "retry": False}

    # Some tests fail after the change.
    after_failed, before_failed = _count(after, "failed") or 0, _count(baseline, "failed") or 0
    if new_failures or (not after_failing and after_failed > before_failed):
        names = ", ".join(new_failures[:10]) if new_failures else f"{after_failed - before_failed} more failing"
        return {**result, "verdict": "failed", "retry": True, "reason": f"Tests that passed before now fail: {names}."}
    if before_outcome == "failed" and (fixed or after_failed < before_failed):
        still = sorted(after_failing) or [f"{after_failed} test(s)"]
        return {**result, "verdict": "passed", "retry": False,
                "reason": f"Fixed {len(fixed) or before_failed - after_failed} failing test(s) and broke none; "
                          f"still failing, as before the change: {', '.join(still[:10])}."}  # fmt: skip
    return {**result, "verdict": "failed", "retry": True,
            "reason": "The tests that were failing before the change still fail: " + (", ".join(sorted(after_failing)[:10]) or f"{after_failed} test(s)") + "."}  # fmt: skip


def recovery_message(gate: dict, after: dict, output: str, round_number: int) -> str:
    tail = output[-OUTPUT_TAIL_CHARS:]
    failing = after.get("failingTests") or []
    return (
        f"<verification-failed round=\"{round_number}\">\n"
        f"An automatic check ran `{after.get('command')}` after your change: {gate['reason']}\n"
        + (f"Failing: {', '.join(failing[:20])}\n" if failing else "")
        + f"End of the output:\n{tail}\n</verification-failed>\n"
        "Find the cause and fix it, then run the tests. Don't skip, delete or weaken tests to get a pass. "
        "If the remaining failures are unrelated to this task, say so explicitly in your final answer."
    )
