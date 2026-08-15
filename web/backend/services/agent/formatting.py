"""Shared deterministic formatting for Agent-facing values."""

from typing import Any


def format_seconds(value: Any) -> str:
    """Render a seconds value compactly, preserving malformed input visibly."""
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)
