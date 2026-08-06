"""
Provider 抽象层。

对外导出：
- BaseProvider / ProviderCapabilities / ProviderError：抽象契约
- OpenAICompatibleProvider：首期唯一实现
- ProviderRegistry / default_registry：注册与实例化
"""
from .base import BaseProvider, ProviderCapabilities, ProviderError
from .openai_compat import OpenAICompatibleProvider, OPENAI_COMPATIBLE_CAPABILITIES
from .registry import ProviderRegistry, default_registry

__all__ = [
    "BaseProvider",
    "ProviderCapabilities",
    "ProviderError",
    "OpenAICompatibleProvider",
    "OPENAI_COMPATIBLE_CAPABILITIES",
    "ProviderRegistry",
    "default_registry",
]
