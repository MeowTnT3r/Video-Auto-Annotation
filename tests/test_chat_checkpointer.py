"""Checkpointer persistence and HTTP-visible conversation memory tests."""

import pytest

from web.backend.database import DB_PATH
from web.backend.services.agent import (
    DEFAULT_AGENT_STATE_PATH,
    MAX_CONVERSATION_CHECKPOINTS_PER_THREAD,
    MAX_CONVERSATION_CONTEXT_CHARS,
    MAX_CONVERSATION_CONTEXT_MESSAGES,
    ChatModelUnavailableError,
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


def test_failed_runs_still_keep_checkpoint_history_bounded(tmp_path) -> None:
    class FailingModel:
        def stream(self, prompt: str):
            raise ConnectionError("provider unavailable")
            yield

    checkpointer = create_agent_checkpointer(tmp_path / "failed-context.db")
    try:
        service = build_agent_service(FailingModel(), checkpointer=checkpointer.saver)
        for _index in range(MAX_CONVERSATION_CONTEXT_MESSAGES + 4):
            with pytest.raises(ChatModelUnavailableError):
                list(service.stream_reply("合法但失败的轮次", "thread-failed"))

        checkpoint_count = checkpointer.saver.conn.execute(
            "SELECT COUNT(*) FROM checkpoints WHERE thread_id = ?",
            ("thread-failed",),
        ).fetchone()[0]
        assert checkpoint_count <= MAX_CONVERSATION_CHECKPOINTS_PER_THREAD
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
        second_service = build_agent_service(second_model, checkpointer=checkpointer.saver)
        assert list(second_service.stream_reply("再跑一遍刚才那个", "thread-a")) == ["第二次回答"]
        assert "第一次提问" in second_model.prompts[0]
        assert "第一次回答" in second_model.prompts[0]

        other_model = RecordingStreamingChatModel("另一条线程回答")
        other_service = build_agent_service(other_model, checkpointer=checkpointer.saver)
        assert list(other_service.stream_reply("全新问题", "thread-b")) == ["另一条线程回答"]
        assert other_model.prompts == ["全新问题"]
    finally:
        checkpointer.close()


def test_checkpointer_restores_state_after_reopen(tmp_path) -> None:
    db_path = tmp_path / "restart.db"

    first_checkpointer = create_agent_checkpointer(db_path)
    try:
        first_model = RecordingStreamingChatModel("首轮回答")
        first_service = build_agent_service(first_model, checkpointer=first_checkpointer.saver)
        list(first_service.stream_reply("上一轮问题", "thread-restart"))
    finally:
        first_checkpointer.close()

    second_checkpointer = create_agent_checkpointer(db_path)
    try:
        second_model = RecordingStreamingChatModel("续接回答")
        second_service = build_agent_service(second_model, checkpointer=second_checkpointer.saver)
        assert list(second_service.stream_reply("继续刚才的话题", "thread-restart")) == ["续接回答"]
        assert "上一轮问题" in second_model.prompts[0]
        assert "首轮回答" in second_model.prompts[0]
    finally:
        second_checkpointer.close()


def test_chat_http_uses_thread_memory_across_requests(tmp_path, agent_client, parse_sse) -> None:
    checkpointer = create_agent_checkpointer(tmp_path / "http.db")
    first_model = RecordingStreamingChatModel("HTTP 第一次回答")
    first_service = build_agent_service(first_model, checkpointer=checkpointer.saver)

    with agent_client(first_service) as client:
        with client.stream(
            "POST",
            "/api/chat",
            json={"message": "HTTP 第一次提问", "thread_id": "thread-http"},
        ) as response:
            first_events = parse_sse(response)

    assert [name for name, _payload in first_events] == [
        "text_delta",
        "final_answer",
        "done",
    ]
    assert first_events[0][1]["delta"] == "HTTP 第一次回答"
    assert first_events[1][1]["text"] == "HTTP 第一次回答"

    second_model = RecordingStreamingChatModel("HTTP 第二次回答")
    second_service = build_agent_service(second_model, checkpointer=checkpointer.saver)
    try:
        with agent_client(second_service) as client:
            with client.stream(
                "POST",
                "/api/chat",
                json={"message": "接着上一条", "thread_id": "thread-http"},
            ) as response:
                second_events = parse_sse(response)
    finally:
        checkpointer.close()

    assert [name for name, _payload in second_events] == [
        "text_delta",
        "final_answer",
        "done",
    ]
    assert second_events[1][1]["text"] == "HTTP 第二次回答"
    assert "HTTP 第一次提问" in second_model.prompts[0]
    assert "HTTP 第一次回答" in second_model.prompts[0]


def test_long_conversation_bounds_the_next_model_prompt_without_losing_current_intent(
    tmp_path,
) -> None:
    checkpointer = create_agent_checkpointer(tmp_path / "bounded-context.db")
    try:
        model = RecordingStreamingChatModel("回答" * 300)
        service = build_agent_service(model, checkpointer=checkpointer.saver)

        for index in range(MAX_CONVERSATION_CONTEXT_MESSAGES + 4):
            question = f"第 {index} 轮：" + (str(index) * 900)
            list(service.stream_reply(question, "thread-bounded"))

        prompt = model.prompts[-1]
        assert f"第 {MAX_CONVERSATION_CONTEXT_MESSAGES + 3} 轮" in prompt
        assert "第 0 轮" not in prompt
        assert "较早对话已因上下文预算被截断" in prompt
        assert len(prompt) <= MAX_CONVERSATION_CONTEXT_CHARS + 64
        checkpoint_count = checkpointer.saver.conn.execute(
            "SELECT COUNT(*) FROM checkpoints WHERE thread_id = ?",
            ("thread-bounded",),
        ).fetchone()[0]
        assert checkpoint_count <= MAX_CONVERSATION_CHECKPOINTS_PER_THREAD
    finally:
        checkpointer.close()
