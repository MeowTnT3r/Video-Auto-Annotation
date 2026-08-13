"""SSE conversation endpoint; task progress remains on the WebSocket route."""

import json
from collections.abc import Iterator
from typing import Literal, TypedDict, cast
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ..database import get_db
from ..schemas import ChatRequest
from ..services.agent import (
    AgentService,
    AgentStateCheckpointer,
    LongTermMemoryStore,
    OpenAIStreamingChatModel,
    build_agent_service,
)
from ..services.chat_provider_config import ChatProviderConfigError, get_chat_provider_config

router = APIRouter(tags=["Chat"])

SSEEventName = Literal["text_delta", "error", "done"]


class TextDeltaPayload(TypedDict):
    thread_id: str
    sequence: int
    delta: str


class ErrorPayload(TypedDict):
    thread_id: str
    sequence: int
    code: str
    message: str


class DonePayload(TypedDict):
    thread_id: str
    sequence: int


SSEPayload = TextDeltaPayload | ErrorPayload | DonePayload


class UnavailableAgentService:
    """Keep configuration failures inside the SSE event contract."""

    def __init__(self, error: ChatProviderConfigError) -> None:
        self._error = error

    def stream_reply(self, message: str, thread_id: str) -> Iterator[str]:
        raise self._error
        yield  # pragma: no cover - makes this method an iterator


def get_agent_checkpointer(request: Request) -> AgentStateCheckpointer:
    """Return the process-wide checkpointer from the app lifespan state."""
    return cast(AgentStateCheckpointer, request.app.state.agent_checkpointer)


def get_agent_store(request: Request) -> LongTermMemoryStore:
    """Return the process-wide long-term memory store from the app lifespan state."""
    return cast(LongTermMemoryStore, request.app.state.agent_store)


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
    return build_agent_service(
        OpenAIStreamingChatModel(config),
        checkpointer=checkpointer.saver,
        store=store.store,
    )


def _sse(event: SSEEventName, payload: SSEPayload) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {data}\n\n"


@router.post("/api/chat")
def chat(
    request: ChatRequest,
    service: AgentService | UnavailableAgentService = Depends(get_agent_service),
):
    """Stream one graph reply as replayable, ordered SSE events."""
    thread_id = request.thread_id or str(uuid4())

    def events() -> Iterator[str]:
        sequence = 0
        try:
            for delta in service.stream_reply(request.message, thread_id):
                sequence += 1
                yield _sse(
                    "text_delta",
                    {"thread_id": thread_id, "sequence": sequence, "delta": delta},
                )
        except ChatProviderConfigError as error:
            sequence += 1
            yield _sse(
                "error",
                {
                    "thread_id": thread_id,
                    "sequence": sequence,
                    "code": "chat_model_unavailable",
                    "message": str(error),
                },
            )
        sequence += 1
        yield _sse("done", {"thread_id": thread_id, "sequence": sequence})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
