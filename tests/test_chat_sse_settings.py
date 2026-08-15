"""SSE contract tests for the settings/tag sub-agent."""

from web.backend.services.agent import ToolCall, build_supervisor_agent_service

from .chat_fakes import ScriptedSupervisorModel, StubToolSet


def test_chat_sse_streams_masked_provider_status_without_secret(agent_client, parse_sse) -> None:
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
    with agent_client(service) as client:
        with client.stream(
            "POST",
            "/api/chat",
            json={"message": "查看 Provider 配置", "thread_id": "thread-settings-sse"},
        ) as response:
            raw_response = response.read().decode()

    events = parse_sse(raw_response)
    assert response.status_code == 200
    assert [name for name, _payload in events] == [
        "tool_call_start",
        "tool_call_result",
        "text_delta",
        "final_answer",
        "done",
    ]
    assert events[3][1]["text"] == events[2][1]["delta"]
    assert events[3][1]["run_id"]
    assert events[0][1]["arguments"] == {"api_key": "***"}
    assert events[1][1]["result"]["data"]["visual"]["presets"][0]["api_key"] == "***"
    assert events[1][1]["result"]["data"]["chat"]["api_key"] == "***"
    assert 'api_key":"***' in raw_response
    assert secret not in raw_response
    assert secret not in model.stream_prompts[0]
