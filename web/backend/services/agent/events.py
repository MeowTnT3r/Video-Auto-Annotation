"""Shared error-code vocabulary for the conversation SSE protocol."""

from typing import Literal


AgentStreamErrorCode = Literal[
    "chat_model_unavailable",
    "tool_failure",
    "internal_stream_error",
]

CHAT_MODEL_UNAVAILABLE_CODE: Literal["chat_model_unavailable"] = (
    "chat_model_unavailable"
)
TOOL_FAILURE_CODE: Literal["tool_failure"] = "tool_failure"
INTERNAL_STREAM_ERROR_CODE: Literal["internal_stream_error"] = (
    "internal_stream_error"
)
