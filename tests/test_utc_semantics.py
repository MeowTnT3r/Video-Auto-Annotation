"""Public-boundary tests for the project's timezone-aware UTC contract."""

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import text

from src.video_agent.models.schemas import AnnotationResult, TagEnum, VideoAnnotation
from web.backend.models import Task


UTC = timezone.utc


def test_annotation_models_normalize_defaults_and_legacy_values_to_utc() -> None:
    annotation = VideoAnnotation(
        file_path="legacy.mp4",
        description="A person walks through the scene.",
        tags=[TagEnum.DAILY_ACTIVITY],
        processing_timestamp=datetime(2025, 1, 2, 3, 4, 5),
    )
    result = AnnotationResult(
        total_videos_processed=1,
        successful_annotations=1,
        failed_annotations=0,
        annotations=[annotation],
        processing_start_time=datetime(2025, 1, 2, 11, 4, 5, tzinfo=timezone(timedelta(hours=8))),
        processing_end_time=datetime(2025, 1, 2, 3, 5, 5),
    )

    assert annotation.processing_timestamp == datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert VideoAnnotation(
        file_path="new.mp4",
        description="A person walks through the scene.",
        tags=[TagEnum.DAILY_ACTIVITY],
    ).processing_timestamp.utcoffset() == timedelta(0)
    assert result.processing_start_time == datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert result.processing_end_time == datetime(2025, 1, 2, 3, 5, 5, tzinfo=UTC)


def test_mixed_legacy_and_new_task_times_sort_and_round_trip_as_utc(isolated_app) -> None:
    app, session_factory = isolated_app
    engine = session_factory.kw["bind"]

    with TestClient(app) as client:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO tasks ("
                    "name, status, created_at, max_workers, total_videos, "
                    "processed_videos, successful_videos, failed_videos"
                    ") VALUES ("
                    ":name, 'pending', :created_at, 5, 0, 0, 0, 0"
                    ")"
                ),
                {
                    "name": "legacy",
                    "created_at": "2025-01-02 03:04:05.000000",
                },
            )

        db = session_factory()
        try:
            db.add(
                Task(
                    name="new",
                    created_at=datetime(
                        2025, 1, 2, 11, 5, 5, tzinfo=timezone(timedelta(hours=8))
                    ),
                )
            )
            db.commit()
            rows = db.query(Task).order_by(Task.created_at.desc()).all()
        finally:
            db.close()

        response = client.get("/api/tasks")

    assert [row.name for row in rows] == ["new", "legacy"]
    assert rows[0].created_at == datetime(2025, 1, 2, 3, 5, 5, tzinfo=UTC)
    assert rows[1].created_at == datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert response.status_code == 200
    by_name = {item["name"]: item for item in response.json()["tasks"]}
    assert by_name["legacy"]["created_at"].endswith(("Z", "+00:00"))
    assert by_name["new"]["created_at"].endswith(("Z", "+00:00"))
