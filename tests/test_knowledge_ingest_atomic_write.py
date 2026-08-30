"""
P3.8 工单 02 — 知识库入库写入原子化测试（M2）：真实同库 SQLite 上的故障注入。

- 接缝（真实 sqlite-vec + FTS5 + 业务表同库）：业务表、vec0 虚拟表与 FTS5
  表建在同一临时文件（生产 ADR-0001 形态），服务以 sqlite_db_path 组装，
  入库写阶段走单连接单事务；验收不用 fake store。
- 故障注入四点：删旧向量后、删旧 FTS 后、写向量后、写 FTS 后——真实变更
  先执行、随后注入异常，每点以全新连接观察均为完整旧态（旧向量与旧 FTS
  行原样保留），失败落账 indexed=false，且幂等重入库可恢复。
- 成功路径：四个写操作与 indexed=true 同生共死；重入库后旧条目被原子
  替换，无孤儿索引。
"""
import os
import sqlite3
import sys
from contextlib import closing, contextmanager
from typing import List

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

# 原子写验收建立在真实 sqlite-vec + FTS5 同库之上（工单 02：fake store 不足以
# 作为验收依据）；扩展不可用时整体跳过而非报错
pytest.importorskip("sqlite_vec", reason="原子写验收依赖真实 sqlite-vec 扩展")

from tests.test_knowledge_ingest_search import (
    FakeEmbedder,
    FakeFTSStore,
    FakeVectorStore,
)
from web.backend.models import Task, VideoAnnotationRecord
from web.backend.services.knowledge.fts_store import FTSError, SqliteFTSStore
from web.backend.services.knowledge.service import (
    INGEST_FAILED,
    INGEST_INDEXED,
    KnowledgeService,
)
from web.backend.services.knowledge.vector_store import (
    SqliteVecVectorStore,
    VectorStoreError,
)


@contextmanager
def _vec_connect(db_path):
    """打开加载了 sqlite-vec 扩展的全新连接（vec0 虚拟表需扩展在场）。"""
    import sqlite_vec

    conn = sqlite3.connect(db_path)
    try:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        yield conn
    finally:
        conn.close()


def _vec_rows(db_path) -> List[tuple]:
    """全新连接观察向量表（不含 embedding 字节，回指信息足以判态）。"""
    with _vec_connect(db_path) as conn:
        return conn.execute(
            "SELECT annotation_id, granularity, segment_index "
            "FROM vec_annotation_vectors ORDER BY rowid"
        ).fetchall()


def _fts_rows(db_path) -> List[tuple]:
    """全新连接观察 FTS 行（含文本，可判内容级旧态/新态）。"""
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute(
            "SELECT annotation_id, granularity, segment_index, text "
            "FROM fts_annotation_texts ORDER BY rowid"
        ).fetchall()


def _indexed_flag(db_path, record_id: int) -> bool:
    with closing(sqlite3.connect(db_path)) as conn:
        row = conn.execute(
            "SELECT indexed FROM video_annotations WHERE id = ?", (record_id,)
        ).fetchone()
    assert row is not None
    return bool(row[0])


_TWO_SEGMENTS = [
    {"start_seconds": 0.0, "end_seconds": 5.0, "description": "车辆驶入画面"},
    {"start_seconds": 5.0, "end_seconds": 9.0, "description": "行人经过大门"},
]


@pytest.fixture
def colocated(tmp_path):
    """业务表、向量表与 FTS5 表同处一个临时文件（生产 ADR-0001 形态）。

    返回 (make_service, session 工厂, 库文件路径)；make_service 每次组装
    全新嵌入器与存储实例，模拟按请求组装的真实路径。
    """
    db_path = tmp_path / "atomic.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    import web.backend.models  # noqa: F401  确保模型注册到 Base
    from web.backend.database import Base

    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def make_service() -> KnowledgeService:
        return KnowledgeService(
            FakeEmbedder(),
            SqliteVecVectorStore(db_path, dimension=3),
            SqliteFTSStore(db_path),
            sqlite_db_path=db_path,
        )

    yield make_service, factory, db_path
    engine.dispose()


def _seed_record(factory, **overrides) -> int:
    """建任务并插入一条已完成标注记录，返回记录 id。"""
    fields = dict(
        file_path="/tmp/v.mp4",
        file_name="v.mp4",
        status="completed",
        description="旧内容车辆驶入",
        tags=[],
        segments=_TWO_SEGMENTS,
    )
    fields.update(overrides)
    db: Session = factory()
    try:
        task = Task(name="atomic-task", total_videos=1)
        db.add(task)
        db.commit()
        db.refresh(task)
        record = VideoAnnotationRecord(task_id=task.id, **fields)
        db.add(record)
        db.commit()
        db.refresh(record)
        return record.id
    finally:
        db.close()


def _ingest(factory, service: KnowledgeService, record_id: int):
    db = factory()
    try:
        live = db.get(VideoAnnotationRecord, record_id)
        outcome = service.ingest_annotation(db, live)
        live_indexed = live.indexed
        return outcome, live_indexed
    finally:
        db.close()


def _update_description(factory, record_id: int, description: str) -> None:
    db = factory()
    try:
        live = db.get(VideoAnnotationRecord, record_id)
        live.description = description
        db.commit()
    finally:
        db.close()


def _inject_failure_after_real_call(
    service: KnowledgeService, store_attr: str, method_name: str, error: Exception
) -> None:
    """故障注入：真实变更先执行、随后抛出（注入点位于该变更之后）。"""
    store = getattr(service, store_attr)
    real = getattr(store, method_name)

    def failing(*args, **kwargs):
        real(*args, **kwargs)
        raise error

    setattr(store, method_name, failing)


#: 四个注入点：（服务内存储属性, 方法, 注入异常）——真实变更成功执行后失败
_FAILURE_POINTS = {
    "vector_delete": ("_vector_store", "delete_annotation", VectorStoreError("向量删除失败")),
    "fts_delete": ("_fts_store", "delete_annotation", FTSError("FTS 删除失败")),
    "vector_add": ("_vector_store", "add", VectorStoreError("向量写入失败")),
    "fts_add": ("_fts_store", "add", FTSError("FTS 写入失败")),
}


class TestAtomicWriteOnRealSqlite:
    def test_success_replaces_index_and_sets_indexed_together(self, colocated):
        """成功路径：四个写操作与 indexed=true 同生共死，旧条目原子替换。"""
        make_service, factory, db_path = colocated
        record_id = _seed_record(factory)
        outcome, _ = _ingest(factory, make_service(), record_id)
        assert outcome.status == INGEST_INDEXED

        _update_description(factory, record_id, "新内容人员走动")
        outcome, _ = _ingest(factory, make_service(), record_id)
        assert outcome.status == INGEST_INDEXED

        # 全新连接观察：新态完整——新向量、新文本、indexed=true 同现
        assert _vec_rows(db_path) == [
            (record_id, "video", -1),
            (record_id, "segment", 0),
            (record_id, "segment", 1),
        ]
        fts_texts = [row[3] for row in _fts_rows(db_path)]
        assert fts_texts == ["新内容人员走动", "车辆驶入画面", "行人经过大门"]
        assert _indexed_flag(db_path, record_id) is True
        assert not any("旧内容" in text for text in fts_texts)  # 无旧态残留

    @pytest.mark.parametrize("point", sorted(_FAILURE_POINTS))
    def test_fault_injection_rolls_back_to_complete_old_state(self, colocated, point):
        """四个注入点各自以全新连接观察均为完整旧态，重入库可恢复。"""
        make_service, factory, db_path = colocated
        record_id = _seed_record(factory)
        outcome, _ = _ingest(factory, make_service(), record_id)
        assert outcome.status == INGEST_INDEXED
        old_vec = _vec_rows(db_path)
        old_fts = _fts_rows(db_path)
        assert old_vec and old_fts  # 旧态非空，可判回滚

        _update_description(factory, record_id, "新内容人员走动")
        store_attr, method_name, error = _FAILURE_POINTS[point]
        service = make_service()
        _inject_failure_after_real_call(service, store_attr, method_name, error)
        outcome, live_indexed = _ingest(factory, service, record_id)
        assert outcome.status == INGEST_FAILED  # 失败不向调用方抛出
        assert live_indexed is False  # 会话内可见失败落账

        # 全新连接观察：完整旧态 + 失败落账 indexed=false
        assert _vec_rows(db_path) == old_vec
        assert _fts_rows(db_path) == old_fts
        assert _indexed_flag(db_path, record_id) is False

        # 幂等重入库可恢复：新态完整，旧视频级文本被替换
        outcome, _ = _ingest(factory, make_service(), record_id)
        assert outcome.status == INGEST_INDEXED
        assert _indexed_flag(db_path, record_id) is True
        fts_texts = [row[3] for row in _fts_rows(db_path)]
        assert "新内容人员走动" in fts_texts
        assert not any("旧内容" in text for text in fts_texts)
        assert len(_vec_rows(db_path)) == len(old_vec)  # 无重复向量

    def test_first_ingest_failure_leaves_no_orphan_index(self, colocated):
        """首次入库（无旧索引）中途故障：不留下任何索引行，无孤儿索引。"""
        make_service, factory, db_path = colocated
        record_id = _seed_record(factory)
        service = make_service()
        _inject_failure_after_real_call(
            service, "_vector_store", "add", VectorStoreError("向量写入失败")
        )
        outcome, _ = _ingest(factory, service, record_id)
        assert outcome.status == INGEST_FAILED
        assert _vec_rows(db_path) == []  # 未留下半写向量
        assert _fts_rows(db_path) == []  # 未留下半写 FTS 行
        assert _indexed_flag(db_path, record_id) is False

        outcome, _ = _ingest(factory, make_service(), record_id)
        assert outcome.status == INGEST_INDEXED
        assert len(_vec_rows(db_path)) == 3

    def test_degraded_vector_store_fails_clean_without_partial_writes(self, colocated, tmp_path):
        """嵌入器未就绪的降级形态（无向量表）：删除按 0 处理、写入拒绝，
        事务回滚后 FTS 与业务表不出现部分写入。"""
        make_service, factory, db_path = colocated
        record_id = _seed_record(factory)

        degraded_service = KnowledgeService(
            FakeEmbedder(),
            SqliteVecVectorStore(db_path, dimension=None),  # 维度未知，未建向量表
            SqliteFTSStore(db_path),
            sqlite_db_path=db_path,
        )
        outcome, live_indexed = _ingest(factory, degraded_service, record_id)
        assert outcome.status == INGEST_FAILED
        assert live_indexed is False
        assert _fts_rows(db_path) == []  # FTS 未写入
        assert _indexed_flag(db_path, record_id) is False


class TestLegacyPathWithoutSharedDbPath:
    def test_service_without_db_path_keeps_self_managed_store_commits(self, memory_db):
        """未配置 sqlite_db_path（单元测试假存储形态）沿用既有路径。"""
        service = KnowledgeService(FakeEmbedder(), FakeVectorStore(), FakeFTSStore())
        db = memory_db()
        try:
            task = Task(name="legacy-task", total_videos=1)
            db.add(task)
            db.commit()
            db.refresh(task)
            record = VideoAnnotationRecord(
                task_id=task.id,
                file_path="/tmp/v.mp4",
                file_name="v.mp4",
                status="completed",
                description="夜间有车辆经过",
                tags=[],
            )
            db.add(record)
            db.commit()
            db.refresh(record)
            record_id = record.id
        finally:
            db.close()
        outcome, _ = _ingest(memory_db, service, record_id)
        assert outcome.status == INGEST_INDEXED
        assert len(service._vector_store.records) == 1
        assert len(service._fts_store.records) == 1


class TestInvalidateAnnotationAtomic:
    def test_invalidate_removes_index_and_flag_together(self, colocated):
        """失效路径：删向量、删 FTS 行与置未入库同一事务；挂起编辑一并落盘。"""
        make_service, factory, db_path = colocated
        record_id = _seed_record(factory)
        outcome, _ = _ingest(factory, make_service(), record_id)
        assert outcome.status == INGEST_INDEXED
        assert _vec_rows(db_path) and _fts_rows(db_path)

        db = factory()
        try:
            live = db.get(VideoAnnotationRecord, record_id)
            live.description = "编辑后的描述"  # 路由同型：编辑挂起在会话上
            make_service().invalidate_annotation(db, live)
            assert live.indexed is False
        finally:
            db.close()

        # 全新连接观察：索引清空、未入库、挂起编辑已随失效路径提交
        assert _vec_rows(db_path) == []
        assert _fts_rows(db_path) == []
        assert _indexed_flag(db_path, record_id) is False
        with closing(sqlite3.connect(db_path)) as conn:
            row = conn.execute(
                "SELECT description FROM video_annotations WHERE id = ?", (record_id,)
            ).fetchone()
        assert row[0] == "编辑后的描述"

    def test_invalidate_failure_keeps_complete_old_state(self, colocated):
        """失效中途故障（真实删除执行后注入）：全新连接观察均为完整旧态。"""
        make_service, factory, db_path = colocated
        record_id = _seed_record(factory)
        outcome, _ = _ingest(factory, make_service(), record_id)
        assert outcome.status == INGEST_INDEXED
        old_vec, old_fts = _vec_rows(db_path), _fts_rows(db_path)

        service = make_service()
        _inject_failure_after_real_call(
            service, "_fts_store", "delete_annotation", FTSError("FTS 删除失败")
        )
        db = factory()
        try:
            live = db.get(VideoAnnotationRecord, record_id)
            live.description = "编辑后的描述"
            with pytest.raises(FTSError):
                service.invalidate_annotation(db, live)
        finally:
            db.close()  # 会话上挂起的编辑随关闭回滚

        assert _vec_rows(db_path) == old_vec
        assert _fts_rows(db_path) == old_fts
        assert _indexed_flag(db_path, record_id) is True
        with closing(sqlite3.connect(db_path)) as conn:
            row = conn.execute(
                "SELECT description FROM video_annotations WHERE id = ?", (record_id,)
            ).fetchone()
        assert row[0] == "旧内容车辆驶入"

    def test_invalidate_legacy_path_keeps_self_managed_commits(self, memory_db):
        """未配置 sqlite_db_path（假存储形态）的失效沿用既有自管提交路径。"""
        service = KnowledgeService(FakeEmbedder(), FakeVectorStore(), FakeFTSStore())
        db = memory_db()
        try:
            task = Task(name="legacy-invalidate", total_videos=1)
            db.add(task)
            db.commit()
            db.refresh(task)
            record = VideoAnnotationRecord(
                task_id=task.id,
                file_path="/tmp/v.mp4",
                file_name="v.mp4",
                status="completed",
                description="夜间有车辆经过",
                tags=[],
            )
            db.add(record)
            db.commit()
            db.refresh(record)
            service.ingest_annotation(db, record)
            assert len(service._vector_store.records) == 1
            service.invalidate_annotation(db, record)
            assert record.indexed is False
            assert service._vector_store.records == []
            assert service._fts_store.records == []
        finally:
            db.close()


@pytest.fixture
def memory_db():
    """内存业务库 session 工厂（含 tasks/video_annotations 表）。"""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    import web.backend.models  # noqa: F401  确保模型注册到 Base
    from web.backend.database import Base

    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    yield factory
    engine.dispose()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
