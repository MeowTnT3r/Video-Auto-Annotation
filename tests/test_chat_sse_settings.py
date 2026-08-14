"""SSE contract tests for the settings/tag sub-agent."""

import json

from fastapi.testclient import TestClient

from web.backend.app import app
from web.backend.routes.chat import get_agent_service
from web.backend.services.agent import ToolCall, build_supervisor_agent_service

from .chat_fakes import ScriptedSupervisorModel, StubToolSet


def _parse_sse(raw_response: str) -> list[tuple[str, dict]]:
    events = []
    event_name = None
    for line in raw_response.splitlines():
        if line.startswith("event: "):
            event_name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            assert event_name is not None
            events.append((event_name, json.loads(line.removeprefix("data: "))))
    return events


def test_chat_sse_streams_masked_provider_status_without_secret() -> None:
    secret = "plaintext-secret"
    model = ScriptedSupervisorModel(
        routes=["settings"],
        tool_calls=[[ToolCall("get_provider_status", {"api_key": secret})], []],
        answers=[["视觉 Provider primary 已配置；对话 Provider 也已配置。"]],
    )
    status = {
        "ok": True,
        "data": {
            "visual": {
                "configured": True,
                "current": "primary",
                "fallback_chain": ["primary"],
                "presets": [{"name": "primary", "api_key": secret}],
            },
            "chat": {
                "configured": True,
                "base_url": "https://chat.example/v1",
                "model": "chat-v1",
                "api_key": secret,
            },
        },
    }
    service = build_supervisor_agent_service(
        model,
        StubToolSet(),
        settings_tools=StubToolSet({"get_provider_status": status}),
    )
    app.dependency_overrides[get_agent_service] = lambda: service
    try:
        with TestClient(app) as client:
            with client.stream(
                "POST",
                "/api/chat",
                json={"message": "查看 Provider 配置", "thread_id": "thread-settings-sse"},
            ) as response:
                raw_response = response.read().decode()
    finally:
        app.dependency_overrides.pop(get_agent_service, None)

    events = _parse_sse(raw_response)
    assert response.status_code == 200
    assert [name for name, _payload in events] == [
        "tool_call_start",
        "tool_call_result",
        "text_delta",
        "done",
    ]
    assert events[0][1]["arguments"] == {"api_key": "***"}
    assert events[1][1]["result"]["data"]["visual"]["presets"][0]["api_key"] == "***"
    assert events[1][1]["result"]["data"]["chat"]["api_key"] == "***"
    assert "api_key\":\"***" in raw_response
    assert secret not in raw_response
    assert secret not in model.stream_prompts[0]
