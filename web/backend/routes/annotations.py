import json
import logging
from datetime import datetime
from typing import List

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import select

from src.video_agent.input_limits import (
    DomainInputValidationError,
    validate_annotation_record_content,
)

from ..database import get_db
from ..models import Task, VideoAnnotationRecord
from ..schemas import (
    VideoAnnotationResponse,
    AnnotationExportResponse,
    AnnotationUpdateRequest,
    MessageResponse,
)
from ..services.knowledge.embedder import EmbedderError
from ..services.knowledge.fts_store import FTSError
from ..services.knowledge.vector_store import VectorStoreError
from ..services.task_manager import TaskManager
from ..services.keyframe_assets import KeyframeAssetError, resolve_thumbnail
from .knowledge import get_knowledge_service
from ..services.knowledge.service import KnowledgeService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/annotations", tags=["Annotations"])


@router.get("/task/{task_id}", response_model=List[VideoAnnotationResponse])
def get_task_annotations(
    task_id: int,
    db: Session = Depends(get_db),
):
    task = TaskManager.get_task(db, task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task with id {task_id} not found")

    annotations = TaskManager.get_task_annotations(db, task_id)
    return [VideoAnnotationResponse.model_validate(a) for a in annotations]


@router.get("/task/{task_id}/summary", response_model=AnnotationExportResponse)
def get_task_annotation_summary(
    task_id: int,
    db: Session = Depends(get_db),
):
    task = TaskManager.get_task(db, task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task with id {task_id} not found")

    annotations = TaskManager.get_task_annotations(db, task_id)
    annotation_responses = [VideoAnnotationResponse.model_validate(a) for a in annotations]

    successful = sum(1 for a in annotations if a.status == "completed" and not a.is_abnormal)
    failed = sum(1 for a in annotations if a.status == "failed")

    return AnnotationExportResponse(
        task_id=task.id,
        task_name=task.name,
        total_videos_processed=task.total_videos,
        successful_annotations=successful,
        failed_annotations=failed,
        annotations=annotation_responses,
        processing_start_time=task.started_at,
        processing_end_time=task.completed_at,
        export_timestamp=datetime.utcnow(),
    )


@router.get("/task/{task_id}/download")
def download_task_annotations(
    task_id: int,
    db: Session = Depends(get_db),
):
    task = TaskManager.get_task(db, task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task with id {task_id} not found")

    annotations = TaskManager.get_task_annotations(db, task_id)

    successful = sum(1 for a in annotations if a.status == "completed" and not a.is_abnormal)
    failed = sum(1 for a in annotations if a.status == "failed")

    export_data = {
        "task_id": task.id,
        "task_name": task.name,
        "total_videos_processed": task.total_videos,
        "successful_annotations": successful,
        "failed_annotations": failed,
        "processing_start_time": task.started_at.isoformat() if task.started_at else None,
        "processing_end_time": task.completed_at.isoformat() if task.completed_at else None,
        "annotations": [
            {
                "file_name": a.file_name,
                "file_path": a.file_path,
                "status": a.status,
                "description": a.description,
                "tags": a.tags if a.tags else [],
                "duration_seconds": a.duration_seconds,
                "is_abnormal": a.is_abnormal,
                "abnormality_reason": a.abnormality_reason,
                "confidence_scores": a.confidence_scores,
                "segments": a.segments if a.segments else [],
                "keyframes": a.keyframes if a.keyframes else [],
                "provider_name": a.provider_name,
                "processing_timestamp": (
                    a.processing_timestamp.isoformat() if a.processing_timestamp else None
                ),
                "error_message": a.error_message,
            }
            for a in annotations
        ],
    }

    json_content = json.dumps(export_data, indent=2, ensure_ascii=False, default=str)
    filename = f"annotations_task_{task_id}.json"

    return StreamingResponse(
        iter([json_content]),
        media_type="application/json",
        headers={
            "Content-Disposition": f"attachment; filename={filename}",
        },
    )


@router.get("/video/{annotation_id}", response_model=VideoAnnotationResponse)
def get_single_annotation(
    annotation_id: int,
    db: Session = Depends(get_db),
):
    result = db.execute(
        select(VideoAnnotationRecord).where(VideoAnnotationRecord.id == annotation_id)
    )
    annotation = result.scalar_one_or_none()
    if not annotation:
        raise HTTPException(status_code=404, detail=f"Annotation with id {annotation_id} not found")
    return VideoAnnotationResponse.model_validate(annotation)


@router.get("/video/{annotation_id}/keyframes/{asset_name}", response_class=FileResponse)
def get_keyframe_thumbnail(
    annotation_id: int,
    asset_name: str,
    db: Session = Depends(get_db),
):
    annotation = db.get(VideoAnnotationRecord, annotation_id)
    if not annotation:
        raise HTTPException(status_code=404, detail="标注记录不存在")
    thumbnail = resolve_thumbnail(annotation_id, asset_name, annotation.keyframes)
    if thumbnail is None:
        raise HTTPException(status_code=404, detail="关键帧缩略图不存在")
    return FileResponse(thumbnail, media_type="image/jpeg")


@router.delete("/video/{annotation_id}", response_model=MessageResponse)
def delete_annotation(
    annotation_id: int,
    db: Session = Depends(get_db),
):
    try:
        TaskManager.delete_annotation(db, annotation_id)
        return MessageResponse(message=f"Annotation {annotation_id} deleted", success=True)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except KeyframeAssetError as error:
        raise HTTPException(status_code=500, detail=str(error)) from error


@router.patch("/video/{annotation_id}", response_model=VideoAnnotationResponse)
def update_annotation(
    annotation_id: int,
    payload: AnnotationUpdateRequest,
    db: Session = Depends(get_db),
    service: KnowledgeService = Depends(get_knowledge_service),
):
    """最小标注编辑（P1 工单 05）：部分更新描述/标签/分段。

    写入后该记录的 indexed 标记自动失效，其既有索引条目被清除，
    知识库不再检索到过期内容；前端编辑界面不在本期。
    """
    result = db.execute(
        select(VideoAnnotationRecord).where(VideoAnnotationRecord.id == annotation_id)
    )
    annotation = result.scalar_one_or_none()
    if not annotation:
        raise HTTPException(status_code=404, detail=f"Annotation with id {annotation_id} not found")

    candidate_description = (
        payload.description if payload.description is not None else annotation.description
    )
    candidate_tags = payload.tags if payload.tags is not None else (annotation.tags or [])
    candidate_segments = (
        [segment.model_dump() for segment in payload.segments]
        if payload.segments is not None
        else (annotation.segments or [])
    )
    try:
        description, tags, segments = validate_annotation_record_content(
            candidate_description,
            candidate_tags,
            candidate_segments,
            duration_seconds=annotation.duration_seconds,
        )
    except DomainInputValidationError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    annotation.description = description
    annotation.tags = tags
    annotation.segments = segments

    try:
        service.invalidate_annotation(db, annotation)
    except (EmbedderError, VectorStoreError, FTSError) as e:
        raise HTTPException(status_code=503, detail=f"知识库不可用: {e}") from e
    return VideoAnnotationResponse.model_validate(annotation)
