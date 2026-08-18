"""
Provider 注册表（核心层）。

按类型注册 Provider 实现类，并根据 preset 配置字典实例化 Provider。
preset 结构：
{
    "name": "mimo-default",          # preset 名称（唯一标识）
    "type": "openai_compatible",     # Provider 类型（注册的键）
    "api_key": "...",
    "base_url": "...",
    "model": "...",
    "capabilities": {...}            # 可选，覆盖默认能力声明
}
"""
import logging
from typing import Any, Dict, Type, cast

from .base import BaseProvider, ProviderCapabilities, ProviderError
from .openai_compat import OpenAICompatibleProvider

logger = logging.getLogger(__name__)


class ProviderRegistry:
    """按名称注册与实例化 Provider 的注册表。"""

    def __init__(self):
        self._types: Dict[str, Type[BaseProvider]] = {}

    def register(self, provider_type: str, provider_cls: Type[BaseProvider]) -> None:
        """注册一个 Provider 实现类。重复注册将覆盖旧实现。"""
        self._types[provider_type] = provider_cls
        logger.debug(f"Registered provider type: {provider_type}")

    def registered_types(self) -> list:
        return sorted(self._types.keys())

    def create(self, preset: Dict[str, Any]) -> BaseProvider:
        """
        根据 preset 配置字典实例化 Provider。

        Raises:
            ProviderError: preset 缺失、类型未注册或必填配置缺失时。
        """
        if not isinstance(preset, dict) or not preset:
            raise ProviderError("Provider preset is empty or invalid")

        preset_name = preset.get("name", "<unnamed>")
        provider_type = preset.get("type")
        if not provider_type:
            raise ProviderError(f"Provider preset '{preset_name}' missing 'type'")

        provider_cls = self._types.get(provider_type)
        if provider_cls is None:
            raise ProviderError(
                f"Unknown provider type '{provider_type}' "
                f"(registered: {', '.join(self.registered_types()) or 'none'})"
            )

        capabilities = None
        cap_data = preset.get("capabilities")
        if cap_data is not None:
            if not isinstance(cap_data, dict):
                raise ProviderError(
                    f"Provider preset '{preset_name}' capabilities must be an object"
                )
            defaults = ProviderCapabilities()
            for field_name in ProviderCapabilities.__dataclass_fields__:
                if field_name not in cap_data:
                    continue
                value = cap_data[field_name]
                expected = getattr(defaults, field_name)
                valid = (
                    isinstance(value, bool)
                    if isinstance(expected, bool)
                    else isinstance(value, int)
                    and not isinstance(value, bool)
                    and value > 0
                )
                if not valid:
                    raise ProviderError(
                        f"Provider preset '{preset_name}' capabilities.{field_name} "
                        "has an invalid value"
                    )
            capabilities = ProviderCapabilities.from_dict(cap_data)

        # 仅透传 preset 中实际存在的配置字段；缺失字段的默认值
        # 由各 Provider 实现类的构造签名自行声明，注册层不隐藏具体端点知识
        kwargs: Dict[str, Any] = {}
        for field in ("api_key", "base_url", "model"):
            if field in preset:
                kwargs[field] = preset[field]
        if capabilities is not None:
            kwargs["capabilities"] = capabilities

        try:
            # 具体实现的构造签名各不相同，此处以通用 kwargs 实例化
            factory = cast(Any, provider_cls)
            provider: BaseProvider = factory(**kwargs)
            return provider
        except TypeError as e:
            raise ProviderError(
                f"Provider preset '{preset_name}' is not compatible with "
                f"type '{provider_type}': {e}"
            ) from e


#: 全局默认注册表：预注册首期唯一实现（OpenAI 兼容）
default_registry = ProviderRegistry()
default_registry.register("openai_compatible", OpenAICompatibleProvider)
