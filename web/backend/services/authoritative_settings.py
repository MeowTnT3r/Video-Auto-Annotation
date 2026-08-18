"""Setting 表权威运行配置的原子初始化与旧库升级。"""

from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Setting
from .chat_provider_config import CHAT_PROVIDER_SETTING_DEFAULTS
from .knowledge.embedder import DEFAULT_EMBEDDING_MODEL, SETTING_KEY_EMBEDDING_MODEL
from .provider_registry import ensure_provider_settings, ensure_secrets_encrypted


AUTHORITATIVE_SETTING_DEFAULTS: Mapping[str, tuple[str, bool]] = {
    "api_key": ("", True),
    "max_workers": ("5", False),
    "ai_base_url": ("https://api.xiaomimimo.com/v1", False),
    "ai_model": ("xiaomi/mimo-v2.5", False),
    SETTING_KEY_EMBEDDING_MODEL: (DEFAULT_EMBEDDING_MODEL, False),
    **{
        key: (value, encrypted)
        for key, value, encrypted in CHAT_PROVIDER_SETTING_DEFAULTS
    },
}


def initialize_authoritative_settings(db: Session) -> bool:
    """幂等补齐全部权威设置，并以单次事务提交整个升级。

    已存在的行（包括空值、密文标记和 Provider JSON 内的扩展字段）不会被
    默认值覆盖。任何 Provider 配置解析或凭据迁移失败都会回滚本次新增/修改，
    由启动调用方获得明确异常，而不是留下半初始化状态。
    """
    try:
        existing_keys = set(db.execute(select(Setting.key)).scalars().all())
        missing_defaults = [
            key for key in AUTHORITATIVE_SETTING_DEFAULTS if key not in existing_keys
        ]
        for key, (value, encrypted) in AUTHORITATIVE_SETTING_DEFAULTS.items():
            if key not in existing_keys:
                db.add(Setting(key=key, value=value, encrypted=encrypted))

        provider_changed = ensure_provider_settings(db, commit=False)
        # 已加密凭据但本机密钥文件缺失不属于 schema 升级失败：保留原配置，
        # 由具体 Provider 使用点给出“重新填写密钥”的明确错误。
        ensure_secrets_encrypted(db, commit=False, strict=False)
        changed = bool(
            missing_defaults
            or provider_changed
            or db.new
            or db.dirty
            or db.deleted
        )
        if changed:
            db.commit()
        return changed
    except Exception:
        db.rollback()
        raise
