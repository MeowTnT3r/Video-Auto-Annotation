"""Deterministic conversation fakes shared by public-boundary tests."""

import time
from typing import Any


def wait_for_completed_replay(
    store: Any,
    thread_id: str,
    run_id: str,
    message: str,
    timeout: float = 5,
) -> tuple[str, ...]:
    """Wait until a background chat producer has persisted its replay."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            replay = store.claim(thread_id, run_id, message)
        except ValueError as error:
            if "正在进行" not in str(error):
                raise
            if time.monotonic() >= deadline:
                raise AssertionError("disconnected run did not persist its replay in time")
            time.sleep(0.01)
            continue
        assert replay is not None
        return replay


class ScriptedStreamingChatModel:
    """Yield scripted chunks without performing network I/O."""

    def __init__(self, chunks: list[str]) -> None:
        self._chunks = chunks
        self.prompts: list[str] = []

    def stream(self, prompt: str):
        self.prompts.append(prompt)
        yield from self._chunks


class ScriptedSupervisorModel:
    """Deterministic Supervisor replacement: scripted routes, tool calls, answers."""

    def __init__(
        self,
        routes: list[str] | None = None,
        tool_calls: list[list[object]] | None = None,
        answers: list[list[str]] | None = None,
        storyboards: list[list[dict]] | None = None,
    ) -> None:
        self._routes = list(routes or [])
        self._tool_calls = [list(calls) for calls in (tool_calls or [])]
        self._answers = [list(chunks) for chunks in (answers or [])]
        self._storyboards = [list(items) for items in (storyboards or [])]
        self.classify_prompts: list[str] = []
        self.choose_prompts: list[str] = []
        self.choose_system_prompts: list[str] = []
        self.stream_prompts: list[str] = []
        self.decompose_prompts: list[str] = []

    def classify(self, prompt: str) -> str:
        self.classify_prompts.append(prompt)
        return self._routes.pop(0) if self._routes else "chat"

    def choose_tool(self, prompt: str, tools, system_prompt: str = ""):
        self.choose_prompts.append(prompt)
        self.choose_system_prompts.append(system_prompt)
        return self._tool_calls.pop(0) if self._tool_calls else []

    def stream(self, prompt: str):
        self.stream_prompts.append(prompt)
        yield from (self._answers.pop(0) if self._answers else [""])

    def decompose_storyboards(self, prompt: str) -> list[dict]:
        self.decompose_prompts.append(prompt)
        return self._storyboards.pop(0) if self._storyboards else []


class StubToolSet:
    """Tool-set replacement: records calls and returns scripted results."""

    def __init__(self, results: dict[str, dict] | None = None) -> None:
        self.specs: list = []
        self._results = dict(results or {})
        self.calls: list[tuple[str, dict]] = []

    def execute(self, name: str, arguments: dict) -> dict:
        self.calls.append((name, arguments))
        return self._results[name]
