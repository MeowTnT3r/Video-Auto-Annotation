"""Supervisor-backed SSE contract tests at the FastAPI TestClient seam."""

from unittest.mock import ANY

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


def test_chat_sse_emits_tool_events_between_text_and_done(agent_client, parse_sse) -> None:
    model = ScriptedSupervisorModel(
        routes=["task"],
        tool_calls=[
            [ToolCall("create_task", {"name": "巡检"})],
            [],
        ],
        answers=[["已创建任务。"]],
    )
    tools = StubToolSet({"create_task": {"ok": True, "data": {"task_id": 7, "name": "巡检"}}})
    service = build_supervisor_agent_service(model, tools)
    with agent_client(service) as client:
        with client.stream(
            "POST",
            "/api/chat",
            json={"message": "创建一个巡检任务", "thread_id": "thread-sse"},
        ) as response:
            events = parse_sse(response)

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
        (
            "final_answer",
            {
                "thread_id": "thread-sse",
                "run_id": ANY,
                "sequence": 4,
                "text": "已创建任务。",
            },
        ),
        ("done", {"thread_id": "thread-sse", "sequence": 5}),
    ]


def test_chat_sse_still_streams_plain_chat_deltas(agent_client, parse_sse) -> None:
    model = ScriptedSupervisorModel(routes=["chat"], answers=[["你", "好"]])
    service = build_supervisor_agent_service(model, StubToolSet())
    with agent_client(service) as client:
        with client.stream(
            "POST",
            "/api/chat",
            json={"message": "打招呼", "thread_id": "thread-plain"},
        ) as response:
            events = parse_sse(response)

    assert events == [
        (
            "text_delta",
            {"thread_id": "thread-plain", "sequence": 1, "delta": "你"},
        ),
        (
            "text_delta",
            {"thread_id": "thread-plain", "sequence": 2, "delta": "好"},
        ),
        (
            "final_answer",
            {
                "thread_id": "thread-plain",
                "run_id": ANY,
                "sequence": 3,
                "text": "你好",
            },
        ),
        ("done", {"thread_id": "thread-plain", "sequence": 4}),
    ]


def test_supervisor_model_failure_is_a_structured_chinese_sse_error(
    agent_client, parse_sse
) -> None:
    service = build_supervisor_agent_service(FailingClassifierSupervisorModel(), StubToolSet())
    with agent_client(service, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/chat",
            json={"message": "你好", "thread_id": "thread-model-error"},
        )

    assert response.status_code == 200
    assert parse_sse(response) == [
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


def test_supervisor_tool_failure_is_a_distinct_structured_sse_error(
    tmp_path, agent_client, parse_sse
) -> None:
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
    tools = StubToolSet({"get_task": {"ok": False, "error": "任务 999 不存在。"}})
    checkpointer = create_agent_checkpointer(tmp_path / "tool-error.db")
    service = build_supervisor_agent_service(model, tools, checkpointer=checkpointer.saver)
    try:
        with agent_client(service) as client:
            response = client.post(
                "/api/chat",
                json={"message": "查询任务 999", "thread_id": "thread-tool-error"},
            )
            retried = client.post(
                "/api/chat",
                json={"message": "换个问题", "thread_id": "thread-tool-error"},
            )
    finally:
        checkpointer.close()

    assert response.status_code == 200
    assert parse_sse(response) == [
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
    assert parse_sse(retried) == [
        (
            "text_delta",
            {
                "thread_id": "thread-tool-error",
                "sequence": 1,
                "delta": "已恢复，可以继续对话。",
            },
        ),
        (
            "final_answer",
            {
                "thread_id": "thread-tool-error",
                "run_id": ANY,
                "sequence": 2,
                "text": "已恢复，可以继续对话。",
            },
        ),
        ("done", {"thread_id": "thread-tool-error", "sequence": 3}),
    ]
