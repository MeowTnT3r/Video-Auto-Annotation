"""
知识库 FTS5 旁路索引存储（P1 工单 03）。

- 虚拟表建在业务库同文件内，与标注记录同事务域（ADR-0001）；行携带回指
  信息（标注记录标识 + 粒度 + 分段序号），检索命中后可回源取元数据
- 分词器选型：trigram。默认 unicode61 分词不适配中文；trigram 按三字符
  窗口切分，中文子串可精确召回，SQLite 3.34+ 内置（Windows Python 3.13
  发行版已满足）。留档于此，供工单 04 混合检索的关键词路直接复用

本工单只落盘（写入/删除/清空）；关键词召回查询由工单 04（混合检索）扩展。
"""
import logging
import sqlite3
from abc import ABC, abstractmethod
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

logger = logging.getLogger(__name__)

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


class BaseFTSStore(ABC):
    """FTS5 旁路索引抽象：文本落盘/按标注记录删除/清空。"""

    @abstractmethod
    def add(self, records: Sequence[FtsRecord]) -> None:
        """批量落盘 FTS 文本。"""

    @abstractmethod
    def delete_annotation(self, annotation_id: int) -> int:
        """删除某标注记录的全部 FTS 行（两种粒度），返回删除条数。"""

    @abstractmethod
    def clear(self) -> None:
        """清空全部 FTS 行（与向量库 clear 对称，供未来全量重新入库复用）。"""


class SqliteFTSStore(BaseFTSStore):
    """FTS5（trigram 分词）实现，建在业务库同文件内。"""

    def __init__(self, db_path: Union[str, Path]):
        self._db_path = str(db_path)
        self._ensure_table()

    def _connect(self) -> sqlite3.Connection:
        # FTS5 为 SQLite 内置模块，无需加载扩展
        return sqlite3.connect(self._db_path, check_same_thread=False)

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

    def add(self, records: Sequence[FtsRecord]) -> None:
        if not records:
            return
        rows: List[Tuple[str, int, str, Optional[int]]] = [
            (record.text, record.annotation_id, record.granularity, record.segment_index)
            for record in records
        ]
        try:
            with closing(self._connect()) as conn:
                conn.executemany(
                    f"INSERT INTO {FTS_TABLE}"
                    "(text, annotation_id, granularity, segment_index) "
                    "VALUES (?, ?, ?, ?)",
                    rows,
                )
                conn.commit()
        except sqlite3.Error as e:
            raise FTSError(f"FTS 写入失败: {e}") from e

    def delete_annotation(self, annotation_id: int) -> int:
        try:
            with closing(self._connect()) as conn:
                cursor = conn.execute(
                    f"DELETE FROM {FTS_TABLE} WHERE annotation_id = ?",
                    (annotation_id,),
                )
                conn.commit()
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
