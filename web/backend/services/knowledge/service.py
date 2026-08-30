"""
知识库服务：编排入库与检索，Web 路由只依赖本服务。

- 入库（P1 工单 03 双粒度）：视频级摘要文本（整段描述 + 标签名）与各分段
  描述逐段独立嵌入，写入向量存储；同一批文本落盘 FTS5 旁路索引；双粒度
  向量与 FTS 文本全部写入成功才置标注记录 indexed 标记。异常记录
  （is_abnormal）与无描述记录跳过；任何失败只留在入库结果里（保持未入库），
  不向调用方抛出。
- 入库原子写（M2）：嵌入保持在开事务之前；单条记录的旧向量删除、新向量
  写入、FTS 删除/写入与 indexed 置位共用同一 SQLite 连接、同一事务提交
  或回滚——中途故障后检索看到的要么是完整旧索引、要么是完整新索引，
  不再出现孤儿索引或丢索引。
- 任务级批量入库：任务状态落定后由任务管线调用 ingest_task，对该任务内
  未入库的已完成标注记录批量入库；失败隔离在单条记录粒度。
- 混合检索（P1 工单 04）：查询文本同时走向量语义召回与 FTS5 关键词召回，
  标签/时长区间/排除异常作为结构化过滤收敛两路召回，经 RRF（k=60）
  融合排序；视频级与分段级命中同列表返回，每条结果标明命中的召回路。
  嵌入器未就绪时向量路降级为空召回，关键词路仍可用并记录告警。
- 入库入口幂等：先清旧向量与旧 FTS 行再写入，同一入口兼作重新入库
  （Re-ingest）。
- 编辑失效（P1 工单 05）：标注记录被修改后清除其既有索引条目并置回
  未入库，知识库不再检索到过期内容；批量重新入库先清索引、全部记录
  置未入库后逐条重建，中断后再次调用可续建而非重复；嵌入模型维度
  切换后走同一条重建路径，不出现新旧向量混存。

术语遵循根目录 CONTEXT.md 词汇表：本模块为"入库/重新入库"，
不写作"导入/同步/重建索引"。
"""

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Tuple, Union

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from src.video_agent.input_limits import (
    DomainInputValidationError,
    validate_annotation_record_content,
)

from ...database import DB_PATH
from ...models import VideoAnnotationRecord
from .embedder import BaseEmbedder, EmbedderError, get_embedder
from .fts_store import BaseFTSStore, FtsRecord, SqliteFTSStore
from .query import KnowledgeQuery
from .vector_store import (
    GRANULARITY_SEGMENT,
    GRANULARITY_VIDEO,
    BaseVectorStore,
    SqliteVecVectorStore,
    VectorHit,
    VectorRecord,
    VectorStoreError,
    open_connection,
)

logger = logging.getLogger(__name__)

#: 入库结果状态
INGEST_INDEXED = "indexed"  # 入库成功，已置 indexed 标记
INGEST_SKIPPED = "skipped"  # 按规则跳过（异常记录/无描述）
INGEST_FAILED = "failed"  # 入库失败，记录保持未入库

#: 召回路标识（结果项标明命中来源，便于人工抽检理解排序来源）
SOURCE_VECTOR = "vector"
SOURCE_FTS = "fts"

#: RRF（Reciprocal Rank Fusion）常数（决策 3）
RRF_K = 60

#: 单路召回候选池相对最终 limit 的放大倍数：元数据过滤在召回后收敛，
#: 需要更大的候选池才能在小命中率下仍凑足 limit 条结果
_RECALL_MULTIPLIER = 5


@dataclass(frozen=True)
class IngestOutcome:
    """单条标注记录的入库结果（成功/跳过/失败都有明确反馈）。"""

    annotation_id: int
    status: str
    reason: Optional[str] = None


@dataclass(frozen=True)
class ReingestFailureDetail:
    """批量重新入库中一条失败记录的可处理上下文。"""

    annotation_id: int
    file_name: str
    reason: str


@dataclass(frozen=True)
class ReingestSummary:
    """批量重新入库结果（重建过程与结果可观察）。

    total：参与重建的已完成记录数；indexed/skipped/failed 为各入库
    结果的条数。
    """

    total: int
    indexed: int
    skipped: int
    failed: int
    failures: Tuple[ReingestFailureDetail, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class SearchResult:
    """一条检索命中：回指标注记录元数据 + RRF 融合分 + 命中召回路。

    segment_index：分段级命中的分段序号；视频级命中为 None。
    start_seconds/end_seconds/segment_description：分段级命中回源分段
    的起止秒数与描述；视频级命中均为 None。
    sources：命中的召回路（SOURCE_VECTOR / SOURCE_FTS）。
    """

    annotation_id: int
    file_name: str
    granularity: str
    relevance: float
    segment_index: Optional[int] = None
    start_seconds: Optional[float] = None
    end_seconds: Optional[float] = None
    segment_description: Optional[str] = None
    sources: Tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class SearchOutcome:
    """一次混合检索的结果与可向界面公开的降级状态。"""

    results: List[SearchResult]
    degraded: bool = False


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


class HitKey(NamedTuple):
    """混合检索命中键：RRF 融合的单元（标注记录标识 + 粒度 + 分段序号）。"""

    annotation_id: int
    granularity: str
    segment_index: Optional[int]


def _hit_key(annotation_id: int, granularity: str, segment_index: Optional[int]) -> HitKey:
    return HitKey(annotation_id, granularity, segment_index)


class KnowledgeService:
    """知识库服务：编排嵌入器、向量存储与 FTS5 旁路索引完成入库与检索。"""

    def __init__(
        self,
        embedder: BaseEmbedder,
        vector_store: BaseVectorStore,
        fts_store: BaseFTSStore,
        sqlite_db_path: Optional[Union[str, Path]] = None,
    ):
        self._embedder = embedder
        self._vector_store = vector_store
        self._fts_store = fts_store
        # 业务库文件路径：提供后入库走单连接单事务的原子写（M2）；
        # 缺省（单元测试的假存储/拆分库形态）保持存储自管提交的既有路径
        self._sqlite_db_path = None if sqlite_db_path is None else str(sqlite_db_path)

    # -- 入库（Ingest）----------------------------------------------

    def ingest_annotation(self, db: Session, record: VideoAnnotationRecord) -> IngestOutcome:
        """对单条标注记录执行双粒度入库（幂等，兼作重新入库入口）。

        视频级（描述 + 标签名）与分段级（各分段描述逐段嵌入）向量、
        以及对应 FTS5 文本与 indexed 置位在同一事务内提交（M2 原子写）；
        任何一步失败只体现在返回值中：旧索引整体保留，记录按未入库落账，
        不向调用方抛出，不影响调用方对任务状态的观察。
        """
        if record.is_abnormal:
            reason = record.abnormality_reason or "未知原因"
            logger.info(f"Annotation record {record.id} skipped: abnormal ({reason})")
            return IngestOutcome(record.id, INGEST_SKIPPED, f"异常记录不入库（{reason}）")
        if not (record.description or "").strip():
            logger.info(f"Annotation record {record.id} skipped: no description")
            return IngestOutcome(record.id, INGEST_SKIPPED, "无描述内容，跳过入库")

        try:
            description, tags, segments = validate_annotation_record_content(
                record.description,
                record.tags or [],
                record.segments or [],
                duration_seconds=record.duration_seconds,
            )
        except DomainInputValidationError as error:
            logger.warning("标注记录 %s 在入库前被拒绝: %s", record.id, error)
            return IngestOutcome(record.id, INGEST_FAILED, f"标注记录输入无效: {error}")

        summary = " ".join([description, *tags])
        segment_pairs = [(index, segment["description"]) for index, segment in enumerate(segments)]
        texts = [summary] + [text for _, text in segment_pairs]
        try:
            # 先嵌入再开写事务：嵌入失败时旧向量与旧 FTS 行原样保留
            vectors = self._embedder.embed(texts)
            if len(vectors) != len(texts):
                raise ValueError(f"嵌入结果数量 {len(vectors)} 与入库文本数量 {len(texts)} 不一致")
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
            self._write_index_atomically(record.id, vector_records, fts_records)
        except Exception as e:
            # 原子写事务整体回滚：旧索引完整保留；按未入库落账保持可重试
            logger.error(f"Annotation record {record.id} ingest failed: {e}")
            record.indexed = False
            db.commit()
            return IngestOutcome(record.id, INGEST_FAILED, f"入库失败: {e}")

        record.indexed = True
        db.commit()
        logger.info(
            f"Annotation record {record.id} indexed "
            f"(video-level + {len(segment_pairs)} segment-level)"
        )
        return IngestOutcome(record.id, INGEST_INDEXED)

    def _write_index_atomically(
        self,
        annotation_id: int,
        vector_records: List[VectorRecord],
        fts_records: List[FtsRecord],
    ) -> None:
        """单条记录的索引变更与 indexed 置位（ADR-0001 同事务域的落地）。

        配置 sqlite_db_path 时：打开业务库同文件连接（vec 扩展在场），
        旧向量删除、FTS 删除、向量写入、FTS 写入与 indexed 置位在
        BEGIN IMMEDIATE 单事务内执行，任一步失败整体回滚，检索侧只会
        观察到完整旧态或完整新态。未配置时（测试假存储/拆分库形态）
        沿用存储自管连接与独立提交的既有路径。
        """
        if self._sqlite_db_path is None:
            self._vector_store.delete_annotation(annotation_id)
            self._fts_store.delete_annotation(annotation_id)
            self._vector_store.add(vector_records)
            self._fts_store.add(fts_records)
            return
        conn = open_connection(self._sqlite_db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._vector_store.delete_annotation(annotation_id, conn=conn)
            self._fts_store.delete_annotation(annotation_id, conn=conn)
            self._vector_store.add(vector_records, conn=conn)
            self._fts_store.add(fts_records, conn=conn)
            cursor = conn.execute(
                f"UPDATE {VideoAnnotationRecord.__tablename__} SET indexed = 1 "
                "WHERE id = ?",
                (annotation_id,),
            )
            if cursor.rowcount != 1:
                raise VectorStoreError(
                    f"标注记录 {annotation_id} 不在索引库同文件业务表中，indexed 置位失败"
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def ingest_task(self, db: Session, task_id: int) -> List[IngestOutcome]:
        """批量入库某任务内未入库的已完成标注记录（任务完成后自动触发）。

        失败隔离在单条记录粒度：某条失败不阻断其余记录，不改变任务状态，
        不向调用方抛出。返回每条的处理结果（成功/跳过/失败）。
        """
        records = (
            db.execute(
                select(VideoAnnotationRecord).where(
                    VideoAnnotationRecord.task_id == task_id,
                    VideoAnnotationRecord.status == "completed",
                    VideoAnnotationRecord.indexed == False,  # noqa: E711
                )
            )
            .scalars()
            .all()
        )
        outcomes = [self.ingest_annotation(db, record) for record in records]
        if outcomes:
            logger.info(
                f"Task {task_id} auto-ingest done: "
                f"{sum(1 for o in outcomes if o.status == INGEST_INDEXED)} indexed, "
                f"{sum(1 for o in outcomes if o.status == INGEST_SKIPPED)} skipped, "
                f"{sum(1 for o in outcomes if o.status == INGEST_FAILED)} failed"
            )
        return outcomes

    # -- 失效与批量重新入库（P1 工单 05） ---------------------------

    def invalidate_annotation(self, db: Session, record: VideoAnnotationRecord) -> None:
        """编辑失效：移除记录的既有索引条目并清除 indexed 标记。

        配置 sqlite_db_path 时（生产同库形态）：删向量、删 FTS 行与置未入库
        在 BEGIN IMMEDIATE 单事务内提交（与入库原子写同域），任一步失败整体
        回滚并向调用方抛出，旧索引与 indexed 原样保留可重试，不留下"向量已
        删而 FTS 旧内容仍可检索"的脏态；调用方会话上的挂起编辑随后由本次
        db.commit() 落盘（与既有提交时机一致）。缺省时（测试假存储形态）
        沿用存储自管提交的既有路径。
        """
        if self._sqlite_db_path is None:
            removed_vectors = self._vector_store.delete_annotation(record.id)
            removed_fts = self._fts_store.delete_annotation(record.id)
            record.indexed = False
            db.commit()
        else:
            conn = open_connection(self._sqlite_db_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                removed_vectors = self._vector_store.delete_annotation(record.id, conn=conn)
                removed_fts = self._fts_store.delete_annotation(record.id, conn=conn)
                conn.execute(
                    f"UPDATE {VideoAnnotationRecord.__tablename__} SET indexed = 0 "
                    "WHERE id = ?",
                    (record.id,),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
            # 原子事务已落定未入库：同步会话内视图并提交调用方挂起的编辑
            record.indexed = False
            db.commit()
        logger.info(
            f"标注记录 {record.id} 已失效：移除 {removed_vectors} 条向量与 "
            f"{removed_fts} 条 FTS 行，置为未入库"
        )

    def reingest_all(self, db: Session) -> ReingestSummary:
        """批量重新入库：先清索引、全部记录置未入库、逐条重建。

        服务嵌入模型升级或索引损坏后的全量重建；重建入口幂等可续建：
        中断后再次调用先清空再重建，不产生重复写入。嵌入模型维度
        切换后旧向量表在服务组装时已按重建标志清空，不出现新旧向量
        混存。重建范围 = 已完成记录 ∪ 已入库记录：后者覆盖非完成态但
        曾被手工入库的记录，避免索引被清空后静默丢失可检索性；
        异常/无描述记录仍按既有跳过规则处理。
        """
        self._vector_store.clear()
        self._fts_store.clear()
        # 重建范围先于置位落定：含置位前已入库的记录，避免非完成态但
        # 曾被手工入库的记录被清掉索引后静默丢失可检索性
        indexed_ids = set(
            db.execute(
                select(VideoAnnotationRecord.id).where(
                    VideoAnnotationRecord.indexed == True  # noqa: E712
                )
            )
            .scalars()
            .all()
        )
        db.execute(update(VideoAnnotationRecord).values(indexed=False))
        db.commit()
        logger.info("批量重新入库：索引已清空，全部记录置未入库，开始逐条重建")
        records = (
            db.execute(
                select(VideoAnnotationRecord).where(
                    or_(
                        VideoAnnotationRecord.status == "completed",
                        VideoAnnotationRecord.id.in_(indexed_ids),
                    )
                )
            )
            .scalars()
            .all()
        )
        outcomes = [self.ingest_annotation(db, record) for record in records]
        summary = ReingestSummary(
            total=len(outcomes),
            indexed=sum(1 for o in outcomes if o.status == INGEST_INDEXED),
            skipped=sum(1 for o in outcomes if o.status == INGEST_SKIPPED),
            failed=sum(1 for o in outcomes if o.status == INGEST_FAILED),
            failures=tuple(
                ReingestFailureDetail(
                    annotation_id=outcome.annotation_id,
                    file_name=record.file_name,
                    reason=outcome.reason or "未知入库失败",
                )
                for record, outcome in zip(records, outcomes)
                if outcome.status == INGEST_FAILED
            ),
        )
        logger.info(
            f"批量重新入库完成：{summary.indexed} 入库，"
            f"{summary.skipped} 跳过，{summary.failed} 失败"
            f"（共 {summary.total} 条参与重建）"
        )
        return summary

    # -- 混合检索（向量 + FTS5 双路召回，RRF 融合） ------------------

    def search(
        self,
        db: Session,
        query: KnowledgeQuery,
    ) -> List[SearchResult]:
        """返回检索命中；需要展示降级状态的调用方使用 search_with_diagnostics。"""
        return self.search_with_diagnostics(db, query).results

    def search_with_diagnostics(
        self,
        db: Session,
        query: KnowledgeQuery,
    ) -> SearchOutcome:
        """混合检索：向量语义召回 + FTS5 关键词召回，RRF（k=60）融合排序。

        标签、时长区间与排除异常作为结构化过滤收敛两路召回（非独立
        召回路）；granularity 为粒度偏好（video/segment，缺省不限）。
        嵌入器未就绪时向量路降级为空召回，关键词路仍可用并记录告警。
        空库返回空列表；查询参数已由共享领域契约规范化与校验。
        """
        text = query.text
        recall_k = query.limit * _RECALL_MULTIPLIER

        vector_hits, vector_degraded = self._vector_recall(text, recall_k)
        vector_keys = [
            _hit_key(hit.annotation_id, hit.granularity, hit.segment_index) for hit in vector_hits
        ]
        fts_keys = [
            _hit_key(hit.annotation_id, hit.granularity, hit.segment_index)
            for hit in self._fts_store.query(text, recall_k)
        ]
        if not vector_keys and not fts_keys:
            return SearchOutcome(results=[], degraded=vector_degraded)

        records = self._records_by_id(
            db, {key.annotation_id for key in vector_keys} | {key.annotation_id for key in fts_keys}
        )

        def passes(hit_key: HitKey) -> bool:
            record = records.get(hit_key.annotation_id)
            if record is None:
                logger.warning(f"Orphan index hit for annotation {hit_key.annotation_id} ignored")
                return False
            if query.granularity is not None and hit_key.granularity != query.granularity:
                return False
            return self._passes_metadata_filter(
                record,
                query.tags,
                query.min_duration,
                query.max_duration,
            )

        # 过滤收敛后的两路有序命中（入库保证同一路内命中键唯一）
        vector_filtered = [key for key in vector_keys if passes(key)]
        fts_filtered = [key for key in fts_keys if passes(key)]

        scores: Dict[HitKey, float] = {}
        sources: Dict[HitKey, List[str]] = {}
        for source, ranked in (
            (SOURCE_VECTOR, vector_filtered),
            (SOURCE_FTS, fts_filtered),
        ):
            for rank, key in enumerate(ranked, start=1):
                scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
                sources.setdefault(key, []).append(source)

        ordered = sorted(
            scores.items(),
            key=lambda item: (
                -item[1],
                item[0].annotation_id,
                item[0].granularity,
                -1 if item[0].segment_index is None else item[0].segment_index,
            ),
        )[: query.limit]

        results: List[SearchResult] = []
        for key, score in ordered:
            record = records[key.annotation_id]
            start, end, description = self._segment_fields(
                record, key.granularity, key.segment_index
            )
            results.append(
                SearchResult(
                    annotation_id=key.annotation_id,
                    file_name=record.file_name,
                    granularity=key.granularity,
                    relevance=score,
                    segment_index=key.segment_index,
                    start_seconds=start,
                    end_seconds=end,
                    segment_description=description,
                    sources=tuple(sources[key]),
                )
            )
        return SearchOutcome(results=results, degraded=vector_degraded)

    def _vector_recall(self, text: str, k: int) -> Tuple[List[VectorHit], bool]:
        """向量路召回：嵌入器未就绪时降级为空召回（关键词路不受影响）。"""
        try:
            vectors = self._embedder.embed([text])
            return self._vector_store.query(vectors[0], k), False
        except EmbedderError as e:
            logger.warning(f"嵌入器未就绪，向量召回降级为空召回: {e}")
            return [], True

    @staticmethod
    def _passes_metadata_filter(
        record: VideoAnnotationRecord,
        tags: Tuple[str, ...],
        min_duration: Optional[float],
        max_duration: Optional[float],
    ) -> bool:
        """结构化过滤：异常记录永不进结果；标签命中任一即通过；
        时长区间闭区间匹配，时长未知的记录在带时长过滤时排除。"""
        if record.is_abnormal:
            return False
        if tags:
            wanted = {str(tag).strip() for tag in tags if str(tag).strip()}
            owned = {str(tag).strip() for tag in (record.tags or [])}
            if wanted and not (wanted & owned):
                return False
        if min_duration is not None or max_duration is not None:
            duration = record.duration_seconds
            if duration is None:
                return False
            if min_duration is not None and duration < min_duration:
                return False
            if max_duration is not None and duration > max_duration:
                return False
        return True

    @staticmethod
    def _segment_fields(
        record: VideoAnnotationRecord, granularity: str, segment_index: Optional[int]
    ) -> Tuple[Optional[float], Optional[float], Optional[str]]:
        """分段级命中回源分段的起止秒数与描述；越界/非 dict 时返回 None。"""
        if granularity != GRANULARITY_SEGMENT or segment_index is None:
            return None, None, None
        segments = record.segments if isinstance(record.segments, list) else []
        if segment_index < 0 or segment_index >= len(segments):
            return None, None, None
        segment = segments[segment_index]
        if not isinstance(segment, dict):
            return None, None, None
        return (
            segment.get("start_seconds"),
            segment.get("end_seconds"),
            segment.get("description"),
        )

    @staticmethod
    def _records_by_id(db: Session, annotation_ids: set) -> Dict[int, VideoAnnotationRecord]:
        if not annotation_ids:
            return {}
        rows = (
            db.execute(
                select(VideoAnnotationRecord).where(VideoAnnotationRecord.id.in_(annotation_ids))
            )
            .scalars()
            .all()
        )
        return {record.id: record for record in rows}


def build_knowledge_service(
    db: Session, *, reset_vector_table_on_dimension_mismatch: bool = False
) -> KnowledgeService:
    """组装知识库服务：嵌入器模型名取自 Setting 表，向量与 FTS5 旁路索引建在业务库同文件。

    reset_vector_table_on_dimension_mismatch：仅供批量重新入库入口使用——
    嵌入模型维度切换后旧向量表不可复用，置 True 时维度不一致自动清空
    重建（随后全量重新入库），不出现新旧向量混存。

    嵌入器未就绪（加载失败）不阻断组装：维度未知时向量存储进入降级形态
    （沿用既有向量表维度），检索向量路降级为空召回并记录告警，关键词路、
    失效清除与入库结果反馈不受影响；服务按请求组装，嵌入器恢复后自然恢复。

    组装即传入业务库路径（与向量/FTS 旁路索引同文件，ADR-0001）：
    入库写阶段走单连接单事务的原子写（M2）。
    """
    embedder = get_embedder(db)
    try:
        dimension: Optional[int] = embedder.dimension()
    except EmbedderError as e:
        logger.warning(f"嵌入器未就绪，向量路降级为空召回: {e}")
        dimension = None
    vector_store = SqliteVecVectorStore(
        DB_PATH,
        dimension=dimension,
        reset_on_dimension_mismatch=reset_vector_table_on_dimension_mismatch,
    )
    fts_store = SqliteFTSStore(DB_PATH)
    return KnowledgeService(embedder, vector_store, fts_store, sqlite_db_path=DB_PATH)
