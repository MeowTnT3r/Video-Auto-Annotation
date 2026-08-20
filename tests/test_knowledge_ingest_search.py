"""
P1 工单 02 — 入库 tracer bullet 测试：单条记录手工入库 + 纯向量检索打通。

- 接缝 1（知识库服务边界）：注入确定性假嵌入器与假向量存储，覆盖入库编排——
  视频级摘要文本（整段描述 + 标签名）嵌入入库、indexed 置位、异常/无描述记录
  跳过并有明确反馈、入库失败隔离（保持未入库、不抛出）、幂等重新入库、检索回源。
- 接缝 2（真实 sqlite-vec 最小集成）：假嵌入器 + 真实 SqliteVecVectorStore，
  验证"入库 → 检索"主链路往返：命中回源标注记录元数据、空库返回空结果、
  重入库不产生重复向量。
- 接缝 3（FastAPI TestClient）：手工入库入口（兼作重新入库入口）与最小
  /api/search 的响应契约：命中返回标注记录标识/文件名/相关度，空库明确空结果，
  入库失败不影响调用方观察（返回结果而非 5xx）。
"""

import math
import os
import sys
from typing import List

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import web.backend.database as db_module
from src.video_agent.input_limits import DomainInputValidationError
from web.backend.models import Task, VideoAnnotationRecord
from web.backend.services.knowledge.embedder import BaseEmbedder, EmbedderError
from web.backend.services.knowledge.fts_store import (
    FTSError,
    BaseFTSStore,
    FtsHit,
    FtsRecord,
)
from web.backend.services.knowledge.service import (
    INGEST_FAILED,
    INGEST_INDEXED,
    INGEST_SKIPPED,
    KnowledgeService,
    build_video_summary_text,
)
from web.backend.services.knowledge.query import KnowledgeQuery
from web.backend.services.knowledge.vector_store import (
    GRANULARITY_VIDEO,
    BaseVectorStore,
    VectorHit,
    VectorRecord,
    VectorStoreError,
)

# -- 确定性假实现（不下载模型、不触网） --------------------------------


class FakeEmbedder(BaseEmbedder):
    """关键词三维独热向量：[含"车", 含"人", 含"夜"]，记录见过的文本。"""

    KEYWORDS = ("车", "人", "夜")

    def __init__(self):
        self.seen_texts: List[str] = []
        self.fail = False
        self.fail_dimension = False  # 模拟组装期模型加载失败（P1 工单 07）

    @property
    def model_name(self) -> str:
        return "fake-embedder"

    def embed(self, texts: List[str]) -> List[List[float]]:
        if self.fail:
            raise EmbedderError("嵌入器不可用")
        self.seen_texts.extend(texts)
        return [[float(k in t) for k in self.KEYWORDS] for t in texts]

    def dimension(self) -> int:
        if self.fail_dimension:
            raise EmbedderError("嵌入模型加载失败")
        return 3


class FakeVectorStore(BaseVectorStore):
    """内存向量存储：记录调用并支持 L2 top-k。"""

    def __init__(self):
        self.records: List[VectorRecord] = []
        self.delete_calls: List[int] = []
        self.fail_add = False

    def add(self, records):
        if self.fail_add:
            raise VectorStoreError("向量写入失败")
        self.records.extend(records)

    def query(self, vector, k):
        if k <= 0:
            return []
        scored = []
        for record in self.records:
            distance = math.sqrt(sum((a - b) ** 2 for a, b in zip(record.vector, vector)))
            scored.append((distance, record))
        scored.sort(key=lambda pair: (pair[0], pair[1].annotation_id))
        return [
            VectorHit(
                annotation_id=record.annotation_id,
                granularity=record.granularity,
                segment_index=record.segment_index,
                distance=distance,
            )
            for distance, record in scored[:k]
        ]

    def delete_annotation(self, annotation_id):
        self.delete_calls.append(annotation_id)
        before = len(self.records)
        self.records = [r for r in self.records if r.annotation_id != annotation_id]
        return before - len(self.records)

    def clear(self):
        self.records = []


class FakeFTSStore(BaseFTSStore):
    """内存 FTS 存储：记录调用（工单 03 起入库同步落盘 FTS 行）。

    工单 04 起提供关键词召回：以"查询词是文本子串"模拟 trigram
    的子串召回语义，按落盘顺序返回（确定性）。
    """

    def __init__(self):
        self.records: List[FtsRecord] = []
        self.delete_calls: List[int] = []
        self.query_calls: List[str] = []
        self.fail_add = False
        self.fail_query = False

    def add(self, records):
        if self.fail_add:
            raise FTSError("FTS 写入失败")
        self.records.extend(records)

    def query(self, text, k):
        self.query_calls.append(text)
        if self.fail_query:
            raise FTSError("FTS 召回失败")
        phrase = (text or "").strip()
        if not phrase or k <= 0:
            return []
        hits = [r for r in self.records if phrase in r.text]
        return [FtsHit(r.annotation_id, r.granularity, r.segment_index) for r in hits[:k]]

    def delete_annotation(self, annotation_id):
        self.delete_calls.append(annotation_id)
        before = len(self.records)
        self.records = [r for r in self.records if r.annotation_id != annotation_id]
        return before - len(self.records)

    def clear(self):
        self.records = []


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


def _seed_record(factory, **overrides) -> int:
    """插入一条标注记录，返回其 id。"""
    fields = dict(
        file_path="/tmp/video.mp4",
        file_name="video.mp4",
        status="completed",
        description="夜间有车辆经过",
        tags=["vehicle_movement"],
    )
    fields.update(overrides)
    db: Session = factory()
    try:
        task = Task(name="ingest-task", total_videos=1)
        db.add(task)
        db.commit()
        db.refresh(task)
        record = VideoAnnotationRecord(task_id=task.id, **fields)
        db.add(record)
        db.commit()
        db.refresh(record)
        return record.id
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


@pytest.fixture
def service():
    """接缝 1：假嵌入器 + 假向量存储 + 假 FTS 存储的知识库服务。"""
    return KnowledgeService(FakeEmbedder(), FakeVectorStore(), FakeFTSStore())


# -- 视频级摘要文本 ---------------------------------------------------


class TestVideoSummaryText:
    def test_summary_joins_description_and_tag_names(self):
        record = VideoAnnotationRecord(
            task_id=1,
            file_path="/tmp/v.mp4",
            file_name="v.mp4",
            description="夜间有车辆经过",
            tags=["vehicle_movement", "daily_activity"],
        )
        assert build_video_summary_text(record) == (
            "夜间有车辆经过 vehicle_movement daily_activity"
        )

    def test_summary_without_tags_is_description_only(self):
        record = VideoAnnotationRecord(
            task_id=1,
            file_path="/tmp/v.mp4",
            file_name="v.mp4",
            description="行人通过",
            tags=[],
        )
        assert build_video_summary_text(record) == "行人通过"

    def test_summary_filters_blank_tags(self):
        record = VideoAnnotationRecord(
            task_id=1,
            file_path="/tmp/v.mp4",
            file_name="v.mp4",
            description="行人通过",
            tags=["  ", "animal_activity"],
        )
        assert build_video_summary_text(record) == "行人通过 animal_activity"


# -- 接缝 1：知识库服务边界（入库编排） --------------------------------


class TestIngestOrchestration:
    def test_ingest_embeds_video_summary_and_sets_indexed(self, memory_db, service):
        record_id = _seed_record(memory_db)
        db = memory_db()
        try:
            record = db.get(VideoAnnotationRecord, record_id)
            outcome = service.ingest_annotation(db, record)
            assert outcome.status == INGEST_INDEXED
            assert outcome.annotation_id == record_id
            assert outcome.reason is None
            # 入库文本 = 整段描述 + 标签名
            assert service._embedder.seen_texts == ["夜间有车辆经过 vehicle_movement"]
            # 视频级单向量，携带标注记录标识
            assert len(service._vector_store.records) == 1
            stored = service._vector_store.records[0]
            assert stored.annotation_id == record_id
            assert stored.granularity == GRANULARITY_VIDEO
            assert stored.segment_index is None
            # 同批文本同时落盘 FTS 旁路索引（工单 03）
            assert len(service._fts_store.records) == 1
        finally:
            db.close()
        assert _get_record(memory_db, record_id).indexed is True

    def test_ingest_abnormal_record_skipped_with_feedback(self, memory_db, service):
        record_id = _seed_record(memory_db, is_abnormal=True, abnormality_reason="视频时长过短")
        db = memory_db()
        try:
            record = db.get(VideoAnnotationRecord, record_id)
            outcome = service.ingest_annotation(db, record)
            assert outcome.status == INGEST_SKIPPED
            assert "异常" in outcome.reason
        finally:
            db.close()
        assert service._vector_store.records == []
        assert _get_record(memory_db, record_id).indexed is False

    def test_ingest_record_without_description_skipped(self, memory_db, service):
        for description in (None, "", "   "):
            record_id = _seed_record(memory_db, description=description)
            db = memory_db()
            try:
                record = db.get(VideoAnnotationRecord, record_id)
                outcome = service.ingest_annotation(db, record)
                assert outcome.status == INGEST_SKIPPED
                assert "描述" in outcome.reason
            finally:
                db.close()
        assert service._vector_store.records == []

    def test_ingest_embed_failure_keeps_record_unindexed(self, memory_db, service):
        record_id = _seed_record(memory_db)
        service._embedder.fail = True
        db = memory_db()
        try:
            record = db.get(VideoAnnotationRecord, record_id)
            outcome = service.ingest_annotation(db, record)  # 不向调用方抛出
            assert outcome.status == INGEST_FAILED
            assert outcome.reason
        finally:
            db.close()
        assert _get_record(memory_db, record_id).indexed is False

    def test_ingest_vector_store_failure_keeps_record_unindexed(self, memory_db, service):
        record_id = _seed_record(memory_db)
        service._vector_store.fail_add = True
        db = memory_db()
        try:
            record = db.get(VideoAnnotationRecord, record_id)
            outcome = service.ingest_annotation(db, record)
            assert outcome.status == INGEST_FAILED
        finally:
            db.close()
        assert _get_record(memory_db, record_id).indexed is False

    def test_reingest_replaces_old_vectors(self, memory_db, service):
        record_id = _seed_record(memory_db)
        db = memory_db()
        try:
            record = db.get(VideoAnnotationRecord, record_id)
            assert service.ingest_annotation(db, record).status == INGEST_INDEXED
            # 修改描述后重新入库：旧向量被替换而非追加
            record.description = "白天人员进出"
            db.commit()
            assert service.ingest_annotation(db, record).status == INGEST_INDEXED
        finally:
            db.close()
        assert record_id in service._vector_store.delete_calls
        vectors = [r for r in service._vector_store.records if r.annotation_id == record_id]
        assert len(vectors) == 1
        assert vectors[0].vector == [0.0, 1.0, 0.0]


# -- 接缝 1：知识库服务边界（纯向量检索） ------------------------------


class TestVectorSearch:
    def _ingest(self, factory, service, **overrides) -> int:
        record_id = _seed_record(factory, **overrides)
        db = factory()
        try:
            record = db.get(VideoAnnotationRecord, record_id)
            assert service.ingest_annotation(db, record).status == INGEST_INDEXED
            return record_id
        finally:
            db.close()

    def test_search_returns_metadata_sorted_by_relevance(self, memory_db, service):
        car_id = self._ingest(
            memory_db, service, description="车辆经过", tags=[], file_name="car.mp4"
        )
        person_id = self._ingest(
            memory_db, service, description="人员夜间活动", tags=[], file_name="person.mp4"
        )

        db = memory_db()
        try:
            results = service.search(db, KnowledgeQuery.create(query="有车辆经过", limit=10))
        finally:
            db.close()
        assert [r.annotation_id for r in results] == [car_id, person_id]
        assert results[0].file_name == "car.mp4"
        # 混合检索（工单 04）：relevance 为 RRF 融合分，单路命中 rank 1 = 1/(60+1)
        assert results[0].relevance == pytest.approx(1 / 61)
        assert results[0].relevance > results[1].relevance

    def test_search_respects_limit(self, memory_db, service):
        for i in range(3):
            self._ingest(
                memory_db, service, description=f"车辆 {i}", tags=[], file_name=f"v{i}.mp4"
            )
        db = memory_db()
        try:
            results = service.search(db, KnowledgeQuery.create(query="车辆", limit=2))
        finally:
            db.close()
        assert len(results) == 2

    def test_search_empty_store_returns_empty(self, memory_db, service):
        db = memory_db()
        try:
            assert service.search(db, KnowledgeQuery.create(query="车辆", limit=10)) == []
        finally:
            db.close()

    def test_search_blank_query_is_rejected(self, memory_db, service):
        self._ingest(memory_db, service)
        db = memory_db()
        try:
            with pytest.raises(DomainInputValidationError, match="检索文本"):
                service.search(db, KnowledgeQuery.create(query="   ", limit=10))
        finally:
            db.close()

    def test_search_ignores_orphan_vector_hits(self, memory_db, service):
        record_id = self._ingest(memory_db, service)
        # 孤儿向量：标注记录已不存在
        service._vector_store.add([VectorRecord(9999, GRANULARITY_VIDEO, None, [1.0, 0.0, 0.0])])
        db = memory_db()
        try:
            results = service.search(db, KnowledgeQuery.create(query="车辆", limit=10))
        finally:
            db.close()
        assert [r.annotation_id for r in results] == [record_id]


# -- 接缝 2：真实 sqlite-vec 最小集成 ---------------------------------


class TestRealVectorStoreTracer:
    """入库 → 检索主链路在真实 sqlite-vec 上的最小往返。"""

    @pytest.fixture
    def real_service(self, tmp_path):
        from web.backend.services.knowledge.fts_store import SqliteFTSStore
        from web.backend.services.knowledge.vector_store import SqliteVecVectorStore

        store = SqliteVecVectorStore(tmp_path / "tracer.db", dimension=3)
        fts_store = SqliteFTSStore(tmp_path / "tracer.db")
        return KnowledgeService(FakeEmbedder(), store, fts_store)

    def test_ingest_then_search_roundtrip(self, memory_db, real_service):
        record_id = _seed_record(
            memory_db, description="夜间有车辆经过", tags=[], file_name="night_car.mp4"
        )
        db = memory_db()
        try:
            record = db.get(VideoAnnotationRecord, record_id)
            outcome = real_service.ingest_annotation(db, record)
            assert outcome.status == INGEST_INDEXED
            results = real_service.search(db, KnowledgeQuery.create(query="车辆", limit=5))
        finally:
            db.close()
        assert len(results) == 1
        assert results[0].annotation_id == record_id
        assert results[0].file_name == "night_car.mp4"
        assert results[0].relevance > 0

    def test_search_empty_real_store_returns_empty(self, memory_db, real_service):
        db = memory_db()
        try:
            assert real_service.search(db, KnowledgeQuery.create(query="车辆", limit=5)) == []
        finally:
            db.close()

    def test_reingest_leaves_single_vector_in_real_store(self, memory_db, real_service):
        record_id = _seed_record(memory_db, description="人员走动", tags=[])
        db = memory_db()
        try:
            record = db.get(VideoAnnotationRecord, record_id)
            real_service.ingest_annotation(db, record)
            real_service.ingest_annotation(db, record)
            results = real_service.search(db, KnowledgeQuery.create(query="人员", limit=10))
        finally:
            db.close()
        assert len(results) == 1


# -- 接缝 3：FastAPI TestClient ----------------------------------------


@pytest.fixture
def file_db(monkeypatch, tmp_path):
    """把后端数据库切换到临时文件库，返回 session 工厂。"""
    db_path = tmp_path / "test_ingest_search.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", factory)
    db_module.init_db()
    yield factory
    engine.dispose()


@pytest.fixture
def web_client(file_db):
    """TestClient + 假知识库服务（假嵌入器 + 假向量存储）。"""
    from fastapi.testclient import TestClient

    from web.backend.app import app
    from web.backend.database import get_db
    from web.backend.routes.knowledge import get_knowledge_service

    service = KnowledgeService(FakeEmbedder(), FakeVectorStore(), FakeFTSStore())

    def override_get_db():
        db = file_db()
        try:
            yield db
        finally:
            db.close()

    def override_service():
        return service

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_knowledge_service] = override_service
    try:
        yield TestClient(app), service
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_knowledge_service, None)


class TestIngestEndpoint:
    def test_manual_ingest_indexes_record(self, file_db, web_client):
        client, service = web_client
        record_id = _seed_record(file_db)

        response = client.post(f"/api/knowledge/ingest/{record_id}")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == INGEST_INDEXED
        assert payload["indexed"] is True
        assert _get_record(file_db, record_id).indexed is True
        assert len(service._vector_store.records) == 1

    def test_ingest_is_idempotent_reentry(self, file_db, web_client):
        client, service = web_client
        record_id = _seed_record(file_db)
        assert client.post(f"/api/knowledge/ingest/{record_id}").status_code == 200
        response = client.post(f"/api/knowledge/ingest/{record_id}")
        assert response.status_code == 200
        assert response.json()["status"] == INGEST_INDEXED
        # 幂等：重复入库不产生重复向量
        vectors = [r for r in service._vector_store.records if r.annotation_id == record_id]
        assert len(vectors) == 1

    def test_ingest_abnormal_record_returns_skipped(self, file_db, web_client):
        client, _ = web_client
        record_id = _seed_record(file_db, is_abnormal=True, abnormality_reason="无法打开")
        response = client.post(f"/api/knowledge/ingest/{record_id}")
        assert response.status_code == 200
        assert response.json()["status"] == INGEST_SKIPPED
        assert response.json()["indexed"] is False

    def test_ingest_failure_returns_failed_not_5xx(self, file_db, web_client):
        client, service = web_client
        service._embedder.fail = True
        record_id = _seed_record(file_db)
        response = client.post(f"/api/knowledge/ingest/{record_id}")
        assert response.status_code == 200
        assert response.json()["status"] == INGEST_FAILED
        assert _get_record(file_db, record_id).indexed is False

    def test_ingest_unknown_annotation_404(self, file_db, web_client):
        client, _ = web_client
        assert client.post("/api/knowledge/ingest/999").status_code == 404

    def test_annotation_response_exposes_indexed(self, file_db, web_client):
        client, _ = web_client
        record_id = _seed_record(file_db)
        client.post(f"/api/knowledge/ingest/{record_id}")
        response = client.get("/api/annotations/task/1")
        assert response.status_code == 200
        assert response.json()[0]["indexed"] is True


class TestSearchEndpoint:
    def test_search_returns_hits_with_metadata(self, file_db, web_client):
        client, _ = web_client
        record_id = _seed_record(file_db, description="夜间有车辆经过", tags=[])
        assert client.post(f"/api/knowledge/ingest/{record_id}").status_code == 200

        response = client.get("/api/search", params={"q": "车辆经过"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["query"] == "车辆经过"
        assert payload["total"] == 1
        item = payload["results"][0]
        assert item["annotation_id"] == record_id
        assert item["file_name"] == "video.mp4"
        assert item["relevance"] > 0

    def test_search_empty_library_returns_empty_result(self, file_db, web_client):
        client, _ = web_client
        response = client.get("/api/search", params={"q": "车辆"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] == 0
        assert payload["results"] == []
        assert payload["library_empty"] is True
        assert payload["degraded"] is False

    def test_search_missing_query_rejected(self, file_db, web_client):
        client, _ = web_client
        assert client.get("/api/search").status_code == 422

    def test_search_embedder_unavailable_degrades_to_fts_route(self, file_db, web_client):
        """工单 04：嵌入器未就绪时向量路降级为空召回，不再 503（详见工单 04 测试）。"""
        client, service = web_client
        record_id = _seed_record(file_db, description="夜间有车辆经过", tags=[])
        assert client.post(f"/api/knowledge/ingest/{record_id}").status_code == 200
        service._embedder.fail = True
        response = client.get("/api/search", params={"q": "车辆经过"})
        assert response.status_code == 200


# -- 存量旧库迁移：indexed 列 ------------------------------------------


class TestLegacyIndexedMigration:
    def test_legacy_db_gains_indexed_column_default_false(self, file_db):
        engine = db_module.engine
        # 构造旧库形态：video_annotations 无 indexed 列（含 segments/provider_name）
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE video_annotations"))
            conn.execute(text("DROP TABLE tasks"))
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
                    segments JSON,
                    provider_name VARCHAR(100),
                    processing_timestamp DATETIME,
                    error_message TEXT,
                    FOREIGN KEY(task_id) REFERENCES tasks (id)
                )
            """))
            conn.execute(
                text(
                    "INSERT INTO tasks (name, status, total_videos) VALUES ('old', 'completed', 1)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO video_annotations "
                    "(task_id, file_path, file_name, status, description, tags) "
                    "VALUES (1, '/tmp/old.mp4', 'old.mp4', 'completed', 'legacy desc', '[]')"
                )
            )

        db_module.init_db()

        record = _get_record(file_db, 1)
        assert record.description == "legacy desc"
        assert record.indexed is False  # 旧记录按未入库处理


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
