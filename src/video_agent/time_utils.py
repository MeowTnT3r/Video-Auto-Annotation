"""Shared timezone-aware UTC semantics.

Naive datetimes are legacy values in this project. They have always represented
UTC and are therefore attached to UTC without applying a local-time conversion.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Optional, TypeAlias, overload

from pydantic import AfterValidator


UTC = timezone.utc


def utc_now() -> datetime:
    """Return the current instant as a timezone-aware UTC datetime."""
    return datetime.now(UTC)


@overload
def as_utc(value: datetime) -> datetime: ...


@overload
def as_utc(value: None) -> None: ...


def as_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Normalize an instant to UTC, interpreting legacy naive values as UTC."""
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


UTCAwareDateTime: TypeAlias = Annotated[datetime, AfterValidator(as_utc)]
