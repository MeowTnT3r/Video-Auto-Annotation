"""Conversation Agent service assembled around the tracer LangGraph."""

from collections.abc import Iterable, Iterator
from operator import add
from typing import Annotated, Literal, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import StreamWriter

from .store import recall_memories


class StreamingChatModel(Protocol):
    """Small streaming contract shared by production and deterministic models."""

    def stream(self, prompt: str) -> Iterable[str]:
        """Yield ordered text deltas for one user prompt."""


class ChatTurn(TypedDict):
    """One user or assistant turn persisted in a conversation thread."""

    role: Literal["user", "assistant"]
    content: str


class ConversationState(TypedDict):
    """Public input/output state of the conversation graph."""

    messages: Annotated[list[ChatTurn], add]


class AgentService:
    """Runs the conversation graph and exposes its ordered response deltas."""

    def __init__(self, graph) -> None:
        self._graph = graph

    def stream_reply(self, message: str, thread_id: str) -> Iterator[str]:
        yield from self._graph.stream(
            {"messages": [{"role": "user", "content": message}]},
            {"configurable": {"thread_id": thread_id}},
            stream_mode="custom",
        )


def _messages_to_prompt(messages: list[ChatTurn]) -> str:
    """Render persisted turns into one prompt for the chat model.

    The first user turn is passed through unchanged to preserve the existing
    single-turn contract. Once history exists, turns are labelled so the model
    can resolve pronouns such as "the one from earlier".
    """
    if len(messages) == 1 and messages[0]["role"] == "user":
        return messages[0]["content"]

    lines: list[str] = []
    for turn in messages:
        speaker = "用户" if turn["role"] == "user" else "助手"
        lines.append(f"{speaker}：{turn['content']}")
    lines.append("助手：")
    return "\n".join(lines)


def _inject_memories(prompt: str, memories: list[str]) -> str:
    """Prefix recalled long-term memories so the model can use them."""
    if not memories:
        return prompt
    rendered = "\n".join(f"- {memory}" for memory in memories)
    return f"以下是此前记住的长期记忆，回答时可参考：\n{rendered}\n\n{prompt}"


def build_agent_service(
    model: StreamingChatModel,
    checkpointer=None,
    store=None,
) -> AgentService:
    """Assemble the conversation graph around an injected model.

    When a LangGraph checkpointer is supplied, the graph persists and restores
    ``messages`` by ``thread_id``. Without one the service remains useful for
    contract tests that only inspect streaming behavior. When a LangGraph
    ``SqliteStore`` is supplied, remembered preferences and facts are recalled
    by namespace and injected into the prompt before the model answers.
    """

    def respond(state: ConversationState, writer: StreamWriter) -> dict[str, object]:
        prompt = _messages_to_prompt(state["messages"])
        if store is not None:
            prompt = _inject_memories(prompt, recall_memories(store))
        deltas: list[str] = []
        for delta in model.stream(prompt):
            deltas.append(delta)
            writer(delta)
        return {
            "messages": [{"role": "assistant", "content": "".join(deltas)}]
        }

    builder = StateGraph(ConversationState)
    builder.add_node("respond", respond)
    builder.add_edge(START, "respond")
    builder.add_edge("respond", END)
    return AgentService(builder.compile(checkpointer=checkpointer))
