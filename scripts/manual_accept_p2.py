"""Run P2 real-model acceptance with synthetic data in isolated SQLite files.

Only synthetic prompts leave the machine. The script never prints Provider
credentials and deletes its temporary business and Agent-state databases.
"""

from __future__ import annotations

import gc
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from uuid import uuid4

from dotenv import load_dotenv
from fastapi.testclient import TestClient

CHAT_SETTING_KEYS = ("chat_base_url", "chat_model", "chat_api_key")
SYNTHETIC_DESCRIPTION = "合成验收素材：蓝色测试车辆缓慢驶过虚构的星河路口"


def parse_sse(response) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    event_name: str | None = None
    for line in response.iter_lines():
        if line.startswith("event: "):
            event_name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            if event_name is None:
                raise AssertionError("SSE data arrived without an event name")
            events.append((event_name, json.loads(line.removeprefix("data: "))))
    return events


def require_successful_tool(events: list[tuple[str, dict[str, Any]]], name: str) -> dict[str, Any]:
    started = [payload for event, payload in events if event == "tool_call_start"]
    if not any(payload.get("name") == name for payload in started):
        event_names = [event for event, _payload in events]
        answer = combined_text(events).strip()[:500]
        raise AssertionError(
            f"missing tool_call_start({name}); events={event_names!r}; " f"answer={answer!r}"
        )
    results = [
        payload["result"]
        for event, payload in events
        if event == "tool_call_result" and payload.get("name") == name
    ]
    if not results or not results[-1].get("ok"):
        raise AssertionError(f"{name} did not return a successful tool result")
    return cast(dict[str, Any], results[-1])


def combined_text(events: list[tuple[str, dict[str, Any]]]) -> str:
    return "".join(
        str(payload.get("delta", "")) for event, payload in events if event == "text_delta"
    )


def require_final_answer(events: list[tuple[str, dict[str, Any]]], thread_id: str) -> str:
    """Validate the successful SSE terminal contract and return final text."""
    finals = [
        (index, payload) for index, (event, payload) in enumerate(events) if event == "final_answer"
    ]
    if len(finals) != 1:
        raise AssertionError(f"expected exactly one final_answer, got {len(finals)}")
    final_index, final = finals[0]
    if final_index != len(events) - 2 or events[-1][0] != "done":
        raise AssertionError("final_answer must be immediately before done")
    if final.get("thread_id") != thread_id or not final.get("run_id"):
        raise AssertionError("final_answer is missing its thread/run identity")
    done = events[-1][1]
    if done.get("thread_id") != thread_id or done.get("sequence") != final.get("sequence", 0) + 1:
        raise AssertionError("done does not follow final_answer identity ordering")
    final_text = str(final.get("text", ""))
    if final_text != combined_text(events):
        raise AssertionError("final_answer does not equal the streamed text deltas")
    return final_text


def configure_chat_provider(client: TestClient) -> None:
    config = {
        "chat_base_url": os.environ.get("MIMO_BASE_URL", ""),
        "chat_model": os.environ.get("MIMO_MODEL", ""),
        "chat_api_key": os.environ.get("MIMO_API_KEY", ""),
    }
    if not all(config.values()):
        raise RuntimeError(".env 中缺少 MiMo 对话 Provider 配置")
    for key, value in config.items():
        response = client.put(f"/api/settings/{key}", json={"value": value})
        if response.status_code != 200:
            raise AssertionError(f"failed to configure {key}: HTTP {response.status_code}")
    displayed = client.get("/api/settings/chat_api_key")
    if displayed.status_code != 200 or "***" not in (displayed.json().get("value") or ""):
        raise AssertionError("chat API key was not returned as a mask")
    if config["chat_api_key"] in displayed.text:
        raise AssertionError("chat API key leaked through the settings response")


def seed_synthetic_search_record(session_factory, db_path: Path) -> int:
    from web.backend.models import Task, VideoAnnotationRecord
    from web.backend.services.knowledge.fts_store import FtsRecord, SqliteFTSStore
    from web.backend.services.knowledge.vector_store import GRANULARITY_VIDEO

    db = session_factory()
    try:
        task = Task(
            name="P2 合成检索验收",
            status="completed",
            total_videos=1,
            processed_videos=1,
            successful_videos=1,
        )
        db.add(task)
        db.commit()
        db.refresh(task)
        record = VideoAnnotationRecord(
            task_id=task.id,
            file_path="synthetic-acceptance.mp4",
            file_name="synthetic-acceptance.mp4",
            status="completed",
            description=SYNTHETIC_DESCRIPTION,
            tags=["vehicle_movement"],
            indexed=True,
        )
        db.add(record)
        db.commit()
        db.refresh(record)
        annotation_id = record.id
    finally:
        db.close()

    SqliteFTSStore(db_path).add(
        [
            FtsRecord(
                annotation_id=annotation_id,
                granularity=GRANULARITY_VIDEO,
                segment_index=None,
                text=SYNTHETIC_DESCRIPTION,
            )
        ]
    )
    return annotation_id


def build_offline_knowledge_service(db_path: Path):
    """Use the production hybrid-search service with vector recall disabled.

    The acceptance record is deliberately seeded into FTS. Injecting an
    embedder that fails locally verifies the documented FTS degradation path
    without allowing sentence-transformers to contact Hugging Face.
    """
    from web.backend.services.knowledge import (
        BaseEmbedder,
        EmbedderError,
        KnowledgeService,
        SqliteFTSStore,
        SqliteVecVectorStore,
    )

    class OfflineAcceptanceEmbedder(BaseEmbedder):
        @property
        def model_name(self) -> str:
            return "p2-acceptance-offline"

        def embed(self, texts: list[str]) -> list[list[float]]:
            raise EmbedderError("P2 验收显式禁用外部嵌入模型访问")

        def dimension(self) -> int:
            raise EmbedderError("P2 验收显式禁用外部嵌入模型访问")

    return KnowledgeService(
        OfflineAcceptanceEmbedder(),
        SqliteVecVectorStore(db_path, dimension=None),
        SqliteFTSStore(db_path),
    )


def cleanup(client: TestClient, task_id: int | None) -> None:
    failures: list[str] = []
    if task_id is not None:
        response = client.delete(f"/api/tasks/{task_id}")
        if response.status_code not in (200, 404):
            print(f"cleanup_task=FAIL http={response.status_code}")
            failures.append(f"cleanup_task HTTP {response.status_code}")
        else:
            print("cleanup_task=PASS")
    for key in CHAT_SETTING_KEYS:
        response = client.delete(f"/api/settings/{key}")
        if response.status_code not in (200, 404):
            print(f"cleanup_setting_{key}=FAIL http={response.status_code}")
            failures.append(f"cleanup_setting_{key} HTTP {response.status_code}")
    if failures:
        raise AssertionError("acceptance cleanup failed: " + "; ".join(failures))
    print("cleanup_chat_settings=PASS")


def run_acceptance(runtime_dir: Path) -> None:
    db_path = runtime_dir / "business.db"
    os.environ["VA_DB_PATH"] = str(db_path)
    os.environ["VA_AGENT_STATE_PATH"] = str(runtime_dir / "agent_state.db")
    os.environ["VA_SECRET_KEY_FILE"] = str(runtime_dir / ".secret_key")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"

    # These imports must happen after the isolated paths are configured.
    from sqlalchemy.orm import close_all_sessions

    from web.backend.app import app
    from web.backend.database import SessionLocal, engine
    from web.backend.services.agent import retrieval_tools as retrieval_module

    offline_knowledge = build_offline_knowledge_service(db_path)
    original_builder = retrieval_module.build_knowledge_service
    setattr(
        retrieval_module,
        "build_knowledge_service",
        lambda _db: offline_knowledge,
    )

    task_name = f"P2合成验收任务-{uuid4().hex[:8]}"
    task_thread = f"p2-accept-task-{uuid4()}"
    search_thread = f"p2-accept-search-{uuid4()}"
    memory_thread = f"p2-accept-memory-{uuid4()}"
    memory_token = f"验收口令-{uuid4().hex[:10]}"
    task_id: int | None = None
    configured = False

    print("P2_ACCEPTANCE_START synthetic_data=True")
    try:
        with TestClient(app) as client:
            configure_chat_provider(client)
            configured = True
            print("chat_configuration=PASS masked=True")
            annotation_id = seed_synthetic_search_record(SessionLocal, db_path)
            print(f"knowledge_fixture=PASS annotation_id={annotation_id} synthetic=True")

            task_response = client.post(
                "/api/chat",
                json={
                    "thread_id": task_thread,
                    "message": (
                        f"请调用任务工具创建一个名为“{task_name}”的空任务，"
                        "不要启动它，完成后告诉我任务编号。"
                    ),
                },
            )
            task_events = parse_sse(task_response)
            task_result = require_successful_tool(task_events, "create_task")
            task_id = int(task_result["data"]["task_id"])
            persisted = client.get(f"/api/tasks/{task_id}")
            if persisted.status_code != 200 or persisted.json().get("status") != "pending":
                raise AssertionError("Agent-created task was not persisted as pending")
            if not require_final_answer(task_events, task_thread).strip():
                raise AssertionError("task operation did not finish with an answer and done event")
            print(f"task_operation=PASS task_id={task_id} thread_id={task_thread}")

            search_response = client.post(
                "/api/chat",
                json={
                    "thread_id": search_thread,
                    "message": (
                        "请调用 search_videos 查询知识库并自然语言回答，必须附来源引用。"
                        "search_videos 的 query 参数必须原样使用以下查询内容："
                        f"{SYNTHETIC_DESCRIPTION}"
                    ),
                },
            )
            search_events = parse_sse(search_response)
            search_result = require_successful_tool(search_events, "search_videos")
            matches = search_result["data"].get("results", [])
            if not any(item.get("annotation_id") == annotation_id for item in matches):
                raise AssertionError("knowledge answer did not retrieve the synthetic record")
            search_text = require_final_answer(search_events, search_thread)
            if f"#{annotation_id}" not in search_text or "来源引用" not in search_text:
                raise AssertionError("knowledge answer did not include the required citation")
            print(
                f"retrieval_answer=PASS annotation_id={annotation_id} " f"thread_id={search_thread}"
            )

            first_memory = client.post(
                "/api/chat",
                json={
                    "thread_id": memory_thread,
                    "message": (
                        "这是一条闲聊消息，不要调用任何工具。"
                        f"请记住本次验收口令：{memory_token}。只需确认已记住。"
                    ),
                },
            )
            first_events = parse_sse(first_memory)
            require_final_answer(first_events, memory_thread)

        with TestClient(app) as resumed_client:
            resumed = resumed_client.post(
                "/api/chat",
                json={
                    "thread_id": memory_thread,
                    "message": "仍然是闲聊，不要调用工具。刚才的验收口令是什么？只回答口令。",
                },
            )
            resumed_events = parse_sse(resumed)
            if memory_token not in require_final_answer(resumed_events, memory_thread):
                raise AssertionError(
                    "same-thread conversation did not restore the acceptance token"
                )
            print(f"checkpoint_resume=PASS thread_id={memory_thread}")
            cleanup(resumed_client, task_id)
            configured = False
            task_id = None
    finally:
        try:
            if configured or task_id is not None:
                with TestClient(app) as cleanup_client:
                    cleanup(cleanup_client, task_id)
        finally:
            # SQLAlchemy retains pooled SQLite handles after request sessions close.
            # Releasing the pool is required before TemporaryDirectory can remove
            # the isolated database on Windows.
            setattr(retrieval_module, "build_knowledge_service", original_builder)
            close_all_sessions()
            engine.dispose()
            gc.collect()
    print("P2_ACCEPTANCE_COMPLETE")


def main() -> None:
    project_root = Path(__file__).resolve().parents[1]
    load_dotenv(project_root / ".env")
    scratch_dir = project_root / ".scratch" / "p2-agent"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="manual-accept-", dir=scratch_dir) as runtime:
        run_acceptance(Path(runtime))


if __name__ == "__main__":
    main()
