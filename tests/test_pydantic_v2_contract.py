"""Public contracts preserved while migrating production models to Pydantic V2 APIs."""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from typing import Any

import pytest
from pydantic import ValidationError

from src.video_agent.models.schemas import AnnotationResult, TagEnum, VideoAnnotation
from web.backend.app import app
from web.backend.models import Setting, Tag, Task, VideoAnnotationRecord
from web.backend.schemas import (
    SettingResponse,
    TagResponse,
    TaskResponse,
    VideoAnnotationResponse,
)


@pytest.mark.parametrize(
    "module_name",
    ["web.backend.schemas", "src.video_agent.models.schemas"],
)
def test_schema_import_has_no_pydantic_v2_deprecation_warnings(module_name: str) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::pydantic.warnings.PydanticDeprecatedSince20",
            "-c",
            f"import {module_name}",
        ],
        capture_output=True,
        check=False,
        text=True,
    )

    assert result.returncode == 0, result.stderr


def _valid_annotation(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "file_path": "camera-01.mp4",
        "description": "A person crosses the monitored area.",
        "tags": [TagEnum.DAILY_ACTIVITY],
        "duration_seconds": 12.5,
    }
    payload.update(overrides)
    return payload


def test_domain_models_preserve_defaults_errors_and_serialization() -> None:
    annotation = VideoAnnotation.model_validate(_valid_annotation(segments=None))

    assert annotation.model_dump(mode="json")["segments"] == []
    assert annotation.model_dump(mode="json")["tags"] == ["daily_activity"]

    with pytest.raises(ValidationError) as missing:
        VideoAnnotation.model_validate(_valid_annotation(file_path=None))
    assert missing.value.errors()[0]["loc"] == ("file_path",)

    with pytest.raises(ValidationError) as invalid:
        VideoAnnotation.model_validate(
            _valid_annotation(
                tags=[
                    TagEnum.DAILY_ACTIVITY,
                    TagEnum.SOCIAL_GATHERING,
                    TagEnum.VEHICLE_MOVEMENT,
                ]
            )
        )
    assert invalid.value.errors()[0]["loc"] == ("tags",)


def test_annotation_result_preserves_cross_field_count_correction() -> None:
    result = AnnotationResult.model_validate(
        {
            "total_videos_processed": 1,
            "successful_annotations": 0,
            "failed_annotations": 1,
            "annotations": [_valid_annotation()],
            "processing_start_time": datetime(2026, 8, 20, 10, 0, 0),
        }
    )

    assert result.successful_annotations == 1
    assert result.failed_annotations == 0


def test_abnormal_annotation_rejects_non_abnormal_tag() -> None:
    with pytest.raises(ValidationError) as invalid:
        VideoAnnotation.model_validate(
            _valid_annotation(is_abnormal=True, tags=[TagEnum.DAILY_ACTIVITY])
        )

    assert invalid.value.errors()[0]["loc"] == ()
    assert "only allowed tag is 'abnormal_video'" in invalid.value.errors()[0]["msg"]


def test_annotation_result_rejects_more_successes_than_total() -> None:
    with pytest.raises(ValidationError) as invalid:
        AnnotationResult.model_validate(
            {
                "total_videos_processed": 0,
                "successful_annotations": 0,
                "failed_annotations": 0,
                "annotations": [_valid_annotation()],
                "processing_start_time": datetime(2026, 8, 20, 10, 0, 0),
            }
        )

    assert invalid.value.errors()[0]["loc"] == ()
    assert "exceeds total_videos_processed" in invalid.value.errors()[0]["msg"]


def test_response_models_read_orm_attributes_and_keep_json_shape(db_session) -> None:
    task = Task(name="Pydantic V2 contract")
    tag = Tag(name="日常", value="daily")
    setting = Setting(key="provider", value="default")
    task.video_annotations.append(
        VideoAnnotationRecord(
            file_path="camera-01.mp4",
            file_name="camera-01.mp4",
            segments=None,
            keyframes=None,
        )
    )
    db_session.add_all([task, tag, setting])
    db_session.commit()

    task_payload = TaskResponse.model_validate(task).model_dump(mode="json")
    tag_payload = TagResponse.model_validate(tag).model_dump(mode="json")
    setting_payload = SettingResponse.model_validate(setting).model_dump(mode="json")
    annotation_payload = VideoAnnotationResponse.model_validate(
        task.video_annotations[0]
    ).model_dump(mode="json")

    assert task_payload["name"] == "Pydantic V2 contract"
    assert tag_payload["value"] == "daily"
    assert setting_payload["key"] == "provider"
    assert annotation_payload["segments"] == []
    assert annotation_payload["keyframes"] == []


def test_openapi_schema_keeps_frontend_consumed_task_shapes() -> None:
    schemas = app.openapi()["components"]["schemas"]

    assert schemas["TaskCreate"]["properties"]["max_workers"]["default"] == 5
    assert schemas["TaskCreate"]["required"] == ["name"]
    assert {
        "id",
        "name",
        "status",
        "total_videos",
        "processed_videos",
        "max_workers",
        "progress",
    } <= schemas["TaskResponse"]["properties"].keys()
