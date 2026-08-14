"""One adapter for executing Agent tools and emitting their stream events."""

import logging
from collections.abc import Callable
from typing import Any, cast

from langgraph.types import StreamWriter

from ..secret_store import redact_sensitive_fields
from .cancellation import AgentGenerationCancelled, run_cancellable
from .events import TOOL_FAILURE_CODE

logger = logging.getLogger(__name__)


def execute_tool_with_events(
    *,
    name: str,
    arguments: dict[str, Any],
    operation: Callable[[], dict[str, Any]],
    failure_message: str,
    writer: StreamWriter,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Execute one atomic tool call and emit the shared stream-event contract."""
    safe_arguments = cast(dict[str, Any], redact_sensitive_fields(arguments))
    writer(
        {
            "type": "tool_call_start",
            "name": name,
            "arguments": safe_arguments,
        }
    )
    try:
        result = run_cancellable(operation)
    except AgentGenerationCancelled:
        raise
    except Exception:
        logger.exception("Agent tool %s raised unexpectedly", name)
        result = {"ok": False, "error": failure_message}

    safe_result = cast(dict[str, Any], redact_sensitive_fields(result))
    writer(
        {
            "type": "tool_call_result",
            "name": name,
            "result": safe_result,
        }
    )
    if not safe_result.get("ok"):
        writer(
            {
                "type": "error",
                "code": TOOL_FAILURE_CODE,
                "message": str(safe_result.get("error") or failure_message),
            }
        )
    return result, safe_result
