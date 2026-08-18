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

from src.video_agent.core.fallback_runner import (
    FallbackCallback,
    FallbackRunner,
)
from src.video_agent.providers import (
    BaseProvider,
    ProviderError,
    default_registry,
)

from . import secret_store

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


def get_presets(
    db: Session,
    *,
    commit_migrations: bool = True,
) -> List[Dict[str, Any]]:
    """
    读取 Provider 预置清单；设置键不存在时返回空列表，malformed 数据抛错。

    api_key 以密文持久化（工单 03）：读取时解密还原供 Provider 实例化使用；
    存量明文在此路径上自动加密转换，转换后旧明文不再可读。

    Raises:
        ProviderConfigError: JSON/结构非法，或密钥文件缺失、解密失败。
    """
    presets = _load_preset_structure(db)
    return _decrypt_preset_keys(db, presets, commit_migrations=commit_migrations)


def _load_preset_structure(db: Session) -> List[Any]:
    """读取并校验 preset JSON 外层结构，不触碰凭据解密。"""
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


def _decrypt_preset_keys(
    db: Session,
    presets: List[Any],
    *,
    commit_migrations: bool = True,
) -> List[Dict[str, Any]]:
    """解密 preset 中的 api_key；存量明文顺手加密回写（迁移路径）。"""
    migrated = False
    result: List[Any] = []
    for preset in presets:
        if not isinstance(preset, dict):
            result.append(preset)
            continue
        preset = dict(preset)
        api_key = preset.get("api_key") or ""
        if api_key:
            try:
                if secret_store.looks_like_token(api_key):
                    preset["api_key"] = secret_store.decrypt_secret(api_key)
                else:
                    # 存量明文：加密回写，本次返回明文供使用
                    preset["api_key"] = api_key
                    preset["_plaintext_migrated"] = True
                    migrated = True
            except secret_store.SecretStoreError as e:
                raise ProviderConfigError(str(e)) from e
        result.append(preset)
    if migrated:
        for preset in result:
            if isinstance(preset, dict) and preset.pop("_plaintext_migrated", False):
                preset["api_key"] = secret_store.encrypt_secret(preset["api_key"])
        _set_setting_value(
            db,
            SETTING_KEY_PROVIDER_PRESETS,
            json.dumps(result, ensure_ascii=False),
            encrypted=True,
        )
        if commit_migrations:
            db.commit()
        logger.info("Migrated plaintext provider api_key(s) to encrypted storage")
        # 回写后恢复解密形态返回给调用方
        for preset in result:
            if isinstance(preset, dict) and secret_store.looks_like_token(
                preset.get("api_key") or ""
            ):
                try:
                    preset["api_key"] = secret_store.decrypt_secret(preset["api_key"])
                except secret_store.SecretStoreError as e:
                    raise ProviderConfigError(str(e)) from e
    return result


def save_presets(db: Session, presets: List[Dict[str, Any]]) -> None:
    """持久化 preset 清单：api_key 入库前一律加密（已是密文的保持原样）。"""
    encrypted_presets: List[Any] = []
    for preset in presets:
        if not isinstance(preset, dict):
            encrypted_presets.append(preset)
            continue
        preset = dict(preset)
        api_key = preset.get("api_key") or ""
        if api_key and not secret_store.looks_like_token(api_key):
            try:
                preset["api_key"] = secret_store.encrypt_secret(api_key)
            except secret_store.SecretStoreError as e:
                raise ProviderConfigError(str(e)) from e
        encrypted_presets.append(preset)
    _set_setting_value(
        db,
        SETTING_KEY_PROVIDER_PRESETS,
        json.dumps(encrypted_presets, ensure_ascii=False),
        encrypted=True,
    )


def get_preset_by_name(db: Session, name: str) -> Dict[str, Any]:
    """按名称读取单个 preset；不存在时抛出 ProviderConfigError。"""
    for preset in get_presets(db):
        if isinstance(preset, dict) and preset.get("name") == name:
            return preset
    raise ProviderConfigError(f"Provider preset '{name}' not found in settings")


def get_current_provider_name(db: Session) -> Optional[str]:
    return _get_setting_value(db, SETTING_KEY_CURRENT_PROVIDER)


def get_fallback_chain(db: Session) -> List[str]:
    """读取降级链；缺失或 malformed 配置抛出 ProviderConfigError。"""
    raw = _get_setting_value(db, SETTING_KEY_FALLBACK_CHAIN)
    if raw is None:
        raise ProviderConfigError("provider_fallback_chain setting is missing")
    try:
        chain = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as e:
        raise ProviderConfigError(
            f"provider_fallback_chain setting is not valid JSON: {e}"
        ) from e
    if not isinstance(chain, list) or any(
        not isinstance(item, str) or not item.strip() for item in chain
    ):
        raise ProviderConfigError(
            "provider_fallback_chain setting must be a JSON list of non-empty names"
        )
    return chain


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


def create_fallback_runner(
    db: Session,
    on_fallback: Optional[FallbackCallback] = None,
) -> FallbackRunner:
    """
    按 Setting 表降级链（provider_fallback_chain）顺序实例化 FallbackRunner（工单 05）。

    - 当前 Provider 始终作为主 Provider 位于链首（Story 7：主 Provider
      重试耗尽后才切换到候选）；已包含在链中的不重复加入
    - 链中不存在或无法实例化的 preset 跳过并记录告警，不阻断其余 Provider
    - 链为空或全部不可用时抛出 ProviderConfigError，由调用方以明确失败原因结束任务

    Raises:
        ProviderConfigError: 未配置任何 Provider 或降级链无可用 Provider。
    """
    current = get_current_provider_name(db)
    if not current:
        raise ProviderConfigError(
            "No current provider configured. Please configure a provider in settings."
        )
    chain_names = get_fallback_chain(db)
    if current and current not in chain_names:
        chain_names = [current] + chain_names
    if not chain_names:
        raise ProviderConfigError(
            "No current provider configured. Please configure a provider in settings."
        )

    chain: List[Any] = []
    for name in dict.fromkeys(chain_names):
        try:
            chain.append((name, create_provider(db, name)))
        except ProviderConfigError as e:
            logger.warning(f"Skipping fallback provider '{name}': {e}")

    if not chain:
        raise ProviderConfigError(
            "Fallback chain has no usable provider. "
            "Please check provider_presets and provider_fallback_chain in settings."
        )
    return FallbackRunner(chain, on_fallback=on_fallback)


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


def seed_provider_settings(db: Session, *, commit: bool = True) -> bool:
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
    # 种子写入路径上密钥直接加密存储（工单 03）
    save_presets(db, [preset])
    _set_setting_value(db, SETTING_KEY_CURRENT_PROVIDER, DEFAULT_PRESET_NAME)
    _set_setting_value(
        db, SETTING_KEY_FALLBACK_CHAIN, json.dumps([DEFAULT_PRESET_NAME], ensure_ascii=False)
    )
    if commit:
        db.commit()
    logger.info(f"Seeded default provider preset '{DEFAULT_PRESET_NAME}' from env/legacy settings")
    return True


def ensure_provider_settings(db: Session, *, commit: bool = True) -> bool:
    """补齐 Provider 三个权威键，不覆盖已有 preset、指针或降级链。"""
    if not _setting_exists(db, SETTING_KEY_PROVIDER_PRESETS):
        return seed_provider_settings(db, commit=commit)

    presets = _load_preset_structure(db)
    names: List[str] = []
    for preset in presets:
        name = preset.get("name") if isinstance(preset, dict) else None
        if not isinstance(name, str) or not name.strip():
            raise ProviderConfigError(
                "provider_presets setting must contain objects with non-empty names"
            )
        names.append(name)
    if len(set(names)) != len(names):
        raise ProviderConfigError("provider_presets setting contains duplicate names")
    if not names:
        raise ProviderConfigError("provider_presets setting must contain at least one preset")

    changed = False
    if not _setting_exists(db, SETTING_KEY_CURRENT_PROVIDER):
        _set_setting_value(db, SETTING_KEY_CURRENT_PROVIDER, names[0])
        changed = True
    current = get_current_provider_name(db)
    if current is None or current not in names:
        raise ProviderConfigError(
            "provider_current setting must name an entry in provider_presets"
        )

    if not _setting_exists(db, SETTING_KEY_FALLBACK_CHAIN):
        _set_setting_value(
            db,
            SETTING_KEY_FALLBACK_CHAIN,
            json.dumps([current], ensure_ascii=False),
        )
        changed = True
    else:
        get_fallback_chain(db)

    if commit and changed:
        db.commit()
    return changed


def ensure_secrets_encrypted(
    db: Session,
    *,
    commit: bool = True,
    strict: bool = False,
) -> None:
    """
    启动迁移路径（工单 03）：把存量明文密钥自动加密转换。

    - 旧设置键 api_key 的明文值加密回写
    - provider_presets 中的明文 api_key 经 get_presets 的迁移路径加密回写

    密钥文件缺失且库中已有密文时不做静默降级：记录明确错误，
    由具体使用点（连通性测试 / 任务执行）向用户报错并引导重填。
    """
    legacy_value = _get_setting_value(db, LEGACY_KEY_API_KEY)
    if legacy_value and not secret_store.looks_like_token(legacy_value):
        try:
            _set_setting_value(
                db, LEGACY_KEY_API_KEY, secret_store.encrypt_secret(legacy_value), encrypted=True
            )
            if commit:
                db.commit()
            logger.info("Migrated legacy plaintext api_key setting to encrypted storage")
        except secret_store.SecretStoreError as e:
            if strict:
                raise ProviderConfigError(f"Failed to migrate legacy api_key: {e}") from e
            logger.error(f"Failed to migrate legacy api_key: {e}")
    try:
        get_presets(db, commit_migrations=commit)
    except ProviderConfigError as e:
        if strict:
            raise
        logger.error(f"Secret migration/decryption issue on startup: {e}")
