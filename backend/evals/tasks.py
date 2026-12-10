"""Eval tasks: a fixture repo, a request, and a hidden check that decides whether the task was solved.

Each task also carries a script for the scripted model: the steps a competent agent would take. With the script,
the run is deterministic, so CI can catch harness regressions (more tokens per task, more model calls, broken
flows) without calling a real model. With a real model, the script is ignored and the check alone decides.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).parent
TEST_FIXTURES = HERE.parent / "tests" / "fixtures"
EVAL_FIXTURES = HERE / "fixtures"

# A step is either the model's final text, or a list of tool calls (name, arguments) made in one turn.
Step = str | list[tuple[str, dict]]
Check = Callable[[Path], tuple[bool, str]]


def _run(cmd: list[str], cwd: Path, timeout: int = 180) -> tuple[bool, str]:
    try:
        out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    tail = (out.stdout + out.stderr).strip().splitlines()[-1:] or [""]
    return out.returncode == 0, tail[0][:300]


def pytest_passes(subdir: str = ".") -> Check:
    return lambda worktree: _run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], worktree / subdir)


def node_tests_pass(worktree: Path) -> tuple[bool, str]:
    return _run(["node", "--test"], worktree)


def tempconv_fixed(worktree: Path) -> tuple[bool, str]:
    probe = (
        "import sys; sys.path.insert(0, sys.argv[1]); from tempconv.convert import fahrenheit_to_celsius as f, "
        "celsius_to_fahrenheit as c; assert f(212) == 100 and f(32) == 0 and round(f(c(37.5)), 6) == 37.5; print('ok')"
    )
    return _run([sys.executable, "-c", probe, str(worktree)], worktree)


@dataclass
class Task:
    name: str
    fixture: Path
    prompt: str
    check: Check
    expected_files: set[str]
    script: list[Step]
    scripted_window: int | None = None  # force a small window for the scripted model (to exercise compaction)
    tags: list[str] = field(default_factory=list)


COUPON_FIX = [
    ("edit_file", {
        "path": "shop/orders.py",
        "old_text": "        total = apply_discount(total, coupon_percent)\n"
                    "        total = apply_discount(total, coupon_percent)  # BUG: discount applied twice",
        "new_text": "        total = apply_discount(total, coupon_percent)",
    }),
]  # fmt: skip

TASKS: list[Task] = [
    Task(
        "py_coupon",
        TEST_FIXTURES / "py_shop",
        "Customers say coupon discounts come out too big: a 10% coupon on a 100 order gives 81. Find and fix the bug.",
        pytest_passes(),
        {"shop/orders.py"},
        [
            [("find_relevant_files", {"query": "coupon discount order total"})],
            [("read_file", {"path": "shop/orders.py"})],
            COUPON_FIX,
            [("run_tests", {})],
            "The coupon discount was applied twice in order_total (shop/orders.py). It is applied once now; tests pass.",
        ],
        tags=["python", "bugfix"],
    ),
    Task(
        "node_cart",
        TEST_FIXTURES / "node_cart",
        "The coupon discount is also being applied to shipping. It should only discount the items. Fix it.",
        node_tests_pass,
        {"src/cart.js"},
        [
            [("read_file", {"path": "src/cart.js"})],
            [("edit_file", {
                "path": "src/cart.js",
                "old_text": "  const gross = itemsTotal(items) + shipping;\n"
                            "  const discounted = gross * (1 - couponPercent / 100); // BUG: should not discount shipping\n"
                            "  return Math.round(discounted * 100) / 100;",
                "new_text": "  const discounted = itemsTotal(items) * (1 - couponPercent / 100);\n"
                            "  return Math.round((discounted + shipping) * 100) / 100;",
            })],
            [("run_command", {"command": "node --test"})],
            "cartTotal now discounts only the items and adds shipping afterwards; node tests pass.",
        ],  # fmt: skip
        tags=["node", "bugfix"],
    ),
    Task(
        "monorepo_tax",
        EVAL_FIXTURES / "monorepo",
        "Tax amounts in the pricing package look ten times too high. Fix it without touching the reports package.",
        lambda worktree: _all(pytest_passes("packages/pricing")(worktree), pytest_passes("packages/reports")(worktree)),
        {"packages/pricing/pricing/tax.py"},
        [
            [("explore", {"task": "Where is tax computed in the pricing package, and how are rates expressed?"})],
            [("read_file", {"path": "packages/pricing/pricing/tax.py"})],
            [("edit_file", {"path": "packages/pricing/pricing/tax.py", "old_text": "amount * rate / 10,", "new_text": "amount * rate / 100,"})],
            [("run_command", {"command": "cd packages/pricing && python -m pytest -q -p no:cacheprovider"})],
            "Rates are percentages but tax_for divided by 10; it divides by 100 now. Pricing tests pass.",
        ],
        tags=["python", "monorepo", "subagent"],
    ),
    Task(
        "no_tests_tempconv",
        EVAL_FIXTURES / "no_tests",
        "fahrenheit_to_celsius gives wrong answers (212F should be 100C). Fix it and add a test.",
        tempconv_fixed,
        {"tempconv/convert.py"},
        [
            [("read_file", {"path": "tempconv/convert.py"})],
            [("edit_file", {"path": "tempconv/convert.py", "old_text": "return fahrenheit - 32 * 5 / 9", "new_text": "return (fahrenheit - 32) * 5 / 9"})],
            [("write_file", {"path": "tests/test_convert.py", "content":
                "from tempconv.convert import celsius_to_fahrenheit, fahrenheit_to_celsius\n\n\n"
                "def test_round_trip():\n    assert fahrenheit_to_celsius(212) == 100\n"
                "    assert fahrenheit_to_celsius(celsius_to_fahrenheit(20)) == 20\n"})],
            [("run_command", {"command": "python -m pytest -q -p no:cacheprovider"})],
            "Operator precedence bug: 32 * 5 / 9 was computed first. Fixed with parentheses and added tests/test_convert.py.",
        ],  # fmt: skip
        tags=["python", "no-tests"],
    ),
    Task(
        "long_session",
        TEST_FIXTURES / "py_shop",
        "Survey how the shop computes totals and payments (look at plenty of output), then fix the coupon bug.",
        pytest_passes(),
        {"shop/orders.py"},
        [
            *[[("run_command", {"command": f"python -c \"print(('survey {i} ' * 40 + chr(10)) * 30)\""})] for i in range(8)],
            [("read_file", {"path": "shop/orders.py"})],
            COUPON_FIX,
            [("run_tests", {})],
            "Fixed the double coupon discount in shop/orders.py after surveying the code; tests pass.",
        ],
        scripted_window=12_000,
        tags=["python", "compaction"],
    ),
]

TASKS_BY_NAME = {task.name: task for task in TASKS}


def _all(*results: tuple[bool, str]) -> tuple[bool, str]:
    return all(ok for ok, _ in results), " | ".join(detail for _, detail in results)
