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

A pass in the agent's own sandbox is then confirmed in a clean one (see cleanroom.py), and the changed tests run
against the original code: a test that fails there and passes with the change proves what the change does. Without
such a test the verdict stays "passed", but the task says that nothing proves the fix.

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


# ---------------------------------------------------------------- confirming a pass

_MANIFESTS = re.compile(
    r"(^|/)(requirements[^/]*\.(txt|in)|pyproject\.toml|setup\.(py|cfg)|Pipfile(\.lock)?|poetry\.lock|uv\.lock|environment\.ya?ml"
    r"|package(-lock)?\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|\.npmrc|go\.(mod|sum)|Cargo\.(toml|lock)"
    r"|pom\.xml|[^/]*\.gradle(\.kts)?|Gemfile(\.lock)?|composer\.(json|lock)|Makefile)$"
)
_DOCS = re.compile(r"(\.(md|mdx|rst|txt|adoc)|(^|/)(LICENSE|NOTICE|CODEOWNERS))$", re.IGNORECASE)
# The test needs code that only exists with the change. That is expected of a new feature, and says little about a bug.
_NEEDS_NEW_CODE = re.compile(
    r"^(?:FAILED|ERROR) (\S+) - (?:ImportError|ModuleNotFoundError|AttributeError: (?:partially initialized )?module)", re.MULTILINE
)


def touches_manifest(paths: list[str]) -> bool:
    return any(_MANIFESTS.search(p) for p in paths)


def ran(run: dict | None) -> bool:
    return (run or {}).get("outcome") in ("passed", "failed")


def clean_check_skipped(setting: bool | None, baseline: dict | None, *, can_set_up: bool) -> str | None:
    """Why the clean check makes no sense for this project, or None to run it."""
    if setting is False:
        return "Turned off in the project settings."
    if setting is True:
        return None
    # The baseline ran in a sandbox that was just as new, so if the tests worked there they work in a clean one.
    if not can_set_up and not ran(baseline):
        return "The tests didn't run in a new sandbox, and the project has no setup command that would prepare one."
    return None


def evaluate_clean(baseline: dict | None, clean: dict, *, changed: int, command: str) -> dict:
    """The gate again, for the clean run of a change that already passed in the agent's sandbox."""
    gate = evaluate(baseline, clean, changed=changed, command=command)
    if gate["verdict"] == "passed" or clean.get("outcome") == "aborted":
        return gate
    return {
        **gate, "verdict": "failed", "retry": True,
        "reason": "The tests pass in your sandbox but not in a clean one. Likely causes: a dependency you installed by hand but "
                  "didn't declare, a needed file that git ignores, or data an earlier run left in a database. "
                  f"In the clean sandbox: {gate['reason']}",
    }  # fmt: skip


def split_changes(files: list[Any]) -> tuple[list[Any], list[Any]]:
    """(changed tests that still exist, everything else)"""
    tests = [f for f in files if _is_test_path(f.path) and f.status != "deleted"]
    return tests, [f for f in files if f not in tests]


def proof_without_running(gate: dict, files: list[Any]) -> dict | None:
    """The cases where running the tests against the original code can't add anything."""
    if gate.get("fixed"):
        names = ", ".join(gate["fixed"][:5])
        return {"level": "proven", "tests": gate["fixed"][:20], "reason": f"Fix proven by a test: {names} failed before the change and passes now."}
    tests, other = split_changes(files)
    if all(_DOCS.search(f.path) for f in other):
        return {"level": "not_applicable", "tests": [], "reason": "The change contains no code besides tests, so there is no fix to prove."}
    if not tests:
        return {"level": "unproven", "tests": [],
                "reason": "Nothing that worked before is broken, but the fix isn't proven: no test was added or changed, and none failed before."}  # fmt: skip
    return None


def _belongs_to(test: str, paths: list[str]) -> bool:
    """Whether a failing test is in one of the changed files. Runners that don't print paths get the benefit of the doubt."""
    path = test.split("::", 1)[0]
    if not path.endswith(".py"):
        return True
    return any(p == path or p.endswith(f"/{path}") or path.endswith(f"/{p}") for p in paths)  # monorepo: `cd api && pytest`


def evaluate_proof(baseline: dict | None, fixed: dict, original: dict, output: str, test_paths: list[str]) -> dict:
    """`original` is the run of the changed tests against the original code; `fixed` the one with the change."""
    if original.get("outcome") == "aborted":
        return {"level": "unknown", "tests": [], "reason": "Whether a test proves the fix is unknown: the run against the original code didn't finish."}
    known = set((baseline or {}).get("failingTests") or []) | set(fixed.get("failingTests") or [])
    new = [t for t in original.get("failingTests") or [] if t not in known and _belongs_to(t, test_paths)]
    need_new_code = set(_NEEDS_NEW_CODE.findall(output)) | {t for t in new if t.endswith(".py")}  # the whole file didn't load
    strong = [t for t in new if t not in need_new_code]
    if strong:
        return {"level": "proven", "tests": strong[:20],
                "reason": f"Fix proven by a test: {', '.join(strong[:5])} fails on the original code and passes with the change."}  # fmt: skip
    failed = _count(original, "failed") or 0
    if not original.get("failingTests") and failed > max(_count(fixed, "failed") or 0, _count(baseline or {}, "failed") or 0):
        return {"level": "proven", "tests": [], "reason": "Fix proven by a test: the changed tests fail on the original code and pass with the change."}
    total, fixed_total = _total(original), _total(fixed)
    if new or original.get("outcome") == "error" or (total is not None and fixed_total is not None and total < fixed_total):
        return {"level": "weak", "tests": new[:20],
                "reason": "Weak proof: the new tests can't load on the original code because they use code the change adds. "
                          "That doesn't show that they would catch the bug."}  # fmt: skip
    return {"level": "unproven", "tests": [],
            "reason": "Nothing that worked before is broken, but the fix isn't proven: the changed tests also pass on the original code."}  # fmt: skip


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
