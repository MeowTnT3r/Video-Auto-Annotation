"""Retention and resume behavior at the durable chat replay boundary."""

from __future__ import annotations

import time
from threading import Thread

import pytest
import web.backend.routes.chat as chat_route

from tests.chat_fakes import ScriptedStreamingChatModel
from web.backend.routes.chat import (
    ChatReplayCapacityError,
    ChatReplayExpiredError,
    ChatRunReplayStore,
    ReplayRetentionPolicy,
    get_chat_run_replay_store,
)
from web.backend.schemas import ChatRequest
from web.backend.services.agent import AgentRunRegistry
from web.backend.app import app
from web.backend.services.agent import build_agent_service


def _event(sequence: int) -> str:
    return (
        f"id: thread:run:{sequence}\n"
        "event: text_delta\n"
        f'data: {{"thread_id":"thread","sequence":{sequence},"delta":"{sequence}"}}\n\n'
    )


def test_replay_retention_is_bounded_per_thread_and_expired_runs_are_explicit(tmp_path) -> None:
    store = ChatRunReplayStore(
        tmp_path / "replays.db",
        policy=ReplayRetentionPolicy(
            max_runs_per_thread=2,
            max_total_runs=10,
            max_age_seconds=3600,
            max_tombstones=10,
            max_active_runs=4,
        ),
    )
    try:
        for index in range(3):
            run_id = f"run-{index}"
            assert store.claim("thread", run_id, f"message-{index}") is None
            store.complete("thread", run_id, f"message-{index}", [_event(index + 1)])

        with pytest.raises(ChatReplayExpiredError):
            store.claim("thread", "run-0", "message-0")
        assert store.claim("thread", "run-1", "message-1") == (_event(2),)
        assert store.cleanup() == 0
    finally:
        store.close()


def test_cleanup_never_removes_an_active_run_or_breaks_its_completion(tmp_path) -> None:
    store = ChatRunReplayStore(
        tmp_path / "active.db",
        policy=ReplayRetentionPolicy(
            max_runs_per_thread=1,
            max_total_runs=1,
            max_age_seconds=1,
            max_tombstones=4,
            max_active_runs=2,
        ),
    )
    try:
        assert store.claim("thread", "active", "still streaming") is None
        workers = [Thread(target=store.cleanup) for _ in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=2)
            assert not worker.is_alive()

        with pytest.raises(ValueError, match="仍在进行中"):
            store.claim("thread", "active", "still streaming")
        store.complete("thread", "active", "still streaming", [_event(1)])
        assert store.claim("thread", "active", "still streaming") == (_event(1),)
    finally:
        store.close()


def test_replay_age_total_capacity_and_rejection_are_observable_without_message_text(
    tmp_path, caplog
) -> None:
    caplog.set_level("INFO", logger="web.backend.services.chat_replay")
    now = [100.0]
    store = ChatRunReplayStore(
        tmp_path / "capacity.db",
        policy=ReplayRetentionPolicy(
            max_runs_per_thread=10,
            max_total_runs=2,
            max_age_seconds=10,
            max_tombstones=10,
            max_active_runs=1,
        ),
        clock=lambda: now[0],
    )
    secret_message = "不要写入日志的敏感对话"
    try:
        assert store.claim("old-thread", "old", secret_message) is None
        store.complete("old-thread", "old", secret_message, [_event(1)])
        now[0] = 111.0
        assert store.cleanup() == 1
        with pytest.raises(ChatReplayExpiredError):
            store.claim("old-thread", "old", secret_message)

        assert store.claim("active-thread", "active", secret_message) is None
        with pytest.raises(ChatReplayCapacityError):
            store.claim("other-thread", "blocked", "另一条消息")
        store.abandon("active-thread", "active")

        assert "chat_replay_cleanup_completed" in caplog.text
        assert "chat_replay_active_capacity_rejected" in caplog.text
        assert secret_message not in caplog.text
    finally:
        store.close()


def test_http_replay_cursor_returns_only_events_after_last_delivered_event(
    agent_client,
) -> None:
    model = ScriptedStreamingChatModel(["甲", "乙"])
    service = build_agent_service(model)
    payload = {
        "message": "恢复连接",
        "thread_id": "thread-cursor",
        "run_id": "2d3e6b62-6488-4a16-997a-53c3a4bb8c23",
    }

    with agent_client(service) as client:
        first = client.post("/api/chat", json=payload)
        replay = client.post(
            "/api/chat",
            json=payload,
            headers={"Last-Event-ID": "thread-cursor:2d3e6b62-6488-4a16-997a-53c3a4bb8c23:2"},
        )

    assert first.status_code == 200
    assert 'sequence":1' in first.text
    assert 'sequence":2' in first.text
    assert 'sequence":1' not in replay.text
    assert 'sequence":2' not in replay.text
    assert 'sequence":3' in replay.text
    assert 'sequence":4' in replay.text


def test_http_returns_gone_when_requested_replay_was_cleaned(
    tmp_path,
    agent_client,
) -> None:
    service = build_agent_service(ScriptedStreamingChatModel(["完成"] * 2))
    policy = ReplayRetentionPolicy(
        max_runs_per_thread=1,
        max_total_runs=2,
        max_age_seconds=3600,
        max_tombstones=4,
        max_active_runs=2,
    )
    replay_store = ChatRunReplayStore(tmp_path / "gone.db", policy=policy)
    first = {
        "message": "第一轮",
        "thread_id": "thread-gone",
        "run_id": "496f51c4-30ee-4bf5-8864-0fca82a64ea4",
    }
    second = {
        "message": "第二轮",
        "thread_id": "thread-gone",
        "run_id": "a0aa4cc3-794c-408e-8bb6-3071d51f3a75",
    }
    try:
        app.dependency_overrides[get_chat_run_replay_store] = lambda: replay_store
        try:
            with agent_client(service) as client:
                assert client.post("/api/chat", json=first).status_code == 200
                assert client.post("/api/chat", json=second).status_code == 200
                expired = client.post("/api/chat", json=first)
        finally:
            app.dependency_overrides.pop(get_chat_run_replay_store, None)

        assert expired.status_code == 410
        assert "回放已过期或被清理" in expired.json()["detail"]
    finally:
        replay_store.close()


def test_recovery_cursor_is_gone_even_after_its_tombstone_rotates(tmp_path, agent_client) -> None:
    model = ScriptedStreamingChatModel(["完成"] * 3)
    service = build_agent_service(model)
    replay_store = ChatRunReplayStore(
        tmp_path / "rotated.db",
        policy=ReplayRetentionPolicy(
            max_runs_per_thread=1,
            max_total_runs=1,
            max_age_seconds=3600,
            max_tombstones=1,
            max_active_runs=2,
        ),
    )
    requests = [
        {
            "message": f"第 {index} 轮",
            "thread_id": "thread-rotated",
            "run_id": run_id,
        }
        for index, run_id in enumerate(
            [
                "11111111-1111-4111-8111-111111111111",
                "22222222-2222-4222-8222-222222222222",
                "33333333-3333-4333-8333-333333333333",
            ]
        )
    ]
    try:
        app.dependency_overrides[get_chat_run_replay_store] = lambda: replay_store
        try:
            with agent_client(service) as client:
                for request in requests:
                    assert client.post("/api/chat", json=request).status_code == 200
                expired = client.post(
                    "/api/chat",
                    json=requests[0],
                    headers={
                        "Last-Event-ID": ("thread-rotated:11111111-1111-4111-8111-111111111111:0")
                    },
                )
        finally:
            app.dependency_overrides.pop(get_chat_run_replay_store, None)

        assert expired.status_code == 410
        assert len(model.prompts) == 3
    finally:
        replay_store.close()


def test_client_disconnect_finishes_same_run_for_later_replay(tmp_path, monkeypatch) -> None:
    captured = {}

    class CapturingStreamingResponse:
        def __init__(self, content, **_kwargs):
            captured["iterator"] = content

    monkeypatch.setattr(chat_route, "StreamingResponse", CapturingStreamingResponse)
    model = ScriptedStreamingChatModel(["甲", "乙"])
    service = build_agent_service(model)
    store = ChatRunReplayStore(tmp_path / "disconnect.db")
    runs = AgentRunRegistry()
    payload = ChatRequest(
        message="断线恢复",
        thread_id="thread-disconnect",
        run_id="44444444-4444-4444-8444-444444444444",
    )
    try:
        chat_route.chat(payload, service, runs, store, None)
        iterator = captured["iterator"]
        assert "甲" in next(iterator)
        iterator.close()

        deadline = time.monotonic() + 5
        while True:
            try:
                replay = store.claim(
                    "thread-disconnect",
                    "44444444-4444-4444-8444-444444444444",
                    "断线恢复",
                )
            except ValueError:
                if time.monotonic() >= deadline:
                    raise AssertionError("disconnected run did not persist its replay in time")
                time.sleep(0.01)
                continue
            break
        assert replay is not None
        assert any('"text":"甲乙"' in event for event in replay)
        assert len(model.prompts) == 1
    finally:
        runs.close()
        store.close()
