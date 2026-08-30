"""Broadcast semantics coverage for the WebSocket connection manager."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from web.backend.services import ws_manager as ws_manager_module
from web.backend.services.ws_manager import ConnectionManager


class FakeWebSocket:
    """Minimal WebSocket stand-in with controllable send behaviour."""

    def __init__(self, *, stall_send: bool = False, fail_send: bool = False) -> None:
        self.stall_send = stall_send
        self.fail_send = fail_send
        self.accepted = False
        self.closed = False
        self.send_attempts = 0
        self.received: list[str] = []

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int = 1000) -> None:
        self.closed = True

    async def send_text(self, message: str) -> None:
        self.send_attempts += 1
        if self.fail_send:
            raise RuntimeError("connection is gone")
        if self.stall_send:
            await asyncio.Event().wait()  # 从不置位：模拟 TCP 背压/半开连接
        self.received.append(message)


def test_broadcast_drops_stalled_client_and_delivers_to_healthy_clients() -> None:
    payload = json.dumps({"status": "processing", "progress": 10}, default=str)

    async def exercise() -> None:
        manager = ConnectionManager(send_timeout=0.05)
        stalled = FakeWebSocket(stall_send=True)
        healthy = FakeWebSocket()
        await manager.connect(stalled, 1)
        await manager.connect(healthy, 1)

        started = time.perf_counter()
        # 外层 2 秒兜底：若实现回退为无限等待，用例快速失败而非挂死整个套件
        await asyncio.wait_for(
            manager.broadcast_to_task(1, {"status": "processing", "progress": 10}),
            timeout=2.0,
        )
        elapsed = time.perf_counter() - started

        assert elapsed < 4.0
        assert healthy.received == [payload]
        assert stalled.received == []
        assert manager.get_connection_count(1) == 1

        # 慢客户端已从连接表移除：后续广播不再调用其 send_text，健康客户端照常收到
        await manager.broadcast_to_task(1, {"status": "processing", "progress": 20})
        assert stalled.send_attempts == 1
        assert healthy.received == [
            payload,
            json.dumps({"status": "processing", "progress": 20}, default=str),
        ]
        assert manager.get_total_connections() == 1

    asyncio.run(exercise())


def test_broadcast_delivers_message_to_every_connected_client() -> None:
    payload = json.dumps({"status": "done"}, default=str)

    async def exercise() -> None:
        manager = ConnectionManager()
        first = FakeWebSocket()
        second = FakeWebSocket()
        await manager.connect(first, 3)
        await manager.connect(second, 3)

        await manager.broadcast_to_task(3, {"status": "done"})

        assert first.received == [payload]
        assert second.received == [payload]
        assert manager.get_connection_count(3) == 2

    asyncio.run(exercise())


def test_broadcast_removes_client_whose_send_fails_and_keeps_others() -> None:
    payload = json.dumps({"status": "processing"}, default=str)

    async def exercise() -> None:
        manager = ConnectionManager()
        broken = FakeWebSocket(fail_send=True)
        healthy = FakeWebSocket()
        await manager.connect(broken, 4)
        await manager.connect(healthy, 4)

        await manager.broadcast_to_task(4, {"status": "processing"})

        assert healthy.received == [payload]
        assert broken.send_attempts == 1
        assert manager.get_connection_count(4) == 1

        await manager.broadcast_to_task(4, {"status": "done"})
        assert healthy.received == [
            payload,
            json.dumps({"status": "done"}, default=str),
        ]

    asyncio.run(exercise())


@pytest.mark.parametrize("raw", ["abc", "", " ", "-1", "0", "inf", "nan"])
def test_send_timeout_env_falls_back_to_default_on_invalid_value(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("VA_WS_SEND_TIMEOUT_SECONDS", raw)

    assert ws_manager_module._positive_float("VA_WS_SEND_TIMEOUT_SECONDS", 5.0) == 5.0


def test_send_timeout_env_unset_uses_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VA_WS_SEND_TIMEOUT_SECONDS", raising=False)

    assert ws_manager_module._positive_float("VA_WS_SEND_TIMEOUT_SECONDS", 5.0) == 5.0


def test_send_timeout_env_override_is_applied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VA_WS_SEND_TIMEOUT_SECONDS", "2.5")

    assert ws_manager_module._positive_float("VA_WS_SEND_TIMEOUT_SECONDS", 5.0) == 2.5
