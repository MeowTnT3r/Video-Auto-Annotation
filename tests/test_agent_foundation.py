"""LangGraph dependency foundation tests."""

from web.backend.services.agent.foundation import build_minimal_agent_graph


class ScriptedChatModel:
    """Deterministic chat-model replacement that never performs network I/O."""

    def __init__(self, replies: list[str]) -> None:
        self._replies = iter(replies)
        self.prompts: list[str] = []

    def invoke(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return next(self._replies)


def test_minimal_graph_runs_with_injected_scripted_chat_model() -> None:
    model = ScriptedChatModel(["第一条确定性回答", "第二条确定性回答"])
    graph = build_minimal_agent_graph(model)

    first = graph.invoke({"message": "你好"})
    second = graph.invoke({"message": "继续"})

    assert first == {"message": "你好", "response": "第一条确定性回答"}
    assert second == {"message": "继续", "response": "第二条确定性回答"}
    assert model.prompts == ["你好", "继续"]
