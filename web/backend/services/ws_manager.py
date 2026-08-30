"""Bounded WebSocket connections and thread-safe progress delivery.

广播丢弃策略（每连接发送超时）：``broadcast_to_task`` 对每个连接的
``send_text`` 施加 ``send_timeout`` 秒上限（默认 5.0 秒，经构造参数注入；
模块单例读取环境变量 ``VA_WS_SEND_TIMEOUT_SECONDS``，非法或 <=0 时回退默认值）。
发送超时或抛异常的客户端按死连接处理：记录日志并从连接表移除，本次及后续
广播不再向其投递；同任务其余客户端照常收到消息。因此单次广播总在有限时间
内返回，单个慢客户端（TCP 背压、半开连接）不会再无限拖延整次广播。
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future as ThreadFuture
import json
import logging
import math
import os
import threading
from typing import Dict, Set

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class ConnectionCapacityError(RuntimeError):
    """The configured WebSocket capacity has been reached."""


def _positive_limit(name: str, default: int) -> int:
    raw = os.environ.get(name, str(default))
    try:
        value = int(raw)
    except ValueError:
        logger.warning("Invalid %s=%r; using %d", name, raw, default)
        return default
    return value if value > 0 else default


def _positive_float(name: str, default: float) -> float:
    raw = os.environ.get(name, str(default))
    try:
        value = float(raw)
    except ValueError:
        logger.warning("Invalid %s=%r; using %s", name, raw, default)
        return default
    if not math.isfinite(value) or value <= 0:
        logger.warning("Invalid %s=%r; using %s", name, raw, default)
        return default
    return value


class ConnectionManager:
    def __init__(
        self,
        *,
        max_total: int = 32,
        max_per_task: int = 4,
        send_timeout: float = 5.0,
    ) -> None:
        self._connections: Dict[int, Set[WebSocket]] = {}
        self._lock = asyncio.Lock()
        self._service_loop: asyncio.AbstractEventLoop | None = None
        self._pending_broadcasts: Set[ThreadFuture[None]] = set()
        self._loop_tasks: Set[asyncio.Task[None]] = set()
        self._pending_lock = threading.Lock()
        self._closing = True
        self.max_total_connections = max_total
        self.max_connections_per_task = max_per_task
        self.send_timeout = send_timeout

    def startup(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._pending_lock:
            self._service_loop = loop
            self._closing = False

    async def shutdown(self) -> None:
        with self._pending_lock:
            self._closing = True
            pending = list(self._pending_broadcasts)
            loop_tasks = list(self._loop_tasks)
        for future in pending:
            future.cancel()
        if pending:
            await asyncio.gather(
                *(asyncio.wrap_future(future) for future in pending),
                return_exceptions=True,
            )
        for task in loop_tasks:
            task.cancel()
        if loop_tasks:
            await asyncio.gather(*loop_tasks, return_exceptions=True)
        async with self._lock:
            connections = [ws for group in self._connections.values() for ws in group]
            self._connections.clear()
        for websocket in connections:
            try:
                await websocket.close(code=1001)
            except Exception:
                logger.debug("WebSocket already closed during service shutdown")
        with self._pending_lock:
            self._service_loop = None

    async def connect(self, websocket: WebSocket, task_id: int) -> None:
        async with self._lock:
            per_task = len(self._connections.get(task_id, set()))
            total = sum(len(group) for group in self._connections.values())
            if total >= self.max_total_connections or per_task >= self.max_connections_per_task:
                raise ConnectionCapacityError("WebSocket connection capacity reached")
            await websocket.accept()
            self._connections.setdefault(task_id, set()).add(websocket)
        logger.info("WebSocket connected for task %s", task_id)

    async def disconnect(self, websocket: WebSocket, task_id: int) -> None:
        async with self._lock:
            group = self._connections.get(task_id)
            if group is not None:
                group.discard(websocket)
                if not group:
                    self._connections.pop(task_id, None)

    async def broadcast_to_task(self, task_id: int, data: dict) -> None:
        async with self._lock:
            connections = list(self._connections.get(task_id, set()))
        message = json.dumps(data, default=str)
        disconnected: list[WebSocket] = []
        for websocket in connections:
            try:
                await asyncio.wait_for(
                    websocket.send_text(message), timeout=self.send_timeout
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "Dropped stalled WebSocket client after %.1fs send timeout for task %s",
                    self.send_timeout,
                    task_id,
                )
                disconnected.append(websocket)
            except Exception:
                disconnected.append(websocket)
        for websocket in disconnected:
            await self.disconnect(websocket, task_id)

    def broadcast_sync(self, task_id: int, data: dict) -> bool:
        with self._pending_lock:
            loop = self._service_loop
            if self._closing or loop is None or loop.is_closed():
                logger.warning(
                    "Dropped progress for task %s because WebSocket service is stopped", task_id
                )
                return False
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            if running_loop is loop:
                task = loop.create_task(self.broadcast_to_task(task_id, data))
                self._loop_tasks.add(task)
                task.add_done_callback(self._discard_loop_task)
                return True

            future = asyncio.run_coroutine_threadsafe(
                self.broadcast_to_task(task_id, data), loop
            )
            self._pending_broadcasts.add(future)

        def completed(done: ThreadFuture[None]) -> None:
            with self._pending_lock:
                self._pending_broadcasts.discard(done)
            if done.cancelled():
                return
            try:
                done.result()
            except Exception:
                logger.exception("Failed to broadcast progress for task %s", task_id)

        future.add_done_callback(completed)
        return True

    def _discard_loop_task(self, task: asyncio.Task[None]) -> None:
        with self._pending_lock:
            self._loop_tasks.discard(task)

    def get_connection_count(self, task_id: int) -> int:
        return len(self._connections.get(task_id, set()))

    def get_total_connections(self) -> int:
        return sum(len(group) for group in self._connections.values())


ws_manager = ConnectionManager(
    max_total=_positive_limit("VA_WS_MAX_CONNECTIONS", 32),
    max_per_task=_positive_limit("VA_WS_MAX_CONNECTIONS_PER_TASK", 4),
    send_timeout=_positive_float("VA_WS_SEND_TIMEOUT_SECONDS", 5.0),
)
