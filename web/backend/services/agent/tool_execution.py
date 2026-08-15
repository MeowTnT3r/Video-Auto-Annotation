"""One adapter for executing Agent tools and emitting their stream events."""

import logging
from collections.abc import Callable
from typing import Any, TypeVar, cast

from langgraph.types import StreamWriter

from ..secret_store import redact_sensitive_fields
from .cancellation import (
    AgentGenerationCancelled,
    cancellation_requested,
    raise_if_cancelled,
)
from .events import TOOL_FAILURE_CODE

logger = logging.getLogger(__name__)

ToolHandler = TypeVar("ToolHandler")


def execute_registered_tool(
    *,
    name: str,
    arguments: dict[str, Any],
    handlers: dict[str, ToolHandler],
    invoke: Callable[[ToolHandler, dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """Look up and invoke one tool, preserving the public result envelope."""
    handler = handlers.get(name)
    if handler is None:
        return {"ok": False, "error": f"未知工具：{name}"}
    result = invoke(handler, arguments)
    if result.get("ok") is False:
        return result
    return {"ok": True, "data": result}


def execute_tool_with_events(
    *,
    name: str,
    arguments: dict[str, Any],
    operation: Callable[[], dict[str, Any]],
    failure_message: str,
    writer: StreamWriter,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Execute one atomic tool call and emit the shared stream-event contract.

    A started operation is deliberately not abandoned: production database
    lock waits are bounded by ``SQLITE_BUSY_TIMEOUT_SECONDS``, and its result
    is emitted before cancellation becomes terminal. This prevents a tool
    thread from committing an unreported write after the client sees ``done``.
    """
    raise_if_cancelled()
    safe_arguments = cast(dict[str, Any], redact_sensitive_fields(arguments))
    writer(
        {
            "type": "tool_call_start",
            "name": name,
            "arguments": safe_arguments,
        }
    )
    raise_if_cancelled()
    try:
        result = operation()
    except Exception:
        logger.exception("Agent tool %s raised unexpectedly", name)
        result = {"ok": False, "error": failure_message}

    safe_result = cast(dict[str, Any], redact_sensitive_fields(result))
    completed_during_cancellation = cancellation_requested()
    result_event: dict[str, Any] = {
        "type": "tool_call_result",
        "name": name,
        "result": safe_result,
    }
    if completed_during_cancellation:
        result_event["completed_during_cancellation"] = True
    writer(result_event)
    if not safe_result.get("ok"):
        writer(
            {
                "type": "error",
                "code": TOOL_FAILURE_CODE,
                "message": str(safe_result.get("error") or failure_message),
            }
        )
    if completed_during_cancellation:
        raise AgentGenerationCancelled()
    return result, safe_result
