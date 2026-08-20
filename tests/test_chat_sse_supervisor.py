"""Supervisor-backed SSE contract tests at the FastAPI TestClient seam."""

import asyncio
import time
from threading import Event, Thread
from unittest.mock import ANY

from sqlalchemy.orm import Session, sessionmaker

from web.backend.models import Task
from web.backend.routes import chat as chat_route
from web.backend.schemas import ChatRequest
from web.backend.services.agent import (
    TaskToolSet,
    ToolCall,
    build_supervisor_agent_service,
    create_agent_checkpointer,
)

from .chat_fakes import ScriptedSupervisorModel, StubToolSet


class FailingClassifierSupervisorModel(ScriptedSupervisorModel):
    """Fail at the first Provider call made by the production Supervisor graph."""

    def classify(self, prompt: str) -> str:
        raise ConnectionError("supervisor provider unavailable")


class AtomicCommitSession(Session):
    """Pause a real task-tool Session inside its non-interruptible commit."""

    started = Event()
    release = Event()
    closed = Event()

    def commit(self) -> None:
        self.started.set()
        assert self.release.wait(timeout=5), "test did not release atomic commit"
        super().commit()

    def close(self) -> None:
        self.closed.set()
        super().close()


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


def test_cancel_waits_for_started_atomic_tool_and_reports_its_write_before_done(
    agent_client, parse_sse, db_session
) -> None:
    AtomicCommitSession.started = Event()
    AtomicCommitSession.release = Event()
    AtomicCommitSession.closed = Event()
    model = ScriptedSupervisorModel(
        routes=["task"],
        tool_calls=[[ToolCall("create_task", {"name": "竞态任务"})]],
    )
    factory = sessionmaker(bind=db_session.get_bind(), class_=AtomicCommitSession)
    tools = TaskToolSet(session_factory=factory)
    service = build_supervisor_agent_service(model, tools)
    response_box = []

    with agent_client(service) as client:
        request_thread = Thread(
            target=lambda: response_box.append(
                client.post(
                    "/api/chat",
                    json={"message": "创建任务", "thread_id": "thread-atomic-tool"},
                )
            )
        )
        request_thread.start()
        assert AtomicCommitSession.started.wait(timeout=5)
        cancelled = client.post("/api/chat/cancel", json={"thread_id": "thread-atomic-tool"})

        request_thread.join(timeout=0.1)
        assert request_thread.is_alive(), "terminal event preceded the atomic tool write"
        assert AtomicCommitSession.closed.is_set() is False

        AtomicCommitSession.release.set()
        request_thread.join(timeout=5)

    assert cancelled.json()["cancelled"] is True
    assert AtomicCommitSession.closed.is_set() is True
    assert not request_thread.is_alive()
    assert db_session.query(Task).filter(Task.name == "竞态任务").count() == 1
    events = parse_sse(response_box[0])
    assert [name for name, _payload in events] == [
        "tool_call_start",
        "tool_call_result",
        "done",
    ]
    assert events[1][1]["completed_during_cancellation"] is True
    assert events[2][1]["reason"] == "cancelled"


def test_client_disconnect_during_real_task_tool_commit_closes_owned_session(
    db_session, tmp_path
) -> None:
    AtomicCommitSession.started = Event()
    AtomicCommitSession.release = Event()
    AtomicCommitSession.closed = Event()
    factory = sessionmaker(bind=db_session.get_bind(), class_=AtomicCommitSession)
    model = ScriptedSupervisorModel(
        routes=["task"],
        tool_calls=[[ToolCall("create_task", {"name": "断开任务"})]],
    )
    service = build_supervisor_agent_service(model, TaskToolSet(session_factory=factory))
    runs = chat_route.AgentRunRegistry()
    replays = chat_route.ChatRunReplayStore(tmp_path / "tool-disconnect.db")
    run_id = "55555555-5555-4555-8555-555555555555"
    response = chat_route.chat(
        ChatRequest(
            message="创建后断开",
            thread_id="thread-tool-disconnect",
            run_id=run_id,
        ),
        service=service,
        runs=runs,
        replays=replays,
    )

    async def disconnect_after_tool_enters_commit() -> None:
        async def receive():
            entered_commit = await asyncio.to_thread(AtomicCommitSession.started.wait, 5)
            assert entered_commit
            return {"type": "http.disconnect"}

        async def send(message):
            return None

        async def release_commit() -> None:
            entered_commit = await asyncio.to_thread(AtomicCommitSession.started.wait, 5)
            assert entered_commit
            await asyncio.sleep(0.05)
            AtomicCommitSession.release.set()

        release_task = asyncio.create_task(release_commit())
        try:
            await response(
                {"type": "http", "asgi": {"spec_version": "2.3"}},
                receive,
                send,
            )
        finally:
            await release_task

    try:
        asyncio.run(disconnect_after_tool_enters_commit())
        assert AtomicCommitSession.closed.is_set()
        deadline = time.monotonic() + 5
        while True:
            try:
                replay = replays.claim(
                    "thread-tool-disconnect",
                    run_id,
                    "创建后断开",
                )
            except ValueError:
                if time.monotonic() >= deadline:
                    raise AssertionError("disconnected run did not persist its replay in time")
                time.sleep(0.01)
                continue
            break
        assert replay is not None
    finally:
        AtomicCommitSession.release.set()
        replays.close()
        runs.close()

    assert runs.cancel("thread-tool-disconnect") is False
    assert db_session.query(Task).filter(Task.name == "断开任务").count() == 1
