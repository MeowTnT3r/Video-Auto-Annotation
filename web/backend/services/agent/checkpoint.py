"""Persistent Agent-state storage backed by a dedicated SQLite file."""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver


_PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_AGENT_STATE_PATH = _PROJECT_ROOT / "data" / "agent_state.db"


def get_agent_state_path() -> Path:
    """Return the configured Agent-state database path.

    Tests and operators can override the default with ``VA_AGENT_STATE_PATH``,
    while normal startup keeps Agent checkpoints in ``data/agent_state.db``,
    separate from the business database.
    """
    configured = os.environ.get("VA_AGENT_STATE_PATH")
    return Path(configured) if configured else DEFAULT_AGENT_STATE_PATH


class AgentStateCheckpointer:
    """Own a SQLite connection and its LangGraph ``SqliteSaver``."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._connection: sqlite3.Connection | None = None
        self._saver: SqliteSaver | None = None

    @property
    def saver(self) -> SqliteSaver:
        """Return the checkpointer, opening the SQLite file on first use."""
        with self._lock:
            if self._saver is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._connection = sqlite3.connect(
                    str(self.path), check_same_thread=False
                )
                self._saver = SqliteSaver(self._connection)
            return self._saver

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
                self._saver = None


def create_agent_checkpointer(path: str | Path | None = None) -> AgentStateCheckpointer:
    """Create a lazy, file-backed checkpointer.

    The database file and tables are not touched until the first graph run;
    only the parent directory is prepared eagerly.
    """
    target = Path(path) if path is not None else get_agent_state_path()
    return AgentStateCheckpointer(target)
