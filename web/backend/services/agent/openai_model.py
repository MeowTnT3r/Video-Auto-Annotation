"""OpenAI-compatible model adapters for conversations."""

import json
from typing import Any
from collections.abc import Iterator, Sequence

from openai import OpenAI
from openai.types.chat import ChatCompletionFunctionToolParam

from ..chat_provider_config import ChatProviderConfig
from .material_matching import (
    MATERIAL_DECOMPOSITION_SYSTEM_PROMPT,
    StoryboardQuery,
    normalize_storyboards,
)
from .supervisor import (
    AgentRoute,
    ROUTE_NODE_NAMES,
    SUPERVISOR_SYSTEM_PROMPT,
    ToolCall,
    parse_agent_route,
)
from .service import ChatModelUnavailableError
from .task_tools import ToolSpec


class OpenAIStreamingChatModel:
    """Translate the configured Provider stream into plain text deltas."""

    def __init__(self, config: ChatProviderConfig) -> None:
        self._model = config.model
        self._client = OpenAI(
            api_key=config.api_key,
            base_url=config.base_url,
            timeout=config.timeout_seconds,
        )

    def stream(self, prompt: str) -> Iterator[str]:
        stream = self._client.chat.completions.create(
            model=self._model,
            messages=[{"role": "user", "content": prompt}],
            stream=True,
        )
        for chunk in stream:
            if chunk.choices and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content


def _to_openai_tool(spec: ToolSpec) -> ChatCompletionFunctionToolParam:
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
        },
    }


def _parse_tool_arguments(raw: str | None) -> dict:
    try:
        parsed = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


class OpenAISupervisorChatModel(OpenAIStreamingChatModel):
    """Supervisor contract backed by one OpenAI-compatible chat endpoint."""

    def classify(self, prompt: str) -> AgentRoute:
        response = self._client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": SUPERVISOR_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
            # Reasoning-capable providers can spend part of this budget before
            # emitting the final one-word route. Eight tokens made MiMo V2.5
            # finish without a route and silently fall back to plain chat.
            max_tokens=1024,
        )
        choice = response.choices[0]
        text = (choice.message.content or "").strip().lower()
        if choice.finish_reason == "length":
            raise ChatModelUnavailableError("对话 Provider 路由响应被截断，请稍后重试。")
        if not any(text.startswith(route) for route in ROUTE_NODE_NAMES):
            raise ChatModelUnavailableError("对话 Provider 路由响应无效，请稍后重试。")
        return parse_agent_route(text)

    def choose_tool(
        self,
        prompt: str,
        tools: Sequence[ToolSpec],
        system_prompt: str,
    ) -> list[ToolCall]:
        response = self._client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            tools=[_to_openai_tool(spec) for spec in tools],
            tool_choice="auto",
            temperature=0.0,
        )
        message = response.choices[0].message
        if not message.tool_calls:
            return []
        calls: list[ToolCall] = []
        for tool_call in message.tool_calls:
            function = getattr(tool_call, "function", None)
            if function is None:
                continue
            calls.append(
                ToolCall(
                    name=function.name,
                    arguments=_parse_tool_arguments(function.arguments),
                )
            )
        return calls

    def decompose_storyboards(self, prompt: str) -> list[StoryboardQuery]:
        response = self._client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": MATERIAL_DECOMPOSITION_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
        )
        raw = response.choices[0].message.content or ""
        try:
            payload: Any = json.loads(raw)
        except json.JSONDecodeError:
            return []
        values = payload.get("storyboards") if isinstance(payload, dict) else None
        return normalize_storyboards(values if isinstance(values, list) else [])
