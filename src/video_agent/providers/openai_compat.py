"""
OpenAI 兼容 Provider 实现。

现有 OpenAI 兼容客户端（AIClient）演化为 Provider 抽象的首个也是首期唯一实现；
重试/退避策略保留在 AIClient 内，本实现不重复处理。
"""
import logging
from typing import Any, Dict, List, Optional

from .base import BaseProvider, ProviderCapabilities, ProviderError
from ..utils.ai_client import AIClient, AIClientError

logger = logging.getLogger(__name__)
SENSITIVE_VALUE_MASK = "***REDACTED***"


def _safe_error_message(error: Exception, *credentials: str) -> str:
    """清理上游异常文本，避免 Provider 凭据出现在错误或日志中。"""
    message = str(error)
    for credential in credentials:
        if credential:
            message = message.replace(credential, SENSITIVE_VALUE_MASK)
    return message

#: OpenAI 兼容端点的默认能力声明
OPENAI_COMPATIBLE_CAPABILITIES = ProviderCapabilities(
    supports_image_base64=True,
    supports_image_url=True,
    supports_video_url=False,
    max_images=10,
    max_payload_bytes=10 * 1024 * 1024,
)


class OpenAICompatibleProvider(BaseProvider):
    """OpenAI 兼容协议的 Provider（如 MiMo-V2.5）。"""

    name = "openai_compatible"

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        timeout: Optional[int] = None,
        capabilities: Optional[ProviderCapabilities] = None,
    ):
        super().__init__(capabilities or OPENAI_COMPATIBLE_CAPABILITIES)
        if not api_key:
            raise ProviderError("Provider API key is required")
        if not base_url:
            raise ProviderError("Provider base URL is required")
        if not model:
            raise ProviderError("Provider model is required")
        self.api_key = api_key
        self.base_url = base_url
        self.model = model
        try:
            self.client = AIClient(
                api_key=api_key,
                base_url=base_url,
                model=model,
                timeout=timeout,
            )
        except AIClientError as e:
            safe_error = _safe_error_message(e, api_key, base_url)
        else:
            return
        raise ProviderError(
            f"Failed to initialize OpenAI-compatible provider: {safe_error}"
        )

    def analyze(
        self,
        prompt: str,
        image_paths: List[str],
        max_tokens: int = 1024,
    ) -> Dict[str, Any]:
        """
        统一分析入口：返回 {description, tags, segments, confidence} 结构。

        分段（segments）由 AIResponseParser 解析与校验；模型未按分段格式
        输出时返回空列表，重试/降级策略由管线层（analyze_video_with_ai）承担。
        """
        from ..core.ai_analyzer import AIResponseParser

        try:
            raw = self.client.analyze_image(prompt, image_paths, max_tokens)
        except AIClientError as e:
            safe_error = _safe_error_message(e, self.api_key, self.base_url)
        else:
            parsed = AIResponseParser.parse(raw)
            return {
                "description": parsed.get("description", ""),
                "tags": parsed.get("tags", []),
                "segments": parsed.get("segments", []),
                "confidence": parsed.get("confidence_scores"),
            }

        raise ProviderError(f"Provider analyze failed: {safe_error}")

    def test_connection(self) -> bool:
        """
        连通性测试：向端点发起一次轻量 models 列表请求验证凭据与网络。

        Raises:
            ProviderError: 连接失败时携带明确原因。
        """
        try:
            self.client.client.models.list()
        except Exception as e:
            safe_error = _safe_error_message(e, self.api_key, self.base_url)
        else:
            logger.info(f"Provider connection test succeeded (model: {self.model})")
            return True
        raise ProviderError(
            "Provider connection test failed "
            f"(model={self.model}): {safe_error}"
        )

    def close(self):
        self.client.close()
