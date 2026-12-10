"""The eval harness itself: task definitions stay valid and the baseline comparison catches regressions.
(The evals run end to end in CI with `python -m evals.run --check`.)"""

import json

from app.agent import context as ctx_mod
from app.agent.tools import TOOLS_BY_NAME
from evals.run import DEFAULT_BASELINE, compare
from evals.tasks import TASKS


def test_tasks_are_well_formed():
    baseline = json.loads(DEFAULT_BASELINE.read_text(encoding="utf-8"))
    for task in TASKS:
        assert task.fixture.is_dir(), task.name
        assert task.name in baseline, f"{task.name} has no baseline: run python -m evals.run --update-baseline"
        assert isinstance(task.script[-1], str), f"{task.name}: a script ends with the final answer"
        for step in task.script[:-1]:
            for name, _args in step:
                assert name in TOOLS_BY_NAME, f"{task.name}: unknown tool {name}"
        for path in task.expected_files:
            assert (task.fixture / path).is_file(), f"{task.name}: {path} is not in the fixture"


def test_compare_flags_regressions_only():
    base = {"t": {"successRate": 1.0, "modelCalls": 5, "promptTokensEst": 10_000}}
    assert compare({"t": {"successRate": 1.0, "modelCalls": 5, "promptTokensEst": 10_900}}, base) == []
    assert compare({"t": {"successRate": 1.0, "modelCalls": 4, "promptTokensEst": 6_000}}, base) == []
    problems = compare({"t": {"successRate": 0.5, "modelCalls": 6, "promptTokensEst": 11_500}}, base)
    assert len(problems) == 3
    assert compare({}, base) == [], "tasks not run this time are skipped"


def test_result_cap_scales_with_the_window():
    assert ctx_mod.result_chars_for(None) == ctx_mod.MODEL_RESULT_CHARS
    assert ctx_mod.result_chars_for(5_000) == ctx_mod.MIN_RESULT_CHARS
    assert ctx_mod.result_chars_for(12_000) == int(12_000 * ctx_mod.CHARS_PER_TOKEN * ctx_mod.RESULT_FRACTION)
    assert ctx_mod.result_chars_for(200_000) == ctx_mod.MODEL_RESULT_CHARS
