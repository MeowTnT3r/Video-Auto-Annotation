"""
接缝 2 测试：降级链 FallbackRunner（工单 05，假 Provider 注入）。

覆盖本票行为：
- 主 Provider 重试耗尽后按降级链顺序切换，任务在候选 Provider 上继续执行至完成
- 降级通知回调携带来源/目标 Provider 与原因；回调异常不阻断降级
- 全链失败时错误聚合各 Provider 的失败摘要，可区分凭据问题与网络问题
- 单 Provider 退化路径：行为与改造前完全一致（结果与异常原样透传）
- Web 侧 create_fallback_runner：按 Setting 表降级链顺序实例化，缺失 preset 跳过
"""
import json
import os
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.video_agent.core import fallback_runner as fr
from src.video_agent.core.ai_analyzer import AIAnalysisError
from src.video_agent.providers import (
    BaseProvider,
    ProviderCapabilities,
    ProviderError,
)

import web.backend.models  # noqa: F401  (确保模型注册到 Base)
from web.backend.database import Base
from web.backend.models import Setting
from web.backend.services import provider_registry as pr


class FakeProvider(BaseProvider):
    """测试用假 Provider：不触网，analyze 返回统一结构。"""

    name = "fake"

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "",
        model: str = "",
        timeout=None,
        capabilities=None,
    ):
        super().__init__(
            capabilities or ProviderCapabilities(supports_image_base64=True)
        )
        self.api_key = api_key
        self.base_url = base_url
        self.model = model

    def analyze(self, prompt, image_paths, max_tokens=1024):
        return {
            "description": "fake description",
            "tags": [],
            "segments": [
                {"start_seconds": 0, "end_seconds": 5, "description": "有人走过"},
            ],
            "confidence": None,
        }

    def test_connection(self):
        return True


def _make_fn(script):
    """
    构造受控的分析函数：script 为 {provider_obj: 行为} 映射。
    行为为 Exception 实例时抛出，否则作为结果返回；记录调用顺序。
    """
    calls = []

    def fn(video_data, provider, predefined_tags=None):
        calls.append(provider)
        behavior = script[provider]
        if isinstance(behavior, Exception):
            raise behavior
        return dict(behavior)

    fn.calls = calls  # type: ignore[attr-defined]
    return fn


VIDEO_DATA = {
    "file_path": "fake.mp4",
    "is_abnormal": False,
    "duration_seconds": 10.0,
    "keyframe_paths": ["k1.jpg"],
    # 关键帧元数据（帧序号/fps/时间戳）；文件不存在时传输策略原样透传路径
    "keyframes": [
        {"path": "k1.jpg", "frame_index": 0, "fps": 25.0, "timestamp_seconds": 0.0},
    ],
}


class TestErrorClassification:
    def test_credential_errors(self):
        assert fr.classify_provider_error(Exception("Error code: 401 - Incorrect API key")) == "credential"
        assert fr.classify_provider_error(Exception("Unauthorized")) == "credential"
        assert fr.classify_provider_error(Exception("Invalid authentication credentials")) == "credential"

    def test_network_errors(self):
        assert fr.classify_provider_error(Exception("Connection error.")) == "network"
        assert fr.classify_provider_error(Exception("Request timed out")) == "network"
        assert fr.classify_provider_error(Exception("Network is unreachable")) == "network"

    def test_unknown_errors(self):
        assert fr.classify_provider_error(Exception("model overloaded")) == "unknown"


class TestFallbackRunnerSingleProvider:
    def test_success_result_passes_through_unchanged(self):
        provider = FakeProvider()
        fn = _make_fn({provider: {"description": "d", "tags": [], "segments": []}})
        runner = fr.FallbackRunner([("only", provider)], analyze_fn=fn)

        result = runner.analyze_video(VIDEO_DATA)

        assert result == {"description": "d", "tags": [], "segments": []}
        assert "provider_name" not in result
        assert fn.calls == [provider]

    def test_failure_raises_original_exception_not_chain_error(self):
        provider = FakeProvider()
        original = AIAnalysisError("AI error: Failed after 3 retries. Last error: boom")
        fn = _make_fn({provider: original})
        runner = fr.FallbackRunner([("only", provider)], analyze_fn=fn)

        with pytest.raises(AIAnalysisError, match="boom"):
            runner.analyze_video(VIDEO_DATA)


class TestFallbackRunnerChainSwitching:
    def test_switches_to_next_provider_in_order_until_success(self):
        a, b, c = FakeProvider(), FakeProvider(), FakeProvider()
        fn = _make_fn({
            a: AIAnalysisError("a down"),
            b: ProviderError("b down"),
            c: {"description": "from c", "tags": [], "segments": []},
        })
        runner = fr.FallbackRunner([("a", a), ("b", b), ("c", c)], analyze_fn=fn)

        result = runner.analyze_video(VIDEO_DATA)

        assert fn.calls == [a, b, c]
        assert result["description"] == "from c"
        assert result["provider_name"] == "c"

    def test_primary_success_never_touches_candidates(self):
        a, b = FakeProvider(), FakeProvider()
        fn = _make_fn({a: {"description": "from a"}, b: {"description": "from b"}})
        runner = fr.FallbackRunner([("a", a), ("b", b)], analyze_fn=fn)

        result = runner.analyze_video(VIDEO_DATA)

        assert fn.calls == [a]
        assert result["provider_name"] == "a"

    def test_duplicate_names_are_deduplicated(self):
        p1, p2 = FakeProvider(), FakeProvider()
        fn = _make_fn({p1: {"description": "d"}})
        runner = fr.FallbackRunner([("same", p1), ("same", p2)], analyze_fn=fn)

        assert runner.provider_names == ["same"]
        result = runner.analyze_video(VIDEO_DATA)
        # 去重后退化为单 Provider：结果原样透传
        assert result == {"description": "d"}
        assert fn.calls == [p1]

    def test_empty_chain_rejected(self):
        with pytest.raises(ValueError):
            fr.FallbackRunner([])


class TestFallbackNotification:
    def test_emits_event_per_fallback_with_from_to_reason(self):
        a, b, c = FakeProvider(), FakeProvider(), FakeProvider()
        fn = _make_fn({
            a: AIAnalysisError("a exploded"),
            b: AIAnalysisError("b exploded"),
            c: {"description": "ok"},
        })
        events = []
        runner = fr.FallbackRunner(
            [("a", a), ("b", b), ("c", c)],
            on_fallback=events.append,
            analyze_fn=fn,
        )
        runner.analyze_video(VIDEO_DATA)

        assert len(events) == 2
        assert events[0]["event"] == "provider_fallback"
        assert events[0]["from_provider"] == "a"
        assert events[0]["to_provider"] == "b"
        assert "a exploded" in events[0]["reason"]
        assert events[1]["from_provider"] == "b"
        assert events[1]["to_provider"] == "c"

    def test_callback_error_does_not_block_fallback(self):
        a, b = FakeProvider(), FakeProvider()
        fn = _make_fn({a: AIAnalysisError("a down"), b: {"description": "ok"}})

        def broken_callback(event):
            raise RuntimeError("ws down")

        runner = fr.FallbackRunner(
            [("a", a), ("b", b)], on_fallback=broken_callback, analyze_fn=fn
        )
        result = runner.analyze_video(VIDEO_DATA)
        assert result["provider_name"] == "b"

    def test_known_provider_secret_is_redacted_from_event_and_chain_error(self):
        sentinel = "unlabeled-provider-secret-value"
        a = FakeProvider(api_key=sentinel)
        b = FakeProvider()
        fn = _make_fn({
            a: RuntimeError(f"upstream rejected {sentinel}"),
            b: RuntimeError("backup failed"),
        })
        events = []
        runner = fr.FallbackRunner(
            [("a", a), ("b", b)], on_fallback=events.append, analyze_fn=fn
        )

        with pytest.raises(fr.FallbackChainError) as exc_info:
            runner.analyze_video(VIDEO_DATA)

        assert sentinel not in events[0]["reason"]
        assert sentinel not in str(exc_info.value)
        assert "***REDACTED***" in events[0]["reason"]

    def test_task_boundary_redactor_knows_all_runner_credentials(self):
        sentinel = "single-provider-secret-value"
        runner = fr.FallbackRunner([("only", FakeProvider(api_key=sentinel))])

        safe = runner.redact_error_message(RuntimeError(f"upstream rejected {sentinel}"))

        assert sentinel not in safe
        assert "***REDACTED***" in safe

    def test_explicit_nested_credentials_are_redacted(self):
        sentinel = "nested-extension-runtime-secret"
        runner = fr.FallbackRunner(
            [("only", FakeProvider())], known_secrets=[sentinel]
        )

        safe = runner.redact_error_message(RuntimeError(f"upstream rejected {sentinel}"))

        assert sentinel not in safe
        assert "***REDACTED***" in safe


class TestAllChainFailed:
    def test_aggregates_failure_summaries_with_categories(self):
        a, b = FakeProvider(), FakeProvider()
        fn = _make_fn({
            a: AIAnalysisError("Error code: 401 - Incorrect API key provided"),
            b: AIAnalysisError("Connection timed out"),
        })
        runner = fr.FallbackRunner([("a", a), ("b", b)], analyze_fn=fn)

        with pytest.raises(fr.FallbackChainError) as exc_info:
            runner.analyze_video(VIDEO_DATA)

        error = exc_info.value
        assert [f.provider_name for f in error.failures] == ["a", "b"]
        assert error.failures[0].category == "credential"
        assert error.failures[1].category == "network"
        message = str(error)
        assert "a" in message and "b" in message
        assert "401" in message
        assert "timed out" in message

    def test_no_fallback_event_after_last_provider_fails(self):
        a, b = FakeProvider(), FakeProvider()
        fn = _make_fn({a: AIAnalysisError("a down"), b: AIAnalysisError("b down")})
        events = []
        runner = fr.FallbackRunner(
            [("a", a), ("b", b)], on_fallback=events.append, analyze_fn=fn
        )

        with pytest.raises(fr.FallbackChainError):
            runner.analyze_video(VIDEO_DATA)

        # 仅 a→b 一次降级通知；b 失败后无下一个候选，不再发通知
        assert len(events) == 1


class TestUnexpectedExceptionScope:
    """工单 10：非预期异常不得跳过降级链，归为通用失败继续切换。"""

    def test_unexpected_exception_switches_to_next_provider(self):
        a, b = FakeProvider(), FakeProvider()
        fn = _make_fn({a: RuntimeError("parse blew up"), b: {"description": "ok"}})
        runner = fr.FallbackRunner([("a", a), ("b", b)], analyze_fn=fn)

        result = runner.analyze_video(VIDEO_DATA)

        assert fn.calls == [a, b]
        assert result["provider_name"] == "b"

    def test_unexpected_exception_aggregated_in_chain_error(self):
        """全链失败时非预期异常计入失败摘要（Provider 名 + 异常信息）。"""
        a, b = FakeProvider(), FakeProvider()
        fn = _make_fn({a: RuntimeError("parse blew up"), b: ValueError("bad payload")})
        runner = fr.FallbackRunner([("a", a), ("b", b)], analyze_fn=fn)

        with pytest.raises(fr.FallbackChainError) as exc_info:
            runner.analyze_video(VIDEO_DATA)

        failures = exc_info.value.failures
        assert [f.provider_name for f in failures] == ["a", "b"]
        assert failures[0].category == fr.ERROR_CATEGORY_UNKNOWN
        assert failures[1].category == fr.ERROR_CATEGORY_UNKNOWN
        assert "parse blew up" in failures[0].summary
        assert "bad payload" in str(exc_info.value)

    def test_unexpected_exception_emits_fallback_event(self):
        a, b = FakeProvider(), FakeProvider()
        fn = _make_fn({a: RuntimeError("a exploded"), b: {"description": "ok"}})
        events = []
        runner = fr.FallbackRunner(
            [("a", a), ("b", b)], on_fallback=events.append, analyze_fn=fn
        )

        runner.analyze_video(VIDEO_DATA)

        assert len(events) == 1
        assert events[0]["from_provider"] == "a"
        assert events[0]["to_provider"] == "b"
        assert "a exploded" in events[0]["reason"]

    def test_known_error_classification_unchanged_with_unexpected_mixed_in(self):
        """已知异常分类语义不被泛化：与意外异常混排时仍按原规则归类。"""
        a, b = FakeProvider(), FakeProvider()
        fn = _make_fn({
            a: AIAnalysisError("Error code: 401 - Incorrect API key provided"),
            b: RuntimeError("parse blew up"),
        })
        runner = fr.FallbackRunner([("a", a), ("b", b)], analyze_fn=fn)

        with pytest.raises(fr.FallbackChainError) as exc_info:
            runner.analyze_video(VIDEO_DATA)

        failures = exc_info.value.failures
        assert failures[0].category == "credential"
        assert failures[1].category == fr.ERROR_CATEGORY_UNKNOWN

    def test_single_provider_unexpected_exception_still_passes_through(self):
        """单 Provider 退化路径不变：意外异常原样冒泡，不包装为链错误。"""
        provider = FakeProvider()
        fn = _make_fn({provider: RuntimeError("boom")})
        runner = fr.FallbackRunner([("only", provider)], analyze_fn=fn)

        with pytest.raises(RuntimeError, match="boom"):
            runner.analyze_video(VIDEO_DATA)


class TestDefaultAnalyzeFn:
    def test_consumes_provider_unified_analysis_result(self):
        """生产降级链只调用 Provider 统一分析入口，不读取原始响应。"""

        class UnifiedProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.analyze_calls = 0

            def analyze(self, prompt, image_paths, max_tokens=1024):
                self.analyze_calls += 1
                return {
                    "description": "structured description",
                    "tags": ["daily_activity"],
                    "segments": [
                        {
                            "start_seconds": 0.0,
                            "end_seconds": 5.0,
                            "description": "有人走过",
                        }
                    ],
                    "confidence": {"daily_activity": 0.9},
                }

            def analyze_video_sync(self, prompt, image_paths, max_tokens=1024):
                raise AssertionError("raw response entry must not be called")

        provider = UnifiedProvider()
        runner = fr.FallbackRunner([("only", provider)])

        result = runner.analyze_video(
            VIDEO_DATA, predefined_tags=["daily_activity"]
        )

        assert provider.analyze_calls == 1
        assert result["description"] == "structured description"
        assert result["tags"] == ["daily_activity"]
        assert result["segments"][0]["end_seconds"] == 5.0
        assert result["confidence_scores"] == {"daily_activity": 0.9}

    def test_falls_back_between_unified_provider_entries(self):
        """默认分析函数在统一 Provider 分析入口失败后执行降级。"""
        a, b = FakeProvider(), FakeProvider()

        class BrokenProvider(FakeProvider):
            def analyze(self, prompt, image_paths, max_tokens=1024):
                raise fr.AIClientError("Failed after 3 retries. Last error: down")

        runner = fr.FallbackRunner([("broken", BrokenProvider()), ("fake-b", b)])
        result = runner.analyze_video(VIDEO_DATA, predefined_tags=["daily_activity"])

        assert result["provider_name"] == "fake-b"
        assert result["description"] == "fake description"
        assert result["segments"][0]["end_seconds"] == 5


@pytest.fixture
def db_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = TestingSession()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture(autouse=True)
def _isolate_default_registry():
    """备份/恢复全局 default_registry，避免测试间污染。"""
    from src.video_agent.providers import default_registry

    snapshot = dict(default_registry._types)
    yield
    default_registry._types = snapshot


def _write_setting(db, key, value):
    db.add(Setting(key=key, value=value, encrypted=False))
    db.commit()


def _seed_fake_presets(db, names):
    presets = [
        {"name": n, "type": "fake", "api_key": "k", "model": "m"} for n in names
    ]
    _write_setting(db, "provider_presets", json.dumps(presets))
    _write_setting(db, "provider_current", names[0])


class TestCreateFallbackRunner:
    def test_builds_chain_from_settings_in_order(self, db_session):
        from src.video_agent.providers import default_registry

        default_registry.register("fake", FakeProvider)
        _seed_fake_presets(db_session, ["p-a", "p-b"])
        _write_setting(
            db_session, "provider_fallback_chain", json.dumps(["p-a", "p-b"])
        )

        runner = pr.create_fallback_runner(db_session)
        assert runner.provider_names == ["p-a", "p-b"]

    def test_skips_missing_preset_with_warning(self, db_session):
        from src.video_agent.providers import default_registry

        default_registry.register("fake", FakeProvider)
        _seed_fake_presets(db_session, ["p-a"])
        _write_setting(
            db_session, "provider_fallback_chain", json.dumps(["p-a", "ghost"])
        )

        runner = pr.create_fallback_runner(db_session)
        assert runner.provider_names == ["p-a"]

    def test_all_presets_missing_raises_config_error(self, db_session):
        _write_setting(db_session, "provider_current", "ghost")
        _write_setting(db_session, "provider_fallback_chain", json.dumps(["ghost"]))

        with pytest.raises(pr.ProviderConfigError):
            pr.create_fallback_runner(db_session)

    def test_constructor_failure_warning_redacts_nested_credentials(
        self, db_session, caplog
    ):
        from src.video_agent.providers import default_registry

        sentinel = "constructor-nested-secret"

        class RejectingProvider(FakeProvider):
            def __init__(self, api_key="", **kwargs):
                raise TypeError(f"upstream rejected {sentinel}")

        default_registry.register("rejecting", RejectingProvider)
        _write_setting(db_session, "provider_presets", json.dumps([{
            "name": "broken",
            "type": "rejecting",
            "api_key": "top-level-key",
            "extension": {"clientSecret": sentinel},
        }]))
        _write_setting(db_session, "provider_current", "broken")
        _write_setting(db_session, "provider_fallback_chain", json.dumps(["broken"]))

        with caplog.at_level("WARNING"), pytest.raises(pr.ProviderConfigError):
            pr.create_fallback_runner(db_session)

        assert sentinel not in caplog.text
        assert "***REDACTED***" in caplog.text

    def test_no_provider_configured_raises_config_error(self, db_session):
        with pytest.raises(pr.ProviderConfigError, match="No current provider"):
            pr.create_fallback_runner(db_session)

    def test_on_fallback_callback_is_forwarded(self, db_session):
        """经 create_fallback_runner 注入的回调在真实降级时收到事件。"""
        from src.video_agent.providers import default_registry

        class FailingFakeProvider(FakeProvider):
            def analyze(self, prompt, image_paths, max_tokens=1024):
                raise RuntimeError("provider 'p-a' is down")

        default_registry.register("fake", FakeProvider)
        default_registry.register("fake_failing", FailingFakeProvider)
        _write_setting(db_session, "provider_presets", json.dumps([
            {"name": "p-a", "type": "fake_failing", "api_key": "k", "model": "m"},
            {"name": "p-b", "type": "fake", "api_key": "k", "model": "m"},
        ]))
        _write_setting(db_session, "provider_current", "p-a")
        _write_setting(
            db_session, "provider_fallback_chain", json.dumps(["p-a", "p-b"])
        )

        events = []
        runner = pr.create_fallback_runner(db_session, on_fallback=events.append)

        result = runner.analyze_video(VIDEO_DATA)

        assert result["provider_name"] == "p-b"
        assert result["description"] == "fake description"
        assert events and events[0]["from_provider"] == "p-a"
        assert events[0]["to_provider"] == "p-b"

    def test_current_provider_is_prepended_when_missing_from_chain(self, db_session):
        """链未包含当前 Provider 时，当前 Provider 作为主 Provider 置于链首（Story 7）。"""
        from src.video_agent.providers import default_registry

        default_registry.register("fake", FakeProvider)
        _seed_fake_presets(db_session, ["p-a", "p-b"])
        _write_setting(db_session, "provider_fallback_chain", json.dumps(["p-b"]))

        runner = pr.create_fallback_runner(db_session)
        assert runner.provider_names == ["p-a", "p-b"]

    def test_chain_already_containing_current_keeps_order(self, db_session):
        from src.video_agent.providers import default_registry

        default_registry.register("fake", FakeProvider)
        _seed_fake_presets(db_session, ["p-a", "p-b"])
        _write_setting(
            db_session, "provider_fallback_chain", json.dumps(["p-b", "p-a"])
        )

        runner = pr.create_fallback_runner(db_session)
        assert runner.provider_names == ["p-b", "p-a"]

    def test_passes_nested_preset_credentials_to_runner_redaction(self, db_session):
        from src.video_agent.providers import default_registry

        sentinel = "registry-nested-secret"
        default_registry.register("fake", FakeProvider)
        _write_setting(db_session, "provider_presets", json.dumps([{
            "name": "p-a",
            "type": "fake",
            "api_key": "top-level-key",
            "model": "m",
            "extension": {"clientSecret": sentinel},
        }]))
        _write_setting(db_session, "provider_current", "p-a")
        _write_setting(db_session, "provider_fallback_chain", json.dumps(["p-a"]))

        runner = pr.create_fallback_runner(db_session)
        safe = runner.redact_error_message(RuntimeError(f"upstream rejected {sentinel}"))

        assert sentinel not in safe
        assert "***REDACTED***" in safe


class TestTaskManagerFallbackNotifier:
    def test_notifier_wraps_event_with_task_id_and_message(self):
        from web.backend.services.task_manager import _build_fallback_notifier

        received = []
        notifier = _build_fallback_notifier(received.append, task_id=7)
        notifier({
            "event": "provider_fallback",
            "from_provider": "mimo-default",
            "to_provider": "backup",
            "reason": "connection error",
        })

        assert len(received) == 1
        data = received[0]
        assert data["task_id"] == 7
        assert data["status"] == "processing"
        assert data["event"] == "provider_fallback"
        assert data["from_provider"] == "mimo-default"
        assert data["to_provider"] == "backup"
        assert "mimo-default" in data["message"]
        assert "backup" in data["message"]

    def test_broken_runner_redactor_fails_closed(self):
        from web.backend.services.task_manager import _redact_runner_error

        sentinel = "must-never-reach-task-output"

        class BrokenRedactor:
            def redact_error_message(self, error):
                raise RuntimeError("redactor unavailable")

        safe = _redact_runner_error(
            BrokenRedactor(), RuntimeError(f"upstream rejected {sentinel}")
        )

        assert sentinel not in safe
        assert "unavailable" in safe.lower()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
