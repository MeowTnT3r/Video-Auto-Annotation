"""Public-boundary tests for conversation and long-term-memory input limits."""

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from types import SimpleNamespace

import pytest

from web.backend.services.agent import (
    AgentInputValidationError,
    MAX_CHAT_MESSAGE_BYTES,
    MAX_CHAT_MESSAGE_CHARS,
    MAX_MEMORY_KEY_CHARS,
    MAX_MEMORY_ITEMS_PER_NAMESPACE,
    MAX_MEMORY_NAMESPACE_SEGMENT_CHARS,
    MAX_MEMORY_TEXT_BYTES,
    MAX_MEMORY_TEXT_CHARS,
    MAX_MEMORY_WRITES_PER_TURN,
    MAX_RECALLED_MEMORY_BYTES,
    MAX_RECALLED_MEMORY_ITEMS,
    MAX_THREAD_ID_CHARS,
    SettingsTagToolSet,
    ToolCall,
    build_agent_service,
    build_supervisor_agent_service,
    create_agent_checkpointer,
    create_long_term_memory_store,
    recall_memories,
    write_memory,
)

from .chat_fakes import ScriptedStreamingChatModel, ScriptedSupervisorModel, StubToolSet


def test_chat_http_accepts_message_character_limit_and_rejects_one_more(
    agent_client,
) -> None:
    model = ScriptedStreamingChatModel(["ok"])
    service = build_agent_service(model)

    with agent_client(service) as client:
        accepted = client.post(
            "/api/chat",
            json={"message": "a" * MAX_CHAT_MESSAGE_CHARS, "thread_id": "limit-chat"},
        )
        rejected = client.post(
            "/api/chat",
            json={
                "message": "a" * (MAX_CHAT_MESSAGE_CHARS + 1),
                "thread_id": "limit-chat",
            },
        )

    assert accepted.status_code == 200
    assert rejected.status_code == 422
    assert len(model.prompts) == 1


def test_chat_http_enforces_utf8_size_before_calling_model(agent_client) -> None:
    model = ScriptedStreamingChatModel(["ok"])
    service = build_agent_service(model)
    exact = "😀" * (MAX_CHAT_MESSAGE_BYTES // 4)

    with agent_client(service) as client:
        accepted = client.post("/api/chat", json={"message": exact, "thread_id": "utf8-limit"})
        rejected = client.post(
            "/api/chat", json={"message": exact + "😀", "thread_id": "utf8-limit"}
        )

    assert accepted.status_code == 200
    assert rejected.status_code == 422
    assert len(model.prompts) == 1


def test_agent_service_rejects_oversized_message_before_model_or_checkpoint(
    tmp_path,
) -> None:
    model = ScriptedStreamingChatModel(["should not run"])
    checkpointer = create_agent_checkpointer(tmp_path / "state.db")
    service = build_agent_service(model, checkpointer=checkpointer.saver)
    try:
        with pytest.raises(AgentInputValidationError, match="用户消息"):
            list(service.stream_reply("a" * (MAX_CHAT_MESSAGE_CHARS + 1), "thread"))

        assert model.prompts == []
        assert checkpointer.saver.is_setup is False
    finally:
        checkpointer.close()


@pytest.mark.parametrize(
    ("namespace", "key", "text"),
    [
        (("../memory",), "key", "safe"),
        (("n" * (MAX_MEMORY_NAMESPACE_SEGMENT_CHARS + 1),), "key", "safe"),
        (("memory",), "../key", "safe"),
        (("memory",), "k" * (MAX_MEMORY_KEY_CHARS + 1), "safe"),
        (("memory",), "key", "t" * (MAX_MEMORY_TEXT_CHARS + 1)),
        (("memory",), "key", " \r\n"),
    ],
)
def test_long_term_memory_rejects_invalid_fields_without_writing(
    tmp_path, namespace: tuple[str, ...], key: str, text: str
) -> None:
    memory = create_long_term_memory_store(tmp_path / "memory-limits.db")
    try:
        write_memory(
            memory.store,
            "k" * MAX_MEMORY_KEY_CHARS,
            "t" * MAX_MEMORY_TEXT_CHARS,
            namespace=("n" * MAX_MEMORY_NAMESPACE_SEGMENT_CHARS,),
        )

        with pytest.raises(AgentInputValidationError):
            write_memory(memory.store, key, text, namespace=namespace)

        assert recall_memories(
            memory.store,
            namespace=("n" * MAX_MEMORY_NAMESPACE_SEGMENT_CHARS,),
        ) == ["t" * MAX_MEMORY_TEXT_CHARS]
        assert recall_memories(memory.store, namespace=("memory",)) == []
    finally:
        memory.close()


def test_long_term_memory_enforces_utf8_size_boundary(tmp_path) -> None:
    memory = create_long_term_memory_store(tmp_path / "memory-bytes.db")
    exact = "😀" * (MAX_MEMORY_TEXT_BYTES // 4)
    try:
        write_memory(memory.store, "exact", exact)

        with pytest.raises(AgentInputValidationError, match="字节"):
            write_memory(memory.store, "too-large", exact + "😀")

        assert recall_memories(memory.store) == [exact]
    finally:
        memory.close()


def test_long_term_memory_accepts_item_limit_but_rejects_one_more(tmp_path) -> None:
    memory = create_long_term_memory_store(tmp_path / "memory-count.db")
    try:
        for index in range(MAX_MEMORY_ITEMS_PER_NAMESPACE):
            write_memory(memory.store, f"key-{index}", f"memory-{index}")

        with pytest.raises(AgentInputValidationError, match="条"):
            write_memory(memory.store, "one-more", "must not persist")

        write_memory(memory.store, "key-0", "updated at the boundary")
        assert memory.store.get(("memory",), "one-more") is None
        assert memory.store.get(("memory",), "key-0").value == {"memory": "updated at the boundary"}
    finally:
        memory.close()


class _SlowMemoryStore:
    """Database-boundary fake that makes competing capacity checks overlap."""

    def __init__(self) -> None:
        self.values = {
            f"key-{index}": {"memory": f"memory-{index}"}
            for index in range(MAX_MEMORY_ITEMS_PER_NAMESPACE - 1)
        }
        self._lock = Lock()

    def get(self, namespace, key):
        with self._lock:
            value = self.values.get(key)
        return SimpleNamespace(value=value) if value is not None else None

    def search(self, namespace, *, limit):
        with self._lock:
            snapshot = list(self.values.values())[:limit]
        time.sleep(0.05)
        return [SimpleNamespace(value=value) for value in snapshot]

    def put(self, namespace, key, value) -> None:
        with self._lock:
            self.values[key] = value


def test_long_term_memory_item_limit_is_atomic_for_concurrent_writers() -> None:
    store = _SlowMemoryStore()
    start = Barrier(2)

    def write(key: str) -> str:
        start.wait()
        try:
            write_memory(store, key, "concurrent memory")
        except AgentInputValidationError:
            return "rejected"
        return "written"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(write, ["candidate-a", "candidate-b"]))

    assert sorted(results) == ["rejected", "written"]
    assert len(store.values) == MAX_MEMORY_ITEMS_PER_NAMESPACE


def test_long_term_memory_recall_is_bounded_by_count_and_utf8_size(tmp_path) -> None:
    memory = create_long_term_memory_store(tmp_path / "memory-recall.db")
    try:
        for index in range(MAX_RECALLED_MEMORY_ITEMS + 1):
            write_memory(memory.store, f"small-{index}", f"memory-{index}")

        recalled_by_count = recall_memories(memory.store)

        assert len(recalled_by_count) == MAX_RECALLED_MEMORY_ITEMS

        for index in range(5):
            write_memory(
                memory.store,
                f"large-{index}",
                "😀" * (MAX_MEMORY_TEXT_BYTES // 4),
                namespace=("large",),
            )

        recalled_by_size = recall_memories(memory.store, namespace=("large",))

        assert sum(len(item.encode("utf-8")) for item in recalled_by_size) <= (
            MAX_RECALLED_MEMORY_BYTES
        )
        assert len(recalled_by_size) == MAX_RECALLED_MEMORY_BYTES // MAX_MEMORY_TEXT_BYTES
    finally:
        memory.close()


def test_remember_memory_tool_returns_readable_limit_error_without_partial_write(
    db_session, tmp_path
) -> None:
    memory = create_long_term_memory_store(tmp_path / "memory-tool.db")
    try:
        toolset = SettingsTagToolSet(db_session, store=memory.store)
        accepted = toolset.execute(
            "remember_memory",
            {"key": "k" * MAX_MEMORY_KEY_CHARS, "text": "valid boundary"},
        )
        rejected = toolset.execute(
            "remember_memory",
            {"key": "too-large", "text": " " + "t" * MAX_MEMORY_TEXT_CHARS + " "},
        )

        assert accepted["ok"] is True
        assert rejected["ok"] is False
        assert "4096" in rejected["error"]
        assert memory.store.get(("memory",), "too-large") is None
    finally:
        memory.close()


def test_agent_turn_limits_memory_writes_from_one_model_response() -> None:
    calls = [
        ToolCall("remember_memory", {"key": f"key-{index}", "text": f"memory-{index}"})
        for index in range(MAX_MEMORY_WRITES_PER_TURN + 1)
    ]
    model = ScriptedSupervisorModel(
        routes=["settings"],
        tool_calls=[calls, []],
        answers=[["已处理记忆请求。"]],
    )
    settings_tools = StubToolSet(
        {
            "remember_memory": {
                "ok": True,
                "data": {"key": "recorded", "memory": "recorded"},
            }
        }
    )
    service = build_supervisor_agent_service(
        model,
        StubToolSet(),
        settings_tools=settings_tools,
    )

    items = list(service.stream_reply("请记住这些内容", "thread-memory-write-limit"))

    assert len(settings_tools.calls) == MAX_MEMORY_WRITES_PER_TURN
    rejected_results = [
        item
        for item in items
        if isinstance(item, dict)
        and item.get("type") == "tool_call_result"
        and item.get("result", {}).get("ok") is False
    ]
    assert rejected_results == [
        {
            "type": "tool_call_result",
            "name": "remember_memory",
            "result": {
                "ok": False,
                "error": f"单次对话最多写入 {MAX_MEMORY_WRITES_PER_TURN} 条长期记忆。",
            },
        }
    ]


@pytest.mark.parametrize(
    "thread_id",
    [
        "../escape",
        "folder/thread",
        "ambiguous:id",
        "line\nbreak",
        "含中文",
        "t" * (MAX_THREAD_ID_CHARS + 1),
    ],
)
def test_chat_http_rejects_unsafe_thread_ids_before_calling_model(
    agent_client, thread_id: str
) -> None:
    model = ScriptedStreamingChatModel(["ok"])
    service = build_agent_service(model)

    with agent_client(service) as client:
        accepted = client.post(
            "/api/chat",
            json={"message": "边界 thread", "thread_id": "t" * MAX_THREAD_ID_CHARS},
        )
        rejected = client.post("/api/chat", json={"message": "非法 thread", "thread_id": thread_id})

    assert accepted.status_code == 200
    assert rejected.status_code == 422
    assert len(model.prompts) == 1


@pytest.mark.parametrize(
    ("message", "thread_id", "error_text"),
    [(" \r\n", "thread", "用户消息"), ("hello", "../escape", "thread_id")],
)
def test_agent_service_rejects_blank_message_and_unsafe_thread_before_state(
    tmp_path, message: str, thread_id: str, error_text: str
) -> None:
    model = ScriptedStreamingChatModel(["should not run"])
    checkpointer = create_agent_checkpointer(tmp_path / f"{error_text}.db")
    service = build_agent_service(model, checkpointer=checkpointer.saver)
    try:
        with pytest.raises(AgentInputValidationError, match=error_text):
            list(service.stream_reply(message, thread_id))

        assert model.prompts == []
        assert checkpointer.saver.is_setup is False
    finally:
        checkpointer.close()


def test_maximum_thread_id_streams_and_restores_context(tmp_path, agent_client) -> None:
    thread_id = "t" * MAX_THREAD_ID_CHARS
    checkpointer = create_agent_checkpointer(tmp_path / "boundary-resume.db")
    first_model = ScriptedStreamingChatModel(["边界首轮回答"])
    first_service = build_agent_service(first_model, checkpointer=checkpointer.saver)
    try:
        with agent_client(first_service) as client:
            first = client.post(
                "/api/chat",
                json={"message": "a" * MAX_CHAT_MESSAGE_CHARS, "thread_id": thread_id},
            )

        second_model = ScriptedStreamingChatModel(["边界续接回答"])
        second_service = build_agent_service(second_model, checkpointer=checkpointer.saver)
        with agent_client(second_service) as client:
            second = client.post(
                "/api/chat",
                json={"message": "继续", "thread_id": thread_id},
            )
    finally:
        checkpointer.close()

    assert first.status_code == 200
    assert second.status_code == 200
    assert "a" * MAX_CHAT_MESSAGE_CHARS in second_model.prompts[0]
    assert "边界首轮回答" in second_model.prompts[0]
