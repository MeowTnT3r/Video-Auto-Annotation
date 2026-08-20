"""SQLAlchemy type for the project's timezone-aware UTC contract."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.types import TypeDecorator

from src.video_agent.time_utils import as_utc


class UTCDateTime(TypeDecorator[datetime]):
    """Persist UTC instants and restore timezone awareness on every read.

    SQLite's native datetime adapter does not retain offsets. For SQLite we
    therefore store a normalized naive representation whose documented semantic
    is UTC. This is also the compatibility rule for historical naive rows.
    """

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect):
        return dialect.type_descriptor(DateTime(timezone=dialect.name != "sqlite"))

    def process_bind_param(
        self, value: Optional[datetime], dialect: Dialect
    ) -> Optional[datetime]:
        normalized = as_utc(value)
        if normalized is not None and dialect.name == "sqlite":
            return normalized.replace(tzinfo=None)
        return normalized

    def process_result_value(
        self, value: Optional[datetime], _dialect: Dialect
    ) -> Optional[datetime]:
        return as_utc(value)
