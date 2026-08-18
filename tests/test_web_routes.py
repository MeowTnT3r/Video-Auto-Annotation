"""Public HTTP contracts for the pre-existing task, tag, and annotation routes."""

from types import SimpleNamespace

import pytest

from web.backend.models import Tag, Task, VideoAnnotationRecord
from web.backend.services import task_manager as task_manager_module
from web.backend.services.task_manager import TaskManager


@pytest.mark.parametrize("max_workers", [0, -1, 21, 10**100, True])
def test_json_task_creation_rejects_invalid_max_workers(
    route_client, max_workers
) -> None:
    client, session_factory = route_client

    response = client.post(
        "/api/tasks",
        json={"name": "非法并发数", "max_workers": max_workers},
    )

    assert response.status_code == 422
    with session_factory() as db:
        assert db.query(Task).count() == 0


def test_json_task_creation_uses_shared_worker_default(route_client) -> None:
    client, session_factory = route_client

    response = client.post("/api/tasks", json={"name": "默认并发数"})

    assert response.status_code == 201
    assert response.json()["max_workers"] == 5
    with session_factory() as db:
        assert db.query(Task).one().max_workers == 5


def test_active_tag_values_static_route_is_reachable(route_client) -> None:
    client, session_factory = route_client
    with session_factory() as db:
        db.add_all(
            [
                Tag(name="夜间", value="night", is_active=True),
                Tag(name="停用", value="disabled", is_active=False),
            ]
        )
        db.commit()

    response = client.get("/api/tags/values/active")

    assert response.status_code == 200
    assert response.json()["success"] is True
    values = response.json()["data"]["values"]
    assert "night" in values
    assert "disabled" not in values


def test_tag_crud_lifecycle_is_available_through_http(route_client) -> None:
    client, _session_factory = route_client

    created = client.post(
        "/api/tags",
        json={"name": "雨天", "value": "rain", "description": "雨天场景"},
    )
    tag_id = created.json()["id"]
    fetched = client.get(f"/api/tags/{tag_id}")
    active_list = client.get("/api/tags", params={"active_only": True})
    updated = client.put(
        f"/api/tags/{tag_id}",
        json={"name": "雨夜", "is_active": False},
    )
    deleted = client.delete(f"/api/tags/{tag_id}")
    missing = client.get(f"/api/tags/{tag_id}")

    assert created.status_code == 201
    assert fetched.status_code == 200
    assert fetched.json()["value"] == "rain"
    assert any(tag["id"] == tag_id for tag in active_list.json()["tags"])
    assert updated.status_code == 200
    assert updated.json()["name"] == "雨夜"
    assert updated.json()["is_active"] is False
    assert deleted.status_code == 200
    assert deleted.json()["success"] is True
    assert missing.status_code == 404


def test_tag_description_omission_preserves_and_null_clears_through_http(
    route_client,
) -> None:
    client, session_factory = route_client
    created = client.post(
        "/api/tags",
        json={"name": "雨天", "value": "rain", "description": "雨天场景"},
    )
    tag_id = created.json()["id"]

    preserved = client.put(f"/api/tags/{tag_id}", json={"name": "雨夜"})

    assert preserved.status_code == 200
    assert preserved.json()["description"] == "雨天场景"
    with session_factory() as db:
        assert db.get(Tag, tag_id).description == "雨天场景"

    cleared = client.put(f"/api/tags/{tag_id}", json={"description": None})

    assert cleared.status_code == 200
    assert cleared.json()["description"] is None
    with session_factory() as db:
        assert db.get(Tag, tag_id).description is None


def test_tag_route_translates_duplicate_and_missing_mutations(route_client) -> None:
    client, _session_factory = route_client
    payload = {"name": "重复标签", "value": "duplicate"}
    created = client.post("/api/tags", json=payload)

    duplicate = client.post("/api/tags", json=payload)
    missing_update = client.put("/api/tags/999999", json={"name": "不存在"})
    missing_delete = client.delete("/api/tags/999999")

    assert created.status_code == 201
    assert duplicate.status_code == 400
    assert "already exists" in duplicate.json()["detail"]
    assert missing_update.status_code == 400
    assert "not found" in missing_update.json()["detail"]
    assert missing_delete.status_code == 400
    assert "not found" in missing_delete.json()["detail"]


def test_task_crud_and_invalid_lifecycle_operations_have_http_contracts(
    route_client,
) -> None:
    client, _session_factory = route_client

    created = client.post(
        "/api/tasks",
        json={"name": "路由验收任务", "video_paths": [], "max_workers": 2},
    )
    task_id = created.json()["id"]
    listed = client.get("/api/tasks", params={"skip": 0, "limit": 10})
    detail = client.get(f"/api/tasks/{task_id}")
    cancelled = client.post(f"/api/tasks/{task_id}/cancel")
    retried = client.post(f"/api/tasks/{task_id}/retry")
    deleted = client.delete(f"/api/tasks/{task_id}")
    missing = client.get(f"/api/tasks/{task_id}")

    assert created.status_code == 201
    assert created.json()["total_videos"] == 0
    assert created.json()["progress"] == 0.0
    assert listed.status_code == 200
    assert any(task["id"] == task_id for task in listed.json()["tasks"])
    assert detail.status_code == 200
    assert detail.json()["video_annotations"] == []
    assert cancelled.status_code == 400
    assert "not running" in cancelled.json()["detail"]
    assert retried.status_code == 400
    assert "No failed videos" in retried.json()["detail"]
    assert deleted.status_code == 200
    assert deleted.json()["success"] is True
    assert missing.status_code == 404


def test_task_start_cancel_and_retry_routes_delegate_lifecycle_operations(
    route_client, monkeypatch,
) -> None:
    client, session_factory = route_client
    running: set[int] = set()

    def fake_start(task_id: int, progress_callback=None, *, db=None) -> bool:
        running.add(task_id)
        return True

    def fake_cancel(task_id: int) -> bool:
        running.discard(task_id)
        return True

    monkeypatch.setattr(TaskManager, "start_task", fake_start)
    monkeypatch.setattr(TaskManager, "cancel_task", fake_cancel)
    monkeypatch.setattr(
        TaskManager, "is_task_running", lambda task_id: task_id in running
    )
    created = client.post("/api/tasks", json={"name": "生命周期验收"})
    task_id = created.json()["id"]

    started = client.post(f"/api/tasks/{task_id}/start")
    cancelled = client.post(f"/api/tasks/{task_id}/cancel")
    with session_factory() as db:
        task = db.get(Task, task_id)
        task.status = "failed"
        task.total_videos = 1
        task.failed_videos = 1
        db.add(
            VideoAnnotationRecord(
                task_id=task_id,
                file_path="failed.mp4",
                file_name="failed.mp4",
                status="failed",
                error_message="合成失败",
            )
        )
        db.commit()
    retried = client.post(f"/api/tasks/{task_id}/retry")

    assert started.status_code == 200
    assert started.json()["success"] is True
    assert cancelled.status_code == 200
    assert cancelled.json()["success"] is True
    assert retried.status_code == 200
    assert retried.json()["success"] is True
    assert task_id in running
    with session_factory() as db:
        record = (
            db.query(VideoAnnotationRecord)
            .filter(VideoAnnotationRecord.task_id == task_id)
            .one()
        )
        assert record.status == "pending"
        assert record.error_message is None


def test_repeated_task_start_returns_conflict(route_client, monkeypatch) -> None:
    client, _session_factory = route_client

    class ControlledThread:
        def __init__(self, **_kwargs) -> None:
            pass

        def start(self) -> None:
            pass

    monkeypatch.setattr(
        task_manager_module,
        "threading",
        SimpleNamespace(Thread=ControlledThread),
    )
    task_id = client.post("/api/tasks", json={"name": "单次启动"}).json()["id"]

    try:
        first = client.post(f"/api/tasks/{task_id}/start")
        second = client.post(f"/api/tasks/{task_id}/start")

        assert first.status_code == 200
        assert second.status_code == 409
        assert second.json()["detail"] == f"Task {task_id} is already running"
    finally:
        TaskManager._running_tasks.pop(task_id, None)
        TaskManager._task_threads.pop(task_id, None)


def test_annotation_list_summary_and_detail_are_consistent(route_client) -> None:
    client, session_factory = route_client
    with session_factory() as db:
        task = Task(
            name="标注路由验收",
            status="completed",
            total_videos=2,
            processed_videos=2,
            successful_videos=1,
            failed_videos=1,
        )
        db.add(task)
        db.commit()
        db.refresh(task)
        db.add_all(
            [
                VideoAnnotationRecord(
                    task_id=task.id,
                    file_path="night.mp4",
                    file_name="night.mp4",
                    status="completed",
                    description="夜间车流",
                    tags=["vehicle_movement"],
                    segments=[
                        {
                            "start_seconds": 1.0,
                            "end_seconds": 4.0,
                            "description": "车辆驶过",
                        }
                    ],
                ),
                VideoAnnotationRecord(
                    task_id=task.id,
                    file_path="broken.mp4",
                    file_name="broken.mp4",
                    status="failed",
                    error_message="无法读取",
                ),
            ]
        )
        db.commit()
        task_id = task.id

    listed = client.get(f"/api/annotations/task/{task_id}")
    summary = client.get(f"/api/annotations/task/{task_id}/summary")
    annotation_id = listed.json()[0]["id"]
    detail = client.get(f"/api/annotations/video/{annotation_id}")
    missing_task = client.get("/api/annotations/task/999999")
    missing_annotation = client.get("/api/annotations/video/999999")

    assert listed.status_code == 200
    assert [item["status"] for item in listed.json()] == ["completed", "failed"]
    assert summary.status_code == 200
    assert summary.json()["total_videos_processed"] == 2
    assert summary.json()["successful_annotations"] == 1
    assert summary.json()["failed_annotations"] == 1
    assert detail.status_code == 200
    assert detail.json()["segments"][0]["description"] == "车辆驶过"
    assert missing_task.status_code == 404
    assert missing_annotation.status_code == 404
