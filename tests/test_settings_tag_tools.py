"""Settings/tag tool wrappers: existing behavior and secret-safe status output."""

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from web.backend.database import Base
from web.backend.models import Setting, Tag
from web.backend.services.agent import SettingsTagToolSet
from web.backend.services import secret_store
from web.backend.services.provider_registry import save_presets


@pytest.fixture
def db_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def test_tag_tools_list_create_and_toggle_existing_tags(db_session) -> None:
    toolset = SettingsTagToolSet(db_session)

    created = toolset.execute(
        "create_tag",
        {"name": "夜间", "value": "night", "description": "夜间场景"},
    )
    tag_id = created["data"]["id"]
    disabled = toolset.execute(
        "set_tag_active", {"tag_id": tag_id, "is_active": False}
    )
    listed = toolset.execute("list_tags", {"active_only": False})

    assert created["ok"] is True
    assert disabled == {
        "ok": True,
        "data": {
            "id": tag_id,
            "name": "夜间",
            "value": "night",
            "description": "夜间场景",
            "is_system": False,
            "is_active": False,
        },
    }
    assert listed == {"ok": True, "data": {"total": 1, "tags": [disabled["data"]]}}
    assert db_session.get(Tag, tag_id).is_active is False


def test_provider_status_masks_every_api_key_before_tool_output(
    db_session, tmp_path, monkeypatch
) -> None:
    visual_secret = "visual-plaintext-must-never-leak"
    chat_secret = "chat-plaintext-must-never-leak"
    monkeypatch.setenv("VA_SECRET_KEY_FILE", str(tmp_path / "secret.key"))
    save_presets(
        db_session,
        [
            {
                "name": "primary",
                "type": "openai_compatible",
                "base_url": "https://vision.example/v1",
                "model": "vision-v1",
                "api_key": visual_secret,
            }
        ],
    )
    db_session.add_all(
        [
            Setting(key="provider_current", value="primary"),
            Setting(key="provider_fallback_chain", value='["primary", "backup"]'),
            Setting(key="chat_base_url", value="https://chat.example/v1"),
            Setting(key="chat_model", value="chat-v1"),
            Setting(
                key="chat_api_key",
                value=secret_store.encrypt_secret(chat_secret),
                encrypted=True,
            ),
        ]
    )
    db_session.commit()

    result = SettingsTagToolSet(db_session).execute("get_provider_status", {})
    serialized = json.dumps(result, ensure_ascii=False)

    assert result["ok"] is True
    assert result["data"]["visual"]["presets"][0]["api_key"] == "***"
    assert result["data"]["chat"]["api_key"] == "***"
    assert result["data"]["visual"]["current"] == "primary"
    assert result["data"]["visual"]["configured"] is True
    assert result["data"]["chat"]["configured"] is True
    assert visual_secret not in serialized
    assert chat_secret not in serialized


def test_provider_status_reports_invalid_configuration(db_session) -> None:
    db_session.add_all(
        [
            Setting(key="provider_current", value="missing"),
            Setting(key="provider_presets", value="[]", encrypted=True),
            Setting(key="chat_base_url", value="not-a-url"),
            Setting(key="chat_model", value="chat-v1"),
            Setting(key="chat_api_key", value="plaintext", encrypted=True),
        ]
    )
    db_session.commit()

    result = SettingsTagToolSet(db_session).execute("get_provider_status", {})

    assert result["ok"] is True
    assert result["data"]["visual"]["configured"] is False
    assert result["data"]["chat"]["configured"] is False
    assert result["data"]["visual"]["diagnostic"]
    assert result["data"]["chat"]["diagnostic"]
