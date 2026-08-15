"""Thin task-engine wrappers exposed as Supervisor tool calls.

Each tool mirrors the existing ``/api/tasks`` REST capability without adding
business logic. Domain failures raised by the engine are translated here into
Chinese explanations so the conversation never surfaces technical error text.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Sequence

from sqlalchemy.orm import Session

from src.video_agent.input_limits import DomainInputValidationError
from src.video_agent.input_limits import MAX_TASK_NAME_CHARS

from ..task_manager import TaskManager
from ..video_input import VideoInputError

logger = logging.getLogger(__name__)


class TaskToolError(Exception):
    """可读的任务工具失败，消息直接面向对话用户展示。"""


@dataclass(frozen=True)
class ToolSpec:
    """One tool exposed to the chat model for function calling."""

    name: str
    description: str
    parameters: dict[str, Any]


_TASK_ID_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"task_id": {"type": "integer", "description": "任务 ID"}},
    "required": ["task_id"],
}

TASK_TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="create_task",
        description=(
            "创建标注任务：给定任务名称与可选的本地视频文件路径列表，" "创建一个待处理任务。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": MAX_TASK_NAME_CHARS,
                    "description": "任务名称",
                },
                "video_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选，本地视频文件路径列表",
                },
                "max_workers": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "description": "可选，并发处理数（默认 5）",
                },
            },
            "required": ["name"],
        },
    ),
    ToolSpec(
        name="get_task",
        description="查询标注任务：返回任务状态与各标注记录的完成状态、描述与标签。",
        parameters=_TASK_ID_SCHEMA,
    ),
    ToolSpec(
        name="retry_task",
        description="重试失败任务：把任务内失败的标注记录重新排队并启动任务。",
        parameters=_TASK_ID_SCHEMA,
    ),
    ToolSpec(
        name="cancel_task",
        description="取消进行中的任务。",
        parameters=_TASK_ID_SCHEMA,
    ),
)


def _parse_task_id(arguments: dict[str, Any]) -> int:
    value = arguments.get("task_id")
    if isinstance(value, bool) or not isinstance(value, int):
        raise TaskToolError("缺少有效的 task_id（任务编号）。")
    return value


def _clip(text: str | None, limit: int = 200) -> str | None:
    if not text:
        return text
    return text if len(text) <= limit else text[:limit] + "…"


def _handle_create(db: Session, arguments: dict[str, Any]) -> dict[str, Any]:
    name = arguments.get("name")
    if not isinstance(name, str) or not name.strip():
        raise TaskToolError("创建任务需要提供任务名称。")

    video_paths = arguments.get("video_paths")
    if video_paths is not None and (
        not isinstance(video_paths, list) or not all(isinstance(path, str) for path in video_paths)
    ):
        raise TaskToolError("video_paths 必须是本地视频文件路径列表。")

    max_workers = arguments.get("max_workers", 5)
    if (
        isinstance(max_workers, bool)
        or not isinstance(max_workers, int)
        or not 1 <= max_workers <= 20
    ):
        raise TaskToolError("max_workers 必须是 1 到 20 之间的整数。")

    task = TaskManager.create_task(
        db,
        name=name.strip(),
        video_paths=video_paths,
        max_workers=max_workers,
    )
    return {
        "ok": True,
        "data": {
            "task_id": task.id,
            "name": task.name,
            "status": task.status,
            "total_videos": task.total_videos,
        },
    }


def _handle_get(db: Session, arguments: dict[str, Any]) -> dict[str, Any]:
    task_id = _parse_task_id(arguments)
    task = TaskManager.get_task(db, task_id)
    if task is None:
        raise TaskToolError(f"任务 {task_id} 不存在。")

    annotations = [
        {
            "id": record.id,
            "file_name": record.file_name,
            "status": record.status,
            "description": _clip(record.description),
            "tags": record.tags or [],
            "error_message": _clip(record.error_message),
        }
        for record in TaskManager.get_task_annotations(db, task_id)
    ]
    return {
        "ok": True,
        "data": {
            "task": {
                "task_id": task.id,
                "name": task.name,
                "status": task.status,
                "total_videos": task.total_videos,
                "processed_videos": task.processed_videos,
                "successful_videos": task.successful_videos,
                "failed_videos": task.failed_videos,
                "current_video": task.current_video,
            },
            "annotations": annotations,
        },
    }


def _handle_retry(db: Session, arguments: dict[str, Any]) -> dict[str, Any]:
    task_id = _parse_task_id(arguments)
    if TaskManager.get_task(db, task_id) is None:
        raise TaskToolError(f"任务 {task_id} 不存在。")
    if TaskManager.is_task_running(task_id):
        raise TaskToolError(f"任务 {task_id} 正在运行，无法重试。")

    try:
        TaskManager.retry_failed(db, task_id)
    except ValueError as error:
        if "No failed videos" in str(error):
            raise TaskToolError(f"任务 {task_id} 没有失败的标注记录，无需重试。") from None
        logger.exception("Task %s retry failed unexpectedly", task_id)
        raise TaskToolError(f"任务 {task_id} 重试失败，请稍后重试。") from None

    # 与 REST /api/tasks/{id}/retry 一致：重排队后自动启动，任务进度仍走 WebSocket。
    if not TaskManager.is_task_running(task_id):
        from ...app import get_progress_callback

        TaskManager.start_task(
            task_id,
            progress_callback=get_progress_callback(task_id),
        )
    return {
        "ok": True,
        "data": {
            "task_id": task_id,
            "message": "失败标注记录已重新排队，任务已启动。",
        },
    }


def _handle_cancel(db: Session, arguments: dict[str, Any]) -> dict[str, Any]:
    task_id = _parse_task_id(arguments)
    if TaskManager.get_task(db, task_id) is None:
        raise TaskToolError(f"任务 {task_id} 不存在。")
    if not TaskManager.is_task_running(task_id):
        raise TaskToolError(f"任务 {task_id} 当前未在运行，无法取消。")

    TaskManager.cancel_task(task_id)
    return {
        "ok": True,
        "data": {"task_id": task_id, "message": "已请求取消任务。"},
    }


_HANDLERS = {
    "create_task": _handle_create,
    "get_task": _handle_get,
    "retry_task": _handle_retry,
    "cancel_task": _handle_cancel,
}
TaskHandler = Callable[[Session, dict[str, Any]], dict[str, Any]]


class TaskToolSet:
    """Task-tool registry: specs for the model, execution for the graph."""

    def __init__(
        self,
        db: Session | None = None,
        *,
        session_factory: Callable[[], Session] | None = None,
    ) -> None:
        self._db = db
        self._session_factory = session_factory

    @property
    def specs(self) -> Sequence[ToolSpec]:
        return TASK_TOOL_SPECS

    def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        handler = _HANDLERS.get(name)
        if handler is None:
            return {"ok": False, "error": f"未知工具：{name}"}
        if self._session_factory is not None:
            with self._session_factory() as db:
                return self._execute_with_session(name, handler, arguments, db)
        if self._db is None:
            return {"ok": False, "error": "任务数据库当前不可用。"}
        return self._execute_with_session(name, handler, arguments, self._db)

    @staticmethod
    def _execute_with_session(
        name: str,
        handler: TaskHandler,
        arguments: dict[str, Any],
        db: Session,
    ) -> dict[str, Any]:
        try:
            return handler(db, arguments)
        except VideoInputError as error:
            return {"ok": False, "error": error.chinese_message}
        except DomainInputValidationError as error:
            return {"ok": False, "error": str(error)}
        except TaskToolError as error:
            return {"ok": False, "error": str(error)}
        except Exception:
            logger.exception("Task tool %s failed unexpectedly", name)
            return {"ok": False, "error": "任务操作失败，请稍后重试。"}
