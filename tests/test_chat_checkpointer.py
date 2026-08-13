"""Checkpointer persistence and HTTP-visible conversation memory tests."""

import json

from fastapi.testclient import TestClient

from web.backend.app import app
from web.backend.database import DB_PATH
from web.backend.routes.chat import get_agent_service
from web.backend.services.agent import (
    DEFAULT_AGENT_STATE_PATH,
    build_agent_service,
    create_agent_checkpointer,
)


class RecordingStreamingChatModel:
    """Yield a fixed reply and record the prompt seen by the graph."""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.prompts: list[str] = []

    def stream(self, prompt: str):
        self.prompts.append(prompt)
        yield self.reply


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


def test_agent_state_path_is_separate_from_business_database() -> None:
    assert DEFAULT_AGENT_STATE_PATH.name == "agent_state.db"
    assert DEFAULT_AGENT_STATE_PATH.parent.name == "data"
    assert DEFAULT_AGENT_STATE_PATH != DB_PATH


def test_checkpointer_creates_database_lazily_on_first_run(tmp_path) -> None:
    db_path = tmp_path / "lazy.db"
    checkpointer = create_agent_checkpointer(db_path)

    assert not db_path.exists()

    service = build_agent_service(
        RecordingStreamingChatModel("懒创建回答"),
        checkpointer=checkpointer.saver,
    )
    assert not checkpointer.saver.is_setup
    tables_before = {
        row[0]
        for row in checkpointer.saver.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    assert "checkpoints" not in tables_before

    list(service.stream_reply("第一次", "thread-lazy"))

    try:
        tables_after = {
            row[0]
            for row in checkpointer.saver.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert "checkpoints" in tables_after
        assert "writes" in tables_after
    finally:
        checkpointer.close()


def test_checkpointer_keeps_history_per_thread(tmp_path) -> None:
    checkpointer = create_agent_checkpointer(tmp_path / "agent_state.db")
    try:
        first_model = RecordingStreamingChatModel("第一次回答")
        first_service = build_agent_service(first_model, checkpointer=checkpointer.saver)

        assert list(first_service.stream_reply("第一次提问", "thread-a")) == ["第一次回答"]
        assert first_model.prompts == ["第一次提问"]

        second_model = RecordingStreamingChatModel("第二次回答")
        second_service = build_agent_service(
            second_model, checkpointer=checkpointer.saver
        )
        assert list(
            second_service.stream_reply("再跑一遍刚才那个", "thread-a")
        ) == ["第二次回答"]
        assert "第一次提问" in second_model.prompts[0]
        assert "第一次回答" in second_model.prompts[0]

        other_model = RecordingStreamingChatModel("另一条线程回答")
        other_service = build_agent_service(other_model, checkpointer=checkpointer.saver)
        assert list(other_service.stream_reply("全新问题", "thread-b")) == [
            "另一条线程回答"
        ]
        assert other_model.prompts == ["全新问题"]
    finally:
        checkpointer.close()


def test_checkpointer_restores_state_after_reopen(tmp_path) -> None:
    db_path = tmp_path / "restart.db"

    first_checkpointer = create_agent_checkpointer(db_path)
    try:
        first_model = RecordingStreamingChatModel("首轮回答")
        first_service = build_agent_service(
            first_model, checkpointer=first_checkpointer.saver
        )
        list(first_service.stream_reply("上一轮问题", "thread-restart"))
    finally:
        first_checkpointer.close()

    second_checkpointer = create_agent_checkpointer(db_path)
    try:
        second_model = RecordingStreamingChatModel("续接回答")
        second_service = build_agent_service(
            second_model, checkpointer=second_checkpointer.saver
        )
        assert list(
            second_service.stream_reply("继续刚才的话题", "thread-restart")
        ) == ["续接回答"]
        assert "上一轮问题" in second_model.prompts[0]
        assert "首轮回答" in second_model.prompts[0]
    finally:
        second_checkpointer.close()


def test_chat_http_uses_thread_memory_across_requests(tmp_path) -> None:
    checkpointer = create_agent_checkpointer(tmp_path / "http.db")
    first_model = RecordingStreamingChatModel("HTTP 第一次回答")
    first_service = build_agent_service(first_model, checkpointer=checkpointer.saver)

    app.dependency_overrides[get_agent_service] = lambda: first_service
    try:
        with TestClient(app) as client:
            with client.stream(
                "POST",
                "/api/chat",
                json={"message": "HTTP 第一次提问", "thread_id": "thread-http"},
            ) as response:
                first_events = _parse_sse(response)
    finally:
        app.dependency_overrides.pop(get_agent_service, None)

    assert [name for name, _payload in first_events] == ["text_delta", "done"]
    assert first_events[0][1]["delta"] == "HTTP 第一次回答"

    second_model = RecordingStreamingChatModel("HTTP 第二次回答")
    second_service = build_agent_service(second_model, checkpointer=checkpointer.saver)
    app.dependency_overrides[get_agent_service] = lambda: second_service
    try:
        with TestClient(app) as client:
            with client.stream(
                "POST",
                "/api/chat",
                json={"message": "接着上一条", "thread_id": "thread-http"},
            ) as response:
                second_events = _parse_sse(response)
    finally:
        app.dependency_overrides.pop(get_agent_service, None)
        checkpointer.close()

    assert [name for name, _payload in second_events] == ["text_delta", "done"]
    assert "HTTP 第一次提问" in second_model.prompts[0]
    assert "HTTP 第一次回答" in second_model.prompts[0]
