"""SSE conversation endpoint; task progress remains on the WebSocket route."""

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from threading import Event, Lock
from typing import Literal, TypedDict, cast
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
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
from ..services.secret_store import redact_sensitive_fields

router = APIRouter(tags=["Chat"])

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


class ChatRunReplayStore:
    """Durable replay for completed idempotent chat runs."""

    def __init__(self, path: Path) -> None:
        self._lock = Lock()
        self._active: dict[tuple[str, str], str] = {}
        path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(str(path), check_same_thread=False)
        self._connection.execute("""
            CREATE TABLE IF NOT EXISTS chat_run_replays (
                thread_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                message_digest TEXT NOT NULL,
                events_json TEXT NOT NULL,
                PRIMARY KEY (thread_id, run_id)
            )
            """)
        self._connection.commit()

    @staticmethod
    def _message_digest(message: str) -> str:
        return hashlib.sha256(message.encode("utf-8")).hexdigest()

    def claim(self, thread_id: str, run_id: str, message: str) -> tuple[str, ...] | None:
        """Claim a new run or return its exact completed SSE replay."""
        key = (thread_id, run_id)
        message_digest = self._message_digest(message)
        with self._lock:
            completed = self._connection.execute(
                """
                SELECT message_digest, events_json
                FROM chat_run_replays
                WHERE thread_id = ? AND run_id = ?
                """,
                key,
            ).fetchone()
            if completed is not None:
                original_digest, events_json = completed
                if original_digest != message_digest:
                    raise ValueError("run_id 已用于另一条消息。")
                return tuple(json.loads(events_json))
            if key in self._active:
                raise ValueError("相同 run_id 的对话运行仍在进行中。")
            self._active[key] = message_digest
        return None

    def complete(self, thread_id: str, run_id: str, message: str, events: list[str]) -> None:
        key = (thread_id, run_id)
        with self._lock:
            self._active.pop(key, None)
            self._connection.execute(
                """
                INSERT INTO chat_run_replays (
                    thread_id, run_id, message_digest, events_json
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(thread_id, run_id) DO NOTHING
                """,
                (
                    thread_id,
                    run_id,
                    self._message_digest(message),
                    json.dumps(events, ensure_ascii=False),
                ),
            )
            self._connection.commit()

    def abandon(self, thread_id: str, run_id: str) -> None:
        """Release a run that ended before it produced terminal events."""
        with self._lock:
            self._active.pop((thread_id, run_id), None)

    def close(self) -> None:
        with self._lock:
            self._connection.close()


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


@router.post("/api/chat")
def chat(
    request: ChatRequest,
    service: AgentService | UnavailableAgentService = Depends(get_agent_service),
    runs: AgentRunRegistry = Depends(get_agent_run_registry),
    replays: ChatRunReplayStore = Depends(get_chat_run_replay_store),
):
    """Stream one graph reply as replayable, ordered SSE events."""
    thread_id = request.thread_id or str(uuid4())
    run_id = str(request.run_id or uuid4())

    try:
        replay = replays.claim(thread_id, run_id, request.message)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    if replay is not None:
        return StreamingResponse(
            iter(replay),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    def event_id(sequence: int) -> str:
        return f"{thread_id}:{run_id}:{sequence}"

    def events() -> Iterator[str]:
        sequence = 0
        answer_parts: list[str] = []
        emitted: list[str] = []
        successful = True
        completed = False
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
                        if isinstance(item, str):
                            answer_parts.append(item)
                        sequence += 1
                        item_event, item_successful = _stream_item_sse(
                            item, thread_id, sequence, event_id(sequence)
                        )
                        successful = successful and item_successful
                        emitted.append(item_event)
                        yield item_event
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
                    yield error_event
                except AgentGenerationCancelled:
                    cancellation.set()
                except GeneratorExit:
                    cancellation.set()
                    raise
                cancelled = cancellation.is_set()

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
            yield from terminal_events
        finally:
            if not completed:
                replays.abandon(thread_id, run_id)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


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
