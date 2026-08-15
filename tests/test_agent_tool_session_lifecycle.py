"""Agent 工具公开执行接缝的数据库 Session 生命周期。"""

from __future__ import annotations

from threading import Event, Thread, get_ident
from typing import Any, cast

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from web.backend.models import Task
from web.backend.database import Base, SQLITE_BUSY_TIMEOUT_SECONDS
from web.backend.services.agent import RetrievalToolSet, SettingsTagToolSet, TaskToolSet
from web.backend.services.agent.cancellation import (
    AgentGenerationCancelled,
    cancellation_scope,
)
from web.backend.services.agent.tool_execution import execute_tool_with_events
from web.backend.services.knowledge.service import KnowledgeService


class TrackingSession(Session):
    created_threads: list[int] = []
    closed_threads: list[int] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.created_threads.append(get_ident())

    def close(self) -> None:
        self.closed_threads.append(get_ident())
        super().close()


class ExplodingSession(TrackingSession):
    def execute(self, *args: Any, **kwargs: Any):
        raise RuntimeError("database exploded")


class RollbackTrackingSession(ExplodingSession):
    rollback_threads: list[int] = []

    def rollback(self) -> None:
        self.rollback_threads.append(get_ident())
        super().rollback()


def _run_in_worker(operation):
    result: list[dict[str, Any]] = []
    worker = Thread(target=lambda: result.append(operation()))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive()
    return result[0], worker.ident


def _tracking_factory(db_session: Session):
    TrackingSession.created_threads = []
    TrackingSession.closed_threads = []
    return sessionmaker(bind=db_session.get_bind(), class_=TrackingSession)


def test_task_tool_closes_execution_session_after_unexpected_exception(db_session) -> None:
    TrackingSession.created_threads = []
    TrackingSession.closed_threads = []
    factory = sessionmaker(bind=db_session.get_bind(), class_=ExplodingSession)

    result, worker_ident = _run_in_worker(
        lambda: TaskToolSet(session_factory=factory).execute("get_task", {"task_id": 1})
    )

    assert result == {"ok": False, "error": "任务操作失败，请稍后重试。"}
    assert TrackingSession.created_threads == [worker_ident]
    assert TrackingSession.closed_threads == [worker_ident]


def test_task_tool_uses_and_closes_session_created_in_execution_thread(db_session) -> None:
    task = Task(name="生命周期任务", status="pending", total_videos=0)
    db_session.add(task)
    db_session.commit()
    factory = _tracking_factory(db_session)

    result, worker_ident = _run_in_worker(
        lambda: TaskToolSet(db_session, session_factory=factory).execute(
            "get_task", {"task_id": task.id}
        )
    )

    assert result["ok"] is True
    assert TrackingSession.created_threads == [worker_ident]
    assert TrackingSession.closed_threads == [worker_ident]


def test_settings_tool_closes_execution_session_after_domain_failure(db_session) -> None:
    factory = _tracking_factory(db_session)

    result, worker_ident = _run_in_worker(
        lambda: SettingsTagToolSet(db_session, session_factory=factory).execute(
            "set_tag_active", {"tag_id": "invalid", "is_active": True}
        )
    )

    assert result["ok"] is False
    assert TrackingSession.created_threads == [worker_ident]
    assert TrackingSession.closed_threads == [worker_ident]


def test_settings_tool_rolls_back_unexpected_database_failure(db_session) -> None:
    TrackingSession.created_threads = []
    TrackingSession.closed_threads = []
    RollbackTrackingSession.rollback_threads = []
    factory = sessionmaker(bind=db_session.get_bind(), class_=RollbackTrackingSession)

    result, worker_ident = _run_in_worker(
        lambda: SettingsTagToolSet(session_factory=factory).execute("list_tags", {})
    )

    assert result == {"ok": False, "error": "设置或标签操作失败，请稍后重试。"}
    assert RollbackTrackingSession.rollback_threads == [worker_ident]
    assert TrackingSession.closed_threads == [worker_ident]


def test_retrieval_tool_closes_execution_session_after_domain_failure(db_session) -> None:
    factory = _tracking_factory(db_session)
    service = cast(KnowledgeService, object())

    result, worker_ident = _run_in_worker(
        lambda: RetrievalToolSet(
            db_session,
            knowledge_service=service,
            session_factory=factory,
        ).execute("reingest_annotation", {"annotation_id": 404})
    )

    assert result["ok"] is False
    assert TrackingSession.created_threads == [worker_ident]
    assert TrackingSession.closed_threads == [worker_ident]


def test_task_tool_database_lock_timeout_closes_execution_session(tmp_path) -> None:
    assert 0 < SQLITE_BUSY_TIMEOUT_SECONDS <= 5
    engine = create_engine(
        f"sqlite:///{tmp_path / 'locked.db'}",
        connect_args={"check_same_thread": False, "timeout": 0.05},
    )
    Base.metadata.create_all(bind=engine)
    TrackingSession.created_threads = []
    TrackingSession.closed_threads = []
    factory = sessionmaker(bind=engine, class_=TrackingSession)
    blocker = engine.connect()
    blocker.exec_driver_sql("BEGIN IMMEDIATE")
    try:
        result, worker_ident = _run_in_worker(
            lambda: TaskToolSet(session_factory=factory).execute(
                "create_task", {"name": "锁等待任务"}
            )
        )
    finally:
        blocker.rollback()
        blocker.close()
        engine.dispose()

    assert result == {"ok": False, "error": "任务操作失败，请稍后重试。"}
    assert TrackingSession.created_threads == [worker_ident]
    assert TrackingSession.closed_threads == [worker_ident]


def test_cancelled_tool_checkpoint_does_not_start_operation_or_session() -> None:
    cancellation = Event()
    cancellation.set()
    operations: list[str] = []
    events: list[dict[str, Any]] = []

    def operation() -> dict[str, Any]:
        operations.append("started")
        return {"ok": True}

    with cancellation_scope(cancellation):
        with pytest.raises(AgentGenerationCancelled):
            execute_tool_with_events(
                name="create_task",
                arguments={"name": "不应创建"},
                operation=operation,
                failure_message="失败",
                writer=events.append,
            )

    assert operations == []
    assert events == []
