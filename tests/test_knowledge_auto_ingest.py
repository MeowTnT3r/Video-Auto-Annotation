"""
P1 工单 03 — 入库管线测试：任务完成触发双粒度批量入库 + FTS5 落盘。

- 接缝 1（知识库服务边界）：注入确定性假嵌入器、假向量存储与假 FTS 存储，
  覆盖双粒度入库（视频级摘要 + 分段逐段嵌入，两路同写成功才置 indexed）、
  FTS5 落盘回指信息、批量入库编排（只吃未入库的已完成记录、失败隔离、
  任务状态不受影响）。
- 接缝 2（真实 sqlite-vec + FTS5 最小集成）：双粒度写入/检索往返与 FTS5
  中文文本落盘召回（trigram 分词器，选型理由见 fts_store 模块注释）。
- 接缝 3（FastAPI TestClient）：任务完成自动触发批量入库（无任何手工操作），
  记录经 /api/search 命中（含分段级命中）；入库链路失败不影响任务状态。
"""
import os
import sqlite3
import sys
import time
from contextlib import closing
from typing import Any, Dict, List

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import web.backend.database as db_module
import web.backend.services.task_manager as tm_module
from tests.test_knowledge_ingest_search import (
    FakeEmbedder,
    FakeFTSStore,
    FakeVectorStore,
)
from web.backend.models import Task, VideoAnnotationRecord
from web.backend.services.knowledge.fts_store import (
    FTS_TABLE,
    FtsRecord,
    SqliteFTSStore,
)
from web.backend.services.knowledge.service import (
    INGEST_FAILED,
    INGEST_INDEXED,
    INGEST_SKIPPED,
    KnowledgeService,
    build_segment_texts,
)
from web.backend.services.knowledge.query import KnowledgeQuery
from web.backend.services.knowledge.vector_store import (
    GRANULARITY_SEGMENT,
    GRANULARITY_VIDEO,
    SqliteVecVectorStore,
)


@pytest.fixture
def memory_db():
    """内存业务库 session 工厂（含 tasks/video_annotations 表）。"""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    import web.backend.models  # noqa: F401  确保模型注册到 Base
    from web.backend.database import Base

    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    yield factory
    engine.dispose()


_TWO_SEGMENTS = [
    {"start_seconds": 0.0, "end_seconds": 5.0, "description": "车辆驶入画面"},
    {"start_seconds": 5.0, "end_seconds": 9.0, "description": "行人经过大门"},
]


def _seed_task(factory, records: List[Dict[str, Any]]) -> int:
    """建一个任务并插入若干标注记录，返回任务 id。"""
    db: Session = factory()
    try:
        task = Task(name="auto-ingest-task", total_videos=len(records))
        db.add(task)
        db.commit()
        db.refresh(task)
        for fields in records:
            defaults = dict(
                file_path="/tmp/v.mp4",
                file_name="v.mp4",
                status="completed",
                description="夜间有车辆经过",
                tags=[],
            )
            defaults.update(fields)
            db.add(VideoAnnotationRecord(task_id=task.id, **defaults))
        db.commit()
        return task.id
    finally:
        db.close()


def _get_record(factory, record_id) -> VideoAnnotationRecord:
    db: Session = factory()
    try:
        record = db.get(VideoAnnotationRecord, record_id)
        db.expunge(record)
        return record
    finally:
        db.close()


def _records_of(factory, task_id) -> List[VideoAnnotationRecord]:
    db: Session = factory()
    try:
        from sqlalchemy import select

        rows = db.execute(
            select(VideoAnnotationRecord).where(
                VideoAnnotationRecord.task_id == task_id
            )
        ).scalars().all()
        for row in rows:
            db.expunge(row)
        return list(rows)
    finally:
        db.close()


@pytest.fixture
def service():
    """接缝 1：假嵌入器 + 假向量存储 + 假 FTS 存储的知识库服务。"""
    return KnowledgeService(FakeEmbedder(), FakeVectorStore(), FakeFTSStore())


def _ingest(factory, service, **fields) -> int:
    task_id = _seed_task(factory, [fields] if fields else [{}])
    record = _records_of(factory, task_id)[0]
    db = factory()
    try:
        live = db.get(VideoAnnotationRecord, record.id)
        assert service.ingest_annotation(db, live).status == INGEST_INDEXED
        return record.id
    finally:
        db.close()


# -- 分段级入库文本 ----------------------------------------------------


class TestSegmentTexts:
    def test_extracts_segment_descriptions_with_original_index(self):
        record = VideoAnnotationRecord(
            task_id=1, file_path="/tmp/v.mp4", file_name="v.mp4",
            description="整体描述", segments=_TWO_SEGMENTS,
        )
        assert build_segment_texts(record) == [(0, "车辆驶入画面"), (1, "行人经过大门")]

    def test_skips_blank_descriptions_and_keeps_original_index(self):
        record = VideoAnnotationRecord(
            task_id=1, file_path="/tmp/v.mp4", file_name="v.mp4",
            segments=[
                {"start_seconds": 0, "end_seconds": 1, "description": ""},
                {"start_seconds": 1, "end_seconds": 2, "description": "   "},
                {"start_seconds": 2, "end_seconds": 3, "description": "有人经过"},
            ],
        )
        assert build_segment_texts(record) == [(2, "有人经过")]

    @pytest.mark.parametrize("segments", [None, [], "not-a-list", [None, 42]])
    def test_empty_or_malformed_segments_yields_no_texts(self, segments):
        record = VideoAnnotationRecord(
            task_id=1, file_path="/tmp/v.mp4", file_name="v.mp4",
            segments=segments,
        )
        assert build_segment_texts(record) == []


# -- 接缝 1：双粒度入库 + FTS5 落盘 ------------------------------------


class TestDualGranularityIngest:
    def test_ingest_writes_video_and_segment_vectors(self, memory_db, service):
        record_id = _ingest(memory_db, service, segments=_TWO_SEGMENTS)
        stored = service._vector_store.records
        assert len(stored) == 3  # 视频级 1 + 分段级 2
        video = [r for r in stored if r.granularity == GRANULARITY_VIDEO]
        assert len(video) == 1 and video[0].segment_index is None
        segments = sorted(
            (r for r in stored if r.granularity == GRANULARITY_SEGMENT),
            key=lambda r: r.segment_index,
        )
        assert [r.segment_index for r in segments] == [0, 1]
        # 分段描述逐段独立嵌入
        assert segments[0].vector == [1.0, 0.0, 0.0]  # 车辆驶入画面
        assert segments[1].vector == [0.0, 1.0, 0.0]  # 行人经过大门

    def test_ingest_writes_fts_rows_with_back_references(self, memory_db, service):
        record_id = _ingest(memory_db, service, segments=_TWO_SEGMENTS)
        rows = service._fts_store.records
        assert len(rows) == 3
        assert all(r.annotation_id == record_id for r in rows)
        video_rows = [r for r in rows if r.granularity == GRANULARITY_VIDEO]
        assert video_rows[0].segment_index is None
        assert "夜间有车辆经过" in video_rows[0].text
        segment_rows = sorted(
            (r for r in rows if r.granularity == GRANULARITY_SEGMENT),
            key=lambda r: r.segment_index,
        )
        assert [r.segment_index for r in segment_rows] == [0, 1]
        assert segment_rows[0].text == "车辆驶入画面"

    def test_record_without_segments_ingests_video_level_only(self, memory_db, service):
        record_id = _ingest(memory_db, service, segments=[])
        assert len(service._vector_store.records) == 1
        assert len(service._fts_store.records) == 1
        assert _get_record(memory_db, record_id).indexed is True

    def test_fts_write_failure_keeps_record_unindexed(self, memory_db, service):
        task_id = _seed_task(memory_db, [{"segments": _TWO_SEGMENTS}])
        record = _records_of(memory_db, task_id)[0]
        service._fts_store.fail_add = True
        db = memory_db()
        try:
            live = db.get(VideoAnnotationRecord, record.id)
            outcome = service.ingest_annotation(db, live)
            assert outcome.status == INGEST_FAILED
        finally:
            db.close()
        assert _get_record(memory_db, record.id).indexed is False

    def test_embed_count_mismatch_fails_without_indexed(self, memory_db, service):
        """嵌入结果数量与入库文本不一致时不得静默截断：失败且保持未入库。"""
        task_id = _seed_task(memory_db, [{"segments": _TWO_SEGMENTS}])
        record = _records_of(memory_db, task_id)[0]
        service._embedder.embed = lambda texts: [[1.0, 0.0, 0.0]]  # 数量不足
        db = memory_db()
        try:
            live = db.get(VideoAnnotationRecord, record.id)
            outcome = service.ingest_annotation(db, live)
            assert outcome.status == INGEST_FAILED
        finally:
            db.close()
        assert _get_record(memory_db, record.id).indexed is False
        assert service._vector_store.records == []

    def test_reingest_replaces_vectors_and_fts_rows(self, memory_db, service):
        record_id = _ingest(memory_db, service, segments=_TWO_SEGMENTS)
        db = memory_db()
        try:
            live = db.get(VideoAnnotationRecord, record_id)
            live.segments = [
                {"start_seconds": 0.0, "end_seconds": 3.0, "description": "画面静止"}
            ]
            db.commit()
            assert service.ingest_annotation(db, live).status == INGEST_INDEXED
        finally:
            db.close()
        assert record_id in service._vector_store.delete_calls
        assert record_id in service._fts_store.delete_calls
        assert len(service._vector_store.records) == 2  # 视频级 + 新单段
        assert len(service._fts_store.records) == 2


# -- 接缝 1：任务级批量入库编排 -----------------------------------------


class TestTaskIngest:
    def test_ingest_task_indexes_only_unindexed_completed_records(self, memory_db, service):
        task_id = _seed_task(memory_db, [
            {"file_name": "a.mp4", "description": "车辆经过", "segments": _TWO_SEGMENTS},
            {"file_name": "b.mp4", "status": "failed", "description": "不会入库"},
            {"file_name": "c.mp4", "indexed": True, "description": "已入库记录"},
        ])
        db = memory_db()
        try:
            outcomes = service.ingest_task(db, task_id)
        finally:
            db.close()
        records = {r.file_name: r for r in _records_of(memory_db, task_id)}
        assert len(outcomes) == 1  # 只吃未入库的已完成记录
        assert outcomes[0].status == INGEST_INDEXED
        assert records["a.mp4"].indexed is True
        assert records["b.mp4"].indexed is False
        assert records["c.mp4"].indexed is True
        # 已入库记录未被再次嵌入
        assert "已入库记录" not in " ".join(service._embedder.seen_texts)

    def test_ingest_task_skips_abnormal_and_keeps_going_on_failure(self, memory_db, service):
        task_id = _seed_task(memory_db, [
            {"file_name": "abnormal.mp4", "is_abnormal": True,
             "abnormality_reason": "视频时长过短"},
            {"file_name": "ok.mp4", "description": "人员进出", "tags": []},
        ])
        db = memory_db()
        try:
            outcomes = service.ingest_task(db, task_id)
        finally:
            db.close()
        by_id = {o.annotation_id: o for o in outcomes}
        records = {r.file_name: r for r in _records_of(memory_db, task_id)}
        assert by_id[records["abnormal.mp4"].id].status == INGEST_SKIPPED
        assert by_id[records["ok.mp4"].id].status == INGEST_INDEXED
        assert records["abnormal.mp4"].indexed is False
        assert records["ok.mp4"].indexed is True

    def test_ingest_task_failure_does_not_touch_task_status(self, memory_db, service):
        task_id = _seed_task(memory_db, [{}])
        service._embedder.fail = True
        db = memory_db()
        try:
            outcomes = service.ingest_task(db, task_id)  # 不向调用方抛出
            task_status = db.get(Task, task_id).status
        finally:
            db.close()
        assert [o.status for o in outcomes] == [INGEST_FAILED]
        assert task_status == "pending"  # 任务状态不受入库影响
        for record in _records_of(memory_db, task_id):
            assert record.indexed is False

    def test_ingest_task_unknown_task_returns_empty(self, memory_db, service):
        db = memory_db()
        try:
            assert service.ingest_task(db, 999) == []
        finally:
            db.close()


# -- 接缝 2：真实 sqlite-vec + FTS5 最小集成 ----------------------------


@pytest.fixture
def real_service(tmp_path):
    """真实向量存储 + 真实 FTS5 同库共存（业务库旁路索引形态）。"""
    db_path = tmp_path / "auto_ingest.db"
    vector_store = SqliteVecVectorStore(db_path, dimension=3)
    fts_store = SqliteFTSStore(db_path)
    return KnowledgeService(FakeEmbedder(), vector_store, fts_store), db_path


class TestRealFtsAndVectorIntegration:
    def test_fts_store_persists_chinese_texts_and_matches_substring(self, tmp_path):
        store = SqliteFTSStore(tmp_path / "fts.db")
        store.add([
            FtsRecord(1, GRANULARITY_VIDEO, None, "夜间监控画面，有车辆经过大门"),
            FtsRecord(1, GRANULARITY_SEGMENT, 0, "车辆驶入画面"),
        ])
        with closing(sqlite3.connect(tmp_path / "fts.db")) as conn:
            hits = conn.execute(
                f"SELECT annotation_id, granularity FROM {FTS_TABLE} "
                "WHERE fts_annotation_texts MATCH '有车辆'",
            ).fetchall()
        assert (1, GRANULARITY_VIDEO) in hits
        assert (1, GRANULARITY_SEGMENT) not in hits  # 分段文本不含该子串

    def test_fts_delete_annotation_removes_all_rows(self, tmp_path):
        store = SqliteFTSStore(tmp_path / "fts.db")
        store.add([
            FtsRecord(7, GRANULARITY_VIDEO, None, "文本甲"),
            FtsRecord(7, GRANULARITY_SEGMENT, 0, "文本乙"),
            FtsRecord(8, GRANULARITY_VIDEO, None, "文本丙"),
        ])
        assert store.delete_annotation(7) == 2
        with closing(sqlite3.connect(tmp_path / "fts.db")) as conn:
            left = conn.execute(
                f"SELECT annotation_id FROM {FTS_TABLE}"
            ).fetchall()
        assert left == [(8,)]

    def test_fts_clear_drops_all_rows(self, tmp_path):
        store = SqliteFTSStore(tmp_path / "fts.db")
        store.add([FtsRecord(1, GRANULARITY_VIDEO, None, "任意文本")])
        store.clear()
        with closing(sqlite3.connect(tmp_path / "fts.db")) as conn:
            count = conn.execute(f"SELECT COUNT(*) FROM {FTS_TABLE}").fetchone()[0]
        assert count == 0

    def test_dual_granularity_ingest_then_search_hits_segment(self, memory_db, real_service):
        service, _ = real_service
        task_id = _seed_task(memory_db, [
            {"description": "夜间监控画面", "tags": [], "file_name": "night.mp4",
             "segments": _TWO_SEGMENTS},
        ])
        record = _records_of(memory_db, task_id)[0]
        db = memory_db()
        try:
            live = db.get(VideoAnnotationRecord, record.id)
            outcome = service.ingest_annotation(db, live)
            assert outcome.status == INGEST_INDEXED
            results = service.search(db, KnowledgeQuery.create(query="车辆", limit=5))
        finally:
            db.close()
        # 分段级命中与视频级命中同列表返回，分段级携带分段序号
        granularities = {r.granularity for r in results}
        assert GRANULARITY_VIDEO in granularities
        assert GRANULARITY_SEGMENT in granularities
        segment_hits = [r for r in results if r.granularity == GRANULARITY_SEGMENT]
        assert segment_hits[0].segment_index == 0
        assert all(r.annotation_id == record.id for r in results)

    def test_reingest_keeps_fts_consistent_in_real_store(self, memory_db, real_service):
        service, db_path = real_service
        task_id = _seed_task(memory_db, [{"segments": _TWO_SEGMENTS}])
        record = _records_of(memory_db, task_id)[0]
        db = memory_db()
        try:
            live = db.get(VideoAnnotationRecord, record.id)
            service.ingest_annotation(db, live)
            service.ingest_annotation(db, live)
        finally:
            db.close()
        with closing(sqlite3.connect(db_path)) as conn:
            count = conn.execute(
                f"SELECT COUNT(*) FROM {FTS_TABLE} WHERE annotation_id = ?",
                (record.id,),
            ).fetchone()[0]
        assert count == 3  # 视频级 1 + 分段级 2，重入库不重复落盘


# -- 接缝 3：FastAPI TestClient（任务完成自动触发入库） ------------------


@pytest.fixture
def file_db(monkeypatch, tmp_path):
    """把后端数据库切换到临时文件库，返回 session 工厂。"""
    db_path = tmp_path / "test_auto_ingest.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", factory)
    db_module.init_db()
    yield factory
    engine.dispose()


def _fake_process(record_id, file_path, runner, active_tags, progress_callback=None):
    """替身视频处理：跳过真实抽帧与 AI 分析，返回含分段的确定性结果。"""
    return {
        "description": "夜间监控画面，有车辆经过",
        "tags": [],
        "duration_seconds": 9.0,
        "is_abnormal": False,
        "abnormality_reason": None,
        "confidence_scores": None,
        "segments": _TWO_SEGMENTS,
        "provider_name": None,
    }


def _wait_task_thread_done(client, task_id, timeout=30.0):
    """等任务状态落定且执行线程退出（入库在状态落定后、线程退出前执行）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = client.get(f"/api/tasks/{task_id}").json()["status"]
        if status in {"completed", "partial", "failed", "cancelled"} \
                and not tm_module.TaskManager.is_task_running(task_id):
            return status
        time.sleep(0.05)
    raise AssertionError(f"Task {task_id} 未在 {timeout}s 内落定")


@pytest.fixture
def auto_ingest_client(file_db, monkeypatch, tmp_path):
    """TestClient + 假知识库服务 + 任务管线替身（AI 分析/Provider 不触网）。"""
    from fastapi.testclient import TestClient

    from web.backend.app import app
    from web.backend.database import get_db
    from web.backend.routes.knowledge import get_knowledge_service
    from src.video_agent.core.config import settings

    service = KnowledgeService(FakeEmbedder(), FakeVectorStore(), FakeFTSStore())

    def override_get_db():
        db = file_db()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_knowledge_service] = lambda: service
    # 任务线程经导入时绑定的 SessionLocal 取会话，需同步切到临时库
    monkeypatch.setattr(tm_module, "SessionLocal", file_db)
    monkeypatch.setattr(settings, "allowed_video_input_roots", [str(tmp_path)])
    # 任务完成触发入库走真实调用点：build_knowledge_service 替换为假服务
    monkeypatch.setattr(tm_module, "create_fallback_runner",
                        lambda db, on_fallback=None: object())
    monkeypatch.setattr(tm_module, "build_knowledge_service", lambda db: service)
    monkeypatch.setattr(tm_module.TaskManager, "_process_single_video",
                        staticmethod(_fake_process))
    try:
        yield TestClient(app), service
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_knowledge_service, None)


class TestTaskCompletionAutoIngest:
    def test_task_completion_auto_ingests_without_manual_action(
        self, file_db, auto_ingest_client, tmp_path
    ):
        client, service = auto_ingest_client
        video_path = tmp_path / "sample.mp4"
        video_path.write_bytes(b"fake")

        created = client.post("/api/tasks", json={
            "name": "自动入库任务", "video_paths": [str(video_path)], "max_workers": 1,
        })
        assert created.status_code == 201
        task_id = created.json()["id"]
        assert client.post(f"/api/tasks/{task_id}/start").status_code == 200

        status = _wait_task_thread_done(client, task_id)
        assert status == "completed"

        # 不经任何手工入库：记录已置 indexed
        annotations = client.get(f"/api/annotations/task/{task_id}").json()
        assert annotations[0]["indexed"] is True
        # 双粒度向量 + FTS 行均已落盘
        assert len(service._vector_store.records) == 3
        assert len(service._fts_store.records) == 3

        # 02 的检索接口不经手工操作即可命中（含分段级命中）
        search = client.get("/api/search", params={"q": "车辆"}).json()
        assert search["total"] >= 1
        first = search["results"][0]
        assert first["annotation_id"] == annotations[0]["id"]
        assert first["granularity"] == GRANULARITY_SEGMENT
        assert first["segment_index"] == 0

    def test_ingest_failure_isolated_from_task_status(
        self, file_db, auto_ingest_client, tmp_path, monkeypatch
    ):
        client, service = auto_ingest_client
        monkeypatch.setattr(
            tm_module, "build_knowledge_service",
            lambda db: (_ for _ in ()).throw(RuntimeError("知识库不可用")),
        )
        video_path = tmp_path / "sample.mp4"
        video_path.write_bytes(b"fake")

        task_id = client.post("/api/tasks", json={
            "name": "入库失败隔离", "video_paths": [str(video_path)], "max_workers": 1,
        }).json()["id"]
        assert client.post(f"/api/tasks/{task_id}/start").status_code == 200

        # 入库整体失败：任务状态不受影响，记录保持未入库
        status = _wait_task_thread_done(client, task_id)
        assert status == "completed"
        annotations = client.get(f"/api/annotations/task/{task_id}").json()
        assert annotations[0]["indexed"] is False
        assert service._vector_store.records == []

    def test_abnormal_record_not_ingested_after_task_completion(
        self, file_db, auto_ingest_client, tmp_path, monkeypatch
    ):
        client, service = auto_ingest_client

        def fake_abnormal(record_id, file_path, runner, active_tags, progress_callback=None):
            result = _fake_process(record_id, file_path, runner, active_tags)
            result["is_abnormal"] = True
            result["abnormality_reason"] = "视频时长过短"
            return result

        monkeypatch.setattr(tm_module.TaskManager, "_process_single_video",
                            staticmethod(fake_abnormal))
        video_path = tmp_path / "sample.mp4"
        video_path.write_bytes(b"fake")

        task_id = client.post("/api/tasks", json={
            "name": "异常记录跳过", "video_paths": [str(video_path)], "max_workers": 1,
        }).json()["id"]
        assert client.post(f"/api/tasks/{task_id}/start").status_code == 200

        status = _wait_task_thread_done(client, task_id)
        assert status == "completed"
        annotations = client.get(f"/api/annotations/task/{task_id}").json()
        assert annotations[0]["indexed"] is False
        assert service._vector_store.records == []


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
