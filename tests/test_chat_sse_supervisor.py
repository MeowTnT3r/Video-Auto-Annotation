"""Supervisor-backed SSE contract tests at the FastAPI TestClient seam."""

import json

from fastapi.testclient import TestClient

from web.backend.app import app
from web.backend.routes.chat import get_agent_service
from web.backend.services.agent import (
    ToolCall,
    build_supervisor_agent_service,
    create_agent_checkpointer,
)

from .chat_fakes import ScriptedSupervisorModel, StubToolSet


class FailingClassifierSupervisorModel(ScriptedSupervisorModel):
    """Fail at the first Provider call made by the production Supervisor graph."""

    def classify(self, prompt: str) -> str:
        raise ConnectionError("supervisor provider unavailable")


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


def test_supervisor_model_failure_is_a_structured_chinese_sse_error() -> None:
    service = build_supervisor_agent_service(
        FailingClassifierSupervisorModel(), StubToolSet()
    )
    app.dependency_overrides[get_agent_service] = lambda: service
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.post(
                "/api/chat",
                json={"message": "你好", "thread_id": "thread-model-error"},
            )
    finally:
        app.dependency_overrides.pop(get_agent_service, None)

    assert response.status_code == 200
    assert _parse_sse(response) == [
        (
            "error",
            {
                "thread_id": "thread-model-error",
                "sequence": 1,
                "code": "chat_model_unavailable",
                "message": "对话 Provider 暂时不可用，请稍后重试。",
            },
        ),
        ("done", {"thread_id": "thread-model-error", "sequence": 2}),
    ]


def test_supervisor_tool_failure_is_a_distinct_structured_sse_error(tmp_path) -> None:
    model = ScriptedSupervisorModel(
        routes=["task", "chat"],
        tool_calls=[
            [ToolCall("get_task", {"task_id": 999})],
            [],
        ],
        answers=[
            ["任务 999 不存在，请确认任务编号后重试。"],
            ["已恢复，可以继续对话。"],
        ],
    )
    tools = StubToolSet(
        {"get_task": {"ok": False, "error": "任务 999 不存在。"}}
    )
    checkpointer = create_agent_checkpointer(tmp_path / "tool-error.db")
    service = build_supervisor_agent_service(
        model, tools, checkpointer=checkpointer.saver
    )
    app.dependency_overrides[get_agent_service] = lambda: service
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/chat",
                json={"message": "查询任务 999", "thread_id": "thread-tool-error"},
            )
            retried = client.post(
                "/api/chat",
                json={"message": "换个问题", "thread_id": "thread-tool-error"},
            )
    finally:
        app.dependency_overrides.pop(get_agent_service, None)
        checkpointer.close()

    assert response.status_code == 200
    assert _parse_sse(response) == [
        (
            "tool_call_start",
            {
                "thread_id": "thread-tool-error",
                "sequence": 1,
                "name": "get_task",
                "arguments": {"task_id": 999},
            },
        ),
        (
            "tool_call_result",
            {
                "thread_id": "thread-tool-error",
                "sequence": 2,
                "name": "get_task",
                "result": {"ok": False, "error": "任务 999 不存在。"},
            },
        ),
        (
            "error",
            {
                "thread_id": "thread-tool-error",
                "sequence": 3,
                "code": "tool_failure",
                "message": "任务 999 不存在。",
            },
        ),
        (
            "text_delta",
            {
                "thread_id": "thread-tool-error",
                "sequence": 4,
                "delta": "任务 999 不存在，请确认任务编号后重试。",
            },
        ),
        ("done", {"thread_id": "thread-tool-error", "sequence": 5}),
    ]
    assert _parse_sse(retried) == [
        (
            "text_delta",
            {
                "thread_id": "thread-tool-error",
                "sequence": 1,
                "delta": "已恢复，可以继续对话。",
            },
        ),
        ("done", {"thread_id": "thread-tool-error", "sequence": 2}),
    ]
