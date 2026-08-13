"""Supervisor graph: intent routing to sub-agents with a tool-calling loop.

The supervisor classifies the latest user message and routes it either to the
chat sub-agent (plain streaming answer) or the task-management sub-agent
(function-calling loop over thin task-engine tools). Later P2 slices plug
additional sub-agents into the same conditional routing seam.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import StreamWriter

from .service import (
    AgentService,
    ChatTurn,
    ConversationState,
    inject_memories,
    messages_to_prompt,
)
from .store import recall_memories
from .task_tools import ToolSpec

#: 任务工具循环的安全阀：连续调用超过该次数后直接收束，防止模型空转。
MAX_TOOL_STEPS = 6

SUPERVISOR_SYSTEM_PROMPT = (
    "你是视频标注系统的消息路由器。判断用户最新消息的意图："
    "若涉及标注任务的创建、查询、重试或取消，回答 task；否则回答 chat。"
    "只输出一个单词，不要输出其他内容。"
)

TASK_AGENT_SYSTEM_PROMPT = (
    "你是视频标注系统的任务管理助手。根据用户需求调用可用工具完成标注任务的"
    "创建、查询、重试或取消；工具执行结果会回传给你，若工具失败请用中文向用户"
    "说明原因，不要输出技术错误码；最终用自然语言中文总结结果。"
)


@dataclass(frozen=True)
class ToolCall:
    """One function call requested by the chat model."""

    name: str
    arguments: dict[str, Any]


class SupervisorChatModel(Protocol):
    """Model contract the Supervisor graph needs.

    ``classify`` decides the route, ``choose_tool`` proposes zero or more
    function calls, and ``stream`` yields the final natural-language answer.
    Deterministic test replacements implement the same three methods.
    """

    def classify(self, prompt: str) -> str: ...

    def choose_tool(
        self,
        prompt: str,
        tools: Sequence[ToolSpec],
    ) -> list[ToolCall]: ...

    def stream(self, prompt: str) -> Iterator[str]: ...


class ToolSet(Protocol):
    """Registry of tools the task sub-agent may call."""

    @property
    def specs(self) -> Sequence[ToolSpec]: ...

    def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


class SupervisorState(ConversationState):
    """Conversation state plus the supervisor's routing decision."""

    route: Literal["task", "chat"]


class ToolCallStartEvent(TypedDict):
    """SSE-facing event emitted before a tool executes."""

    type: Literal["tool_call_start"]
    name: str
    arguments: dict[str, Any]


class ToolCallResultEvent(TypedDict):
    """SSE-facing event emitted after a tool finishes, success or failure."""

    type: Literal["tool_call_result"]
    name: str
    result: dict[str, Any]


def _latest_user_message(messages: Sequence[ChatTurn]) -> str:
    for turn in reversed(messages):
        if turn["role"] == "user":
            return turn["content"]
    return ""


def _base_prompt(messages: Sequence[ChatTurn], store) -> str:
    prompt = messages_to_prompt(list(messages))
    if store is not None:
        prompt = inject_memories(prompt, recall_memories(store))
    return prompt


def _render_tool_result(name: str, result: dict[str, Any]) -> str:
    if result.get("ok"):
        data = result.get("data")
        return f"工具 {name} 调用成功，结果：{json.dumps(data, ensure_ascii=False)}"
    error = result.get("error", "未知错误")
    return f"工具 {name} 调用失败：{error}"


def _stream_answer(
    model: SupervisorChatModel,
    prompt: str,
    writer: StreamWriter,
) -> dict[str, object]:
    deltas: list[str] = []
    for delta in model.stream(prompt):
        deltas.append(delta)
        writer(delta)
    return {"messages": [{"role": "assistant", "content": "".join(deltas)}]}


def build_supervisor_agent_service(
    model: SupervisorChatModel,
    tools: ToolSet,
    *,
    checkpointer=None,
    store=None,
) -> AgentService:
    """Assemble the Supervisor graph around an injected model and tool set.

    ``checkpointer`` and ``store`` have the same lazy, optional semantics as
    ``build_agent_service``: without them the graph still runs for contract
    tests that only inspect streaming and routing behavior.
    """

    def supervisor(state: SupervisorState) -> dict[str, str]:
        route = model.classify(_latest_user_message(state["messages"])).strip().lower()
        if route in {"task", "chat"}:
            return {"route": route}
        return {"route": "chat"}

    def chat_agent(
        state: SupervisorState,
        writer: StreamWriter,
    ) -> dict[str, object]:
        return _stream_answer(model, _base_prompt(state["messages"], store), writer)

    def task_agent(
        state: SupervisorState,
        writer: StreamWriter,
    ) -> dict[str, object]:
        prompt = _base_prompt(state["messages"], store)
        steps = 0
        while steps < MAX_TOOL_STEPS:
            calls = model.choose_tool(prompt, list(tools.specs))
            if not calls:
                break
            for call in calls:
                writer(
                    {
                        "type": "tool_call_start",
                        "name": call.name,
                        "arguments": call.arguments,
                    }
                )
                result = tools.execute(call.name, call.arguments)
                writer(
                    {
                        "type": "tool_call_result",
                        "name": call.name,
                        "result": result,
                    }
                )
                prompt = f"{prompt}\n\n{_render_tool_result(call.name, result)}"
            steps += 1

        if steps >= MAX_TOOL_STEPS:
            answer = "抱歉，任务操作连续多次调用工具仍未完成，请稍后重试。"
            writer(answer)
            return {"messages": [{"role": "assistant", "content": answer}]}
        return _stream_answer(model, prompt, writer)

    builder = StateGraph(SupervisorState)
    builder.add_node("supervisor", supervisor)
    builder.add_node("chat_agent", chat_agent)
    builder.add_node("task_agent", task_agent)
    builder.add_edge(START, "supervisor")
    builder.add_conditional_edges(
        "supervisor",
        lambda state: state["route"],
        {"chat": "chat_agent", "task": "task_agent"},
    )
    builder.add_edge("chat_agent", END)
    builder.add_edge("task_agent", END)
    return AgentService(builder.compile(checkpointer=checkpointer))
