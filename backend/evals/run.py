"""Run the eval tasks through the real agent loop and report success, model calls, tokens and cost.

    python -m evals.run                                   # scripted model, every task, once (what CI runs)
    python -m evals.run --check                           # ... and fail if worse than evals/baseline.json
    python -m evals.run --update-baseline                 # ... and record the result as the new baseline
    python -m evals.run --model openai:gpt-5.5 --api-key-env OPENAI_API_KEY --runs 3
    python -m evals.run --model openai-compatible:qwen3-coder --base-url http://localhost:11434/v1 --tasks py_coupon

Everything runs in a throwaway data dir and database, with the local sandbox unless --sandbox docker. A real model
is called through the same gateway as the app; its API key is read from the environment variable you name and
only stored in the throwaway database.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from statistics import mean

HERE = Path(__file__).parent
BACKEND = HERE.parent
DEFAULT_BASELINE = HERE / "baseline.json"
SESSION_TIMEOUT_SECONDS = 900
# Scripted runs are deterministic, so any growth is a real harness change; allow a little for platform noise.
TOKEN_TOLERANCE = 0.10
SUMMARY_REPLY = (
    "## Goal and user constraints\nFix the bug the user reported.\n## Decisions\nNone yet.\n"
    "## Files\nshop/orders.py read.\n## Commands and results\nSurvey commands printed text.\n"
    "## Open errors\nNone.\n## Next steps\nFix the bug and run the tests."
)


# ---------------------------------------------------------------- environment


def _prepare_env(root: Path, sandbox: str) -> None:
    os.environ.update({
        "MPM_DATA_DIR": str(root / "data"),
        "MPM_DATABASE_URL": f"sqlite:///{(root / 'eval.db').as_posix()}",
        "MPM_AUTO_MIGRATE": "true",
        "MPM_SANDBOX_DRIVER": sandbox,
        "MPM_MEMORY_REFLECTION": "false",
        "MPM_TASK_REVIEW": "false",
        # The developer's .env must not close setup or refuse the local driver.
        **dict.fromkeys(("MPM_SETUP_TOKEN", "MPM_PUBLIC_URL", "MPM_DOMAIN", "MPM_WEB_BIND", "MPM_API_BIND"), ""),
    })  # fmt: skip
    for name in ("MPM_REDIS_URL", "MPM_MASTER_KEY"):
        os.environ.pop(name, None)
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))


def _repo_from(fixture: Path, destination: Path) -> Path:
    shutil.copytree(fixture, destination, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "node_modules"))
    git = ["git", "-c", "user.name=eval", "-c", "user.email=eval@localhost", "-c", "core.autocrlf=false"]
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=destination, check=True)
    subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=destination, check=True)
    subprocess.run([*git, "add", "-A"], cwd=destination, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "fixture"], cwd=destination, check=True)
    return destination


# ---------------------------------------------------------------- scripted model


class ScriptedModel:
    """Answers the agent from a task's script; summaries and explorer calls get fixed replies."""

    def __init__(self) -> None:
        from tests.llm_fakes import FakeProvider

        self.provider = FakeProvider()
        self.steps: list = []
        self.provider.on("POST", "/chat/completions", self._handle)

    def load(self, steps: list) -> None:
        self.steps = list(steps)

    def _handle(self, _request, body: dict):
        import httpx

        from tests.llm_fakes import openai_reply

        if not body.get("stream"):
            first = body["messages"][0]
            explorer = first["role"] == "system" and str(first["content"]).startswith("You are a read-only code explorer")
            if explorer:
                return httpx.Response(200, json=openai_reply("tax_for in packages/pricing/pricing/tax.py:6-8 divides by 10; RATES holds percentages."))
            return httpx.Response(200, json=openai_reply(SUMMARY_REPLY))
        step = self.steps.pop(0) if self.steps else "Done."
        return httpx.Response(200, content=_stream(step), headers={"content-type": "text/event-stream"})

    def install(self) -> None:
        import app.llm.gateway
        import app.llm.net
        from app.llm.adapters.base import set_transport_override

        set_transport_override(self.provider.transport())
        app.llm.net.socket.getaddrinfo = lambda host, port, *a, **k: [(socket.AF_INET, 0, 0, "", ("203.0.113.10", 0))]
        app.llm.gateway._backoff = lambda attempt: 0


def _stream(step) -> bytes:
    from tests.llm_fakes import sse

    events: list = []
    calls = [] if isinstance(step, str) else step
    if isinstance(step, str):
        events.append((None, {"choices": [{"index": 0, "delta": {"content": step}}]}))
    for index, (name, args) in enumerate(calls):
        call = {"index": index, "id": f"call_{name}_{time.monotonic_ns()}", "function": {"name": name, "arguments": json.dumps(args)}}
        events.append((None, {"choices": [{"index": 0, "delta": {"tool_calls": [call]}}]}))
    events.append((None, {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if calls else "stop"}]}))
    events.append((None, {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 4}}))
    events.append((None, "[DONE]"))
    return sse(events)


# ---------------------------------------------------------------- running


def _configure_models(client, args) -> tuple[str, str | None]:
    """Returns (normal model id, small-window model id for scripted compaction tasks)."""
    client.post("/api/auth/setup", json={"email": "eval@example.com", "password": "eval-password-123", "displayName": "Eval"}).raise_for_status()
    if args.model == "scripted":
        preset, model_id, key, base_url = "openai", "scripted", "sk-eval-0000000000", None
    else:
        preset, _, model_id = args.model.partition(":")
        if not model_id:
            raise SystemExit("--model must be 'scripted' or '<preset>:<model id>', e.g. openai:gpt-5.5")
        key = os.environ.get(args.api_key_env) if args.api_key_env else None
        if args.api_key_env and not key:
            raise SystemExit(f"Environment variable {args.api_key_env} is not set.")
        base_url = args.base_url
    payload = {"preset": preset, "apiKey": key, **({"baseUrl": base_url} if base_url else {})}
    response = client.post("/api/llm/providers", json=payload)
    response.raise_for_status()
    provider = response.json()

    def add(context_window: int | None, suffix: str = "") -> str:
        body = {"modelId": model_id + suffix, **({"contextWindow": context_window} if context_window else {})}
        created = client.post(f"/api/llm/providers/{provider['id']}/models", json=body)
        created.raise_for_status()
        return created.json()["id"]

    main = add(args.context_window)
    client.put("/api/llm/roles/main", json={"modelIds": [main]}).raise_for_status()
    small = add(12_000, "-small-window") if args.model == "scripted" else None
    return main, small


def _wait(client, session_id: str) -> dict:
    deadline = time.time() + SESSION_TIMEOUT_SECONDS
    while time.time() < deadline:
        session = client.get(f"/api/sessions/{session_id}").json()
        if session["status"] not in ("queued", "running"):
            return session
        time.sleep(0.2)
    client.post(f"/api/sessions/{session_id}/cancel")
    return client.get(f"/api/sessions/{session_id}").json()


def run_task(client, task, run_index: int, work: Path, model_ids: tuple[str, str | None], scripted: ScriptedModel | None, mode: str) -> dict:
    repo = _repo_from(task.fixture, work / f"{task.name}-{run_index}")
    project = client.post("/api/projects", json={"source": "local", "path": str(repo)})
    project.raise_for_status()
    project_id = project.json()["id"]
    model_ref = model_ids[1] if scripted and task.scripted_window and model_ids[1] else None
    if scripted:
        scripted.load(task.script)
    started = time.monotonic()
    created = client.post(f"/api/projects/{project_id}/sessions", json={"message": task.prompt, "mode": mode, "modelRef": model_ref})
    created.raise_for_status()
    session = _wait(client, created.json()["id"])
    seconds = time.monotonic() - started
    events = client.get(f"/api/sessions/{session['id']}/events", params={"follow": "false"}).json()
    diff = client.get(f"/api/sessions/{session['id']}/diff").json()
    changed = {f["path"] for f in diff.get("files", [])}
    usage = [e["data"] for e in events if e["type"] == "usage"]
    check_ok, check_detail = task.check(_worktree_path(session["id"]))
    result = {
        "task": task.name,
        "run": run_index,
        "status": session["status"],
        "solved": bool(check_ok and task.expected_files <= changed),
        "check": check_detail,
        "changedFiles": sorted(changed),
        "modelCalls": sum(1 for e in events if e["type"] == "assistant.message"),
        "toolCalls": sum(1 for e in events if e["type"] == "tool.result"),
        "subagentToolCalls": sum(1 for e in events if e["type"] == "subagent.tool.result"),
        "promptTokensEst": sum(int(u.get("contextTokens") or 0) for u in usage),
        "maxContextTokens": max((int(u.get("contextTokens") or 0) for u in usage), default=0),
        "inputTokens": session["inputTokens"],
        "outputTokens": session["outputTokens"],
        "cacheReadTokens": session.get("cacheReadTokens", 0),
        "costUsd": round(session["costUsd"], 6),
        "compactions": [e["data"].get("tier") for e in events if e["type"] == "compaction"],
        "seconds": round(seconds, 1),
    }
    return result


def _worktree_path(session_id: str) -> Path:
    from app.core.settings import get_mpm_settings

    return get_mpm_settings().resolved_workspaces_dir / "worktrees" / session_id


def summarize(results: list[dict]) -> dict[str, dict]:
    by_task: dict[str, list[dict]] = {}
    for result in results:
        by_task.setdefault(result["task"], []).append(result)
    summary = {}
    for name, runs in by_task.items():
        summary[name] = {
            "runs": len(runs),
            "successRate": round(sum(r["solved"] for r in runs) / len(runs), 3),
            "modelCalls": round(mean(r["modelCalls"] for r in runs), 1),
            "toolCalls": round(mean(r["toolCalls"] for r in runs), 1),
            "promptTokensEst": round(mean(r["promptTokensEst"] for r in runs)),
            "maxContextTokens": max(r["maxContextTokens"] for r in runs),
            "inputTokens": round(mean(r["inputTokens"] for r in runs)),
            "outputTokens": round(mean(r["outputTokens"] for r in runs)),
            "cacheReadTokens": round(mean(r["cacheReadTokens"] for r in runs)),
            "costUsd": round(mean(r["costUsd"] for r in runs), 6),
            "compactions": round(mean(len(r["compactions"]) for r in runs), 1),
            "seconds": round(mean(r["seconds"] for r in runs), 1),
        }
    return summary


def markdown(summary: dict[str, dict], model: str) -> str:
    cols = ["successRate", "modelCalls", "toolCalls", "promptTokensEst", "maxContextTokens", "inputTokens", "cacheReadTokens", "costUsd", "compactions", "seconds"]
    lines = [f"Model: {model}", "", "| task | runs | " + " | ".join(cols) + " |", "|---|---|" + "---|" * len(cols)]
    for name, row in summary.items():
        lines.append(f"| {name} | {row['runs']} | " + " | ".join(str(row[c]) for c in cols) + " |")
    return "\n".join(lines)


def compare(summary: dict[str, dict], baseline: dict[str, dict], tolerance: float = TOKEN_TOLERANCE) -> list[str]:
    """Regressions against the baseline: lower success, more model calls, or more prompt tokens than allowed."""
    problems = []
    for name, base in baseline.items():
        now = summary.get(name)
        if now is None:
            continue
        if now["successRate"] < base["successRate"]:
            problems.append(f"{name}: success rate {now['successRate']} < baseline {base['successRate']}")
        if now["modelCalls"] > base["modelCalls"]:
            problems.append(f"{name}: {now['modelCalls']} model calls > baseline {base['modelCalls']}")
        limit = base["promptTokensEst"] * (1 + tolerance)
        if now["promptTokensEst"] > limit:
            problems.append(f"{name}: ~{now['promptTokensEst']} prompt tokens > baseline {base['promptTokensEst']} (+{tolerance:.0%} allowed)")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", default="scripted", help="'scripted' or '<preset>:<model id>'")
    parser.add_argument("--api-key-env", help="environment variable holding the provider API key")
    parser.add_argument("--base-url", help="provider base URL (OpenAI-compatible servers, local models)")
    parser.add_argument("--context-window", type=int, help="override the model's context window")
    parser.add_argument("--tasks", help="comma-separated task names (default: all)")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--mode", default="full_auto", choices=["auto", "full_auto"])
    parser.add_argument("--sandbox", default="local", choices=["local", "docker"])
    parser.add_argument("--out", type=Path, help="write results JSON here (default: evals/results/<time>.json)")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--check", action="store_true", help="exit 1 on a regression against the baseline")
    parser.add_argument("--update-baseline", action="store_true")
    parser.add_argument("--keep", action="store_true", help="keep the throwaway data dir and repos (for debugging)")
    args = parser.parse_args(argv)

    root = Path(tempfile.mkdtemp(prefix="mpm-eval-"))
    _prepare_env(root, args.sandbox)
    from fastapi.testclient import TestClient

    from app.main import create_app
    from evals.tasks import TASKS, TASKS_BY_NAME

    names = [n.strip() for n in args.tasks.split(",")] if args.tasks else [t.name for t in TASKS]
    unknown = [n for n in names if n not in TASKS_BY_NAME]
    if unknown:
        parser.error(f"unknown task(s): {', '.join(unknown)}. Known: {', '.join(TASKS_BY_NAME)}")
    if args.model != "scripted" and args.runs < 2:
        print("Note: real models vary between runs; use --runs 3 or more for a meaningful success rate.", file=sys.stderr)
    scripted = ScriptedModel() if args.model == "scripted" else None
    if scripted:
        scripted.install()

    results: list[dict] = []
    try:
        with TestClient(create_app()) as client:
            model_ids = _configure_models(client, args)
            for name in names:
                task = TASKS_BY_NAME[name]
                for run_index in range(args.runs):
                    result = run_task(client, task, run_index, root / "repos", model_ids, scripted, args.mode)
                    results.append(result)
                    mark = "PASS" if result["solved"] else "FAIL"
                    print(f"{mark} {name} #{run_index + 1}: {result['modelCalls']} model calls, ~{result['promptTokensEst']} prompt tokens, "
                          f"{result['seconds']}s ({result['status']}; {result['check']})", file=sys.stderr)  # fmt: skip
    finally:
        if args.keep:
            print(f"Kept: {root}", file=sys.stderr)
        else:
            shutil.rmtree(root, ignore_errors=True)

    summary = summarize(results)
    report = markdown(summary, args.model)
    print(report)
    out = args.out or HERE / "results" / f"{time.strftime('%Y%m%d-%H%M%S')}-{args.model.replace(':', '_').replace('/', '_')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"model": args.model, "summary": summary, "runs": results}, indent=2), encoding="utf-8")
    print(f"\nResults: {out}", file=sys.stderr)

    if args.update_baseline:
        args.baseline.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"Baseline updated: {args.baseline}", file=sys.stderr)
    if args.check:
        if not args.baseline.exists():
            print(f"No baseline at {args.baseline}; run with --update-baseline first.", file=sys.stderr)
            return 1
        problems = compare(summary, json.loads(args.baseline.read_text(encoding="utf-8")))
        if problems:
            print("Regressions against the baseline:\n- " + "\n- ".join(problems), file=sys.stderr)
            return 1
        print("No regressions against the baseline.", file=sys.stderr)
    return 0 if all(r["solved"] for r in results) or args.model != "scripted" else 1


if __name__ == "__main__":
    raise SystemExit(main())
