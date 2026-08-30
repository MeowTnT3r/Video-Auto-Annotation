"""
知识库向量存储抽象与 sqlite-vec 实现（P1 工单 01）。

- VectorRecord/VectorHit：携带标注记录标识、粒度（视频级/分段级）与分段序号
- BaseVectorStore：双粒度向量的写入/top-k 查询/删除/清空抽象，为日后
  迁移 Qdrant 预留扩展位；清空入口服务全量重建路径
- SqliteVecVectorStore：首期唯一实现，vec0 虚拟表建在业务库同文件内，
  与标注记录同事务域（ADR-0001），元数据过滤沿用业务表。变更接口
  （add/delete_annotation）接受外部连接（conn 参数），参与知识库服务
  持有的单一事务（M2 入库原子写）；缺省时自管连接并独立提交
"""
import logging
import re
import sqlite3
from abc import ABC, abstractmethod
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union, cast

from ...database import SQLITE_BUSY_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)

#: 每操作新建连接的显式 busy timeout（毫秒）：并发写下由 SQLite 排队等待
#: 而非立即抛 database is locked（M3）
_BUSY_TIMEOUT_MS = int(SQLITE_BUSY_TIMEOUT_SECONDS * 1000)

#: 向量粒度：视频级摘要向量 / 分段级向量
GRANULARITY_VIDEO = "video"
GRANULARITY_SEGMENT = "segment"

#: 向量虚拟表名（业务库内的旁路索引；公开导出供基准/运维脚本计数校验）
VECTOR_TABLE = "vec_annotation_vectors"

#: vec0 辅助列不允许 NULL：视频级向量的 segment_index 以哨兵值存储，
#: 读出时还原为 None（对外契约不变）
_NO_SEGMENT_INDEX = -1


class VectorStoreError(Exception):
    """向量存储操作失败。"""


def open_connection(db_path: Union[str, Path]) -> sqlite3.Connection:
    """打开加载 sqlite-vec 扩展的业务库连接（vec0 与 FTS5 同库均可用）。

    供存储自管操作与知识库服务的原子写事务共用：同一连接参数
    （busy timeout、扩展加载）保证两种路径行为一致。
    """
    import sqlite_vec

    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    return conn


@dataclass(frozen=True)
class VectorRecord:
    """一条待写入的向量记录。

    segment_index：分段序号；视频级向量为 None。
    """

    annotation_id: int
    granularity: str
    segment_index: Optional[int]
    vector: List[float]


@dataclass(frozen=True)
class VectorHit:
    """一次 top-k 查询命中。distance 为 L2 距离（越小越相似）。"""

    annotation_id: int
    granularity: str
    segment_index: Optional[int]
    distance: float


class BaseVectorStore(ABC):
    """向量存储抽象：双粒度向量的写入/查询/删除/清空。"""

    @abstractmethod
    def add(
        self,
        records: Sequence[VectorRecord],
        *,
        conn: Optional[sqlite3.Connection] = None,
    ) -> None:
        """批量写入向量记录；传入 conn 时在调用方事务内执行且不提交。"""

    @abstractmethod
    def query(self, vector: Sequence[float], k: int) -> List[VectorHit]:
        """top-k 近邻查询，按距离升序返回。"""

    @abstractmethod
    def delete_annotation(
        self, annotation_id: int, *, conn: Optional[sqlite3.Connection] = None
    ) -> int:
        """删除某标注记录的全部向量（两种粒度），返回删除条数。

        传入 conn 时在调用方事务内执行且不提交。
        """

    @abstractmethod
    def clear(self) -> None:
        """清空全部向量（全量重建路径的地基）。"""


class SqliteVecVectorStore(BaseVectorStore):
    """sqlite-vec（vec0 虚拟表）实现，建在业务库同文件内。

    dimension 缺省为 None：嵌入器未就绪拿不到维度时，沿用既有向量表
    声明的维度；无既有表则进入降级形态（仅提供删除/清空等不依赖维度
    的操作，写入/查询拒绝），待嵌入器恢复后按真实维度重建。

    reset_on_dimension_mismatch：仅供批量重新入库（全量重建）路径使用——
    嵌入模型维度切换后旧向量表不可复用，置 True 时维度不一致不再抛出
    而是清空旧表按新维度重建，避免新旧向量混存；默认 False 保持
    抛出以提示走重新入库路径。
    """

    def __init__(
        self,
        db_path: Union[str, Path],
        dimension: Optional[int] = None,
        reset_on_dimension_mismatch: bool = False,
    ):
        self._db_path = str(db_path)
        self._reset_on_dimension_mismatch = bool(reset_on_dimension_mismatch)
        if dimension is None:
            dimension = self._read_table_dimension()
        self._dimension: Optional[int] = (
            None if dimension is None else int(dimension)
        )
        if self._dimension is not None and self._dimension <= 0:
            raise VectorStoreError(f"向量维度必须为正整数: {dimension}")
        self._ensure_table()

    # -- 连接与建表 -------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        return open_connection(self._db_path)

    def _read_table_dimension(self) -> Optional[int]:
        """读取既有向量表声明的维度；无表、无法解析或读取失败时返回 None。"""
        try:
            with closing(self._connect()) as conn:
                row = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (VECTOR_TABLE,),
                ).fetchone()
        except sqlite3.Error as e:
            logger.warning(f"读取向量表维度失败，按维度未知处理: {e}")
            return None
        if row is None:
            return None
        match = re.search(r"float\[(\d+)\]", row[0] or "")
        return int(match.group(1)) if match else None

    def _ensure_table(self) -> None:
        """建 vec0 虚拟表；已存在时校验维度，不一致需走全量重建。

        维度未知（降级形态）时不建表：等待嵌入器恢复后按真实维度重建。
        """
        if self._dimension is None:
            return
        with closing(self._connect()) as conn:
            table_dimension = self._read_table_dimension()
            needs_create = table_dimension is None
            if table_dimension is not None:
                if table_dimension != self._dimension:
                    if not self._reset_on_dimension_mismatch:
                        raise VectorStoreError(
                            f"向量表维度为 {table_dimension}，与嵌入模型维度 "
                            f"{self._dimension} 不一致；切换模型维度后需清空向量表"
                            "并走全量重建路径（重新入库）"
                        )
                    logger.warning(
                        f"向量表维度 {table_dimension} 与嵌入模型维度 "
                        f"{self._dimension} 不一致：清空旧向量表"
                        "（批量重新入库路径，不保留旧维度向量）"
                    )
                    conn.execute(f"DROP TABLE IF EXISTS {VECTOR_TABLE}")
                    conn.commit()
                    needs_create = True
            if needs_create:
                conn.execute(
                    f"CREATE VIRTUAL TABLE {VECTOR_TABLE} USING vec0("
                    f"embedding float[{self._dimension}], "
                    "annotation_id integer, granularity text, segment_index integer)"
                )
                conn.commit()
                logger.info(
                    f"Created vector table '{VECTOR_TABLE}' (dimension={self._dimension})"
                )

    # -- 序列化与校验 -----------------------------------------------

    @staticmethod
    def _serialize(vector: Sequence[float]) -> bytes:
        import sqlite_vec

        return cast(bytes, sqlite_vec.serialize_float32(list(vector)))

    def _validate_vector(self, vector: Sequence[float]) -> None:
        if self._dimension is None:
            raise VectorStoreError(
                "向量表未初始化：嵌入器未就绪，无法写入或查询向量"
            )
        if len(vector) != self._dimension:
            raise VectorStoreError(
                f"向量维度 {len(vector)} 与向量表维度 {self._dimension} 不一致"
            )

    # -- BaseVectorStore 实现 ---------------------------------------

    def add(
        self,
        records: Sequence[VectorRecord],
        *,
        conn: Optional[sqlite3.Connection] = None,
    ) -> None:
        """批量写入向量记录；传入 conn 时参与调用方事务，不独立提交。"""
        if not records:
            return
        rows: List[Tuple[bytes, int, str, Optional[int]]] = []
        for record in records:
            self._validate_vector(record.vector)
            rows.append(
                (
                    self._serialize(record.vector),
                    record.annotation_id,
                    record.granularity,
                    _NO_SEGMENT_INDEX if record.segment_index is None else record.segment_index,
                )
            )
        try:
            if conn is not None:
                conn.executemany(
                    f"INSERT INTO {VECTOR_TABLE}"
                    "(embedding, annotation_id, granularity, segment_index) "
                    "VALUES (?, ?, ?, ?)",
                    rows,
                )
                return
            with closing(self._connect()) as own:
                own.executemany(
                    f"INSERT INTO {VECTOR_TABLE}"
                    "(embedding, annotation_id, granularity, segment_index) "
                    "VALUES (?, ?, ?, ?)",
                    rows,
                )
                own.commit()
        except VectorStoreError:
            raise
        except sqlite3.Error as e:
            raise VectorStoreError(f"向量写入失败: {e}") from e

    def query(self, vector: Sequence[float], k: int) -> List[VectorHit]:
        if k <= 0:
            return []
        self._validate_vector(vector)
        try:
            with closing(self._connect()) as conn:
                cursor = conn.execute(
                    f"SELECT annotation_id, granularity, segment_index, distance "
                    f"FROM {VECTOR_TABLE} WHERE embedding MATCH ? AND k = ? "
                    "ORDER BY distance",
                    (self._serialize(vector), k),
                )
                rows = cursor.fetchall()
        except sqlite3.Error as e:
            raise VectorStoreError(f"向量查询失败: {e}") from e
        return [
            VectorHit(
                annotation_id=row[0],
                granularity=row[1],
                segment_index=None if row[2] == _NO_SEGMENT_INDEX else row[2],
                distance=float(row[3]),
            )
            for row in rows
        ]

    def delete_annotation(
        self, annotation_id: int, *, conn: Optional[sqlite3.Connection] = None
    ) -> int:
        """删除某标注记录的全部向量（两种粒度），返回删除条数。

        传入 conn 时参与调用方事务，不独立提交（原子写路径按连接上的
        表存在性判定降级形态）；缺省时自管连接并独立提交。
        """
        try:
            if conn is not None:
                if not self._table_exists(conn, VECTOR_TABLE):
                    return 0  # 无既有向量表：无向量可删（降级形态）
                return self._delete_rows(conn, annotation_id)
            if self._dimension is None and self._read_table_dimension() is None:
                return 0
            with closing(self._connect()) as own:
                deleted = self._delete_rows(own, annotation_id)
                own.commit()
                return deleted
        except sqlite3.Error as e:
            raise VectorStoreError(f"向量删除失败: {e}") from e

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        return row is not None

    def _delete_rows(self, conn: sqlite3.Connection, annotation_id: int) -> int:
        cursor = conn.execute(
            f"SELECT rowid FROM {VECTOR_TABLE} WHERE annotation_id = ?",
            (annotation_id,),
        )
        rowids = [(row[0],) for row in cursor.fetchall()]
        if not rowids:
            return 0
        conn.executemany(f"DELETE FROM {VECTOR_TABLE} WHERE rowid = ?", rowids)
        return len(rowids)

    def clear(self) -> None:
        """删表后按原维度重建（避免 vec0 全量 DELETE 的兼容性差异）。"""
        try:
            with closing(self._connect()) as conn:
                conn.execute(f"DROP TABLE IF EXISTS {VECTOR_TABLE}")
                conn.commit()
        except sqlite3.Error as e:
            raise VectorStoreError(f"清空向量表失败: {e}") from e
        self._ensure_table()
