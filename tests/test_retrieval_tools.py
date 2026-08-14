"""Retrieval-tool thin-wrapper tests: REST-consistent search and re-ingest."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from web.backend.database import Base
from web.backend.models import Task, VideoAnnotationRecord
from web.backend.services.agent import RetrievalToolSet
from web.backend.services.knowledge.fts_store import FTSError
from web.backend.services.knowledge.service import (
    INGEST_INDEXED,
    IngestOutcome,
    SearchResult,
)
from web.backend.services.knowledge.vector_store import (
    GRANULARITY_SEGMENT,
    GRANULARITY_VIDEO,
)


@pytest.fixture
def db_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine)
    db = factory()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


class FakeKnowledgeService:
    """Deterministic knowledge-base replacement recording every call."""

    def __init__(self, results=None):
        self._results = list(results or [])
        self.search_calls = []
        self.ingested_ids = []

    def search(
        self,
        db,
        query,
        limit=10,
        tags=None,
        min_duration=None,
        max_duration=None,
        granularity=None,
    ):
        self.search_calls.append(
            {
                "db": db,
                "query": query,
                "limit": limit,
                "tags": tags,
                "min_duration": min_duration,
                "max_duration": max_duration,
                "granularity": granularity,
            }
        )
        return list(self._results)

    def ingest_annotation(self, db, record):
        self.ingested_ids.append(record.id)
        record.indexed = True
        return IngestOutcome(record.id, INGEST_INDEXED)


def test_search_videos_passes_hybrid_search_parameters(db_session) -> None:
    fake = FakeKnowledgeService()
    toolset = RetrievalToolSet(db_session, knowledge_service=fake)

    result = toolset.execute(
        "search_videos",
        {
            "query": "夜间车流",
            "limit": 8,
            "tags": ["夜间"],
            "min_duration": 5,
            "max_duration": 120,
            "granularity": "segment",
        },
    )

    assert result["ok"] is True
    call = fake.search_calls[0]
    assert call["query"] == "夜间车流"
    assert call["limit"] == 8
    assert call["tags"] == ["夜间"]
    assert call["min_duration"] == 5
    assert call["max_duration"] == 120
    assert call["granularity"] == "segment"
    assert result["data"] == {"query": "夜间车流", "total": 0, "results": []}


def test_search_videos_shapes_results_with_citations(db_session) -> None:
    fake = FakeKnowledgeService(
        results=[
            SearchResult(
                annotation_id=12,
                file_name="night.mp4",
                granularity=GRANULARITY_SEGMENT,
                relevance=0.82,
                segment_index=2,
                start_seconds=12.5,
                end_seconds=18.5,
                segment_description="夜间车流驶过路口",
                sources=("vector", "fts"),
            ),
            SearchResult(
                annotation_id=12,
                file_name="night.mp4",
                granularity=GRANULARITY_VIDEO,
                relevance=0.4,
                sources=("fts",),
            ),
        ]
    )
    toolset = RetrievalToolSet(db_session, knowledge_service=fake)

    result = toolset.execute("search_videos", {"query": "夜间车流"})

    assert result["ok"] is True
    data = result["data"]
    assert data["total"] == 2
    assert data["results"][0] == {
        "citation": 1,
        "annotation_id": 12,
        "file_name": "night.mp4",
        "granularity": "segment",
        "relevance": 0.82,
        "segment_index": 2,
        "start_seconds": 12.5,
        "end_seconds": 18.5,
        "segment_description": "夜间车流驶过路口",
        "sources": ["vector", "fts"],
    }
    assert data["results"][1]["citation"] == 2
    assert data["results"][1]["start_seconds"] is None
    assert data["results"][1]["sources"] == ["fts"]


def test_search_videos_uses_independent_sessions_for_parallel_calls(db_session) -> None:
    barrier = Barrier(2)

    class ConcurrentKnowledgeService(FakeKnowledgeService):
        def search(self, db, query, limit=10, **filters):
            self.search_calls.append({"db": db, "query": query})
            barrier.wait(timeout=1)
            return []

    fake = ConcurrentKnowledgeService()
    factory = sessionmaker(bind=db_session.get_bind())
    toolset = RetrievalToolSet(
        db_session,
        knowledge_service=fake,
        session_factory=factory,
    )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda query: toolset.execute("search_videos", {"query": query}),
                ["夜间车流", "监控人员"],
            )
        )

    assert all(result["ok"] for result in results)
    sessions = [call["db"] for call in fake.search_calls]
    assert len({id(session) for session in sessions}) == 2
    assert all(session is not db_session for session in sessions)


def test_search_videos_blank_query_is_chinese(db_session) -> None:
    toolset = RetrievalToolSet(db_session, knowledge_service=FakeKnowledgeService())

    result = toolset.execute("search_videos", {"query": "  "})

    assert result == {"ok": False, "error": "检索需要提供 query（查询文本）。"}


def test_search_videos_invalid_limit_is_chinese(db_session) -> None:
    toolset = RetrievalToolSet(db_session, knowledge_service=FakeKnowledgeService())

    result = toolset.execute("search_videos", {"query": "夜间车流", "limit": 0})

    assert result == {"ok": False, "error": "limit 必须是 1 到 20 之间的整数。"}


def test_search_videos_knowledge_unavailable_is_chinese(db_session) -> None:
    class BrokenKnowledgeService(FakeKnowledgeService):
        def search(self, db, query, limit=10, **filters):
            raise FTSError("fts boom")

    toolset = RetrievalToolSet(
        db_session, knowledge_service=BrokenKnowledgeService()
    )

    result = toolset.execute("search_videos", {"query": "夜间车流"})

    assert result["ok"] is False
    assert "知识库不可用" in result["error"]


def test_reingest_annotation_matches_rest_entry(db_session) -> None:
    task = Task(
        name="测试任务",
        status="completed",
        total_videos=1,
        processed_videos=1,
        successful_videos=1,
        failed_videos=0,
    )
    db_session.add(task)
    db_session.commit()
    record = VideoAnnotationRecord(
        task_id=task.id,
        file_path="x.mp4",
        file_name="x.mp4",
        status="completed",
        description="夜间车流",
        tags=["夜间"],
    )
    db_session.add(record)
    db_session.commit()
    db_session.refresh(record)
    fake = FakeKnowledgeService()
    toolset = RetrievalToolSet(db_session, knowledge_service=fake)

    result = toolset.execute(
        "reingest_annotation", {"annotation_id": record.id}
    )

    assert result["ok"] is True
    assert result["data"] == {
        "annotation_id": record.id,
        "status": "indexed",
        "indexed": True,
        "reason": None,
    }
    assert fake.ingested_ids == [record.id]


def test_reingest_annotation_missing_is_chinese(db_session) -> None:
    toolset = RetrievalToolSet(db_session, knowledge_service=FakeKnowledgeService())

    result = toolset.execute("reingest_annotation", {"annotation_id": 404})

    assert result == {"ok": False, "error": "标注记录 404 不存在。"}


def test_unknown_tool_is_chinese(db_session) -> None:
    toolset = RetrievalToolSet(db_session, knowledge_service=FakeKnowledgeService())

    result = toolset.execute("explode", {})

    assert result == {"ok": False, "error": "未知工具：explode"}
