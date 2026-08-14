"""Settings/tag sub-agent tests at the public graph boundary."""

from web.backend.services.agent import ToolCall, build_supervisor_agent_service

from .chat_fakes import ScriptedSupervisorModel, StubToolSet


def test_supervisor_routes_tag_request_to_settings_tools() -> None:
    model = ScriptedSupervisorModel(
        routes=["settings"],
        tool_calls=[
            [ToolCall("list_tags", {"active_only": True})],
            [],
        ],
        answers=[["当前启用的标签有：夜间、交通。"]],
    )
    settings_tools = StubToolSet(
        {
            "list_tags": {
                "ok": True,
                "data": {
                    "total": 2,
                    "tags": [
                        {"id": 1, "name": "夜间", "value": "night", "is_active": True},
                        {"id": 2, "name": "交通", "value": "traffic", "is_active": True},
                    ],
                },
            }
        }
    )
    service = build_supervisor_agent_service(
        model,
        StubToolSet(),
        settings_tools=settings_tools,
    )

    items = list(service.stream_reply("列出当前启用的标签", "thread-settings"))

    assert items == [
        {
            "type": "tool_call_start",
            "name": "list_tags",
            "arguments": {"active_only": True},
        },
        {
            "type": "tool_call_result",
            "name": "list_tags",
            "result": settings_tools._results["list_tags"],
        },
        "当前启用的标签有：夜间、交通。",
    ]
    assert settings_tools.calls == [("list_tags", {"active_only": True})]
