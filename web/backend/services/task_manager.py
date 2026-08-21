import os
import shutil
import logging
import threading
from pathlib import Path
from typing import List, Optional, Callable, Dict, Any, cast
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait

from sqlalchemy.orm import Session
from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult

from src.video_agent.input_limits import (
    DEFAULT_TASK_MAX_WORKERS,
    validate_annotation_record_content,
    validate_task_max_workers,
    validate_task_name,
)
from src.video_agent.time_utils import utc_now

from ..models import Task, VideoAnnotationRecord, Tag
from ..database import SessionLocal
from .tag_manager import TagManager

import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../../..", "src")))

from src.video_agent.core.video_processor import process_video_file
from src.video_agent.core.fallback_runner import FallbackRunner
from src.video_agent.providers import ProviderError
from src.video_agent.utils.ai_client import AIClientError
from src.video_agent.utils.security_utils import redact_sensitive_text
from .provider_registry import create_fallback_runner, ProviderConfigError
from .knowledge.service import build_knowledge_service
from .keyframe_assets import (
    ExtractedKeyframe,
    KeyframeAssetError,
    PersistedKeyframe,
    StagedAssetDeletion,
    delete_annotation_assets,
    discard_keyframes,
    finalize_pending_deletions,
    persist_keyframes,
    prune_annotation_assets,
    stage_asset_deletion,
)
from .video_input import (
    StagedUpload,
    configured_video_input_policy,
    copy_validated_upload,
    validate_task_video_inputs,
)

logger = logging.getLogger(__name__)

UPLOAD_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data", "uploads"
)


def _redact_runner_error(runner: object | None, error: BaseException | str) -> str:
    """Use runner-owned credentials when available, with a safe generic fallback."""
    redactor = getattr(runner, "redact_error_message", None)
    if callable(redactor):
        try:
            redacted = redactor(error)
            if isinstance(redacted, str):
                return redacted
        except Exception:
            return "Provider operation failed (diagnostic redaction unavailable)"
        return "Provider operation failed (diagnostic redaction unavailable)"
    return redact_sensitive_text(str(error))


def _ensure_upload_dir():
    os.makedirs(UPLOAD_DIR, exist_ok=True)


class TaskStartConflictError(ValueError):
    """A task already owns an execution handle and cannot be started again."""


class TaskManager:

    _running_tasks: Dict[int, bool] = {}
    _task_threads: Dict[int, threading.Thread] = {}
    _lock = threading.Lock()

    @staticmethod
    def create_task(
        db: Session,
        name: str,
        video_paths: Optional[List[str]] = None,
        uploaded_files: Optional[List[StagedUpload]] = None,
        max_workers: int = DEFAULT_TASK_MAX_WORKERS,
    ) -> Task:
        name = validate_task_name(name)
        max_workers = validate_task_max_workers(max_workers)
        input_policy = configured_video_input_policy()
        validated_paths, validated_uploads = validate_task_video_inputs(
            video_paths or [], uploaded_files or [], input_policy
        )
        task = Task(
            name=name,
            status="pending",
            total_videos=0,
            processed_videos=0,
            successful_videos=0,
            failed_videos=0,
            max_workers=max_workers,
        )
        created_upload_dir: Optional[str] = None
        try:
            db.add(task)
            db.flush()

            all_video_paths = list(validated_paths)
            if validated_uploads:
                _ensure_upload_dir()
                created_upload_dir = os.path.join(UPLOAD_DIR, str(task.id))
                os.makedirs(created_upload_dir, exist_ok=False)
                for upload in validated_uploads:
                    dest_path = os.path.join(created_upload_dir, upload.filename)
                    copy_validated_upload(upload, Path(dest_path), input_policy)
                    all_video_paths.append(dest_path)

            for video_path in all_video_paths:
                db.add(
                    VideoAnnotationRecord(
                        task_id=task.id,
                        file_path=video_path,
                        file_name=os.path.basename(video_path),
                        status="pending",
                    )
                )

            task.total_videos = len(all_video_paths)
            db.commit()
            db.refresh(task)
            return task
        except Exception:
            db.rollback()
            if created_upload_dir:
                shutil.rmtree(created_upload_dir, ignore_errors=True)
            raise

    @staticmethod
    def get_task(db: Session, task_id: int) -> Optional[Task]:
        result = db.execute(select(Task).where(Task.id == task_id))
        return result.scalar_one_or_none()

    @staticmethod
    def list_tasks(db: Session, skip: int = 0, limit: int = 50) -> List[Task]:
        result = db.execute(select(Task).order_by(Task.created_at.desc()).offset(skip).limit(limit))
        return list(result.scalars().all())

    @staticmethod
    def delete_task(db: Session, task_id: int) -> bool:
        task = TaskManager.get_task(db, task_id)
        if not task:
            if finalize_pending_deletions("task", task_id):
                return True
            raise ValueError(f"Task with id {task_id} not found")

        if task.status == "processing" or TaskManager.is_task_running(task_id):
            TaskManager.cancel_task(task_id)
            TaskManager._wait_for_task_stop(task_id)
            db.expire_all()
            task = TaskManager.get_task(db, task_id)
            if not task:
                if finalize_pending_deletions("task", task_id):
                    return True
                raise ValueError(f"Task with id {task_id} not found")

        annotations = TaskManager.get_task_annotations(db, task_id)
        staged = stage_asset_deletion(
            (annotation.id for annotation in annotations), "task", task_id
        )
        _delete_with_staged_assets(db, task, staged)

        upload_dir = os.path.join(UPLOAD_DIR, str(task_id))
        if os.path.isdir(upload_dir):
            shutil.rmtree(upload_dir, ignore_errors=True)
        return True

    @staticmethod
    def delete_annotation_record(db: Session, annotation_id: int) -> bool:
        annotation = db.get(VideoAnnotationRecord, annotation_id)
        if not annotation:
            if finalize_pending_deletions("annotation_record", annotation_id):
                return True
            raise ValueError(f"标注记录 {annotation_id} 不存在")

        if annotation.indexed:
            build_knowledge_service(db).invalidate_annotation(db, annotation)
        staged = stage_asset_deletion([annotation_id], "annotation_record", annotation_id)
        _delete_with_staged_assets(db, annotation, staged)
        return True

    @staticmethod
    def start_task(
        task_id: int,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        *,
        db: Optional[Session] = None,
    ) -> bool:
        task_db = db or SessionLocal()
        owns_session = db is None
        try:
            with TaskManager._lock:
                if task_id in TaskManager._task_threads:
                    raise TaskStartConflictError(f"Task {task_id} is already running")

                task = TaskManager.get_task(task_db, task_id)
                if task is None:
                    raise ValueError(f"Task with id {task_id} not found")
                if task.status != "pending":
                    raise TaskStartConflictError(
                        f"Task {task_id} cannot start from status {task.status}"
                    )

                thread = threading.Thread(
                    target=TaskManager._run_task,
                    args=(task_id, progress_callback),
                    daemon=True,
                )
                previous_started_at = task.started_at
                previous_completed_at = task.completed_at
                task.status = "processing"
                task.started_at = utc_now()
                task.completed_at = None
                try:
                    task_db.commit()
                except Exception:
                    task_db.rollback()
                    raise

                TaskManager._running_tasks[task_id] = True
                TaskManager._task_threads[task_id] = thread
                try:
                    thread.start()
                except Exception:
                    TaskManager._running_tasks.pop(task_id, None)
                    TaskManager._task_threads.pop(task_id, None)
                    task.status = "pending"
                    task.started_at = previous_started_at
                    task.completed_at = previous_completed_at
                    task_db.commit()
                    raise
            return True
        finally:
            if owns_session:
                task_db.close()

    @staticmethod
    def cancel_task(task_id: int) -> bool:
        with TaskManager._lock:
            TaskManager._running_tasks[task_id] = False
        logger.info(f"Task {task_id} cancellation requested")
        return True

    @staticmethod
    def _wait_for_task_stop(task_id: int) -> None:
        with TaskManager._lock:
            thread = TaskManager._task_threads.get(task_id)
        if thread is not None and thread is not threading.current_thread():
            thread.join()

    @staticmethod
    def is_task_running(task_id: int) -> bool:
        with TaskManager._lock:
            return task_id in TaskManager._task_threads

    @staticmethod
    def retry_failed(db: Session, task_id: int) -> Task:
        task = TaskManager.get_task(db, task_id)
        if not task:
            raise ValueError(f"Task with id {task_id} not found")

        if TaskManager.is_task_running(task_id):
            raise ValueError(f"Task {task_id} is currently running, cannot retry")

        failed_records = (
            db.execute(
                select(VideoAnnotationRecord).where(
                    VideoAnnotationRecord.task_id == task_id,
                    VideoAnnotationRecord.status == "failed",
                )
            )
            .scalars()
            .all()
        )

        if not failed_records:
            raise ValueError(f"No failed videos found in task {task_id}")

        for record in failed_records:
            delete_annotation_assets(record.id)
            record.status = "pending"
            record.error_message = None
            record.description = None
            record.tags = []
            record.confidence_scores = None
            record.segments = []
            record.keyframes = []

        task.status = "pending"
        task.processed_videos = task.successful_videos
        task.failed_videos = 0
        task.current_video = None
        db.commit()
        db.refresh(task)
        return task

    @staticmethod
    def get_task_annotations(db: Session, task_id: int) -> List[VideoAnnotationRecord]:
        result = db.execute(
            select(VideoAnnotationRecord)
            .where(VideoAnnotationRecord.task_id == task_id)
            .order_by(VideoAnnotationRecord.id.asc())
        )
        return list(result.scalars().all())

    @staticmethod
    def _run_task(
        task_id: int,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        db: Session = SessionLocal()
        runner: Optional[FallbackRunner] = None
        try:
            task = TaskManager.get_task(db, task_id)
            if not task:
                logger.error(f"Task {task_id} not found")
                return

            task.status = "processing"
            task.started_at = utc_now()
            db.commit()

            _notify(
                progress_callback,
                {
                    "task_id": task_id,
                    "status": "processing",
                    "total_videos": task.total_videos,
                    "processed_videos": task.processed_videos,
                    "successful_videos": task.successful_videos,
                    "failed_videos": task.failed_videos,
                    "progress": 0.0,
                    "message": "Task started",
                },
            )

            active_tags = TagManager.get_active_tag_values(db)

            # 配置一律经 ProviderRegistry 从 Setting 表读取（ADR-0002）；
            # 降级链由 FallbackRunner 承载，降级事件经现有进度通道通知（工单 05）
            try:
                runner = create_fallback_runner(
                    db, on_fallback=_build_fallback_notifier(progress_callback, task_id)
                )
            except ProviderConfigError as e:
                safe_error = redact_sensitive_text(str(e))
                logger.error("Provider not configured: %s", safe_error)
                task.status = "failed"
                db.commit()
                _notify(
                    progress_callback,
                    {
                        "task_id": task_id,
                        "status": "failed",
                        "message": f"Provider 未配置或配置无效: {safe_error}",
                    },
                )
                return

            pending_records = (
                db.execute(
                    select(VideoAnnotationRecord).where(
                        VideoAnnotationRecord.task_id == task_id,
                        VideoAnnotationRecord.status == "pending",
                    )
                )
                .scalars()
                .all()
            )

            max_workers = validate_task_max_workers(task.max_workers)

            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                pending = iter((record.id, record.file_path) for record in pending_records)
                future_to_record: Dict[Future[Dict[str, Any]], int] = {}

                def submit_until_full() -> None:
                    while len(future_to_record) < max_workers:
                        with TaskManager._lock:
                            if not TaskManager._running_tasks.get(task_id, False):
                                return
                            try:
                                record_id, file_path = next(pending)
                            except StopIteration:
                                return
                            future = executor.submit(
                                TaskManager._process_single_video,
                                record_id,
                                file_path,
                                runner,
                                active_tags,
                                progress_callback,
                            )
                        future_to_record[future] = record_id

                submit_until_full()
                while future_to_record:
                    if not TaskManager._running_tasks.get(task_id, False):
                        for queued_future in future_to_record:
                            queued_future.cancel()
                    completed, _ = wait(future_to_record, return_when=FIRST_COMPLETED)
                    for future in completed:
                        record_id = future_to_record.pop(future)
                        if future.cancelled():
                            continue
                        cancelled_during_processing = not TaskManager._running_tasks.get(
                            task_id, False
                        )

                        if cancelled_during_processing:
                            try:
                                result_data = future.result()
                            except Exception:
                                # The worker already cleaned temporary assets in its finally path.
                                pass
                            else:
                                _cleanup_processing_temp(result_data)
                            db.execute(
                                update(VideoAnnotationRecord)
                                .where(
                                    VideoAnnotationRecord.id == record_id,
                                    VideoAnnotationRecord.status == "processing",
                                )
                                .values(status="pending")
                            )
                            db.commit()
                            logger.info(
                                "Task %s cancelled; discarded in-flight result for record %s",
                                task_id,
                                record_id,
                            )
                            continue

                        try:
                            result_data = future.result()
                            TaskManager._update_record_success(db, record_id, result_data)
                        except Exception as e:
                            safe_error = _redact_runner_error(runner, e)
                            logger.error(
                                "Error processing video record %s: %s", record_id, safe_error
                            )
                            TaskManager._update_record_failed(db, record_id, safe_error)

                        TaskManager._update_task_progress(db, task_id, progress_callback)
                    submit_until_full()

            cancelled = not TaskManager._running_tasks.get(task_id, False)
            task = TaskManager.get_task(db, task_id)
            if task:
                if cancelled:
                    task.status = "cancelled"
                elif task.failed_videos > 0 and task.successful_videos > 0:
                    task.status = "partial"
                elif task.failed_videos > 0 and task.successful_videos == 0:
                    task.status = "failed"
                else:
                    task.status = "completed"
                task.completed_at = utc_now()
                db.commit()

            # 入库在任务状态落定之后执行（P1 工单 03）；失败只记日志。
            # 有意覆盖全部落定状态（含 cancelled/partial/failed）：只要存在
            # 已完成标注记录就值得入库，入库自身跳过异常/无描述记录，
            # 失败隔离保证不改变任务状态；重跑任务不会产生重复索引（幂等）
            _ingest_task_knowledge(db, task_id)

            _notify(
                progress_callback,
                {
                    "task_id": task_id,
                    "status": task.status if task else "unknown",
                    "message": f"Task {'cancelled' if cancelled else 'completed'}",
                },
            )

        except Exception as e:
            safe_error = _redact_runner_error(runner, e)
            logger.error("Task %s execution error: %s", task_id, safe_error)
            try:
                task = TaskManager.get_task(db, task_id)
                if task:
                    task.status = "failed"
                    task.completed_at = utc_now()
                    db.commit()
            except Exception:
                pass
            _notify(
                progress_callback,
                {
                    "task_id": task_id,
                    "status": "failed",
                    "message": safe_error,
                },
            )
        finally:
            with TaskManager._lock:
                TaskManager._running_tasks.pop(task_id, None)
                TaskManager._task_threads.pop(task_id, None)
            db.close()

    @staticmethod
    def _process_single_video(
        record_id: int,
        file_path: str,
        runner: FallbackRunner,
        active_tags: List[str],
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        db: Session = SessionLocal()
        video_data: Dict[str, Any] = {}
        handed_off = False
        try:
            db.execute(
                update(VideoAnnotationRecord)
                .where(VideoAnnotationRecord.id == record_id)
                .values(status="processing")
            )
            db.commit()

            video_data = process_video_file(file_path)

            try:
                # 主 Provider 重试耗尽后按降级链切换；全链失败时抛
                # FallbackChainError，聚合各 Provider 失败摘要写入 error_message
                ai_result = runner.analyze_video(
                    video_data,
                    predefined_tags=active_tags,
                )
            except (AIClientError, ProviderError) as e:
                error_str = _redact_runner_error(runner, e)
                if "retry" in error_str.lower() or "retries" in error_str.lower():
                    _notify(
                        progress_callback,
                        {
                            "task_id": db.execute(
                                select(VideoAnnotationRecord.task_id).where(
                                    VideoAnnotationRecord.id == record_id
                                )
                            ).scalar(),
                            "status": "processing",
                            "message": f"AI 分析失败，正在自动重试: {error_str[:100]}",
                        },
                    )
                raise

            result = {
                "description": ai_result.get("description", ""),
                "tags": ai_result.get("tags", []),
                "duration_seconds": video_data.get("duration_seconds"),
                "is_abnormal": video_data.get("is_abnormal", False),
                "abnormality_reason": video_data.get("abnormality_reason"),
                "confidence_scores": ai_result.get("confidence_scores"),
                "segments": ai_result.get("segments", []),
                "keyframes": video_data.get("keyframes", []),
                "temp_dir": video_data.get("temp_dir"),
                # 多 Provider 降级链上的产出来源标识（单 Provider 时为 None）
                "provider_name": ai_result.get("provider_name"),
            }
            description, tags, segments = validate_annotation_record_content(
                result["description"],
                result["tags"],
                result["segments"],
                duration_seconds=result["duration_seconds"],
            )
            result["description"] = description
            result["tags"] = tags
            result["segments"] = segments

            handed_off = True
            return result

        except Exception as e:
            logger.error(
                "Error in _process_single_video for record %s: %s",
                record_id,
                _redact_runner_error(runner, e),
            )
            raise
        finally:
            if not handed_off:
                _cleanup_processing_temp(video_data)
            db.close()

    @staticmethod
    def _update_record_success(db: Session, record_id: int, result_data: Dict[str, Any]):
        persisted_keyframes: List[PersistedKeyframe] = []
        try:
            description, tags, segments = validate_annotation_record_content(
                result_data.get("description"),
                result_data.get("tags", []),
                result_data.get("segments", []),
                duration_seconds=result_data.get("duration_seconds"),
            )
            raw_keyframes = cast(List[ExtractedKeyframe], result_data.get("keyframes", []))
            persisted_keyframes = persist_keyframes(record_id, raw_keyframes)
            update_result = cast(
                CursorResult[Any],
                db.execute(
                    update(VideoAnnotationRecord)
                    .where(VideoAnnotationRecord.id == record_id)
                    .values(
                        status="completed",
                        description=description,
                        tags=tags,
                        duration_seconds=result_data.get("duration_seconds"),
                        is_abnormal=result_data.get("is_abnormal", False),
                        abnormality_reason=result_data.get("abnormality_reason"),
                        confidence_scores=result_data.get("confidence_scores"),
                        segments=segments,
                        keyframes=persisted_keyframes,
                        provider_name=result_data.get("provider_name"),
                        processing_timestamp=utc_now(),
                    )
                ),
            )
            if update_result.rowcount != 1:
                raise KeyframeAssetError(f"标注记录 {record_id} 不存在，拒绝保留缩略图")
            db.commit()
        except Exception:
            db.rollback()
            discard_keyframes(record_id, persisted_keyframes)
            raise
        finally:
            _cleanup_processing_temp(result_data)

        try:
            prune_annotation_assets(record_id, persisted_keyframes)
        except OSError as error:
            logger.error(
                f"Record {record_id} persisted but stale thumbnail cleanup failed: {error}"
            )

    @staticmethod
    def _update_record_failed(db: Session, record_id: int, error_message: str):
        db.execute(
            update(VideoAnnotationRecord)
            .where(VideoAnnotationRecord.id == record_id)
            .values(
                status="failed",
                error_message=error_message,
                processing_timestamp=utc_now(),
            )
        )
        db.commit()

    @staticmethod
    def _update_task_progress(
        db: Session,
        task_id: int,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        task = TaskManager.get_task(db, task_id)
        if not task:
            return

        completed_count = (
            db.execute(
                select(VideoAnnotationRecord).where(
                    VideoAnnotationRecord.task_id == task_id,
                    VideoAnnotationRecord.status == "completed",
                )
            )
            .scalars()
            .all()
        )

        failed_count = (
            db.execute(
                select(VideoAnnotationRecord).where(
                    VideoAnnotationRecord.task_id == task_id,
                    VideoAnnotationRecord.status == "failed",
                )
            )
            .scalars()
            .all()
        )

        processing = (
            db.execute(
                select(VideoAnnotationRecord).where(
                    VideoAnnotationRecord.task_id == task_id,
                    VideoAnnotationRecord.status == "processing",
                )
            )
            .scalars()
            .all()
        )

        task.processed_videos = len(completed_count) + len(failed_count)
        task.successful_videos = len(completed_count)
        task.failed_videos = len(failed_count)
        if processing:
            task.current_video = processing[0].file_name
        else:
            pending = (
                db.execute(
                    select(VideoAnnotationRecord).where(
                        VideoAnnotationRecord.task_id == task_id,
                        VideoAnnotationRecord.status == "pending",
                    )
                )
                .scalars()
                .first()
            )
            task.current_video = pending.file_name if pending else None
        db.commit()

        progress = 0.0
        if task.total_videos > 0:
            progress = round((task.processed_videos / task.total_videos) * 100, 1)

        _notify(
            progress_callback,
            {
                "task_id": task_id,
                "status": "processing",
                "current_video": task.current_video,
                "processed_videos": task.processed_videos,
                "total_videos": task.total_videos,
                "successful_videos": task.successful_videos,
                "failed_videos": task.failed_videos,
                "progress": progress,
            },
        )


def _notify(
    callback: Optional[Callable[[Dict[str, Any]], None]],
    data: Dict[str, Any],
):
    if callback:
        try:
            callback(data)
        except Exception as e:
            logger.error("Progress callback error: %s", redact_sensitive_text(str(e)))


def _cleanup_processing_temp(result_data: Dict[str, Any]) -> None:
    temp_dir = result_data.get("temp_dir")
    if temp_dir:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _delete_with_staged_assets(db: Session, entity: Any, staged: StagedAssetDeletion) -> None:
    """Keep database deletion and reversible asset staging in one transaction shape."""

    try:
        db.delete(entity)
        db.commit()
    except Exception:
        db.rollback()
        staged.rollback()
        raise
    staged.finalize()


def _ingest_task_knowledge(db: Session, task_id: int) -> None:
    """
    任务状态落定后自动批量入库（P1 工单 03）：该任务内未入库的已完成
    标注记录经知识库服务双粒度入库。失败隔离：任何异常（知识库服务组装
    失败、嵌入/存储故障）只记日志，不回写任务状态、不经任务进度通道报错。
    """
    try:
        service = build_knowledge_service(db)
        service.ingest_task(db, task_id)
    except Exception as e:
        logger.error(
            "Task %s auto-ingest failed: %s",
            task_id,
            redact_sensitive_text(str(e)),
        )


def _build_fallback_notifier(
    progress_callback: Optional[Callable[[Dict[str, Any]], None]],
    task_id: int,
) -> Callable[[Dict[str, Any]], None]:
    """
    构造降级事件通知器（工单 05）：把 FallbackRunner 的降级事件
    包装为任务进度消息，经现有 WebSocket 通道推送给前端。
    """

    def notify(event: Dict[str, Any]):
        from_provider = event.get("from_provider")
        to_provider = event.get("to_provider")
        _notify(
            progress_callback,
            {
                "task_id": task_id,
                "status": "processing",
                "event": event.get("event"),
                "from_provider": from_provider,
                "to_provider": to_provider,
                "message": (
                    f"Provider '{from_provider}' 重试耗尽，" f"已降级到 '{to_provider}' 继续分析"
                ),
            },
        )

    return notify


task_manager = TaskManager()
