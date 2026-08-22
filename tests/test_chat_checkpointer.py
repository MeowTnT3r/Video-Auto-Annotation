"""Checkpointer persistence and HTTP-visible conversation memory tests."""

from threading import Event, Thread

import pytest

from web.backend.database import DB_PATH
from web.backend.services.agent import (
    DEFAULT_AGENT_STATE_PATH,
    CheckpointRetentionPolicy,
    MAX_CONVERSATION_CHECKPOINTS_PER_THREAD,
    MAX_CONVERSATION_CONTEXT_CHARS,
    MAX_CONVERSATION_CONTEXT_MESSAGES,
    ChatModelUnavailableError,
    build_agent_service,
    create_agent_checkpointer,
)
from web.backend.services.agent.service import (
    CHECKPOINT_RECOVERY_GAP_NOTICE,
    CONTEXT_TRUNCATION_NOTICE,
    TURN_TRUNCATION_NOTICE,
    merge_bounded_conversation_messages,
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


def test_checkpoint_retention_defaults_are_explicit_and_coherent() -> None:
    policy = CheckpointRetentionPolicy()

    assert policy.max_checkpoints_per_thread == 8
    assert policy.max_threads == 256
    assert policy.max_age_seconds == 30 * 24 * 60 * 60
    assert policy.max_total_checkpoints == 2_048
    assert policy.max_tombstones == 1_024
    with pytest.raises(ValueError, match="at least max_threads"):
        CheckpointRetentionPolicy(max_threads=2, max_total_checkpoints=1)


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


def test_single_turn_at_exact_context_budget_is_not_truncated() -> None:
    content = "答" * (MAX_CONVERSATION_CONTEXT_CHARS - 10)

    bounded = merge_bounded_conversation_messages([], [{"role": "assistant", "content": content}])

    assert bounded == [{"role": "assistant", "content": content}]


def test_single_turn_over_context_budget_is_deterministically_truncated() -> None:
    content = "开" + ("答" * MAX_CONVERSATION_CONTEXT_CHARS) + "终"

    bounded = merge_bounded_conversation_messages([], [{"role": "assistant", "content": content}])

    assert bounded[0]["content"] == CONTEXT_TRUNCATION_NOTICE
    assert bounded[1]["content"].startswith("开")
    assert bounded[1]["content"].endswith("终")
    assert TURN_TRUNCATION_NOTICE in bounded[1]["content"]
    rendered_cost = sum(len(turn["content"]) + 6 for turn in bounded) + 4
    assert rendered_cost <= MAX_CONVERSATION_CONTEXT_CHARS


def test_oversized_assistant_update_preserves_current_user_intent() -> None:
    user_turn = {"role": "user", "content": "必须保留的当前意图"}
    assistant_turn = {
        "role": "assistant",
        "content": "开" + ("答" * MAX_CONVERSATION_CONTEXT_CHARS) + "终",
    }

    bounded = merge_bounded_conversation_messages([user_turn], [assistant_turn])

    assert user_turn in bounded
    assert bounded[-1]["role"] == "assistant"
    assert TURN_TRUNCATION_NOTICE in bounded[-1]["content"]
    assert sum(len(turn["content"]) + 6 for turn in bounded) + 4 <= (
        MAX_CONVERSATION_CONTEXT_CHARS
    )


def test_single_turn_at_context_budget_plus_one_is_truncated() -> None:
    content = "答" * (MAX_CONVERSATION_CONTEXT_CHARS - 9)

    bounded = merge_bounded_conversation_messages([], [{"role": "assistant", "content": content}])

    assert bounded[0]["content"] == CONTEXT_TRUNCATION_NOTICE
    assert TURN_TRUNCATION_NOTICE in bounded[1]["content"]
    assert sum(len(turn["content"]) + 6 for turn in bounded) + 4 <= (MAX_CONVERSATION_CONTEXT_CHARS)


def test_checkpoint_retention_bounds_threads_age_and_total_capacity(tmp_path, caplog) -> None:
    caplog.set_level("INFO", logger="web.backend.services.agent.checkpoint")
    now = [100.0]
    policy = CheckpointRetentionPolicy(
        max_checkpoints_per_thread=2,
        max_threads=2,
        max_age_seconds=10,
        max_total_checkpoints=4,
        max_tombstones=8,
    )
    checkpointer = create_agent_checkpointer(
        tmp_path / "retention.db", policy=policy, clock=lambda: now[0]
    )
    try:
        service = build_agent_service(
            RecordingStreamingChatModel("回答"), checkpointer=checkpointer.saver
        )
        list(service.stream_reply("问题一", "thread-one"))
        list(service.stream_reply("问题二", "thread-two"))
        list(service.stream_reply("问题三", "thread-three"))

        retained_threads = {
            row[0]
            for row in checkpointer.saver.conn.execute(
                "SELECT DISTINCT thread_id FROM checkpoints"
            ).fetchall()
        }
        checkpoint_count = checkpointer.saver.conn.execute(
            "SELECT COUNT(*) FROM checkpoints"
        ).fetchone()[0]
        assert retained_threads == {"thread-two", "thread-three"}
        assert checkpoint_count <= policy.max_total_checkpoints
        assert checkpointer.recovery_status("thread-one") == "history_gap"

        now[0] = 111.0
        assert checkpointer.cleanup() > 0
        assert (
            checkpointer.saver.conn.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0] == 0
        )
        assert checkpointer.recovery_status("thread-two") == "history_gap"
        assert checkpointer.recovery_status("thread-three") == "history_gap"
        orphan_write_count = checkpointer.saver.conn.execute("""
            SELECT COUNT(*) FROM writes
            WHERE NOT EXISTS (
                SELECT 1 FROM checkpoints
                WHERE checkpoints.thread_id = writes.thread_id
                  AND checkpoints.checkpoint_ns = writes.checkpoint_ns
                  AND checkpoints.checkpoint_id = writes.checkpoint_id
            )
            """).fetchone()[0]
        dangling_parent_count = checkpointer.saver.conn.execute("""
            SELECT COUNT(*) FROM checkpoints AS child
            WHERE child.parent_checkpoint_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM checkpoints AS parent
                  WHERE parent.thread_id = child.thread_id
                    AND parent.checkpoint_ns = child.checkpoint_ns
                    AND parent.checkpoint_id = child.parent_checkpoint_id
              )
            """).fetchone()[0]
        assert orphan_write_count == 0
        assert dangling_parent_count == 0
        assert "conversation_checkpoint_cleanup_completed" in caplog.text
        assert "问题一" not in caplog.text
        assert "回答" not in caplog.text
    finally:
        checkpointer.close()


def test_checkpoint_max_age_applies_inside_continuously_used_thread(tmp_path) -> None:
    now = [100.0]
    checkpointer = create_agent_checkpointer(
        tmp_path / "checkpoint-age.db",
        policy=CheckpointRetentionPolicy(
            max_checkpoints_per_thread=8,
            max_threads=2,
            max_age_seconds=10,
            max_total_checkpoints=16,
            max_tombstones=4,
        ),
        clock=lambda: now[0],
    )
    try:
        first = build_agent_service(
            RecordingStreamingChatModel("旧回答"), checkpointer=checkpointer.saver
        )
        list(first.stream_reply("旧问题", "thread-continuous"))
        assert (
            checkpointer.saver.conn.execute(
                "SELECT COUNT(*) FROM agent_checkpoint_entries WHERE created_at = 100"
            ).fetchone()[0]
            > 0
        )

        now[0] = 111.0
        second_model = RecordingStreamingChatModel("新回答")
        second = build_agent_service(second_model, checkpointer=checkpointer.saver)
        list(second.stream_reply("继续", "thread-continuous"))

        assert "旧问题" not in second_model.prompts[0]
        assert CHECKPOINT_RECOVERY_GAP_NOTICE in second_model.prompts[0]
        assert (
            checkpointer.saver.conn.execute(
                "SELECT COUNT(*) FROM agent_checkpoint_entries WHERE created_at < 101"
            ).fetchone()[0]
            == 0
        )
        assert checkpointer.recovery_status("thread-continuous") == "complete"
    finally:
        checkpointer.close()


def test_checkpoint_total_capacity_path_removes_oldest_complete_thread(tmp_path) -> None:
    now = [100.0]
    checkpointer = create_agent_checkpointer(
        tmp_path / "checkpoint-total.db",
        policy=CheckpointRetentionPolicy(
            max_checkpoints_per_thread=2,
            max_threads=3,
            max_age_seconds=3600,
            max_total_checkpoints=3,
            max_tombstones=4,
        ),
        clock=lambda: now[0],
    )
    try:
        service = build_agent_service(
            RecordingStreamingChatModel("回答"), checkpointer=checkpointer.saver
        )
        list(service.stream_reply("问题一", "thread-oldest"))
        now[0] = 101.0
        list(service.stream_reply("问题二", "thread-newest"))

        assert (
            checkpointer.saver.conn.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0] <= 3
        )
        assert checkpointer.recovery_status("thread-oldest") == "history_gap"
        assert checkpointer.saver.conn.execute(
            "SELECT reason FROM agent_checkpoint_tombstones WHERE thread_id = ?",
            ("thread-oldest",),
        ).fetchone() == ("total_capacity",)
        assert checkpointer.recovery_status("thread-newest") == "complete"
    finally:
        checkpointer.close()


def test_checkpoint_cleanup_preserves_active_thread_and_is_concurrency_safe(tmp_path) -> None:
    started = Event()
    release = Event()

    class PausingModel:
        def stream(self, prompt: str):
            started.set()
            assert release.wait(5)
            yield "完成"

    checkpointer = create_agent_checkpointer(
        tmp_path / "active.db",
        policy=CheckpointRetentionPolicy(
            max_checkpoints_per_thread=2,
            max_threads=1,
            max_age_seconds=1,
            max_total_checkpoints=2,
            max_tombstones=4,
        ),
        clock=lambda: 100.0,
    )
    service = build_agent_service(PausingModel(), checkpointer=checkpointer.saver)
    worker = Thread(target=lambda: list(service.stream_reply("进行中", "thread-active")))
    try:
        worker.start()
        assert started.wait(5)
        cleaners = [Thread(target=checkpointer.cleanup) for _ in range(4)]
        for cleaner in cleaners:
            cleaner.start()
        for cleaner in cleaners:
            cleaner.join(5)
            assert not cleaner.is_alive()
        assert (
            checkpointer.saver.conn.execute(
                "SELECT COUNT(*) FROM checkpoints WHERE thread_id = ?", ("thread-active",)
            ).fetchone()[0]
            > 0
        )
    finally:
        release.set()
        worker.join(5)
        checkpointer.close()


def test_retention_cleanup_holds_active_lock_until_sqlite_cleanup_finishes(
    tmp_path, monkeypatch
) -> None:
    checkpointer = create_agent_checkpointer(tmp_path / "lock-order.db")
    saver = checkpointer.saver
    lifecycle = saver._va_checkpoint_lifecycle
    service = build_agent_service(RecordingStreamingChatModel("回答"), checkpointer=saver)
    list(service.stream_reply("初始化", "thread-existing"))
    original_cleanup = lifecycle._cleanup_locked
    cleanup_calls = []

    def asserting_cleanup(active_threads, **kwargs):
        assert lifecycle._active_lock.locked()
        cleanup_calls.append(set(active_threads))
        return original_cleanup(active_threads, **kwargs)

    monkeypatch.setattr(lifecycle, "_cleanup_locked", asserting_cleanup)
    lifecycle.recovery_status("thread-existing")
    lifecycle.complete_run("thread-existing")
    lifecycle.cleanup()

    assert len(cleanup_calls) == 3
    checkpointer.close()


def test_cleaned_thread_resumes_with_explicit_history_gap_notice(tmp_path) -> None:
    policy = CheckpointRetentionPolicy(
        max_checkpoints_per_thread=2,
        max_threads=1,
        max_age_seconds=3600,
        max_total_checkpoints=2,
        max_tombstones=4,
    )
    checkpointer = create_agent_checkpointer(tmp_path / "gap.db", policy=policy)
    try:
        first = build_agent_service(
            RecordingStreamingChatModel("旧回答"), checkpointer=checkpointer.saver
        )
        list(first.stream_reply("旧问题", "thread-cleaned"))
        other = build_agent_service(
            RecordingStreamingChatModel("其他回答"), checkpointer=checkpointer.saver
        )
        list(other.stream_reply("挤出旧线程", "thread-other"))

        resumed_model = RecordingStreamingChatModel("新回答")
        resumed = build_agent_service(resumed_model, checkpointer=checkpointer.saver)
        list(resumed.stream_reply("继续旧话题", "thread-cleaned"))

        assert "历史状态已过期或被清理" in resumed_model.prompts[0]
        assert "继续旧话题" in resumed_model.prompts[0]
        assert "旧问题" not in resumed_model.prompts[0]
        assert checkpointer.recovery_status("thread-cleaned") == "complete"
    finally:
        checkpointer.close()
