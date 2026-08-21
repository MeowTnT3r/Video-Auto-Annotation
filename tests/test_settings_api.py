"""
接缝 3 测试：FastAPI TestClient（Web 侧最高接缝）。

覆盖本票（02）行为：
- 首启种子写入（启动时自动把 MIMO 配置写成默认 preset）
- Setting 表权威：首启之后修改 .env（环境变量）不再覆盖配置
- 设置页连通性测试路由按 Provider 实例化执行并返回明确结果
AI 调用一律以假 Provider 替代，测试不触网。
"""

import json
import os
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from web.backend.models import Setting
from web.backend.database import Base
from web.backend.services import provider_registry as pr
from web.backend.services.knowledge.embedder import (
    DEFAULT_EMBEDDING_MODEL,
    SETTING_KEY_EMBEDDING_MODEL,
)
from src.video_agent.providers import BaseProvider, ProviderError, default_registry


class FakeWebProvider(BaseProvider):
    """不触网的假 Provider。"""

    name = "fake_web"

    def __init__(self, api_key="", base_url="", model="", timeout=None, capabilities=None):
        super().__init__(capabilities)
        self.api_key = api_key
        self.model = model

    def analyze(self, prompt, image_paths, max_tokens=1024):
        return {"description": "fake", "tags": [], "segments": [], "confidence": None}

    def test_connection(self):
        return True


@pytest.fixture(autouse=True)
def _isolate_default_registry():
    """备份/恢复全局 default_registry，避免测试间污染。"""
    snapshot = dict(default_registry._types)
    yield
    default_registry._types = snapshot


def _get_setting(session_factory, key):
    s = session_factory()
    try:
        row = s.query(Setting).filter(Setting.key == key).first()
        return row.value if row else None
    finally:
        s.close()


def _write_settings(session_factory, rows):
    s = session_factory()
    try:
        for key, value in rows.items():
            s.add(Setting(key=key, value=value))
        s.commit()
    finally:
        s.close()


def _clear_provider_settings(session_factory):
    s = session_factory()
    try:
        s.query(Setting).filter(
            Setting.key.in_(
                [
                    pr.SETTING_KEY_PROVIDER_PRESETS,
                    pr.SETTING_KEY_CURRENT_PROVIDER,
                    pr.SETTING_KEY_FALLBACK_CHAIN,
                ]
            )
        ).delete(synchronize_session=False)
        s.commit()
    finally:
        s.close()


class TestFirstBootSeed:
    def test_startup_upgrades_partially_populated_settings(self, isolated_app):
        app, session_factory = isolated_app
        Base.metadata.create_all(bind=session_factory.kw["bind"])
        _write_settings(session_factory, {"max_workers": "9"})

        with TestClient(app):
            pass

        assert _get_setting(session_factory, "max_workers") == "9"
        assert _get_setting(session_factory, SETTING_KEY_EMBEDDING_MODEL) == DEFAULT_EMBEDDING_MODEL
        assert _get_setting(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS) is not None

    def test_seed_writes_provider_keys_on_startup(self, isolated_app, monkeypatch):
        monkeypatch.setenv("MIMO_API_KEY", "boot-key")
        monkeypatch.setenv("MIMO_BASE_URL", "https://boot.example/v1")
        monkeypatch.setenv("MIMO_MODEL", "boot/model")

        app, session_factory = isolated_app
        with TestClient(app) as client:
            presets_raw = _get_setting(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS)
            assert presets_raw is not None, "首启应写入 provider_presets"
            # 密钥以密文持久化（工单 03），解密后断言配置内容
            assert "boot-key" not in presets_raw
            db = session_factory()
            try:
                presets = pr.get_presets(db)
            finally:
                db.close()
            assert len(presets) == 1
            assert presets[0]["name"] == pr.DEFAULT_PRESET_NAME
            assert presets[0]["api_key"] == "boot-key"
            assert presets[0]["base_url"] == "https://boot.example/v1"
            assert presets[0]["model"] == "boot/model"
            assert presets[0]["capabilities"]["supports_image_base64"] is True

            assert _get_setting(session_factory, pr.SETTING_KEY_CURRENT_PROVIDER) == (
                pr.DEFAULT_PRESET_NAME
            )
            assert json.loads(_get_setting(session_factory, pr.SETTING_KEY_FALLBACK_CHAIN)) == [
                pr.DEFAULT_PRESET_NAME
            ]

            # 设置列表路由可见新键
            resp = client.get("/api/settings")
            assert resp.status_code == 200
            keys = {s["key"] for s in resp.json()["settings"]}
            assert pr.SETTING_KEY_PROVIDER_PRESETS in keys
            assert pr.SETTING_KEY_CURRENT_PROVIDER in keys
            assert pr.SETTING_KEY_FALLBACK_CHAIN in keys

    def test_settings_list_masks_preset_api_key(self, isolated_app, monkeypatch):
        """API 回显不得泄漏 preset 中的明文 api_key。"""
        monkeypatch.setenv("MIMO_API_KEY", "secret-key-xyz")
        app, session_factory = isolated_app
        with TestClient(app) as client:
            resp = client.get("/api/settings")
            assert resp.status_code == 200
            presets_setting = next(
                s for s in resp.json()["settings"] if s["key"] == pr.SETTING_KEY_PROVIDER_PRESETS
            )
            assert "secret-key-xyz" not in (presets_setting["value"] or "")
            assert "***" in (presets_setting["value"] or "")

    def test_env_change_after_seed_does_not_override(self, isolated_app, monkeypatch):
        """Setting 表权威：首启种子后，修改环境变量再次启动不得覆盖配置。"""
        app, session_factory = isolated_app

        monkeypatch.setenv("MIMO_API_KEY", "original-key")
        with TestClient(app):
            pass  # 首启：种子写入 original-key

        # 模拟用户修改 .env 后重启
        monkeypatch.setenv("MIMO_API_KEY", "changed-key")
        with TestClient(app):
            pass

        db = session_factory()
        try:
            presets = pr.get_presets(db)
        finally:
            db.close()
        assert presets[0]["api_key"] == "original-key", ".env 修改不应覆盖 Setting 表"


class TestProviderConnectionRoute:
    def test_connection_test_success_with_fake_provider(self, isolated_app):
        app, session_factory = isolated_app
        with TestClient(app) as client:
            _clear_provider_settings(session_factory)
            default_registry.register("fake_web", FakeWebProvider)
            preset = {
                "name": "fake-preset",
                "type": "fake_web",
                "api_key": "k",
                "base_url": "http://fake",
                "model": "fake-model",
            }
            _write_settings(
                session_factory,
                {
                    pr.SETTING_KEY_PROVIDER_PRESETS: json.dumps([preset]),
                    pr.SETTING_KEY_CURRENT_PROVIDER: "fake-preset",
                },
            )

            resp = client.post("/api/settings/provider/test")
            assert resp.status_code == 200
            body = resp.json()
            assert body["success"] is True
            assert "fake-model" in body["message"]

    def test_connection_test_reports_failure_clearly(self, isolated_app):
        app, session_factory = isolated_app

        class BrokenProvider(FakeWebProvider):
            def test_connection(self):
                raise ProviderError("fake endpoint unreachable")

        with TestClient(app) as client:
            _clear_provider_settings(session_factory)
            default_registry.register("broken", BrokenProvider)
            preset = {"name": "broken-p", "type": "broken", "api_key": "k"}
            _write_settings(
                session_factory,
                {
                    pr.SETTING_KEY_PROVIDER_PRESETS: json.dumps([preset]),
                    pr.SETTING_KEY_CURRENT_PROVIDER: "broken-p",
                },
            )

            resp = client.post("/api/settings/provider/test")
            assert resp.status_code == 200
            body = resp.json()
            assert body["success"] is False
            assert "fake endpoint unreachable" in body["message"]

    def test_connection_failure_never_echoes_provider_secret(self, isolated_app, caplog):
        sentinel = "connection-sentinel-secret"
        app, session_factory = isolated_app

        class LeakyProvider(FakeWebProvider):
            def test_connection(self):
                raise ProviderError(f"upstream rejected {self.api_key}")

        with TestClient(app) as client:
            _clear_provider_settings(session_factory)
            default_registry.register("leaky", LeakyProvider)
            _write_settings(
                session_factory,
                {
                    pr.SETTING_KEY_PROVIDER_PRESETS: json.dumps(
                        [
                            {
                                "name": "leaky-p",
                                "type": "leaky",
                                "api_key": sentinel,
                                "model": "fixture-model",
                            }
                        ]
                    ),
                    pr.SETTING_KEY_CURRENT_PROVIDER: "leaky-p",
                },
            )

            response = client.post("/api/settings/provider/test")

        assert response.status_code == 200
        assert response.json()["success"] is False
        assert sentinel not in response.text
        assert sentinel not in caplog.text
        assert "upstream rejected" in response.json()["message"]

    def test_connection_test_without_config(self, isolated_app):
        """未配置任何 Provider 时返回明确失败。"""
        app, session_factory = isolated_app
        with TestClient(app) as client:
            _clear_provider_settings(session_factory)

            resp = client.post("/api/settings/provider/test")
            assert resp.status_code == 200
            body = resp.json()
            assert body["success"] is False
            assert "配置无效" in body["message"]

    def test_connection_test_by_explicit_preset_name(self, isolated_app):
        app, session_factory = isolated_app
        with TestClient(app) as client:
            _clear_provider_settings(session_factory)
            default_registry.register("fake_web", FakeWebProvider)
            presets = [
                {"name": "p-a", "type": "fake_web", "api_key": "k", "model": "model-a"},
                {"name": "p-b", "type": "fake_web", "api_key": "k", "model": "model-b"},
            ]
            _write_settings(
                session_factory,
                {
                    pr.SETTING_KEY_PROVIDER_PRESETS: json.dumps(presets),
                    pr.SETTING_KEY_CURRENT_PROVIDER: "p-a",
                },
            )

            resp = client.post("/api/settings/provider/test", json={"provider": "p-b"})
            assert resp.status_code == 200
            body = resp.json()
            assert body["success"] is True
            assert "model-b" in body["message"]

    def test_legacy_api_key_route_delegates_to_provider(self, isolated_app):
        """旧前端入口 /api-key/test 兼容：内部改经当前 Provider。"""
        app, session_factory = isolated_app
        with TestClient(app) as client:
            _clear_provider_settings(session_factory)
            default_registry.register("fake_web", FakeWebProvider)
            preset = {"name": "compat-p", "type": "fake_web", "api_key": "k", "model": "m"}
            _write_settings(
                session_factory,
                {
                    pr.SETTING_KEY_PROVIDER_PRESETS: json.dumps([preset]),
                    pr.SETTING_KEY_CURRENT_PROVIDER: "compat-p",
                },
            )

            resp = client.post("/api/settings/api-key/test")
            assert resp.status_code == 200
            assert resp.json()["success"] is True


class TestAuthoritativeProviderConfigurationWrite:
    def test_legacy_single_key_write_cross_validates_without_partial_write(self, isolated_app):
        app, session_factory = isolated_app
        with TestClient(app) as client:
            before = {
                key: _get_setting(session_factory, key)
                for key in (
                    pr.SETTING_KEY_PROVIDER_PRESETS,
                    pr.SETTING_KEY_CURRENT_PROVIDER,
                    pr.SETTING_KEY_FALLBACK_CHAIN,
                )
            }
            response = client.put(
                f"/api/settings/{pr.SETTING_KEY_CURRENT_PROVIDER}",
                json={"value": "missing"},
            )

            assert response.status_code == 400
            after = {key: _get_setting(session_factory, key) for key in before}
            assert after == before

    def test_settings_body_limit_rejects_oversized_body_before_json_parse(self, isolated_app):
        app, _session_factory = isolated_app
        with TestClient(app) as client:
            response = client.put(
                "/api/settings/provider-config",
                content=b" " * (512 * 1024 + 1),
                headers={"content-type": "application/json"},
            )

        assert response.status_code == 413

    def test_bundle_rejects_cross_reference_without_partial_write(self, isolated_app):
        app, session_factory = isolated_app
        with TestClient(app) as client:
            before = {
                key: _get_setting(session_factory, key)
                for key in (
                    pr.SETTING_KEY_PROVIDER_PRESETS,
                    pr.SETTING_KEY_CURRENT_PROVIDER,
                    pr.SETTING_KEY_FALLBACK_CHAIN,
                )
            }
            response = client.put(
                "/api/settings/provider-config",
                json={
                    "presets": [
                        {
                            "name": "only",
                            "type": "openai_compatible",
                            "api_key": "new-secret",
                            "base_url": "https://provider.example/v1",
                            "model": "vision-model",
                        }
                    ],
                    "current_provider": "missing",
                    "fallback_chain": ["only"],
                },
            )

            assert response.status_code == 400
            after = {key: _get_setting(session_factory, key) for key in before}
            assert after == before

    def test_invalid_bundle_rolls_back_legacy_plaintext_migration(self, isolated_app):
        app, session_factory = isolated_app
        with TestClient(app) as client:
            legacy_raw = json.dumps(
                [
                    {
                        "name": "legacy",
                        "type": "openai_compatible",
                        "api_key": "legacy-plaintext-secret",
                        "base_url": "https://legacy.example/v1",
                        "model": "legacy-model",
                    }
                ]
            )
            db = session_factory()
            try:
                row = db.query(Setting).filter(Setting.key == pr.SETTING_KEY_PROVIDER_PRESETS).one()
                row.value = legacy_raw
                db.commit()
            finally:
                db.close()

            response = client.put(
                "/api/settings/provider-config",
                json={
                    "presets": [
                        {
                            "name": "legacy",
                            "type": "openai_compatible",
                            "api_key": "***",
                            "base_url": "https://legacy.example/v1",
                            "model": "legacy-model",
                        }
                    ],
                    "current_provider": "missing",
                    "fallback_chain": [],
                },
            )

        assert response.status_code == 400
        assert _get_setting(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS) == legacy_raw

    def test_bundle_save_and_delete_are_reflected_by_dynamic_readiness(self, isolated_app):
        app, _session_factory = isolated_app
        with TestClient(app) as client:
            response = client.put(
                "/api/settings/provider-config",
                json={
                    "presets": [
                        {
                            "name": "ready",
                            "type": "openai_compatible",
                            "api_key": "ready-secret",
                            "base_url": "https://provider.example/v1",
                            "model": "vision-model",
                        }
                    ],
                    "current_provider": "ready",
                    "fallback_chain": ["ready"],
                },
            )
            assert response.status_code == 200
            assert client.get("/api/health/ready").status_code == 200

            assert client.delete("/api/settings/provider_current").status_code == 200
            assert client.get("/api/health/ready").status_code == 503

            response = client.put(
                "/api/settings/provider-config",
                json={
                    "presets": [
                        {
                            "name": "ready",
                            "type": "openai_compatible",
                            "api_key": "***",
                            "base_url": "https://provider.example/v1",
                            "model": "vision-model",
                        }
                    ],
                    "current_provider": "ready",
                    "fallback_chain": ["ready"],
                },
            )
            assert response.status_code == 200
            assert client.get("/api/health/ready").status_code == 200

    def test_unknown_setting_key_is_rejected(self, isolated_app):
        app, _session_factory = isolated_app
        with TestClient(app) as client:
            response = client.post(
                "/api/settings",
                json={"key": "arbitrary_extension", "value": "value"},
            )
        assert response.status_code == 400

    def test_provider_capacity_and_depth_limits_return_client_errors(self, isolated_app):
        app, _session_factory = isolated_app
        too_deep: object = "leaf"
        for _ in range(pr.MAX_PROVIDER_JSON_DEPTH + 2):
            too_deep = {"nested": too_deep}
        preset = {
            "name": "bounded",
            "type": "openai_compatible",
            "api_key": "secret",
            "base_url": "https://provider.example/v1",
            "model": "vision-model",
            "extension": too_deep,
        }
        with TestClient(app) as client:
            deep_response = client.put(
                "/api/settings/provider-config",
                json={
                    "presets": [preset],
                    "current_provider": "bounded",
                    "fallback_chain": [],
                },
            )
            count_response = client.put(
                "/api/settings/provider-config",
                json={
                    "presets": [preset] * (pr.MAX_PROVIDER_PRESETS + 1),
                    "current_provider": "bounded",
                    "fallback_chain": [],
                },
            )
            value_response = client.put(
                "/api/settings/embedding_model",
                json={"value": "m" * 131_073},
            )

        assert deep_response.status_code == 400
        assert count_response.status_code == 422
        assert value_response.status_code == 422


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
