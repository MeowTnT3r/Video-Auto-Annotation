"""Supervisor-backed SSE contract tests at the FastAPI TestClient seam."""

import json

from fastapi.testclient import TestClient

from web.backend.app import app
from web.backend.routes.chat import get_agent_service
from web.backend.services.agent import ToolCall, build_supervisor_agent_service

from .chat_fakes import ScriptedSupervisorModel, StubToolSet


def _parse_sse(response) -> list[tuple[str, dict]]:
    events = []
    event_name = None
    for line in response.iter_lines():
        if line.startswith("event: "):
            event_name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            assert event_name is not None
            events.append((event_name, json.loads(line.removeprefix("data: "))))
    return events


def test_chat_sse_emits_tool_events_between_text_and_done() -> None:
    model = ScriptedSupervisorModel(
        routes=["task"],
        tool_calls=[
            [ToolCall("create_task", {"name": "巡检"})],
            [],
        ],
        answers=[["已创建任务。"]],
    )
    tools = StubToolSet(
        {"create_task": {"ok": True, "data": {"task_id": 7, "name": "巡检"}}}
    )
    service = build_supervisor_agent_service(model, tools)
    app.dependency_overrides[get_agent_service] = lambda: service
    try:
        with TestClient(app) as client:
            with client.stream(
                "POST",
                "/api/chat",
                json={"message": "创建一个巡检任务", "thread_id": "thread-sse"},
            ) as response:
                events = _parse_sse(response)
    finally:
        app.dependency_overrides.pop(get_agent_service, None)

    assert response.status_code == 200
    assert events == [
        (
            "tool_call_start",
            {
                "thread_id": "thread-sse",
                "sequence": 1,
                "name": "create_task",
                "arguments": {"name": "巡检"},
            },
        ),
        (
            "tool_call_result",
            {
                "thread_id": "thread-sse",
                "sequence": 2,
                "name": "create_task",
                "result": {"ok": True, "data": {"task_id": 7, "name": "巡检"}},
            },
        ),
        (
            "text_delta",
            {"thread_id": "thread-sse", "sequence": 3, "delta": "已创建任务。"},
        ),
        ("done", {"thread_id": "thread-sse", "sequence": 4}),
    ]


def test_chat_sse_still_streams_plain_chat_deltas() -> None:
    model = ScriptedSupervisorModel(routes=["chat"], answers=[["你", "好"]])
    service = build_supervisor_agent_service(model, StubToolSet())
    app.dependency_overrides[get_agent_service] = lambda: service
    try:
        with TestClient(app) as client:
            with client.stream(
                "POST",
                "/api/chat",
                json={"message": "打招呼", "thread_id": "thread-plain"},
            ) as response:
                events = _parse_sse(response)
    finally:
        app.dependency_overrides.pop(get_agent_service, None)

    assert events == [
        (
            "text_delta",
            {"thread_id": "thread-plain", "sequence": 1, "delta": "你"},
        ),
        (
            "text_delta",
            {"thread_id": "thread-plain", "sequence": 2, "delta": "好"},
        ),
        ("done", {"thread_id": "thread-plain", "sequence": 3}),
    ]
