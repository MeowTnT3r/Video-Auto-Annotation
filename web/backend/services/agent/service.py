"""Conversation Agent service assembled around the tracer LangGraph."""

from collections.abc import Iterable, Iterator
from typing import Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import StreamWriter


class StreamingChatModel(Protocol):
    """Small streaming contract shared by production and deterministic models."""

    def stream(self, prompt: str) -> Iterable[str]:
        """Yield ordered text deltas for one user prompt."""


class ConversationState(TypedDict):
    """Public input/output state of the first conversation graph."""

    message: str


class AgentService:
    """Runs the conversation graph and exposes its ordered response deltas."""

    def __init__(self, graph) -> None:
        self._graph = graph

    def stream_reply(self, message: str) -> Iterator[str]:
        yield from self._graph.stream({"message": message}, stream_mode="custom")


def build_agent_service(model: StreamingChatModel) -> AgentService:
    """Assemble the tracer conversation graph around an injected model."""

    def respond(state: ConversationState, writer: StreamWriter) -> dict[str, object]:
        for delta in model.stream(state["message"]):
            writer(delta)
        return {}

    builder = StateGraph(ConversationState)
    # LangGraph injects StreamWriter at runtime; its add_node overload omits that
    # supported callable shape from the published type hints.
    builder.add_node("respond", respond)  # type: ignore[arg-type]
    builder.add_edge(START, "respond")
    builder.add_edge("respond", END)
    return AgentService(builder.compile())
