"""Shared domain limits for text and annotation-record content.

These validators sit below HTTP schemas and Agent tools so every path into
prompts, persistence, embedding, and full-text indexing observes the same
invariants.
"""

from __future__ import annotations

import math
from typing import Any

MAX_SEARCH_QUERY_CHARS = 2_048
MAX_TASK_NAME_CHARS = 255
DEFAULT_TASK_MAX_WORKERS = 5
MIN_TASK_MAX_WORKERS = 1
MAX_TASK_MAX_WORKERS = 20
MAX_TAG_NAME_CHARS = 100
MAX_TAG_VALUE_CHARS = 100
MAX_TAG_DESCRIPTION_CHARS = 500
MAX_ANNOTATION_RECORD_DESCRIPTION_CHARS = 4_096
MAX_ANNOTATION_RECORD_TAGS = 32
MAX_ANNOTATION_RECORD_TAG_TOTAL_CHARS = 2_048
MAX_SEGMENT_COUNT = 100
MAX_SEGMENT_DESCRIPTION_CHARS = 1_000
MAX_SEGMENT_TOTAL_CHARS = 32_000


class DomainInputValidationError(ValueError):
    """Domain content is unsafe to persist or send to an expensive service."""


def validate_bounded_text(
    value: Any,
    *,
    label: str,
    max_chars: int,
) -> str:
    if not isinstance(value, str):
        raise DomainInputValidationError(f"{label}必须是字符串。")
    normalized = value.strip()
    if not normalized:
        raise DomainInputValidationError(f"{label}不能为空或只包含空白字符。")
    if len(value) > max_chars:
        raise DomainInputValidationError(f"{label}不能超过 {max_chars} 个字符。")
    return normalized


def validate_search_query(value: Any) -> str:
    return validate_bounded_text(value, label="检索文本", max_chars=MAX_SEARCH_QUERY_CHARS)


def validate_task_name(value: Any) -> str:
    return validate_bounded_text(value, label="任务名称", max_chars=MAX_TASK_NAME_CHARS)


def validate_task_max_workers(value: Any) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not MIN_TASK_MAX_WORKERS <= value <= MAX_TASK_MAX_WORKERS
    ):
        raise DomainInputValidationError(
            "max_workers 必须是 "
            f"{MIN_TASK_MAX_WORKERS} 到 {MAX_TASK_MAX_WORKERS} 之间的整数。"
        )
    return value


def validate_tag_name(value: Any) -> str:
    return validate_bounded_text(value, label="标签名称", max_chars=MAX_TAG_NAME_CHARS)


def validate_tag_value(value: Any) -> str:
    return validate_bounded_text(value, label="标签取值", max_chars=MAX_TAG_VALUE_CHARS)


def validate_tag_description(value: Any) -> str:
    return validate_bounded_text(value, label="标签描述", max_chars=MAX_TAG_DESCRIPTION_CHARS)


def validate_annotation_record_description(value: Any) -> str:
    return validate_bounded_text(
        value,
        label="标注记录描述",
        max_chars=MAX_ANNOTATION_RECORD_DESCRIPTION_CHARS,
    )


def validate_annotation_record_tags(values: Any) -> list[str]:
    if not isinstance(values, list):
        raise DomainInputValidationError("标注记录标签必须是列表。")
    if len(values) > MAX_ANNOTATION_RECORD_TAGS:
        raise DomainInputValidationError(f"标注记录标签不能超过 {MAX_ANNOTATION_RECORD_TAGS} 个。")
    normalized = [validate_tag_value(value) for value in values]
    if sum(len(value) for value in normalized) > MAX_ANNOTATION_RECORD_TAG_TOTAL_CHARS:
        raise DomainInputValidationError(
            "标注记录标签总文本不能超过 " f"{MAX_ANNOTATION_RECORD_TAG_TOTAL_CHARS} 个字符。"
        )
    return normalized


def _finite_non_negative_time(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DomainInputValidationError(f"{label}必须是数字。")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise DomainInputValidationError(f"{label}必须是有限的非负数。")
    return number


def validate_segments(
    values: Any,
    *,
    duration_seconds: float | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(values, list):
        raise DomainInputValidationError("分段集合必须是列表。")
    if len(values) > MAX_SEGMENT_COUNT:
        raise DomainInputValidationError(f"分段集合不能超过 {MAX_SEGMENT_COUNT} 个。")

    duration: float | None = None
    if duration_seconds is not None:
        duration = _finite_non_negative_time(duration_seconds, "视频时长")

    normalized: list[dict[str, Any]] = []
    total_chars = 0
    for index, value in enumerate(values, start=1):
        if not isinstance(value, dict):
            raise DomainInputValidationError(f"第 {index} 个分段必须是对象。")
        start = _finite_non_negative_time(value.get("start_seconds"), "分段开始时间")
        end = _finite_non_negative_time(value.get("end_seconds"), "分段结束时间")
        if end < start:
            raise DomainInputValidationError(f"第 {index} 个分段的结束时间不能早于开始时间。")
        if duration is not None and end > duration:
            raise DomainInputValidationError(f"第 {index} 个分段的结束时间不能超过视频时长。")
        description = validate_bounded_text(
            value.get("description"),
            label=f"第 {index} 个分段描述",
            max_chars=MAX_SEGMENT_DESCRIPTION_CHARS,
        )
        total_chars += len(description)
        if total_chars > MAX_SEGMENT_TOTAL_CHARS:
            raise DomainInputValidationError(
                f"分段集合总文本不能超过 {MAX_SEGMENT_TOTAL_CHARS} 个字符。"
            )
        normalized.append(
            {
                "start_seconds": start,
                "end_seconds": end,
                "description": description,
            }
        )
    return normalized


def validate_annotation_record_content(
    description: Any,
    tags: Any,
    segments: Any,
    *,
    duration_seconds: float | None = None,
) -> tuple[str, list[str], list[dict[str, Any]]]:
    """Validate one complete annotation record before any downstream side effect."""
    return (
        validate_annotation_record_description(description),
        validate_annotation_record_tags(tags),
        validate_segments(segments, duration_seconds=duration_seconds),
    )
