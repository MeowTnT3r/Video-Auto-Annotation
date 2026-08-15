"""SSE conversation endpoint; task progress remains on the WebSocket route."""

import json
from collections.abc import Iterator
from threading import Event
from typing import Literal, TypedDict, cast
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ..database import SessionLocal, get_db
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


def get_agent_checkpointer(request: Request) -> AgentStateCheckpointer:
    """Return the process-wide checkpointer from the app lifespan state."""
    return cast(AgentStateCheckpointer, request.app.state.agent_checkpointer)


def get_agent_store(request: Request) -> LongTermMemoryStore:
    """Return the process-wide long-term memory store from the app lifespan state."""
    return cast(LongTermMemoryStore, request.app.state.agent_store)


def get_agent_run_registry(request: Request) -> AgentRunRegistry:
    """Return the process-wide registry shared by chat and cancellation requests."""
    return cast(AgentRunRegistry, request.app.state.agent_run_registry)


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
    return build_supervisor_agent_service(
        OpenAISupervisorChatModel(config),
        TaskToolSet(db),
        retrieval_tools=RetrievalToolSet(db, session_factory=SessionLocal),
        settings_tools=SettingsTagToolSet(db, store=store.store),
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
):
    """Stream one graph reply as replayable, ordered SSE events."""
    thread_id = request.thread_id or str(uuid4())
    run_id = str(uuid4())

    def event_id(sequence: int) -> str:
        return f"{thread_id}:{run_id}:{sequence}"

    def events() -> Iterator[str]:
        sequence = 0
        answer_parts: list[str] = []
        successful = True
        with runs.track(thread_id) as cancellation:
            try:
                for item in service.stream_reply(request.message, thread_id, cancellation):
                    if cancellation.is_set():
                        break
                    if isinstance(item, str):
                        answer_parts.append(item)
                    elif not _is_success_stream_item(item):
                        successful = False
                    sequence += 1
                    yield _stream_item_sse(item, thread_id, sequence, event_id(sequence))
            except (ChatProviderConfigError, ChatModelUnavailableError) as error:
                successful = False
                sequence += 1
                yield _sse(
                    "error",
                    {
                        "thread_id": thread_id,
                        "sequence": sequence,
                        "code": CHAT_MODEL_UNAVAILABLE_CODE,
                        "message": str(error),
                    },
                    event_id(sequence),
                )
            except AgentGenerationCancelled:
                cancellation.set()
            if successful and not cancellation.is_set():
                sequence += 1
                yield _sse(
                    "final_answer",
                    {
                        "thread_id": thread_id,
                        "run_id": run_id,
                        "sequence": sequence,
                        "text": "".join(answer_parts),
                    },
                    event_id(sequence),
                )
            sequence += 1
            done: DonePayload | CancelledDonePayload = {
                "thread_id": thread_id,
                "sequence": sequence,
            }
            if cancellation.is_set():
                done = {**done, "reason": "cancelled"}
            yield _sse("done", done, event_id(sequence))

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


def _stream_item_sse(item, thread_id: str, sequence: int, event_id: str) -> str:
    """Serialize one graph stream item into its SSE event."""
    if isinstance(item, str):
        return _sse(
            "text_delta",
            {"thread_id": thread_id, "sequence": sequence, "delta": item},
            event_id,
        )
    if not isinstance(item, dict):
        return _unrecognized_item_sse(thread_id, sequence, event_id)
    kind = item.get("type")
    if kind == "tool_call_start":
        return _sse(
            "tool_call_start",
            {
                "thread_id": thread_id,
                "sequence": sequence,
                "name": cast(str, item.get("name")),
                "arguments": cast(dict, redact_sensitive_fields(item.get("arguments", {}))),
            },
            event_id,
        )
    if kind == "tool_call_result":
        return _sse(
            "tool_call_result",
            {
                "thread_id": thread_id,
                "sequence": sequence,
                "name": cast(str, item.get("name")),
                "result": cast(dict, redact_sensitive_fields(item.get("result"))),
            },
            event_id,
        )
    if kind == "error":
        code = (
            TOOL_FAILURE_CODE
            if item.get("code") == TOOL_FAILURE_CODE
            else INTERNAL_STREAM_ERROR_CODE
        )
        return _sse(
            "error",
            {
                "thread_id": thread_id,
                "sequence": sequence,
                "code": code,
                "message": str(item.get("message") or "对话服务发生错误。"),
            },
            event_id,
        )
    return _unrecognized_item_sse(thread_id, sequence, event_id)


def _is_success_stream_item(item: object) -> bool:
    """Return whether a non-text item can belong to a successful run."""
    if not isinstance(item, dict):
        return False
    kind = item.get("type")
    if kind == "tool_call_start":
        return True
    if kind == "tool_call_result":
        result = item.get("result")
        return not isinstance(result, dict) or result.get("ok") is not False
    return False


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
