"""
工单 04 — Web 侧测试：标注记录持久化分段列表（JSON 列，ADR-0001 不拆独立表）、
存量旧库无 segments 列的迁移与兼容读取、标注接口/导出返回分段。
"""
import os
import sys

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import web.backend.database as db_module
from web.backend.models import Task, VideoAnnotationRecord
from web.backend.schemas import VideoAnnotationResponse


@pytest.fixture
def file_db(monkeypatch, tmp_path):
    """把后端数据库切换到临时文件库，返回 (engine, session_factory)。"""
    db_path = tmp_path / "test_segments.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", factory)
    yield engine, factory
    engine.dispose()


def _seed_completed_record(session_factory) -> int:
    db = session_factory()
    task = Task(name="seg-task", total_videos=1)
    db.add(task)
    db.commit()
    db.refresh(task)
    record = VideoAnnotationRecord(
        task_id=task.id,
        file_path="/tmp/video.mp4",
        file_name="video.mp4",
        status="completed",
        description="a person walks",
        tags=["daily_activity"],
        segments=[
            {"start_seconds": 0.0, "end_seconds": 5.0, "description": "empty hall"},
            {"start_seconds": 5.0, "end_seconds": 10.0, "description": "person enters"},
        ],
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    record_id = record.id
    task_id = task.id
    db.close()
    return task_id


class TestSegmentsColumn:
    def test_record_persists_segments(self, file_db):
        engine, factory = file_db
        db_module.init_db()

        task_id = _seed_completed_record(factory)

        db = factory()
        try:
            record = db.get(VideoAnnotationRecord, 1)
            assert record.segments == [
                {"start_seconds": 0.0, "end_seconds": 5.0, "description": "empty hall"},
                {"start_seconds": 5.0, "end_seconds": 10.0, "description": "person enters"},
            ]
            response = VideoAnnotationResponse.model_validate(record)
            assert len(response.segments) == 2
        finally:
            db.close()

    def test_new_record_defaults_to_empty_segments(self, file_db):
        engine, factory = file_db
        db_module.init_db()

        db = factory()
        try:
            task = Task(name="t", total_videos=1)
            db.add(task)
            db.commit()
            record = VideoAnnotationRecord(
                task_id=task.id,
                file_path="/tmp/v.mp4",
                file_name="v.mp4",
                status="pending",
            )
            db.add(record)
            db.commit()
            db.refresh(record)
            assert (record.segments or []) == []
        finally:
            db.close()


class TestLegacyDatabaseCompatibility:
    """存量旧库（video_annotations 无 segments 列）升级后不迁移数据、读取不崩溃。"""

    def _create_legacy_db(self, engine):
        with engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE tasks (
                    id INTEGER PRIMARY KEY,
                    name VARCHAR(255) NOT NULL,
                    status VARCHAR(50),
                    created_at DATETIME,
                    started_at DATETIME,
                    completed_at DATETIME,
                    total_videos INTEGER DEFAULT 0,
                    processed_videos INTEGER DEFAULT 0,
                    successful_videos INTEGER DEFAULT 0,
                    failed_videos INTEGER DEFAULT 0,
                    current_video VARCHAR(500),
                    max_workers INTEGER DEFAULT 5
                )
            """))
            conn.execute(text("""
                CREATE TABLE video_annotations (
                    id INTEGER PRIMARY KEY,
                    task_id INTEGER NOT NULL,
                    file_path VARCHAR(1000) NOT NULL,
                    file_name VARCHAR(255) NOT NULL,
                    status VARCHAR(50),
                    description TEXT,
                    tags JSON,
                    duration_seconds FLOAT,
                    is_abnormal BOOLEAN DEFAULT 0,
                    abnormality_reason TEXT,
                    confidence_scores JSON,
                    processing_timestamp DATETIME,
                    error_message TEXT,
                    FOREIGN KEY(task_id) REFERENCES tasks (id)
                )
            """))
            conn.execute(text(
                "INSERT INTO tasks (name, status, total_videos) VALUES ('old', 'completed', 1)"
            ))
            conn.execute(text(
                "INSERT INTO video_annotations "
                "(task_id, file_path, file_name, status, description, tags) "
                "VALUES (1, '/tmp/old.mp4', 'old.mp4', 'completed', 'legacy desc', '[]')"
            ))

    def test_legacy_db_migrates_column_and_reads_empty_segments(self, file_db):
        engine, factory = file_db
        self._create_legacy_db(engine)

        # 启动路径：init_db 应补齐 segments 列而非重建/迁移数据
        db_module.init_db()

        db = factory()
        try:
            record = db.get(VideoAnnotationRecord, 1)
            assert record is not None
            assert record.description == "legacy desc"
            # 旧记录按空分段处理
            assert (record.segments or []) == []
            response = VideoAnnotationResponse.model_validate(record)
            assert response.segments == []
        finally:
            db.close()

    def test_legacy_db_download_includes_empty_segments(self, file_db, monkeypatch):
        engine, factory = file_db
        self._create_legacy_db(engine)
        db_module.init_db()

        from fastapi.testclient import TestClient
        from web.backend.app import app
        from web.backend.database import get_db

        def override_get_db():
            db = factory()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        try:
            client = TestClient(app)
            response = client.get("/api/annotations/task/1/download")
            assert response.status_code == 200
            payload = response.json()
            assert payload["annotations"][0]["segments"] == []
            assert payload["annotations"][0]["description"] == "legacy desc"
        finally:
            app.dependency_overrides.pop(get_db, None)


class TestAnnotationEndpointsExposeSegments:
    def test_task_annotations_response_includes_segments(self, file_db):
        engine, factory = file_db
        db_module.init_db()
        task_id = _seed_completed_record(factory)

        from fastapi.testclient import TestClient
        from web.backend.app import app
        from web.backend.database import get_db

        def override_get_db():
            db = factory()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        try:
            client = TestClient(app)
            response = client.get(f"/api/annotations/task/{task_id}")
            assert response.status_code == 200
            data = response.json()
            assert len(data) == 1
            assert data[0]["segments"][0]["description"] == "empty hall"

            download = client.get(f"/api/annotations/task/{task_id}/download")
            assert download.status_code == 200
            payload = download.json()
            assert len(payload["annotations"][0]["segments"]) == 2
        finally:
            app.dependency_overrides.pop(get_db, None)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
