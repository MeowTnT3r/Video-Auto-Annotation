"""Acceptance runner safety-contract tests."""

from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.manual_accept_p2 import cleanup


class _CleanupClient:
    def __init__(self, failing_url: str | None = None) -> None:
        self.failing_url = failing_url
        self.deleted: list[str] = []

    def delete(self, url: str):
        self.deleted.append(url)
        status = 500 if url == self.failing_url else 200
        return SimpleNamespace(status_code=status)


def test_cleanup_failure_makes_acceptance_fail_after_attempting_everything() -> None:
    client = _CleanupClient("/api/tasks/7")

    with pytest.raises(AssertionError, match="cleanup_task"):
        cleanup(cast(Any, client), 7)

    assert client.deleted == [
        "/api/tasks/7",
        "/api/settings/chat_base_url",
        "/api/settings/chat_model",
        "/api/settings/chat_api_key",
    ]
