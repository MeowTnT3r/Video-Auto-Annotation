"""Shared limits for inputs that can reach Agent state or prompts."""

import re

MAX_CHAT_MESSAGE_CHARS = 16_384
MAX_CHAT_MESSAGE_BYTES = 32 * 1024
MAX_THREAD_ID_CHARS = 128
MAX_MEMORY_NAMESPACE_SEGMENTS = 4
MAX_MEMORY_NAMESPACE_SEGMENT_CHARS = 64
MAX_MEMORY_KEY_CHARS = 128
MAX_MEMORY_TEXT_CHARS = 4_096
MAX_MEMORY_TEXT_BYTES = 8 * 1024
MAX_MEMORY_ITEMS_PER_NAMESPACE = 100
MAX_MEMORY_WRITES_PER_TURN = 4
MAX_RECALLED_MEMORY_ITEMS = 20
MAX_RECALLED_MEMORY_BYTES = 32 * 1024
_SAFE_THREAD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_SAFE_MEMORY_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]*\Z")


class AgentInputValidationError(ValueError):
    """An Agent input is unsafe to place in a prompt or state namespace."""


def _validate_bounded_text(
    value: str,
    *,
    label: str,
    max_chars: int,
    max_bytes: int,
) -> str:
    if not isinstance(value, str):
        raise AgentInputValidationError(f"{label}必须是字符串。")
    if not value.strip():
        raise AgentInputValidationError(f"{label}不能为空或只包含空白字符。")
    if len(value) > max_chars:
        raise AgentInputValidationError(f"{label}不能超过 {max_chars} 个字符。")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise AgentInputValidationError(f"{label}必须是有效的 Unicode 文本。") from error
    if len(encoded) > max_bytes:
        raise AgentInputValidationError(f"{label}编码后不能超过 {max_bytes} 字节。")
    return value


def validate_chat_message(value: str) -> str:
    """Reject a user message before it reaches Agent state or a Provider."""
    return _validate_bounded_text(
        value,
        label="用户消息",
        max_chars=MAX_CHAT_MESSAGE_CHARS,
        max_bytes=MAX_CHAT_MESSAGE_BYTES,
    )


def validate_thread_id(value: str) -> str:
    """Keep checkpointer keys and logs in one bounded, printable namespace."""
    if not isinstance(value, str):
        raise AgentInputValidationError("thread_id 必须是字符串。")
    if len(value) > MAX_THREAD_ID_CHARS:
        raise AgentInputValidationError(f"thread_id 不能超过 {MAX_THREAD_ID_CHARS} 个字符。")
    if not _SAFE_THREAD_ID.fullmatch(value):
        raise AgentInputValidationError(
            "thread_id 只能包含 ASCII 字母、数字、点、下划线和连字符，" "且必须以字母或数字开头。"
        )
    return value


def validate_memory_namespace(namespace: tuple[str, ...]) -> tuple[str, ...]:
    """Validate the bounded namespace used by the long-term-memory Store."""
    if not isinstance(namespace, tuple) or not namespace:
        raise AgentInputValidationError("长期记忆 namespace 必须是非空元组。")
    if len(namespace) > MAX_MEMORY_NAMESPACE_SEGMENTS:
        raise AgentInputValidationError(
            f"长期记忆 namespace 不能超过 {MAX_MEMORY_NAMESPACE_SEGMENTS} 段。"
        )
    for segment in namespace:
        if not isinstance(segment, str) or len(segment) > MAX_MEMORY_NAMESPACE_SEGMENT_CHARS:
            raise AgentInputValidationError(
                "长期记忆 namespace 每段必须是长度不超过 "
                f"{MAX_MEMORY_NAMESPACE_SEGMENT_CHARS} 的字符串。"
            )
        if not _SAFE_MEMORY_IDENTIFIER.fullmatch(segment):
            raise AgentInputValidationError("长期记忆 namespace 包含非法字符。")
    return namespace


def validate_memory_key(key: str) -> str:
    """Validate one bounded, printable long-term-memory key."""
    if not isinstance(key, str) or len(key) > MAX_MEMORY_KEY_CHARS:
        raise AgentInputValidationError(
            f"长期记忆 key 必须是长度不超过 {MAX_MEMORY_KEY_CHARS} 的字符串。"
        )
    if not _SAFE_MEMORY_IDENTIFIER.fullmatch(key):
        raise AgentInputValidationError("长期记忆 key 包含非法字符。")
    return key


def validate_memory_text(text: str) -> str:
    """Validate text before it can be persisted or injected into a prompt."""
    return _validate_bounded_text(
        text,
        label="长期记忆内容",
        max_chars=MAX_MEMORY_TEXT_CHARS,
        max_bytes=MAX_MEMORY_TEXT_BYTES,
    )
