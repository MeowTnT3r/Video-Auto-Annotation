"""对话模型的 Setting 表配置来源。"""

from dataclasses import dataclass
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Setting
from . import secret_store


SETTING_KEY_CHAT_BASE_URL = "chat_base_url"
SETTING_KEY_CHAT_MODEL = "chat_model"
SETTING_KEY_CHAT_API_KEY = "chat_api_key"

CHAT_MODEL_SETTING_DEFAULTS = (
    (SETTING_KEY_CHAT_BASE_URL, "", False),
    (SETTING_KEY_CHAT_MODEL, "", False),
    (SETTING_KEY_CHAT_API_KEY, "", True),
)


class ChatModelConfigError(Exception):
    """对话模型配置缺失、非法或不可读取。"""


@dataclass(frozen=True)
class ChatModelConfig:
    """已校验、可直接用于 OpenAI 兼容客户端组装的对话配置。"""

    base_url: str
    model: str
    api_key: str


def validate_chat_model_setting(key: str, value: str) -> None:
    """校验单个对话模型设置值；空值表示尚未配置，允许持久化。"""
    if key == SETTING_KEY_CHAT_MODEL and value and not value.strip():
        raise ChatModelConfigError("chat_model 不能只包含空白字符。")
    if key != SETTING_KEY_CHAT_BASE_URL or not value:
        return
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ChatModelConfigError(
            "chat_base_url 必须是包含主机名的 http 或 https 地址。"
        )


def ensure_chat_model_settings(db: Session) -> bool:
    """补齐缺失的对话模型设置键，不覆盖任何存量配置。"""
    keys = {key for key, _value, _encrypted in CHAT_MODEL_SETTING_DEFAULTS}
    existing = set(
        db.execute(select(Setting.key).where(Setting.key.in_(keys))).scalars().all()
    )
    missing = [item for item in CHAT_MODEL_SETTING_DEFAULTS if item[0] not in existing]
    if not missing:
        return False

    for key, value, encrypted in missing:
        db.add(Setting(key=key, value=value, encrypted=encrypted))
    db.commit()
    return True


def get_chat_model_config(db: Session) -> ChatModelConfig:
    """从 Setting 表读取完整对话配置，统一翻译缺失与密钥错误。"""
    keys = {key for key, _value, _encrypted in CHAT_MODEL_SETTING_DEFAULTS}
    rows = db.execute(select(Setting).where(Setting.key.in_(keys))).scalars().all()
    values = {row.key: (row.value or "").strip() for row in rows}
    missing = sorted(key for key in keys if not values.get(key))
    if missing:
        raise ChatModelConfigError(
            f"对话模型配置缺失：{', '.join(missing)}。请在设置页填写完整配置。"
        )

    base_url = values[SETTING_KEY_CHAT_BASE_URL]
    validate_chat_model_setting(SETTING_KEY_CHAT_BASE_URL, base_url)

    encrypted_api_key = values[SETTING_KEY_CHAT_API_KEY]
    if not secret_store.looks_like_token(encrypted_api_key):
        raise ChatModelConfigError(
            "chat_api_key 配置非法：密钥未加密存储，请重新填写完整密钥。"
        )
    try:
        api_key = secret_store.decrypt_secret(encrypted_api_key)
    except secret_store.SecretStoreError as e:
        raise ChatModelConfigError(f"对话模型密钥不可用：{e}") from e

    return ChatModelConfig(
        base_url=base_url,
        model=values[SETTING_KEY_CHAT_MODEL],
        api_key=api_key,
    )
