"""OpenAI-compatible streaming model adapter for conversations."""

from collections.abc import Iterator

from openai import OpenAI

from ..chat_provider_config import ChatProviderConfig


class OpenAIStreamingChatModel:
    """Translate the configured Provider stream into plain text deltas."""

    def __init__(self, config: ChatProviderConfig) -> None:
        self._model = config.model
        self._client = OpenAI(api_key=config.api_key, base_url=config.base_url)

    def stream(self, prompt: str) -> Iterator[str]:
        stream = self._client.chat.completions.create(
            model=self._model,
            messages=[{"role": "user", "content": prompt}],
            stream=True,
        )
        for chunk in stream:
            if chunk.choices and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content
