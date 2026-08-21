"""Supervisor graph-boundary tests: intent routing and the tool-calling loop."""

from web.backend.services.agent import (
    MAX_MODEL_CONTEXT_CHARS,
    ToolCall,
    build_supervisor_agent_service,
    create_agent_checkpointer,
    create_long_term_memory_store,
    write_memory,
)

from .chat_fakes import ScriptedSupervisorModel, StubToolSet


def test_supervisor_routes_task_message_and_emits_tool_events() -> None:
    model = ScriptedSupervisorModel(
        routes=["task"],
        tool_calls=[
            [ToolCall("create_task", {"name": "夜间巡检"})],
            [],
        ],
        answers=[["已创建任务「夜间巡检」。"]],
    )
    tools = StubToolSet(
        {
            "create_task": {
                "ok": True,
                "data": {
                    "task_id": 1,
                    "name": "夜间巡检",
                    "status": "pending",
                    "total_videos": 2,
                },
            }
        }
    )
    service = build_supervisor_agent_service(model, tools)

    items = list(service.stream_reply("帮我创建一个夜间巡检任务", "thread-create"))

    assert items == [
        {
            "type": "tool_call_start",
            "name": "create_task",
            "arguments": {"name": "夜间巡检"},
        },
        {
            "type": "tool_call_result",
            "name": "create_task",
            "result": {
                "ok": True,
                "data": {
                    "task_id": 1,
                    "name": "夜间巡检",
                    "status": "pending",
                    "total_videos": 2,
                },
            },
        },
        "已创建任务「夜间巡检」。",
    ]
    assert tools.calls == [("create_task", {"name": "夜间巡检"})]
    assert len(model.choose_prompts) == 2
    assert "工具 create_task 调用成功" in model.stream_prompts[0]
    assert "夜间巡检" in model.stream_prompts[0]


def test_supervisor_answers_chat_without_tool_calls() -> None:
    model = ScriptedSupervisorModel(routes=["chat"], answers=[["你好，有什么可以帮你？"]])
    tools = StubToolSet()
    service = build_supervisor_agent_service(model, tools)

    items = list(service.stream_reply("你好", "thread-chat"))

    assert items == ["你好，有什么可以帮你？"]
    assert tools.calls == []
    assert model.choose_prompts == []


def test_supervisor_passes_tool_failure_to_result_and_answer() -> None:
    model = ScriptedSupervisorModel(
        routes=["task"],
        tool_calls=[
            [ToolCall("get_task", {"task_id": 999})],
            [],
        ],
        answers=[["任务 999 不存在，请确认任务编号后重试。"]],
    )
    tools = StubToolSet({"get_task": {"ok": False, "error": "任务 999 不存在。"}})
    service = build_supervisor_agent_service(model, tools)

    items = list(service.stream_reply("查询任务 999 的状态", "thread-fail"))

    assert items[0] == {
        "type": "tool_call_start",
        "name": "get_task",
        "arguments": {"task_id": 999},
    }
    assert items[1] == {
        "type": "tool_call_result",
        "name": "get_task",
        "result": {"ok": False, "error": "任务 999 不存在。"},
    }
    assert items[-1] == "任务 999 不存在，请确认任务编号后重试。"


def test_supervisor_falls_back_to_chat_for_unknown_route() -> None:
    model = ScriptedSupervisorModel(routes=["gibberish"], answers=[["抱歉，我没听懂。"]])
    service = build_supervisor_agent_service(model, StubToolSet())

    items = list(service.stream_reply("？？？", "thread-fallback"))

    assert items == ["抱歉，我没听懂。"]
    assert model.choose_prompts == []


def test_task_agent_bounds_repeated_tool_calls() -> None:
    scripted_calls = [ToolCall("get_task", {"task_id": 1})] * 10
    model = ScriptedSupervisorModel(
        routes=["task"],
        tool_calls=[[call] for call in scripted_calls],
    )
    tools = StubToolSet({"get_task": {"ok": True, "data": {"task_id": 1}}})
    service = build_supervisor_agent_service(model, tools)

    items = list(service.stream_reply("查询任务", "thread-loop"))

    text_items = [item for item in items if isinstance(item, str)]
    assert text_items == ["抱歉，任务操作连续多次调用工具仍未完成，请稍后重试。"]
    assert len(model.choose_prompts) < len(scripted_calls)


def test_tool_results_are_bounded_without_dropping_current_user_intent(caplog) -> None:
    caplog.set_level("INFO", logger="web.backend.services.agent.supervisor")
    model = ScriptedSupervisorModel(
        routes=["task"],
        tool_calls=[[ToolCall("get_task", {"task_id": 1})], []],
        answers=[["完成"]],
    )
    tools = StubToolSet({"get_task": {"ok": True, "data": {"description": "结果" * 50_000}}})
    service = build_supervisor_agent_service(model, tools)

    list(service.stream_reply("必须保留的当前用户意图", "thread-large-tool"))

    final_prompt = model.stream_prompts[0]
    assert len(final_prompt) <= MAX_MODEL_CONTEXT_CHARS
    assert "必须保留的当前用户意图" in final_prompt
    assert "工具结果已按上下文预算截断" in final_prompt
    assert "agent_tool_context_truncated" in caplog.text
    assert "结果结果结果" not in caplog.text


def test_truncated_tool_result_logs_when_prior_result_is_still_retained(caplog) -> None:
    caplog.set_level("INFO", logger="web.backend.services.agent.supervisor")
    model = ScriptedSupervisorModel(
        routes=["task"],
        tool_calls=[
            [ToolCall("get_task", {"task_id": 1})],
            [ToolCall("list_tasks", {})],
            [],
        ],
        answers=[["完成"]],
    )
    tools = StubToolSet(
        {
            "get_task": {"ok": True, "data": {"task_id": 1}},
            "list_tasks": {"ok": True, "data": {"description": "结果" * 50_000}},
        }
    )
    service = build_supervisor_agent_service(model, tools)

    list(service.stream_reply("保留当前意图", "thread-large-second-tool"))

    final_prompt = model.stream_prompts[0]
    assert "工具 get_task 调用成功" in final_prompt
    assert "工具结果已按上下文预算截断" in final_prompt
    assert "agent_tool_context_truncated" in caplog.text
    assert "结果结果结果" not in caplog.text


def test_tool_prompt_bounds_large_memory_before_adding_tool_result(monkeypatch) -> None:
    monkeypatch.setattr(
        "web.backend.services.agent.supervisor.recall_memories",
        lambda _store: ["旧记忆" * 20_000],
    )
    model = ScriptedSupervisorModel(
        routes=["task"],
        tool_calls=[[ToolCall("get_task", {"task_id": 1})], []],
        answers=[["完成"]],
    )
    tools = StubToolSet({"get_task": {"ok": True, "data": {"task_id": 1}}})
    service = build_supervisor_agent_service(model, tools, store=object())

    list(service.stream_reply("必须保留的当前用户意图", "thread-large-memory-tool"))

    final_prompt = model.stream_prompts[0]
    assert len(final_prompt) <= MAX_MODEL_CONTEXT_CHARS
    assert "必须保留的当前用户意图" in final_prompt
    assert "工具 get_task 调用成功" in final_prompt


def test_supervisor_chat_injects_long_term_memory(tmp_path) -> None:
    store = create_long_term_memory_store(tmp_path / "memory.db")
    try:
        write_memory(store.store, "preference", "用户偏好夜间车流素材")
        model = ScriptedSupervisorModel(routes=["chat"], answers=[["好的。"]])
        service = build_supervisor_agent_service(model, StubToolSet(), store=store.store)

        list(service.stream_reply("帮我找素材", "thread-memory"))
    finally:
        store.close()

    assert "用户偏好夜间车流素材" in model.stream_prompts[0]


def test_supervisor_keeps_history_per_thread(tmp_path) -> None:
    checkpointer = create_agent_checkpointer(tmp_path / "agent_state.db")
    try:
        first_model = ScriptedSupervisorModel(routes=["chat"], answers=[["第一次回答"]])
        first_service = build_supervisor_agent_service(
            first_model, StubToolSet(), checkpointer=checkpointer.saver
        )
        list(first_service.stream_reply("第一次提问", "thread-supervisor"))

        second_model = ScriptedSupervisorModel(
            routes=["task"], tool_calls=[[]], answers=[["第二次回答"]]
        )
        second_service = build_supervisor_agent_service(
            second_model, StubToolSet(), checkpointer=checkpointer.saver
        )
        list(second_service.stream_reply("继续刚才的话题", "thread-supervisor"))
    finally:
        checkpointer.close()

    assert "第一次提问" in second_model.stream_prompts[0]
    assert "第一次回答" in second_model.stream_prompts[0]
