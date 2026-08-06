import json
import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import select

from ..database import get_db
from ..models import Setting
from ..schemas import (
    SettingCreate,
    SettingUpdate,
    SettingResponse,
    SettingListResponse,
    MessageResponse,
)
from ..services.provider_registry import ProviderConfigError, create_provider

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings", tags=["Settings"])


def _display_value(setting: Setting) -> str | None:
    """对外回显的设置值：加密键做掩码，provider_presets 剔除密钥字段。"""
    if setting.encrypted:
        return _mask_value(setting.value)
    if setting.key == "provider_presets" and setting.value:
        try:
            presets = json.loads(setting.value)
            if isinstance(presets, list):
                masked = [
                    {k: ("***" if k == "api_key" else v) for k, v in p.items()}
                    if isinstance(p, dict)
                    else p
                    for p in presets
                ]
                return json.dumps(masked, ensure_ascii=False)
        except (json.JSONDecodeError, TypeError):
            pass
        return _mask_value(setting.value)
    return setting.value


@router.get("", response_model=SettingListResponse)
def list_settings(db: Session = Depends(get_db)):
    result = db.execute(select(Setting).order_by(Setting.id.asc()))
    settings = list(result.scalars().all())
    setting_responses = []
    for s in settings:
        setting_responses.append(SettingResponse(
            id=s.id,
            key=s.key,
            value=_display_value(s),
            encrypted=s.encrypted,
            updated_at=s.updated_at,
        ))
    return SettingListResponse(settings=setting_responses, total=len(setting_responses))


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
    existing = db.execute(select(Setting).where(Setting.key == setting_data.key)).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=400, detail=f"Setting '{setting_data.key}' already exists")

    is_encrypted = setting_data.key in ("api_key",)

    setting = Setting(
        key=setting_data.key,
        value=setting_data.value,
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
        logger.error(f"Provider instantiation failed: {e}")
        return MessageResponse(message=f"Provider 配置无效: {e}", success=False)

    try:
        provider.test_connection()
        return MessageResponse(
            message=f"Provider 连通性测试通过（model: {getattr(provider, 'model', 'unknown')}）",
            success=True,
        )
    except Exception as e:
        logger.error(f"Provider connection test failed: {e}")
        return MessageResponse(message=f"Provider 连通性测试失败: {e}", success=False)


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
