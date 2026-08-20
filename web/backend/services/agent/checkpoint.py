"""Persistent Agent-state storage backed by a dedicated SQLite file."""

from __future__ import annotations

import os
import sqlite3
import threading
import logging
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_AGENT_STATE_PATH = _PROJECT_ROOT / "data" / "agent_state.db"
MAX_CONVERSATION_CHECKPOINTS_PER_THREAD = 8
logger = logging.getLogger(__name__)


def prune_thread_checkpoints(
    saver: SqliteSaver,
    thread_id: str,
    *,
    keep: int = MAX_CONVERSATION_CHECKPOINTS_PER_THREAD,
) -> int:
    """Keep only the newest recovery checkpoints for one conversation thread."""
    if keep < 1:
        raise ValueError("keep must be positive")
    with saver.lock:
        saver.setup()
        rows = saver.conn.execute(
            """
            SELECT checkpoint_ns, checkpoint_id
            FROM checkpoints
            WHERE thread_id = ?
            ORDER BY checkpoint_ns, checkpoint_id DESC
            """,
            (thread_id,),
        ).fetchall()
        seen_per_namespace: dict[str, int] = {}
        victims: list[tuple[str, str]] = []
        for checkpoint_ns, checkpoint_id in rows:
            seen = seen_per_namespace.get(checkpoint_ns, 0)
            if seen >= keep:
                victims.append((checkpoint_ns, checkpoint_id))
            seen_per_namespace[checkpoint_ns] = seen + 1
        for checkpoint_ns, checkpoint_id in victims:
            key = (thread_id, checkpoint_ns, checkpoint_id)
            saver.conn.execute(
                """
                DELETE FROM writes
                WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
                """,
                key,
            )
            saver.conn.execute(
                """
                DELETE FROM checkpoints
                WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
                """,
                key,
            )
        for checkpoint_ns in seen_per_namespace:
            oldest_kept = saver.conn.execute(
                """
                SELECT checkpoint_id
                FROM checkpoints
                WHERE thread_id = ? AND checkpoint_ns = ?
                ORDER BY checkpoint_id DESC
                LIMIT 1 OFFSET ?
                """,
                (thread_id, checkpoint_ns, keep - 1),
            ).fetchone()
            if oldest_kept is not None:
                saver.conn.execute(
                    """
                    UPDATE checkpoints SET parent_checkpoint_id = NULL
                    WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
                    """,
                    (thread_id, checkpoint_ns, oldest_kept[0]),
                )
        saver.conn.commit()
    if victims:
        logger.info(
            "conversation_checkpoint_cleanup_completed",
            extra={"deleted_checkpoint_count": len(victims), "retained_limit": keep},
        )
    return len(victims)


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
                self._connection = sqlite3.connect(str(self.path), check_same_thread=False)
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
