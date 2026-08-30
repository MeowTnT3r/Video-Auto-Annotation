"""
P1 工单 07 — 嵌入器未就绪降级测试：组装期容错，检索与失效端点不阻断。

spec 承诺："嵌入器未就绪时向量路降级为空召回，FTS 路仍可用（记录告警）"。
此前降级仅覆盖 embed() 运行时失败；组装期 dimension() 触发模型加载失败
会让知识库服务整体 503。本测试覆盖组装期加载失败的降级：

- 接缝 1（服务组装边界）：build_knowledge_service 在嵌入器加载失败时仍
  组装成功——检索降级为仅关键词路并记录告警、编辑失效正常清除索引、
  嵌入器恢复后向量路自然恢复。
- 接缝 2（真实 sqlite-vec 最小集成）：维度未知的降级形态向量存储——
  无既有表时删除/清空可用、写入/查询拒绝；有既有表时沿用其维度。
- 接缝 3（FastAPI TestClient）：真实组装路径下 /api/search 返回 200
  仅关键词路召回；编辑失效端点不因嵌入不可用返回 503。
"""
import logging
import os
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import web.backend.database as db_module
import web.backend.services.knowledge.service as service_module
from tests.test_knowledge_ingest_search import FakeEmbedder
from web.backend.models import Task, VideoAnnotationRecord
from web.backend.services.knowledge.service import (
    INGEST_INDEXED,
    build_knowledge_service,
)
from web.backend.services.knowledge.query import KnowledgeQuery
from web.backend.services.knowledge.vector_store import (
    GRANULARITY_VIDEO,
    SqliteVecVectorStore,
    VectorRecord,
    VectorStoreError,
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


def _seed_record(factory, **overrides) -> int:
    """插入一条标注记录，返回其 id。"""
    fields = dict(
        file_path="/tmp/video.mp4",
        file_name="video.mp4",
        status="completed",
        description="夜间有车辆经过",
        tags=[],
    )
    fields.update(overrides)
    db: Session = factory()
    try:
        task = Task(name="degrade-task", total_videos=1)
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


@pytest.fixture
def colocated_db(monkeypatch, tmp_path):
    """业务表与旁路索引同文件的组装缝隙（ADR-0001 同库形态）。

    build_knowledge_service 组装的入库写阶段走单连接单事务（M2），
    要求业务表与 vec0/FTS5 表同库，业务 session 亦指向同一文件。
    """
    db_path = tmp_path / "knowledge.db"
    monkeypatch.setattr(service_module, "DB_PATH", db_path)
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    import web.backend.models  # noqa: F401  确保模型注册到 Base
    from web.backend.database import Base

    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    yield factory
    engine.dispose()


@pytest.fixture
def assembly_seam(monkeypatch):
    """接缝 1：build_knowledge_service 注入可控假嵌入器。"""
    embedder = FakeEmbedder()
    monkeypatch.setattr(service_module, "get_embedder", lambda db: embedder)
    return embedder


def _ingest(factory, record_id) -> None:
    """经组装入口对记录入库（此时嵌入器须可用）。"""
    db = factory()
    try:
        record = db.get(VideoAnnotationRecord, record_id)
        service = build_knowledge_service(db)
        assert service.ingest_annotation(db, record).status == INGEST_INDEXED
    finally:
        db.close()


def _search(factory, query):
    db = factory()
    try:
        return build_knowledge_service(db).search(db, KnowledgeQuery.create(query=query))
    finally:
        db.close()


# -- 接缝 1：组装期容错 ------------------------------------------------


class TestAssemblyTolerance:
    def test_assembly_succeeds_when_embedder_load_fails(self, colocated_db, assembly_seam):
        assembly_seam.fail = True
        assembly_seam.fail_dimension = True
        db = colocated_db()
        try:
            service = build_knowledge_service(db)
        finally:
            db.close()
        assert service is not None

    def test_search_degrades_to_fts_only_with_warning(
        self, colocated_db, assembly_seam, caplog
    ):
        record_id = _seed_record(colocated_db)
        _ingest(colocated_db, record_id)
        assembly_seam.fail = True
        assembly_seam.fail_dimension = True
        with caplog.at_level(logging.WARNING):
            results = _search(colocated_db, "车辆经过")
        # 向量路降级为空召回，关键词路仍命中
        assert len(results) == 1
        assert results[0].annotation_id == record_id
        assert tuple(results[0].sources) == ("fts",)
        assert any("降级" in message for message in caplog.messages)

    def test_invalidate_unaffected_by_embedder_failure(self, colocated_db, assembly_seam):
        record_id = _seed_record(colocated_db)
        _ingest(colocated_db, record_id)
        assembly_seam.fail = True
        assembly_seam.fail_dimension = True
        db = colocated_db()
        try:
            record = db.get(VideoAnnotationRecord, record_id)
            build_knowledge_service(db).invalidate_annotation(db, record)
            assert record.indexed is False
        finally:
            db.close()
        # 旧索引条目已清除：嵌入器恢复后旧内容不可检索
        assembly_seam.fail = False
        assembly_seam.fail_dimension = False
        assert _search(colocated_db, "车辆经过") == []

    def test_vector_route_recovers_when_embedder_back(self, colocated_db, assembly_seam):
        record_id = _seed_record(colocated_db)
        _ingest(colocated_db, record_id)
        assembly_seam.fail = True
        assembly_seam.fail_dimension = True
        assert tuple(r.sources for r in _search(colocated_db, "车辆经过")) == (("fts",),)
        # 嵌入器恢复后按请求重建服务，向量路自然恢复
        assembly_seam.fail = False
        assembly_seam.fail_dimension = False
        results = _search(colocated_db, "车辆经过")
        assert len(results) == 1
        assert tuple(results[0].sources) == ("vector", "fts")


# -- 接缝 2：降级形态向量存储（真实 sqlite-vec） ------------------------


class TestDegradedVectorStore:
    def test_dimension_none_without_table_supports_delete_and_clear(self, tmp_path):
        store = SqliteVecVectorStore(tmp_path / "empty.db")
        assert store.delete_annotation(1) == 0
        store.clear()
        with pytest.raises(VectorStoreError):
            store.add(
                [VectorRecord(1, GRANULARITY_VIDEO, None, [1.0, 0.0, 0.0])]
            )
        with pytest.raises(VectorStoreError):
            store.query([1.0, 0.0, 0.0], 3)

    def test_dimension_none_picks_up_existing_table(self, tmp_path):
        db_path = tmp_path / "existing.db"
        SqliteVecVectorStore(db_path, dimension=3).add(
            [VectorRecord(7, GRANULARITY_VIDEO, None, [1.0, 0.0, 0.0])]
        )
        reopened = SqliteVecVectorStore(db_path)
        hits = reopened.query([1.0, 0.0, 0.0], 3)
        assert len(hits) == 1 and hits[0].annotation_id == 7
        assert reopened.delete_annotation(7) == 1


# -- 接缝 3：FastAPI TestClient（真实组装路径） -------------------------


#: 业务库文件名（file_db 与 degraded_web_client 共用，保证旁路索引与
#: 业务表同库——M2 原子写要求 ADR-0001 同库形态）
_FILE_DB_NAME = "test_embedder_degradation.db"


@pytest.fixture
def file_db(monkeypatch, tmp_path):
    """把后端数据库切换到临时文件库，返回 session 工厂。"""
    db_path = tmp_path / _FILE_DB_NAME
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
def degraded_web_client(file_db, monkeypatch, tmp_path):
    """TestClient + 真实 get_knowledge_service 组装（假嵌入器注入组装接缝）。

    不覆盖 get_knowledge_service 依赖：503 与否由真实组装路径决定。
    旁路索引 DB_PATH 指向业务库同文件（ADR-0001 同库形态）。
    """
    from fastapi.testclient import TestClient

    from web.backend.app import app
    from web.backend.database import get_db

    embedder = FakeEmbedder()
    monkeypatch.setattr(service_module, "get_embedder", lambda db: embedder)
    monkeypatch.setattr(service_module, "DB_PATH", tmp_path / _FILE_DB_NAME)

    def override_get_db():
        db = file_db()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield TestClient(app), embedder
    finally:
        app.dependency_overrides.pop(get_db, None)


class TestEndpointsUnderEmbedderFailure:
    def test_search_returns_200_fts_only_when_embedder_load_fails(
        self, file_db, degraded_web_client
    ):
        client, embedder = degraded_web_client
        record_id = _seed_record(file_db)
        assert client.post(f"/api/knowledge/ingest/{record_id}").status_code == 200

        embedder.fail = True
        embedder.fail_dimension = True
        response = client.get("/api/search", params={"q": "车辆经过"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] == 1
        assert payload["results"][0]["sources"] == ["fts"]

    def test_edit_invalidation_not_blocked_by_embedder_failure(
        self, file_db, degraded_web_client
    ):
        client, embedder = degraded_web_client
        record_id = _seed_record(file_db)
        assert client.post(f"/api/knowledge/ingest/{record_id}").status_code == 200

        embedder.fail = True
        embedder.fail_dimension = True
        response = client.patch(
            f"/api/annotations/video/{record_id}",
            json={"description": "白天人员进出"},
        )
        assert response.status_code == 200
        assert response.json()["indexed"] is False
        # 旧索引内容被清除：嵌入不可用不阻断索引清除
        embedder.fail = False
        embedder.fail_dimension = False
        assert client.get("/api/search", params={"q": "车辆经过"}).json()["total"] == 0

    def test_reingest_reports_failures_and_recovers_when_embedder_back(
        self, file_db, degraded_web_client
    ):
        """嵌入不可用时批量重新入库不阻断：失败以结果计数反馈，
        嵌入器恢复后再次调用可续建（入库入口幂等可重建）。"""
        client, embedder = degraded_web_client
        _seed_record(file_db)

        embedder.fail = True
        embedder.fail_dimension = True
        response = client.post("/api/knowledge/reingest")
        assert response.status_code == 200
        payload = response.json()
        assert payload["indexed"] == 0
        assert payload["failed"] == payload["total"] == 1

        embedder.fail = False
        embedder.fail_dimension = False
        response = client.post("/api/knowledge/reingest")
        assert response.status_code == 200
        assert response.json()["indexed"] == 1
        assert client.get("/api/search", params={"q": "车辆经过"}).json()["total"] >= 1


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
