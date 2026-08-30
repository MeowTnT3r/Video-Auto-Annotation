"""
接缝测试：Provider 不可重试错误短路（p3.8-fix 工单 04，审查 M5）。

覆盖本票行为：
- 认证/权限/配额类不可重试错误在单 Provider 内重试次数为 0，立即抛出并
  携带可行动的上游错误信息（状态码 + 原始错误文本）
- 可重试错误（超时/5xx/限流）重试语义与次数不变（仍烧满 MAX_RETRIES）
- 降级链整体语义不变：后续 Provider 正常尝试、降级事件照常发出，
  全链聚合失败信息保留各类错误类别
- 错误分类矩阵（不可重试/可重试 × 单 Provider/降级链）表驱动覆盖
"""
import os
import sys
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
)

from src.video_agent.core import fallback_runner as fr
from src.video_agent.core.ai_analyzer import AIAnalysisError
from src.video_agent.providers import BaseProvider, ProviderCapabilities
from src.video_agent.providers.openai_compat import OpenAICompatibleProvider
from src.video_agent.utils import ai_client as ac_module
from src.video_agent.utils.ai_client import (
    AIClient,
    AIClientError,
    is_non_retryable_api_error,
)

_REQUEST = httpx.Request("POST", "https://api.example.com/v1/chat/completions")


def _api_status_error(cls, status_code: int, message: str) -> Exception:
    """构造携带真实 status_code 的 OpenAI SDK 状态错误。"""
    response = httpx.Response(status_code, request=_REQUEST)
    error: Exception = cls(message, response=response, body=None)
    return error


def _ok_response(text: str = "ok") -> SimpleNamespace:
    """构造可被 _call_api 解析的成功响应。"""
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=2),
    )


class _StubOpenAI:
    """按脚本顺序抛出异常或返回结果；记录 create 调用次数。脚本耗尽后重复末项。"""

    def __init__(self, script):
        self._script = list(script)
        self.calls = 0
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create)
        )

    def _create(self, **kwargs):
        self.calls += 1
        behavior = self._script[min(self.calls - 1, len(self._script) - 1)]
        if isinstance(behavior, Exception):
            raise behavior
        return behavior


class _FakeTime:
    """替换 ai_client.time，记录退避等待而不真实耗时。"""

    def __init__(self):
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)


class _HealthyProvider(BaseProvider):
    """健康假 Provider：不触网，返回带合法分段的统一分析结果。"""

    name = "healthy"

    def __init__(self):
        super().__init__(ProviderCapabilities(supports_image_base64=True))

    def analyze(self, prompt, image_paths, max_tokens=1024):
        return {
            "description": "healthy description",
            "tags": ["daily_activity"],
            "segments": [
                {"start_seconds": 0, "end_seconds": 5, "description": "有人走过"},
            ],
            "confidence": None,
        }

    def test_connection(self):
        return True


VIDEO_DATA = {
    "file_path": "fake.mp4",
    "is_abnormal": False,
    "duration_seconds": 10.0,
    "keyframe_paths": [],
    "keyframes": [],
}


@pytest.fixture
def video_data(tmp_path):
    """带可读关键帧文件的 video_data：编码只需文件存在，不校验图像格式。"""
    keyframe = tmp_path / "k1.jpg"
    keyframe.write_bytes(b"fake-frame-bytes")
    data = dict(VIDEO_DATA)
    data["keyframe_paths"] = [str(keyframe)]
    data["keyframes"] = [
        {
            "path": str(keyframe),
            "frame_index": 0,
            "fps": 25.0,
            "timestamp_seconds": 0.0,
        },
    ]
    return data


class TestNonRetryableClassification:
    """错误分类：认证/权限/配额类 → 不可重试；超时/5xx/限流等 → 可重试。"""

    @pytest.mark.parametrize(
        "error,scenario",
        [
            (
                _api_status_error(
                    AuthenticationError, 401, "Error code: 401 - Incorrect API key provided"
                ),
                "401 认证失败",
            ),
            (
                _api_status_error(
                    PermissionDeniedError, 403, "Error code: 403 - permission denied"
                ),
                "403 权限不足",
            ),
            (
                _api_status_error(
                    APIStatusError, 402, "Error code: 402 - insufficient balance"
                ),
                "402 付费配额",
            ),
            (
                _api_status_error(
                    RateLimitError, 429, "insufficient_quota: You exceeded your current quota"
                ),
                "429 配额耗尽（区别于限流）",
            ),
            (
                Exception("insufficient_quota: billing quota exhausted"),
                "无状态码异常按配额标识归类",
            ),
        ],
    )
    def test_non_retryable_errors(self, error, scenario):
        assert is_non_retryable_api_error(error) is True, scenario

    @pytest.mark.parametrize(
        "error,scenario",
        [
            (APITimeoutError(_REQUEST), "超时"),
            (APIConnectionError(request=_REQUEST), "连接失败"),
            (
                _api_status_error(
                    InternalServerError, 500, "Error code: 500 - internal server error"
                ),
                "5xx 服务端错误",
            ),
            (
                _api_status_error(
                    APIStatusError, 503, "Error code: 503 - service unavailable"
                ),
                "5xx 服务不可用",
            ),
            (
                _api_status_error(
                    RateLimitError, 429, "Rate limit reached for requests"
                ),
                "429 限流（可重试）",
            ),
            (
                _api_status_error(
                    BadRequestError, 400, "Error code: 400 - invalid request"
                ),
                "400 请求错误（语义不变，维持既有重试）",
            ),
            (
                _api_status_error(NotFoundError, 404, "Error code: 404 - not found"),
                "404 未找到（语义不变，维持既有重试）",
            ),
            (Exception("model overloaded"), "非预期异常（既有重试分支不变）"),
        ],
    )
    def test_retryable_errors(self, error, scenario):
        assert is_non_retryable_api_error(error) is False, scenario


class TestCallApiFailFast:
    """单 Provider 内的重试次数：不可重试为 0，可重试保持 MAX_RETRIES。"""

    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch):
        self.fake_time = _FakeTime()
        monkeypatch.setattr(ac_module, "time", self.fake_time)

    def _make_client(self, script):
        client = AIClient(api_key="test-key")
        stub = _StubOpenAI(script)
        client.client = stub  # type: ignore[assignment]  # 测试桩替换 SDK 客户端
        return client, stub

    def test_auth_error_fails_after_single_attempt(self):
        client, stub = self._make_client(
            [_api_status_error(AuthenticationError, 401, "Incorrect API key provided")]
        )

        with pytest.raises(AIClientError, match="Non-retryable API error"):
            client._call_api([{"role": "user", "content": "hi"}])

        assert stub.calls == 1
        assert self.fake_time.sleeps == []

    def test_fail_fast_error_is_actionable(self):
        """短路错误保留状态码与上游错误文本，用户可直接定位凭据问题。"""
        client, _ = self._make_client(
            [_api_status_error(AuthenticationError, 401, "Incorrect API key provided")]
        )

        with pytest.raises(AIClientError) as exc_info:
            client._call_api([{"role": "user", "content": "hi"}])

        message = str(exc_info.value)
        assert "HTTP 401" in message
        assert "Incorrect API key provided" in message

    def test_permission_error_fails_after_single_attempt(self):
        client, stub = self._make_client(
            [_api_status_error(PermissionDeniedError, 403, "permission denied")]
        )

        with pytest.raises(AIClientError, match="Non-retryable API error"):
            client._call_api([{"role": "user", "content": "hi"}])

        assert stub.calls == 1
        assert self.fake_time.sleeps == []

    def test_quota_exhaustion_fails_after_single_attempt(self):
        """429 携带 insufficient_quota 标识时按配额耗尽短路，不做限流退避。"""
        client, stub = self._make_client(
            [
                _api_status_error(
                    RateLimitError, 429, "insufficient_quota: quota exceeded"
                )
            ]
        )

        with pytest.raises(AIClientError, match="Non-retryable API error"):
            client._call_api([{"role": "user", "content": "hi"}])

        assert stub.calls == 1
        assert self.fake_time.sleeps == []

    def test_rate_limit_error_keeps_retry_count_and_backoff(self):
        """可重试的限流 429：仍烧满 3 次，退避节奏（RETRY_DELAY*attempt*2）不变。"""
        client, stub = self._make_client(
            [
                _api_status_error(
                    RateLimitError, 429, "Error code: 429 - rate_limit exceeded for requests"
                )
            ]
        )

        with pytest.raises(AIClientError, match="Failed after 3 retries"):
            client._call_api([{"role": "user", "content": "hi"}])

        assert stub.calls == AIClient.MAX_RETRIES
        assert self.fake_time.sleeps == [4, 8]

    def test_timeout_error_keeps_retry_count(self):
        """超时：仍烧满 3 次，退避节奏（RETRY_DELAY*attempt）不变。"""
        client, stub = self._make_client([APITimeoutError(_REQUEST)])

        with pytest.raises(AIClientError, match="Failed after 3 retries"):
            client._call_api([{"role": "user", "content": "hi"}])

        assert stub.calls == AIClient.MAX_RETRIES
        assert self.fake_time.sleeps == [2, 4]

    def test_server_error_keeps_retry_count(self):
        client, stub = self._make_client(
            [_api_status_error(InternalServerError, 500, "internal server error")]
        )

        with pytest.raises(AIClientError, match="Failed after 3 retries"):
            client._call_api([{"role": "user", "content": "hi"}])

        assert stub.calls == AIClient.MAX_RETRIES

    def test_recovers_on_later_attempt_after_retryable_failure(self):
        """可重试错误的中途恢复语义不变：第 2 次尝试成功即返回结果。"""
        client, stub = self._make_client(
            [
                _api_status_error(InternalServerError, 500, "internal server error"),
                _ok_response("recovered"),
            ]
        )

        result = client._call_api([{"role": "user", "content": "hi"}])

        assert result["content"][0]["text"] == "recovered"
        assert stub.calls == 2
        assert self.fake_time.sleeps == [2]


class TestFallbackChainMatrix:
    """错误分类矩阵：{不可重试, 可重试} × {单 Provider, 降级链}，
    经真实 Provider 栈（OpenAICompatibleProvider → AIClient）验证。"""

    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch):
        self.fake_time = _FakeTime()
        monkeypatch.setattr(ac_module, "time", self.fake_time)

    def _failing_provider(self, script):
        provider = OpenAICompatibleProvider(
            api_key="sk-test",
            base_url="https://api.example.com/v1",
            model="test-model",
        )
        stub = _StubOpenAI(script)
        provider.client.client = stub  # type: ignore[assignment]  # 测试桩替换 SDK 客户端
        return provider, stub

    def test_non_retryable_error_switches_to_next_hop_immediately(self, video_data):
        """不可重试 × 降级链：坏凭据 Provider 仅 1 次尝试即切换下一跳，
        降级事件照常发出，任务在候选 Provider 上完成。"""
        failing, stub = self._failing_provider(
            [_api_status_error(AuthenticationError, 401, "Incorrect API key provided")]
        )
        healthy = _HealthyProvider()
        events: list[dict] = []
        runner = fr.FallbackRunner(
            [("bad-cred", failing), ("healthy", healthy)], on_fallback=events.append
        )

        result = runner.analyze_video(video_data, predefined_tags=["daily_activity"])

        assert result["provider_name"] == "healthy"
        assert result["description"] == "healthy description"
        assert stub.calls == 1
        assert self.fake_time.sleeps == []
        assert len(events) == 1
        assert events[0]["from_provider"] == "bad-cred"
        assert events[0]["to_provider"] == "healthy"
        assert "Non-retryable API error" in events[0]["reason"]

    def test_non_retryable_error_single_provider_fails_fast(self, video_data):
        """不可重试 × 单 Provider：1 次尝试后以可行动错误原样透传。"""
        failing, stub = self._failing_provider(
            [_api_status_error(AuthenticationError, 401, "Incorrect API key provided")]
        )
        runner = fr.FallbackRunner([("only", failing)])

        with pytest.raises(AIAnalysisError, match="Non-retryable API error"):
            runner.analyze_video(video_data, predefined_tags=["daily_activity"])

        assert stub.calls == 1
        assert self.fake_time.sleeps == []

    def test_retryable_error_exhausts_retries_before_switching(self, video_data):
        """可重试 × 降级链：超时仍烧满 3 次重试后才切换下一跳，语义不变。"""
        failing, stub = self._failing_provider([APITimeoutError(_REQUEST)])
        healthy = _HealthyProvider()
        runner = fr.FallbackRunner([("slow", failing), ("healthy", healthy)])

        result = runner.analyze_video(video_data, predefined_tags=["daily_activity"])

        assert result["provider_name"] == "healthy"
        assert stub.calls == AIClient.MAX_RETRIES
        assert self.fake_time.sleeps == [2, 4]

    def test_retryable_error_single_provider_keeps_exhaustion_error(self, video_data):
        """可重试 × 单 Provider：重试耗尽错误语义不变。"""
        failing, stub = self._failing_provider(
            [_api_status_error(InternalServerError, 500, "internal server error")]
        )
        runner = fr.FallbackRunner([("only", failing)])

        with pytest.raises(AIAnalysisError, match="Failed after 3 retries"):
            runner.analyze_video(video_data, predefined_tags=["daily_activity"])

        assert stub.calls == AIClient.MAX_RETRIES

    def test_all_chain_failure_keeps_per_error_categories(self, video_data):
        """全链失败：聚合信息保留各 Provider 的错误类别与错误形态
        （坏凭据 → credential + 短路消息；超时 → network + 重试耗尽消息）。"""
        bad_cred, stub_a = self._failing_provider(
            [_api_status_error(AuthenticationError, 401, "Incorrect API key provided")]
        )
        unreachable, stub_b = self._failing_provider([APITimeoutError(_REQUEST)])
        runner = fr.FallbackRunner(
            [("bad-cred", bad_cred), ("backup-timeout", unreachable)]
        )

        with pytest.raises(fr.FallbackChainError) as exc_info:
            runner.analyze_video(video_data, predefined_tags=["daily_activity"])

        failures = exc_info.value.failures
        assert [f.provider_name for f in failures] == ["bad-cred", "backup-timeout"]
        assert failures[0].category == "credential"
        assert "Non-retryable API error" in failures[0].summary
        assert failures[1].category == "network"
        assert "Failed after 3 retries" in failures[1].summary
        assert stub_a.calls == 1
        assert stub_b.calls == AIClient.MAX_RETRIES


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
