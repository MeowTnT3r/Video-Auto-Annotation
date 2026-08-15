"""Short-lived database Session ownership shared by Agent tool registries."""

from collections.abc import Callable
from typing import TypeVar

from sqlalchemy.orm import Session

from .tool_execution import ToolFailure

ToolData = TypeVar("ToolData")


def execute_with_owned_session(
    *,
    db: Session | None,
    session_factory: Callable[[], Session] | None,
    unavailable_error: str,
    operation: Callable[[Session], ToolData],
) -> ToolData | ToolFailure:
    """Run a tool operation in a factory-owned Session when one is configured."""
    if session_factory is not None:
        with session_factory() as owned_db:
            return operation(owned_db)
    if db is None:
        return ToolFailure(unavailable_error)
    return operation(db)
