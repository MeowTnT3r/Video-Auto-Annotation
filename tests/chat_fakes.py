"""Deterministic conversation fakes shared by public-boundary tests."""


class ScriptedStreamingChatModel:
    """Yield scripted chunks without performing network I/O."""

    def __init__(self, chunks: list[str]) -> None:
        self._chunks = chunks
        self.prompts: list[str] = []

    def stream(self, prompt: str):
        self.prompts.append(prompt)
        yield from self._chunks
