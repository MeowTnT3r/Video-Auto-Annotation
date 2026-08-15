"""Issue 06: public-boundary tests for bounded domain inputs."""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from src.video_agent.input_limits import (
    MAX_ANNOTATION_RECORD_DESCRIPTION_CHARS,
    MAX_ANNOTATION_RECORD_TAGS,
    MAX_ANNOTATION_RECORD_TAG_TOTAL_CHARS,
    MAX_SEARCH_QUERY_CHARS,
    MAX_SEGMENT_COUNT,
    MAX_SEGMENT_DESCRIPTION_CHARS,
    MAX_SEGMENT_TOTAL_CHARS,
    MAX_TAG_DESCRIPTION_CHARS,
    MAX_TAG_NAME_CHARS,
    MAX_TASK_NAME_CHARS,
    DomainInputValidationError,
    validate_annotation_record_content,
    validate_search_query,
)
from src.video_agent.models.schemas import TagEnum, VideoAnnotation
from web.backend.models import Task, VideoAnnotationRecord
from web.backend.schemas import AnnotationUpdateRequest, TagCreate, TaskCreate
from web.backend.services.agent.retrieval_tools import RetrievalToolSet
from web.backend.services.agent.task_tools import TaskToolSet
from web.backend.services.knowledge.service import INGEST_FAILED, KnowledgeService
from web.backend.routes.knowledge import get_knowledge_service
from tests.test_knowledge_ingest_search import FakeEmbedder, FakeFTSStore, FakeVectorStore


@pytest.fixture
def knowledge_service() -> KnowledgeService:
    return KnowledgeService(FakeEmbedder(), FakeVectorStore(), FakeFTSStore())


@pytest.mark.parametrize(
    ("factory", "field", "limit"),
    [
        (lambda value: TaskCreate(name=value), "name", MAX_TASK_NAME_CHARS),
        (
            lambda value: TagCreate(
                name=value, value="bounded-value", description=None
            ),
            "name",
            MAX_TAG_NAME_CHARS,
        ),
        (
            lambda value: TagCreate(name="bounded-name", value="bounded-value", description=value),
            "description",
            MAX_TAG_DESCRIPTION_CHARS,
        ),
        (
            lambda value: AnnotationUpdateRequest(description=value),
            "description",
            MAX_ANNOTATION_RECORD_DESCRIPTION_CHARS,
        ),
    ],
)
def test_rest_text_fields_accept_boundary_and_reject_blank_or_over_limit(
    factory, field: str, limit: int
) -> None:
    assert getattr(factory("界" * limit), field) == "界" * limit
    with pytest.raises(ValidationError):
        factory("   ")
    with pytest.raises(ValidationError):
        factory("界" * (limit + 1))


def test_search_and_cli_description_use_the_shared_exact_boundary() -> None:
    query = "查" * MAX_SEARCH_QUERY_CHARS
    assert validate_search_query(query) == query
    with pytest.raises(DomainInputValidationError):
        validate_search_query(query + "查")

    description = "界" * MAX_ANNOTATION_RECORD_DESCRIPTION_CHARS
    record = VideoAnnotation(
        file_path="video.mp4",
        description=description,
        tags=[TagEnum.DAILY_ACTIVITY],
        duration_seconds=0.0,
        is_abnormal=False,
        abnormality_reason=None,
        confidence_scores=None,
        segments=[],
    )
    assert record.description == description
    with pytest.raises(ValidationError):
        VideoAnnotation(
            file_path="video.mp4",
            description=description + "界",
            tags=[TagEnum.DAILY_ACTIVITY],
            duration_seconds=0.0,
            is_abnormal=False,
            abnormality_reason=None,
            confidence_scores=None,
            segments=[],
        )


def test_annotation_record_tag_budgets_accept_exact_limits_and_reject_one_more() -> None:
    count_boundary = ["tag"] * MAX_ANNOTATION_RECORD_TAGS
    assert validate_annotation_record_content("有效描述", count_boundary, [])[1] == count_boundary
    with pytest.raises(DomainInputValidationError):
        validate_annotation_record_content("有效描述", count_boundary + ["tag"], [])

    total_boundary = ["t" * 100] * 20 + ["t" * 48]
    assert sum(map(len, total_boundary)) == MAX_ANNOTATION_RECORD_TAG_TOTAL_CHARS
    assert validate_annotation_record_content("有效描述", total_boundary, [])[1] == total_boundary
    with pytest.raises(DomainInputValidationError):
        validate_annotation_record_content("有效描述", ["t" * 100] * 20 + ["t" * 49], [])


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, -0.1])
def test_annotation_segments_reject_non_finite_or_negative_times(value: float) -> None:
    with pytest.raises(DomainInputValidationError):
        validate_annotation_record_content(
            "有效描述",
            [],
            [{"start_seconds": value, "end_seconds": 1.0, "description": "分段"}],
            duration_seconds=10.0,
        )


def test_annotation_segments_enforce_relationship_duration_and_collection_budgets() -> None:
    valid = {
        "start_seconds": 0.0,
        "end_seconds": 10.0,
        "description": "界" * MAX_SEGMENT_DESCRIPTION_CHARS,
    }
    assert validate_annotation_record_content("有效描述", [], [valid], duration_seconds=10.0)[
        2
    ] == [valid]

    invalid_collections = [
        [{**valid, "start_seconds": 5.0, "end_seconds": 4.0}],
        [{**valid, "end_seconds": 10.01}],
        [valid] * (MAX_SEGMENT_COUNT + 1),
        [{**valid, "description": "界" * (MAX_SEGMENT_DESCRIPTION_CHARS + 1)}],
        [
            {"start_seconds": 0.0, "end_seconds": 1.0, "description": "界" * 1000}
            for _ in range(MAX_SEGMENT_TOTAL_CHARS // 1000 + 1)
        ],
    ]
    for segments in invalid_collections:
        with pytest.raises(DomainInputValidationError):
            validate_annotation_record_content("有效描述", [], segments, duration_seconds=10.0)


def test_segment_collection_accepts_exact_count_and_total_text_limits() -> None:
    count_boundary = [
        {"start_seconds": 0.0, "end_seconds": 0.0, "description": "x"}
        for _ in range(MAX_SEGMENT_COUNT)
    ]
    assert (
        len(
            validate_annotation_record_content(
                "有效描述", [], count_boundary, duration_seconds=0.0
            )[2]
        )
        == MAX_SEGMENT_COUNT
    )

    total_boundary = [
        {
            "start_seconds": 0.0,
            "end_seconds": 0.0,
            "description": "x" * MAX_SEGMENT_DESCRIPTION_CHARS,
        }
        for _ in range(MAX_SEGMENT_TOTAL_CHARS // MAX_SEGMENT_DESCRIPTION_CHARS)
    ]
    normalized = validate_annotation_record_content(
        "有效描述", [], total_boundary, duration_seconds=0.0
    )[2]
    assert sum(len(segment["description"]) for segment in normalized) == MAX_SEGMENT_TOTAL_CHARS


def test_knowledge_service_rejects_invalid_record_before_embedding_or_indexing(
    db_session, knowledge_service
) -> None:
    task = Task(name="input-limits")
    db_session.add(task)
    db_session.flush()
    record = VideoAnnotationRecord(
        task_id=task.id,
        file_path="video.mp4",
        file_name="video.mp4",
        status="completed",
        description="界" * (MAX_ANNOTATION_RECORD_DESCRIPTION_CHARS + 1),
        tags=[],
        segments=[],
    )
    db_session.add(record)
    db_session.commit()

    outcome = knowledge_service.ingest_annotation(db_session, record)

    assert outcome.status == INGEST_FAILED
    assert knowledge_service._embedder.seen_texts == []
    assert knowledge_service._vector_store.records == []
    assert knowledge_service._fts_store.records == []


def test_agent_search_and_task_name_over_limits_return_chinese_errors(
    db_session, knowledge_service
) -> None:
    retrieval = RetrievalToolSet(db_session, knowledge_service)
    task_tools = TaskToolSet(db_session)

    search_result = retrieval.execute(
        "search_videos", {"query": "查" * (MAX_SEARCH_QUERY_CHARS + 1)}
    )
    task_result = task_tools.execute(
        "create_task", {"name": "任" * (MAX_TASK_NAME_CHARS + 1), "video_paths": []}
    )

    assert search_result["ok"] is False
    assert "检索文本" in search_result["error"]
    assert knowledge_service._embedder.seen_texts == []
    assert task_result["ok"] is False
    assert "任务名称" in task_result["error"]
    assert db_session.query(Task).count() == 0


def test_rest_rejects_segment_past_video_duration_without_mutation(
    route_client, knowledge_service
) -> None:
    client, session_factory = route_client
    client.app.dependency_overrides[get_knowledge_service] = lambda: knowledge_service
    with session_factory() as db:
        task = Task(name="duration-boundary")
        db.add(task)
        db.flush()
        record = VideoAnnotationRecord(
            task_id=task.id,
            file_path="video.mp4",
            file_name="video.mp4",
            status="completed",
            description="原始描述",
            tags=[],
            duration_seconds=10.0,
            segments=[],
            indexed=True,
        )
        db.add(record)
        db.commit()
        annotation_id = record.id

    response = client.patch(
        f"/api/annotations/video/{annotation_id}",
        json={
            "description": "不得落库的新描述",
            "segments": [
                {
                    "start_seconds": 9.0,
                    "end_seconds": 10.01,
                    "description": "越界分段",
                }
            ],
        },
    )

    assert response.status_code == 422
    with session_factory() as db:
        persisted = db.get(VideoAnnotationRecord, annotation_id)
        assert persisted.description == "原始描述"
        assert persisted.segments == []
        assert persisted.indexed is True
    assert knowledge_service._vector_store.delete_calls == []
    assert knowledge_service._fts_store.delete_calls == []


def test_rest_search_rejects_over_limit_before_retrieval(route_client, knowledge_service) -> None:
    client, _ = route_client
    client.app.dependency_overrides[get_knowledge_service] = lambda: knowledge_service

    response = client.get("/api/search", params={"q": "查" * (MAX_SEARCH_QUERY_CHARS + 1)})

    assert response.status_code == 422
    assert knowledge_service._embedder.seen_texts == []
    assert knowledge_service._fts_store.query_calls == []
