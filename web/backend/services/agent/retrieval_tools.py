"""Thin knowledge-base wrappers exposed as retrieval sub-agent tool calls.

Each tool mirrors the existing REST knowledge capability without adding
business logic: ``search_videos`` wraps the hybrid search behind
``/api/search`` and ``reingest_annotation`` wraps the idempotent single-record
ingest entry behind ``/api/knowledge/ingest/{id}`` (which doubles as the
重新入库 entry). Domain failures are translated into Chinese so the
conversation never surfaces technical error text.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from threading import Lock
from typing import Any, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.video_agent.input_limits import (
    MAX_SEARCH_QUERY_CHARS,
    DomainInputValidationError,
    validate_search_query,
)

from ...models import VideoAnnotationRecord
from ..knowledge.embedder import EmbedderError
from ..knowledge.fts_store import FTSError
from ..knowledge.service import (
    KnowledgeService,
    SearchResult,
    build_knowledge_service,
)
from ..knowledge.vector_store import VectorStoreError
from .task_tools import ToolSpec

logger = logging.getLogger(__name__)


class RetrievalToolError(Exception):
    """可读的检索工具失败，消息直接面向对话用户展示。"""


RETRIEVAL_TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="search_videos",
        description=(
            "检索知识库中的视频素材：语义 + 关键词混合检索，可按标签、"
            "时长区间与粒度过滤，返回命中标注记录及分段起止秒数。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": MAX_SEARCH_QUERY_CHARS,
                    "description": "自然语言查询文本",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "description": "结果条数（默认 5）",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选，标签过滤（命中任一即通过）",
                },
                "min_duration": {
                    "type": "number",
                    "minimum": 0,
                    "description": "可选，时长下限（秒，闭区间）",
                },
                "max_duration": {
                    "type": "number",
                    "minimum": 0,
                    "description": "可选，时长上限（秒，闭区间）",
                },
                "granularity": {
                    "type": "string",
                    "enum": ["video", "segment"],
                    "description": "可选，粒度偏好（video/segment，缺省不限）",
                },
            },
            "required": ["query"],
        },
    ),
    ToolSpec(
        name="reingest_annotation",
        description=(
            "对入库失败的标注记录重新入库：给定标注记录 ID 重新生成知识库"
            "索引，返回入库状态与跳过原因。"
        ),
        parameters={
            "type": "object",
            "properties": {"annotation_id": {"type": "integer", "description": "标注记录 ID"}},
            "required": ["annotation_id"],
        },
    ),
)


def _parse_limit(arguments: dict[str, Any]) -> int:
    limit = arguments.get("limit", 5)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise RetrievalToolError("limit 必须是 1 到 20 之间的整数。")
    return limit


def _parse_tags(arguments: dict[str, Any]) -> list[str] | None:
    tags = arguments.get("tags")
    if tags is None:
        return None
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise RetrievalToolError("tags 必须是标签名列表。")
    return tags


def _parse_number(arguments: dict[str, Any], key: str, label: str) -> float | None:
    value = arguments.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RetrievalToolError(f"{key} 必须是数字（{label}）。")
    return float(value)


def _parse_granularity(arguments: dict[str, Any]) -> str | None:
    granularity = arguments.get("granularity")
    if granularity is not None and granularity not in {"video", "segment"}:
        raise RetrievalToolError("granularity 只能是 video 或 segment。")
    return granularity


def _parse_annotation_id(arguments: dict[str, Any]) -> int:
    value = arguments.get("annotation_id")
    if isinstance(value, bool) or not isinstance(value, int):
        raise RetrievalToolError("缺少有效的 annotation_id（标注记录编号）。")
    return value


def _format_result(citation: int, result: SearchResult) -> dict[str, Any]:
    """One search hit rendered for the conversation with a citation number."""
    return {
        "citation": citation,
        "annotation_id": result.annotation_id,
        "file_name": result.file_name,
        "granularity": result.granularity,
        "relevance": result.relevance,
        "segment_index": result.segment_index,
        "start_seconds": result.start_seconds,
        "end_seconds": result.end_seconds,
        "segment_description": result.segment_description,
        "sources": list(result.sources),
    }


def _handle_search(
    db: Session, service: KnowledgeService, arguments: dict[str, Any]
) -> dict[str, Any]:
    query = arguments.get("query")
    try:
        query = validate_search_query(query)
    except DomainInputValidationError as error:
        if not isinstance(query, str) or not query.strip():
            raise RetrievalToolError("检索需要提供 query（查询文本）。") from error
        raise RetrievalToolError(str(error)) from error

    limit = _parse_limit(arguments)
    tags = _parse_tags(arguments)
    min_duration = _parse_number(arguments, "min_duration", "秒")
    max_duration = _parse_number(arguments, "max_duration", "秒")
    granularity = _parse_granularity(arguments)

    results = service.search(
        db,
        query,
        limit,
        tags=tags,
        min_duration=min_duration,
        max_duration=max_duration,
        granularity=granularity,
    )
    return {
        "ok": True,
        "data": {
            "query": query,
            "total": len(results),
            "results": [
                _format_result(index, result) for index, result in enumerate(results, start=1)
            ],
        },
    }


def _handle_reingest(
    db: Session, service: KnowledgeService, arguments: dict[str, Any]
) -> dict[str, Any]:
    annotation_id = _parse_annotation_id(arguments)
    record = db.execute(
        select(VideoAnnotationRecord).where(VideoAnnotationRecord.id == annotation_id)
    ).scalar_one_or_none()
    if record is None:
        raise RetrievalToolError(f"标注记录 {annotation_id} 不存在。")

    outcome = service.ingest_annotation(db, record)
    return {
        "ok": True,
        "data": {
            "annotation_id": annotation_id,
            "status": outcome.status,
            "indexed": record.indexed,
            "reason": outcome.reason,
        },
    }


_HANDLERS = {
    "search_videos": _handle_search,
    "reingest_annotation": _handle_reingest,
}

RetrievalHandler = Callable[
    [Session, KnowledgeService, dict[str, Any]],
    dict[str, Any],
]


class RetrievalToolSet:
    """Retrieval-tool registry: specs for the model, execution for the graph.

    The knowledge service is built lazily on first tool execution so plain
    chat turns never pay embedding-model assembly cost; a test replacement
    can be injected through ``knowledge_service`` at the graph boundary.
    """

    def __init__(
        self,
        db: Session | None = None,
        knowledge_service: KnowledgeService | None = None,
        *,
        session_factory: Callable[[], Session] | None = None,
    ) -> None:
        self._db = db
        self._service = knowledge_service
        self._session_factory = session_factory
        self._service_lock = Lock()

    @property
    def specs(self) -> Sequence[ToolSpec]:
        return RETRIEVAL_TOOL_SPECS

    def _ensure_service(self, db: Session) -> KnowledgeService:
        if self._service is None:
            with self._service_lock:
                if self._service is None:
                    self._service = build_knowledge_service(db)
        return self._service

    def _execute_with_session(
        self,
        name: str,
        handler: RetrievalHandler,
        arguments: dict[str, Any],
        db: Session,
    ) -> dict[str, Any]:
        try:
            service = self._ensure_service(db)
        except (EmbedderError, VectorStoreError) as error:
            logger.warning("知识库组装失败，检索工具不可用: %s", error)
            return {"ok": False, "error": f"知识库不可用：{error}"}
        try:
            return handler(db, service, arguments)
        except RetrievalToolError as error:
            return {"ok": False, "error": str(error)}
        except (EmbedderError, VectorStoreError, FTSError) as error:
            logger.warning("检索工具 %s 知识库不可用: %s", name, error)
            return {"ok": False, "error": f"知识库不可用：{error}"}
        except Exception:
            logger.exception("检索工具 %s 执行失败", name)
            return {"ok": False, "error": "检索操作失败，请稍后重试。"}

    def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        handler: RetrievalHandler | None = _HANDLERS.get(name)
        if handler is None:
            return {"ok": False, "error": f"未知工具：{name}"}
        if self._session_factory is None:
            if self._db is None:
                return {"ok": False, "error": "知识库数据库当前不可用。"}
            return self._execute_with_session(name, handler, arguments, self._db)
        with self._session_factory() as db:
            return self._execute_with_session(name, handler, arguments, db)
