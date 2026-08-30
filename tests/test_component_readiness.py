"""Public startup and health contracts for core and optional components."""

from __future__ import annotations

import asyncio
import importlib
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import web.backend.database as database_module
from web.backend.routes.knowledge import get_knowledge_service
from web.backend.services import task_manager as task_manager_module

app_module = importlib.import_module("web.backend.app")
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_schema_migration_failure_is_not_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """A broken core schema must prevent the application from claiming readiness."""

    def fail_inspection(_engine):
        raise RuntimeError("schema unavailable")

    monkeypatch.setattr(database_module, "inspect", fail_inspection)

    with pytest.raises(RuntimeError, match="schema unavailable"):
        database_module._ensure_schema(database_module.engine)


def test_core_default_initialization_failure_aborts_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Partially initialized core data must not leave a traffic-serving process."""

    monkeypatch.setattr(app_module, "init_db", lambda: None)
    monkeypatch.setattr(app_module, "reconcile_staged_deletions", lambda *_args: None)

    def fail_defaults() -> None:
        raise RuntimeError("provider settings unavailable")

    monkeypatch.setattr(app_module, "_init_default_data", fail_defaults)

    async def start_application() -> None:
        async with app_module.lifespan(app_module.app):
            pass

    with pytest.raises(RuntimeError, match="provider settings unavailable"):
        asyncio.run(start_application())


def test_replay_store_failure_degrades_chat_without_stopping_core_routes(
    isolated_app,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    """An optional replay failure must stay behind the Chat capability boundary."""
    isolated, _factory = isolated_app

    class BrokenReplayStore:
        def __init__(self, _path) -> None:
            raise OSError("D:/private/agent_state.db is not writable")

    monkeypatch.setattr(app_module, "ChatRunReplayStore", BrokenReplayStore)
    monkeypatch.setattr(task_manager_module, "UPLOAD_DIR", str(tmp_path / "uploads"))

    class EmptyKnowledgeService:
        def search_with_diagnostics(self, *_args, **_kwargs):
            return SimpleNamespace(results=[], degraded=False)

    isolated.dependency_overrides[get_knowledge_service] = EmptyKnowledgeService

    with TestClient(isolated) as client:
        live = client.get("/api/health/live")
        ready = client.get("/api/health/ready")
        chat = client.post("/api/chat", json={"message": "hello"})

        assert client.get("/api/tasks").status_code == 200
        created_task = client.post("/api/tasks", json={"name": "degraded task"})
        assert created_task.status_code == 201
        assert (
            client.post(
                "/api/tasks/upload",
                data={"name": "degraded upload"},
                files=[("files", ("clip.mp4", b"video", "video/mp4"))],
            ).status_code
            == 201
        )
        annotations = client.get(f"/api/annotations/task/{created_task.json()['id']}")
        assert annotations.status_code == 200
        assert annotations.json() == []
        search = client.get("/api/search", params={"q": "车辆"})
        assert search.status_code == 200
        assert search.json()["results"] == []

    assert live.status_code == 200
    assert live.json() == {"status": "alive"}
    assert ready.status_code == 200
    assert ready.json()["status"] == "degraded"
    assert ready.json()["components"] == {
        "core_database": {"status": "ready", "required": True},
        "provider_configuration": {"status": "ready", "required": True},
        "agent": {"status": "ready", "required": False},
        "replay": {
            "status": "unavailable",
            "required": False,
            "reason": {
                "code": "agent_state_unavailable",
                "message": ("Chat 状态存储暂不可用；请检查 Agent 依赖与状态存储配置。"),
            },
        },
    }
    assert chat.status_code == 503
    assert chat.json() == {
        "detail": {
            "code": "agent_state_unavailable",
            "message": "Chat 状态存储暂不可用；请检查 Agent 依赖与状态存储配置。",
        }
    }
    assert "private" not in ready.text
    assert "private" not in chat.text


def test_missing_agent_dependencies_still_allow_core_web_startup(tmp_path) -> None:
    """A core-only install can import and serve the Web application."""
    script = r"""
import importlib.abc
import sys

class BlockAgentDependencies(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        optional_roots = {
            "langchain_core",
            "sentence_transformers",
            "sqlite_vec",
            "torch",
            "transformers",
        }
        if fullname.partition(".")[0] in optional_roots:
            raise ModuleNotFoundError(
                f"No module named '{fullname}'", name=fullname
            )
        return None

sys.meta_path.insert(0, BlockAgentDependencies())

from fastapi.testclient import TestClient
from web.backend.app import app

with TestClient(app) as client:
    assert client.get("/api/tasks").status_code == 200
    assert client.get("/api/health/ready").json()["status"] == "degraded"
    response = client.post("/api/chat", json={"message": "hello"})
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "agent_dependencies_unavailable"
"""
    env = os.environ.copy()
    source_path = str(PROJECT_ROOT)
    if existing_pythonpath := env.get("PYTHONPATH"):
        source_path = os.pathsep.join((source_path, existing_pythonpath))
    env.update(
        {
            "PYTHONPATH": source_path,
            "VA_DB_PATH": str(tmp_path / "core.db"),
            "VA_AGENT_STATE_PATH": str(tmp_path / "agent.db"),
            "VA_SECRET_KEY_FILE": str(tmp_path / ".secret_key"),
            "MIMO_API_KEY": "fixture-key",
        }
    )

    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def test_unusable_agent_state_path_degrades_real_checkpoint_store_and_replay(
    isolated_app,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    isolated, _factory = isolated_app
    blocked_parent = tmp_path / "agent-state-parent-is-a-file"
    blocked_parent.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("VA_AGENT_STATE_PATH", str(blocked_parent / "agent.db"))

    with TestClient(isolated) as client:
        ready = client.get("/api/health/ready")
        tasks = client.get("/api/tasks")
        chat = client.post("/api/chat", json={"message": "hello"})

    assert ready.status_code == 200
    assert ready.json()["status"] == "degraded"
    assert ready.json()["components"]["agent"]["status"] == "unavailable"
    assert ready.json()["components"]["replay"]["status"] == "unavailable"
    assert tasks.status_code == 200
    assert chat.status_code == 503
    assert str(blocked_parent) not in ready.text
    assert str(blocked_parent) not in chat.text


def test_invalid_provider_configuration_rejects_readiness_but_not_liveness(
    isolated_app,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated, _factory = isolated_app
    monkeypatch.delenv("MIMO_API_KEY", raising=False)

    with TestClient(isolated) as client:
        live = client.get("/api/health/live")
        ready = client.get("/api/health/ready")

    assert live.status_code == 200
    assert live.json() == {"status": "alive"}
    assert ready.status_code == 503
    assert ready.json()["status"] == "not_ready"
    assert ready.json()["components"]["core_database"] == {
        "status": "ready",
        "required": True,
    }
    assert ready.json()["components"]["provider_configuration"] == {
        "status": "unavailable",
        "required": True,
        "reason": {
            "code": "provider_configuration_unavailable",
            "message": "Provider 配置暂不可用；请在设置页检查当前 Provider 与降级链。",
        },
    }


def test_readiness_request_does_not_mutate_shared_component_statuses(
    isolated_app,
) -> None:
    """The readiness endpoint overrides only its local copy; lifespan owns shared state."""
    isolated, _factory = isolated_app
    sentinel = {"status": "initializing", "required": True}

    with TestClient(isolated) as client:
        isolated.state.component_statuses["provider_configuration"] = sentinel
        ready = client.get("/api/health/ready")

    assert ready.status_code == 200
    assert ready.json()["components"]["provider_configuration"] == {
        "status": "ready",
        "required": True,
    }
    assert isolated.state.component_statuses["provider_configuration"] is sentinel


def test_optional_component_recovers_on_the_next_startup(
    isolated_app,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fixing optional storage restores full readiness without core repair work."""
    isolated, _factory = isolated_app
    real_replay_store = app_module.ChatRunReplayStore
    attempts = 0

    def flaky_replay_store(path):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("temporary replay failure")
        return real_replay_store(path)

    monkeypatch.setattr(app_module, "ChatRunReplayStore", flaky_replay_store)

    with TestClient(isolated) as client:
        first = client.get("/api/health/ready")
    with TestClient(isolated) as client:
        recovered = client.get("/api/health/ready")

    assert first.json()["status"] == "degraded"
    assert recovered.status_code == 200
    assert recovered.json()["status"] == "ready"
    assert all(
        component["status"] == "ready" for component in recovered.json()["components"].values()
    )


def test_normal_startup_reports_every_component_ready(route_client) -> None:
    client, _factory = route_client

    response = client.get("/api/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "components": {
            "core_database": {"status": "ready", "required": True},
            "provider_configuration": {"status": "ready", "required": True},
            "agent": {"status": "ready", "required": False},
            "replay": {"status": "ready", "required": False},
        },
    }
