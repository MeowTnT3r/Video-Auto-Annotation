"""Persistent long-term memory backed by the dedicated Agent SQLite file."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from langgraph.store.sqlite import SqliteStore

from .checkpoint import get_agent_state_path

#: 长期记忆统一命名空间（本地单用户部署，无多租户隔离）
DEFAULT_MEMORY_NAMESPACE = ("memory",)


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
    store.put(namespace, key, {"memory": text})


def recall_memories(
    store: SqliteStore,
    *,
    namespace: tuple[str, ...] = DEFAULT_MEMORY_NAMESPACE,
    limit: int = 100,
) -> list[str]:
    """Recall long-term memories by namespace, rendered as plain text."""
    items = store.search(namespace, limit=limit)
    memories: list[str] = []
    for item in items:
        value = item.value
        if isinstance(value, dict) and isinstance(value.get("memory"), str):
            memories.append(value["memory"])
        else:
            memories.append(json.dumps(value, ensure_ascii=False))
    return memories
