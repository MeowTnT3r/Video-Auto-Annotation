"""
FallbackRunner：降级链（Fallback Chain）执行器（工单 05）。

通过 analyze_video_with_ai 消费 Provider 统一分析入口：
- 主 Provider 重试耗尽（分析抛出异常）后，按降级链顺序切换到候选 Provider 继续执行
- 分析环节的任何异常都视为该 Provider 失败并触发切换：已知异常按关键词归类，
  非预期异常归为通用失败（工单 10），不得跳过整条降级链直接冒泡
- 每次降级通过 on_fallback 回调发出降级事件，由任务进度通道（WebSocket）通知前端
- 全链失败时抛出 FallbackChainError，聚合各 Provider 的失败摘要（区分凭据/网络问题）
- 降级链只含一个 Provider 时行为与改造前完全一致：结果与异常原样透传
"""
import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from ..providers.base import BaseProvider, ProviderError
from ..utils.ai_client import AIClientError
from ..utils.security_utils import redact_sensitive_text
from .ai_analyzer import AIAnalysisError, analyze_video_with_ai

logger = logging.getLogger(__name__)

#: 失败摘要分类：凭据问题 / 网络问题 / 未知
ERROR_CATEGORY_CREDENTIAL = "credential"
ERROR_CATEGORY_NETWORK = "network"
ERROR_CATEGORY_UNKNOWN = "unknown"

_CREDENTIAL_KEYWORDS = (
    "401",
    "403",
    "auth",
    "api key",
    "api_key",
    "apikey",
    "credential",
    "unauthorized",
    "forbidden",
    "invalid key",
    "permission denied",
)
_NETWORK_KEYWORDS = (
    "connection",
    "timeout",
    "timed out",
    "network",
    "unreachable",
    "name resolution",
    "dns",
    "proxy",
    "ssl",
    "reset by peer",
    "eof occurred",
)

#: 降级事件回调签名：接收 {"event", "from_provider", "to_provider", "reason"}
FallbackCallback = Callable[[Dict[str, Any]], None]

#: 分析函数签名：(video_data, provider, predefined_tags) -> 分析结果
AnalyzeFn = Callable[..., Dict[str, Any]]


def classify_provider_error(error: BaseException) -> str:
    """按错误消息关键词归类失败原因：凭据问题 / 网络问题 / 未知。"""
    message = str(error).lower()
    for keyword in _CREDENTIAL_KEYWORDS:
        if keyword in message:
            return ERROR_CATEGORY_CREDENTIAL
    for keyword in _NETWORK_KEYWORDS:
        if keyword in message:
            return ERROR_CATEGORY_NETWORK
    return ERROR_CATEGORY_UNKNOWN


@dataclass(frozen=True)
class ProviderFailure:
    """降级链中单个 Provider 的失败摘要。"""

    provider_name: str
    category: str
    summary: str

    def __str__(self) -> str:
        return f"'{self.provider_name}' [{self.category}]: {self.summary}"


class FallbackChainError(Exception):
    """降级链上所有 Provider 均失败；携带各 Provider 的失败摘要。"""

    def __init__(self, failures: Sequence[ProviderFailure]):
        self.failures: List[ProviderFailure] = list(failures)
        detail = "; ".join(str(failure) for failure in self.failures)
        super().__init__(f"All providers in the fallback chain failed: {detail}")


def _default_analyze(
    video_data: Dict[str, Any],
    provider: BaseProvider,
    predefined_tags: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """默认分析函数：消费 Provider 统一结果并保留分段重试/降级。"""
    return analyze_video_with_ai(
        video_data, client=provider, predefined_tags=predefined_tags
    )


class FallbackRunner:
    """
    按降级链顺序执行视频分析。

    chain 为 (preset 名称, Provider 实例) 序列；重名条目按首次出现去重。
    单 Provider 链为纯透传：行为与改造前完全一致，降级链是纯增强而非强制复杂度。
    """

    def __init__(
        self,
        chain: Sequence[Tuple[str, BaseProvider]],
        on_fallback: Optional[FallbackCallback] = None,
        analyze_fn: Optional[AnalyzeFn] = None,
        known_secrets: Sequence[str] = (),
    ):
        deduped: List[Tuple[str, BaseProvider]] = []
        seen = set()
        for name, provider in chain:
            if name in seen:
                continue
            seen.add(name)
            deduped.append((name, provider))
        if not deduped:
            raise ValueError("Fallback chain is empty")
        self._chain = deduped
        self._on_fallback = on_fallback
        self._analyze_fn = analyze_fn or _default_analyze
        self._known_secrets = [value for value in known_secrets if value]

    @property
    def provider_names(self) -> List[str]:
        return [name for name, _ in self._chain]

    def redact_error_message(self, error: BaseException | str) -> str:
        """Redact diagnostics using credentials owned by every provider in the chain."""
        known_secrets = self._known_secrets + [
            value
            for _, provider in self._chain
            if isinstance((value := getattr(provider, "api_key", "")), str)
        ]
        return redact_sensitive_text(str(error), known_secrets)

    def analyze_video(
        self,
        video_data: Dict[str, Any],
        predefined_tags: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        在降级链上执行分析：当前 Provider 失败（重试耗尽抛出异常）时切换下一个。

        Returns:
            分析结果；多 Provider 链上额外携带 "provider_name" 标识产出来源。

        Raises:
            FallbackChainError: 全链失败，聚合各 Provider 的失败摘要。
        """
        # 单 Provider：结果与异常原样透传，行为与改造前完全一致
        if len(self._chain) == 1:
            _, provider = self._chain[0]
            return self._analyze_fn(video_data, provider, predefined_tags=predefined_tags)

        failures: List[ProviderFailure] = []
        for index, (name, provider) in enumerate(self._chain):
            try:
                result = self._analyze_fn(
                    video_data, provider, predefined_tags=predefined_tags
                )
            except (AIAnalysisError, ProviderError, AIClientError) as e:
                category = classify_provider_error(e)
                summary = self.redact_error_message(e)
            except Exception as e:
                # 非预期异常（如响应解析路径的意外运行时错误）：归为通用失败，
                # 继续切换下一个候选而非直接冒泡（工单 10）
                category = ERROR_CATEGORY_UNKNOWN
                summary = self.redact_error_message(f"{type(e).__name__}: {e}")
            else:
                result = dict(result)
                result["provider_name"] = name
                return result

            failures.append(ProviderFailure(name, category, summary))
            logger.warning(f"Provider '{name}' failed ({category}): {summary}")
            if index + 1 < len(self._chain):
                next_name = self._chain[index + 1][0]
                logger.info(
                    f"Falling back from provider '{name}' to '{next_name}'"
                )
                self._emit_fallback(name, next_name, summary)

        raise FallbackChainError(failures)

    def _emit_fallback(self, from_provider: str, to_provider: str, reason: str) -> None:
        """发出降级事件；回调异常只记录日志，不阻断降级流程。"""
        if not self._on_fallback:
            return
        event = {
            "event": "provider_fallback",
            "from_provider": from_provider,
            "to_provider": to_provider,
            "reason": reason,
        }
        try:
            self._on_fallback(event)
        except Exception as e:
            logger.error(
                "Fallback notification callback error: %s",
                self.redact_error_message(e),
            )
