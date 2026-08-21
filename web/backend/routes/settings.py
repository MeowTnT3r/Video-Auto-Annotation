import json
import logging
import re
from typing import Any, Dict, List, Optional, cast

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import select

from ..database import get_db
from ..models import Setting
from ..schemas import (
    SettingCreate,
    ProviderConfigurationUpdate,
    SettingUpdate,
    SettingResponse,
    SettingListResponse,
    MessageResponse,
)
from ..services.provider_registry import (
    LEGACY_KEY_API_KEY,
    ProviderConfigError,
    SETTING_KEY_CURRENT_PROVIDER,
    SETTING_KEY_FALLBACK_CHAIN,
    SETTING_KEY_PROVIDER_PRESETS,
    create_provider,
    get_presets,
    save_provider_configuration,
)
from ..services import secret_store
from ..services.chat_provider_config import (
    ChatProviderConfigError,
    SETTING_KEY_CHAT_API_KEY,
    validate_chat_provider_setting,
)
from src.video_agent.utils.security_utils import (
    is_sensitive_field,
    redact_sensitive_text,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings", tags=["Settings"])

#: 需要加密持久化的单值设置键（工单 03）
_ENCRYPTED_SINGLE_KEYS = (LEGACY_KEY_API_KEY, SETTING_KEY_CHAT_API_KEY)
_PROVIDER_SETTING_KEYS = frozenset(
    {
        SETTING_KEY_PROVIDER_PRESETS,
        SETTING_KEY_CURRENT_PROVIDER,
        SETTING_KEY_FALLBACK_CHAIN,
    }
)
_ALLOWED_SETTING_KEYS = frozenset(
    {
        *_PROVIDER_SETTING_KEYS,
        *_ENCRYPTED_SINGLE_KEYS,
        "max_workers",
        "ai_base_url",
        "ai_model",
        "embedding_model",
        "chat_base_url",
        "chat_model",
        "chat_timeout_seconds",
    }
)


#: _mask_value 产出的掩码形态：首3位 + 连续星号（≥ 3）+ 尾3位
_MASK_DISPLAY_RE = re.compile(r"^.{3}\*{3,}.{3}$", re.DOTALL)


def _looks_masked(value: str) -> bool:
    """判断提交值是否为回显掩码（前端未改动密钥时的占位）。

    覆盖两种形态：全 * / 全 • 串（如 "***"、"••••••••"），
    以及 _mask_value 产出的 "首3位+连续星号+尾3位" 形态。
    """
    if not value:
        return False
    if set(value) <= {"*", "\u2022"}:
        return True
    return bool(_MASK_DISPLAY_RE.match(value))


def _merge_secret_submission(
    submitted: object,
    existing: object,
    *,
    path: str = "provider_presets",
) -> object:
    """Apply preserve/replace/clear semantics recursively to sensitive fields."""
    if isinstance(submitted, dict):
        existing_mapping = existing if isinstance(existing, dict) else {}
        merged: dict[object, object] = {}
        for key, value in submitted.items():
            field = str(key)
            field_path = f"{path}.{field}"
            previous = existing_mapping.get(key)
            if is_sensitive_field(field):
                if not isinstance(value, str):
                    raise ProviderConfigError(f"{field_path} 敏感字段必须是字符串。")
                if _looks_masked(value):
                    if isinstance(previous, str) and previous:
                        merged[key] = previous
                    else:
                        raise ProviderConfigError(
                            f"{field_path} 提交了掩码值，但没有可保留的存量凭据。"
                            "请重新填写完整凭据。"
                        )
                else:
                    merged[key] = value
                continue
            merged[key] = _merge_secret_submission(
                value,
                previous,
                path=field_path,
            )
        return merged
    if isinstance(submitted, list):
        existing_sequence = existing if isinstance(existing, list) else []
        return [
            _merge_secret_submission(
                item,
                existing_sequence[index] if index < len(existing_sequence) else None,
                path=f"{path}[{index}]",
            )
            for index, item in enumerate(submitted)
        ]
    return submitted


def _validate_chat_setting_submission(key: str, value: str) -> None:
    """统一校验 PUT/POST 提交的对话 Provider 设置。"""
    if key == SETTING_KEY_CHAT_API_KEY and _looks_masked(value):
        raise HTTPException(
            status_code=400,
            detail="chat_api_key 不能提交掩码回显值，请重新填写完整密钥。",
        )
    try:
        validate_chat_provider_setting(key, value)
    except ChatProviderConfigError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _validate_setting_submission(key: str, value: str) -> None:
    if key not in _ALLOWED_SETTING_KEYS:
        raise HTTPException(status_code=400, detail=f"Setting key '{key}' is not supported")
    _validate_chat_setting_submission(key, value)
    if key == "max_workers":
        try:
            workers = int(value)
        except ValueError as error:
            raise HTTPException(
                status_code=400, detail="max_workers 必须是 1 至 10 的整数。"
            ) from error
        if str(workers) != value.strip() or not 1 <= workers <= 10:
            raise HTTPException(status_code=400, detail="max_workers 必须是 1 至 10 的整数。")
    if key in {"ai_model", "embedding_model"} and not value.strip():
        raise HTTPException(status_code=400, detail=f"{key} 不能为空。")


def _normalize_presets_value(value: str, db: Session) -> str:
    """
    规范化设置页提交的 provider_presets JSON：
    掩码或空的 api_key 保留库中已有密钥；明文凭由 save_presets 加密入库。

    提交值为掩码回显但存量密钥不可读时（如加密密钥文件缺失），拒绝写入并
    明确提示重填完整密钥，避免掩码串被加密入库静默毁掉存量密钥位（工单 09）。

    Raises:
        ProviderConfigError: 掩码回显提交且无法用存量密钥替换。
    """
    try:
        presets = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value
    if not isinstance(presets, list):
        return value
    existing_unreadable = False
    try:
        existing_presets = [
            p for p in get_presets(db, commit_migrations=False) if isinstance(p, dict)
        ]
        existing = {p.get("name"): p for p in existing_presets if isinstance(p.get("name"), str)}
    except ProviderConfigError as e:
        logger.warning(
            "Cannot read existing presets during normalization: %s",
            redact_sensitive_text(str(e)),
        )
        existing = {}
        existing_presets = []
        existing_unreadable = True
    submitted_names = {
        preset.get("name")
        for preset in presets
        if isinstance(preset, dict) and isinstance(preset.get("name"), str)
    }
    unmatched_existing = [
        preset for preset in existing_presets if preset.get("name") not in submitted_names
    ]
    unmatched_submitted_indexes = [
        index
        for index, preset in enumerate(presets)
        if isinstance(preset, dict)
        and isinstance(preset.get("name"), str)
        and preset.get("name") not in existing
    ]
    rename_source = (
        unmatched_existing[0]
        if len(unmatched_existing) == len(unmatched_submitted_indexes) == 1
        else None
    )
    rename_target_index = unmatched_submitted_indexes[0] if rename_source is not None else None
    normalized = []
    for index, preset in enumerate(presets):
        if not isinstance(preset, dict):
            normalized.append(preset)
            continue
        preset = dict(preset)
        name = preset.get("name")
        existing_preset = existing.get(name) if isinstance(name, str) else None
        if existing_preset is None and index == rename_target_index:
            existing_preset = rename_source
        if existing_unreadable and any(
            is_sensitive_field(str(key)) and isinstance(item, str) and _looks_masked(item)
            for key, item in preset.items()
        ):
            raise ProviderConfigError(
                f"Provider '{preset.get('name') or '(未命名)'}' 的存量凭据不可读取。"
                "请重新填写完整凭据。"
            )
        normalized.append(_merge_secret_submission(preset, existing_preset))
    return json.dumps(normalized, ensure_ascii=False)


def _write_provider_setting_transaction(key: str, value: str, db: Session) -> Setting:
    """兼容逐键 API，但始终按完整 Provider 配置整体校验和提交。"""
    try:
        current_provider = db.execute(
            select(Setting.value).where(Setting.key == SETTING_KEY_CURRENT_PROVIDER)
        ).scalar_one_or_none()
        fallback_raw = db.execute(
            select(Setting.value).where(Setting.key == SETTING_KEY_FALLBACK_CHAIN)
        ).scalar_one_or_none()
        fallback_chain = json.loads(fallback_raw) if fallback_raw is not None else []

        if key == SETTING_KEY_PROVIDER_PRESETS:
            normalized = _normalize_presets_value(value, db)
            presets = json.loads(normalized)
        else:
            presets = get_presets(db, commit_migrations=False)
            if key == SETTING_KEY_CURRENT_PROVIDER:
                current_provider = value
            else:
                fallback_chain = json.loads(value)

        if not isinstance(presets, list) or not isinstance(fallback_chain, list):
            raise ProviderConfigError("Provider 配置必须使用 JSON 数组。")

        save_provider_configuration(
            db,
            cast(List[Dict[str, Any]], presets),
            current_provider or "",
            cast(List[str], fallback_chain),
        )
        db.commit()
    except (ProviderConfigError, json.JSONDecodeError, TypeError) as error:
        db.rollback()
        raise HTTPException(status_code=400, detail=redact_sensitive_text(str(error)))

    return db.execute(select(Setting).where(Setting.key == key)).scalar_one()


def _display_value(setting: Setting) -> str | None:
    """对外回显的设置值：provider_presets 做结构化掩码（仅剔除密钥），
    其余加密键整体掩码。"""
    if setting.key == "provider_presets" and setting.value:
        try:
            presets = json.loads(setting.value)
            if isinstance(presets, list):
                masked = cast(list[object], secret_store.redact_sensitive_fields(presets))
                return json.dumps(masked, ensure_ascii=False)
        except (json.JSONDecodeError, TypeError):
            pass
        return _mask_value(setting.value)
    if setting.encrypted:
        return _mask_value(setting.value)
    return setting.value


@router.get("", response_model=SettingListResponse)
def list_settings(db: Session = Depends(get_db)):
    result = db.execute(select(Setting).order_by(Setting.id.asc()))
    settings = list(result.scalars().all())
    setting_responses = []
    for s in settings:
        setting_responses.append(
            SettingResponse(
                id=s.id,
                key=s.key,
                value=_display_value(s),
                encrypted=s.encrypted,
                updated_at=s.updated_at,
            )
        )
    return SettingListResponse(settings=setting_responses, total=len(setting_responses))


@router.put("/provider-config", response_model=SettingListResponse)
def update_provider_configuration(
    configuration: ProviderConfigurationUpdate,
    db: Session = Depends(get_db),
):
    """整体校验并原子保存视觉 Provider 的权威三元配置。"""
    try:
        normalized_raw = _normalize_presets_value(
            json.dumps(configuration.presets, ensure_ascii=False), db
        )
        normalized = json.loads(normalized_raw)
        save_provider_configuration(
            db,
            normalized,
            configuration.current_provider,
            configuration.fallback_chain,
        )
        db.commit()
    except (ProviderConfigError, json.JSONDecodeError) as error:
        db.rollback()
        raise HTTPException(status_code=400, detail=redact_sensitive_text(str(error)))

    rows = list(
        db.execute(
            select(Setting)
            .where(Setting.key.in_(_PROVIDER_SETTING_KEYS))
            .order_by(Setting.id.asc())
        ).scalars()
    )
    responses = [
        SettingResponse(
            id=row.id,
            key=row.key,
            value=_display_value(row),
            encrypted=row.encrypted,
            updated_at=row.updated_at,
        )
        for row in rows
    ]
    return SettingListResponse(settings=responses, total=len(responses))


@router.get("/{key}", response_model=SettingResponse)
def get_setting(
    key: str,
    db: Session = Depends(get_db),
):
    result = db.execute(select(Setting).where(Setting.key == key)).scalar_one_or_none()
    if not result:
        raise HTTPException(status_code=404, detail=f"Setting '{key}' not found")
    return SettingResponse(
        id=result.id,
        key=result.key,
        value=_display_value(result),
        encrypted=result.encrypted,
        updated_at=result.updated_at,
    )


@router.put("/{key}", response_model=SettingResponse)
def update_setting(
    key: str,
    setting_data: SettingUpdate,
    db: Session = Depends(get_db),
):
    result = db.execute(select(Setting).where(Setting.key == key)).scalar_one_or_none()
    if not result:
        raise HTTPException(status_code=404, detail=f"Setting '{key}' not found")

    _validate_setting_submission(key, setting_data.value)

    if key in _PROVIDER_SETTING_KEYS:
        result = _write_provider_setting_transaction(key, setting_data.value, db)
        db.refresh(result)
    elif key in _ENCRYPTED_SINGLE_KEYS:
        if _looks_masked(setting_data.value):
            pass  # 掩码提交：保留库中已有密文
        else:
            result.value = secret_store.encrypt_secret(setting_data.value)
            result.encrypted = True
            db.commit()
            db.refresh(result)
    else:
        result.value = setting_data.value
        db.commit()
        db.refresh(result)

    return SettingResponse(
        id=result.id,
        key=result.key,
        value=_display_value(result),
        encrypted=result.encrypted,
        updated_at=result.updated_at,
    )


@router.post("", response_model=SettingResponse, status_code=201)
def create_setting(
    setting_data: SettingCreate,
    db: Session = Depends(get_db),
):
    existing = db.execute(
        select(Setting).where(Setting.key == setting_data.key)
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=400, detail=f"Setting '{setting_data.key}' already exists")

    _validate_setting_submission(setting_data.key, setting_data.value)

    if setting_data.key in _PROVIDER_SETTING_KEYS:
        # 写入加密统一收口（与 PUT 同路径，工单 08）：内嵌 api_key 落库
        # 即为密文，无明文窗口；掩码重提交按同一规范化规则拒绝
        setting = _write_provider_setting_transaction(setting_data.key, setting_data.value, db)
    else:
        is_encrypted = setting_data.key in _ENCRYPTED_SINGLE_KEYS
        value = setting_data.value
        if setting_data.key in _ENCRYPTED_SINGLE_KEYS and value and not _looks_masked(value):
            value = secret_store.encrypt_secret(value)

        setting = Setting(
            key=setting_data.key,
            value=value,
            encrypted=is_encrypted,
        )
        db.add(setting)
        db.commit()
        db.refresh(setting)

    return SettingResponse(
        id=setting.id,
        key=setting.key,
        value=_display_value(setting),
        encrypted=setting.encrypted,
        updated_at=setting.updated_at,
    )


@router.delete("/{key}", response_model=MessageResponse)
def delete_setting(
    key: str,
    db: Session = Depends(get_db),
):
    result = db.execute(select(Setting).where(Setting.key == key)).scalar_one_or_none()
    if not result:
        raise HTTPException(status_code=404, detail=f"Setting '{key}' not found")

    db.delete(result)
    db.commit()
    return MessageResponse(message=f"Setting '{key}' deleted", success=True)


class ProviderTestRequest(BaseModel):
    provider: Optional[str] = None


@router.post("/provider/test", response_model=MessageResponse)
def test_provider_connection(
    body: Optional[ProviderTestRequest] = None,
    db: Session = Depends(get_db),
):
    """设置页连通性测试：按 Provider 实例化执行并返回明确结果。"""
    preset_name = body.provider if body else None
    try:
        provider = create_provider(db, preset_name)
    except ProviderConfigError as e:
        safe_error = redact_sensitive_text(str(e))
        logger.error("Provider instantiation failed: %s", safe_error)
        return MessageResponse(message=f"Provider 配置无效: {safe_error}", success=False)

    try:
        provider.test_connection()
        return MessageResponse(
            message=f"Provider 连通性测试通过（model: {getattr(provider, 'model', 'unknown')}）",
            success=True,
        )
    except Exception as e:
        provider_secret = getattr(provider, "api_key", "")
        known_secrets = [provider_secret] if isinstance(provider_secret, str) else []
        safe_error = redact_sensitive_text(str(e), known_secrets)
        logger.error("Provider connection test failed: %s", safe_error)
        return MessageResponse(message=f"Provider 连通性测试失败: {safe_error}", success=False)


@router.post("/api-key/test", response_model=MessageResponse)
def test_api_key(db: Session = Depends(get_db)):
    """兼容旧前端的连通性测试入口，内部改经当前 Provider 执行。"""
    return test_provider_connection(None, db)


def _mask_value(value: str | None) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return value[:3] + "*" * (len(value) - 6) + value[-3:]
