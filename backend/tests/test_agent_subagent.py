"""The explore subagent: clean context, read-only tools, a budget, and a short report back to the main agent."""

import itertools
import json

import httpx

from app.agent import subagent
from tests.llm_fakes import openai_reply
from tests.test_agent_flow import events, make_project, respond, text_stream, tool_stream, wait_idle

_ids = itertools.count()


def _call(name: str, args: dict) -> dict:
    return {"id": f"sub_{next(_ids)}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _is_explorer(body: dict) -> bool:
    first = body["messages"][0]
    return first["role"] == "system" and str(first["content"]).startswith("You are a read-only code explorer")


def test_explore_returns_a_report_and_keeps_its_work_out_of_the_main_context(agent_client, fake, shop_repo):
    explorer_steps = [
        openai_reply("", tool_calls=[_call("grep", {"pattern": "apply_discount"})]),
        openai_reply("", tool_calls=[_call("read_file", {"path": "shop/orders.py"}), _call("edit_file", {"path": "x", "old_text": "a", "new_text": "b"})]),
        openai_reply("The discount is applied twice in shop/orders.py:14-15 (order_total)."),
    ]
    main_steps = [
        tool_stream([("explore", {"task": "where is the coupon discount applied?"})]),
        text_stream("Found it."),
    ]
    explorer_bodies: list[dict] = []

    def handle(request, body):
        if _is_explorer(body):
            explorer_bodies.append(body)
            return httpx.Response(200, json=explorer_steps.pop(0))
        return respond(main_steps.pop(0) if len(main_steps) > 1 else main_steps[0])(request, body)

    fake.on("POST", "/chat/completions", handle)
    project = make_project(agent_client, shop_repo)
    created = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "find the coupon bug", "mode": "plan"}).json()
    final = wait_idle(agent_client, created["id"])
    assert final["status"] == "idle", final

    # The explorer only has read-only tools, and has no explore tool of its own (one level of nesting).
    offered = {t["function"]["name"] for t in explorer_bodies[0]["tools"]}
    assert offered == set(subagent.EXPLORE_TOOL_NAMES)
    # Its edit attempt was refused inside its own context; the grep result reached it.
    last = explorer_bodies[-1]["messages"]
    tool_texts = [m["content"] for m in last if m["role"] == "tool"]
    assert any("shop/orders.py" in t for t in tool_texts)
    assert any("round(total, 2)" in t for t in tool_texts), "the explorer read the file"
    assert any("no tool called 'edit_file'" in t for t in tool_texts)

    # The main agent sees only the report, not the explorer's reads.
    main_requests = [b for _r, b in fake.requests if not _is_explorer(b)]
    tool_messages = [m for m in main_requests[-1]["messages"] if m["role"] == "tool"]
    assert len(tool_messages) == 1
    assert tool_messages[0]["content"].startswith("The discount is applied twice in shop/orders.py:14-15")
    assert "round(total, 2)" not in json.dumps(main_requests[-1]["messages"]), "file bodies the explorer read stay out"

    kinds = [(e["type"], e["data"].get("parentCallId")) for e in events(agent_client, created["id"])]
    parent = next(e["data"]["callId"] for e in events(agent_client, created["id"]) if e["type"] == "tool.start" and e["data"]["name"] == "explore")
    assert ("subagent.start", parent) in kinds and ("subagent.end", parent) in kinds
    assert sum(1 for k, p in kinds if k == "subagent.tool.start" and p == parent) == 2, "the refused call never started"
    session = agent_client.get(f"/api/sessions/{created['id']}").json()
    assert session["inputTokens"] >= 3 * 12, "the explorer's tokens count towards the session"


def test_explore_budget_forces_a_report(agent_client, fake, shop_repo, monkeypatch):
    monkeypatch.setattr(subagent, "MAX_CALLS", 3)
    explorer_bodies: list[dict] = []
    main_steps = [tool_stream([("explore", {"task": "map everything"})]), text_stream("ok")]

    def handle(request, body):
        if _is_explorer(body):
            explorer_bodies.append(body)
            if not body.get("tools"):
                return httpx.Response(200, json=openai_reply("Partial report: only looked at shop/."))
            return httpx.Response(200, json=openai_reply("", tool_calls=[_call("list_dir", {"path": "shop", "depth": len(explorer_bodies)})]))
        return respond(main_steps.pop(0) if len(main_steps) > 1 else main_steps[0])(request, body)

    fake.on("POST", "/chat/completions", handle)
    project = make_project(agent_client, shop_repo)
    created = agent_client.post(f"/api/projects/{project['id']}/sessions", json={"message": "explore"}).json()
    wait_idle(agent_client, created["id"])
    assert len(explorer_bodies) == 4, "three tool calls, then one final call without tools"
    assert "used your tool budget" in explorer_bodies[-1]["messages"][-1]["content"]
    end = next(e for e in events(agent_client, created["id"]) if e["type"] == "subagent.end")
    assert end["data"]["toolCalls"] == 3 and end["data"]["report"] == "Partial report: only looked at shop/."
