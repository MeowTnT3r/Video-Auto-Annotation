"""Public SSE conversation contract tests."""

import asyncio
from threading import Event, Lock, Thread, enumerate as enumerate_threads
from time import monotonic, sleep
from unittest.mock import ANY

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from web.backend.app import app
from web.backend.services.agent import build_agent_service
from web.backend.services.agent import create_agent_checkpointer
from web.backend.routes.chat import get_agent_service
from web.backend.schemas import ChatRequest
import web.backend.routes.chat as chat_route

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


class TimingOutStreamingChatModel:
    def stream(self, prompt: str):
        raise TimeoutError("Provider read timed out")
        yield  # pragma: no cover


class BlockingStreamingChatModel:
    """Hold Provider reads so repeated cancellation exercises resource bounds."""

    def __init__(self) -> None:
        self.release = Event()
        self._lock = Lock()
        self.calls = 0

    def stream(self, prompt: str):
        with self._lock:
            self.calls += 1
        assert self.release.wait(timeout=10), "test did not release blocked Providers"
        yield "取消后不应发送"


class DisconnectTrackingSession(Session):
    closed = Event()

    def close(self) -> None:
        self.closed.set()
        super().close()


class SessionHoldingAgentService:
    def __init__(self, factory) -> None:
        self._factory = factory
        self.opened = Event()

    def stream_reply(self, message: str, thread_id: str, cancellation=None):
        with self._factory():
            self.opened.set()
            yield "已开始"


class ToolOnlyAgentService:
    """Complete successfully after a tool call without generating text."""

    def stream_reply(self, message: str, thread_id: str, cancellation=None):
        yield {"type": "tool_call_start", "name": "noop", "arguments": {}}
        yield {
            "type": "tool_call_result",
            "name": "noop",
            "result": {"ok": True},
        }


def _sse_ids(response) -> list[str]:
    return [line.removeprefix("id: ") for line in response.iter_lines() if line.startswith("id: ")]


def test_chat_streams_text_deltas_then_final_answer_and_done(agent_client, parse_sse) -> None:
    service = build_agent_service(ScriptedStreamingChatModel(["你", "好"]))
    with agent_client(service) as client:
        with client.stream(
            "POST",
            "/api/chat",
            json={"message": "请打招呼", "thread_id": "thread-fixed"},
        ) as response:
            events = parse_sse(response)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert events[:2] == [
        (
            "text_delta",
            {"thread_id": "thread-fixed", "sequence": 1, "delta": "你"},
        ),
        (
            "text_delta",
            {"thread_id": "thread-fixed", "sequence": 2, "delta": "好"},
        ),
    ]
    final_name, final = events[2]
    assert final_name == "final_answer"
    assert final == {
        "thread_id": "thread-fixed",
        "run_id": final["run_id"],
        "sequence": 3,
        "text": "你好",
    }
    assert final["run_id"]
    assert events[3] == (
        "done",
        {"thread_id": "thread-fixed", "sequence": 4},
    )


def test_chat_sse_event_ids_are_unique_across_turns_in_same_thread(agent_client, parse_sse) -> None:
    service = build_agent_service(ScriptedStreamingChatModel(["收到"]))
    with agent_client(service) as client:
        first = client.post(
            "/api/chat",
            json={"message": "第一轮", "thread_id": "thread-event-id"},
        )
        second = client.post(
            "/api/chat",
            json={"message": "第二轮", "thread_id": "thread-event-id"},
        )

    first_ids = _sse_ids(first)
    second_ids = _sse_ids(second)
    assert len(first_ids) == 3
    assert len(second_ids) == 3
    assert len(set(first_ids + second_ids)) == 6
    assert all(event_id.startswith("thread-event-id:") for event_id in first_ids)
    assert all(event_id.startswith("thread-event-id:") for event_id in second_ids)
    first_run_ids = {event_id.rsplit(":", 1)[0] for event_id in first_ids}
    second_run_ids = {event_id.rsplit(":", 1)[0] for event_id in second_ids}
    assert len(first_run_ids) == 1
    assert len(second_run_ids) == 1
    assert first_run_ids.isdisjoint(second_run_ids)
    first_final = parse_sse(first)[-2][1]
    second_final = parse_sse(second)[-2][1]
    assert first_ids[-2] == (f"thread-event-id:{first_final['run_id']}:{first_final['sequence']}")
    assert second_ids[-2] == (
        f"thread-event-id:{second_final['run_id']}:{second_final['sequence']}"
    )


def test_chat_reports_missing_model_config_and_generates_thread_id(route_client, parse_sse) -> None:
    client, _session_factory = route_client
    response = client.post("/api/chat", json={"message": "你好"})
    events = parse_sse(response)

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


def test_chat_cancel_stops_active_thread_and_ends_its_sse_stream(tmp_path, parse_sse) -> None:
    checkpointer = create_agent_checkpointer(tmp_path / "cancel.db")
    remembered_model = ScriptedStreamingChatModel(["已记住"])
    remembered_service = build_agent_service(remembered_model, checkpointer=checkpointer.saver)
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

            cancel_response = client.post("/api/chat/cancel", json={"thread_id": "thread-cancel"})
            request_thread.join(timeout=1)
            assert not request_thread.is_alive(), "cancelled chat stream did not finish"

            retry_model = ScriptedStreamingChatModel(["取消后继续成功"])
            retry_service = build_agent_service(retry_model, checkpointer=checkpointer.saver)
            app.dependency_overrides[get_agent_service] = lambda: retry_service
            retry_response = client.post(
                "/api/chat",
                json={"message": "继续", "thread_id": "thread-cancel"},
            )
    finally:
        model.resume.set()
        app.dependency_overrides.pop(get_agent_service, None)
        checkpointer.close()

    assert [name for name, _payload in parse_sse(first_response)] == [
        "text_delta",
        "final_answer",
        "done",
    ]
    assert cancel_response.status_code == 200
    assert cancel_response.json() == {
        "thread_id": "thread-cancel",
        "cancelled": True,
    }
    assert len(chat_response) == 1
    assert parse_sse(chat_response[0]) == [
        (
            "text_delta",
            {"thread_id": "thread-cancel", "sequence": 1, "delta": "第一段"},
        ),
        (
            "done",
            {"thread_id": "thread-cancel", "sequence": 2, "reason": "cancelled"},
        ),
    ]
    assert parse_sse(retry_response) == [
        (
            "text_delta",
            {
                "thread_id": "thread-cancel",
                "sequence": 1,
                "delta": "取消后继续成功",
            },
        ),
        (
            "final_answer",
            {
                "thread_id": "thread-cancel",
                "run_id": ANY,
                "sequence": 2,
                "text": "取消后继续成功",
            },
        ),
        ("done", {"thread_id": "thread-cancel", "sequence": 3}),
    ]
    assert "请记住上文" in retry_model.prompts[0]
    assert "已记住" in retry_model.prompts[0]


def test_chat_reports_model_connectivity_failure_and_same_thread_can_retry(
    tmp_path, agent_client, parse_sse
) -> None:
    checkpointer = create_agent_checkpointer(tmp_path / "model-error.db")
    model = FailingOnceStreamingChatModel()
    service = build_agent_service(model, checkpointer=checkpointer.saver)
    try:
        with agent_client(service, raise_server_exceptions=False) as client:
            failed = client.post(
                "/api/chat",
                json={"message": "第一次提问", "thread_id": "thread-retry"},
            )
            retried = client.post(
                "/api/chat",
                json={"message": "请重试", "thread_id": "thread-retry"},
            )
    finally:
        checkpointer.close()

    assert failed.status_code == 200
    assert parse_sse(failed) == [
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
    assert parse_sse(retried) == [
        (
            "text_delta",
            {"thread_id": "thread-retry", "sequence": 1, "delta": "重试成功"},
        ),
        (
            "final_answer",
            {
                "thread_id": "thread-retry",
                "run_id": ANY,
                "sequence": 2,
                "text": "重试成功",
            },
        ),
        ("done", {"thread_id": "thread-retry", "sequence": 3}),
    ]


def test_chat_translates_provider_timeout_to_stable_error_event(agent_client, parse_sse) -> None:
    service = build_agent_service(TimingOutStreamingChatModel())
    with agent_client(service) as client:
        response = client.post(
            "/api/chat",
            json={"message": "等待回答", "thread_id": "thread-timeout"},
        )

    assert parse_sse(response) == [
        (
            "error",
            {
                "thread_id": "thread-timeout",
                "sequence": 1,
                "code": "chat_model_unavailable",
                "message": "对话 Provider 暂时不可用，请稍后重试。",
            },
        ),
        ("done", {"thread_id": "thread-timeout", "sequence": 2}),
    ]


def test_chat_emits_an_explicit_empty_final_answer_for_a_successful_empty_run(
    agent_client, parse_sse
) -> None:
    service = build_agent_service(ScriptedStreamingChatModel([]))
    with agent_client(service) as client:
        response = client.post(
            "/api/chat",
            json={"message": "保持安静", "thread_id": "thread-empty"},
        )

    assert parse_sse(response) == [
        (
            "final_answer",
            {
                "thread_id": "thread-empty",
                "run_id": ANY,
                "sequence": 1,
                "text": "",
            },
        ),
        ("done", {"thread_id": "thread-empty", "sequence": 2}),
    ]


def test_chat_emits_an_empty_final_answer_after_a_successful_tool_only_run(
    agent_client, parse_sse
) -> None:
    with agent_client(ToolOnlyAgentService()) as client:
        response = client.post(
            "/api/chat",
            json={"message": "只调用工具", "thread_id": "thread-tool-only"},
        )

    events = parse_sse(response)
    assert [name for name, _payload in events] == [
        "tool_call_start",
        "tool_call_result",
        "final_answer",
        "done",
    ]
    assert events[2][1] == {
        "thread_id": "thread-tool-only",
        "run_id": ANY,
        "sequence": 3,
        "text": "",
    }
    assert events[3] == (
        "done",
        {"thread_id": "thread-tool-only", "sequence": 4},
    )


def test_chat_replays_a_completed_run_without_running_the_agent_again(
    agent_client,
) -> None:
    model = ScriptedStreamingChatModel(["稳定回答"])
    service = build_agent_service(model)
    request = {
        "message": "允许安全重试",
        "thread_id": "thread-replay",
        "run_id": "d9ef7835-b06e-4fa2-a9e1-03d05ce61877",
    }

    with agent_client(service) as client:
        first = client.post("/api/chat", json=request)

    with agent_client(service) as client:
        replay = client.post("/api/chat", json=request)

    assert replay.text == first.text
    assert len(model.prompts) == 1


def test_chat_run_is_no_longer_cancellable_before_terminal_events_are_built(
    monkeypatch, agent_client
) -> None:
    terminal_started = Event()
    release_terminal = Event()
    original_sse = chat_route._sse

    def pausing_sse(event, payload, event_id):
        if event == "done":
            terminal_started.set()
            assert release_terminal.wait(timeout=5), "test did not release terminal SSE"
        return original_sse(event, payload, event_id)

    monkeypatch.setattr(chat_route, "_sse", pausing_sse)
    response_box = []
    service = build_agent_service(ScriptedStreamingChatModel(["完成"]))

    with agent_client(service) as client:
        request_thread = Thread(
            target=lambda: response_box.append(
                client.post(
                    "/api/chat",
                    json={"message": "完成回答", "thread_id": "thread-terminal"},
                )
            )
        )
        request_thread.start()
        assert terminal_started.wait(timeout=5), "chat did not build terminal SSE"
        cancel_response = client.post("/api/chat/cancel", json={"thread_id": "thread-terminal"})
        release_terminal.set()
        request_thread.join(timeout=5)

    assert cancel_response.json()["cancelled"] is False
    assert not request_thread.is_alive()
    assert len(response_box) == 1


def test_repeated_start_and_cancel_keeps_provider_workers_and_runs_bounded(
    agent_client, parse_sse
) -> None:
    model = BlockingStreamingChatModel()
    service = build_agent_service(model)
    responses = []

    try:
        with agent_client(service) as client:
            for index in range(20):
                thread_id = f"thread-stress-{index}"
                request_thread = Thread(
                    target=lambda value=thread_id: responses.append(
                        client.post(
                            "/api/chat",
                            json={"message": "等待", "thread_id": value},
                        )
                    )
                )
                request_thread.start()
                deadline = monotonic() + 2
                while True:
                    cancelled = client.post("/api/chat/cancel", json={"thread_id": thread_id})
                    if cancelled.json()["cancelled"]:
                        break
                    assert monotonic() < deadline, "chat run was never registered"
                    sleep(0.01)
                request_thread.join(timeout=1)
                assert not request_thread.is_alive()
                assert (
                    client.post("/api/chat/cancel", json={"thread_id": thread_id}).json()[
                        "cancelled"
                    ]
                    is False
                )

            provider_workers = [
                thread
                for thread in enumerate_threads()
                if thread.name.startswith(("agent-provider", "agent-cancellable"))
            ]
            assert len(provider_workers) <= 4
    finally:
        model.release.set()

    assert len(responses) == 20
    assert all(parse_sse(response)[-1][0] == "done" for response in responses)
    assert all(parse_sse(response)[-1][1].get("reason") == "cancelled" for response in responses)


def test_client_disconnect_closes_active_session_and_unregisters_run(db_session, tmp_path) -> None:
    DisconnectTrackingSession.closed = Event()
    factory = sessionmaker(bind=db_session.get_bind(), class_=DisconnectTrackingSession)
    service = SessionHoldingAgentService(factory)
    runs = chat_route.AgentRunRegistry()
    replays = chat_route.ChatRunReplayStore(tmp_path / "disconnect-replay.db")
    response = chat_route.chat(
        ChatRequest(message="断开测试", thread_id="thread-disconnect"),
        service=service,
        runs=runs,
        replays=replays,
    )

    async def disconnect_after_first_body() -> None:
        disconnected = asyncio.Event()

        async def receive():
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body" and message.get("body"):
                disconnected.set()
                await asyncio.sleep(60)

        await response(
            {"type": "http", "asgi": {"spec_version": "2.3"}},
            receive,
            send,
        )

    try:
        asyncio.run(disconnect_after_first_body())
    finally:
        replays.close()
        runs.close()

    assert service.opened.is_set()
    assert DisconnectTrackingSession.closed.wait(timeout=1)
    assert runs.cancel("thread-disconnect") is False
