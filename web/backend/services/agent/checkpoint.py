"""Bounded persistent Agent state backed by a dedicated SQLite file."""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import time
from typing import Literal, cast

from langgraph.checkpoint.sqlite import SqliteSaver

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_AGENT_STATE_PATH = _PROJECT_ROOT / "data" / "agent_state.db"
MAX_CONVERSATION_CHECKPOINTS_PER_THREAD = 8
MAX_CONVERSATION_CHECKPOINT_THREADS = 256
MAX_CONVERSATION_CHECKPOINT_AGE_SECONDS = 30 * 24 * 60 * 60
MAX_CONVERSATION_CHECKPOINTS_TOTAL = 2_048
MAX_CONVERSATION_CHECKPOINT_TOMBSTONES = 1_024
_REMOVED_THREAD_FILTER_BYTES = 128 * 1024
_REMOVED_THREAD_FILTER_HASHES = 6
logger = logging.getLogger(__name__)

CheckpointRecoveryStatus = Literal["new", "complete", "history_gap"]


def _positive_environment_integer(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        parsed = int(raw)
    except ValueError:
        logger.warning("invalid_checkpoint_retention_setting", extra={"setting": name})
        return default
    if parsed < 1:
        logger.warning("invalid_checkpoint_retention_setting", extra={"setting": name})
        return default
    return parsed


@dataclass(frozen=True)
class CheckpointRetentionPolicy:
    """Operator-configurable lifecycle limits for durable conversation state."""

    max_checkpoints_per_thread: int = MAX_CONVERSATION_CHECKPOINTS_PER_THREAD
    max_threads: int = MAX_CONVERSATION_CHECKPOINT_THREADS
    max_age_seconds: int = MAX_CONVERSATION_CHECKPOINT_AGE_SECONDS
    max_total_checkpoints: int = MAX_CONVERSATION_CHECKPOINTS_TOTAL
    max_tombstones: int = MAX_CONVERSATION_CHECKPOINT_TOMBSTONES

    def __post_init__(self) -> None:
        for field_name, value in self.__dict__.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{field_name} must be a positive integer")
        if self.max_total_checkpoints < self.max_threads:
            raise ValueError("max_total_checkpoints must be at least max_threads")

    @classmethod
    def from_environment(cls) -> "CheckpointRetentionPolicy":
        return cls(
            max_checkpoints_per_thread=_positive_environment_integer(
                "VA_AGENT_CHECKPOINTS_PER_THREAD", MAX_CONVERSATION_CHECKPOINTS_PER_THREAD
            ),
            max_threads=_positive_environment_integer(
                "VA_AGENT_CHECKPOINT_MAX_THREADS", MAX_CONVERSATION_CHECKPOINT_THREADS
            ),
            max_age_seconds=_positive_environment_integer(
                "VA_AGENT_CHECKPOINT_MAX_AGE_SECONDS",
                MAX_CONVERSATION_CHECKPOINT_AGE_SECONDS,
            ),
            max_total_checkpoints=_positive_environment_integer(
                "VA_AGENT_CHECKPOINT_MAX_TOTAL", MAX_CONVERSATION_CHECKPOINTS_TOTAL
            ),
            max_tombstones=_positive_environment_integer(
                "VA_AGENT_CHECKPOINT_MAX_TOMBSTONES",
                MAX_CONVERSATION_CHECKPOINT_TOMBSTONES,
            ),
        )


class _CheckpointLifecycle:
    """Serialize cleanup with LangGraph writes and track process-local active threads."""

    def __init__(
        self,
        saver: SqliteSaver,
        policy: CheckpointRetentionPolicy,
        clock: Callable[[], float],
    ) -> None:
        self.saver = saver
        self.policy = policy
        self.clock = clock
        self._active_lock = threading.Lock()
        self._active_threads: dict[str, int] = {}

    @contextmanager
    def track(self, thread_id: str) -> Iterator[CheckpointRecoveryStatus]:
        with self._active_lock:
            active_count = self._active_threads.get(thread_id, 0)
            self._active_threads[thread_id] = active_count + 1
            if active_count == 0:
                with self.saver.lock:
                    self._setup_locked()
                    self._cleanup_locked(
                        set(self._active_threads), expire_active_thread=thread_id
                    )
                    recovery_status = self._recovery_status_locked(thread_id)
                    self.saver.conn.commit()
            else:
                recovery_status = None
        if recovery_status is None:
            recovery_status = self.recovery_status(thread_id)
        try:
            yield recovery_status
        finally:
            with self._active_lock:
                remaining = self._active_threads[thread_id] - 1
                if remaining:
                    self._active_threads[thread_id] = remaining
                else:
                    self._active_threads.pop(thread_id, None)

    @contextmanager
    def _retention_guard(self) -> Iterator[set[str]]:
        with self._active_lock:
            active_threads = set(self._active_threads)
            with self.saver.lock:
                yield active_threads

    def _setup_locked(self) -> None:
        self.saver.setup()
        self.saver.conn.executescript("""
            CREATE TABLE IF NOT EXISTS agent_checkpoint_threads (
                thread_id TEXT PRIMARY KEY,
                last_active_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS agent_checkpoint_tombstones (
                thread_id TEXT PRIMARY KEY,
                expired_at REAL NOT NULL,
                reason TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_agent_checkpoint_threads_last_active
                ON agent_checkpoint_threads(last_active_at);
            CREATE INDEX IF NOT EXISTS ix_agent_checkpoint_tombstones_expired
                ON agent_checkpoint_tombstones(expired_at);
            CREATE TABLE IF NOT EXISTS agent_checkpoint_entries (
                thread_id TEXT NOT NULL,
                checkpoint_ns TEXT NOT NULL,
                checkpoint_id TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
            );
            CREATE INDEX IF NOT EXISTS ix_agent_checkpoint_entries_created
                ON agent_checkpoint_entries(created_at);
            CREATE TABLE IF NOT EXISTS agent_checkpoint_retention_state (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                removed_thread_filter BLOB NOT NULL
            );
            """)
        self.saver.conn.execute(
            """
            INSERT OR IGNORE INTO agent_checkpoint_retention_state (
                singleton_id, removed_thread_filter
            ) VALUES (1, ?)
            """,
            (bytes(_REMOVED_THREAD_FILTER_BYTES),),
        )
        self.saver.conn.execute(
            """
            INSERT OR IGNORE INTO agent_checkpoint_threads (thread_id, last_active_at)
            SELECT DISTINCT thread_id, ? FROM checkpoints
            """,
            (self.clock(),),
        )
        self.saver.conn.execute(
            """
            INSERT OR IGNORE INTO agent_checkpoint_entries (
                thread_id, checkpoint_ns, checkpoint_id, created_at
            )
            SELECT thread_id, checkpoint_ns, checkpoint_id, ? FROM checkpoints
            """,
            (self.clock(),),
        )

    @staticmethod
    def _filter_offsets(thread_id: str) -> tuple[int, ...]:
        digest = hashlib.sha256(thread_id.encode("utf-8")).digest()
        bit_count = _REMOVED_THREAD_FILTER_BYTES * 8
        return tuple(
            int.from_bytes(digest[index * 4 : index * 4 + 4], "big") % bit_count
            for index in range(_REMOVED_THREAD_FILTER_HASHES)
        )

    def _remember_removed_thread_locked(self, thread_id: str) -> None:
        row = self.saver.conn.execute(
            "SELECT removed_thread_filter FROM agent_checkpoint_retention_state "
            "WHERE singleton_id = 1"
        ).fetchone()
        removed_filter = bytearray(row[0])
        for offset in self._filter_offsets(thread_id):
            removed_filter[offset // 8] |= 1 << (offset % 8)
        self.saver.conn.execute(
            "UPDATE agent_checkpoint_retention_state SET removed_thread_filter = ? "
            "WHERE singleton_id = 1",
            (bytes(removed_filter),),
        )

    def _was_removed_locked(self, thread_id: str) -> bool:
        row = self.saver.conn.execute(
            "SELECT removed_thread_filter FROM agent_checkpoint_retention_state "
            "WHERE singleton_id = 1"
        ).fetchone()
        removed_filter = row[0]
        return all(
            removed_filter[offset // 8] & (1 << (offset % 8))
            for offset in self._filter_offsets(thread_id)
        )

    def _recovery_status_locked(self, thread_id: str) -> CheckpointRecoveryStatus:
        exists = self.saver.conn.execute(
            "SELECT 1 FROM checkpoints WHERE thread_id = ? LIMIT 1", (thread_id,)
        ).fetchone()
        if exists is not None:
            return "complete"
        tombstone = self.saver.conn.execute(
            "SELECT 1 FROM agent_checkpoint_tombstones WHERE thread_id = ?", (thread_id,)
        ).fetchone()
        if tombstone is not None or self._was_removed_locked(thread_id):
            return "history_gap"
        return "new"

    def recovery_status(self, thread_id: str) -> CheckpointRecoveryStatus:
        with self._retention_guard() as active_threads:
            self._setup_locked()
            self._cleanup_locked(active_threads)
            status = self._recovery_status_locked(thread_id)
            self.saver.conn.commit()
            return status

    def complete_run(self, thread_id: str) -> int:
        with self._retention_guard() as active_threads:
            self._setup_locked()
            exists = self.saver.conn.execute(
                "SELECT 1 FROM checkpoints WHERE thread_id = ? LIMIT 1", (thread_id,)
            ).fetchone()
            if exists is not None:
                self.saver.conn.execute(
                    """
                    INSERT INTO agent_checkpoint_threads (thread_id, last_active_at)
                    VALUES (?, ?)
                    ON CONFLICT(thread_id) DO UPDATE SET last_active_at = excluded.last_active_at
                    """,
                    (thread_id, self.clock()),
                )
                self.saver.conn.execute(
                    "DELETE FROM agent_checkpoint_tombstones WHERE thread_id = ?", (thread_id,)
                )
            deleted = self._cleanup_locked(active_threads)
            self.saver.conn.commit()
            return deleted

    def cleanup(self) -> int:
        with self._retention_guard() as active_threads:
            self._setup_locked()
            deleted = self._cleanup_locked(active_threads)
            self.saver.conn.commit()
            return deleted

    def _delete_checkpoint_locked(self, key: tuple[str, str, str]) -> None:
        self.saver.conn.execute(
            "DELETE FROM writes WHERE thread_id = ? AND checkpoint_ns = ? " "AND checkpoint_id = ?",
            key,
        )
        self.saver.conn.execute(
            "DELETE FROM checkpoints WHERE thread_id = ? AND checkpoint_ns = ? "
            "AND checkpoint_id = ?",
            key,
        )
        self.saver.conn.execute(
            "DELETE FROM agent_checkpoint_entries WHERE thread_id = ? AND checkpoint_ns = ? "
            "AND checkpoint_id = ?",
            key,
        )

    def _delete_thread_locked(self, thread_id: str, reason: str, now: float) -> int:
        count = int(
            self.saver.conn.execute(
                "SELECT COUNT(*) FROM checkpoints WHERE thread_id = ?", (thread_id,)
            ).fetchone()[0]
        )
        self.saver.conn.execute("DELETE FROM writes WHERE thread_id = ?", (thread_id,))
        self.saver.conn.execute("DELETE FROM checkpoints WHERE thread_id = ?", (thread_id,))
        self.saver.conn.execute(
            "DELETE FROM agent_checkpoint_entries WHERE thread_id = ?", (thread_id,)
        )
        self.saver.conn.execute(
            "DELETE FROM agent_checkpoint_threads WHERE thread_id = ?", (thread_id,)
        )
        self.saver.conn.execute(
            """
            INSERT INTO agent_checkpoint_tombstones (thread_id, expired_at, reason)
            VALUES (?, ?, ?)
            ON CONFLICT(thread_id) DO UPDATE SET
                expired_at = excluded.expired_at,
                reason = excluded.reason
            """,
            (thread_id, now, reason),
        )
        self._remember_removed_thread_locked(thread_id)
        return count

    def _cleanup_locked(
        self,
        active_threads: set[str],
        *,
        expire_active_thread: str | None = None,
    ) -> int:
        now = self.clock()
        rows = self.saver.conn.execute("""
            SELECT t.thread_id, t.last_active_at, COUNT(c.checkpoint_id)
            FROM agent_checkpoint_threads AS t
            JOIN checkpoints AS c ON c.thread_id = t.thread_id
            GROUP BY t.thread_id, t.last_active_at
            ORDER BY t.last_active_at DESC, t.thread_id DESC
            """).fetchall()
        victims: dict[str, str] = {}
        cutoff = now - self.policy.max_age_seconds
        aged_checkpoints = self.saver.conn.execute(
            """
            SELECT thread_id, checkpoint_ns, checkpoint_id
            FROM agent_checkpoint_entries
            WHERE created_at < ?
            ORDER BY created_at, thread_id, checkpoint_ns, checkpoint_id
            """,
            (cutoff,),
        ).fetchall()
        deleted = 0
        aged_threads: set[str] = set()
        for thread_id, checkpoint_ns, checkpoint_id in aged_checkpoints:
            if thread_id in active_threads and thread_id != expire_active_thread:
                continue
            self._delete_checkpoint_locked((thread_id, checkpoint_ns, checkpoint_id))
            aged_threads.add(thread_id)
            deleted += 1
        for thread_id in aged_threads:
            still_exists = self.saver.conn.execute(
                "SELECT 1 FROM checkpoints WHERE thread_id = ? LIMIT 1", (thread_id,)
            ).fetchone()
            if still_exists is None:
                self._delete_thread_locked(thread_id, "age", now)

        rows = self.saver.conn.execute("""
            SELECT t.thread_id, t.last_active_at, COUNT(c.checkpoint_id)
            FROM agent_checkpoint_threads AS t
            JOIN checkpoints AS c ON c.thread_id = t.thread_id
            GROUP BY t.thread_id, t.last_active_at
            ORDER BY t.last_active_at DESC, t.thread_id DESC
            """).fetchall()

        retained_rows = list(rows)
        excess_threads = max(0, len(retained_rows) - self.policy.max_threads)
        if excess_threads:
            candidates = [row for row in reversed(retained_rows) if row[0] not in active_threads]
            for thread_id, _last_active_at, _count in candidates[:excess_threads]:
                victims[thread_id] = "thread_capacity"

        for thread_id, reason in victims.items():
            deleted += self._delete_thread_locked(thread_id, reason, now)

        retained_thread_ids = [
            row[0]
            for row in retained_rows
            if row[0] not in victims and row[0] not in active_threads
        ]
        for thread_id in retained_thread_ids:
            checkpoint_rows = self.saver.conn.execute(
                """
                SELECT checkpoint_ns, checkpoint_id
                FROM checkpoints
                WHERE thread_id = ?
                ORDER BY checkpoint_ns, checkpoint_id DESC
                """,
                (thread_id,),
            ).fetchall()
            seen_per_namespace: dict[str, int] = {}
            for checkpoint_ns, checkpoint_id in checkpoint_rows:
                seen = seen_per_namespace.get(checkpoint_ns, 0)
                if seen >= self.policy.max_checkpoints_per_thread:
                    self._delete_checkpoint_locked((thread_id, checkpoint_ns, checkpoint_id))
                    deleted += 1
                seen_per_namespace[checkpoint_ns] = seen + 1

        total = self.saver.conn.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0]
        if total > self.policy.max_total_checkpoints:
            capacity_rows = self.saver.conn.execute("""
                SELECT t.thread_id, t.last_active_at, COUNT(c.checkpoint_id)
                FROM agent_checkpoint_threads AS t
                JOIN checkpoints AS c ON c.thread_id = t.thread_id
                GROUP BY t.thread_id, t.last_active_at
                ORDER BY t.last_active_at, t.thread_id
                """).fetchall()
            for thread_id, _last_active_at, count in capacity_rows:
                if total <= self.policy.max_total_checkpoints:
                    break
                if thread_id in active_threads:
                    continue
                deleted += self._delete_thread_locked(thread_id, "total_capacity", now)
                total -= count

        self.saver.conn.execute("""
            UPDATE checkpoints AS child
            SET parent_checkpoint_id = NULL
            WHERE parent_checkpoint_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM checkpoints AS parent
                  WHERE parent.thread_id = child.thread_id
                    AND parent.checkpoint_ns = child.checkpoint_ns
                    AND parent.checkpoint_id = child.parent_checkpoint_id
              )
            """)
        self.saver.conn.execute("""
            DELETE FROM writes
            WHERE NOT EXISTS (
                SELECT 1 FROM checkpoints
                WHERE checkpoints.thread_id = writes.thread_id
                  AND checkpoints.checkpoint_ns = writes.checkpoint_ns
                  AND checkpoints.checkpoint_id = writes.checkpoint_id
            )
            """)
        self.saver.conn.execute(
            """
            DELETE FROM agent_checkpoint_tombstones
            WHERE thread_id IN (
                SELECT thread_id FROM agent_checkpoint_tombstones
                ORDER BY expired_at DESC, thread_id DESC
                LIMIT -1 OFFSET ?
            )
            """,
            (self.policy.max_tombstones,),
        )
        if deleted:
            retained = self.saver.conn.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0]
            logger.info(
                "conversation_checkpoint_cleanup_completed",
                extra={
                    "deleted_checkpoint_count": deleted,
                    "retained_checkpoint_count": retained,
                    "active_thread_count": len(active_threads),
                    "checkpoint_per_thread_limit": self.policy.max_checkpoints_per_thread,
                    "checkpoint_thread_limit": self.policy.max_threads,
                    "checkpoint_total_limit": self.policy.max_total_checkpoints,
                    "checkpoint_age_limit_seconds": self.policy.max_age_seconds,
                },
            )
        return deleted


def prune_thread_checkpoints(
    saver: SqliteSaver,
    thread_id: str,
    *,
    keep: int = MAX_CONVERSATION_CHECKPOINTS_PER_THREAD,
) -> int:
    """Compatibility entry point for savers not owned by AgentStateCheckpointer."""
    if keep < 1:
        raise ValueError("keep must be positive")
    lifecycle = cast(
        _CheckpointLifecycle | None,
        getattr(saver, "_va_checkpoint_lifecycle", None),
    )
    if lifecycle is not None:
        return lifecycle.complete_run(thread_id)
    policy = CheckpointRetentionPolicy(
        max_checkpoints_per_thread=keep,
        max_threads=MAX_CONVERSATION_CHECKPOINT_THREADS,
        max_age_seconds=MAX_CONVERSATION_CHECKPOINT_AGE_SECONDS,
        max_total_checkpoints=MAX_CONVERSATION_CHECKPOINTS_TOTAL,
        max_tombstones=MAX_CONVERSATION_CHECKPOINT_TOMBSTONES,
    )
    return _CheckpointLifecycle(saver, policy, time).complete_run(thread_id)


def get_agent_state_path() -> Path:
    configured = os.environ.get("VA_AGENT_STATE_PATH")
    return Path(configured) if configured else DEFAULT_AGENT_STATE_PATH


class AgentStateCheckpointer:
    """Own a SQLite connection, LangGraph saver, and bounded lifecycle policy."""

    def __init__(
        self,
        path: Path,
        *,
        policy: CheckpointRetentionPolicy | None = None,
        clock: Callable[[], float] = time,
    ) -> None:
        self.path = Path(path)
        self.policy = policy or CheckpointRetentionPolicy.from_environment()
        self._clock = clock
        self._lock = threading.Lock()
        self._connection: sqlite3.Connection | None = None
        self._saver: SqliteSaver | None = None
        self._lifecycle: _CheckpointLifecycle | None = None

    @property
    def saver(self) -> SqliteSaver:
        with self._lock:
            if self._saver is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._connection = sqlite3.connect(str(self.path), check_same_thread=False)
                self._saver = SqliteSaver(self._connection)
                self._lifecycle = _CheckpointLifecycle(self._saver, self.policy, self._clock)
                setattr(self._saver, "_va_checkpoint_lifecycle", self._lifecycle)
            return self._saver

    def cleanup(self) -> int:
        """Idempotently enforce all retention limits without touching active threads."""
        self.saver
        assert self._lifecycle is not None
        return self._lifecycle.cleanup()

    def recovery_status(self, thread_id: str) -> CheckpointRecoveryStatus:
        """Describe whether a thread is new, complete, or has cleaned history."""
        self.saver
        assert self._lifecycle is not None
        return self._lifecycle.recovery_status(thread_id)

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
                self._saver = None
                self._lifecycle = None


def create_agent_checkpointer(
    path: str | Path | None = None,
    *,
    policy: CheckpointRetentionPolicy | None = None,
    clock: Callable[[], float] = time,
) -> AgentStateCheckpointer:
    """Create a lazy file-backed checkpointer with bounded retention."""
    target = Path(path) if path is not None else get_agent_state_path()
    return AgentStateCheckpointer(target, policy=policy, clock=clock)
