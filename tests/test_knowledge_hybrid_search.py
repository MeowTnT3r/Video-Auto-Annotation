"""
P1 工单 04 — 混合检索测试：三路召回 + RRF 融合 + 元数据过滤。

- 接缝 1（知识库服务边界）：注入确定性假嵌入器、假向量存储与假 FTS 存储，
  覆盖 RRF（k=60）融合排序——双路命中融合分高于单路、关键词路对语义排序的
  补偿、命中召回路标明、分段级命中携带起止秒数与描述、标签/时长/异常/粒度
  过滤收敛两路、嵌入器未就绪时向量路降级为空召回并记录告警。
- 接缝 2（真实 sqlite-vec + FTS5 最小集成）：确定性假向量 + 真实双路存储，
  验证中文文本经 trigram 关键词路召回、RRF 融合排序与过滤收敛在真实存储上
  的行为一致（短于 3 字符的查询词关键词路返回空、向量路仍可用）。
- 接缝 3（FastAPI TestClient）：/api/search 响应契约（sources、分段起止秒数
  与描述）与各过滤参数；嵌入器不可用降级为仅关键词路 200；FTS 失败 503。
"""

import logging
import os
import sys
from typing import List

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import web.backend.database as db_module
from src.video_agent.input_limits import DomainInputValidationError
from tests.test_knowledge_ingest_search import (
    FakeEmbedder,
    FakeFTSStore,
    FakeVectorStore,
)
from tests.test_knowledge_query_contract import (
    INVALID_QUERY_CASES,
    VALID_QUERY_CASES,
    constructor_arguments,
)
from web.backend.models import Task, VideoAnnotationRecord
from web.backend.services.knowledge.fts_store import FTSError
from web.backend.services.knowledge.query import KnowledgeQuery
from web.backend.services.knowledge.service import (
    INGEST_INDEXED,
    RRF_K,
    KnowledgeService,
)
from web.backend.services.knowledge.vector_store import (
    GRANULARITY_SEGMENT,
    GRANULARITY_VIDEO,
    SqliteVecVectorStore,
    VectorRecord,
)
from web.backend.services.knowledge.fts_store import FtsRecord, SqliteFTSStore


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
        task = Task(name="hybrid-task", total_videos=1)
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


def _ingest(factory, service, **overrides) -> int:
    record_id = _seed_record(factory, **overrides)
    db = factory()
    try:
        record = db.get(VideoAnnotationRecord, record_id)
        assert service.ingest_annotation(db, record).status == INGEST_INDEXED
        return record_id
    finally:
        db.close()


def _search(factory, service, query, **kwargs) -> list:
    db = factory()
    try:
        return service.search(db, KnowledgeQuery.create(query=query, **kwargs))
    finally:
        db.close()


@pytest.fixture
def service():
    """接缝 1：假嵌入器 + 假向量存储 + 假 FTS 存储的知识库服务。"""
    return KnowledgeService(FakeEmbedder(), FakeVectorStore(), FakeFTSStore())


# -- 接缝 1：RRF 融合排序 ----------------------------------------------


class TestHybridFusion:
    def test_service_search_uses_shared_query_contract(self, memory_db, service):
        record_id = _ingest(memory_db, service, description="车辆经过", tags=[])
        db = memory_db()
        try:
            results = service.search(db, KnowledgeQuery.create(query="  车辆经过  "))
        finally:
            db.close()

        assert [result.annotation_id for result in results] == [record_id]

    @pytest.mark.parametrize(("arguments", "expected"), VALID_QUERY_CASES)
    def test_service_accepts_shared_success_matrix(self, memory_db, service, arguments, expected):
        db = memory_db()
        try:
            results = service.search(db, KnowledgeQuery(**constructor_arguments(arguments)))
        finally:
            db.close()

        assert results == []

    @pytest.mark.parametrize(("arguments", "_code", "message"), INVALID_QUERY_CASES)
    def test_service_rejects_shared_failure_matrix(
        self, memory_db, service, arguments, _code, message
    ):
        db = memory_db()
        try:
            with pytest.raises(DomainInputValidationError, match=message):
                service.search(db, KnowledgeQuery(**constructor_arguments(arguments)))
        finally:
            db.close()

    def test_hit_by_both_routes_marks_sources_and_fusion_score(self, memory_db, service):
        record_id = _ingest(memory_db, service, description="车辆经过", tags=[])
        results = _search(memory_db, service, "车辆经过")
        assert len(results) == 1
        hit = results[0]
        assert hit.annotation_id == record_id
        # 双路命中：标明两条召回路，融合分为两个 rank 1 之和（RRF k=60）
        assert tuple(hit.sources) == ("vector", "fts")
        assert hit.relevance == pytest.approx(1 / (RRF_K + 1) + 1 / (RRF_K + 1))

    def test_dual_route_hit_ranks_above_single_route_hit(self, memory_db, service):
        # A 双路命中（向量 + 关键词），B 仅向量命中
        a_id = _ingest(memory_db, service, description="车辆经过", tags=[], file_name="a.mp4")
        b_id = _ingest(memory_db, service, description="车辆检修操作", tags=[], file_name="b.mp4")
        results = _search(memory_db, service, "车辆经过")
        assert [r.annotation_id for r in results] == [a_id, b_id]
        assert results[0].relevance > results[1].relevance
        assert tuple(results[1].sources) == ("vector",)

    def test_keyword_route_compensates_semantic_ranking(self, memory_db, service):
        """同义词与精确关键词互补：关键词路命中可把语义位次靠后的记录提前。"""
        # A 向量距离较远（含"夜"维），但文本含精确关键词"车辆经过"
        a_id = _ingest(memory_db, service, description="夜间有车辆经过", tags=[], file_name="a.mp4")
        # B 向量距离为 0（语义位次第一），但文本不含完整关键词
        b_id = _ingest(memory_db, service, description="车辆检修", tags=[], file_name="b.mp4")
        results = _search(memory_db, service, "车辆经过")
        assert [r.annotation_id for r in results] == [a_id, b_id]
        assert tuple(results[0].sources) == ("vector", "fts")

    def test_video_and_segment_hits_in_same_list(self, memory_db, service):
        record_id = _ingest(
            memory_db, service, description="夜间监控画面", tags=[], segments=_TWO_SEGMENTS
        )
        results = _search(memory_db, service, "车辆")
        assert all(r.annotation_id == record_id for r in results)
        granularities = {r.granularity for r in results}
        assert GRANULARITY_VIDEO in granularities
        assert GRANULARITY_SEGMENT in granularities

    def test_segment_hit_carries_time_range_and_description(self, memory_db, service):
        _ingest(memory_db, service, description="夜间监控画面", tags=[], segments=_TWO_SEGMENTS)
        results = _search(memory_db, service, "车辆")
        segment_hits = [r for r in results if r.granularity == GRANULARITY_SEGMENT]
        assert segment_hits and segment_hits[0].segment_index == 0
        assert segment_hits[0].start_seconds == pytest.approx(0.0)
        assert segment_hits[0].end_seconds == pytest.approx(5.0)
        assert segment_hits[0].segment_description == "车辆驶入画面"
        video_hits = [r for r in results if r.granularity == GRANULARITY_VIDEO]
        assert video_hits[0].start_seconds is None
        assert video_hits[0].segment_description is None

    def test_limit_applies_after_fusion(self, memory_db, service):
        for i in range(3):
            _ingest(memory_db, service, description=f"车辆 {i}", tags=[], file_name=f"v{i}.mp4")
        results = _search(memory_db, service, "车辆", limit=2)
        assert len(results) == 2

    def test_blank_query_is_rejected_and_empty_store_returns_empty(self, memory_db, service):
        with pytest.raises(DomainInputValidationError, match="检索文本"):
            _search(memory_db, service, "   ")
        assert _search(memory_db, service, "车辆") == []


# -- 接缝 1：元数据过滤收敛两路召回 -------------------------------------


class TestMetadataFilterConvergence:
    def test_tags_filter_converges_both_routes(self, memory_db, service):
        a_id = _ingest(
            memory_db, service, description="车辆经过", tags=["vehicle_movement"], file_name="a.mp4"
        )
        _ingest(
            memory_db, service, description="车辆检修", tags=["person_activity"], file_name="b.mp4"
        )
        results = _search(memory_db, service, "车辆", tags=["vehicle_movement"])
        assert [r.annotation_id for r in results] == [a_id]
        # 过滤作用于两路：留下的命中仍带双路来源
        assert tuple(results[0].sources) == ("vector", "fts")

    def test_duration_range_filter(self, memory_db, service):
        a_id = _ingest(
            memory_db,
            service,
            description="车辆经过",
            tags=[],
            duration_seconds=10.0,
            file_name="short.mp4",
        )
        _ingest(
            memory_db,
            service,
            description="车辆检修",
            tags=[],
            duration_seconds=120.0,
            file_name="long.mp4",
        )
        results = _search(memory_db, service, "车辆", min_duration=5, max_duration=30)
        assert [r.annotation_id for r in results] == [a_id]

    def test_duration_filter_excludes_unknown_duration(self, memory_db, service):
        _ingest(memory_db, service, description="车辆经过", tags=[], duration_seconds=None)
        assert _search(memory_db, service, "车辆", min_duration=1) == []

    def test_abnormal_records_never_enter_results(self, memory_db, service):
        normal_id = _ingest(memory_db, service, description="车辆经过", tags=[], file_name="ok.mp4")
        # 模拟异常记录残留索引（入库正常流程会跳过异常记录）
        abnormal_id = _seed_record(
            memory_db,
            description="异常视频",
            tags=[],
            is_abnormal=True,
            abnormality_reason="视频时长过短",
            file_name="bad.mp4",
        )
        service._vector_store.add(
            [VectorRecord(abnormal_id, GRANULARITY_VIDEO, None, [1.0, 0.0, 0.0])]
        )
        service._fts_store.add([FtsRecord(abnormal_id, GRANULARITY_VIDEO, None, "车辆异常")])
        results = _search(memory_db, service, "车辆")
        assert [r.annotation_id for r in results] == [normal_id]

    def test_granularity_preference_filters_hits(self, memory_db, service):
        _ingest(memory_db, service, description="夜间监控画面", tags=[], segments=_TWO_SEGMENTS)
        segment_only = _search(memory_db, service, "车辆", granularity=GRANULARITY_SEGMENT)
        assert segment_only and all(r.granularity == GRANULARITY_SEGMENT for r in segment_only)
        video_only = _search(memory_db, service, "车辆", granularity=GRANULARITY_VIDEO)
        assert video_only and all(r.granularity == GRANULARITY_VIDEO for r in video_only)


# -- 接缝 1：嵌入器未就绪降级 -------------------------------------------


class TestVectorRouteDegradation:
    def test_embedder_failure_degrades_vector_route_with_warning(self, memory_db, service, caplog):
        _ingest(memory_db, service, description="夜间有车辆经过", tags=[])
        service._embedder.fail = True
        with caplog.at_level(logging.WARNING):
            results = _search(memory_db, service, "车辆经过")
        # 向量路降级为空召回，关键词路仍命中
        assert len(results) == 1
        assert tuple(results[0].sources) == ("fts",)
        assert any("降级" in message for message in caplog.messages)

    def test_fts_query_failure_propagates(self, memory_db, service):
        _ingest(memory_db, service, description="夜间有车辆经过", tags=[])
        service._fts_store.fail_query = True
        with pytest.raises(FTSError):
            _search(memory_db, service, "车辆经过")


# -- 接缝 2：真实 sqlite-vec + FTS5 混合检索集成 -------------------------


@pytest.fixture
def real_service(tmp_path):
    """真实向量存储 + 真实 FTS5 同库共存（确定性假向量）。"""
    db_path = tmp_path / "hybrid.db"
    vector_store = SqliteVecVectorStore(db_path, dimension=3)
    fts_store = SqliteFTSStore(db_path)
    return KnowledgeService(FakeEmbedder(), vector_store, fts_store)


class TestRealHybridIntegration:
    def test_chinese_keyword_recall_via_real_fts(self, memory_db, real_service):
        record_id = _ingest(
            memory_db, real_service, description="夜间监控画面，有车辆经过大门", tags=[]
        )
        results = _search(memory_db, real_service, "车辆经过")
        assert [r.annotation_id for r in results] == [record_id]
        assert tuple(results[0].sources) == ("vector", "fts")

    def test_rrf_fusion_order_on_real_stores(self, memory_db, real_service):
        """关键词路补偿语义排序在真实双路存储上同样成立。"""
        a_id = _ingest(
            memory_db, real_service, description="夜间有车辆经过", tags=[], file_name="a.mp4"
        )
        b_id = _ingest(
            memory_db, real_service, description="车辆检修操作", tags=[], file_name="b.mp4"
        )
        results = _search(memory_db, real_service, "车辆经过")
        assert [r.annotation_id for r in results] == [a_id, b_id]
        assert tuple(results[0].sources) == ("vector", "fts")
        assert tuple(results[1].sources) == ("vector",)

    def test_filters_converge_real_recall(self, memory_db, real_service):
        a_id = _ingest(
            memory_db,
            real_service,
            description="车辆经过画面",
            tags=["vehicle_movement"],
            duration_seconds=10.0,
            file_name="a.mp4",
        )
        b_id = _ingest(
            memory_db,
            real_service,
            description="车辆检修画面",
            tags=["person_activity"],
            duration_seconds=120.0,
            file_name="b.mp4",
        )
        by_tag = _search(memory_db, real_service, "车辆", tags=["vehicle_movement"])
        assert [r.annotation_id for r in by_tag] == [a_id]
        by_duration = _search(memory_db, real_service, "车辆", min_duration=60)
        assert [r.annotation_id for r in by_duration] == [b_id]

    def test_short_query_skips_fts_route_but_vector_still_hits(self, memory_db, real_service):
        """trigram 查询词需 ≥3 字符：更短时关键词路空召回，向量路不受影响。"""
        record_id = _ingest(memory_db, real_service, description="夜间有车辆经过", tags=[])
        results = _search(memory_db, real_service, "车辆")
        assert [r.annotation_id for r in results] == [record_id]
        assert tuple(results[0].sources) == ("vector",)

    def test_real_search_with_segments_returns_time_range(self, memory_db, real_service):
        _ingest(
            memory_db, real_service, description="夜间监控画面", tags=[], segments=_TWO_SEGMENTS
        )
        results = _search(memory_db, real_service, "车辆驶入")
        segment_hits = [r for r in results if r.granularity == GRANULARITY_SEGMENT]
        assert segment_hits and segment_hits[0].segment_index == 0
        assert segment_hits[0].start_seconds == pytest.approx(0.0)
        assert segment_hits[0].end_seconds == pytest.approx(5.0)
        assert segment_hits[0].segment_description == "车辆驶入画面"


# -- 接缝 3：FastAPI TestClient ----------------------------------------


@pytest.fixture
def file_db(monkeypatch, tmp_path):
    """把后端数据库切换到临时文件库，返回 session 工厂。"""
    db_path = tmp_path / "test_hybrid_search.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", factory)
    db_module.init_db()
    yield factory
    engine.dispose()


@pytest.fixture
def web_client(file_db):
    """TestClient + 假知识库服务（假嵌入器 + 假向量存储 + 假 FTS 存储）。"""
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

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_knowledge_service] = lambda: service
    try:
        yield TestClient(app), service
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_knowledge_service, None)


class TestSearchEndpointContract:
    @pytest.mark.parametrize(
        ("arguments", "_code", "message"),
        INVALID_QUERY_CASES,
    )
    def test_invalid_query_matrix_uses_shared_domain_errors(
        self, web_client, arguments, _code, message
    ):
        client, _ = web_client
        params = dict(arguments)
        params["q"] = params.pop("query")

        response = client.get("/api/search", params=params)

        assert response.status_code == 422
        assert response.json() == {"detail": message}

    @pytest.mark.parametrize(("arguments", "_expected"), VALID_QUERY_CASES)
    def test_valid_query_matrix_uses_shared_boundaries(self, web_client, arguments, _expected):
        client, _ = web_client
        params = dict(arguments)
        params["q"] = params.pop("query")

        response = client.get("/api/search", params=params)

        assert response.status_code == 200

    def test_response_keeps_original_query_text_for_backward_compatibility(self, web_client):
        client, _ = web_client

        response = client.get("/api/search", params={"q": "  车辆  "})

        assert response.status_code == 200
        assert response.json()["query"] == "  车辆  "

    def test_response_includes_sources_and_segment_fields(self, file_db, web_client):
        client, _ = web_client
        record_id = _seed_record(
            file_db, description="夜间监控画面", tags=[], segments=_TWO_SEGMENTS
        )
        assert client.post(f"/api/knowledge/ingest/{record_id}").status_code == 200

        response = client.get("/api/search", params={"q": "车辆"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] >= 1
        for item in payload["results"]:
            assert "sources" in item and item["sources"]
            assert "start_seconds" in item
            assert "end_seconds" in item
            assert "segment_description" in item
        segment_items = [i for i in payload["results"] if i["granularity"] == "segment"]
        assert segment_items and segment_items[0]["segment_index"] == 0
        assert segment_items[0]["start_seconds"] == pytest.approx(0.0)
        assert segment_items[0]["end_seconds"] == pytest.approx(5.0)
        assert segment_items[0]["segment_description"] == "车辆驶入画面"

    def test_tag_and_duration_filters_via_query_params(self, file_db, web_client):
        client, _ = web_client
        a_id = _seed_record(
            file_db,
            description="车辆经过",
            tags=["vehicle_movement"],
            duration_seconds=10.0,
            file_name="a.mp4",
        )
        b_id = _seed_record(
            file_db,
            description="车辆检修",
            tags=["person_activity"],
            duration_seconds=120.0,
            file_name="b.mp4",
        )
        assert client.post(f"/api/knowledge/ingest/{a_id}").status_code == 200
        assert client.post(f"/api/knowledge/ingest/{b_id}").status_code == 200

        by_tag = client.get(
            "/api/search", params={"q": "车辆", "tags": ["vehicle_movement"]}
        ).json()
        assert [i["annotation_id"] for i in by_tag["results"]] == [a_id]

        by_duration = client.get("/api/search", params={"q": "车辆", "min_duration": 60}).json()
        assert [i["annotation_id"] for i in by_duration["results"]] == [b_id]

    def test_granularity_preference_param(self, file_db, web_client):
        client, _ = web_client
        record_id = _seed_record(
            file_db, description="夜间监控画面", tags=[], segments=_TWO_SEGMENTS
        )
        assert client.post(f"/api/knowledge/ingest/{record_id}").status_code == 200

        segment_only = client.get(
            "/api/search", params={"q": "车辆", "granularity": "segment"}
        ).json()
        assert segment_only["results"]
        assert all(i["granularity"] == "segment" for i in segment_only["results"])

    def test_invalid_granularity_rejected(self, file_db, web_client):
        client, _ = web_client
        response = client.get("/api/search", params={"q": "车辆", "granularity": "foo"})
        assert response.status_code == 422

    def test_embedder_down_returns_fts_only_200(self, file_db, web_client):
        client, service = web_client
        record_id = _seed_record(file_db, description="夜间有车辆经过", tags=[])
        assert client.post(f"/api/knowledge/ingest/{record_id}").status_code == 200
        service._embedder.fail = True
        response = client.get("/api/search", params={"q": "车辆经过"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] == 1
        assert payload["results"][0]["sources"] == ["fts"]
        assert payload["library_empty"] is False
        assert payload["degraded"] is True

    def test_fts_route_failure_returns_503(self, file_db, web_client):
        client, service = web_client
        record_id = _seed_record(file_db, description="夜间有车辆经过", tags=[])
        assert client.post(f"/api/knowledge/ingest/{record_id}").status_code == 200
        service._fts_store.fail_query = True
        response = client.get("/api/search", params={"q": "车辆经过"})
        assert response.status_code == 503


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
