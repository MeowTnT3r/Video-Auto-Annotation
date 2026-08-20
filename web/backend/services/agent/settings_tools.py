"""Thin settings/tag wrappers exposed to the settings sub-agent.

Tag operations delegate to :class:`TagManager`. Provider status is a read-only
view over the authoritative Setting rows; secret fields are redacted before the
result can enter a model prompt or SSE event, and are never decrypted here.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any, Sequence, cast

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...input_limits import AgentInputValidationError
from ...models import Setting, Tag
from ...schemas import TagCreate, TagUpdate
from src.video_agent.input_limits import (
    MAX_TAG_DESCRIPTION_CHARS,
    MAX_TAG_NAME_CHARS,
    MAX_TAG_VALUE_CHARS,
)
from ..chat_provider_config import (
    ChatProviderConfigError,
    SETTING_KEY_CHAT_API_KEY,
    SETTING_KEY_CHAT_BASE_URL,
    SETTING_KEY_CHAT_MODEL,
    get_chat_provider_config,
)
from ..provider_registry import (
    ProviderConfigError,
    SETTING_KEY_CURRENT_PROVIDER,
    SETTING_KEY_FALLBACK_CHAIN,
    SETTING_KEY_PROVIDER_PRESETS,
    create_provider,
    get_current_provider_name,
    get_fallback_chain,
)
from ..secret_store import redact_sensitive_fields
from ..tag_manager import TagManager
from .session_lifecycle import execute_with_owned_session
from .store import write_memory
from .task_tools import ToolSpec
from .tool_execution import ToolFailure, execute_registered_tool

logger = logging.getLogger(__name__)


class SettingsTagToolError(Exception):
    """Readable settings/tag failure safe to show in conversation."""


SETTINGS_TAG_TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="list_tags",
        description="查询标签列表，可选择只返回当前启用的标签。",
        parameters={
            "type": "object",
            "properties": {
                "active_only": {
                    "type": "boolean",
                    "description": "是否只返回启用标签（默认 false）",
                }
            },
        },
    ),
    ToolSpec(
        name="create_tag",
        description="创建一个非系统标签；名称和取值不能与现有标签重复。",
        parameters={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": MAX_TAG_NAME_CHARS,
                    "description": "标签显示名称",
                },
                "value": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": MAX_TAG_VALUE_CHARS,
                    "description": "标签 API 取值",
                },
                "description": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": MAX_TAG_DESCRIPTION_CHARS,
                    "description": "可选标签说明",
                },
            },
            "required": ["name", "value"],
        },
    ),
    ToolSpec(
        name="set_tag_active",
        description="启用或停用一个现有标签；系统标签不能停用。",
        parameters={
            "type": "object",
            "properties": {
                "tag_id": {"type": "integer", "description": "标签 ID"},
                "is_active": {"type": "boolean", "description": "目标启用状态"},
            },
            "required": ["tag_id", "is_active"],
        },
    ),
    ToolSpec(
        name="get_provider_status",
        description=(
            "查询视觉与对话 Provider 的当前配置状态、预置和降级链；" "所有密钥只返回掩码。"
        ),
        parameters={"type": "object", "properties": {}},
    ),
)

REMEMBER_MEMORY_TOOL_SPEC = ToolSpec(
    name="remember_memory",
    description="显式记住一条值得跨会话保留的用户偏好或事实。",
    parameters={
        "type": "object",
        "properties": {
            "key": {
                "type": "string",
                "description": "稳定且简短的记忆标识，例如 material-preference",
            },
            "text": {
                "type": "string",
                "description": "需要长期记住的偏好或事实原文",
            },
        },
        "required": ["key", "text"],
    },
)


def _tag_data(tag: Tag) -> dict[str, Any]:
    return {
        "id": tag.id,
        "name": tag.name,
        "value": tag.value,
        "description": tag.description,
        "is_system": tag.is_system,
        "is_active": tag.is_active,
    }


def _require_bool(arguments: dict[str, Any], key: str, default: bool | None = None) -> bool:
    value = arguments.get(key, default)
    if not isinstance(value, bool):
        raise SettingsTagToolError(f"{key} 必须是布尔值。")
    return value


def _require_tag_id(arguments: dict[str, Any]) -> int:
    value = arguments.get("tag_id")
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettingsTagToolError("缺少有效的 tag_id（标签编号）。")
    return value


def _handle_list_tags(db: Session, arguments: dict[str, Any]) -> dict[str, Any]:
    active_only = _require_bool(arguments, "active_only", False)
    tags = TagManager.get_all_tags(db, active_only=active_only)
    return {"total": len(tags), "tags": [_tag_data(tag) for tag in tags]}


def _handle_create_tag(db: Session, arguments: dict[str, Any]) -> dict[str, Any]:
    try:
        request = TagCreate.model_validate(arguments)
    except ValidationError as error:
        raise SettingsTagToolError("创建标签需要有效的 name、value 和可选 description。") from error
    return _tag_data(TagManager.create_tag(db, request))


def _handle_set_tag_active(db: Session, arguments: dict[str, Any]) -> dict[str, Any]:
    tag_id = _require_tag_id(arguments)
    is_active = _require_bool(arguments, "is_active")
    tag = TagManager.update_tag(
        db,
        tag_id,
        TagUpdate.model_validate({"is_active": is_active}),
    )
    return _tag_data(tag)


def _parse_json_list(raw: str | None, label: str) -> list[Any]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as error:
        raise SettingsTagToolError(f"{label} 配置格式无效。") from error
    if not isinstance(value, list):
        raise SettingsTagToolError(f"{label} 配置格式无效。")
    return value


def _handle_provider_status(db: Session, arguments: dict[str, Any]) -> dict[str, Any]:
    if arguments:
        raise SettingsTagToolError("查询 Provider 状态不需要参数。")
    keys = {
        SETTING_KEY_CURRENT_PROVIDER,
        SETTING_KEY_FALLBACK_CHAIN,
        SETTING_KEY_PROVIDER_PRESETS,
        SETTING_KEY_CHAT_BASE_URL,
        SETTING_KEY_CHAT_MODEL,
        SETTING_KEY_CHAT_API_KEY,
    }
    rows = db.execute(select(Setting).where(Setting.key.in_(keys))).scalars().all()
    values = {row.key: row.value or "" for row in rows}
    presets = redact_sensitive_fields(
        _parse_json_list(values.get(SETTING_KEY_PROVIDER_PRESETS), "Provider 预置")
    )
    current = get_current_provider_name(db)
    fallback_error: ProviderConfigError | None = None
    try:
        fallback_chain = get_fallback_chain(db)
    except ProviderConfigError as error:
        fallback_chain = []
        fallback_error = error
    try:
        if fallback_error is not None:
            raise fallback_error
        create_provider(db)
        visual_valid = True
        visual_diagnostic = "当前视觉 Provider 配置可用。"
    except ProviderConfigError as error:
        visual_valid = False
        visual_diagnostic = str(error)

    chat_api_key = values.get(SETTING_KEY_CHAT_API_KEY, "")
    try:
        get_chat_provider_config(db)
        chat_valid = True
        chat_diagnostic = "对话 Provider 配置可用。"
    except ChatProviderConfigError as error:
        chat_valid = False
        chat_diagnostic = str(error)
    chat = {
        "configured": chat_valid,
        "diagnostic": chat_diagnostic,
        "base_url": values.get(SETTING_KEY_CHAT_BASE_URL, ""),
        "model": values.get(SETTING_KEY_CHAT_MODEL, ""),
        "api_key": "***" if chat_api_key else "",
    }
    return {
        "visual": {
            "configured": visual_valid,
            "diagnostic": visual_diagnostic,
            "current": current,
            "fallback_chain": fallback_chain,
            "presets": presets,
        },
        "chat": chat,
    }


_HANDLERS = {
    "list_tags": _handle_list_tags,
    "create_tag": _handle_create_tag,
    "set_tag_active": _handle_set_tag_active,
    "get_provider_status": _handle_provider_status,
}
SettingsHandler = Callable[[Session, dict[str, Any]], dict[str, Any]]


class SettingsTagToolSet:
    """Settings/tag registry for the shared sub-agent tool loop."""

    def __init__(
        self,
        db: Session | None = None,
        *,
        store=None,
        session_factory: Callable[[], Session] | None = None,
    ) -> None:
        self._db = db
        self._store = store
        self._session_factory = session_factory

    @property
    def specs(self) -> Sequence[ToolSpec]:
        if self._store is None:
            return SETTINGS_TAG_TOOL_SPECS
        return (*SETTINGS_TAG_TOOL_SPECS, REMEMBER_MEMORY_TOOL_SPEC)

    def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == REMEMBER_MEMORY_TOOL_SPEC.name:
            return execute_registered_tool(
                name=name,
                arguments=arguments,
                handlers={REMEMBER_MEMORY_TOOL_SPEC.name: self._remember_memory},
                invoke=lambda handler, arguments: handler(arguments),
            )
        return execute_registered_tool(
            name=name,
            arguments=arguments,
            handlers=_HANDLERS,
            invoke=lambda handler, arguments: execute_with_owned_session(
                db=self._db,
                session_factory=self._session_factory,
                unavailable_error="设置数据库当前不可用。",
                operation=lambda db: self._execute_with_session(name, handler, arguments, db),
            ),
        )

    @staticmethod
    def _execute_with_session(
        name: str,
        handler: SettingsHandler,
        arguments: dict[str, Any],
        db: Session,
    ) -> dict[str, Any] | ToolFailure:
        try:
            return handler(db, arguments)
        except (SettingsTagToolError, ValueError) as error:
            return ToolFailure(str(error))
        except Exception:
            db.rollback()
            logger.exception("设置/标签工具 %s 执行失败", name)
            return ToolFailure("设置或标签操作失败，请稍后重试。")

    def _remember_memory(self, arguments: dict[str, Any]) -> dict[str, Any] | ToolFailure:
        if self._store is None:
            return ToolFailure("长期记忆服务当前不可用。")
        key = arguments.get("key")
        text = arguments.get("text")
        try:
            write_memory(self._store, cast(str, key), cast(str, text))
        except AgentInputValidationError as error:
            return ToolFailure(str(error))
        except Exception:
            logger.exception("长期记忆写入失败")
            return ToolFailure("长期记忆写入失败，请稍后重试。")
        return {"key": key, "memory": text}
