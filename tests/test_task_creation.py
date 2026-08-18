"""
工单 07 — 回归修复测试：create_task 创建记录后 total_videos 必须与实际记录数一致。

缺陷：SessionLocal 为 autoflush=False，create_task 在 db.add(record) 之后
直接用 SELECT 计数，未 flush 的挂起记录不可见，导致 total_videos 恒为 0，
前端进度恒为 0。属首版导入即存在的缺陷，在工单 07 Web 冒烟中暴露。
"""
import os
import sys

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import web.backend.database as db_module
from src.video_agent.core.config import settings
from web.backend.services import task_manager as task_manager_module
from web.backend.services.task_manager import TaskManager
from web.backend.services.video_input import VideoInputError
from web.backend.services.video_input import (
    StagedUpload,
    create_upload_staging_area,
    release_upload_staging_area,
)
from web.backend.models import Task


class TestCreateTaskTotalVideos:
    @pytest.mark.parametrize("max_workers", [0, -1, 21, 10**100, True])
    def test_invalid_max_workers_is_rejected_before_persistence(
        self, db_session, max_workers
    ):
        with pytest.raises(ValueError, match="max_workers"):
            TaskManager.create_task(
                db_session,
                name="invalid-workers",
                max_workers=max_workers,
            )

        assert db_session.query(Task).count() == 0

    @pytest.mark.parametrize("max_workers", [0, -1, 21, 10**100, True])
    def test_task_model_rejects_invalid_max_workers(self, db_session, max_workers):
        with pytest.raises(ValueError, match="max_workers"):
            db_session.add(
                Task(
                    name="invalid-model-workers",
                    status="pending",
                    max_workers=max_workers,
                )
            )

        assert db_session.query(Task).count() == 0

    def test_database_constraint_rejects_invalid_max_workers(self, db_session):
        task = Task(name="valid-sql-workers", status="pending", max_workers=5)
        db_session.add(task)
        db_session.commit()
        db_session.refresh(task)

        with pytest.raises(IntegrityError):
            db_session.execute(
                text("UPDATE tasks SET max_workers = 0 WHERE id = :task_id"),
                {"task_id": task.id},
            )
            db_session.commit()

        db_session.rollback()
        db_session.refresh(task)
        assert task.max_workers == 5

    def test_legacy_database_repairs_and_enforces_max_workers(self, file_db):
        engine, _factory = file_db
        with engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE tasks ("
                    "id INTEGER PRIMARY KEY, "
                    "name VARCHAR(255) NOT NULL, "
                    "max_workers INTEGER"
                    ")"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO tasks (id, name, max_workers) "
                    "VALUES (1, 'legacy-invalid-workers', 0)"
                )
            )

        db_module.init_db()

        with engine.begin() as connection:
            repaired = connection.execute(
                text("SELECT max_workers FROM tasks WHERE id = 1")
            ).scalar_one()
        assert repaired == 5

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text("UPDATE tasks SET max_workers = 21 WHERE id = 1")
                )

    def test_upload_files_counted_in_total_videos(self, file_db, monkeypatch, tmp_path):
        engine, factory = file_db
        db_module.init_db()

        upload_root = tmp_path / "uploads"
        monkeypatch.setattr(task_manager_module, "UPLOAD_DIR", str(upload_root))

        staging_area = create_upload_staging_area()
        source = staging_area.root / "staged"
        source.write_bytes(b"fake video content")

        db = factory()
        try:
            task = TaskManager.create_task(
                db,
                name="smoke-task",
                uploaded_files=[
                    StagedUpload(source, "sample.mp4", staging_area.token)
                ],
            )
            assert task.total_videos == 1
        finally:
            db.close()
            release_upload_staging_area(staging_area)

    def test_video_paths_counted_in_total_videos(
        self, file_db, monkeypatch, tmp_path
    ):
        engine, factory = file_db
        db_module.init_db()

        video = tmp_path / "local.mp4"
        video.write_bytes(b"fake video content")
        monkeypatch.setattr(settings, "allowed_video_input_roots", [str(tmp_path)])

        db = factory()
        try:
            task = TaskManager.create_task(
                db,
                name="path-task",
                video_paths=[str(video)],
            )
            assert task.total_videos == 1
        finally:
            db.close()

    def test_unsupported_extension_rejects_task(
        self, file_db, monkeypatch, tmp_path
    ):
        engine, factory = file_db
        db_module.init_db()

        text_file = tmp_path / "notes.txt"
        text_file.write_text("not a video")
        monkeypatch.setattr(settings, "allowed_video_input_roots", [str(tmp_path)])

        db = factory()
        try:
            with pytest.raises(VideoInputError) as raised:
                TaskManager.create_task(
                    db,
                    name="reject-task",
                    video_paths=[str(text_file)],
                )
            assert raised.value.code == "unsupported_extension"
            assert db.query(Task).count() == 0
        finally:
            db.close()
