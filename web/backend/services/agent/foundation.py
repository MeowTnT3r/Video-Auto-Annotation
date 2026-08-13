"""Small, dependency-light LangGraph assembly seam for the Agent layer."""

from typing import Protocol, TypedDict

from langgraph.graph import END, START, StateGraph


class ChatModel(Protocol):
    """Minimal model contract required by the first Agent graph."""

    def invoke(self, prompt: str) -> str:
        """Return one response for ``prompt``."""


class AgentGraphState(TypedDict):
    """Externally observable input and output of the minimal graph."""

    message: str
    response: str


def build_minimal_agent_graph(model: ChatModel):
    """Compile a one-node graph around an injected chat model.

    This tracer graph intentionally has no model construction or network
    behavior. Later P2 slices can supply either the configured production
    model or a deterministic test replacement through the same seam.
    """

    def respond(state: AgentGraphState) -> dict[str, str]:
        return {"response": model.invoke(state["message"])}

    builder = StateGraph(AgentGraphState)
    builder.add_node("respond", respond)
    builder.add_edge(START, "respond")
    builder.add_edge("respond", END)
    return builder.compile()
