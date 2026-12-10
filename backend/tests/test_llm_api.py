import asyncio
import json
import socket

import httpx
import pytest

from app.llm.adapters.base import set_transport_override
from tests.llm_fakes import FakeProvider, openai_reply, openai_stream


@pytest.fixture()
def fake(monkeypatch):
    provider = FakeProvider()
    set_transport_override(provider.transport())
    # No real DNS in tests: every host resolves to a public documentation address.
    monkeypatch.setattr(
        "app.llm.net.socket.getaddrinfo", lambda host, port: [(socket.AF_INET, 0, 0, "", ("203.0.113.10", 0))]
    )
    monkeypatch.setattr("app.llm.gateway._backoff", lambda attempt: 0)
    yield provider
    set_transport_override(None)


def _models_list(*ids):
    return {"data": [{"id": i, "context_window": 131072} for i in ids]}


def create_openai(client, key="sk-test-1234567890", name=None):
    response = client.post("/api/llm/providers", json={"preset": "openai", "apiKey": key, "name": name})
    assert response.status_code == 201, response.text
    return response.json()


def add_enabled_model(client, provider_id, model_id):
    response = client.post(f"/api/llm/providers/{provider_id}/models", json={"modelId": model_id})
    assert response.status_code == 201, response.text
    return response.json()


# ---------------------------------------------------------------- providers


def test_presets_listed(admin_client):
    ids = {p["id"] for p in admin_client.get("/api/llm/presets").json()}
    assert {"openai", "anthropic", "gemini", "groq", "ollama", "lmstudio", "azure", "custom"} <= ids


def test_provider_api_key_is_never_returned(admin_client, fake):
    created = create_openai(admin_client)
    assert created["hasApiKey"] is True
    assert created["apiKeyHint"] == "sk-…7890"
    listing = admin_client.get("/api/llm/providers").text
    assert "sk-test-1234567890" not in listing
    assert "sk-test-1234567890" not in admin_client.get(f"/api/llm/providers/{created['id']}").text


def test_cloud_provider_requires_key(admin_client, fake):
    response = admin_client.post("/api/llm/providers", json={"preset": "openai"})
    assert response.status_code == 400


def test_local_provider_without_key_and_custom_url(admin_client, fake):
    response = admin_client.post(
        "/api/llm/providers", json={"preset": "ollama", "baseUrl": "http://192.168.1.20:11434/v1/"}
    )
    assert response.status_code == 201
    assert response.json()["baseUrl"] == "http://192.168.1.20:11434/v1"
    assert response.json()["hasApiKey"] is False


def test_metadata_address_is_blocked(admin_client, fake):
    response = admin_client.post("/api/llm/providers", json={"preset": "custom", "baseUrl": "http://169.254.169.254/v1"})
    assert response.status_code == 400
    assert "metadata" in response.json()["detail"]["message"]


def test_fixed_preset_url_cannot_be_changed(admin_client, fake):
    created = create_openai(admin_client)
    response = admin_client.patch(f"/api/llm/providers/{created['id']}", json={"baseUrl": "https://evil.test/v1"})
    assert response.status_code == 400


def test_auth_headers_not_allowed_in_custom_headers(admin_client, fake):
    response = admin_client.post(
        "/api/llm/providers",
        json={"preset": "custom", "baseUrl": "https://gw.test/v1", "settings": {"headers": {"Authorization": "x"}}},
    )
    assert response.status_code == 400


def test_replace_key_and_delete_provider(admin_client, fake):
    created = create_openai(admin_client)
    updated = admin_client.patch(f"/api/llm/providers/{created['id']}", json={"apiKey": "sk-new-key-abcdef"}).json()
    assert updated["apiKeyHint"] == "sk-…cdef"
    assert admin_client.patch(f"/api/llm/providers/{created['id']}", json={"apiKey": ""}).status_code == 400
    assert admin_client.delete(f"/api/llm/providers/{created['id']}").status_code == 204
    assert admin_client.get("/api/llm/providers").json() == []


def test_test_connection_lists_models_disabled_by_default(admin_client, fake):
    fake.json("GET", "/models", _models_list("gpt-a", "gpt-b"))
    created = create_openai(admin_client)

    result = admin_client.post(f"/api/llm/providers/{created['id']}/test").json()
    assert result["ok"] is True
    assert result["modelsAdded"] == 2
    assert result["steps"][0]["name"] == "List models"

    models = admin_client.get(f"/api/llm/providers/{created['id']}/models").json()
    assert {m["modelId"]: m["enabled"] for m in models} == {"gpt-a": False, "gpt-b": False}
    assert models[0]["contextWindow"] == 131072

    # Enabling one and testing again also pings it.
    admin_client.post(f"/api/llm/providers/{created['id']}/models/enable", json={"modelIds": [models[0]["id"]]})
    fake.json("POST", "/chat/completions", openai_reply("pong"))
    again = admin_client.post(f"/api/llm/providers/{created['id']}/test").json()
    assert again["steps"][1]["ok"] is True
    assert '"pong"' in again["steps"][1]["detail"]


def test_test_connection_reports_bad_key_with_hint(admin_client, fake):
    fake.json("GET", "/models", {"error": {"message": "Incorrect API key"}}, status=401)
    created = create_openai(admin_client)
    result = admin_client.post(f"/api/llm/providers/{created['id']}/test").json()
    assert result["ok"] is False
    assert "API key" in result["steps"][0]["detail"]
    provider = admin_client.get(f"/api/llm/providers/{created['id']}").json()
    assert provider["lastTestOk"] is False


def test_probe_detects_tool_support(admin_client, fake):
    created = create_openai(admin_client)
    model = add_enabled_model(admin_client, created["id"], "gpt-tools")

    def chat(_request, body):
        if body.get("stream"):
            return httpx.Response(200, content=openai_stream(["po", "ng"]))
        if body.get("tools"):
            return httpx.Response(
                200,
                json=openai_reply(
                    "", tool_calls=[{"id": "1", "function": {"name": "report_status", "arguments": '{"status":"ready"}'}}]
                ),
            )
        return httpx.Response(200, json=openai_reply("pong"))

    fake.on("POST", "/chat/completions", chat)
    result = admin_client.post(f"/api/llm/models/{model['id']}/probe").json()
    assert result["ok"] is True
    assert result["model"]["supportsTools"] is True
    assert result["model"]["supportsStreaming"] is True
    assert [s["name"] for s in result["steps"]] == ["Reply", "Streaming", "Tool calling"]


def test_probe_marks_no_tool_support_when_model_answers_in_text(admin_client, fake):
    created = create_openai(admin_client)
    model = add_enabled_model(admin_client, created["id"], "small-local")
    fake.on(
        "POST",
        "/chat/completions",
        lambda _r, body: httpx.Response(200, content=openai_stream(["ok"]))
        if body.get("stream")
        else httpx.Response(200, json=openai_reply("I would call report_status.")),
    )
    result = admin_client.post(f"/api/llm/models/{model['id']}/probe").json()
    assert result["model"]["supportsTools"] is False
    assert "text-based tool format" in result["steps"][2]["detail"]


# ---------------------------------------------------------------- roles & gateway


def test_role_assignment_validation(admin_client, fake):
    created = create_openai(admin_client)
    model = add_enabled_model(admin_client, created["id"], "gpt-main")
    assert admin_client.put("/api/llm/roles/bogus", json={"modelIds": [model["id"]]}).status_code == 400
    assert admin_client.put("/api/llm/roles/main", json={"modelIds": [model["id"], model["id"]]}).status_code == 400

    admin_client.patch(f"/api/llm/models/{model['id']}", json={"enabled": False})
    assert admin_client.put("/api/llm/roles/main", json={"modelIds": [model["id"]]}).status_code == 400

    admin_client.patch(f"/api/llm/models/{model['id']}", json={"enabled": True})
    roles = admin_client.put("/api/llm/roles/main", json={"modelIds": [model["id"]]}).json()
    assert roles["assignments"]["main"][0]["modelId"] == "gpt-main"


def _sse_events(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


def test_gateway_falls_back_to_next_model_and_records_usage(admin_client, fake):
    primary = create_openai(admin_client, name="Primary")
    primary_model = add_enabled_model(admin_client, primary["id"], "bad-model")
    backup_model = add_enabled_model(admin_client, primary["id"], "good-model")
    admin_client.put("/api/llm/roles/main", json={"modelIds": [primary_model["id"], backup_model["id"]]})

    def chat(_request, body):
        if body["model"] == "bad-model":
            return httpx.Response(404, json={"error": {"message": "model not found"}})
        return httpx.Response(200, content=openai_stream(["Hello", " world"]))

    fake.on("POST", "/chat/completions", chat)
    response = admin_client.post("/api/llm/playground", json={"prompt": "hi"})
    events = _sse_events(response.text)

    kinds = [kind for kind, _ in events]
    assert kinds[0] == "fallback"
    assert "".join(data["text"] for kind, data in events if kind == "text") == "Hello world"
    assert events[-1][0] == "done"
    assert events[-1][1]["model"] == "good-model"
    assert events[-1][1]["inputTokens"] == 10

    usage = admin_client.get("/api/llm/usage").json()["models"]
    by_model = {row["model"]: row for row in usage}
    assert by_model["bad-model"]["successfulCalls"] == 0
    assert by_model["good-model"]["successfulCalls"] == 1


def test_gateway_retries_transient_errors_then_succeeds(admin_client, fake):
    created = create_openai(admin_client)
    model = add_enabled_model(admin_client, created["id"], "flaky")
    admin_client.put("/api/llm/roles/main", json={"modelIds": [model["id"]]})
    fake.on(
        "POST",
        "/chat/completions",
        lambda _r, _b: httpx.Response(429, json={"error": "slow down"}),
        lambda _r, _b: httpx.Response(200, json=openai_reply("finally")),
    )

    from app.llm import gateway
    from app.llm.types import ChatRequest, Message

    result = asyncio.run(gateway.chat(ChatRequest(messages=[Message.user("x")]), role="main"))
    assert result.content == "finally"
    assert len(fake.requests) == 2


def test_gateway_does_not_fall_back_after_streaming_started(admin_client, fake):
    created = create_openai(admin_client)
    first = add_enabled_model(admin_client, created["id"], "first")
    second = add_enabled_model(admin_client, created["id"], "second")
    admin_client.put("/api/llm/roles/main", json={"modelIds": [first["id"], second["id"]]})

    def broken_stream(_request, body):
        payload = b'data: {"choices":[{"index":0,"delta":{"content":"partial"}}]}\n\ndata: {"error":"boom"}\n\n'
        return httpx.Response(200, content=payload)

    fake.on("POST", "/chat/completions", broken_stream)
    events = _sse_events(admin_client.post("/api/llm/playground", json={"prompt": "hi"}).text)
    assert events[-1][0] == "error"
    assert all(body["model"] == "first" for _req, body in fake.requests)


def test_playground_without_configured_role_explains(admin_client, fake):
    events = _sse_events(admin_client.post("/api/llm/playground", json={"prompt": "hi"}).text)
    assert events[-1][0] == "error"
    assert "Settings" in events[-1][1]["message"]


def test_cost_from_model_prices(admin_client, fake):
    created = create_openai(admin_client)
    model = add_enabled_model(admin_client, created["id"], "priced")
    admin_client.patch(f"/api/llm/models/{model['id']}", json={"inputPricePerMtok": 2.0, "outputPricePerMtok": 10.0})
    fake.json("POST", "/chat/completions", openai_reply("ok", usage=(1_000_000, 100_000)))

    from app.llm import gateway
    from app.llm.types import ChatRequest, Message

    result = asyncio.run(gateway.chat(ChatRequest(messages=[Message.user("x")]), model_ref=model["id"]))
    assert result.cost_usd == pytest.approx(3.0)


def test_non_admin_routes_require_login(client):
    assert client.get("/api/llm/providers").status_code == 401
    assert client.post("/api/llm/providers", json={"preset": "openai"}).status_code == 401


def test_fast_role_falls_back_to_main_chain(admin_client, fake):
    from app.llm.gateway import load_targets

    created = create_openai(admin_client)
    model = add_enabled_model(admin_client, created["id"], "main-model")
    admin_client.put("/api/llm/roles/main", json={"modelIds": [model["id"]]})
    assert [t.model_id for t in load_targets(role="fast")] == ["main-model"]
