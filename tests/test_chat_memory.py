"""Long-term memory Store persistence and graph-usage tests."""

from web.backend.services.agent import (
    DEFAULT_MEMORY_NAMESPACE,
    MAX_MODEL_CONTEXT_CHARS,
    build_agent_service,
    create_agent_checkpointer,
    create_long_term_memory_store,
    recall_memories,
    write_memory,
)

from .chat_fakes import ScriptedStreamingChatModel


def test_long_term_memory_write_recall_round_trip(tmp_path) -> None:
    store = create_long_term_memory_store(tmp_path / "memory.db")
    try:
        write_memory(store.store, "preference", "用户偏好夜间车流素材")

        assert recall_memories(store.store) == ["用户偏好夜间车流素材"]
        raw = store.store.get(DEFAULT_MEMORY_NAMESPACE, "preference")
        assert raw is not None
        assert raw.value == {"memory": "用户偏好夜间车流素材"}
    finally:
        store.close()


def test_long_term_memory_persists_across_reopen(tmp_path) -> None:
    db_path = tmp_path / "agent_state.db"

    first_store = create_long_term_memory_store(db_path)
    try:
        write_memory(first_store.store, "fact", "本地单用户部署")
    finally:
        first_store.close()

    second_store = create_long_term_memory_store(db_path)
    try:
        assert recall_memories(second_store.store) == ["本地单用户部署"]
    finally:
        second_store.close()


def test_long_term_memory_shares_db_but_not_checkpoint_tables(tmp_path) -> None:
    db_path = tmp_path / "agent_state.db"
    checkpointer = create_agent_checkpointer(db_path)
    store = create_long_term_memory_store(db_path)
    try:
        service = build_agent_service(
            ScriptedStreamingChatModel(["回答"]),
            checkpointer=checkpointer.saver,
            store=store.store,
        )
        list(service.stream_reply("你好", "thread-shared"))
        write_memory(store.store, "preference", "夜间车流")

        tables = {
            row[0]
            for row in store.store.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert "checkpoints" in tables
        assert "writes" in tables
        assert "store" in tables
    finally:
        store.close()
        checkpointer.close()


def test_clearing_conversation_state_preserves_long_term_memory(tmp_path) -> None:
    db_path = tmp_path / "agent_state.db"
    checkpointer = create_agent_checkpointer(db_path)
    store = create_long_term_memory_store(db_path)
    try:
        write_memory(store.store, "preference", "夜间车流")
        service = build_agent_service(
            ScriptedStreamingChatModel(["回答"]),
            checkpointer=checkpointer.saver,
            store=store.store,
        )
        list(service.stream_reply("你好", "thread-clear"))

        checkpointer.saver.delete_thread("thread-clear")

        assert recall_memories(store.store) == ["夜间车流"]
    finally:
        store.close()
        checkpointer.close()


def test_graph_recalls_memory_across_threads(tmp_path) -> None:
    store = create_long_term_memory_store(tmp_path / "memory.db")
    try:
        write_memory(store.store, "preference", "用户偏好夜间车流素材")
        model = ScriptedStreamingChatModel(["好的，我会优先推荐夜间车流素材。"])
        service = build_agent_service(model, store=store.store)

        deltas = list(service.stream_reply("帮我找素材", "thread-new"))

        assert deltas == ["好的，我会优先推荐夜间车流素材。"]
        assert model.prompts == [
            "以下是此前记住的长期记忆，回答时可参考：\n- 用户偏好夜间车流素材\n\n帮我找素材"
        ]
    finally:
        store.close()


def test_graph_without_memory_leaves_prompt_unchanged() -> None:
    model = ScriptedStreamingChatModel(["回答"])
    service = build_agent_service(model)

    list(service.stream_reply("你好", "thread-no-memory"))

    assert model.prompts == ["你好"]


def test_memory_injected_prompt_keeps_current_intent_within_model_budget(monkeypatch) -> None:
    monkeypatch.setattr(
        "web.backend.services.agent.service.recall_memories",
        lambda _store: ["旧记忆" * 20_000],
    )
    model = ScriptedStreamingChatModel(["回答"])
    service = build_agent_service(model, store=object())

    list(service.stream_reply("必须保留的当前意图", "thread-large-memory"))

    assert len(model.prompts[0]) <= MAX_MODEL_CONTEXT_CHARS
    assert "必须保留的当前意图" in model.prompts[0]
    assert "较早提示内容已因模型上下文预算被截断" in model.prompts[0]
