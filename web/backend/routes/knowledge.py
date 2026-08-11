"""
知识库路由：标注记录入库入口 + 检索接口。

路由只依赖知识库服务（KnowledgeService）；入库入口幂等，同时充当
重新入库（Re-ingest）入口。入库为双粒度（视频级 + 分段级）并同时
落盘 FTS5 旁路索引（P1 工单 03）；入库失败以结果状态反馈而非
HTTP 5xx，不影响调用方对任务状态的观察。任务完成后的自动批量入库
由任务管线触发，不经本路由。
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import VideoAnnotationRecord
from ..schemas import IngestResponse, SearchResponse, SearchResultItem
from ..services.knowledge.embedder import EmbedderError
from ..services.knowledge.service import KnowledgeService, build_knowledge_service
from ..services.knowledge.vector_store import VectorStoreError

router = APIRouter(tags=["Knowledge"])


def _knowledge_unavailable(error: Exception) -> HTTPException:
    """嵌入器/向量存储不可用统一转 503（区别于业务 4xx/5xx）。"""
    return HTTPException(status_code=503, detail=f"知识库不可用: {error}")


def get_knowledge_service(db: Session = Depends(get_db)) -> KnowledgeService:
    """按当前配置组装知识库服务（嵌入器首次使用时才加载模型）。"""
    try:
        return build_knowledge_service(db)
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
            status_code=404, detail=f"Annotation with id {annotation_id} not found"
        )
    outcome = service.ingest_annotation(db, record)
    return IngestResponse(
        annotation_id=outcome.annotation_id,
        status=outcome.status,
        indexed=record.indexed,
        reason=outcome.reason,
    )


@router.get("/api/search", response_model=SearchResponse)
def search_knowledge(
    q: str = Query(..., min_length=1, description="自然语言查询文本"),
    limit: int = Query(default=10, ge=1, le=100, description="top-k 召回条数"),
    db: Session = Depends(get_db),
    service: KnowledgeService = Depends(get_knowledge_service),
):
    """查询文本嵌入后向量 top-k 召回；空库返回明确空结果而非报错。"""
    try:
        results = service.search(db, q, limit)
    except (EmbedderError, VectorStoreError) as e:
        raise _knowledge_unavailable(e) from e
    return SearchResponse(
        query=q,
        total=len(results),
        results=[
            SearchResultItem(
                annotation_id=result.annotation_id,
                file_name=result.file_name,
                granularity=result.granularity,
                relevance=result.relevance,
                segment_index=result.segment_index,
            )
            for result in results
        ],
    )
