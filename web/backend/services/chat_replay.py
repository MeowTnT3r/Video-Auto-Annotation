"""Bounded durable replay storage for completed conversation runs."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from time import time

logger = logging.getLogger(__name__)


class ChatReplayExpiredError(ValueError):
    """A known run can no longer be replayed because retention removed it."""


class ChatReplayCapacityError(ValueError):
    """The process has reached its configured active replay-run capacity."""


def _positive_environment_integer(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        parsed = int(raw)
    except ValueError:
        logger.warning("invalid_chat_replay_retention_setting", extra={"setting": name})
        return default
    if parsed < 1:
        logger.warning("invalid_chat_replay_retention_setting", extra={"setting": name})
        return default
    return parsed


@dataclass(frozen=True)
class ReplayRetentionPolicy:
    """Operator-configurable limits for completed, expired, and active runs."""

    max_runs_per_thread: int = 50
    max_total_runs: int = 1_000
    max_age_seconds: int = 7 * 24 * 60 * 60
    max_tombstones: int = 1_000
    max_active_runs: int = 32

    def __post_init__(self) -> None:
        for field_name, value in self.__dict__.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{field_name} must be a positive integer")

    @classmethod
    def from_environment(cls) -> "ReplayRetentionPolicy":
        return cls(
            max_runs_per_thread=_positive_environment_integer(
                "VA_CHAT_REPLAY_MAX_RUNS_PER_THREAD", 50
            ),
            max_total_runs=_positive_environment_integer("VA_CHAT_REPLAY_MAX_TOTAL_RUNS", 1_000),
            max_age_seconds=_positive_environment_integer(
                "VA_CHAT_REPLAY_MAX_AGE_SECONDS", 7 * 24 * 60 * 60
            ),
            max_tombstones=_positive_environment_integer("VA_CHAT_REPLAY_MAX_TOMBSTONES", 1_000),
            max_active_runs=_positive_environment_integer("VA_CHAT_REPLAY_MAX_ACTIVE_RUNS", 32),
        )


class ChatRunReplayStore:
    """Thread-safe, bounded replay for completed idempotent chat runs."""

    def __init__(
        self,
        path: Path,
        *,
        policy: ReplayRetentionPolicy | None = None,
        clock: Callable[[], float] = time,
    ) -> None:
        self._lock = Lock()
        self._active_message_digests: dict[tuple[str, str], str] = {}
        self._policy = policy or ReplayRetentionPolicy.from_environment()
        self._clock = clock
        path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(str(path), check_same_thread=False)
        self._initialize_schema()
        self.cleanup()

    def _initialize_schema(self) -> None:
        self._connection.execute("""
            CREATE TABLE IF NOT EXISTS chat_run_replays (
                thread_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                message_digest TEXT NOT NULL,
                events_json TEXT NOT NULL,
                created_at REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (thread_id, run_id)
            )
            """)
        columns = {
            row[1]
            for row in self._connection.execute("PRAGMA table_info(chat_run_replays)").fetchall()
        }
        if "created_at" not in columns:
            self._connection.execute(
                "ALTER TABLE chat_run_replays ADD COLUMN created_at REAL NOT NULL DEFAULT 0"
            )
        self._connection.execute(
            "UPDATE chat_run_replays SET created_at = ? WHERE created_at = 0",
            (self._clock(),),
        )
        self._connection.execute("""
            CREATE TABLE IF NOT EXISTS chat_run_replay_tombstones (
                thread_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                message_digest TEXT NOT NULL,
                expired_at REAL NOT NULL,
                PRIMARY KEY (thread_id, run_id)
            )
            """)
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS ix_chat_run_replays_created_at "
            "ON chat_run_replays(created_at)"
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS ix_chat_run_replay_tombstones_expired_at "
            "ON chat_run_replay_tombstones(expired_at)"
        )
        self._connection.commit()

    @staticmethod
    def _message_digest(message: str) -> str:
        return hashlib.sha256(message.encode("utf-8")).hexdigest()

    def claim(self, thread_id: str, run_id: str, message: str) -> tuple[str, ...] | None:
        """Claim a new run or return its exact completed SSE replay."""
        key = (thread_id, run_id)
        message_digest = self._message_digest(message)
        with self._lock:
            completed = self._connection.execute(
                """
                SELECT message_digest, events_json
                FROM chat_run_replays
                WHERE thread_id = ? AND run_id = ?
                """,
                key,
            ).fetchone()
            if completed is not None:
                original_digest, events_json = completed
                if original_digest != message_digest:
                    raise ValueError("run_id 已用于另一条消息。")
                return tuple(json.loads(events_json))

            expired = self._connection.execute(
                """
                SELECT message_digest
                FROM chat_run_replay_tombstones
                WHERE thread_id = ? AND run_id = ?
                """,
                key,
            ).fetchone()
            if expired is not None:
                if expired[0] != message_digest:
                    raise ValueError("run_id 已用于另一条消息。")
                raise ChatReplayExpiredError("此前回放已过期或被清理，请发起新的运行。")
            if key in self._active_message_digests:
                raise ValueError("相同 run_id 的对话运行仍在进行中。")
            if len(self._active_message_digests) >= self._policy.max_active_runs:
                logger.warning(
                    "chat_replay_active_capacity_rejected",
                    extra={"active_run_count": len(self._active_message_digests)},
                )
                raise ChatReplayCapacityError("当前对话运行过多，请稍后重试。")
            self._active_message_digests[key] = message_digest
        return None

    def complete(self, thread_id: str, run_id: str, message: str, events: list[str]) -> None:
        key = (thread_id, run_id)
        with self._lock:
            self._active_message_digests.pop(key, None)
            self._connection.execute(
                """
                INSERT INTO chat_run_replays (
                    thread_id, run_id, message_digest, events_json, created_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(thread_id, run_id) DO NOTHING
                """,
                (
                    thread_id,
                    run_id,
                    self._message_digest(message),
                    json.dumps(events, ensure_ascii=False),
                    self._clock(),
                ),
            )
            self._cleanup_locked()
            self._connection.commit()

    def abandon(self, thread_id: str, run_id: str) -> None:
        with self._lock:
            self._active_message_digests.pop((thread_id, run_id), None)

    def cleanup(self) -> int:
        """Idempotently enforce retention without touching in-flight runs."""
        with self._lock:
            deleted = self._cleanup_locked()
            self._connection.commit()
            return deleted

    def _cleanup_locked(self) -> int:
        now = self._clock()
        rows = self._connection.execute("""
            SELECT thread_id, run_id, message_digest, created_at
            FROM chat_run_replays
            ORDER BY created_at DESC, rowid DESC
            """).fetchall()
        victims: dict[tuple[str, str], str] = {}
        kept_per_thread: dict[str, int] = {}
        kept_total = 0
        cutoff = now - self._policy.max_age_seconds
        for thread_id, run_id, message_digest, created_at in rows:
            key = (thread_id, run_id)
            thread_count = kept_per_thread.get(thread_id, 0)
            if (
                created_at < cutoff
                or thread_count >= self._policy.max_runs_per_thread
                or kept_total >= self._policy.max_total_runs
            ):
                victims[key] = message_digest
                continue
            kept_per_thread[thread_id] = thread_count + 1
            kept_total += 1

        for (thread_id, run_id), message_digest in victims.items():
            self._connection.execute(
                "DELETE FROM chat_run_replays WHERE thread_id = ? AND run_id = ?",
                (thread_id, run_id),
            )
            self._connection.execute(
                """
                INSERT INTO chat_run_replay_tombstones (
                    thread_id, run_id, message_digest, expired_at
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(thread_id, run_id) DO UPDATE SET
                    message_digest = excluded.message_digest,
                    expired_at = excluded.expired_at
                """,
                (thread_id, run_id, message_digest, now),
            )

        tombstones = self._connection.execute(
            """
            SELECT thread_id, run_id
            FROM chat_run_replay_tombstones
            ORDER BY expired_at DESC, rowid DESC
            LIMIT -1 OFFSET ?
            """,
            (self._policy.max_tombstones,),
        ).fetchall()
        for key in tombstones:
            self._connection.execute(
                "DELETE FROM chat_run_replay_tombstones WHERE thread_id = ? AND run_id = ?",
                key,
            )

        if victims:
            logger.info(
                "chat_replay_cleanup_completed",
                extra={
                    "deleted_replay_count": len(victims),
                    "retained_replay_count": kept_total,
                },
            )
        return len(victims)

    def close(self) -> None:
        with self._lock:
            self._connection.close()
