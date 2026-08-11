"""
知识库服务（P1 工单 02）：编排入库与检索，Web 路由只依赖本服务。

- 入库：视频级摘要文本（整段描述 + 标签名）经嵌入器嵌入后写入向量存储，
  成功置标注记录 indexed 标记；异常记录（is_abnormal）与无描述记录跳过；
  任何失败只留在入库结果里（保持未入库），不向调用方抛出。
- 本工单只做视频级单粒度与向量单路召回；分段级与关键词召回由后续工单扩展。
- 入库入口幂等：先清旧向量再写入，同一入口兼作重新入库（Re-ingest）。

术语遵循根目录 CONTEXT.md 词汇表：本模块为"入库/重新入库"，
不写作"导入/同步/重建索引"。
"""

import logging
from dataclasses import dataclass
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...database import DB_PATH
from ...models import VideoAnnotationRecord
from .embedder import BaseEmbedder, get_embedder
from .vector_store import (
    GRANULARITY_VIDEO,
    BaseVectorStore,
    SqliteVecVectorStore,
    VectorRecord,
)

logger = logging.getLogger(__name__)

#: 入库结果状态
INGEST_INDEXED = "indexed"  # 入库成功，已置 indexed 标记
INGEST_SKIPPED = "skipped"  # 按规则跳过（异常记录/无描述）
INGEST_FAILED = "failed"    # 入库失败，记录保持未入库


@dataclass(frozen=True)
class IngestOutcome:
    """单条标注记录的入库结果（成功/跳过/失败都有明确反馈）。"""

    annotation_id: int
    status: str
    reason: Optional[str] = None


@dataclass(frozen=True)
class SearchResult:
    """一条检索命中：向量回指 + 回源标注记录元数据。"""

    annotation_id: int
    file_name: str
    granularity: str
    relevance: float


def build_video_summary_text(record: VideoAnnotationRecord) -> str:
    """视频级入库文本 = 整段描述 + 标签名拼接（决策 17）。"""
    parts = [(record.description or "").strip()]
    parts.extend(str(tag).strip() for tag in (record.tags or []))
    return " ".join(part for part in parts if part)


def _relevance_from_distance(distance: float) -> float:
    """L2 距离 → 相关度（(0, 1]，距离越小越相关；归一化向量距离 ≤ 2）。"""
    return 1.0 / (1.0 + max(distance, 0.0))


class KnowledgeService:
    """知识库服务：编排嵌入器与向量存储完成入库与检索。"""

    def __init__(self, embedder: BaseEmbedder, vector_store: BaseVectorStore):
        self._embedder = embedder
        self._vector_store = vector_store

    # -- 入库（Ingest）----------------------------------------------

    def ingest_annotation(
        self, db: Session, record: VideoAnnotationRecord
    ) -> IngestOutcome:
        """对单条标注记录执行视频级入库（幂等，兼作重新入库入口）。

        失败只体现在返回值中：记录保持未入库，不向调用方抛出，
        不影响调用方对任务状态的观察。
        """
        if record.is_abnormal:
            reason = record.abnormality_reason or "未知原因"
            logger.info(f"Annotation {record.id} skipped: abnormal ({reason})")
            return IngestOutcome(
                record.id, INGEST_SKIPPED, f"异常记录不入库（{reason}）"
            )
        if not (record.description or "").strip():
            logger.info(f"Annotation {record.id} skipped: no description")
            return IngestOutcome(record.id, INGEST_SKIPPED, "无描述内容，跳过入库")

        summary = build_video_summary_text(record)
        try:
            # 先嵌入再动存储：嵌入失败时旧向量原样保留
            vectors = self._embedder.embed([summary])
            self._vector_store.delete_annotation(record.id)
            self._vector_store.add(
                [
                    VectorRecord(
                        annotation_id=record.id,
                        granularity=GRANULARITY_VIDEO,
                        segment_index=None,
                        vector=vectors[0],
                    )
                ]
            )
        except Exception as e:
            # 存储侧可能已删旧向量：按未入库落账，保持可重试
            logger.error(f"Annotation {record.id} ingest failed: {e}")
            record.indexed = False
            db.commit()
            return IngestOutcome(record.id, INGEST_FAILED, f"入库失败: {e}")

        record.indexed = True
        db.commit()
        logger.info(f"Annotation {record.id} indexed (video-level)")
        return IngestOutcome(record.id, INGEST_INDEXED)

    # -- 检索（向量单路召回） ---------------------------------------

    def search(self, db: Session, query: str, limit: int = 10) -> List[SearchResult]:
        """查询文本嵌入后向量 top-k 召回，回源标注记录元数据。

        空库/空查询返回空列表而非报错。
        """
        text = (query or "").strip()
        if not text or limit <= 0:
            return []
        vectors = self._embedder.embed([text])
        hits = self._vector_store.query(vectors[0], limit)
        if not hits:
            return []
        records = db.execute(
            select(VideoAnnotationRecord).where(
                VideoAnnotationRecord.id.in_([hit.annotation_id for hit in hits])
            )
        ).scalars().all()
        by_id = {record.id: record for record in records}
        results: List[SearchResult] = []
        for hit in hits:
            record = by_id.get(hit.annotation_id)
            if record is None:
                logger.warning(
                    f"Orphan vector for annotation {hit.annotation_id} ignored"
                )
                continue
            results.append(
                SearchResult(
                    annotation_id=hit.annotation_id,
                    file_name=record.file_name,
                    granularity=hit.granularity,
                    relevance=_relevance_from_distance(hit.distance),
                )
            )
        return results


def build_knowledge_service(db: Session) -> KnowledgeService:
    """组装知识库服务：嵌入器模型名取自 Setting 表，向量存储建在业务库同文件。"""
    embedder = get_embedder(db)
    vector_store = SqliteVecVectorStore(DB_PATH, dimension=embedder.dimension())
    return KnowledgeService(embedder, vector_store)
