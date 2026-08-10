"""
知识库服务层（P1 知识库层）。

模块划分（三个可独立替换的抽象）：
- embedder：嵌入器（文本列表 → 向量列表），本机推理、懒加载单例
- vector_store：向量存储（双粒度向量写入/查询/删除/清空），首期 sqlite-vec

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
    "GRANULARITY_SEGMENT",
    "GRANULARITY_VIDEO",
    "BaseVectorStore",
    "SqliteVecVectorStore",
    "VectorHit",
    "VectorRecord",
    "VectorStoreError",
]
