"""Narrow public seam shared by Agent tool registries."""

from typing import Any

from web.backend.services.agent.tool_execution import ToolFailure, execute_registered_tool


def test_registered_tool_is_invoked_with_arguments_and_success_is_wrapped() -> None:
    calls: list[tuple[object, dict[str, Any]]] = []
    handler = object()

    def invoke(selected: object, arguments: dict[str, Any]) -> dict[str, Any]:
        calls.append((selected, arguments))
        return {"task_id": 7}

    result = execute_registered_tool(
        name="create_task",
        arguments={"name": "夜间素材"},
        handlers={"create_task": handler},
        invoke=invoke,
    )

    assert result == {"ok": True, "data": {"task_id": 7}}
    assert calls == [(handler, {"name": "夜间素材"})]


def test_unknown_registered_tool_does_not_invoke_a_handler() -> None:
    calls: list[str] = []

    result = execute_registered_tool(
        name="explode",
        arguments={},
        handlers={},
        invoke=lambda handler, arguments: calls.append("called"),
    )

    assert result == {"ok": False, "error": "未知工具：explode"}
    assert calls == []


def test_registered_tool_preserves_toolset_specific_failure_result() -> None:
    result = execute_registered_tool(
        name="create_task",
        arguments={},
        handlers={"create_task": object()},
        invoke=lambda handler, arguments: ToolFailure("任务数据库当前不可用。"),
    )

    assert result == {"ok": False, "error": "任务数据库当前不可用。"}


def test_registered_tool_does_not_infer_failure_from_payload_keys() -> None:
    result = execute_registered_tool(
        name="inspect",
        arguments={},
        handlers={"inspect": object()},
        invoke=lambda handler, arguments: {"ok": False, "status": "healthy"},
    )

    assert result == {
        "ok": True,
        "data": {"ok": False, "status": "healthy"},
    }
