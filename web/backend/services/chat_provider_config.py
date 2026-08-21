"""对话 Provider 的 Setting 表配置来源。"""

from dataclasses import dataclass
from math import isfinite
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Setting
from . import secret_store

SETTING_KEY_CHAT_BASE_URL = "chat_base_url"
SETTING_KEY_CHAT_MODEL = "chat_model"
SETTING_KEY_CHAT_API_KEY = "chat_api_key"
SETTING_KEY_CHAT_TIMEOUT_SECONDS = "chat_timeout_seconds"
DEFAULT_CHAT_TIMEOUT_SECONDS = 60.0
MAX_CHAT_TIMEOUT_SECONDS = 300.0

CHAT_PROVIDER_SETTING_DEFAULTS = (
    (SETTING_KEY_CHAT_BASE_URL, "", False),
    (SETTING_KEY_CHAT_MODEL, "", False),
    (SETTING_KEY_CHAT_API_KEY, "", True),
    (SETTING_KEY_CHAT_TIMEOUT_SECONDS, str(int(DEFAULT_CHAT_TIMEOUT_SECONDS)), False),
)
CHAT_PROVIDER_SETTING_KEYS = frozenset(
    key for key, _value, _encrypted in CHAT_PROVIDER_SETTING_DEFAULTS
)


class ChatProviderConfigError(Exception):
    """对话 Provider 配置缺失、非法或不可读取。"""


@dataclass(frozen=True)
class ChatProviderConfig:
    """已校验、可直接用于 OpenAI 兼容客户端组装的对话 Provider 配置。"""

    base_url: str
    model: str
    api_key: str
    timeout_seconds: float = DEFAULT_CHAT_TIMEOUT_SECONDS


def validate_chat_provider_setting(key: str, value: str) -> None:
    """校验单个对话 Provider 设置值；空值表示尚未配置，允许持久化。"""
    if key in {SETTING_KEY_CHAT_MODEL, SETTING_KEY_CHAT_API_KEY}:
        if value and not value.strip():
            raise ChatProviderConfigError(f"{key} 不能只包含空白字符。")
        return
    if key == SETTING_KEY_CHAT_TIMEOUT_SECONDS:
        try:
            timeout_seconds = float(value)
        except ValueError as error:
            raise ChatProviderConfigError("chat_timeout_seconds 必须是大于 0 的秒数。") from error
        if (
            not isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or timeout_seconds > MAX_CHAT_TIMEOUT_SECONDS
        ):
            raise ChatProviderConfigError(
                f"chat_timeout_seconds 必须是大于 0 且不超过 {MAX_CHAT_TIMEOUT_SECONDS:g} 的秒数。"
            )
        return
    if key != SETTING_KEY_CHAT_BASE_URL or not value:
        return

    try:
        parsed = urlparse(value)
        hostname = parsed.hostname
        parsed.port
    except ValueError as e:
        raise ChatProviderConfigError(
            "chat_base_url 必须是包含有效主机名和端口的 http 或 https 地址。"
        ) from e
    if parsed.scheme not in {"http", "https"} or not hostname:
        raise ChatProviderConfigError("chat_base_url 必须是包含主机名的 http 或 https 地址。")


def ensure_chat_provider_settings(db: Session, *, commit: bool = True) -> bool:
    """补齐缺失的对话 Provider 设置键，不覆盖任何存量配置。"""
    existing = set(
        db.execute(select(Setting.key).where(Setting.key.in_(CHAT_PROVIDER_SETTING_KEYS)))
        .scalars()
        .all()
    )
    missing = [item for item in CHAT_PROVIDER_SETTING_DEFAULTS if item[0] not in existing]
    if not missing:
        return False

    for key, value, encrypted in missing:
        db.add(Setting(key=key, value=value, encrypted=encrypted))
    if commit:
        db.commit()
    return True


def get_chat_provider_config(db: Session) -> ChatProviderConfig:
    """从 Setting 表读取完整配置，统一翻译缺失、非法值与密钥错误。"""
    rows = (
        db.execute(select(Setting).where(Setting.key.in_(CHAT_PROVIDER_SETTING_KEYS)))
        .scalars()
        .all()
    )
    values = {row.key: (row.value or "").strip() for row in rows}
    required_keys = {
        SETTING_KEY_CHAT_BASE_URL,
        SETTING_KEY_CHAT_MODEL,
        SETTING_KEY_CHAT_API_KEY,
        SETTING_KEY_CHAT_TIMEOUT_SECONDS,
    }
    missing = sorted(key for key in required_keys if not values.get(key))
    if missing:
        raise ChatProviderConfigError(
            f"对话 Provider 配置缺失：{', '.join(missing)}。请在设置页填写完整配置。"
        )

    base_url = values[SETTING_KEY_CHAT_BASE_URL]
    validate_chat_provider_setting(SETTING_KEY_CHAT_BASE_URL, base_url)

    encrypted_api_key = values[SETTING_KEY_CHAT_API_KEY]
    if not secret_store.looks_like_token(encrypted_api_key):
        raise ChatProviderConfigError("chat_api_key 配置非法：密钥未加密存储，请重新填写完整密钥。")
    try:
        api_key = secret_store.decrypt_secret(encrypted_api_key)
    except secret_store.SecretStoreError as e:
        raise ChatProviderConfigError(f"对话 Provider 密钥不可用：{e}") from e
    validate_chat_provider_setting(SETTING_KEY_CHAT_API_KEY, api_key)

    timeout_raw = values[SETTING_KEY_CHAT_TIMEOUT_SECONDS]
    validate_chat_provider_setting(SETTING_KEY_CHAT_TIMEOUT_SECONDS, timeout_raw)

    return ChatProviderConfig(
        base_url=base_url,
        model=values[SETTING_KEY_CHAT_MODEL],
        api_key=api_key,
        timeout_seconds=float(timeout_raw),
    )
