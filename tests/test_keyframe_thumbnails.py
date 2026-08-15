"""Public contracts for persistent keyframe thumbnail assets."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import web.backend.database as db_module
import web.backend.services.keyframe_assets as keyframe_assets_module
import web.backend.services.task_manager as task_manager_module
from src.video_agent.core.config import settings
from web.backend.app import app
from web.backend.database import Base
from web.backend.models import Task, VideoAnnotationRecord
from web.backend.services.keyframe_assets import KeyframeAssetError, stage_asset_deletion
from web.backend.services.task_manager import TaskManager


class _SuccessfulRunner:
    def analyze_video(self, video_data, predefined_tags=None):
        return {
            "description": "车辆驶过路口",
            "tags": ["vehicle_movement"],
            "segments": [],
        }


class _NoopKnowledgeService:
    def ingest_task(self, db, task_id):
        return []


def _wait_until_finished(client: TestClient, task_id: int) -> str:
    deadline = time.time() + 10
    while time.time() < deadline:
        status = str(client.get(f"/api/tasks/{task_id}").json()["status"])
        if status in {"completed", "partial", "failed", "cancelled"} and not (
            TaskManager.is_task_running(task_id)
        ):
            return status
        time.sleep(0.02)
    raise AssertionError("task did not finish")


@pytest.fixture
def thumbnail_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    database_path = tmp_path / "business.db"
    engine = create_engine(f"sqlite:///{database_path}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(engine)

    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", factory)
    monkeypatch.setattr(task_manager_module, "SessionLocal", factory)
    monkeypatch.setattr(settings, "allowed_video_input_roots", [str(tmp_path)])
    monkeypatch.setenv("VA_KEYFRAME_THUMBNAIL_DIR", str(tmp_path / "thumbnails"))
    monkeypatch.setenv("VA_SECRET_KEY_FILE", str(tmp_path / ".secret-key"))
    monkeypatch.setenv("VA_AGENT_STATE_PATH", str(tmp_path / "agent-state.db"))
    monkeypatch.setattr(
        task_manager_module,
        "create_fallback_runner",
        lambda db, on_fallback=None: _SuccessfulRunner(),
    )
    monkeypatch.setattr(
        task_manager_module,
        "build_knowledge_service",
        lambda db: _NoopKnowledgeService(),
    )

    previous_overrides = dict(app.dependency_overrides)
    try:
        yield factory, tmp_path
    finally:
        app.dependency_overrides = previous_overrides
        engine.dispose()


def test_completed_task_exposes_thumbnails_after_temp_cleanup_and_restart(
    thumbnail_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory, tmp_path = thumbnail_app
    video_path = tmp_path / "camera.mp4"
    video_path.write_bytes(b"video")
    extraction_dir = tmp_path / "temporary-extraction"
    extraction_dir.mkdir()
    first = extraction_dir / "first.jpg"
    second = extraction_dir / "second.jpg"
    first.write_bytes(b"first-thumbnail")
    second.write_bytes(b"second-thumbnail")

    monkeypatch.setattr(
        task_manager_module,
        "process_video_file",
        lambda _path: {
            "duration_seconds": 3.0,
            "is_abnormal": False,
            "abnormality_reason": None,
            "keyframes": [
                {"path": str(first), "frame_index": 7, "timestamp_seconds": 0.35},
                {"path": str(second), "frame_index": 41, "timestamp_seconds": 2.05},
            ],
            "keyframe_paths": [str(first), str(second)],
            "temp_dir": str(extraction_dir),
        },
    )

    with TestClient(app) as client:
        created = client.post(
            "/api/tasks",
            json={"name": "关键帧持久化", "video_paths": [str(video_path)], "max_workers": 1},
        )
        task_id = created.json()["id"]
        assert client.post(f"/api/tasks/{task_id}/start").status_code == 200
        assert _wait_until_finished(client, task_id) == "completed"

        annotation = client.get(f"/api/annotations/task/{task_id}").json()[0]
        assert annotation["keyframes"] == [
            {
                "frame_idx": 7,
                "timestamp_sec": 0.35,
                "thumbnail_url": annotation["keyframes"][0]["thumbnail_url"],
            },
            {
                "frame_idx": 41,
                "timestamp_sec": 2.05,
                "thumbnail_url": annotation["keyframes"][1]["thumbnail_url"],
            },
        ]
        assert not extraction_dir.exists()
        urls = [item["thumbnail_url"] for item in annotation["keyframes"]]
        assert all(
            url.startswith(f"/api/annotations/video/{annotation['id']}/keyframes/") for url in urls
        )
        assert client.get(urls[0]).content == b"first-thumbnail"
        assert client.get(urls[1]).content == b"second-thumbnail"

    # Reopening the application simulates a service restart: references remain usable.
    with TestClient(app) as restarted_client:
        detail = restarted_client.get(f"/api/annotations/video/{annotation['id']}").json()
        assert detail["keyframes"] == annotation["keyframes"]
        assert restarted_client.get(urls[0]).content == b"first-thumbnail"

    with factory() as db:
        stored = db.get(VideoAnnotationRecord, annotation["id"])
        assert stored is not None
        assert stored.keyframes == annotation["keyframes"]


def test_legacy_null_keyframes_are_returned_as_an_empty_list(route_client) -> None:
    client, factory = route_client
    with factory() as db:
        task = Task(name="旧记录", status="completed")
        db.add(task)
        db.flush()
        record = VideoAnnotationRecord(
            task_id=task.id,
            file_path="legacy.mp4",
            file_name="legacy.mp4",
            status="completed",
            keyframes=None,
        )
        db.add(record)
        db.commit()
        record_id = record.id

    response = client.get(f"/api/annotations/video/{record_id}")

    assert response.status_code == 200
    assert response.json()["keyframes"] == []


def test_annotation_and_task_deletion_remove_only_owned_thumbnail_assets(
    thumbnail_app,
) -> None:
    factory, tmp_path = thumbnail_app
    thumbnail_root = tmp_path / "thumbnails"
    with factory() as db:
        task = Task(name="清理", status="completed")
        db.add(task)
        db.flush()
        first = VideoAnnotationRecord(
            task_id=task.id,
            file_path="first.mp4",
            file_name="first.mp4",
            status="completed",
        )
        second = VideoAnnotationRecord(
            task_id=task.id,
            file_path="second.mp4",
            file_name="second.mp4",
            status="completed",
        )
        db.add_all([first, second])
        db.flush()
        first_dir = thumbnail_root / str(first.id)
        second_dir = thumbnail_root / str(second.id)
        first_dir.mkdir(parents=True)
        second_dir.mkdir(parents=True)
        first_file = first_dir / "11111111111111111111111111111111.jpg"
        second_file = second_dir / "22222222222222222222222222222222.jpg"
        first_file.write_bytes(b"first")
        second_file.write_bytes(b"second")
        first.keyframes = [
            {
                "frame_idx": 1,
                "timestamp_sec": 0.1,
                "thumbnail_url": f"/api/annotations/video/{first.id}/keyframes/{first_file.name}",
            }
        ]
        second.keyframes = [
            {
                "frame_idx": 2,
                "timestamp_sec": 0.2,
                "thumbnail_url": f"/api/annotations/video/{second.id}/keyframes/{second_file.name}",
            }
        ]
        db.commit()
        task_id, first_id, second_id = task.id, first.id, second.id

    with TestClient(app) as client:
        deleted = client.delete(f"/api/annotations/video/{first_id}")
        assert deleted.status_code == 200
        assert not first_file.exists()
        assert second_file.exists()
        assert client.delete(f"/api/annotations/video/{first_id}").status_code == 404

        assert client.delete(f"/api/tasks/{task_id}").status_code == 200
        assert not second_file.exists()
        assert client.delete(f"/api/tasks/{task_id}").status_code == 400

    with factory() as db:
        assert db.execute(select(VideoAnnotationRecord)).scalars().all() == []


def test_thumbnail_route_cannot_read_unreferenced_or_traversal_paths(
    thumbnail_app,
) -> None:
    factory, tmp_path = thumbnail_app
    secret = tmp_path / "secret.txt"
    secret.write_text("do not expose", encoding="utf-8")
    with factory() as db:
        task = Task(name="访问边界", status="completed")
        db.add(task)
        db.flush()
        record = VideoAnnotationRecord(
            task_id=task.id,
            file_path="video.mp4",
            file_name="video.mp4",
            status="completed",
            keyframes=[],
        )
        db.add(record)
        db.commit()
        record_id = record.id

    with TestClient(app) as client:
        assert (
            client.get(
                f"/api/annotations/video/{record_id}/keyframes/not-referenced.jpg"
            ).status_code
            == 404
        )
        assert client.get(
            f"/api/annotations/video/{record_id}/keyframes/..%2F..%2Fsecret.txt"
        ).status_code in {404, 422}
        assert (
            b"do not expose"
            not in client.get(
                f"/api/annotations/video/{record_id}/keyframes/not-referenced.jpg"
            ).content
        )


def test_failed_thumbnail_batch_rolls_back_assets_and_cleans_extraction_temp(
    thumbnail_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory, tmp_path = thumbnail_app
    video_path = tmp_path / "camera.mp4"
    video_path.write_bytes(b"video")
    extraction_dir = tmp_path / "failed-extraction"
    extraction_dir.mkdir()
    first = extraction_dir / "first.jpg"
    first.write_bytes(b"first-thumbnail")

    monkeypatch.setattr(
        task_manager_module,
        "process_video_file",
        lambda _path: {
            "duration_seconds": 3.0,
            "is_abnormal": False,
            "abnormality_reason": None,
            "keyframes": [
                {"path": str(first), "frame_index": 1, "timestamp_seconds": 0.05},
                {
                    "path": str(extraction_dir / "missing.jpg"),
                    "frame_index": 2,
                    "timestamp_seconds": 0.1,
                },
            ],
            "temp_dir": str(extraction_dir),
        },
    )

    with TestClient(app) as client:
        task_id = client.post(
            "/api/tasks",
            json={"name": "回滚关键帧", "video_paths": [str(video_path)], "max_workers": 1},
        ).json()["id"]
        client.post(f"/api/tasks/{task_id}/start")
        assert _wait_until_finished(client, task_id) == "failed"
        annotation = client.get(f"/api/annotations/task/{task_id}").json()[0]

    assert annotation["status"] == "failed"
    assert annotation["keyframes"] == []
    assert not extraction_dir.exists()
    assert not (tmp_path / "thumbnails" / str(annotation["id"])).exists()
    with factory() as db:
        stored = db.get(VideoAnnotationRecord, annotation["id"])
        assert stored is not None and (stored.keyframes or []) == []


def test_post_commit_cleanup_failure_leaves_retryable_tombstone(
    thumbnail_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory, tmp_path = thumbnail_app
    with factory() as db:
        task = Task(name="可重试清理", status="completed")
        db.add(task)
        db.flush()
        record = VideoAnnotationRecord(
            task_id=task.id,
            file_path="video.mp4",
            file_name="video.mp4",
            status="completed",
        )
        db.add(record)
        db.flush()
        asset_dir = tmp_path / "thumbnails" / str(record.id)
        asset_dir.mkdir(parents=True)
        asset = asset_dir / "33333333333333333333333333333333.jpg"
        asset.write_bytes(b"thumbnail")
        record.keyframes = [
            {
                "frame_idx": 3,
                "timestamp_sec": 0.3,
                "thumbnail_url": f"/api/annotations/video/{record.id}/keyframes/{asset.name}",
            }
        ]
        db.commit()
        record_id = record.id

    real_rmtree = keyframe_assets_module.shutil.rmtree
    calls = 0

    def fail_once(path):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("locked thumbnail")
        return real_rmtree(path)

    monkeypatch.setattr(keyframe_assets_module.shutil, "rmtree", fail_once)
    with TestClient(app, raise_server_exceptions=False) as client:
        failed = client.delete(f"/api/annotations/video/{record_id}")
        assert failed.status_code == 500
        tombstones = list((tmp_path / "thumbnails" / ".trash").glob("annotation_record-1-*"))
        assert len(tombstones) == 1
        assert (tombstones[0] / str(record_id) / asset.name).exists()
        with factory() as db:
            assert db.get(VideoAnnotationRecord, record_id) is None

        retried = client.delete(f"/api/annotations/video/{record_id}")
        assert retried.status_code == 200
        assert not tombstones[0].exists()
        assert client.delete(f"/api/annotations/video/{record_id}").status_code == 404


def test_database_failure_discards_new_assets_and_preserves_pending_record(
    db_session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("VA_KEYFRAME_THUMBNAIL_DIR", str(tmp_path / "thumbnails"))
    task = Task(name="数据库回滚", status="processing")
    db_session.add(task)
    db_session.flush()
    record = VideoAnnotationRecord(
        task_id=task.id,
        file_path="video.mp4",
        file_name="video.mp4",
        status="processing",
    )
    db_session.add(record)
    db_session.commit()
    source_dir = tmp_path / "transaction-temp"
    source_dir.mkdir()
    source = source_dir / "frame.jpg"
    source.write_bytes(b"thumbnail")

    def fail_commit() -> None:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(db_session, "commit", fail_commit)
    with pytest.raises(RuntimeError, match="database unavailable"):
        TaskManager._update_record_success(
            db_session,
            record.id,
            {
                "description": "车辆驶过",
                "tags": ["vehicle_movement"],
                "segments": [],
                "duration_seconds": 1.0,
                "keyframes": [{"path": str(source), "frame_index": 9, "timestamp_seconds": 0.45}],
                "temp_dir": str(source_dir),
            },
        )

    assert not source_dir.exists()
    assert not (tmp_path / "thumbnails" / str(record.id)).exists()
    db_session.expire_all()
    stored = db_session.get(VideoAnnotationRecord, record.id)
    assert stored is not None
    assert stored.status == "processing"
    assert (stored.keyframes or []) == []


def test_delete_database_failure_restores_thumbnail_and_record(
    thumbnail_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory, tmp_path = thumbnail_app
    with factory() as db:
        task = Task(name="删除回滚", status="completed")
        db.add(task)
        db.flush()
        record = VideoAnnotationRecord(
            task_id=task.id,
            file_path="video.mp4",
            file_name="video.mp4",
            status="completed",
        )
        db.add(record)
        db.flush()
        asset_dir = tmp_path / "thumbnails" / str(record.id)
        asset_dir.mkdir(parents=True)
        asset = asset_dir / "44444444444444444444444444444444.jpg"
        asset.write_bytes(b"thumbnail")
        record.keyframes = [
            {
                "frame_idx": 4,
                "timestamp_sec": 0.4,
                "thumbnail_url": f"/api/annotations/video/{record.id}/keyframes/{asset.name}",
            }
        ]
        db.commit()
        record_id = record.id
        real_commit = db.commit

        def fail_commit() -> None:
            raise RuntimeError("database unavailable")

        monkeypatch.setattr(db, "commit", fail_commit)
        with pytest.raises(RuntimeError, match="database unavailable"):
            TaskManager.delete_annotation_record(db, record_id)

        assert asset.exists()
        db.expire_all()
        assert db.get(VideoAnnotationRecord, record_id) is not None
        monkeypatch.setattr(db, "commit", real_commit)
        assert TaskManager.delete_annotation_record(db, record_id) is True
        assert not asset.exists()


def test_late_worker_result_for_deleted_record_cannot_leave_orphan_assets(
    db_session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("VA_KEYFRAME_THUMBNAIL_DIR", str(tmp_path / "thumbnails"))
    source_dir = tmp_path / "late-worker-temp"
    source_dir.mkdir()
    source = source_dir / "frame.jpg"
    source.write_bytes(b"thumbnail")

    with pytest.raises(KeyframeAssetError, match="标注记录 999 不存在"):
        TaskManager._update_record_success(
            db_session,
            999,
            {
                "description": "车辆驶过",
                "tags": ["vehicle_movement"],
                "segments": [],
                "duration_seconds": 1.0,
                "keyframes": [{"path": str(source), "frame_index": 9, "timestamp_seconds": 0.45}],
                "temp_dir": str(source_dir),
            },
        )

    assert not source_dir.exists()
    assert not (tmp_path / "thumbnails" / "999").exists()


def test_restart_restores_staged_assets_when_database_record_survived(
    thumbnail_app,
) -> None:
    factory, tmp_path = thumbnail_app
    with factory() as db:
        task = Task(name="提交前崩溃", status="completed")
        db.add(task)
        db.flush()
        record = VideoAnnotationRecord(
            task_id=task.id,
            file_path="video.mp4",
            file_name="video.mp4",
            status="completed",
        )
        db.add(record)
        db.flush()
        asset_dir = tmp_path / "thumbnails" / str(record.id)
        asset_dir.mkdir(parents=True)
        asset = asset_dir / "55555555555555555555555555555555.jpg"
        asset.write_bytes(b"thumbnail")
        record.keyframes = [
            {
                "frame_idx": 5,
                "timestamp_sec": 0.5,
                "thumbnail_url": f"/api/annotations/video/{record.id}/keyframes/{asset.name}",
            }
        ]
        db.commit()
        record_id = record.id

    staged = stage_asset_deletion([record_id], "annotation_record", record_id)
    assert staged.tombstone is not None and staged.tombstone.exists()
    assert not asset.exists()

    with TestClient(app) as client:
        response = client.get(f"/api/annotations/video/{record_id}/keyframes/{asset.name}")
        assert response.status_code == 200
        assert response.content == b"thumbnail"

    assert asset.exists()
    assert not staged.tombstone.exists()


def test_restart_finalizes_staged_assets_when_database_delete_committed(
    thumbnail_app,
) -> None:
    factory, tmp_path = thumbnail_app
    with factory() as db:
        task = Task(name="提交后崩溃", status="completed")
        db.add(task)
        db.flush()
        record = VideoAnnotationRecord(
            task_id=task.id,
            file_path="video.mp4",
            file_name="video.mp4",
            status="completed",
        )
        db.add(record)
        db.flush()
        asset_dir = tmp_path / "thumbnails" / str(record.id)
        asset_dir.mkdir(parents=True)
        (asset_dir / "66666666666666666666666666666666.jpg").write_bytes(b"thumbnail")
        db.commit()
        record_id = record.id
        staged = stage_asset_deletion([record_id], "annotation_record", record_id)
        db.delete(record)
        db.commit()

    assert staged.tombstone is not None and staged.tombstone.exists()
    with TestClient(app):
        pass

    assert not staged.tombstone.exists()
    assert not (tmp_path / "thumbnails" / str(record_id)).exists()
