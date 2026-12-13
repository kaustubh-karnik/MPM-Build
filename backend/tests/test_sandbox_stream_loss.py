"""A Docker exec whose output stream drops (the socket proxy closes connections silent for 10 minutes) must not
fail the session: the sandbox follows the command by polling, and its timeout still applies."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.agent import sandbox as sb


@pytest.fixture
def docker(monkeypatch, tmp_path):
    monkeypatch.setattr(sb, "CANCEL_POLL_SECONDS", 0.01)
    monkeypatch.setattr(sb, "LOG_POLL_SECONDS", 0.0)
    # What the command printed after the stream dropped, as the log tail returns it (multiplexed: no TTY).
    state = {"polls": 0, "running_polls": 2, "killed": False, "execs": 0, "log_reads": [], "commands": [],
             "log_tail": b"Tests: 3 passed, 3 total\r\n\nScript done on 2026-12-12 [COMMAND_EXIT_CODE=\"0\"]\n"}  # fmt: skip

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        if path == "/containers/c1/json":
            return httpx.Response(200, json={"Id": "c1", "State": {"Running": True},
                                             "Config": {"Labels": {"mpm.layout": sb.SANDBOX_LAYOUT,
                                                                   "mpm.env": box.spec.fingerprint()}}})  # fmt: skip
        if path == "/containers/c1/exec":
            state["execs"] += 1
            cmd = " ".join(body.get("Cmd") or [])
            if "kill -KILL" in cmd:
                state["killed"] = True
                return httpx.Response(201, json={"Id": "kill"})
            if "tail -c" in cmd:
                assert body["Tty"] is False  # a terminal would add a "\r" before every "\n" of the log
                state["log_reads"].append(cmd)
                return httpx.Response(201, json={"Id": "log"})
            state["commands"].append(body)
            return httpx.Response(201, json={"Id": "e1"})
        if path == "/exec/kill/start":
            return httpx.Response(200)
        if path == "/exec/log/start":
            tail = state["log_tail"] if "rm -f" in state["log_reads"][-1] else b""
            return httpx.Response(200, content=b"\x01\0\0\0" + len(tail).to_bytes(4, "big") + tail)
        if path == "/exec/e1/start":
            raise httpx.RemoteProtocolError("peer closed connection without sending complete message body", request=request)
        if path == "/exec/e1/json":
            state["polls"] += 1
            running = not state["killed"] and state["polls"] <= state["running_polls"]
            return httpx.Response(200, json={"Running": running, "ExitCode": None if running else (137 if state["killed"] else 0)})
        return httpx.Response(500, json={"message": f"unexpected {path}"})

    sb.set_docker_transport_override(httpx.MockTransport(handle))
    box = sb.DockerSandbox(
        sb.SandboxSpec(session_id="sess12345678abcd", image="mpm-sandbox:latest", network=False,
                       worktree=str(tmp_path), git_common_dir=str(tmp_path / ".git")),
        container_id="c1",
    )  # fmt: skip
    yield box, state
    sb.set_docker_transport_override(None)


def test_lost_stream_waits_for_the_command_and_reports_its_exit_code(docker, tmp_path):
    box, state = docker
    result = asyncio.run(box.exec("npx jest --ci", cwd=tmp_path, timeout=60))
    assert result.exit_code == 0
    assert not result.timed_out and not state["killed"]
    assert "lost the live output" in result.output
    # Output printed after the drop comes from the log; script's closing line doesn't.
    assert result.output.rstrip().endswith("Tests: 3 passed, 3 total")
    assert "Script done" not in result.output
    assert any("tail -c +$((h + 0 + 1))" in cmd for cmd in state["log_reads"])
    # The command rides in an env var, so script's one-line log header can't be broken by a multi-line command.
    sent = state["commands"][0]
    assert "MPM_EXEC_COMMAND=npx jest --ci" in sent["Env"] and "npx jest" not in " ".join(sent["Cmd"])


def test_lost_stream_still_times_out_and_kills_a_hung_command(docker, tmp_path):
    box, state = docker
    state["running_polls"] = 10**9  # hangs forever
    result = asyncio.run(box.exec("npx jest --ci", cwd=tmp_path, timeout=0.2))
    assert result.timed_out and result.exit_code is None
    assert state["killed"]


def test_a_broken_sandbox_connection_becomes_a_failed_tool_call(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from app.agent import loop

    async def handler(ctx, args):
        raise httpx.RemoteProtocolError("peer closed connection without sending complete message body")

    events = []

    class Sink:
        async def emit(self, type_, data):
            events.append(type_)

    monkeypatch.setitem(loop.TOOLS_BY_NAME, "flaky", SimpleNamespace(handler=handler, risk="none"))
    monkeypatch.setattr(loop.store, "approval_for_call", lambda *a: None)
    monkeypatch.setattr(loop, "decide", lambda *a: SimpleNamespace(decision="allow", reason=""))
    info = SimpleNamespace(id="s1", worktree=tmp_path, base_commit="abc", project_settings={}, project_profile=None,
                           mode="auto", sandbox_id=None)  # fmt: skip
    agent = loop.Agent(info, Sink())
    agent.sandbox = None
    result = asyncio.run(agent.run_one({"id": "c1", "name": "flaky", "arguments": {}}, []))
    assert result.ok is False
    assert "sandbox connection broke" in result.content
    assert events == ["tool.start"]


def test_demux_reads_stdout_frames_and_passes_raw_output_through():
    frame = lambda kind, data: bytes([kind, 0, 0, 0]) + len(data).to_bytes(4, "big") + data  # noqa: E731
    assert sb._demux(frame(1, b"out ") + frame(2, b"err") + frame(1, b"more")) == b"out more"
    assert sb._demux(b"plain tty output\n") == b"plain tty output\n"
