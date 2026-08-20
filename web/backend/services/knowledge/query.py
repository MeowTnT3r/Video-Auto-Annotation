"""Shared domain contract for knowledge-base search queries."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

from src.video_agent.input_limits import (
    DomainInputValidationError,
    validate_search_query,
    validate_tag_value,
)

DEFAULT_SEARCH_LIMIT = 10
MIN_SEARCH_LIMIT = 1
MAX_SEARCH_LIMIT = 100
MIN_SEARCH_DURATION = 0.0

SearchGranularity = Literal["video", "segment"]
SEARCH_GRANULARITIES: tuple[SearchGranularity, ...] = ("video", "segment")
QueryErrorCode = Literal[
    "empty_query",
    "invalid_query",
    "invalid_limit",
    "invalid_tags",
    "invalid_tag",
    "duplicate_tag",
    "invalid_duration",
    "invalid_duration_range",
    "unknown_granularity",
]


class KnowledgeQueryValidationError(DomainInputValidationError):
    """A stable, caller-recognizable knowledge-query validation failure."""

    def __init__(self, code: QueryErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


def _normalize_text(value: Any) -> str:
    try:
        return validate_search_query(value)
    except DomainInputValidationError as error:
        code: QueryErrorCode = (
            "empty_query" if not isinstance(value, str) or not value.strip() else "invalid_query"
        )
        raise KnowledgeQueryValidationError(code, str(error)) from error


def _normalize_limit(value: Any) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not MIN_SEARCH_LIMIT <= value <= MAX_SEARCH_LIMIT
    ):
        raise KnowledgeQueryValidationError(
            "invalid_limit",
            f"limit 必须是 {MIN_SEARCH_LIMIT} 到 {MAX_SEARCH_LIMIT} 之间的整数。",
        )
    return value


def _normalize_tags(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise KnowledgeQueryValidationError("invalid_tags", "tags 必须是标签名列表。")
    normalized: list[str] = []
    for tag in value:
        try:
            item = validate_tag_value(tag)
        except DomainInputValidationError as error:
            raise KnowledgeQueryValidationError("invalid_tag", str(error)) from error
        if item in normalized:
            raise KnowledgeQueryValidationError("duplicate_tag", f"标签 {item!r} 不能重复。")
        normalized.append(item)
    return tuple(normalized)


def _normalize_duration(value: Any, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise KnowledgeQueryValidationError(
            "invalid_duration", f"{field_name} 必须是有限的非负数。"
        )
    number = float(value)
    if not math.isfinite(number) or number < MIN_SEARCH_DURATION:
        raise KnowledgeQueryValidationError(
            "invalid_duration", f"{field_name} 必须是有限的非负数。"
        )
    return number


def _normalize_granularity(value: Any) -> SearchGranularity | None:
    if value is None:
        return None
    if value == "video":
        return "video"
    if value == "segment":
        return "segment"
    raise KnowledgeQueryValidationError(
        "unknown_granularity", "granularity 只能是 video 或 segment。"
    )


@dataclass(frozen=True)
class KnowledgeQuery:
    """Normalized inputs shared by REST, the knowledge service, and Agent tools."""

    text: str
    limit: int = DEFAULT_SEARCH_LIMIT
    tags: tuple[str, ...] = ()
    min_duration: float | None = None
    max_duration: float | None = None
    granularity: SearchGranularity | None = None

    def __post_init__(self) -> None:
        lower_duration = _normalize_duration(self.min_duration, "min_duration")
        upper_duration = _normalize_duration(self.max_duration, "max_duration")
        if (
            lower_duration is not None
            and upper_duration is not None
            and lower_duration > upper_duration
        ):
            raise KnowledgeQueryValidationError(
                "invalid_duration_range", "min_duration 不能大于 max_duration。"
            )
        object.__setattr__(self, "text", _normalize_text(self.text))
        object.__setattr__(self, "limit", _normalize_limit(self.limit))
        object.__setattr__(self, "tags", _normalize_tags(self.tags))
        object.__setattr__(self, "min_duration", lower_duration)
        object.__setattr__(self, "max_duration", upper_duration)
        object.__setattr__(self, "granularity", _normalize_granularity(self.granularity))

    @classmethod
    def create(
        cls,
        *,
        query: Any,
        limit: Any = DEFAULT_SEARCH_LIMIT,
        tags: Any = None,
        min_duration: Any = None,
        max_duration: Any = None,
        granularity: Any = None,
    ) -> "KnowledgeQuery":
        return cls(
            text=query,
            limit=limit,
            tags=tags,
            min_duration=min_duration,
            max_duration=max_duration,
            granularity=granularity,
        )
