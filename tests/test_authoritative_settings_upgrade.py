"""P3.5 工单 02：Setting 表权威配置升级契约。"""

import json

import pytest
from sqlalchemy import select

from web.backend.models import Setting
from web.backend.services import provider_registry as provider_settings
from web.backend.services.authoritative_settings import (
    AUTHORITATIVE_SETTING_DEFAULTS,
    initialize_authoritative_settings,
)
from web.backend.services.chat_provider_config import (
    SETTING_KEY_CHAT_API_KEY,
)
from web.backend.services.knowledge.embedder import (
    DEFAULT_EMBEDDING_MODEL,
    SETTING_KEY_EMBEDDING_MODEL,
)


def _rows(db_session):
    return {
        row.key: row
        for row in db_session.execute(select(Setting).order_by(Setting.key)).scalars()
    }


def test_partial_old_database_gets_every_missing_default_without_overwrite(
    db_session, monkeypatch
):
    monkeypatch.setenv("MIMO_API_KEY", "seed-secret")
    db_session.add(Setting(key="max_workers", value="9", encrypted=False))
    db_session.commit()

    initialize_authoritative_settings(db_session)

    rows = _rows(db_session)
    assert set(AUTHORITATIVE_SETTING_DEFAULTS) <= set(rows)
    assert rows["max_workers"].value == "9"
    assert rows[SETTING_KEY_EMBEDDING_MODEL].value == DEFAULT_EMBEDDING_MODEL
    assert rows[SETTING_KEY_CHAT_API_KEY].encrypted is True


def test_complete_old_database_and_provider_order_are_unchanged(
    db_session, monkeypatch
):
    monkeypatch.setenv("MIMO_API_KEY", "new-env-secret")
    presets = [
        {
            "name": "primary",
            "type": "openai_compatible",
            "api_key": "stored-secret",
            "base_url": "https://primary.example/v1",
            "model": "primary-model",
            "enabled": False,
        },
        {
            "name": "backup",
            "type": "openai_compatible",
            "api_key": "backup-secret",
            "base_url": "https://backup.example/v1",
            "model": "backup-model",
            "enabled": True,
        },
    ]
    for key, (value, encrypted) in AUTHORITATIVE_SETTING_DEFAULTS.items():
        db_session.add(Setting(key=key, value=value, encrypted=encrypted))
    provider_settings.save_presets(db_session, presets)
    db_session.add(
        Setting(
            key=provider_settings.SETTING_KEY_CURRENT_PROVIDER,
            value="primary",
            encrypted=False,
        )
    )
    db_session.add(
        Setting(
            key=provider_settings.SETTING_KEY_FALLBACK_CHAIN,
            value=json.dumps(["primary", "backup"]),
            encrypted=False,
        )
    )
    db_session.flush()
    preset_row = db_session.execute(
        select(Setting).where(Setting.key == provider_settings.SETTING_KEY_PROVIDER_PRESETS)
    ).scalar_one()
    preset_row.encrypted = True
    db_session.commit()
    before = {
        key: (row.value, row.encrypted, row.updated_at)
        for key, row in _rows(db_session).items()
    }

    assert initialize_authoritative_settings(db_session) is False
    assert initialize_authoritative_settings(db_session) is False

    after = {
        key: (row.value, row.encrypted, row.updated_at)
        for key, row in _rows(db_session).items()
    }
    assert after == before
    decoded = provider_settings.get_presets(db_session)
    assert [(p["name"], p["enabled"]) for p in decoded] == [
        ("primary", False),
        ("backup", True),
    ]
    assert provider_settings.get_fallback_chain(db_session) == ["primary", "backup"]


def test_existing_presets_get_missing_pointer_keys_without_changing_presets(db_session):
    presets = [
        {
            "name": "kept",
            "type": "openai_compatible",
            "api_key": "kept-secret",
            "base_url": "https://kept.example/v1",
            "model": "kept-model",
            "enabled": False,
        }
    ]
    provider_settings.save_presets(db_session, presets)
    db_session.commit()

    initialize_authoritative_settings(db_session)

    assert provider_settings.get_current_provider_name(db_session) == "kept"
    assert provider_settings.get_fallback_chain(db_session) == ["kept"]
    assert provider_settings.get_presets(db_session)[0]["enabled"] is False


def test_invalid_existing_provider_config_rolls_back_all_upgrade_rows(db_session):
    db_session.add(
        Setting(
            key=provider_settings.SETTING_KEY_PROVIDER_PRESETS,
            value="{invalid",
            encrypted=True,
        )
    )
    db_session.commit()

    with pytest.raises(provider_settings.ProviderConfigError):
        initialize_authoritative_settings(db_session)

    rows = _rows(db_session)
    assert set(rows) == {provider_settings.SETTING_KEY_PROVIDER_PRESETS}


def test_new_database_upgrade_is_idempotent(db_session, monkeypatch):
    monkeypatch.setenv("MIMO_API_KEY", "first-boot-secret")

    assert initialize_authoritative_settings(db_session) is True
    first = {key: (row.value, row.encrypted) for key, row in _rows(db_session).items()}
    assert initialize_authoritative_settings(db_session) is False
    second = {key: (row.value, row.encrypted) for key, row in _rows(db_session).items()}

    assert second == first
