"""Task-tool thin-wrapper tests: REST-consistent behavior and Chinese failures."""

import pytest

from sqlalchemy import select

from web.backend.models import Task, VideoAnnotationRecord
from web.backend.services.agent import TaskToolSet
from web.backend.services.task_manager import TaskManager


def _make_task(db, name="测试任务", status="pending", **kwargs) -> Task:
    task = Task(
        name=name,
        status=status,
        total_videos=kwargs.pop("total_videos", 0),
        processed_videos=kwargs.pop("processed_videos", 0),
        successful_videos=kwargs.pop("successful_videos", 0),
        failed_videos=kwargs.pop("failed_videos", 0),
        **kwargs,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def test_create_task_matches_rest_behavior(db_session) -> None:
    toolset = TaskToolSet(db_session)

    result = toolset.execute(
        "create_task",
        {"name": "夜间巡检", "video_paths": [], "max_workers": 3},
    )

    assert result["ok"] is True
    assert result["data"]["name"] == "夜间巡检"
    assert result["data"]["status"] == "pending"
    task = db_session.get(Task, result["data"]["task_id"])
    assert task is not None
    assert task.name == "夜间巡检"
    assert task.max_workers == 3


def test_create_task_uses_shared_worker_default(db_session) -> None:
    result = TaskToolSet(db_session).execute(
        "create_task",
        {"name": "默认并发数", "video_paths": []},
    )

    task = db_session.get(Task, result["data"]["task_id"])
    assert task is not None
    assert task.max_workers == 5


@pytest.mark.parametrize("max_workers", [0, -1, 21, 10**100, True])
def test_create_task_rejects_invalid_worker_count(db_session, max_workers) -> None:
    result = TaskToolSet(db_session).execute(
        "create_task",
        {"name": "非法并发数", "video_paths": [], "max_workers": max_workers},
    )

    assert result == {
        "ok": False,
        "error": "max_workers 必须是 1 到 20 之间的整数。",
    }
    assert db_session.query(Task).count() == 0


def test_create_task_rejects_missing_video_paths(db_session) -> None:
    toolset = TaskToolSet(db_session)

    result = toolset.execute(
        "create_task",
        {"name": "空任务", "video_paths": ["C:\\不存在\\a.mp4"]},
    )

    assert result["ok"] is False
    assert "视频文件不存在" in result["error"]
    assert db_session.query(Task).count() == 0


def test_create_task_without_name_is_chinese(db_session) -> None:
    result = TaskToolSet(db_session).execute("create_task", {})

    assert result == {"ok": False, "error": "创建任务需要提供任务名称。"}


def test_get_task_missing_is_chinese(db_session) -> None:
    result = TaskToolSet(db_session).execute("get_task", {"task_id": 404})

    assert result == {"ok": False, "error": "任务 404 不存在。"}


def test_get_task_returns_status_and_annotations(db_session) -> None:
    task = _make_task(
        db_session,
        name="巡检",
        status="completed",
        total_videos=1,
        processed_videos=1,
        successful_videos=1,
    )
    db_session.add(
        VideoAnnotationRecord(
            task_id=task.id,
            file_path="x.mp4",
            file_name="x.mp4",
            status="completed",
            description="夜间车流",
            tags=["夜间车流"],
        )
    )
    db_session.commit()

    result = TaskToolSet(db_session).execute("get_task", {"task_id": task.id})

    assert result["ok"] is True
    assert result["data"]["task"]["status"] == "completed"
    assert result["data"]["annotations"] == [
        {
            "id": 1,
            "file_name": "x.mp4",
            "status": "completed",
            "description": "夜间车流",
            "tags": ["夜间车流"],
            "error_message": None,
        }
    ]


def test_get_task_missing_id_argument_is_chinese(db_session) -> None:
    result = TaskToolSet(db_session).execute("get_task", {})

    assert result["ok"] is False
    assert "task_id" in result["error"]


def test_retry_missing_task_is_chinese(db_session) -> None:
    result = TaskToolSet(db_session).execute("retry_task", {"task_id": 404})

    assert result == {"ok": False, "error": "任务 404 不存在。"}


def test_retry_without_failed_records_is_chinese(db_session) -> None:
    task = _make_task(db_session)

    result = TaskToolSet(db_session).execute("retry_task", {"task_id": task.id})

    assert result == {
        "ok": False,
        "error": f"任务 {task.id} 没有失败的标注记录，无需重试。",
    }


def test_retry_requeues_failed_records_and_starts(monkeypatch, db_session) -> None:
    started: list[int] = []

    def fake_start(task_id, progress_callback=None, *, db=None):
        started.append(task_id)
        return True

    monkeypatch.setattr(TaskManager, "start_task", fake_start)
    task = _make_task(
        db_session,
        status="failed",
        total_videos=1,
        failed_videos=1,
    )
    db_session.add(
        VideoAnnotationRecord(
            task_id=task.id,
            file_path="bad.mp4",
            file_name="bad.mp4",
            status="failed",
            error_message="boom",
        )
    )
    db_session.commit()

    result = TaskToolSet(db_session).execute("retry_task", {"task_id": task.id})

    assert result["ok"] is True
    assert started == [task.id]
    record = db_session.execute(select(VideoAnnotationRecord)).scalar_one()
    assert record.status == "pending"
    assert record.error_message is None


def test_cancel_missing_task_is_chinese(db_session) -> None:
    result = TaskToolSet(db_session).execute("cancel_task", {"task_id": 404})

    assert result == {"ok": False, "error": "任务 404 不存在。"}


def test_cancel_not_running_is_chinese(db_session) -> None:
    task = _make_task(db_session)

    result = TaskToolSet(db_session).execute("cancel_task", {"task_id": task.id})

    assert result == {
        "ok": False,
        "error": f"任务 {task.id} 当前未在运行，无法取消。",
    }


def test_cancel_running_task_requests_cancellation(db_session) -> None:
    task = _make_task(db_session)
    TaskManager._running_tasks[task.id] = True
    TaskManager._task_threads[task.id] = object()
    try:
        result = TaskToolSet(db_session).execute("cancel_task", {"task_id": task.id})
        assert result["ok"] is True
        assert result["data"]["task_id"] == task.id
        assert TaskManager._running_tasks.get(task.id) is False
    finally:
        TaskManager._running_tasks.pop(task.id, None)
        TaskManager._task_threads.pop(task.id, None)


def test_unknown_tool_is_chinese(db_session) -> None:
    result = TaskToolSet(db_session).execute("explode", {})

    assert result == {"ok": False, "error": "未知工具：explode"}
