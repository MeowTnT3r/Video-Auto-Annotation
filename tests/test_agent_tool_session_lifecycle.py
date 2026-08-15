"""Agent 工具公开执行接缝的数据库 Session 生命周期。"""

from __future__ import annotations

from threading import Thread, get_ident
from typing import Any, cast

from sqlalchemy.orm import Session, sessionmaker

from web.backend.models import Task
from web.backend.services.agent import RetrievalToolSet, SettingsTagToolSet, TaskToolSet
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
