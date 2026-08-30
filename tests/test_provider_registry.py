"""
接缝 2 测试：Provider 抽象边界（假 Provider 注入）。

覆盖本票（02）行为：
- 注册表按类型注册与实例化 Provider（含假 Provider 注入）
- capabilities 声明解析
- Web 侧配置服务：Setting 表三键读写、首启种子仅首启生效、按名实例化
"""
import json
import os
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.video_agent.providers import (
    BaseProvider,
    ProviderCapabilities,
    ProviderError,
    ProviderRegistry,
)

import web.backend.models  # noqa: F401  (确保模型注册到 Base)
from web.backend.database import Base
from web.backend.models import Setting
from web.backend.services import provider_registry as pr


class FakeProvider(BaseProvider):
    """测试用假 Provider：不触网，记录调用。"""

    name = "fake"

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "",
        model: str = "",
        timeout=None,
        capabilities=None,
    ):
        super().__init__(capabilities)
        self.api_key = api_key
        self.base_url = base_url
        self.model = model
        self.analyze_calls = []
        self.connection_ok = True

    def analyze(self, prompt, image_paths, max_tokens=1024):
        self.analyze_calls.append((prompt, list(image_paths)))
        return {
            "description": "fake description",
            "tags": ["daily_activity"],
            "segments": [],
            "confidence": None,
        }

    def test_connection(self):
        if not self.connection_ok:
            raise ProviderError("fake connection refused")
        return True


@pytest.fixture
def registry():
    reg = ProviderRegistry()
    reg.register("fake", FakeProvider)
    return reg


@pytest.fixture(autouse=True)
def _isolate_default_registry():
    """备份/恢复全局 default_registry，避免测试间污染。"""
    from src.video_agent.providers import default_registry

    snapshot = dict(default_registry._types)
    yield
    default_registry._types = snapshot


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


def _write_setting(db, key, value):
    db.add(Setting(key=key, value=value, encrypted=False))
    db.commit()


class TestCapabilities:
    def test_from_dict_keeps_known_keys(self):
        caps = ProviderCapabilities.from_dict(
            {"supports_image_base64": True, "max_images": 3, "unknown_key": 1}
        )
        assert caps.supports_image_base64 is True
        assert caps.max_images == 3
        assert caps.supports_video_url is False

    def test_from_dict_invalid_returns_defaults(self):
        caps = ProviderCapabilities.from_dict("not-a-dict")  # type: ignore[arg-type]
        assert caps == ProviderCapabilities()

    def test_from_dict_rejects_invalid_value_types(self):
        caps = ProviderCapabilities.from_dict(
            {"max_images": "abc", "supports_image_url": "yes", "max_payload_bytes": -1}
        )
        assert caps.max_images == ProviderCapabilities().max_images
        assert caps.supports_image_url is False
        assert caps.max_payload_bytes == ProviderCapabilities().max_payload_bytes


class TestProviderRegistry:
    def test_create_with_fake_provider(self, registry):
        provider = registry.create(
            {
                "name": "fake-a",
                "type": "fake",
                "api_key": "k",
                "base_url": "http://fake",
                "model": "fake-model",
                "capabilities": {"max_images": 2},
            }
        )
        assert isinstance(provider, FakeProvider)
        assert provider.model == "fake-model"
        assert provider.capabilities.max_images == 2

    def test_fake_provider_analyze_contract(self, registry):
        provider = registry.create({"name": "f", "type": "fake", "api_key": "k"})
        result = provider.analyze("prompt", ["a.jpg", "b.jpg"])
        assert result["description"] == "fake description"
        assert result["tags"] == ["daily_activity"]
        assert result["segments"] == []
        assert provider.analyze_calls == [("prompt", ["a.jpg", "b.jpg"])]

    def test_create_unknown_type_raises(self, registry):
        with pytest.raises(ProviderError, match="Unknown provider type"):
            registry.create({"name": "x", "type": "no_such_type", "api_key": "k"})

    def test_create_missing_type_raises(self, registry):
        with pytest.raises(ProviderError, match="missing 'type'"):
            registry.create({"name": "x", "api_key": "k"})

    def test_openai_compatible_requires_authoritative_endpoint_and_model(self):
        from src.video_agent.providers import default_registry

        for incomplete in (
            {"name": "x", "type": "openai_compatible", "api_key": "k", "model": "m"},
            {
                "name": "x",
                "type": "openai_compatible",
                "api_key": "k",
                "base_url": "https://provider.example/v1",
            },
        ):
            with pytest.raises(ProviderError, match="not compatible"):
                default_registry.create(incomplete)

    def test_registry_rejects_malformed_capabilities(self, registry):
        with pytest.raises(ProviderError, match="capabilities"):
            registry.create(
                {
                    "name": "x",
                    "type": "fake",
                    "api_key": "k",
                    "capabilities": {"max_images": "many"},
                }
            )

    def test_create_empty_preset_raises(self, registry):
        with pytest.raises(ProviderError):
            registry.create({})

    def test_openai_compatible_registered_by_default(self):
        from src.video_agent.providers import default_registry

        assert "openai_compatible" in default_registry.registered_types()

    def test_openai_compatible_requires_api_key(self):
        from src.video_agent.providers import default_registry

        with pytest.raises(ProviderError, match="API key is required"):
            default_registry.create(
                {
                    "name": "x",
                    "type": "openai_compatible",
                    "api_key": "",
                    "base_url": "https://provider.example/v1",
                    "model": "provider-model",
                }
            )

    def test_openai_compatible_failure_redacts_api_key(self, monkeypatch):
        from src.video_agent.providers import openai_compat
        from src.video_agent.utils.ai_client import AIClientError

        secret = "provider-secret-value"

        class BrokenAIClient:
            def __init__(self, **_kwargs):
                raise AIClientError(f"upstream rejected api_key={secret}")

        monkeypatch.setattr(openai_compat, "AIClient", BrokenAIClient)

        with pytest.raises(ProviderError) as captured:
            openai_compat.OpenAICompatibleProvider(
                api_key=secret,
                base_url="https://provider.example/v1",
                model="provider-model",
            )
        assert secret not in str(captured.value)
        assert "REDACTED" in str(captured.value)
        assert captured.value.__cause__ is None
        assert captured.value.__context__ is None

    def test_openai_compatible_runtime_failures_redact_credentials(self, monkeypatch):
        from src.video_agent.providers import openai_compat
        from src.video_agent.utils.ai_client import AIClientError

        secret = "runtime-provider-secret"
        credentialed_url = "https://user:password@provider.example/v1"

        class BrokenRuntimeClient:
            def __init__(self, **_kwargs):
                self.client = self
                self.models = self

            def analyze_image(self, *_args):
                raise AIClientError(f"request {credentialed_url} used {secret}")

            def list(self):
                raise RuntimeError(f"connection {credentialed_url} rejected {secret}")

        monkeypatch.setattr(openai_compat, "AIClient", BrokenRuntimeClient)
        provider = openai_compat.OpenAICompatibleProvider(
            api_key=secret,
            base_url=credentialed_url,
            model="provider-model",
        )

        for operation in (
            lambda: provider.analyze("prompt", ["keyframe.jpg"]),
            provider.test_connection,
        ):
            with pytest.raises(ProviderError) as captured:
                operation()
            message = str(captured.value)
            assert secret not in message
            assert credentialed_url not in message
            assert "REDACTED" in message
            assert captured.value.__cause__ is None
            assert captured.value.__context__ is None


class TestProviderConfigService:
    def test_seed_writes_three_keys_from_env(self, db_session, monkeypatch):
        monkeypatch.setenv("MIMO_API_KEY", "env-key-123")
        monkeypatch.setenv("MIMO_BASE_URL", "https://env.example/v1")
        monkeypatch.setenv("MIMO_MODEL", "env/model")

        assert pr.seed_provider_settings(db_session) is True

        presets = pr.get_presets(db_session)
        assert len(presets) == 1
        preset = presets[0]
        assert preset["name"] == pr.DEFAULT_PRESET_NAME
        assert preset["type"] == "openai_compatible"
        assert preset["api_key"] == "env-key-123"
        assert preset["base_url"] == "https://env.example/v1"
        assert preset["model"] == "env/model"
        assert preset["capabilities"]["supports_image_base64"] is True

        assert pr.get_current_provider_name(db_session) == pr.DEFAULT_PRESET_NAME
        assert pr.get_fallback_chain(db_session) == [pr.DEFAULT_PRESET_NAME]

    def test_seed_prefers_legacy_api_key_only(self, db_session, monkeypatch):
        """迁移路径：仅迁移用户已填的旧 api_key；base_url/model 一律取 .env。"""
        monkeypatch.setenv("MIMO_API_KEY", "env-key")
        monkeypatch.setenv("MIMO_BASE_URL", "https://env.example/v1")
        monkeypatch.setenv("MIMO_MODEL", "env/model")
        _write_setting(db_session, "api_key", "legacy-db-key")
        # 旧键中的出厂默认值不应覆盖 .env
        _write_setting(db_session, "ai_base_url", "https://api.xiaomimimo.com/v1")
        _write_setting(db_session, "ai_model", "xiaomi/mimo-v2.5")

        assert pr.seed_provider_settings(db_session) is True

        preset = pr.get_presets(db_session)[0]
        assert preset["api_key"] == "legacy-db-key"
        assert preset["base_url"] == "https://env.example/v1"
        assert preset["model"] == "env/model"

    def test_seed_only_runs_once(self, db_session, monkeypatch):
        monkeypatch.setenv("MIMO_API_KEY", "first-key")
        assert pr.seed_provider_settings(db_session) is True

        # 模拟重启后 .env 已修改：种子不得覆盖 Setting 表
        monkeypatch.setenv("MIMO_API_KEY", "changed-key")
        assert pr.seed_provider_settings(db_session) is False

        preset = pr.get_presets(db_session)[0]
        assert preset["api_key"] == "first-key"

    def test_seed_skipped_when_presets_row_is_empty_string(self, db_session, monkeypatch):
        """行存在即为已配置（即便值为空串），种子不得重新执行覆盖用户设置。"""
        monkeypatch.setenv("MIMO_API_KEY", "env-key")
        _write_setting(db_session, pr.SETTING_KEY_PROVIDER_PRESETS, "")

        assert pr.seed_provider_settings(db_session) is False

    def test_create_provider_from_settings(self, db_session, monkeypatch):
        monkeypatch.setenv("MIMO_API_KEY", "k1")
        monkeypatch.setenv("MIMO_BASE_URL", "https://seeded.example/v1")
        monkeypatch.setenv("MIMO_MODEL", "seeded/model")
        pr.seed_provider_settings(db_session)

        provider = pr.create_provider(db_session)
        from src.video_agent.providers import OpenAICompatibleProvider

        assert isinstance(provider, OpenAICompatibleProvider)
        assert provider.api_key == "k1"
        assert provider.base_url == "https://seeded.example/v1"
        assert provider.model == "seeded/model"

    def test_create_provider_unknown_name_raises(self, db_session, monkeypatch):
        monkeypatch.setenv("MIMO_API_KEY", "k1")
        pr.seed_provider_settings(db_session)

        with pytest.raises(pr.ProviderConfigError, match="not found"):
            pr.create_provider(db_session, "no-such-preset")

    def test_create_provider_without_config_raises(self, db_session):
        with pytest.raises(pr.ProviderConfigError, match="No current provider"):
            pr.create_provider(db_session)

    def test_create_provider_with_fake_type(self, db_session):
        """注入假 Provider 类型后，可按 Setting 表配置实例化并调用。"""
        from src.video_agent.providers import default_registry

        default_registry.register("fake", FakeProvider)
        preset = {"name": "fake-p", "type": "fake", "api_key": "k", "model": "m"}
        _write_setting(db_session, "provider_presets", json.dumps([preset]))
        _write_setting(db_session, "provider_current", "fake-p")

        provider = pr.create_provider(db_session)
        assert isinstance(provider, FakeProvider)
        assert provider.test_connection() is True

        provider.connection_ok = False
        with pytest.raises(ProviderError):
            provider.test_connection()

    def test_missing_fallback_chain_raises_explicit_error(self, db_session):
        _write_setting(db_session, "provider_current", "only-one")
        with pytest.raises(pr.ProviderConfigError, match="fallback_chain.*missing"):
            pr.get_fallback_chain(db_session)

    def test_fallback_chain_reads_json(self, db_session):
        _write_setting(db_session, "provider_current", "a")
        _write_setting(db_session, "provider_fallback_chain", json.dumps(["a", "b"]))
        assert pr.get_fallback_chain(db_session) == ["a", "b"]

    def test_malformed_presets_raise_documented_config_error(self, db_session):
        _write_setting(db_session, pr.SETTING_KEY_PROVIDER_PRESETS, "not-json")

        with pytest.raises(pr.ProviderConfigError, match="not valid JSON"):
            pr.get_presets(db_session)

    def test_malformed_fallback_chain_raises_config_error(self, db_session):
        _write_setting(db_session, pr.SETTING_KEY_FALLBACK_CHAIN, "not-json")

        with pytest.raises(pr.ProviderConfigError, match="fallback_chain.*valid JSON"):
            pr.get_fallback_chain(db_session)


class TestPresetReadPurity:
    """工单 12 / L7：get_presets 读取路径不带迁移写回与 commit 副作用。"""

    def test_get_presets_returns_plaintext_without_write_back_or_commit(self, db_session):
        from sqlalchemy import select

        _write_setting(
            db_session,
            pr.SETTING_KEY_PROVIDER_PRESETS,
            json.dumps([{"name": "p", "type": "openai_compatible", "api_key": "plain-key"}]),
        )
        pending = Setting(key="pending-row", value="uncommitted", encrypted=False)
        db_session.add(pending)

        presets = pr.get_presets(db_session)

        assert presets[0]["api_key"] == "plain-key"

        # getter 未提交调用方未决事务：回滚后未决行消失
        db_session.rollback()
        assert (
            db_session.execute(
                select(Setting).where(Setting.key == "pending-row")
            ).scalar_one_or_none()
            is None
        )

        # 存量明文未被加密回写
        raw = db_session.execute(
            select(Setting.value).where(Setting.key == pr.SETTING_KEY_PROVIDER_PRESETS)
        ).scalar_one()
        assert "plain-key" in raw

    def test_ensure_secrets_encrypted_migrates_plaintext_preset(self, db_session):
        from sqlalchemy import select

        _write_setting(
            db_session,
            pr.SETTING_KEY_PROVIDER_PRESETS,
            json.dumps(
                [{"name": "p", "type": "openai_compatible", "api_key": "plain-migrate-key"}]
            ),
        )

        pr.ensure_secrets_encrypted(db_session)

        raw = db_session.execute(
            select(Setting.value).where(Setting.key == pr.SETTING_KEY_PROVIDER_PRESETS)
        ).scalar_one()
        assert "plain-migrate-key" not in raw
        assert pr.get_presets(db_session)[0]["api_key"] == "plain-migrate-key"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
