"""
工单 07 — 回归修复测试：create_task 创建记录后 total_videos 必须与实际记录数一致。

缺陷：SessionLocal 为 autoflush=False，create_task 在 db.add(record) 之后
直接用 SELECT 计数，未 flush 的挂起记录不可见，导致 total_videos 恒为 0，
前端进度恒为 0。属首版导入即存在的缺陷，在工单 07 Web 冒烟中暴露。
"""
import os
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import web.backend.database as db_module
from web.backend.services import task_manager as task_manager_module
from web.backend.services.task_manager import TaskManager


@pytest.fixture
def file_db(monkeypatch, tmp_path):
    """把后端数据库切换到临时文件库，返回 (engine, session_factory)。"""
    db_path = tmp_path / "test_task_creation.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", factory)
    yield engine, factory
    engine.dispose()


class TestCreateTaskTotalVideos:
    def test_upload_files_counted_in_total_videos(self, file_db, monkeypatch, tmp_path):
        engine, factory = file_db
        db_module.init_db()

        upload_root = tmp_path / "uploads"
        monkeypatch.setattr(task_manager_module, "UPLOAD_DIR", str(upload_root))

        source = tmp_path / "sample.mp4"
        source.write_bytes(b"fake video content")

        db = factory()
        try:
            task = TaskManager.create_task(
                db,
                name="smoke-task",
                uploaded_files=[{"temp_path": str(source), "filename": "sample.mp4"}],
            )
            assert task.total_videos == 1
        finally:
            db.close()

    def test_video_paths_counted_in_total_videos(self, file_db, tmp_path):
        engine, factory = file_db
        db_module.init_db()

        video = tmp_path / "local.mp4"
        video.write_bytes(b"fake video content")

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

    def test_unsupported_extension_not_counted(self, file_db, tmp_path):
        engine, factory = file_db
        db_module.init_db()

        text_file = tmp_path / "notes.txt"
        text_file.write_text("not a video")

        db = factory()
        try:
            task = TaskManager.create_task(
                db,
                name="skip-task",
                video_paths=[str(text_file)],
            )
            assert task.total_videos == 0
        finally:
            db.close()
