"""
P1 工单 05 — 重新入库与失效测试：编辑失效、单条重入库、全量重建。

- 接缝 1（知识库服务边界）：注入确定性假嵌入器、假向量存储与假 FTS 存储，
  覆盖编辑失效（清除 indexed 标记并移除既有索引条目）、失效后经同一入库
  入口重新入库、批量重新入库（先清索引、全部置未入库、逐条重建，中断后
  再次调用可续建而非重复）。
- 接缝 2（真实 sqlite-vec + FTS5 最小集成）：失效后真实索引条目清空、
  嵌入模型维度切换后向量表按重建标志清空重建（不出现新旧向量混存）。
- 接缝 3（FastAPI TestClient）：最小标注编辑端点（更新描述/标签/分段后
  indexed 失效且旧内容不可检索）、单条重新入库端点复用、批量重新入库
  端点契约与续建行为。
"""
import os
import sqlite3
import sys
from contextlib import closing, contextmanager
from typing import List

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import web.backend.database as db_module
from tests.test_knowledge_ingest_search import (
    FakeEmbedder,
    FakeFTSStore,
    FakeVectorStore,
    _seed_record,
)
from web.backend.models import Task, VideoAnnotationRecord
from web.backend.services.knowledge.embedder import EmbedderError
from web.backend.services.knowledge.fts_store import SqliteFTSStore
from web.backend.services.knowledge.service import (
    INGEST_FAILED,
    INGEST_INDEXED,
    INGEST_SKIPPED,
    KnowledgeService,
    ReingestSummary,
)
from web.backend.services.knowledge.query import KnowledgeQuery
from web.backend.services.knowledge.vector_store import (
    GRANULARITY_VIDEO,
    SqliteVecVectorStore,
    VectorRecord,
    VectorStoreError,
)


class FakeEmbedder4D(FakeEmbedder):
    """四维独热假嵌入器：模拟升级后不同维度的嵌入模型。"""

    KEYWORDS = ("车", "人", "夜", "门")

    def dimension(self) -> int:
        return 4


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


@contextmanager
def _vec_connect(db_path):
    """打开加载了 sqlite-vec 扩展的连接（vec0 虚拟表需扩展在场才可访问）。"""
    import sqlite_vec

    conn = sqlite3.connect(db_path)
    try:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        yield conn
    finally:
        conn.close()


def _seed_task(factory, records: List[dict]) -> int:
    """建一个任务并插入若干标注记录，返回任务 id。"""
    db: Session = factory()
    try:
        task = Task(name="reingest-task", total_videos=len(records))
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
    """播种一条记录并入库成功，返回记录 id。"""
    task_id = _seed_task(factory, [fields] if fields else [{}])
    record = _records_of(factory, task_id)[0]
    db = factory()
    try:
        live = db.get(VideoAnnotationRecord, record.id)
        assert service.ingest_annotation(db, live).status == INGEST_INDEXED
        return record.id
    finally:
        db.close()


# -- 接缝 1：编辑失效 ---------------------------------------------------


class TestInvalidation:
    def test_invalidate_removes_index_entries_and_clears_indexed(self, memory_db, service):
        record_id = _ingest(memory_db, service, segments=_TWO_SEGMENTS)
        db = memory_db()
        try:
            live = db.get(VideoAnnotationRecord, record_id)
            service.invalidate_annotation(db, live)
            results = service.search(db, KnowledgeQuery.create(query="车辆", limit=5))
        finally:
            db.close()
        assert _get_record(memory_db, record_id).indexed is False
        assert service._vector_store.records == []
        assert service._fts_store.records == []
        assert results == []  # 知识库不再检索到失效记录的内容

    def test_invalidate_on_never_ingested_record_is_safe(self, memory_db, service):
        task_id = _seed_task(memory_db, [{}])
        record = _records_of(memory_db, task_id)[0]
        db = memory_db()
        try:
            live = db.get(VideoAnnotationRecord, record.id)
            service.invalidate_annotation(db, live)  # 无索引条目也不报错
        finally:
            db.close()
        assert _get_record(memory_db, record.id).indexed is False

    def test_invalidate_delete_failure_keeps_indexed_and_raises(self, memory_db, service):
        """索引清除失败时向调用方抛出且 indexed 不变，保持可重试。"""
        record_id = _ingest(memory_db, service, segments=_TWO_SEGMENTS)

        def fail_delete(annotation_id):
            raise VectorStoreError("向量删除失败")

        service._vector_store.delete_annotation = fail_delete
        db = memory_db()
        try:
            live = db.get(VideoAnnotationRecord, record_id)
            with pytest.raises(VectorStoreError):
                service.invalidate_annotation(db, live)
        finally:
            db.close()
        assert _get_record(memory_db, record_id).indexed is True
        assert len(service._vector_store.records) == 3  # 旧索引原样保留

    def test_reingest_after_invalidation_via_same_entry(self, memory_db, service):
        """失效后经工单 02 的同一入库入口重新入库并置回 indexed。"""
        record_id = _ingest(memory_db, service, segments=_TWO_SEGMENTS)
        db = memory_db()
        try:
            live = db.get(VideoAnnotationRecord, record_id)
            service.invalidate_annotation(db, live)
            outcome = service.ingest_annotation(db, live)
            assert outcome.status == INGEST_INDEXED
            results = service.search(db, KnowledgeQuery.create(query="车辆", limit=5))
        finally:
            db.close()
        assert _get_record(memory_db, record_id).indexed is True
        assert len(service._vector_store.records) == 3
        assert len(service._fts_store.records) == 3
        assert results != []

    def test_reingest_after_failed_ingest_via_same_entry(self, memory_db, service):
        """入库失败的记录修复问题后经同一入口重新入库。"""
        task_id = _seed_task(memory_db, [{}])
        record = _records_of(memory_db, task_id)[0]
        service._embedder.fail = True
        db = memory_db()
        try:
            live = db.get(VideoAnnotationRecord, record.id)
            assert service.ingest_annotation(db, live).status == INGEST_FAILED
            assert live.indexed is False
            service._embedder.fail = False
            outcome = service.ingest_annotation(db, live)
            assert outcome.status == INGEST_INDEXED
        finally:
            db.close()
        assert _get_record(memory_db, record.id).indexed is True


# -- 接缝 1：批量重新入库（全量重建） ------------------------------------


class TestReingestAll:
    def test_reingest_all_clears_and_rebuilds_completed_records(self, memory_db, service):
        task_id = _seed_task(memory_db, [
            {"file_name": "a.mp4", "description": "车辆经过", "segments": _TWO_SEGMENTS},
            {"file_name": "b.mp4", "description": "夜间行人通过", "indexed": True},
            {"file_name": "c.mp4", "status": "failed", "description": "不会重建"},
            {"file_name": "d.mp4", "is_abnormal": True, "abnormality_reason": "时长过短"},
        ])
        db = memory_db()
        try:
            summary = service.reingest_all(db)
        finally:
            db.close()
        # 只重建已完成记录：a/b 入库，d 按异常跳过，c 不参与
        assert summary == ReingestSummary(total=3, indexed=2, skipped=1, failed=0)
        records = {r.file_name: r for r in _records_of(memory_db, task_id)}
        assert records["a.mp4"].indexed is True
        assert records["b.mp4"].indexed is True
        assert records["c.mp4"].indexed is False
        assert records["d.mp4"].indexed is False
        # 先清索引再重建：a 三向量 + b 一向量，无旧索引残留
        assert len(service._vector_store.records) == 4
        assert len(service._fts_store.records) == 4

    def test_reingest_all_rebuilds_previously_indexed_records(self, memory_db, service):
        """已入库记录同样置未入库后重建（嵌入模型切换后内容需全量重嵌）。"""
        record_id = _ingest(memory_db, service, description="车辆经过")
        db = memory_db()
        try:
            summary = service.reingest_all(db)
            seen_after_clear = service._embedder.seen_texts
        finally:
            db.close()
        assert summary.indexed == 1
        assert _get_record(memory_db, record_id).indexed is True
        assert "车辆经过" in seen_after_clear  # 重建时重新嵌入

    def test_reingest_all_preserves_manually_ingested_incomplete_records(
        self, memory_db, service
    ):
        """非完成态但曾被手工入库的记录：索引被清空后仍参与重建，
        不静默丢失可检索性。"""
        task_id = _seed_task(memory_db, [
            {"file_name": "retry.mp4", "status": "failed", "description": "重试后手工入库"},
        ])
        record = _records_of(memory_db, task_id)[0]
        db = memory_db()
        try:
            live = db.get(VideoAnnotationRecord, record.id)
            assert service.ingest_annotation(db, live).status == INGEST_INDEXED
            summary = service.reingest_all(db)
        finally:
            db.close()
        assert summary.indexed == 1  # 已入库记录仍在重建范围内
        assert _get_record(memory_db, record.id).indexed is True

    def test_reingest_all_rerun_after_interruption_resumes(self, memory_db, service):
        """中断后再次调用可续建而非重复：结果收敛且无重复向量。"""
        _seed_task(memory_db, [
            {"file_name": "a.mp4", "description": "车辆经过"},
            {"file_name": "b.mp4", "description": "人员走动"},
        ])
        original_embed = service._embedder.embed
        calls = {"n": 0}

        def interrupted(texts):
            calls["n"] += 1
            if calls["n"] >= 2:  # 第二条记录嵌入时中断
                raise EmbedderError("嵌入器不可用")
            return original_embed(texts)

        db = memory_db()
        try:
            service._embedder.embed = interrupted
            first = service.reingest_all(db)
            assert first.indexed == 1 and first.failed == 1
            service._embedder.embed = original_embed
            second = service.reingest_all(db)
        finally:
            db.close()
        assert second == ReingestSummary(total=2, indexed=2, skipped=0, failed=0)
        # 无重复写入：每条无分段记录仅一条视频级向量
        assert len(service._vector_store.records) == 2
        assert len(service._fts_store.records) == 2

    def test_reingest_all_on_empty_library(self, memory_db, service):
        db = memory_db()
        try:
            summary = service.reingest_all(db)
        finally:
            db.close()
        assert summary == ReingestSummary(total=0, indexed=0, skipped=0, failed=0)


# -- 接缝 2：真实 sqlite-vec + FTS5 最小集成 ----------------------------


class TestRealStoreInvalidationAndRebuild:
    @pytest.fixture
    def real_stores(self, tmp_path):
        """真实向量存储 + 真实 FTS5 同库共存，返回 (service, db_path)。"""
        db_path = tmp_path / "reingest.db"
        vector_store = SqliteVecVectorStore(db_path, dimension=3)
        fts_store = SqliteFTSStore(db_path)
        return KnowledgeService(FakeEmbedder(), vector_store, fts_store), db_path

    def test_invalidate_removes_real_index_entries(self, memory_db, real_stores):
        service, db_path = real_stores
        task_id = _seed_task(memory_db, [{"segments": _TWO_SEGMENTS}])
        record = _records_of(memory_db, task_id)[0]
        db = memory_db()
        try:
            live = db.get(VideoAnnotationRecord, record.id)
            assert service.ingest_annotation(db, live).status == INGEST_INDEXED
            service.invalidate_annotation(db, live)
            results = service.search(db, KnowledgeQuery.create(query="车辆", limit=5))
        finally:
            db.close()
        assert results == []
        with _vec_connect(db_path) as conn:
            vectors = conn.execute(
                "SELECT COUNT(*) FROM vec_annotation_vectors"
            ).fetchone()[0]
        with closing(sqlite3.connect(db_path)) as conn:
            fts_rows = conn.execute(
                "SELECT COUNT(*) FROM fts_annotation_texts WHERE annotation_id = ?",
                (record.id,),
            ).fetchone()[0]
        assert vectors == 0 and fts_rows == 0

    def test_dimension_mismatch_still_raises_without_reset_flag(self, tmp_path):
        db_path = tmp_path / "vec.db"
        SqliteVecVectorStore(db_path, dimension=3)
        with pytest.raises(VectorStoreError):
            SqliteVecVectorStore(db_path, dimension=4)

    def test_vec_connection_closes_when_extension_initialization_fails(
        self, monkeypatch, tmp_path
    ):
        import sqlite_vec

        connection = sqlite3.connect(tmp_path / "vec-init-failure.db")
        monkeypatch.setattr(sqlite3, "connect", lambda _db_path: connection)

        def fail_load(_connection):
            raise RuntimeError("load failed")

        monkeypatch.setattr(sqlite_vec, "load", fail_load)

        with pytest.raises(RuntimeError, match="load failed"):
            with _vec_connect(tmp_path / "vec-init-failure.db"):
                pass

        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")

    def test_reset_flag_clears_mismatched_table_for_rebuild(self, tmp_path):
        """维度不一致 + 重建标志：清空旧向量表并按新维度重建。"""
        db_path = tmp_path / "vec.db"
        old_store = SqliteVecVectorStore(db_path, dimension=3)
        old_store.add([VectorRecord(1, GRANULARITY_VIDEO, None, [1.0, 0.0, 0.0])])
        new_store = SqliteVecVectorStore(
            db_path, dimension=4, reset_on_dimension_mismatch=True
        )
        new_store.add([VectorRecord(1, GRANULARITY_VIDEO, None, [1.0, 0.0, 0.0, 0.0])])
        hits = new_store.query([1.0, 0.0, 0.0, 0.0], k=5)
        assert len(hits) == 1 and hits[0].annotation_id == 1

    def test_dimension_switch_reingest_all_leaves_no_mixed_vectors(
        self, memory_db, tmp_path
    ):
        """嵌入模型维度切换（3→4）走批量重新入库：不出现新旧向量混存。"""
        db_path = tmp_path / "switch.db"
        service3 = KnowledgeService(
            FakeEmbedder(), SqliteVecVectorStore(db_path, dimension=3),
            SqliteFTSStore(db_path),
        )
        task_id = _seed_task(memory_db, [{"description": "车辆经过大门"}])
        record = _records_of(memory_db, task_id)[0]
        db = memory_db()
        try:
            live = db.get(VideoAnnotationRecord, record.id)
            assert service3.ingest_annotation(db, live).status == INGEST_INDEXED

            # 切换 Setting 后的新服务：维度 4 + 重建标志
            service4 = KnowledgeService(
                FakeEmbedder4D(),
                SqliteVecVectorStore(
                    db_path, dimension=4, reset_on_dimension_mismatch=True
                ),
                SqliteFTSStore(db_path),
            )
            summary = service4.reingest_all(db)
            assert summary.indexed == 1
            results = service4.search(db, KnowledgeQuery.create(query="车辆", limit=5))
        finally:
            db.close()
        assert results != [] and results[0].annotation_id == record.id
        with _vec_connect(db_path) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM vec_annotation_vectors"
            ).fetchone()[0]
        assert count == 1  # 仅新维度向量，旧向量已随清空移除


# -- 接缝 3：FastAPI TestClient ----------------------------------------


@pytest.fixture
def file_db(monkeypatch, tmp_path):
    """把后端数据库切换到临时文件库，返回 session 工厂。"""
    db_path = tmp_path / "test_reingest.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", factory)
    db_module.init_db()
    yield factory
    engine.dispose()


@pytest.fixture
def web_client(file_db):
    """TestClient + 假知识库服务（入库/重入库端点共用同一服务实例）。"""
    from fastapi.testclient import TestClient

    from web.backend.app import app
    from web.backend.database import get_db
    from web.backend.routes.knowledge import (
        get_knowledge_service,
        get_reingest_service,
    )

    service = KnowledgeService(FakeEmbedder(), FakeVectorStore(), FakeFTSStore())

    def override_get_db():
        db = file_db()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_knowledge_service] = lambda: service
    app.dependency_overrides[get_reingest_service] = lambda: service
    try:
        yield TestClient(app), service
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_knowledge_service, None)
        app.dependency_overrides.pop(get_reingest_service, None)


class TestAnnotationEditEndpoint:
    def test_edit_updates_fields_and_invalidates_index(self, file_db, web_client):
        client, service = web_client
        record_id = _seed_record(file_db, segments=_TWO_SEGMENTS)
        assert client.post(f"/api/knowledge/ingest/{record_id}").status_code == 200
        assert client.get("/api/search", params={"q": "车辆"}).json()["total"] >= 1

        new_segments = [
            {"start_seconds": 0.0, "end_seconds": 3.0, "description": "画面静止"}
        ]
        response = client.patch(
            f"/api/annotations/video/{record_id}",
            json={"description": "静态监控画面", "tags": ["daily_activity"],
                  "segments": new_segments},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["description"] == "静态监控画面"
        assert payload["tags"] == ["daily_activity"]
        assert payload["segments"] == new_segments
        assert payload["indexed"] is False
        # 旧索引内容被清除：旧描述不再可检索
        assert client.get("/api/search", params={"q": "车辆"}).json()["total"] == 0
        assert service._vector_store.records == []
        assert service._fts_store.records == []

    def test_partial_edit_keeps_unspecified_fields(self, file_db, web_client):
        client, _ = web_client
        record_id = _seed_record(file_db, segments=_TWO_SEGMENTS)
        client.post(f"/api/knowledge/ingest/{record_id}")
        response = client.patch(
            f"/api/annotations/video/{record_id}",
            json={"description": "仅改描述"},
        )
        assert response.status_code == 200
        record = _get_record(file_db, record_id)
        assert record.description == "仅改描述"
        assert record.tags == ["vehicle_movement"]  # 未提交字段保持原值
        assert len(record.segments) == 2
        assert record.indexed is False

    def test_edit_then_reingest_makes_record_searchable_again(self, file_db, web_client):
        client, _ = web_client
        record_id = _seed_record(file_db, description="夜间有车辆经过", tags=[])
        client.post(f"/api/knowledge/ingest/{record_id}")
        client.patch(f"/api/annotations/video/{record_id}",
                     json={"description": "白天人员进出"})
        assert client.get("/api/search", params={"q": "车辆"}).json()["total"] == 0

        response = client.post(f"/api/knowledge/ingest/{record_id}")
        assert response.status_code == 200
        assert response.json()["indexed"] is True
        search = client.get("/api/search", params={"q": "人员"})
        assert search.json()["total"] >= 1

    def test_edit_never_ingested_record_stays_unindexed(self, file_db, web_client):
        client, _ = web_client
        record_id = _seed_record(file_db)
        response = client.patch(
            f"/api/annotations/video/{record_id}", json={"description": "新描述"}
        )
        assert response.status_code == 200
        assert response.json()["indexed"] is False

    def test_edit_unknown_annotation_404(self, file_db, web_client):
        client, _ = web_client
        response = client.patch("/api/annotations/video/999",
                                json={"description": "任意"})
        assert response.status_code == 404

    def test_edit_empty_payload_422(self, file_db, web_client):
        client, _ = web_client
        record_id = _seed_record(file_db)
        response = client.patch(f"/api/annotations/video/{record_id}", json={})
        assert response.status_code == 422

    def test_edit_malformed_segments_422(self, file_db, web_client):
        client, _ = web_client
        record_id = _seed_record(file_db)
        response = client.patch(
            f"/api/annotations/video/{record_id}",
            json={"segments": [{"start_seconds": -1.0, "end_seconds": 2.0}]},
        )
        assert response.status_code == 422


class TestReingestAllEndpoint:
    def test_reingest_all_rebuilds_and_reports_counts(self, file_db, web_client):
        client, _ = web_client
        _seed_record(file_db, description="车辆经过", tags=[])
        _seed_record(file_db, description="人员走动", tags=[])
        _seed_record(file_db, is_abnormal=True, abnormality_reason="无法打开")

        response = client.post("/api/knowledge/reingest")
        assert response.status_code == 200
        payload = response.json()
        assert payload == {"total": 3, "indexed": 2, "skipped": 1, "failed": 0}

    def test_reingest_all_rerun_is_idempotent(self, file_db, web_client):
        client, service = web_client
        _seed_record(file_db, description="车辆经过", tags=[])
        assert client.post("/api/knowledge/reingest").status_code == 200
        first_count = len(service._vector_store.records)
        response = client.post("/api/knowledge/reingest")
        assert response.status_code == 200
        assert response.json()["indexed"] == 1
        assert len(service._vector_store.records) == first_count  # 无重复写入

    def test_reingest_all_after_failed_run_recovers(self, file_db, web_client):
        """入库失败后再调批量重新入库可恢复全量索引。"""
        client, service = web_client
        vehicle_id = _seed_record(
            file_db, file_name="vehicle.mp4", description="车辆经过", tags=[]
        )
        person_id = _seed_record(
            file_db, file_name="person.mp4", description="人员走动", tags=[]
        )
        service._embedder.fail = True
        failed = client.post("/api/knowledge/reingest")
        assert failed.status_code == 200
        assert failed.json()["failed"] == 2 and failed.json()["indexed"] == 0
        assert failed.json()["failures"] == [
            {
                "annotation_id": vehicle_id,
                "file_name": "vehicle.mp4",
                "reason": "入库失败: 嵌入器不可用",
            },
            {
                "annotation_id": person_id,
                "file_name": "person.mp4",
                "reason": "入库失败: 嵌入器不可用",
            },
        ]
        assert service._vector_store.records == []

        service._embedder.fail = False
        response = client.post("/api/knowledge/reingest")
        assert response.status_code == 200
        assert response.json()["indexed"] == 2
        assert len(service._vector_store.records) == 2


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
