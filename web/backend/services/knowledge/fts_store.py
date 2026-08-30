"""
知识库 FTS5 旁路索引存储（P1 工单 03）。

- 虚拟表建在业务库同文件内，与标注记录同事务域（ADR-0001）；行携带回指
  信息（标注记录标识 + 粒度 + 分段序号），检索命中后可回源取元数据
- 分词器选型：trigram。默认 unicode61 分词不适配中文；trigram 按三字符
  窗口切分，中文子串可精确召回，SQLite 3.34+ 内置（Windows Python 3.13
  发行版已满足）。留档于此，供工单 04 混合检索的关键词路直接复用

工单 03 落盘（写入/删除/清空）；工单 04 扩展关键词召回查询：查询文本
按带引号短语 MATCH（trigram 语义即子串召回），短于 3 字符的查询词
无法构成三元组，直接返回空召回而非报错。
"""
import logging
import sqlite3
from abc import ABC, abstractmethod
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

from ...database import SQLITE_BUSY_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)

#: 每操作新建连接的显式 busy timeout（毫秒）：并发写下由 SQLite 排队等待
#: 而非立即抛 database is locked（M3）
_BUSY_TIMEOUT_MS = int(SQLITE_BUSY_TIMEOUT_SECONDS * 1000)

#: FTS5 虚拟表名（业务库内的旁路索引）
FTS_TABLE = "fts_annotation_texts"


class FTSError(Exception):
    """FTS5 索引操作失败。"""


@dataclass(frozen=True)
class FtsRecord:
    """一条待落盘的 FTS 文本：入库文本 + 回指信息。

    segment_index：分段序号；视频级文本为 None。
    """

    annotation_id: int
    granularity: str
    segment_index: Optional[int]
    text: str


@dataclass(frozen=True)
class FtsHit:
    """一次关键词召回命中：回指信息；列表顺序即相关度序（bm25 rank 升序）。"""

    annotation_id: int
    granularity: str
    segment_index: Optional[int]


class BaseFTSStore(ABC):
    """FTS5 旁路索引抽象：文本落盘/关键词召回/按标注记录删除/清空。"""

    @abstractmethod
    def add(
        self, records: Sequence[FtsRecord], *, conn: Optional[sqlite3.Connection] = None
    ) -> None:
        """批量落盘 FTS 文本；传入 conn 时在调用方事务内执行且不提交。"""

    @abstractmethod
    def query(self, text: str, k: int) -> List[FtsHit]:
        """关键词召回：按相关度降序返回至多 k 条命中。"""

    @abstractmethod
    def delete_annotation(
        self, annotation_id: int, *, conn: Optional[sqlite3.Connection] = None
    ) -> int:
        """删除某标注记录的全部 FTS 行（两种粒度），返回删除条数。

        传入 conn 时在调用方事务内执行且不提交。
        """

    @abstractmethod
    def clear(self) -> None:
        """清空全部 FTS 行（与向量库 clear 对称，供未来全量重新入库复用）。"""


class SqliteFTSStore(BaseFTSStore):
    """FTS5（trigram 分词）实现，建在业务库同文件内。

    变更接口（add/delete_annotation）接受外部连接（conn 参数），参与
    知识库服务持有的单一事务（M2 入库原子写）；缺省时自管连接并独立提交。
    """

    def __init__(self, db_path: Union[str, Path]):
        self._db_path = str(db_path)
        self._ensure_table()

    def _connect(self) -> sqlite3.Connection:
        # FTS5 为 SQLite 内置模块，无需加载扩展
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        return conn

    def _ensure_table(self) -> None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
                (FTS_TABLE,),
            ).fetchone()
            if row is not None:
                return
            try:
                conn.execute(
                    f"CREATE VIRTUAL TABLE {FTS_TABLE} USING fts5("
                    "text, annotation_id UNINDEXED, granularity UNINDEXED, "
                    "segment_index UNINDEXED, tokenize='trigram')"
                )
                conn.commit()
            except sqlite3.Error as e:
                raise FTSError(f"FTS5 表创建失败: {e}") from e
            logger.info(f"Created FTS5 table '{FTS_TABLE}' (tokenize=trigram)")

    def add(
        self, records: Sequence[FtsRecord], *, conn: Optional[sqlite3.Connection] = None
    ) -> None:
        """批量落盘 FTS 文本；传入 conn 时参与调用方事务，不独立提交。"""
        if not records:
            return
        rows: List[Tuple[str, int, str, Optional[int]]] = [
            (record.text, record.annotation_id, record.granularity, record.segment_index)
            for record in records
        ]
        try:
            if conn is not None:
                conn.executemany(
                    f"INSERT INTO {FTS_TABLE}"
                    "(text, annotation_id, granularity, segment_index) "
                    "VALUES (?, ?, ?, ?)",
                    rows,
                )
                return
            with closing(self._connect()) as own:
                own.executemany(
                    f"INSERT INTO {FTS_TABLE}"
                    "(text, annotation_id, granularity, segment_index) "
                    "VALUES (?, ?, ?, ?)",
                    rows,
                )
                own.commit()
        except sqlite3.Error as e:
            raise FTSError(f"FTS 写入失败: {e}") from e

    def query(self, text: str, k: int) -> List[FtsHit]:
        phrase = (text or "").strip()
        if not phrase or k <= 0:
            return []
        # trigram 分词器：查询词短于 3 字符无法构成三元组，必然无命中
        if len(phrase) < 3:
            return []
        # 带引号短语 MATCH：引号内双引号转义，trigram 语义即子串召回
        match = '"' + phrase.replace('"', '""') + '"'
        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    f"SELECT annotation_id, granularity, segment_index "
                    f"FROM {FTS_TABLE} WHERE {FTS_TABLE} MATCH ? "
                    "ORDER BY rank LIMIT ?",
                    (match, k),
                ).fetchall()
        except sqlite3.Error as e:
            raise FTSError(f"FTS 召回失败: {e}") from e
        return [FtsHit(row[0], row[1], row[2]) for row in rows]

    def delete_annotation(
        self, annotation_id: int, *, conn: Optional[sqlite3.Connection] = None
    ) -> int:
        """删除某标注记录的全部 FTS 行（两种粒度），返回删除条数。

        传入 conn 时参与调用方事务，不独立提交。
        """
        try:
            if conn is not None:
                cursor = conn.execute(
                    f"DELETE FROM {FTS_TABLE} WHERE annotation_id = ?",
                    (annotation_id,),
                )
                return cursor.rowcount if cursor.rowcount >= 0 else 0
            with closing(self._connect()) as own:
                cursor = own.execute(
                    f"DELETE FROM {FTS_TABLE} WHERE annotation_id = ?",
                    (annotation_id,),
                )
                own.commit()
                return cursor.rowcount if cursor.rowcount >= 0 else 0
        except sqlite3.Error as e:
            raise FTSError(f"FTS 删除失败: {e}") from e

    def clear(self) -> None:
        try:
            with closing(self._connect()) as conn:
                conn.execute(f"DROP TABLE IF EXISTS {FTS_TABLE}")
                conn.commit()
        except sqlite3.Error as e:
            raise FTSError(f"清空 FTS 表失败: {e}") from e
        self._ensure_table()
