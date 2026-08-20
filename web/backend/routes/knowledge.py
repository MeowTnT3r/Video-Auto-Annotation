"""
知识库路由：标注记录入库入口 + 混合检索接口 + 批量重新入库入口。

路由只依赖知识库服务（KnowledgeService）；入库入口幂等，同时充当
重新入库（Re-ingest）入口。入库为双粒度（视频级 + 分段级）并同时
落盘 FTS5 旁路索引（P1 工单 03）；入库失败以结果状态反馈而非
HTTP 5xx，不影响调用方对任务状态的观察。任务完成后的自动批量入库
由任务管线触发，不经本路由。

批量重新入库入口（P1 工单 05）：先清索引、全部记录置未入库后逐条
重建，服务嵌入模型升级（含维度切换）与索引损坏后的全量重建；
中断后再次调用可续建而非重复。

检索接口为混合检索（P1 工单 04）：向量 + FTS5 双路召回经 RRF 融合，
标签/时长区间/排除异常作为结构化过滤收敛两路；嵌入器未就绪时向量路
降级为空召回，关键词路仍可用。
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.video_agent.input_limits import DomainInputValidationError

from ..database import get_db
from ..models import VideoAnnotationRecord
from ..schemas import (
    IngestResponse,
    ReingestAllResponse,
    ReingestFailureItem,
    SearchResponse,
    SearchResultItem,
)
from ..services.knowledge.embedder import EmbedderError
from ..services.knowledge.fts_store import FTSError
from ..services.knowledge.query import DEFAULT_SEARCH_LIMIT, KnowledgeQuery
from ..services.knowledge.service import KnowledgeService, build_knowledge_service
from ..services.knowledge.vector_store import VectorStoreError

router = APIRouter(tags=["Knowledge"])


def _knowledge_unavailable(error: Exception) -> HTTPException:
    """嵌入器/向量存储不可用统一转 503（区别于业务 4xx/5xx）。"""
    return HTTPException(status_code=503, detail=f"知识库不可用: {error}")


def get_knowledge_service(db: Session = Depends(get_db)) -> KnowledgeService:
    """按当前配置组装知识库服务（嵌入器未就绪时降级组装，不阻断检索与失效）。"""
    try:
        return build_knowledge_service(db)
    except (EmbedderError, VectorStoreError) as e:
        raise _knowledge_unavailable(e) from e


def get_reingest_service(db: Session = Depends(get_db)) -> KnowledgeService:
    """批量重新入库专用服务：嵌入模型维度切换后旧向量表不可复用，
    维度不一致时按重建标志清空重建，不出现新旧向量混存。"""
    try:
        return build_knowledge_service(db, reset_vector_table_on_dimension_mismatch=True)
    except (EmbedderError, VectorStoreError) as e:
        raise _knowledge_unavailable(e) from e


@router.post("/api/knowledge/ingest/{annotation_id}", response_model=IngestResponse)
def ingest_single_annotation(
    annotation_id: int,
    db: Session = Depends(get_db),
    service: KnowledgeService = Depends(get_knowledge_service),
):
    """对单条标注记录执行双粒度入库（幂等，兼作重新入库入口）。"""
    record = db.execute(
        select(VideoAnnotationRecord).where(VideoAnnotationRecord.id == annotation_id)
    ).scalar_one_or_none()
    if record is None:
        raise HTTPException(
            status_code=404,
            detail=f"Annotation record with id {annotation_id} not found",
        )
    outcome = service.ingest_annotation(db, record)
    return IngestResponse(
        annotation_id=outcome.annotation_id,
        status=outcome.status,
        indexed=record.indexed,
        reason=outcome.reason,
    )


@router.post(
    "/api/knowledge/reingest",
    response_model=ReingestAllResponse,
    response_model_exclude_defaults=True,
)
def reingest_all(
    db: Session = Depends(get_db),
    service: KnowledgeService = Depends(get_reingest_service),
):
    """批量重新入库：先清索引、全部记录置未入库、逐条重建。

    服务嵌入模型升级（含维度切换：改 Setting 嵌入模型键后调用本入口）
    与索引损坏后的全量重建；中断后再次调用可续建而非重复。
    """
    try:
        summary = service.reingest_all(db)
    except (EmbedderError, VectorStoreError, FTSError) as e:
        raise _knowledge_unavailable(e) from e
    return ReingestAllResponse(
        total=summary.total,
        indexed=summary.indexed,
        skipped=summary.skipped,
        failed=summary.failed,
        failures=[
            ReingestFailureItem(
                annotation_id=failure.annotation_id,
                file_name=failure.file_name,
                reason=failure.reason,
            )
            for failure in summary.failures
        ],
    )


@router.get("/api/search", response_model=SearchResponse)
def search_knowledge(
    q: str = Query(
        ...,
        description="自然语言查询文本",
    ),
    limit: int = Query(default=DEFAULT_SEARCH_LIMIT, description="结果条数"),
    tags: Optional[List[str]] = Query(default=None, description="标签过滤（命中任一即通过）"),
    min_duration: Optional[float] = Query(default=None, description="时长下限（秒，闭区间）"),
    max_duration: Optional[float] = Query(default=None, description="时长上限（秒，闭区间）"),
    granularity: Optional[str] = Query(default=None, description="粒度偏好（缺省不限）"),
    db: Session = Depends(get_db),
    service: KnowledgeService = Depends(get_knowledge_service),
):
    """混合检索：向量 + FTS5 双路召回经 RRF 融合；空库返回明确空结果而非报错。"""
    try:
        query = KnowledgeQuery.create(
            query=q,
            limit=limit,
            tags=tags,
            min_duration=min_duration,
            max_duration=max_duration,
            granularity=granularity,
        )
        outcome = service.search_with_diagnostics(db, query)
    except DomainInputValidationError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except (EmbedderError, VectorStoreError, FTSError) as e:
        raise _knowledge_unavailable(e) from e
    library_empty = (
        db.execute(
            select(VideoAnnotationRecord.id).where(VideoAnnotationRecord.indexed.is_(True)).limit(1)
        ).scalar_one_or_none()
        is None
    )
    results = outcome.results
    return SearchResponse(
        query=q,
        total=len(results),
        library_empty=library_empty,
        degraded=outcome.degraded,
        results=[
            SearchResultItem(
                annotation_id=result.annotation_id,
                file_name=result.file_name,
                granularity=result.granularity,
                relevance=result.relevance,
                segment_index=result.segment_index,
                start_seconds=result.start_seconds,
                end_seconds=result.end_seconds,
                segment_description=result.segment_description,
                sources=list(result.sources),
            )
            for result in results
        ],
    )
