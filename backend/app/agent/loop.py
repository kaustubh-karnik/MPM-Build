"""The agent loop.

    run_session(id): claim the session → run pending tool calls → ask the model → repeat,
    until the model answers without tool calls, needs the user (approval / question),
    hits a limit, is cancelled, or fails.

The loop keeps no state of its own between runs: everything is rebuilt from the
database. A pause ends the run; the user's decision starts a new one. That makes runs
restart-safe (a worker crash loses at most the call in flight) and lets the API and the
worker share the same code.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass

import httpx

from app.agent import context as ctx_mod
from app.agent import evidence, gitops, repo_memory, reviewer, risks, store, verify
from app.agent.cleanroom import Room, clean_room
from app.agent.events import EventSink, last_event_id
from app.agent.permissions import decide
from app.agent.prompts import build_system_prompt
from app.agent.sandbox import (
    DockerError,
    DockerSandbox,
    Sandbox,
    SandboxEnvironmentError,
    describe_environment,
    sandbox_for,
)
from app.agent.tasks import task_out as tasks_out
from app.agent.textproto import parse_tool_calls, to_text_protocol, tools_prompt
from app.agent.tools import TOOLS_BY_NAME, ToolContext, ToolError, ToolResult, tools_for_mode
from app.agent.tools.base import clip
from app.agent.tools.shell import default_test_command, parse_test_output
from app.core.settings import get_mpm_settings
from app.db.models import LlmModel
from app.db.session import session_scope
from app.llm import gateway
from app.llm.adapters.openai_compat import carried_reasoning
from app.llm.errors import LlmError
from app.llm.registry import resolve_role_chain
from app.llm.types import ChatRequest, Message, StreamEvent

log = logging.getLogger(__name__)

# Model calls per run before it pauses for the user. Tasks run unattended, so they get more room;
# a project can set its own with the max_steps setting. The real cost limit is the session budget.
MAX_MODEL_CALLS_PER_RUN = 60
MAX_MODEL_CALLS_PER_TASK = 200


def step_limit(kind: str, settings: dict | None) -> int:
    configured = (settings or {}).get("max_steps")
    if isinstance(configured, int) and configured > 0:
        return configured
    return MAX_MODEL_CALLS_PER_TASK if kind == "task" else MAX_MODEL_CALLS_PER_RUN

REPEATED_CALL_LIMIT = 3
DEFAULT_CONTEXT_WINDOW = 32_768
UI_RESULT_CHARS = 12_000
CHARS_PER_TOKEN = ctx_mod.CHARS_PER_TOKEN
PLAN_REMINDER_EVERY = 15  # model calls
REFLECT_ON_TOOLS = {"run_command", "run_tests", "edit_file", "multi_edit", "write_file", "delete_file"}


@dataclass
class ModelInfo:
    context_window: int
    native_tools: bool
    label: str
    carry_reasoning: bool = False


class Paused(Exception):
    """The run stops here and waits for the user."""


async def run_session(session_id: str) -> None:
    if not await asyncio.to_thread(store.claim, session_id):
        return
    sink = EventSink(session_id)
    agent: Agent | None = None
    try:
        agent = Agent(await asyncio.to_thread(store.load_info, session_id), sink)
        await agent.run()
    except Exception as exc:  # noqa: BLE001 - every failure must end in a visible state
        log.exception("agent run failed for session %s", session_id)
        message = str(exc) if isinstance(exc, (LlmError, SandboxEnvironmentError)) else f"{type(exc).__name__}: {exc}"
        await sink.emit("error", {"message": message})
        if agent is not None:
            await agent.checkpoint_if_changed()
        await sink.flush()
        await asyncio.to_thread(store.set_status, session_id, "error", message[:2000])
        await sink.emit("status", {"status": "error", "detail": message[:2000]})
    finally:
        if agent is not None and agent.info.kind == "task":
            # Tasks run one at a time per project: this one has stopped running, so the next queued one can start.
            from app.agent import tasks

            try:
                await tasks.start_next(agent.info.project_id)
            except Exception:  # noqa: BLE001 - the queue retries when the next task is added or this one ends again
                log.exception("could not start the next queued task for project %s", agent.info.project_id)


class Agent:
    def __init__(self, info: store.SessionInfo, sink: EventSink):
        self.info = info
        self.sink = sink
        self.sandbox: Sandbox | None = None
        self.changed_files: set[str] = set()
        self.recent_calls: list[str] = []
        self.model: ModelInfo | None = None
        self.calls_since_reminder = 0

    # ------------------------------------------------------------ lifecycle

    async def run(self) -> None:
        await self.sink.emit("status", {"status": "running"})
        try:
            await self._ensure_sandbox()
        except SandboxEnvironmentError as exc:  # before any model call, so a broken environment costs nothing
            if self.info.kind == "task":
                await self._environment_failed(exc)
            raise
        if self.info.kind == "task":
            await self.task_baseline()
        calls = 0
        while True:
            if await self.cancelled():
                return await self.finish("cancelled", "Stopped by the user.")
            try:
                await self.process_pending_tool_calls()
            except Paused:
                await self.checkpoint_if_changed()
                return
            if await self.cancelled():
                return await self.finish("cancelled", "Stopped by the user.")
            if self.info.budget_usd is not None and self.info.cost_usd >= self.info.budget_usd:
                return await self.finish("idle", f"Budget of ${self.info.budget_usd:.2f} reached. Raise it or send a message to continue.")
            if calls >= step_limit(self.info.kind, self.info.project_settings):
                return await self.finish("idle", f"Paused after {calls} steps. Send a message (e.g. 'continue') to keep going.")
            has_calls = await self.call_model()
            calls += 1
            if not has_calls:
                if self.info.kind == "task":
                    if await self.verify_task():
                        continue  # the gate failed and handed the evidence back: another round
                    gate = (self.info.task or {}).get("gate") or {}
                    detail = f"Verification {gate.get('verdict')}: {gate.get('reason')}" if gate else None
                    if gate.get("review"):
                        detail += f" {reviewer.headline(gate['review'])}"
                    return await self.finish("idle", detail)
                return await self.finish("idle", None)

    async def finish(self, status: str, detail: str | None) -> None:
        if status == "cancelled":
            await asyncio.to_thread(self._close_pending, "Not run: the user stopped the agent.")
        await self.checkpoint_if_changed()
        await self.sink.flush()
        await asyncio.to_thread(store.set_status, self.info.id, status, detail)
        await self.sink.emit("status", {"status": status, "detail": detail})
        if status == "idle":
            await self.reflect()

    async def reflect(self) -> None:
        """After real work, ask the fast model for durable lessons and offer them as memory suggestions."""
        if not get_mpm_settings().memory_reflection or self.info.project_settings.get("memory_suggestions") is False:
            return
        try:
            rows = await asyncio.to_thread(store.messages_for, self.info.id, include_compacted=True)
            since = int(self.info.context.get("reflected_through") or 0)
            new = [r for r in rows if r.id > since and r.role != "summary"]
            worked = sum(1 for r in new if r.role == "tool" and r.name in REFLECT_ON_TOOLS)
            if worked < 2 or not rows:
                return
            self.info.context["reflected_through"] = rows[-1].id
            await asyncio.to_thread(store.update_session, self.info.id, context=self.info.context)
            existing = self.info.context.get("memory") or "(the memory file is empty)"
            prompt = (
                repo_memory.REFLECTION_PROMPT
                + f"\n\nCurrent memory file:\n{existing}\n\nSession:\n"
                + ctx_mod.transcript(new, per_result_chars=800)[-60_000:]
            )
            result = await gateway.chat(
                ChatRequest(messages=[Message.user(prompt)], max_output_tokens=1200), role="fast", purpose="reflection"
            )
            suggestions = []
            for item in repo_memory.parse_reflection(result.content or ""):
                try:
                    section, title, body = repo_memory.check_suggestion(
                        str(item.get("section") or ""), str(item.get("title") or ""), str(item.get("body") or "")
                    )
                except repo_memory.MemoryRejected:
                    continue
                suggestions.append(
                    await asyncio.to_thread(
                        store.add_suggestion, self.info.id, section, title, body, str(item.get("why") or "") or None,
                        source="reflection",
                    )  # fmt: skip
                )
            if suggestions:
                await self.sink.emit("memory.suggested", {"suggestions": suggestions})
        except Exception:  # noqa: BLE001 - reflection is a bonus; never fail the session over it
            log.warning("memory reflection failed for session %s", self.info.id, exc_info=True)

    def _close_pending(self, reason: str) -> None:
        with session_scope() as db:
            store.close_pending_calls(db, self.info.id, reason)

    async def cancelled(self) -> bool:
        return await asyncio.to_thread(store.is_cancel_requested, self.info.id)

    async def pause(self, status: str, detail: str) -> None:
        await self.sink.flush()
        await asyncio.to_thread(store.set_status, self.info.id, status, detail)
        await self.sink.emit("status", {"status": status, "detail": detail})
        raise Paused

    # ------------------------------------------------------------ sandbox

    async def _ensure_sandbox(self) -> None:
        self.sandbox = await sandbox_for(
            self.info.id, self.info.project_settings, self.info.sandbox_id,
            worktree=self.info.worktree, repo_path=self.info.repo_path,
        )  # fmt: skip
        setup = self._setup_command()
        services = self.info.project_settings.get("services") or []
        if isinstance(self.sandbox, DockerSandbox):
            self.sandbox.on_progress = self._notice
            if services and not setup:
                # Start them now: a database that doesn't come up should stop the run before the first model call.
                await self.sandbox.ensure_started()
        elif services and not self.info.context.get("services_notice"):
            names = ", ".join(s["name"] for s in services)
            await self._notice(f"Didn't start the project's services ({names}): that needs the Docker sandbox.")
            self.info.context["services_notice"] = True
            await asyncio.to_thread(store.update_session, self.info.id, context=self.info.context)
        if not setup:
            return
        if not isinstance(self.sandbox, DockerSandbox):
            if not self.info.context.get("setup_done"):
                await self.sink.emit(
                    "notice", {"text": "Skipped the project's setup command: commands run on this machine (no sandbox), so its environment is used as is."}
                )
                await self._mark_setup_done(None)
            return
        # The setup command runs once per container: now if this session's container is new, and
        # again whenever it has to be recreated (deleted by hand, or replaced after an image change),
        # because a fresh container has none of what the old one installed outside the worktree.
        self.sandbox.on_created = self._setup_container
        container_id = await self.sandbox.ensure_started()
        if self.info.context.get("setup_container") == container_id:
            return
        if "setup_container" not in self.info.context and self.info.context.get("setup_done") and container_id == self.info.sandbox_id:
            # Set up before MPM recorded which container it ran in; this is that same container.
            await self._mark_setup_done(container_id)
            return
        await self._setup_container(container_id)

    async def _notice(self, text: str) -> None:
        await self.sink.emit("notice", {"text": text})

    async def _environment_failed(self, exc: Exception) -> None:
        """A task that can't be judged here: say so as the gate's result. The agent isn't to blame for it."""
        self.info.task = dict(self.info.task or {})
        self.info.task["gate"] = {"verdict": "infra", "reason": str(exc), "retry": False}
        await self._finish_task()

    async def _finish_task(self, tree: str | None = None, files: list | None = None) -> None:
        """The gate has spoken: save its result, and what it is based on."""
        task = self.info.task
        task["state"] = "done"
        try:
            if tree is None or files is None:
                tree, files = await asyncio.to_thread(lambda: (gitops.snapshot_tree(self.info.worktree), self._diff_files()))
            task["evidence"] = await asyncio.to_thread(
                evidence.build, self.info.id, task=task, tree=tree, files=files, environment=describe_environment(self.sandbox),
                test_command=self._test_command(), setup_command=self._setup_command(),
            )  # fmt: skip
        except Exception:  # noqa: BLE001 - the verdict stands without its file
            log.exception("could not write the evidence file for session %s", self.info.id)
            task.pop("evidence", None)
        await self._save_task()

    def _setup_command(self) -> str:
        return (self.info.project_settings.get("setup_command") or "").strip()

    async def _setup_container(self, container_id: str) -> None:
        setup = self._setup_command()
        if setup:
            await self._run_setup(setup, call_id=f"setup-{container_id[:12]}")
        await self._mark_setup_done(container_id)

    async def _mark_setup_done(self, container_id: str | None) -> None:
        self.info.context["setup_done"] = True
        if container_id:
            self.info.context["setup_container"] = container_id
        await asyncio.to_thread(store.update_session, self.info.id, context=self.info.context)

    async def _run_setup(self, command: str, *, call_id: str = "setup", room: Room | None = None) -> bool:
        await self.sink.emit("tool.start", {"callId": call_id, "name": "setup", "arguments": {"command": command}})

        async def on_output(text: str) -> None:
            await self.sink.emit("tool.output", {"callId": call_id, "text": text})

        sandbox, cwd = (room.sandbox, room.worktree) if room else (self.sandbox, self.info.worktree)
        result = await sandbox.exec(command, cwd=cwd, timeout=1800, on_output=on_output, cancelled=self.cancelled)
        if room is None and isinstance(self.sandbox, DockerSandbox) and self.sandbox.container_id != self.info.sandbox_id:
            self.info.sandbox_id = self.sandbox.container_id
            await asyncio.to_thread(store.update_session, self.info.id, sandbox_id=self.info.sandbox_id)
        ok = result.exit_code == 0
        # The agent is told (see build_system_prompt), or it would chase import errors its change didn't cause.
        if room is None:
            self.info.context.pop("setup_failed", None)
        if not ok and room is None:
            how = f"exit code {result.exit_code}" if result.exit_code is not None else "stopped before it finished"
            self.info.context["setup_failed"] = {"how": how, "output": result.output[-1500:]}
        await self.sink.emit(
            "tool.result",
            {"callId": call_id, "name": "setup", "ok": ok, "summary": "environment ready" if ok else f"setup failed (exit {result.exit_code})",
             "content": clip(result.output, UI_RESULT_CHARS)},
        )
        return ok

    # ------------------------------------------------------------ tasks: baseline and verification gate

    async def _run_check(self, call_id: str, command: str, label: str, room: Room | None = None) -> tuple[dict, str]:
        """Run the test command in the sandbox outside the model's control, shown in the UI like a tool call."""
        await self.sink.emit("tool.start", {"callId": call_id, "name": "verify", "arguments": {"command": command, "label": label}})

        async def on_output(text: str) -> None:
            await self.sink.emit("tool.output", {"callId": call_id, "text": text})

        env = {k: str(v) for k, v in (self.info.project_settings.get("env") or {}).items()}
        sandbox, cwd = (room.sandbox, room.worktree) if room else (self.sandbox, self.info.worktree)
        result = await sandbox.exec(
            command, cwd=cwd, timeout=verify.TEST_TIMEOUT_SECONDS, env=env, on_output=on_output, cancelled=self.cancelled
        )
        parsed = parse_test_output(result.output, None if (result.timed_out or result.cancelled) else result.exit_code)
        parsed.update({"command": command, "durationMs": result.duration_ms, "exitCode": result.exit_code})
        if parsed["passed"] is not None:
            summary = f"{parsed['passed']} passed, {parsed['failed'] or 0} failed"
        else:
            summary = f"tests {parsed['outcome']}"
        if self.info.task is not None:
            evidence.add_check(self.info.task, label, parsed)
        await self.sink.emit("test.result", {"callId": call_id, **parsed})
        await self.sink.emit(
            "tool.result",
            {"callId": call_id, "name": "verify", "ok": parsed["outcome"] == "passed", "summary": f"{label}: {summary}",
             "content": clip(result.output, UI_RESULT_CHARS), "data": parsed},
        )  # fmt: skip
        return parsed, result.output

    def _test_command(self) -> str | None:
        return default_test_command(self.info.project_profile, self.info.project_settings)

    async def _save_task(self) -> None:
        await asyncio.to_thread(store.update_session, self.info.id, task=self.info.task)
        await self.sink.emit("task", {"task": tasks_out(self.info.task)})

    async def task_baseline(self) -> None:
        """Before the agent changes anything: run the tests once, so the gate can tell new failures from old ones."""
        task = self.info.task = dict(self.info.task or {})
        if "baseline" in task:
            return
        command = self._test_command()
        baseline: dict | None = None
        if command:
            if isinstance(self.sandbox, DockerSandbox):
                await self.sandbox.ensure_started()  # its exact image is part of the cache key
                environment = self.sandbox.environment_key()
            else:
                environment = "local"
            key = (self.info.project_id, self.info.base_commit, command)
            baseline = await asyncio.to_thread(verify.cached_baseline, *key, environment)
            if baseline is None:
                baseline, _output = await self._run_check("baseline", command, "Tests before any change")
                await asyncio.to_thread(verify.save_baseline, *key, baseline, environment)
            else:
                await self.sink.emit("notice", {"text": f"Using the cached test results for {self.info.base_commit[:8]} as the baseline."})
        task["baseline"] = baseline
        task["state"] = "working"
        await self._save_task()
        if baseline:
            failing = baseline.get("failingTests") or []
            counts = (f"{baseline.get('passed')} passed, {baseline.get('failed') or 0} failed" if baseline.get("passed") is not None
                      else f"outcome: {baseline.get('outcome')}")  # fmt: skip
            note = (f"<baseline>Before any change, `{command}` gave {counts}."
                    + (f" Failing: {', '.join(failing[:20])}." if failing else "") + "</baseline>")  # fmt: skip
        else:
            note = "<baseline>This project has no test command, so nothing will verify the change automatically. Test what you change yourself.</baseline>"
        await asyncio.to_thread(store.add_message, self.info.id, "user", note)

    def _diff_files(self) -> list:
        tree = gitops.snapshot_tree(self.info.worktree)
        return gitops.parse_diff(gitops.diff_text(self.info.worktree, self.info.base_commit, tree))

    async def verify_task(self) -> bool:
        """The gate. True when it failed and the agent should try again (the evidence is already in its context)."""
        task = self.info.task = dict(self.info.task or {})
        rounds = int(task.get("rounds") or 0)
        tree = await asyncio.to_thread(gitops.snapshot_tree, self.info.worktree)
        if task.pop("reviewedTree", None) == tree:
            # The agent looked at the reviewer's points and left the code as it is: the last results still hold.
            task["gate"] = {**task["gate"], "review": {**task["gate"]["review"], "declined": True}}
            await self._finish_task()
            return False
        files = await asyncio.to_thread(self._diff_files)
        command = self._test_command()
        after, output = (None, "")
        if command and files:
            try:
                after, output = await self._run_check(f"verify-{rounds + 1}", command, "Verification")
            except SandboxEnvironmentError as exc:  # e.g. the database died and won't come back
                await self._environment_failed(exc)
                return False
        gate = verify.evaluate(task.get("baseline"), after, changed=len(files), command=command)
        gate["after"] = after
        # A database keeps the rows of every run in this session, and tests can trip over them. So with services a
        # failure here isn't final: the clean environment decides.
        if gate["verdict"] == "passed" or (gate["verdict"] == "failed" and self.info.project_settings.get("services")):
            gate, output = await self._confirm(gate, files, command, output, rounds + 1)
        gate["warnings"] = [*verify.weakened_tests(files), *(gate.get("warnings") or [])]
        gate["risks"] = risks.risky_changes(files)
        task["gate"] = gate
        if gate.get("retry") and rounds < verify.MAX_RECOVERY_ROUNDS and not await self.cancelled():
            task["rounds"] = rounds + 1
            task["state"] = "working"
            await self._save_task()
            await self.sink.emit("notice", {"text": f"Verification failed ({gate['reason']}). Sending the evidence back to the agent (round {rounds + 1} of {verify.MAX_RECOVERY_ROUNDS})."})
            await asyncio.to_thread(store.add_message, self.info.id, "user", verify.recovery_message(gate, (gate.get("clean") or {}).get("after") or after or {}, output, rounds + 1))
            return True
        gate["review"] = await self._review(gate, files, rounds + 1)
        problems = reviewer.blocking(gate["review"])
        if problems and not task.get("reviewRounds") and not self._over_budget() and not await self.cancelled():
            task["reviewRounds"] = 1  # once per task: a reviewer that is wrong must not keep the agent busy
            task["reviewedTree"] = tree
            task["state"] = "working"
            await self._save_task()
            await self.sink.emit("notice", {"text": f"The tests pass, but the reviewer found {len(problems)} problem(s). Sending them to the agent, once."})
            await asyncio.to_thread(store.add_message, self.info.id, "user", reviewer.feedback_message(problems))
            return True
        await self._finish_task(tree, files)
        return False

    def _over_budget(self) -> bool:
        return self.info.budget_usd is not None and self.info.cost_usd >= self.info.budget_usd

    async def _review(self, gate: dict, files: list, attempt: int) -> dict | None:
        """A second opinion on a change that the tests accept (or can't judge). None where there is nothing to review."""
        if gate["verdict"] not in ("passed", "unverified"):
            return None
        if not get_mpm_settings().task_review or self.info.project_settings.get("review") is False:
            return None
        if self._over_budget():
            return reviewer.not_reviewed("The task's budget is used up.")
        call_id = f"review-{attempt}-{int((self.info.task or {}).get('reviewRounds') or 0) + 1}"
        await self.sink.emit("tool.start", {"callId": call_id, "name": "review", "arguments": {}})
        ctx = ToolContext(
            session_id=self.info.id, worktree=self.info.worktree, base_commit=self.info.base_commit,
            project_settings=self.info.project_settings, project_profile=self.info.project_profile,
            sandbox=self.sandbox, emit=self.sink.emit, cancelled=self.cancelled, call_id=call_id,
        )  # fmt: skip
        try:
            rows = await asyncio.to_thread(store.messages_for, self.info.id, include_compacted=True)
            first = next((r.content for r in rows if r.role == "user"), "") or ""
            # What the user said later counts too; MPM's own notes (which start with a tag) don't.
            later = [w for w in ctx_mod.verbatim_user_messages(rows) if w != first.strip()]
            review, stats = await asyncio.wait_for(
                reviewer.run(
                    ctx, ticket="\n\n".join([first, *later]), files=files, gate=gate,
                    baseline=(self.info.task or {}).get("baseline"), risky=gate.get("risks") or [], session_model=self.info.model_ref,
                ), reviewer.TIMEOUT_SECONDS,
            )  # fmt: skip
            self.info.cost_usd = (self.info.cost_usd or 0.0) + stats["costUsd"]
            if await self.cancelled():
                review = reviewer.not_reviewed("Stopped by the user.")
        except TimeoutError:
            review = reviewer.not_reviewed("The reviewer took too long.")
        except Exception as exc:  # noqa: BLE001 - the tests have already decided; a broken reviewer must not undo that
            log.warning("review failed for session %s", self.info.id, exc_info=True)
            review = reviewer.not_reviewed(str(exc) if isinstance(exc, LlmError) else f"{type(exc).__name__}: {exc}"[:300])
        problems = reviewer.blocking(review)
        await self.sink.emit(
            "tool.result",
            {"callId": call_id, "name": "review", "ok": review["status"] == "done" and not problems, "summary": reviewer.summary(review),
             "content": reviewer.as_text(review)},
        )  # fmt: skip
        return review

    async def _confirm(self, gate: dict, files: list, command: str, output: str, attempt: int) -> tuple[dict, str]:
        """The tests pass where the agent worked. Do they in a clean environment, and does a test prove the fix?"""
        baseline = (self.info.task or {}).get("baseline")
        passed_here = gate["verdict"] == "passed"
        judge = verify.evaluate_clean if passed_here else verify.evaluate
        proof = verify.proof_without_running(gate, files) if passed_here else None
        setup = self._setup_command() if isinstance(self.sandbox, DockerSandbox) else ""
        skipped = verify.clean_check_skipped(self.info.project_settings.get("clean_verify"), baseline, can_set_up=bool(setup))
        if skipped and not passed_here:
            return gate, output
        if skipped:
            proof = proof or {"level": "unknown", "tests": [], "reason": "Whether a test proves the fix wasn't checked: that needs the clean check."}
            return {**gate, "proof": proof, "clean": {"status": "skipped", "reason": skipped}}, output

        async def progress(text: str) -> None:
            await self._notice(f"Clean environment: {text}")

        async def prepare(room: Room, label: str) -> bool:
            # Where setup failed for the agent too, its exit code says nothing about the change; the tests decide.
            if not setup or await self._run_setup(setup, call_id=f"setup-{label}-{attempt}", room=room):
                return True
            return bool(self.info.context.get("setup_failed"))

        def unavailable(reason: str) -> tuple[dict, str]:
            if not passed_here:
                return gate, output
            reason = f"The tests pass in the agent's sandbox, but a clean one couldn't confirm it: {reason}"
            return {**gate, "verdict": "infra", "retry": False, "reason": reason, "proof": proof,
                    "clean": {"status": "unavailable", "reason": reason}}, output  # fmt: skip

        try:
            commit = await asyncio.to_thread(gitops.snapshot_commit, self.info.worktree)
            async with clean_room(self.info, commit, progress) as room:
                where = "a clean environment" if room.isolated else "a fresh checkout"
                if not await prepare(room, "clean"):
                    reason = "The project's setup command fails in a clean environment."
                    if not verify.touches_manifest([f.path for f in files]):
                        return unavailable(reason)
                    reason += " It worked before your change, which touches the dependency files."
                    return {**gate, "verdict": "failed", "retry": True, "reason": reason, "clean": {"status": "failed", "reason": reason}}, ""
                clean, output = await self._run_check(f"clean-{attempt}", command, f"Verification in {where}", room)
                result = judge(baseline, clean, changed=len(files), command=command)
                flaky = []
                if result["verdict"] == "failed":
                    again, again_output = await self._run_check(f"clean-{attempt}-again", command, f"Second run in {where}", room)
                    second = judge(baseline, again, changed=len(files), command=command)
                    if second["verdict"] == "passed":
                        names = ", ".join(result.get("newFailures") or []) or "the test run"
                        flaky = [f"Flaky tests: {names} failed in one of two identical runs"]
                        clean, output, result = again, again_output, second
                if result["verdict"] != "passed":
                    if clean.get("outcome") == "aborted":
                        return unavailable(result["reason"])
                    return {**gate, **result, "clean": {"status": "failed", "reason": result["reason"], "after": clean}}, output
                if not passed_here:
                    gate = {**gate, **result, "after": clean}
                    proof = verify.proof_without_running(gate, files)
                gate = {**gate, "warnings": flaky, "clean": {"status": "passed", "reason": f"The tests also pass in {where}.", "after": clean}}
                # With services, the run above left its rows behind: a test that trips over them would look like proof.
                if proof is None and not self.info.project_settings.get("services"):
                    proof = await self._prove(room, files, command, clean, attempt)
            if proof is None:
                async with clean_room(self.info, commit, progress) as room:
                    await prepare(room, "proof")
                    proof = await self._prove(room, files, command, clean, attempt)
        except (DockerError, httpx.HTTPError, gitops.GitError, OSError) as exc:
            if (gate.get("clean") or {}).get("status") != "passed":
                return unavailable(str(exc) or type(exc).__name__)
            proof = {"level": "unknown", "tests": [], "reason": f"Whether a test proves the fix is unknown: {exc or type(exc).__name__}"}
        return {**gate, "proof": proof}, output

    async def _prove(self, room: Room, files: list, command: str, clean: dict, attempt: int) -> dict:
        """Run the changed tests against the original code: a useful test fails there."""
        tests, other = verify.split_changes(files)
        await asyncio.to_thread(gitops.restore_paths, room.worktree, self.info.base_commit, other)
        original, output = await self._run_check(f"proof-{attempt}", command, "Your tests on the original code (should fail)", room)
        return verify.evaluate_proof((self.info.task or {}).get("baseline"), clean, original, output, [f.path for f in tests])

    # ------------------------------------------------------------ tools

    async def process_pending_tool_calls(self) -> None:
        messages = await asyncio.to_thread(store.messages_for, self.info.id)
        pending = store.pending_tool_calls(messages)
        if not pending:
            return
        rules = await asyncio.to_thread(store.project_rules, self.info.project_id)
        for call in pending:
            if await self.cancelled():
                return
            result = await self.run_one(call, rules)
            await self.record_result(call, result)

    async def run_one(self, call: dict, rules: list[dict]) -> ToolResult:
        name, args = call.get("name") or "", call.get("arguments") or {}
        if call.get("arguments_error"):
            return ToolResult(f"Your call to {name} had invalid arguments ({call['arguments_error']}). Send valid JSON matching the tool schema.", ok=False, summary="invalid arguments")
        tool = TOOLS_BY_NAME.get(name)
        if tool is None:
            return ToolResult(f"There is no tool called {name!r}. Available: {', '.join(sorted(TOOLS_BY_NAME))}.", ok=False, summary="unknown tool")

        approval = await asyncio.to_thread(store.approval_for_call, self.info.id, call["id"])
        if approval is not None and approval.status == "denied":
            note = f" They said: {approval.note}" if approval.note else ""
            return ToolResult(f"The user declined this {name} call.{note} Adjust your approach.", ok=False, summary="declined by the user")
        if approval is not None and approval.status == "pending":
            await self.pause("awaiting_approval", f"Waiting for approval: {name}")
        if approval is None:
            permission = decide(name, tool.risk, args, self.info.mode, rules)
            if permission.decision == "deny":
                return ToolResult(f"Not allowed: {permission.reason}", ok=False, summary="not allowed")
            if permission.decision == "ask":
                approval_id = await asyncio.to_thread(store.create_approval, self.info.id, call, permission.reason)
                await self.sink.emit(
                    "approval.request",
                    {"approvalId": approval_id, "callId": call["id"], "name": name, "arguments": args, "reason": permission.reason, "risk": tool.risk},
                )
                await self.pause("awaiting_approval", f"Waiting for approval: {name}")

        signature = name + json.dumps(args, sort_keys=True)
        repeats = 0
        for previous in reversed(self.recent_calls):
            if previous != signature:
                break
            repeats += 1
        self.recent_calls.append(signature)
        if repeats >= REPEATED_CALL_LIMIT and tool.risk != "none":
            return ToolResult(
                f"You have made this exact {name} call {repeats + 1} times in a row; the result won't change. "
                "Try a different approach, or explain what is blocking you.",
                ok=False, summary="repeated call blocked",
            )

        await self.sink.emit("tool.start", {"callId": call["id"], "name": name, "arguments": args})
        ctx = ToolContext(
            session_id=self.info.id, worktree=self.info.worktree, base_commit=self.info.base_commit,
            project_settings=self.info.project_settings, project_profile=self.info.project_profile,
            sandbox=self.sandbox, emit=self.sink.emit, cancelled=self.cancelled, call_id=call["id"],
        )  # fmt: skip
        try:
            result = await tool.handler(ctx, args)
        except ToolError as exc:
            result = ToolResult(str(exc), ok=False, summary=str(exc).splitlines()[0][:160])
        except (OSError, ValueError, TypeError, gitops.GitError) as exc:
            result = ToolResult(f"{name} failed: {type(exc).__name__}: {exc}", ok=False, summary=f"failed: {exc}"[:160])
        except SandboxEnvironmentError as exc:
            result = ToolResult(f"{name} didn't run: {exc}", ok=False, summary=str(exc).splitlines()[0][:160])
        except (httpx.HTTPError, DockerError) as exc:
            # The sandbox connection failed mid-tool (Docker restarted, the gate dropped the connection):
            # the agent gets a failed tool call it can react to, instead of the whole session ending in an error.
            result = ToolResult(
                f"{name} failed: the sandbox connection broke ({type(exc).__name__}: {exc}). "
                "The command may or may not have finished; check its effects before retrying.",
                ok=False, summary=f"sandbox connection failed: {type(exc).__name__}"[:160],
            )  # fmt: skip
        if isinstance(self.sandbox, DockerSandbox) and self.sandbox.container_id and self.sandbox.container_id != self.info.sandbox_id:
            self.info.sandbox_id = self.sandbox.container_id
            await asyncio.to_thread(store.update_session, self.info.id, sandbox_id=self.info.sandbox_id)
        return result

    async def record_result(self, call: dict, result: ToolResult) -> None:
        name = call.get("name") or ""
        if result.pause_for_input:
            await self.sink.emit("question", {"callId": call["id"], **result.data})
            await self.pause("awaiting_input", result.data.get("question", "Waiting for your answer"))
        if result.changed_files:
            self.changed_files.update(result.changed_files)
            await self.sink.emit("files.changed", {"paths": result.changed_files})
        if name == "todo_write" and "todos" in result.data:
            self.info.todos = result.data["todos"]
            await asyncio.to_thread(store.update_session, self.info.id, todos=self.info.todos)
            await self.sink.emit("todo", {"items": self.info.todos})
        await self.sink.emit(
            "tool.result",
            {"callId": call["id"], "name": name, "ok": result.ok, "summary": result.summary,
             "content": clip(result.content, UI_RESULT_CHARS), "data": result.data},
        )  # fmt: skip
        if self.model is None:  # a resumed run records pending results before its first model call
            try:
                self.model = await asyncio.to_thread(self._model_info)
            except gateway.NoModelConfigured:
                pass
        limit = ctx_mod.result_chars_for(self.model.context_window if self.model else None)
        model_view = await asyncio.to_thread(ctx_mod.offload, self.info.id, call["id"], name, result.content, limit)
        await asyncio.to_thread(
            store.add_message, self.info.id, "tool", model_view, tool_call_id=call["id"], name=name, ok=result.ok
        )

    # ------------------------------------------------------------ model

    def _model_info(self) -> ModelInfo:
        with session_scope() as db:
            model: LlmModel | None = None
            if self.info.model_ref:
                model = db.get(LlmModel, self.info.model_ref)
            else:
                chain = resolve_role_chain(db, "main")
                model = chain[0].model if chain else None
            if model is None:
                raise gateway.NoModelConfigured("main")
            return ModelInfo(
                context_window=model.context_window or DEFAULT_CONTEXT_WINDOW,
                native_tools=model.supports_tools is not False,
                label=f"{model.provider.name}/{model.model_id}",
                carry_reasoning=gateway.reasoning_carried(model.carry_reasoning, model.provider.kind, model.provider.base_url),
            )

    async def build_request(self, model: ModelInfo) -> tuple[ChatRequest, int]:
        rows = await asyncio.to_thread(store.messages_for, self.info.id)
        history = store.to_llm_messages(rows)
        tools = [t.spec() for t in tools_for_mode(self.info.mode)]
        test_command = default_test_command(self.info.project_profile, self.info.project_settings)
        system = build_system_prompt(
            mode=self.info.mode, project_name=self.info.project_name, branch=self.info.branch,
            base_branch=self.info.base_branch, profile=self.info.project_profile, test_command=test_command,
            context=self.info.context, sandbox_kind=self.sandbox.kind if self.sandbox else "local",
            extra_instructions=self.info.project_settings.get("instructions"),
            tools_text=None if model.native_tools else tools_prompt(tools), kind=self.info.kind,
            services=(self.info.project_settings.get("services") or []) if isinstance(self.sandbox, DockerSandbox) else [],
            network=self.info.project_settings.get("network", "on"),
            network_hosts=self.info.project_settings.get("network_hosts"),
        )  # fmt: skip
        if model.native_tools:
            request = ChatRequest(messages=[Message.system(system), *history], tools=tools)
        else:
            request = ChatRequest(messages=[Message.system(system), *to_text_protocol(history)])
        return request, _estimate_tokens(request, carry_reasoning=model.carry_reasoning)

    async def fit_context(self, model: ModelInfo) -> tuple[ChatRequest, int]:
        """Build the request, applying the cheapest tier that brings it under its threshold."""
        request, estimate = await self.build_request(model)
        window = model.context_window
        if estimate > window * ctx_mod.MASK_AT:
            masked = await asyncio.to_thread(ctx_mod.mask_old_results, self.info.id, window)
            if masked:
                request, after = await self.build_request(model)
                await self.sink.emit("compaction", {"tier": 1, "messages": masked, "tokensBefore": estimate, "tokensAfter": after})
                await self.remind_plan(force=True)
                request, estimate = await self.build_request(model)
        if estimate > window * ctx_mod.COMPACT_AT and await self.compact(model):
            request, estimate = await self.build_request(model)
        return request, estimate

    async def remind_plan(self, force: bool = False) -> None:
        """Recitation: put the current plan back at the end of the context (appended, never edited)."""
        todos = self.info.todos or []
        open_items = [t for t in todos if str(t.get("status")) != "completed"]
        if not open_items:
            return
        signature = json.dumps(todos, sort_keys=True)
        if not force and signature == self.info.context.get("reminded_todos"):
            return
        lines = [f"- [{ {'in_progress': '~'}.get(str(t.get('status')), ' ') }] {t.get('content', '')}" for t in todos if str(t.get("status")) != "completed"]
        await asyncio.to_thread(
            store.add_message, self.info.id, "user",
            "<plan-reminder>Your current plan (remaining items):\n" + "\n".join(lines) + "\n</plan-reminder>",
        )  # fmt: skip
        self.info.context["reminded_todos"] = signature
        self.calls_since_reminder = 0
        await asyncio.to_thread(store.update_session, self.info.id, context=self.info.context)

    async def call_model(self) -> bool:
        if self.model is None:
            self.model = await asyncio.to_thread(self._model_info)
        model = self.model
        self.calls_since_reminder += 1
        if self.calls_since_reminder >= PLAN_REMINDER_EVERY:
            await self.remind_plan()
        request, estimate = await self.fit_context(model)

        async def on_event(event: StreamEvent) -> None:
            if event.kind == "text" and event.text:
                await self.sink.emit("assistant.delta", {"text": event.text})
            elif event.kind == "reasoning" and event.text:
                await self.sink.emit("reasoning.delta", {"text": event.text})

        async def on_fallback(next_label: str, error: LlmError) -> None:
            await self.sink.emit("fallback", {"to": next_label, "reason": error.kind})

        async def ask(req: ChatRequest):
            return await gateway.chat(
                req, role=None if self.info.model_ref else "main", model_ref=self.info.model_ref,
                purpose="agent", on_event=on_event, on_fallback=on_fallback,
            )  # fmt: skip

        try:
            result = await ask(request)
        except LlmError as exc:
            # The provider counts tokens better than our estimate: compact and try once more.
            if exc.kind != "context_length" or not await self.compact(model, reason="the provider said the prompt is too long"):
                raise
            request, estimate = await self.build_request(model)
            result = await ask(request)
        await self.sink.flush()
        content, calls = result.content or "", list(result.tool_calls)
        if not model.native_tools:
            content, calls = parse_tool_calls(content)
        tool_calls = [
            {"id": c.id, "name": c.name, "arguments": c.arguments, **({"arguments_error": c.arguments_error} if c.arguments_error else {}),
             **({"extra": c.extra} if c.extra else {})}
            for c in calls
        ]
        message_id = await asyncio.to_thread(
            store.add_message, self.info.id, "assistant", content or None, tool_calls=tool_calls, reasoning=result.reasoning
        )
        usage = result.usage
        cache_read = usage.cache_read_tokens if usage else 0
        cache_write = usage.cache_write_tokens if usage else 0
        totals = await asyncio.to_thread(
            store.add_usage, self.info.id, usage.input_tokens if usage else 0, usage.output_tokens if usage else 0,
            result.cost_usd, cache_read, cache_write,
        )  # fmt: skip
        self.info.cost_usd = totals[2]
        await self.sink.emit(
            "assistant.message",
            {"messageId": message_id, "content": content, "toolCalls": tool_calls, "reasoning": result.reasoning,
             "model": f"{result.provider_name}/{result.model}"},
        )  # fmt: skip
        await self.sink.emit(
            "usage",
            {"inputTokens": usage.input_tokens if usage else 0, "outputTokens": usage.output_tokens if usage else 0,
             "cacheReadTokens": cache_read, "cacheWriteTokens": cache_write,
             "costUsd": result.cost_usd, "totalInputTokens": totals[0], "totalOutputTokens": totals[1], "totalCostUsd": totals[2],
             "totalCacheReadTokens": totals[3], "totalCacheWriteTokens": totals[4],
             "contextTokens": estimate, "contextWindow": model.context_window},
        )  # fmt: skip
        return bool(tool_calls)

    # ------------------------------------------------------------ compaction (tier 2)

    async def compact(self, model: ModelInfo, reason: str | None = None) -> bool:
        """Fold older turns into a structured summary (fast model, else main), keeping the recent tail."""
        rows = await asyncio.to_thread(store.messages_for, self.info.id)
        conversation = [r for r in rows if r.role != "summary"]
        if len(conversation) < 4:
            return False
        budget = model.context_window * ctx_mod.KEEP_RECENT_FRACTION * CHARS_PER_TOKEN
        kept, cut = 0, len(conversation)
        for index in range(len(conversation) - 1, 0, -1):
            kept += len(conversation[index].content or "") + len(json.dumps(conversation[index].tool_calls or []))
            if kept > budget:
                break
            if conversation[index].role in ("user", "assistant"):
                cut = index
        # Never split an assistant message from its tool results: start the kept part at a user or assistant row.
        while cut < len(conversation) and conversation[cut].role == "tool":
            cut += 1
        if cut <= 1 or cut >= len(conversation):
            cut = max(1, len(conversation) - 4)
            while cut < len(conversation) and conversation[cut].role == "tool":
                cut += 1
            if cut >= len(conversation):
                return False
        old = conversation[:cut]
        previous = [r for r in rows if r.role == "summary"]
        source = previous[-1:] + old
        max_tokens = ctx_mod.summary_budget_tokens(model.context_window)
        prompt = ctx_mod.SUMMARY_INSTRUCTIONS + "\n\nSession so far:\n" + ctx_mod.transcript(source)
        try:
            result = await gateway.chat(
                ChatRequest(
                    messages=[Message.user(prompt[: int(model.context_window * CHARS_PER_TOKEN * 0.8)])],
                    max_output_tokens=max_tokens,
                ),
                role="fast", purpose="compaction",
            )  # fmt: skip
            summary = (result.content or "").strip() or "(empty summary)"
        except LlmError as exc:
            log.warning("compaction summary failed: %s", exc)
            summary = "(The automatic summary failed; older messages were dropped. Last part of them:)\n" + ctx_mod.transcript(old)[-4000:]

        parts = [summary]
        # The user's own words survive every compaction (newest first within the budget), including
        # ones folded into earlier summaries.
        first_kept = conversation[cut].id
        everything = await asyncio.to_thread(store.messages_for, self.info.id, include_compacted=True)
        user_words = ctx_mod.verbatim_user_messages([r for r in everything if r.id < first_kept])
        if user_words:
            parts.append("## The user's messages (verbatim)\n" + "\n\n".join(f"> {w}".replace("\n", "\n> ") for w in user_words))
        parts.append(await asyncio.to_thread(self._state_block, rows))
        full = "\n\n".join(parts)
        ids = [r.id for r in old] + [r.id for r in previous]
        await asyncio.to_thread(_mark_compacted, self.info.id, ids, full)
        await self.sink.emit("compaction", {"tier": 2, "messages": len(old), "summary": full, "reason": reason})
        return True

    def _state_block(self, rows) -> str:
        try:
            changed = gitops.changed_paths(self.info.worktree, self.info.base_commit)
        except gitops.GitError:
            changed = []
        return ctx_mod.state_block(
            todos=self.info.todos or [], changed_files=changed, last_test=ctx_mod.last_test_line(rows),
            recent_reads=ctx_mod.recent_reads(rows), notes=ctx_mod.read_notes(self.info.id),
        )  # fmt: skip

    # ------------------------------------------------------------ checkpoints

    async def checkpoint_if_changed(self) -> None:
        if not self.changed_files:
            return
        files = sorted(self.changed_files)
        self.changed_files.clear()
        try:
            number = await asyncio.to_thread(store.next_checkpoint_number, self.info.id)
            label = _checkpoint_label(files)
            commit, _tree, head = await asyncio.to_thread(gitops.create_checkpoint, self.info.worktree, self.info.id, number, label)
            message_id = await asyncio.to_thread(store.last_message_id, self.info.id)
            event_id = await self.sink.emit("checkpoint", {"number": number, "label": label, "files": files})
            checkpoint_id = await asyncio.to_thread(
                store.add_checkpoint, session_id=self.info.id, number=number, commit_sha=commit, head_sha=head,
                message_id=message_id, event_id=event_id or await asyncio.to_thread(last_event_id, self.info.id),
                label=label, files_changed=len(files),
            )  # fmt: skip
            await self.sink.emit("checkpoint.saved", {"checkpointId": checkpoint_id, "number": number})
        except gitops.GitError as exc:
            log.warning("checkpoint failed: %s", exc)


def _checkpoint_label(files: list[str]) -> str:
    if len(files) <= 3:
        return "Changed " + ", ".join(files)
    return f"Changed {files[0]}, {files[1]} and {len(files) - 2} more"


def _mark_compacted(session_id: str, ids: list[int], summary: str) -> None:
    from sqlalchemy import update

    from app.db.models import AgentMessage

    with session_scope() as db:
        db.execute(update(AgentMessage).where(AgentMessage.id.in_(ids)).values(compacted=True))
        # Remember what the summary replaced so a rewind past it can bring those messages back.
        store.add_message(session_id, "summary", summary, tool_calls=[{"covers": ids}], db=db)


def _estimate_tokens(request: ChatRequest, *, carry_reasoning: bool = False) -> int:
    chars = sum(len(m.content or "") + sum(len(json.dumps(c.arguments)) for c in m.tool_calls) for m in request.messages)
    if carry_reasoning:
        chars += sum(len(carried_reasoning(m.reasoning)) for m in request.messages if m.reasoning)
    chars += sum(len(json.dumps(t.parameters)) + len(t.description) for t in request.tools)
    return int(chars / CHARS_PER_TOKEN)
