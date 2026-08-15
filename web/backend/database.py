from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from pathlib import Path
import logging
import os

logger = logging.getLogger(__name__)

DB_DIR = Path(__file__).parent.parent.parent / "data"
DB_DIR.mkdir(parents=True, exist_ok=True)
# 支持通过环境变量覆盖数据库路径（测试隔离用）
DB_PATH = Path(os.environ.get("VA_DB_PATH", str(DB_DIR / "video_annotation.db")))

SQLALCHEMY_DATABASE_URL = f"sqlite:///{DB_PATH}"
SQLITE_BUSY_TIMEOUT_SECONDS = 5.0

engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={
        "check_same_thread": False,
        "timeout": SQLITE_BUSY_TIMEOUT_SECONDS,
    },
)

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
    存量数据库轻量迁移：为旧库补齐新增列，不迁移、不回填数据。

    工单 04：video_annotations 新增 segments JSON 列（ADR-0001 不拆独立表）；
    旧记录该列为 NULL，读取时按空分段处理。
    工单 05：video_annotations 新增 provider_name 列（产出来源标识）；
    旧记录该列为 NULL，按无来源标识处理。
    P1 工单 02：video_annotations 新增 indexed 列（知识库入库标记）；
    旧记录按未入库处理（默认 false）。
    P2.5 工单 07：video_annotations 新增 keyframes JSON 列；旧记录按空列表处理。
    """
    try:
        inspector = inspect(target_engine)
        if "video_annotations" not in inspector.get_table_names():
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
