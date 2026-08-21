"""HTTP-boundary coverage for local Web request-origin protection."""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import run_web
from web.backend.services import ws_manager as ws_manager_module
from web.backend.services.ws_manager import ConnectionManager
from web.backend.models import Setting, Tag, Task
from web.backend.routes.knowledge import get_reingest_service


TRUSTED_BROWSER_HEADERS = {
    "Host": "localhost:8000",
    "Origin": "http://localhost:3000",
}


def test_web_launcher_defaults_to_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched: dict[str, object] = {}

    monkeypatch.delenv("VA_HOST", raising=False)
    monkeypatch.setattr(run_web, "check_dependencies", lambda: True)
    monkeypatch.setattr(run_web, "check_frontend_dist", lambda: True)
    monkeypatch.setattr(
        run_web,
        "start_server",
        lambda **options: launched.update(options),
    )

    run_web.main()

    assert launched["host"] == "127.0.0.1"


@pytest.mark.parametrize("host", ["127.0.0.2", "LOCALHOST"])
def test_web_launcher_accepts_every_loopback_binding_without_risk_override(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    launched: dict[str, object] = {}
    monkeypatch.setenv("VA_HOST", host)
    monkeypatch.delenv("VA_ALLOW_INSECURE_LAN", raising=False)
    monkeypatch.setattr(run_web, "check_dependencies", lambda: True)
    monkeypatch.setattr(run_web, "check_frontend_dist", lambda: True)
    monkeypatch.setattr(run_web, "start_server", lambda **options: launched.update(options))

    run_web.main()

    assert launched["host"] == host


def test_web_launcher_rejects_lan_host_without_explicit_risk_acceptance(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    launched: dict[str, object] = {}

    monkeypatch.setenv("VA_HOST", "0.0.0.0")
    monkeypatch.setattr(run_web, "check_dependencies", lambda: True)
    monkeypatch.setattr(run_web, "check_frontend_dist", lambda: True)
    monkeypatch.setattr(
        run_web,
        "start_server",
        lambda **options: launched.update(options),
    )

    with pytest.raises(SystemExit) as raised:
        run_web.main()

    assert raised.value.code == 2
    assert launched == {}
    assert "VA_ALLOW_INSECURE_LAN=1" in capsys.readouterr().out


def test_web_launcher_allows_lan_host_with_explicit_risk_acceptance(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    launched: dict[str, object] = {}
    monkeypatch.setenv("VA_HOST", "0.0.0.0")
    monkeypatch.setenv("VA_ALLOW_INSECURE_LAN", "1")
    monkeypatch.setattr(run_web, "check_dependencies", lambda: True)
    monkeypatch.setattr(run_web, "check_frontend_dist", lambda: True)
    monkeypatch.setattr(run_web, "start_server", lambda **options: launched.update(options))

    run_web.main()

    assert launched["host"] == "0.0.0.0"
    assert "没有应用认证" in capsys.readouterr().out


def _create_websocket_task(session_factory) -> int:
    with session_factory() as db:
        task = Task(name="实时进度", status="processing")
        db.add(task)
        db.commit()
        db.refresh(task)
        return task.id


def test_trusted_websocket_receives_progress_from_background_thread(route_client) -> None:
    client, session_factory = route_client
    task_id = _create_websocket_task(session_factory)

    with client.websocket_connect(
        f"/api/ws/progress/{task_id}", headers=TRUSTED_BROWSER_HEADERS
    ) as websocket:
        sender = threading.Thread(
            target=client.app.state.progress_broadcaster,
            args=(task_id, {"status": "processing", "progress": 25}),
        )
        sender.start()
        sender.join(timeout=5)
        assert websocket.receive_json() == {"status": "processing", "progress": 25}


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "localhost:8000", "Origin": "https://evil.example"},
        {"Host": "192.168.1.50:8000"},
    ],
)
def test_untrusted_websocket_is_rejected_before_accept(route_client, headers) -> None:
    client, session_factory = route_client
    task_id = _create_websocket_task(session_factory)

    with pytest.raises(WebSocketDisconnect) as raised:
        with client.websocket_connect(f"/api/ws/progress/{task_id}", headers=headers):
            pass

    assert raised.value.code == 1008


def test_local_websocket_without_origin_remains_supported(route_client) -> None:
    client, session_factory = route_client
    task_id = _create_websocket_task(session_factory)

    with client.websocket_connect(f"/api/ws/progress/{task_id}") as websocket:
        websocket.send_text("ping")
        assert websocket.receive_text() == "pong"


def test_websocket_rejects_unknown_task(route_client) -> None:
    client, _session_factory = route_client

    with pytest.raises(WebSocketDisconnect) as raised:
        with client.websocket_connect(
            "/api/ws/progress/999999", headers=TRUSTED_BROWSER_HEADERS
        ):
            pass

    assert raised.value.code == 1008


def test_websocket_capacity_is_released_after_disconnect(route_client, monkeypatch) -> None:
    client, session_factory = route_client
    first_task_id = _create_websocket_task(session_factory)
    second_task_id = _create_websocket_task(session_factory)
    manager = client.app.state.ws_manager
    monkeypatch.setattr(manager, "max_total_connections", 1)
    monkeypatch.setattr(manager, "max_connections_per_task", 1)

    with client.websocket_connect(
        f"/api/ws/progress/{first_task_id}", headers=TRUSTED_BROWSER_HEADERS
    ):
        with pytest.raises(WebSocketDisconnect) as raised:
            with client.websocket_connect(
                f"/api/ws/progress/{second_task_id}", headers=TRUSTED_BROWSER_HEADERS
            ):
                pass
        assert raised.value.code == 1013

    with client.websocket_connect(
        f"/api/ws/progress/{second_task_id}", headers=TRUSTED_BROWSER_HEADERS
    ) as websocket:
        websocket.send_text("ping")
        assert websocket.receive_text() == "pong"


def test_websocket_enforces_per_task_capacity(route_client, monkeypatch) -> None:
    client, session_factory = route_client
    task_id = _create_websocket_task(session_factory)
    manager = client.app.state.ws_manager
    monkeypatch.setattr(manager, "max_total_connections", 2)
    monkeypatch.setattr(manager, "max_connections_per_task", 1)

    with client.websocket_connect(
        f"/api/ws/progress/{task_id}", headers=TRUSTED_BROWSER_HEADERS
    ):
        with pytest.raises(WebSocketDisconnect) as raised:
            with client.websocket_connect(
                f"/api/ws/progress/{task_id}", headers=TRUSTED_BROWSER_HEADERS
            ):
                pass

    assert raised.value.code == 1013


def test_websocket_shutdown_reclaims_broadcast_racing_with_registration(monkeypatch) -> None:
    manager = ConnectionManager()
    submit_entered = threading.Event()
    allow_submit = threading.Event()
    submitted: Future[None] = Future()

    def delayed_submit(coroutine, _loop):
        coroutine.close()
        submit_entered.set()
        assert allow_submit.wait(timeout=5)
        return submitted

    monkeypatch.setattr(ws_manager_module.asyncio, "run_coroutine_threadsafe", delayed_submit)

    async def exercise_race() -> None:
        manager.startup(asyncio.get_running_loop())
        broadcaster = threading.Thread(
            target=manager.broadcast_sync,
            args=(7, {"status": "processing"}),
        )
        broadcaster.start()
        assert await asyncio.to_thread(submit_entered.wait, 5)

        def release_submit() -> None:
            time.sleep(0.1)
            allow_submit.set()

        releaser = threading.Thread(target=release_submit)
        releaser.start()
        await manager.shutdown()
        broadcaster.join(timeout=5)
        releaser.join(timeout=5)
        assert broadcaster.is_alive() is False

    asyncio.run(exercise_race())

    assert submitted.cancelled() is True


def test_trusted_browser_origin_can_change_tasks_settings_tags_reingest_and_cancel(
    route_client,
) -> None:
    client, _session_factory = route_client

    class EmptyReingestService:
        def reingest_all(self, _db):
            return SimpleNamespace(total=0, indexed=0, skipped=0, failed=0, failures=())

    client.app.dependency_overrides[get_reingest_service] = EmptyReingestService

    created_task = client.post(
        "/api/tasks",
        json={"name": "受信来源任务"},
        headers=TRUSTED_BROWSER_HEADERS,
    )
    updated_setting = client.put(
        "/api/settings/max_workers",
        json={"value": "3"},
        headers=TRUSTED_BROWSER_HEADERS,
    )
    created_tag = client.post(
        "/api/tags",
        json={"name": "受信标签", "value": "trusted-origin-tag"},
        headers=TRUSTED_BROWSER_HEADERS,
    )
    reingested = client.post(
        "/api/knowledge/reingest",
        headers=TRUSTED_BROWSER_HEADERS,
    )
    cancelled = client.post(
        "/api/chat/cancel",
        json={"thread_id": "inactive-thread"},
        headers=TRUSTED_BROWSER_HEADERS,
    )

    assert created_task.status_code == 201
    assert updated_setting.status_code == 200
    assert created_tag.status_code == 201
    assert reingested.status_code == 200
    assert cancelled.status_code == 200
    assert cancelled.json()["cancelled"] is False


@pytest.mark.parametrize(
    ("method", "path", "request_kwargs"),
    [
        ("post", "/api/tasks", {"json": {"name": "不得创建"}}),
        ("put", "/api/settings/max_workers", {"json": {"value": "99"}}),
        (
            "post",
            "/api/tags",
            {"json": {"name": "不得创建", "value": "evil-origin-tag"}},
        ),
        ("post", "/api/knowledge/reingest", {}),
        (
            "post",
            "/api/chat/cancel",
            {"json": {"thread_id": "inactive-thread"}},
        ),
    ],
)
def test_untrusted_browser_origin_is_rejected_before_state_changes(
    route_client,
    method: str,
    path: str,
    request_kwargs: dict[str, object],
) -> None:
    client, session_factory = route_client

    response = getattr(client, method)(
        path,
        headers={"Host": "localhost:8000", "Origin": "https://evil.example"},
        **request_kwargs,
    )

    assert response.status_code == 403
    db = session_factory()
    try:
        assert db.query(Task).count() == 0
        assert db.query(Tag).filter(Tag.value == "evil-origin-tag").count() == 0
        assert db.query(Setting).filter(Setting.key == "max_workers").one().value == "5"
    finally:
        db.close()


@pytest.mark.parametrize(
    ("origin", "host"),
    [
        ("http://localhost:3000", "192.168.1.50:8000"),
        ("http://127.0.0.1:3000", "video-box.local:8000"),
    ],
)
def test_forged_loopback_origin_cannot_authorize_a_different_host(
    route_client,
    origin: str,
    host: str,
) -> None:
    client, _session_factory = route_client

    response = client.post(
        "/api/tasks",
        json={"name": "伪造 localhost 来源"},
        headers={"Host": host, "Origin": origin},
    )

    assert response.status_code == 403


def test_local_non_browser_client_without_origin_remains_supported(isolated_app) -> None:
    isolated, _session_factory = isolated_app

    with TestClient(isolated, base_url="http://127.0.0.1:8000") as client:
        response = client.post("/api/tasks", json={"name": "本地脚本任务"})

    assert response.status_code == 201


def test_non_browser_request_with_non_loopback_host_is_rejected(route_client) -> None:
    client, _session_factory = route_client

    response = client.post(
        "/api/tasks",
        json={"name": "远程无 Origin 请求"},
        headers={"Host": "192.168.1.50:8000"},
    )

    assert response.status_code == 403
