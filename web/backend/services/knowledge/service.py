"""
知识库服务：编排入库与检索，Web 路由只依赖本服务。

- 入库（P1 工单 03 双粒度）：视频级摘要文本（整段描述 + 标签名）与各分段
  描述逐段独立嵌入，写入向量存储；同一批文本落盘 FTS5 旁路索引；双粒度
  向量与 FTS 文本全部写入成功才置标注记录 indexed 标记。异常记录
  （is_abnormal）与无描述记录跳过；任何失败只留在入库结果里（保持未入库），
  不向调用方抛出。
- 任务级批量入库：任务状态落定后由任务管线调用 ingest_task，对该任务内
  未入库的已完成标注记录批量入库；失败隔离在单条记录粒度。
- 检索当前为向量单路召回；关键词召回与 RRF 融合由后续工单扩展。
- 入库入口幂等：先清旧向量与旧 FTS 行再写入，同一入口兼作重新入库
  （Re-ingest）。

术语遵循根目录 CONTEXT.md 词汇表：本模块为"入库/重新入库"，
不写作"导入/同步/重建索引"。
"""

import logging
from dataclasses import dataclass
from typing import List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...database import DB_PATH
from ...models import VideoAnnotationRecord
from .embedder import BaseEmbedder, get_embedder
from .fts_store import BaseFTSStore, FtsRecord, SqliteFTSStore
from .vector_store import (
    GRANULARITY_SEGMENT,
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
    """一条检索命中：向量回指 + 回源标注记录元数据。

    segment_index：分段级命中的分段序号；视频级命中为 None。
    """

    annotation_id: int
    file_name: str
    granularity: str
    relevance: float
    segment_index: Optional[int] = None


def build_video_summary_text(record: VideoAnnotationRecord) -> str:
    """视频级入库文本 = 整段描述 + 标签名拼接（决策 17）。"""
    parts = [(record.description or "").strip()]
    parts.extend(str(tag).strip() for tag in (record.tags or []))
    return " ".join(part for part in parts if part)


def build_segment_texts(record: VideoAnnotationRecord) -> List[Tuple[int, str]]:
    """分段级入库文本：各分段描述逐段提取，返回（原分段序号, 文本）。

    保留原序号以便检索命中后回源分段的起止秒数；空白描述与非 dict
    分段跳过。segments 为 None/非列表（旧记录）时按空分段处理。
    """
    segments = record.segments if isinstance(record.segments, list) else []
    texts: List[Tuple[int, str]] = []
    for index, segment in enumerate(segments):
        if not isinstance(segment, dict):
            continue
        text = str(segment.get("description") or "").strip()
        if text:
            texts.append((index, text))
    return texts


def _relevance_from_distance(distance: float) -> float:
    """L2 距离 → 相关度（(0, 1]，距离越小越相关；归一化向量距离 ≤ 2）。"""
    return 1.0 / (1.0 + max(distance, 0.0))


class KnowledgeService:
    """知识库服务：编排嵌入器、向量存储与 FTS5 旁路索引完成入库与检索。"""

    def __init__(
        self,
        embedder: BaseEmbedder,
        vector_store: BaseVectorStore,
        fts_store: BaseFTSStore,
    ):
        self._embedder = embedder
        self._vector_store = vector_store
        self._fts_store = fts_store

    # -- 入库（Ingest）----------------------------------------------

    def ingest_annotation(
        self, db: Session, record: VideoAnnotationRecord
    ) -> IngestOutcome:
        """对单条标注记录执行双粒度入库（幂等，兼作重新入库入口）。

        视频级（描述 + 标签名）与分段级（各分段描述逐段嵌入）向量、
        以及对应 FTS5 文本全部写入成功才置 indexed；任何一步失败只体现在
        返回值中：记录保持未入库，不向调用方抛出，不影响调用方对任务
        状态的观察。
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
        segment_pairs = build_segment_texts(record)
        texts = [summary] + [text for _, text in segment_pairs]
        try:
            # 先嵌入再动存储：嵌入失败时旧向量与旧 FTS 行原样保留
            vectors = self._embedder.embed(texts)
            if len(vectors) != len(texts):
                raise ValueError(
                    f"嵌入结果数量 {len(vectors)} 与入库文本数量 {len(texts)} 不一致"
                )
            self._vector_store.delete_annotation(record.id)
            self._fts_store.delete_annotation(record.id)
            vector_records = [
                VectorRecord(
                    annotation_id=record.id,
                    granularity=GRANULARITY_VIDEO,
                    segment_index=None,
                    vector=vectors[0],
                )
            ]
            fts_records = [
                FtsRecord(
                    annotation_id=record.id,
                    granularity=GRANULARITY_VIDEO,
                    segment_index=None,
                    text=summary,
                )
            ]
            for (segment_index, text), vector in zip(segment_pairs, vectors[1:]):
                vector_records.append(
                    VectorRecord(
                        annotation_id=record.id,
                        granularity=GRANULARITY_SEGMENT,
                        segment_index=segment_index,
                        vector=vector,
                    )
                )
                fts_records.append(
                    FtsRecord(
                        annotation_id=record.id,
                        granularity=GRANULARITY_SEGMENT,
                        segment_index=segment_index,
                        text=text,
                    )
                )
            self._vector_store.add(vector_records)
            self._fts_store.add(fts_records)
        except Exception as e:
            # 存储侧可能已删旧索引：按未入库落账，保持可重试
            logger.error(f"Annotation {record.id} ingest failed: {e}")
            record.indexed = False
            db.commit()
            return IngestOutcome(record.id, INGEST_FAILED, f"入库失败: {e}")

        record.indexed = True
        db.commit()
        logger.info(
            f"Annotation {record.id} indexed "
            f"(video-level + {len(segment_pairs)} segment-level)"
        )
        return IngestOutcome(record.id, INGEST_INDEXED)

    def ingest_task(self, db: Session, task_id: int) -> List[IngestOutcome]:
        """批量入库某任务内未入库的已完成标注记录（任务完成后自动触发）。

        失败隔离在单条记录粒度：某条失败不阻断其余记录，不改变任务状态，
        不向调用方抛出。返回每条的处理结果（成功/跳过/失败）。
        """
        records = db.execute(
            select(VideoAnnotationRecord).where(
                VideoAnnotationRecord.task_id == task_id,
                VideoAnnotationRecord.status == "completed",
                VideoAnnotationRecord.indexed == False,  # noqa: E711
            )
        ).scalars().all()
        outcomes = [self.ingest_annotation(db, record) for record in records]
        if outcomes:
            logger.info(
                f"Task {task_id} auto-ingest done: "
                f"{sum(1 for o in outcomes if o.status == INGEST_INDEXED)} indexed, "
                f"{sum(1 for o in outcomes if o.status == INGEST_SKIPPED)} skipped, "
                f"{sum(1 for o in outcomes if o.status == INGEST_FAILED)} failed"
            )
        return outcomes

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
                    segment_index=hit.segment_index,
                )
            )
        return results


def build_knowledge_service(db: Session) -> KnowledgeService:
    """组装知识库服务：嵌入器模型名取自 Setting 表，向量与 FTS5 旁路索引建在业务库同文件。"""
    embedder = get_embedder(db)
    vector_store = SqliteVecVectorStore(DB_PATH, dimension=embedder.dimension())
    fts_store = SqliteFTSStore(DB_PATH)
    return KnowledgeService(embedder, vector_store, fts_store)
