"""Stable, operator-facing reasons for optional Web component degradation."""

from typing import Literal, TypedDict

from typing_extensions import NotRequired

ComponentAvailability = Literal["initializing", "ready", "unavailable"]
ReadinessStatus = Literal["ready", "degraded", "not_ready"]


class ComponentReason(TypedDict):
    code: str
    message: str


class ComponentState(TypedDict):
    status: ComponentAvailability
    required: bool
    reason: NotRequired[ComponentReason]


ComponentStatuses = dict[str, ComponentState]

AGENT_DEPENDENCIES_UNAVAILABLE: ComponentReason = {
    "code": "agent_dependencies_unavailable",
    "message": "Chat/Agent 可选依赖未安装；请安装 Agent 依赖后重启服务。",
}
AGENT_RUNTIME_UNAVAILABLE: ComponentReason = {
    "code": "agent_runtime_unavailable",
    "message": "Chat/Agent 运行时暂不可用；请检查 Agent 可选依赖与状态存储配置。",
}
AGENT_STATE_UNAVAILABLE: ComponentReason = {
    "code": "agent_state_unavailable",
    "message": "Chat 状态存储暂不可用；请检查 Agent 依赖与状态存储配置。",
}
PROVIDER_CONFIGURATION_UNAVAILABLE: ComponentReason = {
    "code": "provider_configuration_unavailable",
    "message": "Provider 配置暂不可用；请在设置页检查当前 Provider 与降级链。",
}


def component_state(
    status: ComponentAvailability,
    *,
    required: bool,
    reason: ComponentReason | None = None,
) -> ComponentState:
    result: ComponentState = {"status": status, "required": required}
    if reason is not None:
        result["reason"] = reason.copy()
    return result


def readiness_status(components: ComponentStatuses) -> ReadinessStatus:
    if any(
        component["required"] and component["status"] != "ready"
        for component in components.values()
    ):
        return "not_ready"
    if any(component["status"] != "ready" for component in components.values()):
        return "degraded"
    return "ready"
