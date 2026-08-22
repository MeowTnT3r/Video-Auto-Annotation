"""Conversation Agent service assembled around the tracer LangGraph."""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager, nullcontext
import logging
from threading import Event
from typing import Annotated, Callable, Literal, Protocol, TypeVar, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import StreamWriter

from ...input_limits import validate_chat_message, validate_thread_id

from .cancellation import (
    AgentGenerationCancelled,
    cancellation_scope,
    iterate_cancellable,
    run_cancellable,
)
from .checkpoint import prune_thread_checkpoints
from .store import recall_memories

logger = logging.getLogger(__name__)

MAX_CONVERSATION_CONTEXT_MESSAGES = 24
MAX_CONVERSATION_CONTEXT_CHARS = 24_000
MAX_MODEL_CONTEXT_CHARS = 32_000
CONTEXT_TRUNCATION_NOTICE = "[较早对话已因上下文预算被截断]"
TURN_TRUNCATION_NOTICE = "[消息中段已因会话上下文预算被截断]"
CHECKPOINT_RECOVERY_GAP_NOTICE = "[此前对话历史状态已过期或被清理，本轮从当前消息继续]"
MODEL_PROMPT_TRUNCATION_NOTICE = "[较早提示内容已因模型上下文预算被截断]"


class StreamingChatModel(Protocol):
    """Small streaming contract shared by production and deterministic models."""

    def stream(self, prompt: str) -> Iterable[str]:
        """Yield ordered text deltas for one user prompt."""


class ChatModelUnavailableError(RuntimeError):
    """A configured conversation Provider failed during a graph run."""


ModelResult = TypeVar("ModelResult")


@contextmanager
def _translate_chat_model_errors() -> Iterator[None]:
    """Apply the shared Agent error contract around one Provider operation."""
    try:
        yield
    except AgentGenerationCancelled:
        raise
    except ChatModelUnavailableError:
        raise
    except Exception as error:
        raise ChatModelUnavailableError("对话 Provider 暂时不可用，请稍后重试。") from error


def invoke_chat_model(operation: Callable[[], ModelResult]) -> ModelResult:
    """Run one non-streaming Provider operation under the Agent error contract."""
    with _translate_chat_model_errors():
        return run_cancellable(operation)
    raise AssertionError("unreachable")


def stream_model_reply(model: StreamingChatModel, prompt: str) -> Iterator[str]:
    """Translate Provider failures into the Agent service error contract."""
    with _translate_chat_model_errors():
        yield from iterate_cancellable(lambda: model.stream(prompt))


class ChatTurn(TypedDict):
    """One user or assistant turn persisted in a conversation thread."""

    role: Literal["user", "assistant"]
    content: str


def merge_bounded_conversation_messages(
    current: list[ChatTurn], updates: list[ChatTurn]
) -> list[ChatTurn]:
    """Append turns while keeping a deterministic, visible recent-history window."""
    was_truncated = any(turn["content"] == CONTEXT_TRUNCATION_NOTICE for turn in current)
    combined = [
        turn for turn in [*current, *updates] if turn["content"] != CONTEXT_TRUNCATION_NOTICE
    ]
    rendered_cost = sum(len(turn["content"]) + 6 for turn in combined) + 4
    if (
        not was_truncated
        and len(combined) <= MAX_CONVERSATION_CONTEXT_MESSAGES
        and rendered_cost <= MAX_CONVERSATION_CONTEXT_CHARS
    ):
        return combined

    kept_reversed: list[ChatTurn] = []
    truncated_message_count = 0
    remaining_chars = MAX_CONVERSATION_CONTEXT_CHARS - len(CONTEXT_TRUNCATION_NOTICE) - 16
    latest_user_index = next(
        (index for index in range(len(combined) - 1, -1, -1) if combined[index]["role"] == "user"),
        None,
    )
    for index in range(len(combined) - 1, -1, -1):
        turn = combined[index]
        turn_cost = len(turn["content"]) + 6
        user_is_pending = latest_user_index is not None and index > latest_user_index
        reserved_user_cost = (
            min(len(combined[latest_user_index]["content"]) + 6, remaining_chars)
            if user_is_pending and latest_user_index is not None
            else 0
        )
        reserved_user_slot = 1 if user_is_pending else 0
        available_slots = (
            MAX_CONVERSATION_CONTEXT_MESSAGES - 1 - len(kept_reversed) - reserved_user_slot
        )
        available_chars = remaining_chars - reserved_user_cost
        if available_slots <= 0 or available_chars <= 6:
            if user_is_pending:
                truncated_message_count += 1
                continue
            break
        if turn_cost > available_chars:
            content_budget = max(0, available_chars - 6)
            notice_budget = len(TURN_TRUNCATION_NOTICE)
            if content_budget <= notice_budget:
                content = TURN_TRUNCATION_NOTICE[:content_budget]
            else:
                retained_budget = content_budget - notice_budget
                prefix_size = (retained_budget + 1) // 2
                suffix_size = retained_budget // 2
                suffix = turn["content"][-suffix_size:] if suffix_size else ""
                content = turn["content"][:prefix_size] + TURN_TRUNCATION_NOTICE + suffix
            kept_reversed.append({"role": turn["role"], "content": content})
            remaining_chars -= len(content) + 6
            truncated_message_count += 1
            if user_is_pending:
                continue
            break
        kept_reversed.append(turn)
        remaining_chars -= turn_cost

    kept = list(reversed(kept_reversed))
    if len(kept) > 1 and kept[0]["role"] == "assistant":
        kept.pop(0)
    dropped = len(combined) - len(kept)
    if dropped or truncated_message_count:
        logger.info(
            "conversation_context_truncated",
            extra={
                "dropped_message_count": dropped,
                "truncated_message_count": truncated_message_count,
                "retained_message_count": len(kept),
                "context_character_limit": MAX_CONVERSATION_CONTEXT_CHARS,
            },
        )
    return [
        {"role": "assistant", "content": CONTEXT_TRUNCATION_NOTICE},
        *kept,
    ]


class ConversationState(TypedDict):
    """Public input/output state of the conversation graph."""

    messages: Annotated[list[ChatTurn], merge_bounded_conversation_messages]


class AgentService:
    """Runs the conversation graph and exposes its ordered response deltas."""

    def __init__(self, graph, checkpointer=None) -> None:
        self._graph = graph
        self._checkpointer = checkpointer

    def stream_reply(
        self,
        message: str,
        thread_id: str,
        cancellation: Event | None = None,
    ) -> Iterator[str]:
        validate_chat_message(message)
        validate_thread_id(thread_id)
        lifecycle = getattr(self._checkpointer, "_va_checkpoint_lifecycle", None)
        try:
            scope = lifecycle.track(thread_id) if lifecycle is not None else nullcontext("new")
            with scope as recovery_status:
                messages: list[ChatTurn] = [{"role": "user", "content": message}]
                if recovery_status == "history_gap":
                    messages.insert(
                        0,
                        {"role": "assistant", "content": CHECKPOINT_RECOVERY_GAP_NOTICE},
                    )
                    logger.info(
                        "conversation_checkpoint_recovery_gap",
                        extra={"checkpoint_recovery_status": recovery_status},
                    )
                stream = iter(
                    self._graph.stream(
                        {"messages": messages},
                        {"configurable": {"thread_id": thread_id}},
                        stream_mode="custom",
                    )
                )
                while True:
                    with cancellation_scope(cancellation):
                        try:
                            item = next(stream)
                        except StopIteration:
                            return
                    yield item
        finally:
            if self._checkpointer is not None:
                prune_thread_checkpoints(self._checkpointer, thread_id)


def messages_to_prompt(messages: list[ChatTurn]) -> str:
    """Render persisted turns into one prompt for the chat model.

    The first user turn is passed through unchanged to preserve the existing
    single-turn contract. Once history exists, turns are labelled so the model
    can resolve pronouns such as "the one from earlier".
    """
    if len(messages) == 1 and messages[0]["role"] == "user":
        return messages[0]["content"]

    lines: list[str] = []
    for turn in messages:
        speaker = "用户" if turn["role"] == "user" else "助手"
        lines.append(f"{speaker}：{turn['content']}")
    lines.append("助手：")
    return "\n".join(lines)


def bound_model_prompt(prompt: str, limit: int = MAX_MODEL_CONTEXT_CHARS) -> str:
    """Keep the newest intent visible while enforcing an exact prompt boundary."""
    if len(prompt) <= limit:
        return prompt
    prefix = f"{MODEL_PROMPT_TRUNCATION_NOTICE}\n"
    if limit <= len(prefix):
        bounded = prefix[:limit]
    else:
        bounded = prefix + prompt[-(limit - len(prefix)) :]
    logger.info(
        "agent_model_prompt_truncated",
        extra={
            "dropped_character_count": len(prompt) - len(bounded),
            "model_context_character_limit": limit,
        },
    )
    return bounded


def inject_memories(prompt: str, memories: list[str]) -> str:
    """Prefix recalled long-term memories so the model can use them."""
    if not memories:
        return prompt
    rendered = "\n".join(f"- {memory}" for memory in memories)
    return f"以下是此前记住的长期记忆，回答时可参考：\n{rendered}\n\n{prompt}"


def build_agent_service(
    model: StreamingChatModel,
    checkpointer=None,
    store=None,
) -> AgentService:
    """Assemble the conversation graph around an injected model.

    When a LangGraph checkpointer is supplied, the graph persists and restores
    ``messages`` by ``thread_id``. Without one the service remains useful for
    contract tests that only inspect streaming behavior. When a LangGraph
    ``SqliteStore`` is supplied, remembered preferences and facts are recalled
    by namespace and injected into the prompt before the model answers.
    """

    def respond(state: ConversationState, writer: StreamWriter) -> dict[str, object]:
        prompt = messages_to_prompt(state["messages"])
        if store is not None:
            prompt = inject_memories(prompt, recall_memories(store))
        prompt = bound_model_prompt(prompt)
        deltas: list[str] = []
        for delta in stream_model_reply(model, prompt):
            deltas.append(delta)
            writer(delta)
        return {"messages": [{"role": "assistant", "content": "".join(deltas)}]}

    builder = StateGraph(ConversationState)
    builder.add_node("respond", respond)
    builder.add_edge(START, "respond")
    builder.add_edge("respond", END)
    return AgentService(builder.compile(checkpointer=checkpointer), checkpointer=checkpointer)
