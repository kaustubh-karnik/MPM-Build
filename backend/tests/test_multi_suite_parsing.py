"""Test output from one command that runs several suites (a Python and a Node service in one repo)."""

from __future__ import annotations

from app.agent import verify
from app.agent.tools.shell import parse_test_output

PYTEST = """\
..F.
FAILED tests/test_payments.py::test_tax - assert 0 == 8
1 failed, 3 passed in 0.41s
"""

JEST_PASS = """\
PASS tests/users.test.js
Test Suites: 1 passed, 1 total
Tests:       4 passed, 4 total
"""

JEST_FAIL = """\
FAIL tests/users.test.js
  ● Users API › rejects invalid emails

    expect(received).toBe(expected)

Test Suites: 1 failed, 1 total
Tests:       1 failed, 3 passed, 4 total
"""


def test_counts_and_failures_from_pytest_and_jest_are_combined():
    result = parse_test_output(PYTEST + JEST_FAIL, 1)
    assert result["runner"] == "pytest+jest"
    assert result["outcome"] == "failed"
    assert result["passed"] == 6 and result["failed"] == 2
    assert result["failingTests"] == ["tests/test_payments.py::test_tax", "Users API › rejects invalid emails"]


def test_failures_jest_repeats_in_its_summary_are_listed_once():
    summary = "\nSummary of all failing tests\n  ● Users API › rejects invalid emails\n"
    result = parse_test_output(PYTEST + JEST_FAIL + summary, 1)
    assert result["failingTests"].count("Users API › rejects invalid emails") == 1


def test_two_pytest_runs_are_added_up():
    result = parse_test_output(PYTEST + "\n.....\n5 passed in 0.2s\n", 1)
    assert result["runner"] == "pytest" and result["passed"] == 8 and result["failed"] == 1


def test_single_runner_output_is_unchanged():
    assert parse_test_output(JEST_PASS, 0) | {} == {
        "runner": "jest", "outcome": "passed", "passed": 4, "failed": 0, "errors": 0, "skipped": None, "failingTests": [],
    }  # fmt: skip
    assert parse_test_output("--- FAIL: TestX (0.00s)\nFAIL\tpkg\n", 1)["runner"] == "go"


def test_gate_sees_a_node_regression_when_python_is_unchanged():
    before = parse_test_output(PYTEST + JEST_PASS, 1)
    after = parse_test_output(PYTEST + JEST_FAIL, 1)
    gate = verify.evaluate(before, after, changed=1, command="both suites")
    assert gate["verdict"] == "failed" and gate["newFailures"] == ["Users API › rejects invalid emails"]


def test_gate_passes_when_a_node_failure_is_fixed():
    before = parse_test_output(JEST_FAIL, 1)
    after = parse_test_output(JEST_PASS, 0)
    gate = verify.evaluate(before, after, changed=1, command="npx jest")
    assert gate["verdict"] == "passed" and gate["fixed"] == ["Users API › rejects invalid emails"]


def test_gate_does_not_count_tests_that_stopped_running_as_fixed():
    # Before: 30 Node tests, 6 failing. After: a dependency upgrade makes 3 of 4 test files crash on load,
    # so only 8 tests run and most of the failing ones simply vanish from the output.
    baseline = {"outcome": "failed", "passed": 24, "failed": 6, "errors": 0,
                "failingTests": ["search › by name", "search › 400 without q", "users › 404", "fmt › null", "fmt › undefined", "auth › plus"]}
    after = {"outcome": "failed", "passed": 2, "failed": 6, "errors": 0,
             "failingTests": ["fmt › null", "fmt › undefined"]}
    gate = verify.evaluate(baseline, after, changed=1, command="npx jest --ci")
    assert gate["verdict"] == "failed"
    assert gate["retry"] is True
    assert gate["fixed"] == []
    assert "no longer run" in gate["reason"]


def test_gate_still_passes_when_the_agent_adds_tests():
    baseline = {"outcome": "failed", "passed": 3, "failed": 1, "failingTests": ["a"]}
    after = {"outcome": "passed", "passed": 6, "failed": 0, "failingTests": []}
    assert verify.evaluate(baseline, after, changed=2, command="pytest")["verdict"] == "passed"
