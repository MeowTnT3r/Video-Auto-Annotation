"""Conversation Agent service boundary tests."""

from web.backend.services.agent import build_agent_service

from .chat_fakes import ScriptedStreamingChatModel


def test_agent_service_runs_graph_and_returns_ordered_text_deltas() -> None:
    model = ScriptedStreamingChatModel(["你", "好", "！"])
    service = build_agent_service(model)

    deltas = list(service.stream_reply("请打个招呼", "thread-one"))

    assert deltas == ["你", "好", "！"]
    assert model.prompts == ["请打个招呼"]
