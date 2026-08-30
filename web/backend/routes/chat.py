"""SSE conversation endpoint; task progress remains on the WebSocket route."""

import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from queue import Full, Queue
from threading import Event
from typing import Annotated, Literal, TypedDict, cast
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.types import Send
from sqlalchemy.orm import Session
from typing_extensions import NotRequired

from ..database import get_db
from ..component_status import (
    AGENT_RUNTIME_UNAVAILABLE,
    AGENT_STATE_UNAVAILABLE,
    ComponentReason,
)
from ..schemas import ChatCancelRequest, ChatCancelResponse, ChatRequest
from ..services.agent import (
    AgentRunRegistry,
    AgentGenerationCancelled,
    AgentService,
    AgentStateCheckpointer,
    AgentStreamErrorCode,
    CHAT_MODEL_UNAVAILABLE_CODE,
    ChatModelUnavailableError,
    LongTermMemoryStore,
    INTERNAL_STREAM_ERROR_CODE,
    OpenAISupervisorChatModel,
    RetrievalToolSet,
    SettingsTagToolSet,
    TOOL_FAILURE_CODE,
    TaskToolSet,
    build_supervisor_agent_service,
)
from ..services.chat_provider_config import ChatProviderConfigError, get_chat_provider_config
from ..services.chat_replay import (
    ChatReplayCapacityError,
    ChatReplayExpiredError,
    ChatRunReplayStore,
    ReplayRetentionPolicy,
)
from ..services.secret_store import redact_sensitive_fields

router = APIRouter(tags=["Chat"])
logger = logging.getLogger(__name__)

MAX_CHAT_RUN_EVENTS = 2_048
MAX_CHAT_RUN_ANSWER_CHARS = 256_000
MAX_CHAT_RUN_REPLAY_CHARS = 768_000

SSEEventName = Literal[
    "text_delta",
    "tool_call_start",
    "tool_call_result",
    "error",
    "final_answer",
    "done",
]


class SSEEventEnvelope(TypedDict):
    """Identity shared by every event in one conversation response."""

    thread_id: str
    sequence: int


class TextDeltaPayload(SSEEventEnvelope):
    delta: str


class ErrorPayload(SSEEventEnvelope):
    code: AgentStreamErrorCode
    message: str


class FinalAnswerPayload(SSEEventEnvelope):
    run_id: str
    text: str


class DonePayload(SSEEventEnvelope):
    pass


class CancelledDonePayload(DonePayload):
    reason: Literal["cancelled"]


class ToolCallStartPayload(SSEEventEnvelope):
    name: str
    arguments: dict


class ToolCallResultPayload(SSEEventEnvelope):
    name: str
    result: dict
    completed_during_cancellation: NotRequired[bool]


SSEPayload = (
    TextDeltaPayload
    | ToolCallStartPayload
    | ToolCallResultPayload
    | ErrorPayload
    | FinalAnswerPayload
    | DonePayload
    | CancelledDonePayload
)


class UnavailableAgentService:
    """Keep configuration failures inside the SSE event contract."""

    def __init__(self, error: ChatProviderConfigError) -> None:
        self._error = error

    def stream_reply(
        self,
        message: str,
        thread_id: str,
        cancellation: Event | None = None,
    ) -> Iterator[str]:
        raise self._error
        yield  # pragma: no cover - makes this method an iterator


class DisconnectAwareStreamingResponse(StreamingResponse):
    """Signal a detached run producer whenever delivery ends or disconnects.

    断连语义（有意取舍）：断连只停止事件投递，不取消生成。脱离的生产者会继续跑到完成，
    并把完整事件序列写入 replay store，客户端可凭 Last-Event-ID 重连取回终态答案。
    代价：断连后模型继续生成，token 继续消耗；如需真正停止，必须显式调用
    /api/chat/cancel。
    """

    def __init__(self, *args, disconnected: Event, **kwargs) -> None:
        self._disconnected = disconnected
        super().__init__(*args, **kwargs)

    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        finally:
            self._disconnected.set()


def _require_agent_resource(
    request: Request,
    attribute: str,
    unavailable_reason: ComponentReason,
) -> object:
    resource = getattr(request.app.state, attribute, None)
    if resource is None:
        raise HTTPException(status_code=503, detail=unavailable_reason)
    return resource


def get_agent_checkpointer(request: Request) -> AgentStateCheckpointer:
    """Return the process-wide checkpointer from the app lifespan state."""
    return cast(
        AgentStateCheckpointer,
        _require_agent_resource(request, "agent_checkpointer", AGENT_RUNTIME_UNAVAILABLE),
    )


def get_agent_store(request: Request) -> LongTermMemoryStore:
    """Return the process-wide long-term memory store from the app lifespan state."""
    return cast(
        LongTermMemoryStore,
        _require_agent_resource(request, "agent_store", AGENT_RUNTIME_UNAVAILABLE),
    )


def get_agent_run_registry(request: Request) -> AgentRunRegistry:
    """Return the process-wide registry shared by chat and cancellation requests."""
    return cast(
        AgentRunRegistry,
        _require_agent_resource(request, "agent_run_registry", AGENT_RUNTIME_UNAVAILABLE),
    )


def get_chat_run_replay_store(request: Request) -> ChatRunReplayStore:
    """Return the process-wide completed-run replay store."""
    return cast(
        ChatRunReplayStore,
        _require_agent_resource(request, "chat_run_replay_store", AGENT_STATE_UNAVAILABLE),
    )


def get_agent_service(
    db: Session = Depends(get_db),
    checkpointer: AgentStateCheckpointer = Depends(get_agent_checkpointer),
    store: LongTermMemoryStore = Depends(get_agent_store),
) -> AgentService | UnavailableAgentService:
    """Assemble the production Agent from the authoritative Setting values."""
    try:
        config = get_chat_provider_config(db)
    except ChatProviderConfigError as error:
        return UnavailableAgentService(error)
    from ..database import SessionLocal as current_session_local

    return build_supervisor_agent_service(
        OpenAISupervisorChatModel(config),
        TaskToolSet(session_factory=current_session_local),
        retrieval_tools=RetrievalToolSet(session_factory=current_session_local),
        settings_tools=SettingsTagToolSet(
            store=store.store,
            session_factory=current_session_local,
        ),
        checkpointer=checkpointer.saver,
        store=store.store,
    )


def _sse(event: SSEEventName, payload: SSEPayload, event_id: str) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"id: {event_id}\nevent: {event}\ndata: {data}\n\n"


@dataclass(frozen=True)
class ReplayCursor:
    thread_id: str
    run_id: str
    sequence: int

    def format(self) -> str:
        return f"{self.thread_id}:{self.run_id}:{self.sequence}"

    def sequence_from_event(self, event: str) -> int:
        event_id = event.split("\n", 1)[0].removeprefix("id: ")
        return self.parse(event_id, self.thread_id, self.run_id).sequence

    @classmethod
    def parse(cls, value: str, thread_id: str, run_id: str) -> "ReplayCursor":
        prefix = f"{thread_id}:{run_id}:"
        if not value.startswith(prefix):
            raise ValueError("Last-Event-ID 不属于当前对话运行。")
        try:
            sequence = int(value[len(prefix) :])
        except ValueError as error:
            raise ValueError("Last-Event-ID 格式无效。") from error
        if sequence < 0:
            raise ValueError("Last-Event-ID 格式无效。")
        return cls(thread_id=thread_id, run_id=run_id, sequence=sequence)


def _events_after_cursor(
    replay: tuple[str, ...], last_event_id: str | None, thread_id: str, run_id: str
) -> tuple[str, ...]:
    if last_event_id is None:
        return replay
    cursor = ReplayCursor.parse(last_event_id, thread_id, run_id)
    available_sequences = [cursor.sequence_from_event(event) for event in replay]
    if available_sequences and cursor.sequence > available_sequences[-1]:
        raise ValueError("Last-Event-ID 超出当前回放范围。")
    return tuple(
        event
        for event, event_sequence in zip(replay, available_sequences)
        if event_sequence > cursor.sequence
    )


@router.post("/api/chat")
def chat(
    request: ChatRequest,
    service: AgentService | UnavailableAgentService = Depends(get_agent_service),
    runs: AgentRunRegistry = Depends(get_agent_run_registry),
    replays: ChatRunReplayStore = Depends(get_chat_run_replay_store),
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
):
    """Stream one graph reply as replayable, ordered SSE events.

    断连语义（有意取舍）：客户端断连只停止 SSE 投递，不取消运行；生成继续跑到完成并
    写入 replay store，token 继续消耗，客户端可凭 Last-Event-ID 重连取回终态答案。
    如需真正停止，必须显式调用 /api/chat/cancel。
    """
    thread_id = request.thread_id or str(uuid4())
    run_id = str(request.run_id or uuid4())

    try:
        replay = replays.claim(thread_id, run_id, request.message)
    except ChatReplayExpiredError as error:
        raise HTTPException(status_code=410, detail=str(error)) from error
    except ChatReplayCapacityError as error:
        raise HTTPException(status_code=429, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    if replay is None and last_event_id is not None:
        replays.abandon(thread_id, run_id)
        raise HTTPException(
            status_code=410,
            detail="此前回放已过期、被清理或未能完成，请发起新的运行。",
        )
    if replay is not None:
        try:
            replay = _events_after_cursor(replay, last_event_id, thread_id, run_id)
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return StreamingResponse(
            iter(replay),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    def event_id(sequence: int) -> str:
        return ReplayCursor(thread_id, run_id, sequence).format()

    event_queue: Queue[object] = Queue(maxsize=64)
    producer_done = object()
    consumer_disconnected = Event()

    def publish(event: object) -> None:
        while not consumer_disconnected.is_set():
            try:
                event_queue.put(event, timeout=0.02)
                return
            except Full:
                continue

    def produce_events() -> None:
        sequence = 0
        answer_parts: list[str] = []
        emitted: list[str] = []
        replay_chars = 0
        answer_chars = 0
        successful = True
        completed = False
        capacity_exhausted = False

        try:
            with runs.track(thread_id) as cancellation:
                try:
                    for item in service.stream_reply(request.message, thread_id, cancellation):
                        observable_tool_event = isinstance(item, dict) and item.get("type") in {
                            "tool_call_start",
                            "tool_call_result",
                            "error",
                        }
                        if cancellation.is_set() and not observable_tool_event:
                            break
                        proposed_sequence = sequence + 1
                        item_event, item_successful = _stream_item_sse(
                            item,
                            thread_id,
                            proposed_sequence,
                            event_id(proposed_sequence),
                        )
                        proposed_answer_chars = answer_chars + (
                            len(item) if isinstance(item, str) else 0
                        )
                        if (
                            len(emitted) >= MAX_CHAT_RUN_EVENTS - 2
                            or proposed_answer_chars > MAX_CHAT_RUN_ANSWER_CHARS
                            or replay_chars + len(item_event) > MAX_CHAT_RUN_REPLAY_CHARS
                        ):
                            capacity_exhausted = True
                            cancellation.set()
                            successful = False
                            sequence += 1
                            limit_event = _sse(
                                "error",
                                {
                                    "thread_id": thread_id,
                                    "sequence": sequence,
                                    "code": INTERNAL_STREAM_ERROR_CODE,
                                    "message": "本次回复超过可保留的流式输出上限，请缩小请求范围后重试。",
                                },
                                event_id(sequence),
                            )
                            emitted.append(limit_event)
                            replay_chars += len(limit_event)
                            publish(limit_event)
                            logger.warning(
                                "chat_run_output_capacity_rejected",
                                extra={
                                    "event_count": len(emitted),
                                    "answer_character_count": proposed_answer_chars,
                                    "replay_character_count": replay_chars,
                                },
                            )
                            break
                        sequence = proposed_sequence
                        if isinstance(item, str):
                            answer_parts.append(item)
                            answer_chars = proposed_answer_chars
                        successful = successful and item_successful
                        emitted.append(item_event)
                        replay_chars += len(item_event)
                        publish(item_event)
                except (ChatProviderConfigError, ChatModelUnavailableError) as error:
                    successful = False
                    sequence += 1
                    error_event = _sse(
                        "error",
                        {
                            "thread_id": thread_id,
                            "sequence": sequence,
                            "code": CHAT_MODEL_UNAVAILABLE_CODE,
                            "message": str(error),
                        },
                        event_id(sequence),
                    )
                    emitted.append(error_event)
                    replay_chars += len(error_event)
                    publish(error_event)
                except AgentGenerationCancelled:
                    cancellation.set()
                cancelled = cancellation.is_set() and not capacity_exhausted

            terminal_events: list[str] = []
            if successful and not cancelled:
                sequence += 1
                terminal_events.append(
                    _sse(
                        "final_answer",
                        {
                            "thread_id": thread_id,
                            "run_id": run_id,
                            "sequence": sequence,
                            "text": "".join(answer_parts),
                        },
                        event_id(sequence),
                    )
                )
            sequence += 1
            done: DonePayload | CancelledDonePayload = {
                "thread_id": thread_id,
                "sequence": sequence,
            }
            if cancelled:
                done = {**done, "reason": "cancelled"}
            terminal_events.append(_sse("done", done, event_id(sequence)))
            emitted.extend(terminal_events)
            replays.complete(thread_id, run_id, request.message, emitted)
            completed = True
            for terminal_event in terminal_events:
                publish(terminal_event)
        except BaseException as error:
            publish(error)
        finally:
            if not completed:
                replays.abandon(thread_id, run_id)
            publish(producer_done)

    def events() -> Iterator[str]:
        try:
            runs.start_worker(produce_events, name=f"chat-run-{run_id}")
        except RuntimeError:
            replays.abandon(thread_id, run_id)
            raise
        while True:
            event = event_queue.get()
            if event is producer_done:
                return
            if isinstance(event, BaseException):
                raise event
            yield cast(str, event)

    return DisconnectAwareStreamingResponse(
        events(),
        disconnected=consumer_disconnected,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


__all__ = [
    "ChatReplayExpiredError",
    "ChatRunReplayStore",
    "ReplayRetentionPolicy",
    "router",
]


@router.post("/api/chat/cancel", response_model=ChatCancelResponse)
def cancel_chat(
    request: ChatCancelRequest,
    runs: AgentRunRegistry = Depends(get_agent_run_registry),
) -> ChatCancelResponse:
    """Stop active generation for one conversation without touching task progress."""
    return ChatCancelResponse(
        thread_id=request.thread_id,
        cancelled=runs.cancel(request.thread_id),
    )


def _stream_item_sse(item, thread_id: str, sequence: int, event_id: str) -> tuple[str, bool]:
    """Serialize a stream item and report whether the run remains successful."""
    if isinstance(item, str):
        return (
            _sse(
                "text_delta",
                {"thread_id": thread_id, "sequence": sequence, "delta": item},
                event_id,
            ),
            True,
        )
    if not isinstance(item, dict):
        return _unrecognized_item_sse(thread_id, sequence, event_id), False
    kind = item.get("type")
    if kind == "tool_call_start":
        return (
            _sse(
                "tool_call_start",
                {
                    "thread_id": thread_id,
                    "sequence": sequence,
                    "name": cast(str, item.get("name")),
                    "arguments": cast(dict, redact_sensitive_fields(item.get("arguments", {}))),
                },
                event_id,
            ),
            True,
        )
    if kind == "tool_call_result":
        result = item.get("result")
        successful = not isinstance(result, dict) or result.get("ok") is not False
        payload: ToolCallResultPayload = {
            "thread_id": thread_id,
            "sequence": sequence,
            "name": cast(str, item.get("name")),
            "result": cast(dict, redact_sensitive_fields(result)),
        }
        if item.get("completed_during_cancellation"):
            payload["completed_during_cancellation"] = True
        return (
            _sse(
                "tool_call_result",
                payload,
                event_id,
            ),
            successful,
        )
    if kind == "error":
        code = (
            TOOL_FAILURE_CODE
            if item.get("code") == TOOL_FAILURE_CODE
            else INTERNAL_STREAM_ERROR_CODE
        )
        return (
            _sse(
                "error",
                {
                    "thread_id": thread_id,
                    "sequence": sequence,
                    "code": code,
                    "message": str(item.get("message") or "对话服务发生错误。"),
                },
                event_id,
            ),
            False,
        )
    return _unrecognized_item_sse(thread_id, sequence, event_id), False


def _unrecognized_item_sse(thread_id: str, sequence: int, event_id: str) -> str:
    return _sse(
        "error",
        {
            "thread_id": thread_id,
            "sequence": sequence,
            "code": INTERNAL_STREAM_ERROR_CODE,
            "message": "对话服务返回了无法识别的事件。",
        },
        event_id,
    )
