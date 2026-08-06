"""
Provider 配置服务（Web 侧 ProviderRegistry 门面）。

职责（遵循 ADR-0002，Setting 表为配置唯一权威）：
- Setting 表扩展三个键：当前 Provider 标识 / 模型预置清单（JSON）/ 降级链（JSON）
- 首启种子：仅在 Setting 表尚无 provider_presets 键时，把 .env 的 MIMO 配置
  （或存量旧设置键）写成默认 preset；此后 .env 修改不再影响配置
- 按名称经核心 ProviderRegistry 实例化 Provider，配置一律从 Setting 表读取
"""
import json
import logging
import os
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.video_agent.providers import (
    BaseProvider,
    ProviderError,
    default_registry,
)

logger = logging.getLogger(__name__)

#: Setting 表三个新增键
SETTING_KEY_CURRENT_PROVIDER = "provider_current"
SETTING_KEY_PROVIDER_PRESETS = "provider_presets"
SETTING_KEY_FALLBACK_CHAIN = "provider_fallback_chain"

#: 首启种子写入的默认 preset 名称
DEFAULT_PRESET_NAME = "mimo-default"

#: 旧版设置键（仅 api_key 作为迁移来源）
LEGACY_KEY_API_KEY = "api_key"


class ProviderConfigError(Exception):
    """Provider 配置读取/实例化失败。"""


def _get_setting_value(db: Session, key: str) -> Optional[str]:
    from ..models import Setting

    row = db.execute(select(Setting).where(Setting.key == key)).scalar_one_or_none()
    if row and row.value:
        return row.value
    return None


def _setting_exists(db: Session, key: str) -> bool:
    """检查设置行是否存在（不看值；空串行也视为已配置）。"""
    from ..models import Setting

    row = db.execute(select(Setting).where(Setting.key == key)).scalar_one_or_none()
    return row is not None


def _set_setting_value(db: Session, key: str, value: str, encrypted: bool = False) -> None:
    from ..models import Setting

    row = db.execute(select(Setting).where(Setting.key == key)).scalar_one_or_none()
    if row:
        row.value = value
        row.encrypted = encrypted
    else:
        db.add(Setting(key=key, value=value, encrypted=encrypted))


def get_presets(db: Session) -> List[Dict[str, Any]]:
    """读取模型预置清单；不存在或格式错误时返回空列表。"""
    raw = _get_setting_value(db, SETTING_KEY_PROVIDER_PRESETS)
    if not raw:
        return []
    try:
        presets = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as e:
        raise ProviderConfigError(f"provider_presets setting is not valid JSON: {e}") from e
    if not isinstance(presets, list):
        raise ProviderConfigError("provider_presets setting must be a JSON list")
    return presets


def get_preset_by_name(db: Session, name: str) -> Dict[str, Any]:
    """按名称读取单个 preset；不存在时抛出 ProviderConfigError。"""
    for preset in get_presets(db):
        if isinstance(preset, dict) and preset.get("name") == name:
            return preset
    raise ProviderConfigError(f"Provider preset '{name}' not found in settings")


def get_current_provider_name(db: Session) -> Optional[str]:
    return _get_setting_value(db, SETTING_KEY_CURRENT_PROVIDER)


def get_fallback_chain(db: Session) -> List[str]:
    """读取降级链（preset 名称列表）；缺省为仅含当前 Provider。"""
    raw = _get_setting_value(db, SETTING_KEY_FALLBACK_CHAIN)
    if raw:
        try:
            chain = json.loads(raw)
            if isinstance(chain, list):
                return [str(item) for item in chain]
        except (json.JSONDecodeError, TypeError):
            logger.warning("provider_fallback_chain is not valid JSON, falling back")
    current = get_current_provider_name(db)
    return [current] if current else []


def create_provider(db: Session, preset_name: Optional[str] = None) -> BaseProvider:
    """
    按名称实例化 Provider；名称缺省时使用当前 Provider。
    配置一律从 Setting 表读取。
    """
    if preset_name is None:
        preset_name = get_current_provider_name(db)
    if not preset_name:
        raise ProviderConfigError(
            "No current provider configured. Please configure a provider in settings."
        )
    preset = get_preset_by_name(db, preset_name)
    try:
        return default_registry.create(preset)
    except ProviderError as e:
        raise ProviderConfigError(f"Failed to create provider '{preset_name}': {e}") from e


def _default_capabilities() -> Dict[str, Any]:
    return {
        "supports_image_base64": True,
        "supports_image_url": True,
        "supports_video_url": False,
        "max_images": 10,
        "max_payload_bytes": 10 * 1024 * 1024,
    }


def _build_seed_preset(db: Session) -> Dict[str, Any]:
    """
    构建首启种子 preset。

    取值优先级：
    - api_key：存量旧键（仅当用户已填写非空值，迁移路径）> .env 环境变量
    - base_url / model：一律取 .env；旧键的硬编码默认值不作为迁移来源，
      避免用出厂默认值覆盖用户 .env 中的真实配置。
    """
    api_key = _get_setting_value(db, LEGACY_KEY_API_KEY) or os.environ.get("MIMO_API_KEY", "")
    base_url = os.environ.get("MIMO_BASE_URL", "https://api.xiaomimimo.com/v1")
    model = os.environ.get("MIMO_MODEL", "xiaomi/mimo-v2.5")
    return {
        "name": DEFAULT_PRESET_NAME,
        "type": "openai_compatible",
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "capabilities": _default_capabilities(),
    }


def seed_provider_settings(db: Session) -> bool:
    """
    首启种子：把 MIMO 配置写成默认 preset 并写入三个 Provider 键。

    仅在 provider_presets 键不存在时执行（仅首启生效）；
    此后 .env 修改不再影响配置，Setting 表为唯一权威。

    Returns:
        True 表示本次执行了种子写入；False 表示已存在、跳过。
    """
    if _setting_exists(db, SETTING_KEY_PROVIDER_PRESETS):
        return False

    preset = _build_seed_preset(db)
    _set_setting_value(
        db, SETTING_KEY_PROVIDER_PRESETS, json.dumps([preset], ensure_ascii=False)
    )
    _set_setting_value(db, SETTING_KEY_CURRENT_PROVIDER, DEFAULT_PRESET_NAME)
    _set_setting_value(
        db, SETTING_KEY_FALLBACK_CHAIN, json.dumps([DEFAULT_PRESET_NAME], ensure_ascii=False)
    )
    db.commit()
    logger.info(f"Seeded default provider preset '{DEFAULT_PRESET_NAME}' from env/legacy settings")
    return True
