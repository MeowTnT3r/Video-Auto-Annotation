"""Public SSE conversation contract tests."""

import json

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from web.backend.app import app
from web.backend.database import Base, get_db
from web.backend.services.agent import build_agent_service
from web.backend.routes.chat import get_agent_service

from .chat_fakes import ScriptedStreamingChatModel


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
