"""Public SSE conversation contract tests."""

import json
from threading import Event, Thread

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from web.backend.app import app
from web.backend.database import Base, get_db
from web.backend.services.agent import build_agent_service
from web.backend.services.agent import create_agent_checkpointer
from web.backend.routes.chat import get_agent_service

from .chat_fakes import ScriptedStreamingChatModel


class PausingStreamingChatModel:
    """Pause after the first delta so another request can cancel the run."""

    def __init__(self) -> None:
        self.paused = Event()
        self.resume = Event()

    def stream(self, prompt: str):
        yield "第一段"
        self.paused.set()
        assert self.resume.wait(timeout=5), "test did not release the model stream"
        yield "不应出现"


class FailingOnceStreamingChatModel:
    """Simulate one Provider connectivity failure followed by recovery."""

    def __init__(self) -> None:
        self.calls = 0

    def stream(self, prompt: str):
        self.calls += 1
        if self.calls == 1:
            raise ConnectionError("provider connection refused")
        yield "重试成功"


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


def test_chat_streams_text_deltas_then_done_for_caller_thread() -> None:
    service = build_agent_service(ScriptedStreamingChatModel(["你", "好"]))
    app.dependency_overrides[get_agent_service] = lambda: service
    try:
        with TestClient(app) as client:
            with client.stream(
                "POST",
                "/api/chat",
                json={"message": "请打招呼", "thread_id": "thread-fixed"},
            ) as response:
                events = _parse_sse(response)
    finally:
        app.dependency_overrides.pop(get_agent_service, None)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert events == [
        (
            "text_delta",
            {"thread_id": "thread-fixed", "sequence": 1, "delta": "你"},
        ),
        (
            "text_delta",
            {"thread_id": "thread-fixed", "sequence": 2, "delta": "好"},
        ),
        ("done", {"thread_id": "thread-fixed", "sequence": 3}),
    ]


def test_chat_reports_missing_model_config_and_generates_thread_id() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    testing_session = sessionmaker(bind=engine)

    def override_get_db():
        db = testing_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            response = client.post("/api/chat", json={"message": "你好"})
            events = _parse_sse(response)
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()

    error_name, error = events[0]
    done_name, done = events[1]
    assert response.status_code == 200
    assert error_name == "error"
    assert error["code"] == "chat_model_unavailable"
    assert "对话 Provider 配置缺失" in error["message"]
    assert error["thread_id"]
    assert error["sequence"] == 1
    assert done_name == "done"
    assert done == {"thread_id": error["thread_id"], "sequence": 2}


def test_chat_cancel_stops_active_thread_and_ends_its_sse_stream(tmp_path) -> None:
    checkpointer = create_agent_checkpointer(tmp_path / "cancel.db")
    remembered_model = ScriptedStreamingChatModel(["已记住"])
    remembered_service = build_agent_service(
        remembered_model, checkpointer=checkpointer.saver
    )
    model = PausingStreamingChatModel()
    service = build_agent_service(model, checkpointer=checkpointer.saver)
    chat_response = []

    try:
        with TestClient(app) as client:
            app.dependency_overrides[get_agent_service] = lambda: remembered_service
            first_response = client.post(
                "/api/chat",
                json={"message": "请记住上文", "thread_id": "thread-cancel"},
            )
            app.dependency_overrides[get_agent_service] = lambda: service
            request_thread = Thread(
                target=lambda: chat_response.append(
                    client.post(
                        "/api/chat",
                        json={"message": "继续生成", "thread_id": "thread-cancel"},
                    )
                )
            )
            request_thread.start()
            assert model.paused.wait(timeout=5), "chat stream did not reach its pause"

            cancel_response = client.post(
                "/api/chat/cancel", json={"thread_id": "thread-cancel"}
            )
            request_thread.join(timeout=1)
            assert not request_thread.is_alive(), "cancelled chat stream did not finish"

            retry_model = ScriptedStreamingChatModel(["取消后继续成功"])
            retry_service = build_agent_service(
                retry_model, checkpointer=checkpointer.saver
            )
            app.dependency_overrides[get_agent_service] = lambda: retry_service
            retry_response = client.post(
                "/api/chat",
                json={"message": "继续", "thread_id": "thread-cancel"},
            )
    finally:
        model.resume.set()
        app.dependency_overrides.pop(get_agent_service, None)
        checkpointer.close()

    assert [name for name, _payload in _parse_sse(first_response)] == [
        "text_delta",
        "done",
    ]
    assert cancel_response.status_code == 200
    assert cancel_response.json() == {
        "thread_id": "thread-cancel",
        "cancelled": True,
    }
    assert len(chat_response) == 1
    assert _parse_sse(chat_response[0]) == [
        (
            "text_delta",
            {"thread_id": "thread-cancel", "sequence": 1, "delta": "第一段"},
        ),
        (
            "done",
            {"thread_id": "thread-cancel", "sequence": 2, "reason": "cancelled"},
        ),
    ]
    assert _parse_sse(retry_response) == [
        (
            "text_delta",
            {
                "thread_id": "thread-cancel",
                "sequence": 1,
                "delta": "取消后继续成功",
            },
        ),
        ("done", {"thread_id": "thread-cancel", "sequence": 2}),
    ]
    assert "请记住上文" in retry_model.prompts[0]
    assert "已记住" in retry_model.prompts[0]


def test_chat_reports_model_connectivity_failure_and_same_thread_can_retry(
    tmp_path,
) -> None:
    checkpointer = create_agent_checkpointer(tmp_path / "model-error.db")
    model = FailingOnceStreamingChatModel()
    service = build_agent_service(model, checkpointer=checkpointer.saver)
    app.dependency_overrides[get_agent_service] = lambda: service

    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            failed = client.post(
                "/api/chat",
                json={"message": "第一次提问", "thread_id": "thread-retry"},
            )
            retried = client.post(
                "/api/chat",
                json={"message": "请重试", "thread_id": "thread-retry"},
            )
    finally:
        app.dependency_overrides.pop(get_agent_service, None)
        checkpointer.close()

    assert failed.status_code == 200
    assert _parse_sse(failed) == [
        (
            "error",
            {
                "thread_id": "thread-retry",
                "sequence": 1,
                "code": "chat_model_unavailable",
                "message": "对话 Provider 暂时不可用，请稍后重试。",
            },
        ),
        ("done", {"thread_id": "thread-retry", "sequence": 2}),
    ]
    assert retried.status_code == 200
    assert _parse_sse(retried) == [
        (
            "text_delta",
            {"thread_id": "thread-retry", "sequence": 1, "delta": "重试成功"},
        ),
        ("done", {"thread_id": "thread-retry", "sequence": 2}),
    ]
