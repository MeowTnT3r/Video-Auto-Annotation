"""Deterministic lifecycle tests for single-start task execution."""

from concurrent.futures import ThreadPoolExecutor
import threading
from types import SimpleNamespace

import pytest

import web.backend.database as db_module
from web.backend.models import Task, VideoAnnotationRecord
from web.backend.services import task_manager as task_manager_module
from web.backend.services.task_manager import TaskManager, TaskStartConflictError


def test_concurrent_start_claims_one_execution_handle(file_db, monkeypatch) -> None:
    _engine, session_factory = file_db
    db_module.init_db()
    with session_factory() as db:
        task = Task(name="并发启动", status="pending")
        db.add(task)
        db.commit()
        db.refresh(task)
        task_id = task.id

    started = 0
    started_lock = threading.Lock()

    class InstrumentedLock:
        def __init__(self) -> None:
            self._inner = threading.Lock()
            self._attempt_guard = threading.Lock()
            self._attempts = 0
            self.second_attempted = threading.Event()

        def __enter__(self):
            with self._attempt_guard:
                self._attempts += 1
                if self._attempts == 2:
                    self.second_attempted.set()
            self._inner.acquire()
            return self

        def __exit__(self, _exc_type, _exc, _traceback) -> None:
            self._inner.release()

    lifecycle_lock = InstrumentedLock()

    class ControlledThread:
        def __init__(self, **_kwargs) -> None:
            lifecycle_lock.second_attempted.wait()

        def start(self) -> None:
            nonlocal started
            with started_lock:
                started += 1

    monkeypatch.setattr(
        task_manager_module,
        "threading",
        SimpleNamespace(Thread=ControlledThread),
    )
    monkeypatch.setattr(TaskManager, "_lock", lifecycle_lock)

    def start() -> str:
        with session_factory() as db:
            try:
                TaskManager.start_task(task_id, db=db)
            except TaskStartConflictError:
                return "conflict"
            return "started"

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(start) for _ in range(2)]
            outcomes = [future.result() for future in futures]

        assert sorted(outcomes) == ["conflict", "started"]
        assert started == 1
    finally:
        TaskManager._running_tasks.pop(task_id, None)
        TaskManager._task_threads.pop(task_id, None)


@pytest.mark.parametrize("failure_phase", ["creation", "start"])
def test_start_failure_restores_pending_task_for_retry(
    db_session, monkeypatch, failure_phase: str
) -> None:
    task = Task(name="可重试启动", status="pending")
    db_session.add(task)
    db_session.commit()
    db_session.refresh(task)

    class StartFailureThread:
        def start(self) -> None:
            raise RuntimeError("synthetic start failure")

    def failing_thread(**_kwargs):
        if failure_phase == "creation":
            raise RuntimeError("synthetic creation failure")
        return StartFailureThread()

    monkeypatch.setattr(
        task_manager_module,
        "threading",
        SimpleNamespace(Thread=failing_thread),
    )

    with pytest.raises(RuntimeError, match="synthetic"):
        TaskManager.start_task(task.id, db=db_session)

    db_session.refresh(task)
    assert task.status == "pending"
    assert task.started_at is None
    assert task.id not in TaskManager._running_tasks
    assert task.id not in TaskManager._task_threads

    class SuccessfulThread:
        def start(self) -> None:
            pass

    monkeypatch.setattr(
        task_manager_module,
        "threading",
        SimpleNamespace(Thread=lambda **_kwargs: SuccessfulThread()),
    )
    try:
        assert TaskManager.start_task(task.id, db=db_session) is True
        db_session.refresh(task)
        assert task.status == "processing"
        assert task.started_at is not None
    finally:
        TaskManager._running_tasks.pop(task.id, None)
        TaskManager._task_threads.pop(task.id, None)


def test_cancelled_execution_handle_blocks_restart_and_retry(
    db_session, monkeypatch
) -> None:
    task = Task(name="取消中的任务", status="pending", failed_videos=1)
    db_session.add(task)
    db_session.commit()
    db_session.refresh(task)
    db_session.add(
        VideoAnnotationRecord(
            task_id=task.id,
            file_path="failed.mp4",
            file_name="failed.mp4",
            status="failed",
        )
    )
    db_session.commit()

    class ControlledThread:
        def start(self) -> None:
            pass

    monkeypatch.setattr(
        task_manager_module,
        "threading",
        SimpleNamespace(Thread=lambda **_kwargs: ControlledThread()),
    )

    try:
        TaskManager.start_task(task.id, db=db_session)
        TaskManager.cancel_task(task.id)

        assert TaskManager._running_tasks[task.id] is False
        assert TaskManager.is_task_running(task.id) is True
        with pytest.raises(ValueError, match="already running"):
            TaskManager.start_task(task.id, db=db_session)
        with pytest.raises(ValueError, match="currently running"):
            TaskManager.retry_failed(db_session, task.id)
    finally:
        TaskManager._running_tasks.pop(task.id, None)
        TaskManager._task_threads.pop(task.id, None)


def test_cancel_stops_pending_videos_before_they_reach_processing(
    file_db, monkeypatch
) -> None:
    _engine, session_factory = file_db
    db_module.init_db()
    with session_factory() as db:
        task = Task(
            name="有界取消",
            status="processing",
            max_workers=2,
            total_videos=5,
        )
        db.add(task)
        db.flush()
        task_id = task.id
        for index in range(5):
            db.add(
                VideoAnnotationRecord(
                    task_id=task_id,
                    file_path=f"video-{index}.mp4",
                    file_name=f"video-{index}.mp4",
                    status="pending",
                )
            )
        db.commit()

    first_workers_started = threading.Event()
    release_workers = threading.Event()
    entered_paths: list[str] = []
    entered_lock = threading.Lock()

    def blocking_process_video(file_path: str) -> dict[str, object]:
        with entered_lock:
            entered_paths.append(file_path)
            if len(entered_paths) == 2:
                first_workers_started.set()
        assert release_workers.wait(timeout=5)
        return {"duration_seconds": 1.0, "keyframes": []}

    class SuccessfulRunner:
        def analyze_video(self, _video_data, *, predefined_tags):
            return {"description": "完成", "tags": [], "segments": []}

    monkeypatch.setattr(task_manager_module, "SessionLocal", session_factory)
    monkeypatch.setattr(task_manager_module, "process_video_file", blocking_process_video)
    monkeypatch.setattr(
        task_manager_module,
        "create_fallback_runner",
        lambda *_a, **_k: SuccessfulRunner(),
    )
    monkeypatch.setattr(task_manager_module.TagManager, "get_active_tag_values", lambda _db: [])
    monkeypatch.setattr(task_manager_module, "_ingest_task_knowledge", lambda *_a: None)

    TaskManager._running_tasks[task_id] = True
    worker = threading.Thread(target=TaskManager._run_task, args=(task_id,))
    worker.start()
    try:
        assert first_workers_started.wait(timeout=5)
        TaskManager.cancel_task(task_id)
        release_workers.set()
        worker.join(timeout=5)

        assert worker.is_alive() is False
        assert set(entered_paths) == {"video-0.mp4", "video-1.mp4"}
        with session_factory() as db:
            task = db.get(Task, task_id)
            assert task is not None
            assert task.status == "cancelled"
            statuses = [
                record.status
                for record in db.query(VideoAnnotationRecord)
                .filter(VideoAnnotationRecord.task_id == task_id)
                .order_by(VideoAnnotationRecord.id)
            ]
        assert statuses == ["pending", "pending", "pending", "pending", "pending"]
    finally:
        release_workers.set()
        worker.join(timeout=5)
        TaskManager._running_tasks.pop(task_id, None)
        TaskManager._task_threads.pop(task_id, None)
