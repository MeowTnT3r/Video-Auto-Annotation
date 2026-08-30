"""P3.8 工单 03：业务库 WAL 与连接层并发韧性（修复 M3）。

全部使用 tmp 路径库文件，绝不触碰 data/video_annotation.db 真实库；
主 engine 经子进程 + VA_DB_PATH 验证，其余经 create_business_engine 共用同一代码路径。
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from web.backend.database import (
    SQLITE_BUSY_TIMEOUT_SECONDS,
    Base,
    create_business_engine,
)
from web.backend.models import Task

REPO_ROOT = Path(__file__).resolve().parents[1]
WRITER_COUNT = 20
ROWS_PER_WRITER = 20
EXPECTED_BUSY_TIMEOUT_MS = 5000


def _make_factory(engine):
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


def _run_concurrent_writers(factory, *, interleave_reads: bool) -> list[Exception]:
    """WRITER_COUNT 个线程对齐起跑后并发写入，收集全部异常（含 database is locked）。"""
    errors: list[Exception] = []
    barrier = threading.Barrier(WRITER_COUNT)

    def writer(worker_id: int) -> None:
        barrier.wait()
        try:
            with factory() as session:
                for i in range(ROWS_PER_WRITER):
                    session.add(Task(name=f"压测-{worker_id}-{i}", status="pending"))
                    session.commit()
                    if interleave_reads and i % 5 == 0:
                        session.execute(select(func.count()).select_from(Task)).scalar_one()
        except Exception as exc:  # noqa: BLE001 — 收集任何异常用于断言
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(w,)) for w in range(WRITER_COUNT)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert all(not thread.is_alive() for thread in threads), "写入线程未在超时内完成"
    return errors


# -- 主 engine（子进程经 VA_DB_PATH 验证真实模块导入路径） -----------------------


def test_main_engine_enables_wal_and_busy_timeout(tmp_path: Path) -> None:
    db_file = tmp_path / "main_engine.db"
    script = textwrap.dedent(
        """
        import os, sqlite3, sys

        sys.path.insert(0, os.environ["REPO_ROOT"])
        from sqlalchemy import text

        import web.backend.database as db

        db.init_db()
        with db.engine.connect() as conn:
            print("journal_mode:", conn.execute(text("PRAGMA journal_mode")).scalar())
            print("busy_timeout:", conn.execute(text("PRAGMA busy_timeout")).scalar())
        db.engine.dispose()
        # 不加任何 pragma 的裸连接：证明 WAL 已持久进库文件头
        raw = sqlite3.connect(os.environ["VA_DB_PATH"])
        print("persisted:", raw.execute("PRAGMA journal_mode").fetchone()[0])
        raw.close()
        """
    )
    env = {
        **os.environ,
        "REPO_ROOT": str(REPO_ROOT),
        "VA_DB_PATH": str(db_file),
    }
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        cwd=str(REPO_ROOT),
    )
    assert result.returncode == 0, f"子进程失败:\n{result.stdout}\n{result.stderr}"
    lines = dict(
        line.split(": ", 1) for line in result.stdout.splitlines() if ": " in line
    )
    assert lines["journal_mode"] == "wal"
    assert lines["busy_timeout"] == str(EXPECTED_BUSY_TIMEOUT_MS)
    assert lines["persisted"] == "wal"


# -- create_business_engine 共用代码路径 --------------------------------------


def test_fresh_database_persists_wal_across_connections(tmp_path: Path) -> None:
    db_file = tmp_path / "fresh.db"
    engine = create_business_engine(f"sqlite:///{db_file}")
    try:
        Base.metadata.create_all(bind=engine)
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
    finally:
        engine.dispose()
    raw = sqlite3.connect(db_file)
    try:
        assert raw.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        raw.close()


def test_legacy_rollback_journal_file_upgrades_to_wal(tmp_path: Path) -> None:
    """复制走的老库文件（回滚日志模式）由主 engine 首条连接切换为 WAL，数据不丢。"""
    db_file = tmp_path / "legacy.db"
    raw = sqlite3.connect(db_file)
    try:
        raw.execute("CREATE TABLE legacy (id INTEGER PRIMARY KEY, value TEXT)")
        raw.execute("INSERT INTO legacy (value) VALUES ('旧数据')")
        raw.commit()
        assert raw.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        raw.close()

    engine = create_business_engine(f"sqlite:///{db_file}")
    try:
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
    finally:
        engine.dispose()

    raw = sqlite3.connect(db_file)
    try:
        assert raw.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert raw.execute("SELECT count(*) FROM legacy").fetchone()[0] == 1
    finally:
        raw.close()


def test_business_engine_busy_timeout_is_5000(tmp_path: Path) -> None:
    assert SQLITE_BUSY_TIMEOUT_SECONDS == 5.0
    engine = create_business_engine(f"sqlite:///{tmp_path / 'busy.db'}")
    try:
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA busy_timeout")).scalar() == (
                EXPECTED_BUSY_TIMEOUT_MS
            )
    finally:
        engine.dispose()


def test_store_connections_share_busy_timeout(tmp_path: Path) -> None:
    """向量/FTS 每操作新建的独立连接与主 engine 对齐同一 busy_timeout 来源。"""
    from web.backend.services.knowledge.fts_store import SqliteFTSStore
    from web.backend.services.knowledge.vector_store import SqliteVecVectorStore

    fts_conn = SqliteFTSStore(tmp_path / "business.db")._connect()
    try:
        assert fts_conn.execute("PRAGMA busy_timeout").fetchone()[0] == (
            EXPECTED_BUSY_TIMEOUT_MS
        )
    finally:
        fts_conn.close()

    pytest.importorskip("sqlite_vec")
    vec_conn = SqliteVecVectorStore(tmp_path / "vector.db", dimension=4)._connect()
    try:
        assert vec_conn.execute("PRAGMA busy_timeout").fetchone()[0] == (
            EXPECTED_BUSY_TIMEOUT_MS
        )
    finally:
        vec_conn.close()


# -- 内存测试库模式不回退 ------------------------------------------------------


def test_memory_database_pattern_unaffected() -> None:
    """tests/conftest.py 的 db_session/StaticPool 内存库模式保持 journal_mode=memory。"""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    try:
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA journal_mode")).scalar() == "memory"
    finally:
        engine.dispose()


def test_business_engine_skips_wal_for_memory_url() -> None:
    engine = create_business_engine("sqlite://")
    try:
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA journal_mode")).scalar() == "memory"
    finally:
        engine.dispose()


# -- 并发韧性 -----------------------------------------------------------------


def test_reader_snapshot_does_not_block_concurrent_writers(tmp_path: Path) -> None:
    """确定性判别用例：长读事务持锁时写者仍全部落库。

    回滚日志模式下长读事务的 SHARED 锁会让全部写提交在 busy_timeout 后报
    `database is locked`；WAL 下读快照与写互不阻塞，应确定性通过。
    """
    db_file = tmp_path / "snapshot.db"
    engine = create_business_engine(
        f"sqlite:///{db_file}", pool_size=25, max_overflow=0
    )
    factory = _make_factory(engine)
    Base.metadata.create_all(bind=engine)

    # 读者用裸 sqlite3 连接显式 BEGIN 持有读快照（模拟向量/FTS 独立连接这类外部读者；
    # pysqlite 默认隔离级别下 SQLAlchemy 的 SELECT 不开事务，无法经 Session 持快照）
    reader = sqlite3.connect(db_file, timeout=SQLITE_BUSY_TIMEOUT_SECONDS)
    reader.execute("BEGIN")
    snapshot_before = reader.execute("SELECT count(*) FROM tasks").fetchone()[0]
    try:
        errors = _run_concurrent_writers(factory, interleave_reads=False)
        assert errors == [], f"并发写入出现异常: {errors!r}"
        # WAL 读快照稳定：读事务期间看不到其他事务的提交
        assert reader.execute("SELECT count(*) FROM tasks").fetchone()[0] == (
            snapshot_before
        )
    finally:
        reader.rollback()
        reader.close()

    with factory() as session:
        total = session.execute(select(func.count()).select_from(Task)).scalar_one()
    assert total == snapshot_before + WRITER_COUNT * ROWS_PER_WRITER
    engine.dispose()


def test_full_concurrency_writes_never_hit_database_locked(tmp_path: Path) -> None:
    """20 worker 对齐起跑，每线程 20 次提交并穿插读：无任何 database is locked。"""
    engine = create_business_engine(
        f"sqlite:///{tmp_path / 'stress.db'}", pool_size=25, max_overflow=0
    )
    factory = _make_factory(engine)
    Base.metadata.create_all(bind=engine)
    try:
        errors = _run_concurrent_writers(factory, interleave_reads=True)
        assert errors == [], f"并发写入出现异常: {errors!r}"
        with factory() as session:
            total = session.execute(
                select(func.count()).select_from(Task)
            ).scalar_one()
        assert total == WRITER_COUNT * ROWS_PER_WRITER
    finally:
        engine.dispose()


# -- WAL 运行时文件与既有流程 ---------------------------------------------------


def test_wal_sidecar_files_merge_back_after_connections_close(tmp_path: Path) -> None:
    """连接全部关闭后 -wal/-shm 合并回主文件并删除：库关闭后复制/删除主文件不丢数据。"""
    db_file = tmp_path / "business.db"
    engine = create_business_engine(f"sqlite:///{db_file}")
    factory = _make_factory(engine)
    Base.metadata.create_all(bind=engine)
    with factory() as session:
        session.add(Task(name="WAL 收尾", status="pending"))
        session.commit()
    engine.dispose()

    assert not Path(str(db_file) + "-wal").exists()
    assert not Path(str(db_file) + "-shm").exists()

    raw = sqlite3.connect(db_file)
    try:
        assert raw.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
    finally:
        raw.close()
