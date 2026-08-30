"""
接缝 3 测试：密钥加密与 CORS 白名单（工单 03）。

覆盖本票行为：
- 设置页写入/首启种子的 Provider 密钥以密文持久化，读取时解密使用
- 设置页响应中不出现明文密钥
- 加密密钥自动生成并存放于独立文件；文件缺失时给出明确报错引导重填
- 存量明文密钥自动加密转换，转换后旧明文不可再被读出
- CORS 仅对白名单来源生效
AI 调用一律以假 Provider 替代，测试不触网。
"""

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import web.backend.database as db_module
from web.backend.models import Setting
from web.backend.services import provider_registry as pr
from web.backend.services import secret_store
from src.video_agent.providers import BaseProvider, default_registry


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
    snapshot = dict(default_registry._types)
    yield
    default_registry._types = snapshot


def _get_setting_raw(session_factory, key):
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


def _setup_fake_provider(session_factory, preset):
    _clear_provider_settings(session_factory)
    default_registry.register("fake_web", FakeWebProvider)
    _write_settings(
        session_factory,
        {
            pr.SETTING_KEY_PROVIDER_PRESETS: json.dumps([preset], ensure_ascii=False),
            pr.SETTING_KEY_CURRENT_PROVIDER: preset["name"],
        },
    )


class TestEncryptedPersistence:
    def test_concurrent_first_encryptions_share_the_published_key(self, monkeypatch, tmp_path):
        key_file = tmp_path / "concurrent" / ".secret_key"
        monkeypatch.setenv("VA_SECRET_KEY_FILE", str(key_file))
        plaintexts = [f"secret-{index}" for index in range(24)]

        with ThreadPoolExecutor(max_workers=8) as executor:
            tokens = list(executor.map(secret_store.encrypt_secret, plaintexts))

        assert key_file.exists()
        assert [secret_store.decrypt_secret(token) for token in tokens] == plaintexts

    def test_seed_stores_key_encrypted_and_decrypts_on_read(self, isolated_app, monkeypatch):
        """首启种子写入的 api_key 必须以密文持久化；内部读取时解密还原。"""
        monkeypatch.setenv("MIMO_API_KEY", "boot-secret-key")
        app, session_factory = isolated_app
        with TestClient(app):
            raw = _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS)
            assert raw is not None
            assert "boot-secret-key" not in raw, "库中不得存储明文密钥"

            db = session_factory()
            try:
                presets = pr.get_presets(db)
            finally:
                db.close()
            assert presets[0]["api_key"] == "boot-secret-key", "内部读取应解密还原"

    def test_settings_response_never_leaks_plaintext(self, isolated_app, monkeypatch):
        monkeypatch.setenv("MIMO_API_KEY", "super-secret-value")
        app, _session = isolated_app
        with TestClient(app) as client:
            resp = client.get("/api/settings")
            assert resp.status_code == 200
            body = json.dumps(resp.json(), ensure_ascii=False)
            assert "super-secret-value" not in body

    def test_nested_extension_credentials_are_masked_and_preserved(self, isolated_app):
        sentinel = "nested-extension-secret"
        app, session_factory = isolated_app
        with TestClient(app) as client:
            _setup_fake_provider(
                session_factory,
                {
                    "name": "nested-provider",
                    "type": "fake_web",
                    "api_key": "primary-secret",
                    "model": "vision-primary",
                    "extension": {
                        "clientSecret": sentinel,
                        "endpoint": "https://extension.example/v1",
                    },
                },
            )

            response = client.get("/api/settings/provider_presets")
            assert response.status_code == 200
            displayed = json.loads(response.json()["value"])
            assert sentinel not in response.text
            assert displayed[0]["extension"]["clientSecret"] == "***"
            assert displayed[0]["extension"]["endpoint"] == "https://extension.example/v1"

            displayed[0]["model"] = "vision-next"
            response = client.put(
                "/api/settings/provider_presets",
                json={"value": json.dumps(displayed, ensure_ascii=False)},
            )
            assert response.status_code == 200

            raw = _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS)
            assert raw is not None
            assert sentinel not in raw

        db = session_factory()
        try:
            saved = pr.get_presets(db)[0]
            assert saved["extension"]["clientSecret"] == sentinel
            assert saved["model"] == "vision-next"
        finally:
            db.close()

    def test_renaming_preset_preserves_masked_credentials(self, isolated_app):
        app, session_factory = isolated_app
        with TestClient(app) as client:
            _setup_fake_provider(
                session_factory,
                {
                    "name": "old-name",
                    "type": "fake_web",
                    "api_key": "rename-preserved-secret",
                    "model": "m",
                },
            )
            response = client.get("/api/settings/provider_presets")
            displayed = json.loads(response.json()["value"])
            displayed[0]["name"] = "new-name"

            response = client.put(
                "/api/settings/provider-config",
                json={
                    "presets": displayed,
                    "current_provider": "new-name",
                    "fallback_chain": ["new-name"],
                },
            )
            assert response.status_code == 200

            # 页面不重新加载时连续保存仍必须可用。
            displayed[0]["model"] = "m-next"
            response = client.put(
                "/api/settings/provider-config",
                json={
                    "presets": displayed,
                    "current_provider": "new-name",
                    "fallback_chain": ["new-name"],
                },
            )
            assert response.status_code == 200

        db = session_factory()
        try:
            saved = pr.get_presets(db)[0]
            assert saved["name"] == "new-name"
            assert saved["api_key"] == "rename-preserved-secret"
            assert saved["model"] == "m-next"
        finally:
            db.close()

    def test_empty_preset_api_key_explicitly_clears_existing_secret(self, isolated_app):
        app, session_factory = isolated_app
        with TestClient(app) as client:
            _setup_fake_provider(
                session_factory,
                {"name": "p1", "type": "fake_web", "api_key": "remove-me", "model": "m"},
            )
            response = client.put(
                "/api/settings/provider_presets",
                json={
                    "value": json.dumps(
                        [{"name": "p1", "type": "fake_web", "api_key": "", "model": "m"}]
                    )
                },
            )
            assert response.status_code == 200

        db = session_factory()
        try:
            assert pr.get_presets(db)[0]["api_key"] == ""
        finally:
            db.close()

    def test_non_string_preset_secret_is_rejected_without_echoing_value(self, isolated_app):
        app, session_factory = isolated_app
        with TestClient(app) as client:
            _setup_fake_provider(
                session_factory,
                {"name": "p1", "type": "fake_web", "api_key": "kept", "model": "m"},
            )
            response = client.put(
                "/api/settings/provider_presets",
                json={
                    "value": json.dumps(
                        [{"name": "p1", "type": "fake_web", "api_key": 12345, "model": "m"}]
                    )
                },
            )
            assert response.status_code == 400
            assert "12345" not in response.text

    def test_update_presets_route_encrypts_api_key(self, isolated_app):
        """设置页写入 provider_presets：明文密钥入库前加密。"""
        app, session_factory = isolated_app
        with TestClient(app) as client:
            _clear_provider_settings(session_factory)
            _write_settings(
                session_factory,
                {
                    pr.SETTING_KEY_PROVIDER_PRESETS: "[]",
                    pr.SETTING_KEY_CURRENT_PROVIDER: "p1",
                    pr.SETTING_KEY_FALLBACK_CHAIN: json.dumps(["p1"]),
                },
            )
            presets = [
                {
                    "name": "p1",
                    "type": "openai_compatible",
                    "api_key": "plain-key-from-form",
                    "base_url": "https://x.example/v1",
                    "model": "m",
                }
            ]
            resp = client.put(
                "/api/settings/provider_presets",
                json={"value": json.dumps(presets, ensure_ascii=False)},
            )
            assert resp.status_code == 200

            raw = _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS)
            assert "plain-key-from-form" not in raw

            db = session_factory()
            try:
                assert pr.get_presets(db)[0]["api_key"] == "plain-key-from-form"
            finally:
                db.close()

    def test_update_presets_keeps_existing_key_when_masked(self, isolated_app):
        """前端回显的掩码（*** 及“首3位+***+尾3位”形态）不应覆盖已存密钥。"""
        app, session_factory = isolated_app
        with TestClient(app) as client:
            _setup_fake_provider(
                session_factory,
                {"name": "p1", "type": "fake_web", "api_key": "kept-secret", "model": "m"},
            )
            stored = _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS)

            presets = [{"name": "p1", "type": "fake_web", "api_key": "***", "model": "m2"}]
            resp = client.put(
                "/api/settings/provider_presets",
                json={"value": json.dumps(presets, ensure_ascii=False)},
            )
            assert resp.status_code == 200

            db = session_factory()
            try:
                assert pr.get_presets(db)[0]["api_key"] == "kept-secret"
                assert pr.get_presets(db)[0]["model"] == "m2"
            finally:
                db.close()
            assert stored is not None

    def test_update_presets_keeps_key_when_display_mask_resubmitted(self, isolated_app):
        """把 GET 回显的“首3位+***+尾3位”掩码原样提交，不得覆盖已存密钥。"""
        app, session_factory = isolated_app
        with TestClient(app) as client:
            _setup_fake_provider(
                session_factory,
                {
                    "name": "p1",
                    "type": "fake_web",
                    "api_key": "abcdef-ghijkl-secret",
                    "model": "m",
                },
            )
            # 读取回显掩码（GET 返回的 provider_presets 是合法 JSON，api_key 已掩码）
            resp = client.get("/api/settings/provider_presets")
            assert resp.status_code == 200
            displayed = json.loads(resp.json()["value"])
            masked_key = displayed[0]["api_key"]
            assert "abcdef-ghijkl-secret" not in masked_key
            assert "***" in masked_key

            displayed[0]["model"] = "m3"
            resp = client.put(
                "/api/settings/provider_presets",
                json={"value": json.dumps(displayed, ensure_ascii=False)},
            )
            assert resp.status_code == 200

            db = session_factory()
            try:
                assert pr.get_presets(db)[0]["api_key"] == "abcdef-ghijkl-secret"
                assert pr.get_presets(db)[0]["model"] == "m3"
            finally:
                db.close()

    def test_settings_list_presets_display_is_valid_masked_json(self, isolated_app):
        """provider_presets 回显为合法 JSON：密钥掩码，其余字段可见。"""
        app, _session = isolated_app
        with TestClient(app) as client:
            resp = client.get("/api/settings")
            assert resp.status_code == 200
            presets_setting = next(
                s for s in resp.json()["settings"] if s["key"] == pr.SETTING_KEY_PROVIDER_PRESETS
            )
            displayed = json.loads(presets_setting["value"])
            assert displayed[0]["api_key"] == "***"
            assert displayed[0]["name"] == pr.DEFAULT_PRESET_NAME

    def test_legacy_api_key_setting_encrypted_on_write(self, isolated_app):
        """旧设置键 api_key 的写入同样加密持久化；掩码回显重提交不覆盖。"""
        app, session_factory = isolated_app
        with TestClient(app) as client:
            resp = client.put("/api/settings/api_key", json={"value": "legacy-plain-key"})
            assert resp.status_code == 200
            raw = _get_setting_raw(session_factory, "api_key")
            assert raw != "legacy-plain-key"
            assert secret_store.decrypt_secret(raw) == "legacy-plain-key"

            # 把回显掩码（“首3位+***+尾3位”形态）原样提交：不得覆盖已存密钥
            display = client.get("/api/settings/api_key").json()["value"]
            assert "legacy-plain-key" not in display and "***" in display
            resp = client.put("/api/settings/api_key", json={"value": display})
            assert resp.status_code == 200
            assert (
                secret_store.decrypt_secret(_get_setting_raw(session_factory, "api_key"))
                == "legacy-plain-key"
            )

    def test_chat_api_key_can_be_explicitly_replaced_then_cleared(self, isolated_app):
        sentinel = "chat-secret-to-clear"
        app, session_factory = isolated_app
        with TestClient(app) as client:
            response = client.put("/api/settings/chat_api_key", json={"value": sentinel})
            assert response.status_code == 200
            assert sentinel not in response.text

            response = client.put("/api/settings/chat_api_key", json={"value": ""})
            assert response.status_code == 200
            assert response.json()["value"] == ""

        assert _get_setting_raw(session_factory, "chat_api_key") == ""


class TestCreatePresetsEncrypted:
    """工单 08：provider_presets 被删除后经 POST 重建，落库即为密文。"""

    def test_post_recreate_presets_stores_ciphertext(self, isolated_app):
        """删除后 POST 重建 presets：直读 Setting 原始值即为密文，无明文窗口。"""
        app, session_factory = isolated_app
        with TestClient(app) as client:
            # 首启种子已写入 provider_presets：先删除模拟重建场景
            resp = client.delete(f"/api/settings/{pr.SETTING_KEY_PROVIDER_PRESETS}")
            assert resp.status_code == 200

            presets = [
                {
                    "name": pr.DEFAULT_PRESET_NAME,
                    "type": "openai_compatible",
                    "api_key": "plain-key-on-recreate",
                    "base_url": "https://x.example/v1",
                    "model": "m",
                }
            ]
            resp = client.post(
                "/api/settings",
                json={
                    "key": pr.SETTING_KEY_PROVIDER_PRESETS,
                    "value": json.dumps(presets, ensure_ascii=False),
                },
            )
            assert resp.status_code == 201

            raw = _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS)
            assert raw is not None
            assert "plain-key-on-recreate" not in raw, "重建落库即为密文，无明文窗口"
            db = session_factory()
            try:
                assert pr.get_presets(db)[0]["api_key"] == "plain-key-on-recreate"
            finally:
                db.close()

    def test_post_recreate_response_masks_key_and_marks_encrypted(self, isolated_app):
        """POST 重建的响应回显不泄露密钥，encrypted 标记置位。"""
        app, session_factory = isolated_app
        with TestClient(app) as client:
            client.delete(f"/api/settings/{pr.SETTING_KEY_PROVIDER_PRESETS}")
            presets = [
                {
                    "name": pr.DEFAULT_PRESET_NAME,
                    "type": "openai_compatible",
                    "api_key": "another-plain-key",
                    "base_url": "https://x.example/v1",
                    "model": "m",
                }
            ]
            resp = client.post(
                "/api/settings",
                json={
                    "key": pr.SETTING_KEY_PROVIDER_PRESETS,
                    "value": json.dumps(presets, ensure_ascii=False),
                },
            )
            assert resp.status_code == 201
            body = resp.json()
            assert body["encrypted"] is True
            assert "another-plain-key" not in body["value"]
            assert json.loads(body["value"])[0]["api_key"] == "***"

    def test_post_recreate_masked_key_without_existing_rejected(self, isolated_app):
        """重建时提交掩码且无存量密钥可比对：拒绝写入（工单 09 口径一致）。"""
        app, session_factory = isolated_app
        with TestClient(app) as client:
            client.delete(f"/api/settings/{pr.SETTING_KEY_PROVIDER_PRESETS}")
            presets = [{"name": "p1", "type": "openai_compatible", "api_key": "***", "model": "m"}]
            resp = client.post(
                "/api/settings",
                json={
                    "key": pr.SETTING_KEY_PROVIDER_PRESETS,
                    "value": json.dumps(presets, ensure_ascii=False),
                },
            )
            assert resp.status_code == 400
            detail = resp.json()["detail"]
            assert "重新填写" in detail or "重填" in detail
            assert _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS) is None


class TestPlaintextMigration:
    def test_read_paths_do_not_rewrite_plaintext_preset(self, isolated_app):
        """L7：读取路径（含连通性测试）纯读——存量明文原样返回，不加密回写。"""
        app, session_factory = isolated_app
        with TestClient(app) as client:
            _setup_fake_provider(
                session_factory,
                {
                    "name": "legacy-p",
                    "type": "fake_web",
                    "api_key": "legacy-plaintext-key",
                    "model": "legacy-model",
                },
            )

            resp = client.post("/api/settings/provider/test")
            assert resp.status_code == 200
            assert resp.json()["success"] is True

            raw = _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS)
            assert "legacy-plaintext-key" in raw, "读取路径不得回写加密存量明文"

            db = session_factory()
            try:
                presets = pr.get_presets(db)
            finally:
                db.close()
            assert presets[0]["api_key"] == "legacy-plaintext-key"

    def test_explicit_upgrade_path_migrates_plaintext_preset(self, isolated_app):
        """L7：明文→密文迁移收敛到显式升级路径 ensure_secrets_encrypted。"""
        app, session_factory = isolated_app
        with TestClient(app):
            # 启动迁移完成后才写入明文 preset，确保迁移由显式调用触发
            _setup_fake_provider(
                session_factory,
                {
                    "name": "legacy-p",
                    "type": "fake_web",
                    "api_key": "legacy-plaintext-key",
                    "model": "legacy-model",
                },
            )

            db = session_factory()
            try:
                pr.ensure_secrets_encrypted(db)
            finally:
                db.close()

        raw = _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS)
        assert "legacy-plaintext-key" not in raw, "升级路径迁移后旧明文不可再被读出"

        db = session_factory()
        try:
            presets = pr.get_presets(db)
        finally:
            db.close()
        assert presets[0]["api_key"] == "legacy-plaintext-key"

    def test_startup_migrates_legacy_plaintext_rows(self, isolated_app, monkeypatch):
        """启动迁移路径：存量明文 preset / 旧 api_key 行均被加密转换。"""
        monkeypatch.setenv("MIMO_API_KEY", "")
        app, session_factory = isolated_app
        db_module.init_db()  # 在启动前建表，模拟存量库
        _write_settings(
            session_factory,
            {
                "api_key": "old-plain-legacy",
                pr.SETTING_KEY_PROVIDER_PRESETS: json.dumps(
                    [{"name": "p", "type": "openai_compatible", "api_key": "old-plain-preset"}]
                ),
                pr.SETTING_KEY_CURRENT_PROVIDER: "p",
            },
        )
        with TestClient(app):
            pass  # 触发 lifespan 种子/迁移

        assert "old-plain-legacy" not in (_get_setting_raw(session_factory, "api_key") or "")
        presets_raw = _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS)
        assert "old-plain-preset" not in presets_raw

        db = session_factory()
        try:
            assert pr.get_presets(db)[0]["api_key"] == "old-plain-preset"
        finally:
            db.close()


class TestMissingKeyFile:
    def test_missing_key_file_reports_clear_error(self, isolated_app, monkeypatch, tmp_path):
        """加密密钥文件丢失：明确报错引导重填密钥，不做静默降级。"""
        monkeypatch.setenv("MIMO_API_KEY", "seed-secret")
        app, session_factory = isolated_app
        with TestClient(app):
            pass  # 首启种子：api_key 以密文入库

        raw = _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS)
        assert raw is not None and "seed-secret" not in raw

        # 模拟加密密钥文件丢失
        monkeypatch.setenv("VA_SECRET_KEY_FILE", str(tmp_path / "vanished" / ".secret_key"))
        with TestClient(app) as client:
            resp = client.post("/api/settings/provider/test")
            assert resp.status_code == 200
            body = resp.json()
            assert body["success"] is False
            assert "重新填写" in body["message"] or "重填" in body["message"]

    def test_decrypt_with_tampered_token_reports_clear_error(self, isolated_app):
        """密文被篡改/密钥不匹配时同样给出明确报错。"""
        token = secret_store.encrypt_secret("value")
        with pytest.raises(secret_store.SecretStoreError):
            secret_store.decrypt_secret(token[:-4] + "AAAA")


class TestMaskedResubmitWhenExistingUnreadable:
    """工单 09：存量密钥不可读时，掩码回显值不得被加密入库。"""

    def test_masked_resubmit_with_missing_key_file_rejected(
        self, isolated_app, monkeypatch, tmp_path
    ):
        """密钥文件缺失 + 提交掩码串：拒绝写入并提示重填；存量密钥位不被覆盖。"""
        monkeypatch.setenv("MIMO_API_KEY", "real-secret-key")
        key_file = tmp_path / ".secret_key"
        monkeypatch.setenv("VA_SECRET_KEY_FILE", str(key_file))
        app, session_factory = isolated_app
        with TestClient(app):
            pass  # 首启种子：api_key 以密文入库
        stored_before = _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS)
        assert stored_before is not None and "real-secret-key" not in stored_before

        # 模拟加密密钥文件丢失后，把回显掩码原样提交
        monkeypatch.setenv("VA_SECRET_KEY_FILE", str(tmp_path / "vanished" / ".secret_key"))
        presets = [
            {
                "name": pr.DEFAULT_PRESET_NAME,
                "type": "openai_compatible",
                "api_key": "***",
                "model": "m",
            }
        ]
        with TestClient(app) as client:
            resp = client.put(
                "/api/settings/provider_presets",
                json={"value": json.dumps(presets, ensure_ascii=False)},
            )
            assert resp.status_code == 400
            detail = resp.json()["detail"]
            assert "重新填写" in detail or "重填" in detail

        # 库中存量密钥位不被覆盖：presets 值保持原样
        assert _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS) == stored_before

    def test_display_mask_form_also_rejected_when_existing_unreadable(
        self, isolated_app, monkeypatch, tmp_path
    ):
        """“首3位+***+尾3位”形态的回显掩码同样拒绝写入。"""
        monkeypatch.setenv("MIMO_API_KEY", "real-secret-key")
        monkeypatch.setenv("VA_SECRET_KEY_FILE", str(tmp_path / ".secret_key"))
        app, session_factory = isolated_app
        with TestClient(app):
            pass
        stored_before = _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS)

        monkeypatch.setenv("VA_SECRET_KEY_FILE", str(tmp_path / "vanished" / ".secret_key"))
        presets = [
            {
                "name": pr.DEFAULT_PRESET_NAME,
                "type": "openai_compatible",
                "api_key": "rea*******key",
                "model": "m",
            }
        ]
        with TestClient(app) as client:
            resp = client.put(
                "/api/settings/provider_presets",
                json={"value": json.dumps(presets, ensure_ascii=False)},
            )
            assert resp.status_code == 400

        assert _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS) == stored_before

    def test_full_new_key_still_saves_when_key_file_missing(
        self, isolated_app, monkeypatch, tmp_path
    ):
        """密钥文件缺失时提交完整新密钥：正常加密入库（不回退正常路径）。"""
        monkeypatch.setenv("MIMO_API_KEY", "real-secret-key")
        monkeypatch.setenv("VA_SECRET_KEY_FILE", str(tmp_path / ".secret_key"))
        app, session_factory = isolated_app
        with TestClient(app):
            pass

        monkeypatch.setenv("VA_SECRET_KEY_FILE", str(tmp_path / "vanished" / ".secret_key"))
        presets = [
            {
                "name": pr.DEFAULT_PRESET_NAME,
                "type": "openai_compatible",
                "api_key": "brand-new-complete-key",
                "base_url": "https://provider.example/v1",
                "model": "m",
            }
        ]
        with TestClient(app) as client:
            resp = client.put(
                "/api/settings/provider_presets",
                json={"value": json.dumps(presets, ensure_ascii=False)},
            )
            assert resp.status_code == 200

        raw = _get_setting_raw(session_factory, pr.SETTING_KEY_PROVIDER_PRESETS)
        assert raw is not None and "brand-new-complete-key" not in raw
        db = session_factory()
        try:
            assert pr.get_presets(db)[0]["api_key"] == "brand-new-complete-key"
        finally:
            db.close()


class TestCorsWhitelist:
    def test_whitelisted_frontend_dev_origin_allowed(self, isolated_app):
        app, _session = isolated_app
        with TestClient(app) as client:
            resp = client.get("/api/health", headers={"Origin": "http://localhost:3000"})
            assert resp.status_code == 200
            assert resp.headers.get("access-control-allow-origin") == "http://localhost:3000"

    def test_whitelisted_backend_origin_allowed(self, isolated_app):
        app, _session = isolated_app
        with TestClient(app) as client:
            resp = client.get("/api/health", headers={"Origin": "http://127.0.0.1:8000"})
            assert resp.headers.get("access-control-allow-origin") == "http://127.0.0.1:8000"

    def test_non_whitelisted_origin_rejected(self, isolated_app):
        app, _session = isolated_app
        with TestClient(app) as client:
            resp = client.get("/api/health", headers={"Origin": "http://evil.example"})
            assert "access-control-allow-origin" not in resp.headers

    def test_preflight_rejected_for_non_whitelisted_origin(self, isolated_app):
        app, _session = isolated_app
        with TestClient(app) as client:
            resp = client.options(
                "/api/health",
                headers={
                    "Origin": "http://evil.example",
                    "Access-Control-Request-Method": "GET",
                },
            )
            assert "access-control-allow-origin" not in resp.headers

    def test_preflight_allowed_for_whitelisted_origin(self, isolated_app):
        app, _session = isolated_app
        with TestClient(app) as client:
            resp = client.options(
                "/api/health",
                headers={
                    "Origin": "http://localhost:3000",
                    "Access-Control-Request-Method": "GET",
                },
            )
            assert resp.headers.get("access-control-allow-origin") == "http://localhost:3000"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
