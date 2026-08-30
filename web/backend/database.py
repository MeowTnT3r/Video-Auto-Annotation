from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from pathlib import Path
import logging
import os
from typing import Any

from src.video_agent.input_limits import (
    DEFAULT_TASK_MAX_WORKERS,
    MAX_TASK_MAX_WORKERS,
    MIN_TASK_MAX_WORKERS,
)

logger = logging.getLogger(__name__)

DB_DIR = Path(__file__).parent.parent.parent / "data"
DB_DIR.mkdir(parents=True, exist_ok=True)
# 支持通过环境变量覆盖数据库路径（测试隔离用）
DB_PATH = Path(os.environ.get("VA_DB_PATH", str(DB_DIR / "video_annotation.db")))

SQLALCHEMY_DATABASE_URL = f"sqlite:///{DB_PATH}"
SQLITE_BUSY_TIMEOUT_SECONDS = 5.0
# P3.8 工单 03：busy_timeout 以毫秒落到每条连接的单一来源——主 engine 与
# 向量/FTS 每操作新建的独立连接（knowledge/vector_store、fts_store）共用。
SQLITE_BUSY_TIMEOUT_MS = int(SQLITE_BUSY_TIMEOUT_SECONDS * 1000)


def _apply_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
    """P3.8 工单 03：主 engine 每条新连接显式落定 busy_timeout 与 WAL。

    必须先设 busy_timeout 再切 WAL：首次模式切换需要短暂独占锁，须有排队等待兜底。
    WAL 是库文件级持久属性——新初始化的库与复制走的老库（回滚日志模式）都在首条
    连接上落定，此后对已处于 WAL 的库为幂等 no-op。
    """
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        cursor.execute("PRAGMA journal_mode = WAL")
    finally:
        cursor.close()


def create_business_engine(database_url: str, **engine_kwargs: Any) -> Engine:
    """创建业务库 engine：连接参数与 PRAGMA 注册集中于此，主 engine 与测试共用。"""
    engine = create_engine(
        database_url,
        connect_args={
            "check_same_thread": False,
            "timeout": SQLITE_BUSY_TIMEOUT_SECONDS,
        },
        **engine_kwargs,
    )
    # 内存库（sqlite://、sqlite:///:memory:）journal_mode 恒为 memory 且不可变更，
    # 不注册 WAL，保持既有内存测试库行为不变。
    if engine.url.database not in (None, "", ":memory:"):
        event.listens_for(engine, "connect")(_apply_sqlite_pragmas)
    return engine


engine = create_business_engine(SQLALCHEMY_DATABASE_URL)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    from .models import Task, VideoAnnotationRecord, Tag, Setting

    Base.metadata.create_all(bind=engine)
    _ensure_schema(engine)


def _ensure_schema(target_engine):
    """
    存量数据库轻量迁移：为旧库补齐新增列，并修复需要收紧的领域约束。

    工单 04：video_annotations 新增 segments JSON 列（ADR-0001 不拆独立表）；
    旧记录该列为 NULL，读取时按空分段处理。
    工单 05：video_annotations 新增 provider_name 列（产出来源标识）；
    旧记录该列为 NULL，按无来源标识处理。
    P1 工单 02：video_annotations 新增 indexed 列（知识库入库标记）；
    旧记录按未入库处理（默认 false）。
    P2.5 工单 07：video_annotations 新增 keyframes JSON 列；旧记录按空列表处理。
    P3.5 工单 01：修复非法 tasks.max_workers，并为旧库补充写入约束。
    """
    try:
        inspector = inspect(target_engine)
        table_names = inspector.get_table_names()
        if "tasks" in table_names:
            task_columns = {c["name"] for c in inspector.get_columns("tasks")}
            if "max_workers" in task_columns:
                with target_engine.begin() as conn:
                    repaired = conn.execute(
                        text(
                            "UPDATE tasks SET max_workers = :default_workers "
                            "WHERE max_workers IS NULL "
                            "OR max_workers < :min_workers "
                            "OR max_workers > :max_workers"
                        ),
                        {
                            "default_workers": DEFAULT_TASK_MAX_WORKERS,
                            "min_workers": MIN_TASK_MAX_WORKERS,
                            "max_workers": MAX_TASK_MAX_WORKERS,
                        },
                    )
                    conn.execute(
                        text(
                            "CREATE TRIGGER IF NOT EXISTS "
                            "trg_tasks_max_workers_insert "
                            "BEFORE INSERT ON tasks "
                            "WHEN NEW.max_workers IS NULL "
                            f"OR NEW.max_workers < {MIN_TASK_MAX_WORKERS} "
                            f"OR NEW.max_workers > {MAX_TASK_MAX_WORKERS} "
                            "BEGIN "
                            "SELECT RAISE(ABORT, 'invalid max_workers'); "
                            "END"
                        )
                    )
                    conn.execute(
                        text(
                            "CREATE TRIGGER IF NOT EXISTS "
                            "trg_tasks_max_workers_update "
                            "BEFORE UPDATE OF max_workers ON tasks "
                            "WHEN NEW.max_workers IS NULL "
                            f"OR NEW.max_workers < {MIN_TASK_MAX_WORKERS} "
                            f"OR NEW.max_workers > {MAX_TASK_MAX_WORKERS} "
                            "BEGIN "
                            "SELECT RAISE(ABORT, 'invalid max_workers'); "
                            "END"
                        )
                    )
                if repaired.rowcount:
                    logger.warning(
                        "Repaired %s task rows with invalid max_workers",
                        repaired.rowcount,
                    )

        if "video_annotations" not in table_names:
            return
        columns = {c["name"] for c in inspector.get_columns("video_annotations")}
        if "segments" not in columns:
            with target_engine.begin() as conn:
                conn.execute(text("ALTER TABLE video_annotations ADD COLUMN segments JSON"))
            logger.info("Migrated video_annotations: added 'segments' column")
        if "provider_name" not in columns:
            with target_engine.begin() as conn:
                conn.execute(
                    text("ALTER TABLE video_annotations ADD COLUMN provider_name VARCHAR(100)")
                )
            logger.info("Migrated video_annotations: added 'provider_name' column")
        if "indexed" not in columns:
            with target_engine.begin() as conn:
                conn.execute(
                    text(
                        "ALTER TABLE video_annotations ADD COLUMN indexed BOOLEAN NOT NULL DEFAULT 0"
                    )
                )
            logger.info("Migrated video_annotations: added 'indexed' column")
        if "keyframes" not in columns:
            with target_engine.begin() as conn:
                conn.execute(text("ALTER TABLE video_annotations ADD COLUMN keyframes JSON"))
            logger.info("Migrated video_annotations: added 'keyframes' column")
    except Exception as e:
        logger.error(f"Schema migration check failed: {e}")
        raise
