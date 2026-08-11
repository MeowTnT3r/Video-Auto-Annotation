"""
知识库服务层（P1 知识库层）。

模块划分：
- embedder：嵌入器（文本列表 → 向量列表），本机推理、懒加载单例
- vector_store：向量存储（双粒度向量写入/查询/删除/清空），首期 sqlite-vec
- fts_store：FTS5 旁路索引（双粒度文本落盘/删除/清空），trigram 分词
- service：知识库服务（编排入库与检索），Web 路由只依赖它

术语遵循根目录 CONTEXT.md 词汇表：知识库指三路索引整体，向量库仅指
语义索引存储实现。
"""
from .embedder import (
    DEFAULT_EMBEDDING_MODEL,
    SETTING_KEY_EMBEDDING_MODEL,
    BaseEmbedder,
    EmbedderError,
    SentenceTransformerEmbedder,
    get_embedder,
    get_embedder_by_name,
    get_embedding_model_name,
    reset_embedder_cache,
)
from .fts_store import (
    FTS_TABLE,
    FTSError,
    BaseFTSStore,
    FtsRecord,
    SqliteFTSStore,
)
from .service import (
    INGEST_FAILED,
    INGEST_INDEXED,
    INGEST_SKIPPED,
    IngestOutcome,
    KnowledgeService,
    SearchResult,
    build_knowledge_service,
    build_segment_texts,
    build_video_summary_text,
)
from .vector_store import (
    GRANULARITY_SEGMENT,
    GRANULARITY_VIDEO,
    BaseVectorStore,
    SqliteVecVectorStore,
    VectorHit,
    VectorRecord,
    VectorStoreError,
)

__all__ = [
    "DEFAULT_EMBEDDING_MODEL",
    "SETTING_KEY_EMBEDDING_MODEL",
    "BaseEmbedder",
    "EmbedderError",
    "SentenceTransformerEmbedder",
    "get_embedder",
    "get_embedder_by_name",
    "get_embedding_model_name",
    "reset_embedder_cache",
    "FTS_TABLE",
    "FTSError",
    "BaseFTSStore",
    "FtsRecord",
    "SqliteFTSStore",
    "INGEST_FAILED",
    "INGEST_INDEXED",
    "INGEST_SKIPPED",
    "IngestOutcome",
    "KnowledgeService",
    "SearchResult",
    "build_knowledge_service",
    "build_segment_texts",
    "build_video_summary_text",
    "GRANULARITY_SEGMENT",
    "GRANULARITY_VIDEO",
    "BaseVectorStore",
    "SqliteVecVectorStore",
    "VectorHit",
    "VectorRecord",
    "VectorStoreError",
]
