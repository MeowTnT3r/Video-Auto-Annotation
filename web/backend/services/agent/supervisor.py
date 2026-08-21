"""Supervisor graph: intent routing to sub-agents with a tool-calling loop.

The supervisor classifies the latest user message and routes it to the chat
sub-agent (plain streaming answer), task-management, retrieval, or settings/tag
sub-agents (function-calling loops over thin business-capability wrappers).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Hashable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.types import StreamWriter

from ...input_limits import MAX_MEMORY_WRITES_PER_TURN
from .formatting import format_seconds
from .service import (
    AgentService,
    ChatTurn,
    ConversationState,
    MAX_MODEL_CONTEXT_CHARS,
    bound_model_prompt,
    inject_memories,
    invoke_chat_model,
    messages_to_prompt,
    stream_model_reply,
)
from .material_matching import build_material_matching_subgraph
from .store import recall_memories
from .task_tools import ToolSpec
from .tool_execution import execute_tool_with_events

logger = logging.getLogger(__name__)

#: 任务工具循环的安全阀：连续调用超过该次数后直接收束，防止模型空转。
MAX_TOOL_STEPS = 6
MAX_TOOL_RESULT_CONTEXT_CHARS = 4_000
TOOL_RESULT_TRUNCATION_NOTICE = "[工具结果已按上下文预算截断]"
OLDER_TOOL_RESULTS_TRUNCATION_NOTICE = "[较早工具结果已按上下文预算截断]"

SUPERVISOR_SYSTEM_PROMPT = (
    "你是视频标注系统的消息路由器。判断用户最新消息的意图："
    "若涉及标注任务的创建、查询、重试或取消，回答 task；"
    "若涉及知识库检索（找素材、问视频内容）或重新入库，回答 search；"
    "若用户提交脚本或文案并要求按分镜推荐素材，回答 material；"
    "若涉及标签的查询、创建、启停、Provider 配置状态，或明确要求长期记住"
    "某项偏好或事实，回答 settings；"
    "其他回答 chat。"
    "只输出一个单词，不要输出其他内容。"
)

TASK_AGENT_SYSTEM_PROMPT = (
    "你是视频标注系统的任务管理助手。根据用户需求调用可用工具完成标注任务的"
    "创建、查询、重试或取消；工具执行结果会回传给你，若工具失败请用中文向用户"
    "说明原因，不要输出技术错误码；最终用自然语言中文总结结果。"
)

RETRIEVAL_AGENT_SYSTEM_PROMPT = (
    "你是视频标注系统的检索助手。用户询问视频素材时先调用 search_videos "
    "检索知识库，再根据结果用中文回答并引用来源编号；需要让入库失败的"
    "标注记录重新入库时调用 reingest_annotation。没有命中时明确告知用户"
    "没有匹配素材；工具失败时用中文说明原因，不要输出技术错误码。"
)

SETTINGS_AGENT_SYSTEM_PROMPT = (
    "你是视频标注系统的设置与标签助手。根据用户需求调用工具查询或创建标签、"
    "启用或停用标签，以及查询 Provider 配置状态；工具执行结果会回传给你。"
    "配置中的密钥只能以掩码显示，绝不能在回答中复述明文密钥；工具失败时用中文"
    "说明原因，不要输出技术错误码；用户明确要求记住偏好或事实时调用"
    " remember_memory；最终用自然语言中文总结结果。"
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
        system_prompt: str,
    ) -> list[ToolCall]: ...

    def stream(self, prompt: str) -> Iterator[str]: ...

    def decompose_storyboards(self, prompt: str) -> Sequence[Any]: ...


class ToolSet(Protocol):
    """Registry of tools the task sub-agent may call."""

    @property
    def specs(self) -> Sequence[ToolSpec]: ...

    def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


AgentRoute = Literal["task", "search", "material", "settings", "chat"]

ROUTE_NODE_NAMES: dict[AgentRoute, str] = {
    "chat": "chat_agent",
    "task": "task_agent",
    "search": "search_agent",
    "material": "material_agent",
    "settings": "settings_agent",
}


def parse_agent_route(value: str) -> AgentRoute:
    """Normalize model output into the registered route domain."""
    normalized = value.strip().lower()
    for route in ROUTE_NODE_NAMES:
        if normalized.startswith(route):
            return route
    return "chat"


class SupervisorState(ConversationState):
    """Conversation state plus the supervisor's routing decision."""

    route: AgentRoute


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


class ToolFailureEvent(TypedDict):
    """SSE-facing error emitted when a business tool reports failure."""

    type: Literal["error"]
    code: Literal["tool_failure"]
    message: str


def _latest_user_message(messages: Sequence[ChatTurn]) -> str:
    for turn in reversed(messages):
        if turn["role"] == "user":
            return turn["content"]
    return ""


def _base_prompt(messages: Sequence[ChatTurn], store) -> str:
    prompt = messages_to_prompt(list(messages))
    if store is not None:
        prompt = inject_memories(prompt, recall_memories(store))
    return bound_model_prompt(prompt)


def _render_tool_result(name: str, result: dict[str, Any]) -> str:
    if result.get("ok"):
        data = result.get("data")
        return f"工具 {name} 调用成功，结果：{json.dumps(data, ensure_ascii=False)}"
    error = result.get("error", "未知错误")
    return f"工具 {name} 调用失败：{error}"


def _bounded_tool_prompt(
    base_prompt: str,
    tool_results: list[str],
    rendered_result: str,
) -> tuple[str, list[str]]:
    """Retain current intent and the newest tool result inside one prompt budget."""
    rendered_result_truncated = len(rendered_result) > MAX_TOOL_RESULT_CONTEXT_CHARS
    if rendered_result_truncated:
        rendered_result = (
            rendered_result[: MAX_TOOL_RESULT_CONTEXT_CHARS - len(TOOL_RESULT_TRUNCATION_NOTICE)]
            + TOOL_RESULT_TRUNCATION_NOTICE
        )
    retained = [*tool_results, rendered_result]
    omitted = False
    while len(retained) > 1:
        candidate = "\n\n".join([base_prompt, *retained])
        if len(candidate) <= MAX_MODEL_CONTEXT_CHARS:
            if omitted or rendered_result_truncated:
                logger.info(
                    "agent_tool_context_truncated",
                    extra={
                        "retained_tool_result_count": len(retained),
                        "tool_result_truncated": rendered_result_truncated,
                        "older_tool_results_omitted": omitted,
                        "tool_result_character_limit": MAX_TOOL_RESULT_CONTEXT_CHARS,
                        "model_context_character_limit": MAX_MODEL_CONTEXT_CHARS,
                    },
                )
            return candidate, retained
        retained.pop(0)
        omitted = True

    latest = retained[0]
    notice = OLDER_TOOL_RESULTS_TRUNCATION_NOTICE if omitted else ""
    reserved = len(latest) + 2
    if notice:
        reserved += len(notice) + 2
    base_prompt = bound_model_prompt(base_prompt, MAX_MODEL_CONTEXT_CHARS - reserved)
    parts = [base_prompt]
    if notice:
        parts.append(notice)
    parts.append(latest)
    prompt = "\n\n".join(parts)
    if omitted or rendered_result_truncated:
        logger.info(
            "agent_tool_context_truncated",
            extra={
                "retained_tool_result_count": len(retained),
                "tool_result_truncated": rendered_result_truncated,
                "older_tool_results_omitted": omitted,
                "tool_result_character_limit": MAX_TOOL_RESULT_CONTEXT_CHARS,
                "model_context_character_limit": MAX_MODEL_CONTEXT_CHARS,
            },
        )
    return prompt, retained


def _render_citations(results: Sequence[dict[str, Any]]) -> str:
    """Deterministic source-citation footer derived from actual search hits."""
    if not results:
        return ""
    lines = ["来源引用："]
    for result in results:
        number = result.get("citation")
        file_name = str(result.get("file_name") or "未知文件")
        annotation_id = result.get("annotation_id")
        detail = ""
        start = result.get("start_seconds")
        end = result.get("end_seconds")
        if start is not None and end is not None:
            detail = f"，分段 {format_seconds(start)}–{format_seconds(end)} 秒"
        lines.append(f"{number}. {file_name}（标注记录 #{annotation_id}{detail}）")
    return "\n".join(lines)


def _stream_answer(
    model: SupervisorChatModel,
    prompt: str,
    writer: StreamWriter,
) -> dict[str, object]:
    deltas: list[str] = []
    for delta in stream_model_reply(model, prompt):
        deltas.append(delta)
        writer(delta)
    return {"messages": [{"role": "assistant", "content": "".join(deltas)}]}


def _run_tool_loop(
    model: SupervisorChatModel,
    tools: ToolSet,
    prompt: str,
    system_prompt: str,
    writer: StreamWriter,
) -> tuple[str, int, list[tuple[str, dict[str, Any]]]]:
    """Shared function-calling loop: emit tool events, feed results back.

    Returns the accumulated prompt, the number of tool-calling iterations, and
    the ordered ``(name, result)`` pairs so sub-agents can post-process the
    last successful call of a given tool without duplicating the loop.
    """
    steps = 0
    memory_writes = 0
    results: list[tuple[str, dict[str, Any]]] = []
    base_prompt = prompt
    prompt_tool_results: list[str] = []
    while steps < MAX_TOOL_STEPS:
        calls = invoke_chat_model(
            lambda: model.choose_tool(prompt, list(tools.specs), system_prompt)
        )
        if not calls:
            break
        memory_limit_reached = False
        for call in calls:
            operation: Callable[[], dict[str, Any]]
            if call.name == "remember_memory" and memory_writes >= MAX_MEMORY_WRITES_PER_TURN:
                operation = lambda: {
                    "ok": False,
                    "error": ("单次对话最多写入 " f"{MAX_MEMORY_WRITES_PER_TURN} 条长期记忆。"),
                }
                memory_limit_reached = True
            else:
                if call.name == "remember_memory":
                    memory_writes += 1
                operation = lambda: tools.execute(call.name, call.arguments)
            result, safe_result = execute_tool_with_events(
                name=call.name,
                arguments=call.arguments,
                operation=operation,
                failure_message="工具执行失败，请稍后重试。",
                writer=writer,
            )
            results.append((call.name, result))
            prompt, prompt_tool_results = _bounded_tool_prompt(
                base_prompt,
                prompt_tool_results,
                _render_tool_result(call.name, safe_result),
            )
            if memory_limit_reached:
                break
        steps += 1
        if memory_limit_reached:
            break
    return prompt, steps, results


def _last_successful_search(
    results: Sequence[tuple[str, dict[str, Any]]],
) -> dict[str, Any] | None:
    """Most recent successful ``search_videos`` data, if any."""
    for name, result in reversed(results):
        if name != "search_videos" or not result.get("ok"):
            continue
        data = result.get("data")
        if isinstance(data, dict) and isinstance(data.get("total"), int):
            return data
    return None


def _run_standard_tool_agent(
    model: SupervisorChatModel,
    tools: ToolSet,
    state: SupervisorState,
    writer: StreamWriter,
    system_prompt: str,
    loop_failure_answer: str,
    store,
) -> dict[str, object]:
    """Run the common prompt → tool loop → streamed answer sub-agent shape."""
    prompt = _base_prompt(state["messages"], store)
    prompt, steps, _results = _run_tool_loop(model, tools, prompt, system_prompt, writer)
    if steps >= MAX_TOOL_STEPS:
        writer(loop_failure_answer)
        return {"messages": [{"role": "assistant", "content": loop_failure_answer}]}
    return _stream_answer(model, prompt, writer)


class _EmptyToolSet:
    """Fallback registry when no retrieval tools are injected (contract tests)."""

    specs: Sequence[ToolSpec] = ()

    def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"ok": False, "error": f"未知工具：{name}"}


def build_supervisor_agent_service(
    model: SupervisorChatModel,
    tools: ToolSet,
    *,
    retrieval_tools: ToolSet | None = None,
    settings_tools: ToolSet | None = None,
    checkpointer=None,
    store=None,
) -> AgentService:
    """Assemble the Supervisor graph around an injected model and tool set.

    ``checkpointer`` and ``store`` have the same lazy, optional semantics as
    ``build_agent_service``: without them the graph still runs for contract
    tests that only inspect streaming and routing behavior.
    """
    retrieval = retrieval_tools if retrieval_tools is not None else _EmptyToolSet()
    settings = settings_tools if settings_tools is not None else _EmptyToolSet()
    material_graph = build_material_matching_subgraph(model, retrieval)

    def supervisor(state: SupervisorState) -> dict[str, str]:
        return {
            "route": parse_agent_route(
                invoke_chat_model(lambda: model.classify(_latest_user_message(state["messages"])))
            )
        }

    def chat_agent(
        state: SupervisorState,
        writer: StreamWriter,
    ) -> dict[str, object]:
        return _stream_answer(model, _base_prompt(state["messages"], store), writer)

    def task_agent(
        state: SupervisorState,
        writer: StreamWriter,
    ) -> dict[str, object]:
        return _run_standard_tool_agent(
            model,
            tools,
            state,
            writer,
            TASK_AGENT_SYSTEM_PROMPT,
            "抱歉，任务操作连续多次调用工具仍未完成，请稍后重试。",
            store,
        )

    def search_agent(
        state: SupervisorState,
        writer: StreamWriter,
    ) -> dict[str, object]:
        prompt = _base_prompt(state["messages"], store)
        prompt, steps, results = _run_tool_loop(
            model, retrieval, prompt, RETRIEVAL_AGENT_SYSTEM_PROMPT, writer
        )
        last_search = _last_successful_search(results)

        if steps >= MAX_TOOL_STEPS:
            answer = "抱歉，检索操作连续多次调用工具仍未完成，请稍后重试。"
            writer(answer)
            return {"messages": [{"role": "assistant", "content": answer}]}

        # 空库/无命中：确定性回答，不依赖模型措辞，也不以错误事件呈现。
        if last_search is not None and not last_search.get("total"):
            answer = "知识库中没有匹配的素材。"
            writer(answer)
            return {"messages": [{"role": "assistant", "content": answer}]}

        if last_search is not None:
            prompt = (
                f"{prompt}\n\n请根据上述检索结果回答用户问题，" "并在回答中引用来源编号（如 [1]）。"
            )

        deltas = list(stream_model_reply(model, prompt))
        for delta in deltas:
            writer(delta)
        content = "".join(deltas)
        if last_search is not None and last_search.get("total"):
            citations = _render_citations(last_search.get("results", []))
            if citations:
                suffix = "\n\n" + citations
                content += suffix
                writer(suffix)
        return {"messages": [{"role": "assistant", "content": content}]}

    def settings_agent(
        state: SupervisorState,
        writer: StreamWriter,
    ) -> dict[str, object]:
        return _run_standard_tool_agent(
            model,
            settings,
            state,
            writer,
            SETTINGS_AGENT_SYSTEM_PROMPT,
            "抱歉，设置或标签操作连续多次调用工具仍未完成，请稍后重试。",
            store,
        )

    def material_agent(
        state: SupervisorState,
        writer: StreamWriter,
    ) -> dict[str, object]:
        text_items: list[str] = []
        for item in material_graph.stream(
            {"script": _base_prompt(state["messages"], store)},
            stream_mode="custom",
        ):
            writer(item)
            if isinstance(item, str):
                text_items.append(item)
        return {"messages": [{"role": "assistant", "content": "\n\n".join(text_items)}]}

    builder = StateGraph(SupervisorState)
    builder.add_node("supervisor", supervisor)
    builder.add_node("chat_agent", chat_agent)
    builder.add_node("task_agent", task_agent)
    builder.add_node("search_agent", search_agent)
    builder.add_node("material_agent", material_agent)
    builder.add_node("settings_agent", settings_agent)
    builder.add_edge(START, "supervisor")
    builder.add_conditional_edges(
        "supervisor",
        lambda state: state["route"],
        cast(dict[Hashable, str], ROUTE_NODE_NAMES),
    )
    builder.add_edge("chat_agent", END)
    builder.add_edge("task_agent", END)
    builder.add_edge("search_agent", END)
    builder.add_edge("material_agent", END)
    builder.add_edge("settings_agent", END)
    return AgentService(builder.compile(checkpointer=checkpointer), checkpointer=checkpointer)
