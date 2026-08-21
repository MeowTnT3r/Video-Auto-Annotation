from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from typing import Optional, List, Dict, Any
from enum import Enum
from uuid import UUID

from src.video_agent.input_limits import (
    DEFAULT_TASK_MAX_WORKERS,
    MAX_ANNOTATION_RECORD_DESCRIPTION_CHARS,
    MAX_SEGMENT_COUNT,
    MAX_SEGMENT_DESCRIPTION_CHARS,
    MAX_TAG_DESCRIPTION_CHARS,
    MAX_TAG_NAME_CHARS,
    MAX_TAG_VALUE_CHARS,
    MAX_TASK_NAME_CHARS,
    MAX_TASK_MAX_WORKERS,
    MIN_TASK_MAX_WORKERS,
    validate_annotation_record_description,
    validate_annotation_record_tags,
    validate_segments,
    validate_tag_description,
    validate_tag_name,
    validate_tag_value,
    validate_task_name,
)
from src.video_agent.time_utils import UTCAwareDateTime, utc_now

from .input_limits import (
    MAX_CHAT_MESSAGE_CHARS,
    MAX_THREAD_ID_CHARS,
    validate_chat_message,
    validate_thread_id,
)


class TaskStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PARTIAL = "partial"


class VideoStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class KeyframeResponse(BaseModel):
    frame_idx: int = Field(..., ge=0)
    timestamp_sec: float = Field(..., ge=0, allow_inf_nan=False)
    thumbnail_url: str


class TaskCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=MAX_TASK_NAME_CHARS, description="Task name")
    max_workers: int = Field(
        default=DEFAULT_TASK_MAX_WORKERS,
        ge=MIN_TASK_MAX_WORKERS,
        le=MAX_TASK_MAX_WORKERS,
        strict=True,
        description="Max concurrent workers",
    )
    video_paths: Optional[List[str]] = Field(
        default=None, description="Local video paths to process"
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return validate_task_name(value)


class TaskUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=MAX_TASK_NAME_CHARS)
    max_workers: Optional[int] = Field(
        None,
        ge=MIN_TASK_MAX_WORKERS,
        le=MAX_TASK_MAX_WORKERS,
        strict=True,
    )

    @field_validator("name")
    @classmethod
    def validate_optional_name(cls, value: str | None) -> str | None:
        return validate_task_name(value) if value is not None else None


class VideoAnnotationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: int
    file_path: str
    file_name: str
    status: VideoStatus
    description: Optional[str] = None
    tags: List[str] = Field(default_factory=list)
    duration_seconds: Optional[float] = None
    is_abnormal: bool = False
    abnormality_reason: Optional[str] = None
    confidence_scores: Optional[Dict[str, float]] = None
    segments: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    keyframes: List[KeyframeResponse] = Field(default_factory=list)
    provider_name: Optional[str] = None
    indexed: bool = False
    processing_timestamp: Optional[UTCAwareDateTime] = None
    error_message: Optional[str] = None

    @field_validator("segments", mode="before")
    @classmethod
    def coerce_segments(cls, v):
        # 旧记录（无 segments 列或值为 NULL）按空分段处理，不崩溃
        return v if v else []

    @field_validator("keyframes", mode="before")
    @classmethod
    def coerce_keyframes(cls, value):
        return value if value else []


class TaskResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    status: TaskStatus
    created_at: UTCAwareDateTime
    started_at: Optional[UTCAwareDateTime] = None
    completed_at: Optional[UTCAwareDateTime] = None
    total_videos: int = 0
    processed_videos: int = 0
    successful_videos: int = 0
    failed_videos: int = 0
    current_video: Optional[str] = None
    max_workers: int = DEFAULT_TASK_MAX_WORKERS
    progress: float = Field(default=0.0, description="Progress percentage (0-100)")

    @classmethod
    def from_orm_with_progress(cls, task):
        progress = 0.0
        if task.total_videos > 0:
            progress = round((task.processed_videos / task.total_videos) * 100, 1)
        data = {
            "id": task.id,
            "name": task.name,
            "status": task.status,
            "created_at": task.created_at,
            "started_at": task.started_at,
            "completed_at": task.completed_at,
            "total_videos": task.total_videos,
            "processed_videos": task.processed_videos,
            "successful_videos": task.successful_videos,
            "failed_videos": task.failed_videos,
            "current_video": task.current_video,
            "max_workers": task.max_workers,
            "progress": progress,
        }
        return cls(**data)


class TaskDetailResponse(TaskResponse):
    video_annotations: List[VideoAnnotationResponse] = Field(default_factory=list)


class TaskListResponse(BaseModel):
    tasks: List[TaskResponse]
    total: int


class TagCreate(BaseModel):
    name: str = Field(
        ..., min_length=1, max_length=MAX_TAG_NAME_CHARS, description="Display name of the tag"
    )
    value: str = Field(
        ...,
        min_length=1,
        max_length=MAX_TAG_VALUE_CHARS,
        description="Value used in API (e.g., 'daily_activity')",
    )
    description: Optional[str] = Field(
        None, max_length=MAX_TAG_DESCRIPTION_CHARS, description="Tag description"
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return validate_tag_name(value)

    @field_validator("value")
    @classmethod
    def validate_value(cls, value: str) -> str:
        return validate_tag_value(value)

    @field_validator("description")
    @classmethod
    def validate_optional_description(cls, value: str | None) -> str | None:
        return validate_tag_description(value) if value is not None else None


class TagUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=MAX_TAG_NAME_CHARS)
    description: Optional[str] = Field(None, max_length=MAX_TAG_DESCRIPTION_CHARS)
    is_active: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def validate_optional_name(cls, value: str | None) -> str | None:
        return validate_tag_name(value) if value is not None else None

    @field_validator("description")
    @classmethod
    def validate_optional_description(cls, value: str | None) -> str | None:
        return validate_tag_description(value) if value is not None else None


class TagResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    value: str
    description: Optional[str] = None
    is_system: bool = False
    is_active: bool = True
    created_at: UTCAwareDateTime
    updated_at: UTCAwareDateTime


class TagListResponse(BaseModel):
    tags: List[TagResponse]
    total: int


class SettingCreate(BaseModel):
    key: str = Field(..., min_length=1, max_length=100)
    value: str = Field(
        ..., max_length=131_072, description="Setting value (will be encrypted if sensitive)"
    )


class SettingUpdate(BaseModel):
    value: str = Field(..., max_length=131_072, description="New setting value")


class ProviderConfigurationUpdate(BaseModel):
    presets: List[Dict[str, Any]] = Field(..., min_length=1, max_length=20)
    current_provider: str = Field(..., min_length=1, max_length=16_384)
    fallback_chain: List[str] = Field(..., max_length=20)


class SettingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    key: str
    value: Optional[str] = Field(None, description="Decrypted value for display")
    encrypted: bool = False
    updated_at: UTCAwareDateTime


class SettingListResponse(BaseModel):
    settings: List[SettingResponse]
    total: int


class ProgressUpdate(BaseModel):
    task_id: int
    status: TaskStatus
    current_video: Optional[str] = None
    processed_videos: int = 0
    total_videos: int = 0
    successful_videos: int = 0
    failed_videos: int = 0
    progress: float = 0.0
    message: Optional[str] = None


class VideoProgressUpdate(BaseModel):
    task_id: int
    video_id: int
    file_name: str
    status: VideoStatus
    description: Optional[str] = None
    tags: List[str] = Field(default_factory=list)
    error_message: Optional[str] = None


class MessageResponse(BaseModel):
    message: str
    success: bool = True
    data: Optional[Dict[str, Any]] = None


class ChatRequest(BaseModel):
    """One user turn sent to the SSE conversation endpoint."""

    message: str = Field(
        ..., min_length=1, max_length=MAX_CHAT_MESSAGE_CHARS, description="用户消息"
    )
    thread_id: Optional[str] = Field(
        default=None, min_length=1, max_length=MAX_THREAD_ID_CHARS, description="会话标识"
    )
    run_id: UUID | None = Field(
        default=None,
        description="可选运行标识；使用同一值重试会重放已完成的 SSE 事件",
    )

    @field_validator("message")
    @classmethod
    def validate_message_size(cls, value: str) -> str:
        return validate_chat_message(value)

    @field_validator("thread_id")
    @classmethod
    def validate_optional_thread_id(cls, value: str | None) -> str | None:
        return validate_thread_id(value) if value is not None else None


class ChatCancelRequest(BaseModel):
    """Identify the active conversation run that should stop generating."""

    thread_id: str = Field(
        ..., min_length=1, max_length=MAX_THREAD_ID_CHARS, description="会话标识"
    )

    @field_validator("thread_id")
    @classmethod
    def validate_cancel_thread_id(cls, value: str) -> str:
        return validate_thread_id(value)


class ChatCancelResponse(BaseModel):
    """Report whether an active run accepted the cancellation signal."""

    thread_id: str
    cancelled: bool


class ErrorResponse(BaseModel):
    detail: str
    success: bool = False


class FileUploadResponse(BaseModel):
    filename: str
    file_path: str
    size: int
    message: str = "File uploaded successfully"


class AnnotationExportResponse(BaseModel):
    task_id: int
    task_name: str
    total_videos_processed: int
    successful_annotations: int
    failed_annotations: int
    annotations: List[VideoAnnotationResponse]
    processing_start_time: Optional[UTCAwareDateTime] = None
    processing_end_time: Optional[UTCAwareDateTime] = None
    export_timestamp: UTCAwareDateTime = Field(default_factory=utc_now)


class IngestResponse(BaseModel):
    """单条标注记录入库结果（P1 工单 02）：幂等入口，兼作重新入库。"""

    annotation_id: int
    status: str = Field(description="入库结果：indexed / skipped / failed")
    indexed: bool = Field(description="入库后标注记录的 indexed 标记")
    reason: Optional[str] = Field(default=None, description="跳过/失败原因")


class SegmentEditItem(BaseModel):
    """编辑请求中的单个分段：起止秒数 + 描述（与标注记录 segments JSON 形态对齐）。"""

    start_seconds: float = Field(..., ge=0, allow_inf_nan=False, description="起始秒数")
    end_seconds: float = Field(..., ge=0, allow_inf_nan=False, description="结束秒数")
    description: str = Field(
        ..., min_length=1, max_length=MAX_SEGMENT_DESCRIPTION_CHARS, description="分段描述"
    )


class AnnotationUpdateRequest(BaseModel):
    """最小标注编辑请求（P1 工单 05）：描述/标签/分段部分更新，至少提供一个字段。

    写入后该记录的 indexed 标记自动失效，其既有索引条目被清除。"""

    description: Optional[str] = Field(
        default=None,
        max_length=MAX_ANNOTATION_RECORD_DESCRIPTION_CHARS,
        description="整段描述",
    )
    tags: Optional[List[str]] = Field(default=None, description="标签列表（整体替换）")
    segments: Optional[List[SegmentEditItem]] = Field(
        default=None,
        max_length=MAX_SEGMENT_COUNT,
        description="分段列表（整体替换）",
    )

    @model_validator(mode="after")
    def require_at_least_one_field(self):
        if self.description is None and self.tags is None and self.segments is None:
            raise ValueError("至少提供一个可编辑字段（description / tags / segments）")
        if self.description is not None:
            self.description = validate_annotation_record_description(self.description)
        if self.tags is not None:
            self.tags = validate_annotation_record_tags(self.tags)
        if self.segments is not None:
            normalized = validate_segments([segment.model_dump() for segment in self.segments])
            self.segments = [SegmentEditItem(**segment) for segment in normalized]
        return self


class ReingestFailureItem(BaseModel):
    """批量重新入库失败明细，供设置页定位和后续处理。"""

    annotation_id: int
    file_name: str
    reason: str


class ReingestAllResponse(BaseModel):
    """批量重新入库结果（P1 工单 05）：先清索引、全部记录置未入库后逐条重建。"""

    total: int = Field(description="参与重建的已完成记录数")
    indexed: int = Field(description="重新入库成功条数")
    skipped: int = Field(description="按规则跳过条数（异常/无描述）")
    failed: int = Field(description="重新入库失败条数")
    failures: List[ReingestFailureItem] = Field(
        default_factory=list,
        description="失败记录明细；无失败时为默认空列表并从响应中省略",
    )


class SearchResultItem(BaseModel):
    """一条检索命中：标注记录标识 + 回源元数据 + RRF 融合分 + 命中召回路（P1 工单 04）。"""

    annotation_id: int
    file_name: str
    granularity: str = Field(description="命中粒度：video / segment")
    relevance: float = Field(description="RRF 融合分（越大越相关）")
    segment_index: Optional[int] = Field(
        default=None, description="分段级命中的分段序号；视频级命中为 null"
    )
    start_seconds: Optional[float] = Field(
        default=None, description="分段级命中的起始秒数；视频级命中为 null"
    )
    end_seconds: Optional[float] = Field(
        default=None, description="分段级命中的结束秒数；视频级命中为 null"
    )
    segment_description: Optional[str] = Field(
        default=None, description="分段级命中的分段描述；视频级命中为 null"
    )
    sources: List[str] = Field(default_factory=list, description="命中的召回路：vector / fts")


class SearchResponse(BaseModel):
    query: str
    total: int
    results: List[SearchResultItem]
    library_empty: bool = Field(
        default=False,
        description="知识库中没有任何已入库标注记录",
    )
    degraded: bool = Field(
        default=False,
        description="语义召回不可用，本次仅执行关键词召回",
    )
