from sqlalchemy import (
    Column,
    Integer,
    String,
    Float,
    Boolean,
    Text,
    ForeignKey,
    JSON,
    CheckConstraint,
    text,
)
from sqlalchemy.orm import relationship, Mapped, mapped_column, validates
from datetime import datetime
from typing import Optional, List
from src.video_agent.input_limits import (
    DEFAULT_TASK_MAX_WORKERS,
    MAX_TASK_MAX_WORKERS,
    MIN_TASK_MAX_WORKERS,
    validate_task_max_workers,
)
from src.video_agent.time_utils import utc_now

from .database import Base
from .utc_datetime import UTCDateTime


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(
            f"max_workers >= {MIN_TASK_MAX_WORKERS} "
            f"AND max_workers <= {MAX_TASK_MAX_WORKERS}",
            name="ck_tasks_max_workers_range",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(50), default="pending")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    started_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    total_videos: Mapped[int] = mapped_column(Integer, default=0)
    processed_videos: Mapped[int] = mapped_column(Integer, default=0)
    successful_videos: Mapped[int] = mapped_column(Integer, default=0)
    failed_videos: Mapped[int] = mapped_column(Integer, default=0)
    current_video: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    max_workers: Mapped[int] = mapped_column(Integer, default=DEFAULT_TASK_MAX_WORKERS)

    @validates("max_workers")
    def validate_max_workers(self, _key: str, value: int) -> int:
        return validate_task_max_workers(value)

    video_annotations: Mapped[List["VideoAnnotationRecord"]] = relationship(
        "VideoAnnotationRecord", back_populates="task", cascade="all, delete-orphan"
    )


class VideoAnnotationRecord(Base):
    __tablename__ = "video_annotations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    task_id: Mapped[int] = mapped_column(Integer, ForeignKey("tasks.id"), nullable=False)
    file_path: Mapped[str] = mapped_column(String(1000), nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(50), default="pending")
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    tags: Mapped[List] = mapped_column(JSON, default=list)
    duration_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    is_abnormal: Mapped[bool] = mapped_column(Boolean, default=False)
    abnormality_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    confidence_scores: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # 分段（Segment）列表 JSON 列：每项 {start_seconds, end_seconds, description}。
    # 起步形态，不拆独立表（ADR-0001）；旧记录无此列/值为 NULL 时按空分段处理
    segments: Mapped[Optional[List]] = mapped_column(JSON, default=list, nullable=True)
    # 持久关键帧列表：每项 {frame_idx, timestamp_sec, thumbnail_url}。
    # 缩略图由标注记录独占，旧记录 NULL 时在 API 层按空列表兼容。
    keyframes: Mapped[Optional[List]] = mapped_column(JSON, default=list, nullable=True)
    # 产出来源 Provider 的 preset 名称（工单 05）：仅多 Provider 降级链上写入，
    # 单 Provider（默认配置）时为 NULL，行为与改造前一致；旧记录按 NULL 处理
    provider_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    # 知识库入库标记（P1 工单 02）：入库成功置 True；旧记录按未入库处理
    indexed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))
    processing_timestamp: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    task: Mapped["Task"] = relationship("Task", back_populates="video_annotations")


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    value: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_system: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now
    )


class Setting(Base):
    __tablename__ = "settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    encrypted: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now
    )
