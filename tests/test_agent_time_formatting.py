"""Shared display rules for Agent time values."""

import pytest

from web.backend.services.agent.formatting import format_seconds


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (12, "12"),
        (12.5, "12.5"),
        (None, "None"),
        ("not-a-time", "not-a-time"),
    ],
)
def test_format_seconds_has_one_rule_for_supported_and_invalid_values(
    value: object,
    expected: str,
) -> None:
    assert format_seconds(value) == expected
