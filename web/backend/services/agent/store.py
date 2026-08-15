"""Persistent long-term memory backed by the dedicated Agent SQLite file."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from langgraph.store.sqlite import SqliteStore

from ...input_limits import (
    AgentInputValidationError,
    MAX_MEMORY_ITEMS_PER_NAMESPACE,
    MAX_RECALLED_MEMORY_BYTES,
    MAX_RECALLED_MEMORY_ITEMS,
    validate_memory_key,
    validate_memory_namespace,
    validate_memory_text,
)
from .checkpoint import get_agent_state_path

#: 长期记忆统一命名空间（本地单用户部署，无多租户隔离）
DEFAULT_MEMORY_NAMESPACE = ("memory",)
_MEMORY_WRITE_LOCK = threading.Lock()


class LongTermMemoryStore:
    """Own a SQLite connection and its LangGraph ``SqliteStore``.

    Long-term memory shares ``data/agent_state.db`` with conversation
    checkpoints but lives in the store's own ``store`` table, so clearing or
    upgrading conversation state never touches long-term memory.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._connection: sqlite3.Connection | None = None
        self._store: SqliteStore | None = None

    @property
    def store(self) -> SqliteStore:
        """Return the store, opening the SQLite file on first use."""
        with self._lock:
            if self._store is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._connection = sqlite3.connect(
                    str(self.path),
                    check_same_thread=False,
                    isolation_level=None,
                )
                self._store = SqliteStore(self._connection)
            return self._store

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
                self._store = None


def create_long_term_memory_store(
    path: str | Path | None = None,
) -> LongTermMemoryStore:
    """Create a lazy, file-backed long-term memory store."""
    target = Path(path) if path is not None else get_agent_state_path()
    return LongTermMemoryStore(target)


def write_memory(
    store: SqliteStore,
    key: str,
    text: str,
    *,
    namespace: tuple[str, ...] = DEFAULT_MEMORY_NAMESPACE,
) -> None:
    """Explicitly remember one preference or fact in long-term memory."""
    validate_memory_namespace(namespace)
    validate_memory_key(key)
    validate_memory_text(text)
    with _MEMORY_WRITE_LOCK:
        if store.get(namespace, key) is None:
            items = store.search(namespace, limit=MAX_MEMORY_ITEMS_PER_NAMESPACE)
            if len(items) >= MAX_MEMORY_ITEMS_PER_NAMESPACE:
                raise AgentInputValidationError(
                    "单个长期记忆 namespace 不能超过 " f"{MAX_MEMORY_ITEMS_PER_NAMESPACE} 条。"
                )
        store.put(namespace, key, {"memory": text})


def recall_memories(
    store: SqliteStore,
    *,
    namespace: tuple[str, ...] = DEFAULT_MEMORY_NAMESPACE,
    limit: int = MAX_RECALLED_MEMORY_ITEMS,
) -> list[str]:
    """Recall long-term memories by namespace, rendered as plain text."""
    validate_memory_namespace(namespace)
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or limit < 1
        or limit > MAX_RECALLED_MEMORY_ITEMS
    ):
        raise AgentInputValidationError(
            f"长期记忆召回条数必须在 1 到 {MAX_RECALLED_MEMORY_ITEMS} 之间。"
        )
    items = store.search(namespace, limit=limit)
    memories: list[str] = []
    total_bytes = 0
    for item in items:
        value = item.value
        if isinstance(value, dict) and isinstance(value.get("memory"), str):
            rendered = value["memory"]
        else:
            rendered = json.dumps(value, ensure_ascii=False)
        rendered_bytes = len(rendered.encode("utf-8"))
        if total_bytes + rendered_bytes > MAX_RECALLED_MEMORY_BYTES:
            break
        memories.append(rendered)
        total_bytes += rendered_bytes
    return memories
