"""Shared knowledge-query contract tests at the domain seam."""

import pytest

from web.backend.services.knowledge.query import (
    DEFAULT_SEARCH_LIMIT,
    KnowledgeQuery,
    KnowledgeQueryValidationError,
)

VALID_QUERY_CASES = [
    ({"query": "车流"}, {"limit": 10, "min_duration": None, "max_duration": None}),
    ({"query": "车流", "limit": 1}, {"limit": 1}),
    ({"query": "车流", "limit": 100}, {"limit": 100}),
    (
        {"query": "车流", "min_duration": 10, "max_duration": 10},
        {"min_duration": 10.0, "max_duration": 10.0},
    ),
]

INVALID_QUERY_CASES = [
    ({"query": "   "}, "empty_query", "检索文本不能为空或只包含空白字符。"),
    ({"query": "车流", "limit": 0}, "invalid_limit", "limit 必须是 1 到 100 之间的整数。"),
    ({"query": "车流", "limit": 101}, "invalid_limit", "limit 必须是 1 到 100 之间的整数。"),
    (
        {"query": "车流", "tags": ["夜间", " 夜间 "]},
        "duplicate_tag",
        "标签 '夜间' 不能重复。",
    ),
    (
        {"query": "车流", "min_duration": -1},
        "invalid_duration",
        "min_duration 必须是有限的非负数。",
    ),
    (
        {"query": "车流", "min_duration": 20, "max_duration": 10},
        "invalid_duration_range",
        "min_duration 不能大于 max_duration。",
    ),
    (
        {"query": "车流", "granularity": "frame"},
        "unknown_granularity",
        "granularity 只能是 video 或 segment。",
    ),
]


def constructor_arguments(arguments: dict[str, object]) -> dict[str, object]:
    """Translate entry-point naming to the public domain constructor naming."""
    values = dict(arguments)
    values["text"] = values.pop("query")
    return values


def test_query_contract_normalizes_shared_defaults() -> None:
    query = KnowledgeQuery.create(
        query="  夜间车流  ",
        tags=[" 夜间 ", "车辆"],
    )

    assert query == KnowledgeQuery(
        text="夜间车流",
        limit=DEFAULT_SEARCH_LIMIT,
        tags=("夜间", "车辆"),
        min_duration=None,
        max_duration=None,
        granularity=None,
    )


@pytest.mark.parametrize(
    ("arguments", "code", "message"),
    INVALID_QUERY_CASES,
)
def test_query_contract_rejects_invalid_inputs_with_stable_codes(
    arguments: dict[str, object], code: str, message: str
) -> None:
    with pytest.raises(KnowledgeQueryValidationError) as caught:
        KnowledgeQuery(**constructor_arguments(arguments))

    assert caught.value.code == code
    assert str(caught.value) == message


@pytest.mark.parametrize(("arguments", "expected"), VALID_QUERY_CASES)
def test_query_contract_accepts_shared_success_matrix(arguments, expected) -> None:
    query = KnowledgeQuery(**constructor_arguments(arguments))

    for field, value in expected.items():
        assert getattr(query, field) == value
