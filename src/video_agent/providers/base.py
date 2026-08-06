"""
Provider 抽象层基类与能力声明。

Provider（模型服务方）是系统对接视觉模型的统一边界：
- capabilities 声明该 Provider 的输入能力（图片 base64 / 图片 URL / 视频 URL、
  单次最大图片数、载荷上限），供传输策略选型；
- analyze 是统一分析入口，返回 {description, tags, segments, confidence} 结构；
- test_connection 是连通性测试入口。
"""
import abc
import logging
from dataclasses import dataclass
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


class ProviderError(Exception):
    """Provider 层错误基类。"""


@dataclass(frozen=True)
class ProviderCapabilities:
    """Provider 能力声明，驱动传输策略选型。"""

    supports_image_base64: bool = False
    supports_image_url: bool = False
    supports_video_url: bool = False
    max_images: int = 10
    max_payload_bytes: int = 10 * 1024 * 1024

    def to_dict(self) -> Dict[str, Any]:
        return {
            "supports_image_base64": self.supports_image_base64,
            "supports_image_url": self.supports_image_url,
            "supports_video_url": self.supports_video_url,
            "max_images": self.max_images,
            "max_payload_bytes": self.max_payload_bytes,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ProviderCapabilities":
        """从字典构建能力声明；未知键忽略、类型不合法的值取默认值。"""
        if not isinstance(data, dict):
            return cls()
        defaults = cls()
        coerced: Dict[str, Any] = {}
        for field_name in cls.__dataclass_fields__:
            if field_name not in data:
                continue
            value = data[field_name]
            expected = getattr(defaults, field_name)
            if isinstance(expected, bool):
                if isinstance(value, bool):
                    coerced[field_name] = value
            elif isinstance(expected, int):
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    coerced[field_name] = value
            else:
                coerced[field_name] = value
        return cls(**coerced)


class BaseProvider(abc.ABC):
    """Provider 抽象基类：所有模型服务方实现的统一契约。"""

    #: Provider 名称（与 preset 中的 name 对应）
    name: str = "base"

    def __init__(self, capabilities: ProviderCapabilities | None = None):
        self.capabilities = capabilities or ProviderCapabilities()

    @abc.abstractmethod
    def analyze(
        self,
        prompt: str,
        image_paths: List[str],
        max_tokens: int = 1024,
    ) -> Dict[str, Any]:
        """
        统一分析入口。

        Args:
            prompt: 分析提示词
            image_paths: 关键帧图片路径列表（本地路径或 URL）
            max_tokens: 最大生成 token 数

        Returns:
            {"description": str, "tags": List[str],
             "segments": List[Dict], "confidence": Optional[dict]}
        """

    @abc.abstractmethod
    def test_connection(self) -> bool:
        """
        连通性测试入口。

        Returns:
            连接是否可用；不可用时抛出 ProviderError 并携带明确原因。
        """

    def analyze_video_sync(
        self,
        prompt: str,
        image_paths: List[str],
        max_tokens: int = 1024,
    ) -> Dict[str, Any]:
        """兼容旧调用方的原始响应入口（返回未经结构化解析的载荷）。"""
        raise NotImplementedError
