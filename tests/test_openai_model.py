"""OpenAI-compatible Supervisor adapter contract tests."""

from types import SimpleNamespace
from typing import Any, cast

import pytest

from web.backend.services.agent import ChatModelUnavailableError
from web.backend.services.agent.openai_model import OpenAISupervisorChatModel


class _RecordingCompletions:
    def __init__(self, content: str, finish_reason: str = "stop") -> None:
        self.content = content
        self.finish_reason = finish_reason
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        message = SimpleNamespace(content=self.content)
        choice = SimpleNamespace(
            message=message,
            finish_reason=self.finish_reason,
        )
        return SimpleNamespace(choices=[choice])


def _model_with(completions: _RecordingCompletions) -> OpenAISupervisorChatModel:
    model = object.__new__(OpenAISupervisorChatModel)
    model._model = "mimo-v2.5"
    cast(Any, model)._client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions)
    )
    return model


def test_supervisor_classification_allows_reasoning_model_output_budget() -> None:
    """MiMo V2.5 must have enough room to emit its final one-word route."""
    completions = _RecordingCompletions("task")
    model = _model_with(completions)

    assert model.classify("创建一个标注任务") == "task"
    assert completions.calls[0]["max_tokens"] >= 1024


@pytest.mark.parametrize(
    ("content", "finish_reason"),
    [("", "length"), ("", "stop"), ("not-a-route", "stop")],
)
def test_supervisor_classification_rejects_missing_or_invalid_route(
    content: str,
    finish_reason: str,
) -> None:
    model = _model_with(_RecordingCompletions(content, finish_reason))

    with pytest.raises(ChatModelUnavailableError, match="路由"):
        model.classify("创建一个标注任务")
