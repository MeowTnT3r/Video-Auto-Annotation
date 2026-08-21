"""对话 Provider 配置的设置 API 与配置读取接缝测试。"""

import os
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import web.backend.database as db_module
from web.backend.models import Setting
from web.backend.services.chat_provider_config import (
    ChatProviderConfigError,
    get_chat_provider_config,
    validate_chat_provider_setting,
)


def _configure_chat_provider(client, api_key="authoritative-chat-secret"):
    """经公共设置 API 写入一套完整对话 Provider 配置。"""
    assert (
        client.put(
            "/api/settings/chat_base_url",
            json={"value": "https://chat.example/v1"},
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/settings/chat_model",
            json={"value": "chat-model-v1"},
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/settings/chat_api_key",
            json={"value": api_key},
        ).status_code
        == 200
    )


def test_startup_adds_chat_model_keys_without_changing_existing_visual_config(isolated_app):
    """存量库启动时补齐对话配置键，视觉分析配置保持原值。"""
    app, session_factory = isolated_app
    db_module.Base.metadata.create_all(bind=db_module.engine)
    db = session_factory()
    try:
        db.add(Setting(key="ai_model", value="existing-vision-model", encrypted=False))
        db.commit()
    finally:
        db.close()

    with TestClient(app) as client:
        response = client.get("/api/settings")

    assert response.status_code == 200
    settings = {item["key"]: item for item in response.json()["settings"]}
    assert settings["chat_base_url"]["value"] == ""
    assert settings["chat_model"]["value"] == ""
    assert settings["chat_api_key"]["value"] == ""
    assert settings["chat_api_key"]["encrypted"] is True
    assert settings["ai_model"]["value"] == "existing-vision-model"


def test_settings_api_writes_chat_key_as_ciphertext_and_masks_reads(isolated_app):
    """设置路由保存完整对话配置，密钥不以明文持久化或回显。"""
    app, session_factory = isolated_app
    with TestClient(app) as client:
        assert (
            client.put(
                "/api/settings/chat_base_url",
                json={"value": "https://chat.example/v1"},
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/settings/chat_model",
                json={"value": "chat-model-v1"},
            ).status_code
            == 200
        )
        response = client.put(
            "/api/settings/chat_api_key",
            json={"value": "chat-secret-value"},
        )
        displayed = client.get("/api/settings/chat_api_key")

    assert response.status_code == 200
    assert displayed.status_code == 200
    assert "chat-secret-value" not in (displayed.json()["value"] or "")
    assert "***" in (displayed.json()["value"] or "")
    assert displayed.json()["encrypted"] is True

    db = session_factory()
    try:
        stored = db.query(Setting).filter(Setting.key == "chat_api_key").one().value
    finally:
        db.close()
    assert stored != "chat-secret-value"
    assert "chat-secret-value" not in (stored or "")


def test_settings_api_rejects_resubmitted_chat_key_mask(isolated_app):
    """回显掩码不是凭据，重提交时明确拒绝且不覆盖既有密文。"""
    app, session_factory = isolated_app
    with TestClient(app) as client:
        assert (
            client.put(
                "/api/settings/chat_api_key",
                json={"value": "original-chat-secret"},
            ).status_code
            == 200
        )

        db = session_factory()
        try:
            stored_before = db.query(Setting).filter(Setting.key == "chat_api_key").one().value
        finally:
            db.close()

        mask = client.get("/api/settings/chat_api_key").json()["value"]
        response = client.put(
            "/api/settings/chat_api_key",
            json={"value": mask},
        )

    assert response.status_code == 400
    assert "完整密钥" in response.json()["detail"]
    db = session_factory()
    try:
        stored_after = db.query(Setting).filter(Setting.key == "chat_api_key").one().value
    finally:
        db.close()
    assert stored_after == stored_before


def test_settings_api_rejects_invalid_chat_endpoint_with_clear_error(isolated_app):
    """非法对话端点返回可读的 400，不把坏配置写入 Setting 表。"""
    app, _session_factory = isolated_app
    with TestClient(app) as client:
        response = client.put(
            "/api/settings/chat_base_url",
            json={"value": "not-a-http-url"},
        )
        displayed = client.get("/api/settings/chat_base_url")

    assert response.status_code == 400
    assert "http" in response.json()["detail"]
    assert displayed.json()["value"] == ""


def test_config_reader_reports_missing_chat_settings_clearly(isolated_app):
    """下游组装读取未配置值时得到领域错误，而不是底层异常。"""
    app, session_factory = isolated_app
    with TestClient(app):
        pass

    db = session_factory()
    try:
        with pytest.raises(ChatProviderConfigError, match="对话 Provider 配置缺失"):
            get_chat_provider_config(db)
    finally:
        db.close()


def test_chat_timeout_rejects_excessive_value():
    with pytest.raises(ChatProviderConfigError):
        validate_chat_provider_setting("chat_timeout_seconds", "3601")


def test_settings_api_rejects_whitespace_chat_model(isolated_app):
    """纯空白模型名不是有效配置，设置 API 返回明确的 400。"""
    app, _session_factory = isolated_app
    with TestClient(app) as client:
        response = client.put(
            "/api/settings/chat_model",
            json={"value": "   "},
        )

    assert response.status_code == 400
    assert "chat_model" in response.json()["detail"]


def test_settings_api_rejects_whitespace_chat_api_key(isolated_app):
    """纯空白密钥不是有效凭据，设置 API 返回明确的 400。"""
    app, _session_factory = isolated_app
    with TestClient(app) as client:
        response = client.put(
            "/api/settings/chat_api_key",
            json={"value": "   "},
        )

    assert response.status_code == 400
    assert "chat_api_key" in response.json()["detail"]


@pytest.mark.parametrize("endpoint", ["http://[bad", "https://example.com:bad"])
def test_settings_api_translates_malformed_chat_endpoint(isolated_app, endpoint):
    """会使 URL 解析器抛错的端点也被翻译为明确的 400。"""
    app, _session_factory = isolated_app
    with TestClient(app) as client:
        response = client.put(
            "/api/settings/chat_base_url",
            json={"value": endpoint},
        )

    assert response.status_code == 400
    assert "chat_base_url" in response.json()["detail"]


def test_settings_api_rejects_mask_when_recreating_chat_key(isolated_app):
    """删除密钥设置后也不能把掩码占位符作为新密钥创建。"""
    app, _session_factory = isolated_app
    with TestClient(app) as client:
        assert client.delete("/api/settings/chat_api_key").status_code == 200
        response = client.post(
            "/api/settings",
            json={"key": "chat_api_key", "value": "***"},
        )

    assert response.status_code == 400
    assert "完整密钥" in response.json()["detail"]


def test_config_reader_returns_decrypted_authoritative_values(isolated_app):
    """下游只需一次读取即可得到经校验、解密后的权威对话配置。"""
    from web.backend.services.chat_provider_config import get_chat_provider_config

    app, session_factory = isolated_app
    with TestClient(app) as client:
        _configure_chat_provider(client)

    db = session_factory()
    try:
        config = get_chat_provider_config(db)
    finally:
        db.close()

    assert config.base_url == "https://chat.example/v1"
    assert config.model == "chat-model-v1"
    assert config.api_key == "authoritative-chat-secret"
    assert config.timeout_seconds == 60.0


def test_config_reader_rejects_missing_authoritative_timeout(isolated_app):
    from web.backend.services.chat_provider_config import (
        ChatProviderConfigError,
        SETTING_KEY_CHAT_TIMEOUT_SECONDS,
        get_chat_provider_config,
    )

    app, session_factory = isolated_app
    with TestClient(app) as client:
        _configure_chat_provider(client)

    db = session_factory()
    try:
        timeout_row = (
            db.query(Setting).filter(Setting.key == SETTING_KEY_CHAT_TIMEOUT_SECONDS).one()
        )
        db.delete(timeout_row)
        db.commit()
        with pytest.raises(ChatProviderConfigError, match="chat_timeout_seconds"):
            get_chat_provider_config(db)
    finally:
        db.close()


def test_settings_api_configures_positive_chat_provider_timeout(isolated_app):
    """整体超时由权威 Setting 配置，非法值不会进入 Provider。"""
    app, session_factory = isolated_app
    with TestClient(app) as client:
        _configure_chat_provider(client)
        updated = client.put(
            "/api/settings/chat_timeout_seconds",
            json={"value": "12.5"},
        )

    assert updated.status_code == 200
    db = session_factory()
    try:
        from web.backend.services.chat_provider_config import get_chat_provider_config

        config = get_chat_provider_config(db)
    finally:
        db.close()
    assert config.timeout_seconds == 12.5


@pytest.mark.parametrize("value", ["0", "-1", "301", "not-a-number", "nan", "inf"])
def test_settings_api_rejects_invalid_chat_provider_timeout(isolated_app, value):
    app, _session_factory = isolated_app
    with TestClient(app) as client:
        response = client.put(
            "/api/settings/chat_timeout_seconds",
            json={"value": value},
        )

    assert response.status_code == 400
    assert "chat_timeout_seconds" in response.json()["detail"]


def test_config_reader_translates_unreadable_secret(isolated_app, monkeypatch, tmp_path):
    """Fernet 密钥文件丢失时返回对话配置错误，不泄漏底层异常。"""
    from web.backend.services.chat_provider_config import (
        ChatProviderConfigError,
        get_chat_provider_config,
    )

    app, session_factory = isolated_app
    with TestClient(app) as client:
        _configure_chat_provider(client, api_key="soon-unreadable-secret")

    monkeypatch.setenv(
        "VA_SECRET_KEY_FILE",
        str(tmp_path / "missing" / ".secret_key"),
    )
    db = session_factory()
    try:
        with pytest.raises(ChatProviderConfigError, match="对话 Provider 密钥不可用"):
            get_chat_provider_config(db)
    finally:
        db.close()
