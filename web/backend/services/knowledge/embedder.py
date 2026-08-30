"""
知识库嵌入器（Embedder）抽象与本地实现（P1 工单 01）。

- BaseEmbedder：文本列表 → 向量列表的抽象接口，测试可注入确定性假实现
- SentenceTransformerEmbedder：sentence-transformers 本地推理，首次使用才
  加载模型（懒加载），加载失败抛 EmbedderError 且不缓存半成品
- 模型名取自 Setting 表 embedding_model 键（ADR-0002 配置权威）；缺失或
  非法配置明确失败；进程内按模型名单例复用，切换模型（如升级
  bge-m3）只需改设置键，加载互不影响
"""
import logging
import threading
from abc import ABC, abstractmethod
from typing import Dict, List

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models import Setting

logger = logging.getLogger(__name__)

#: Setting 表嵌入模型键
SETTING_KEY_EMBEDDING_MODEL = "embedding_model"

#: 默认嵌入模型（中文语义 + CPU 推理效率均衡；抽检不达标时切 bge-m3）。
#: 必须写完整仓库标识：短名在新环境首次下载时会回退到不存在的
#: sentence-transformers/ 前缀仓库而 401（真实演示验证，P1 工单 04）
DEFAULT_EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"


class EmbedderError(Exception):
    """嵌入器加载或推理失败。"""


class BaseEmbedder(ABC):
    """嵌入器抽象：文本列表 → 向量列表。"""

    @property
    @abstractmethod
    def model_name(self) -> str:
        """嵌入模型标识。"""

    @abstractmethod
    def embed(self, texts: List[str]) -> List[List[float]]:
        """把文本列表嵌入为向量列表（与输入一一对应）。"""

    @abstractmethod
    def dimension(self) -> int:
        """向量维度。"""


class SentenceTransformerEmbedder(BaseEmbedder):
    """sentence-transformers 本地推理嵌入器（完全本机，不触云）。"""

    def __init__(self, model_name: str):
        self._model_name = model_name
        self._model = None  # 首次使用时才加载
        self._load_lock = threading.Lock()

    @property
    def model_name(self) -> str:
        return self._model_name

    def _load(self):
        """懒加载模型；失败抛 EmbedderError，不缓存半成品以便重试。"""
        if self._model is not None:
            return self._model
        with self._load_lock:
            if self._model is not None:
                return self._model
            # 调用时导入：构造路径不触碰 sentence_transformers
            from sentence_transformers import SentenceTransformer

            logger.info(f"Loading embedding model '{self._model_name}' (first use)...")
            try:
                self._model = SentenceTransformer(self._model_name)
            except Exception as e:
                raise EmbedderError(
                    f"嵌入模型 '{self._model_name}' 加载失败: {e}"
                ) from e
            return self._model

    def embed(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        try:
            vectors = self._load().encode(list(texts), normalize_embeddings=True)
        except EmbedderError:
            raise
        except Exception as e:
            raise EmbedderError(f"文本嵌入失败: {e}") from e
        return [list(map(float, vector)) for vector in vectors]

    def dimension(self) -> int:
        model = self._load()
        get_dimension = getattr(model, "get_embedding_dimension", None)
        if not callable(get_dimension):
            get_dimension = getattr(model, "get_sentence_embedding_dimension", None)
        if not callable(get_dimension):
            raise EmbedderError(
                f"嵌入模型 '{self._model_name}' 无法提供向量维度"
            )
        dim = get_dimension()
        if not dim:
            raise EmbedderError(
                f"嵌入模型 '{self._model_name}' 无法提供向量维度"
            )
        return int(dim)


#: 进程内按模型名复用的嵌入器实例（懒加载：实例创建即入册，模型在首次使用时加载）
_EMBEDDER_REGISTRY: Dict[str, BaseEmbedder] = {}
_REGISTRY_LOCK = threading.Lock()


def get_embedding_model_name(db: Session) -> str:
    """只从 Setting 表读取嵌入模型键；缺失或空白配置明确失败。"""
    row = db.execute(
        select(Setting).where(Setting.key == SETTING_KEY_EMBEDDING_MODEL)
    ).scalar_one_or_none()
    if row is None:
        raise EmbedderError(
            "权威设置 embedding_model 缺失；请先完成设置升级或在设置页配置。"
        )
    if not row.value or not row.value.strip():
        raise EmbedderError("权威设置 embedding_model 非法：模型标识不能为空。")
    return row.value.strip()


def get_embedder_by_name(model_name: str) -> BaseEmbedder:
    """按模型名取进程内单例嵌入器（不存在则创建懒加载实例）。"""
    with _REGISTRY_LOCK:
        embedder = _EMBEDDER_REGISTRY.get(model_name)
        if embedder is None:
            embedder = SentenceTransformerEmbedder(model_name)
            _EMBEDDER_REGISTRY[model_name] = embedder
        return embedder


def get_embedder(db: Session) -> BaseEmbedder:
    """按 Setting 表配置取嵌入器（模型名权威来源为 Setting 表）。"""
    return get_embedder_by_name(get_embedding_model_name(db))


def reset_embedder_cache() -> None:
    """清空进程内嵌入器注册表（测试隔离用）。"""
    with _REGISTRY_LOCK:
        _EMBEDDER_REGISTRY.clear()
