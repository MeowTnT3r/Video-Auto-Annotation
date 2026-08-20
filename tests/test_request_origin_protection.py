"""HTTP-boundary coverage for local Web request-origin protection."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import run_web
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


def test_web_launcher_respects_explicit_lan_host(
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

    run_web.main()

    assert launched["host"] == "0.0.0.0"
    assert "局域网" in capsys.readouterr().out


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
