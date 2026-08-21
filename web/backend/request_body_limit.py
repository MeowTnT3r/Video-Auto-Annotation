"""ASGI request-body limit applied before FastAPI parses settings JSON."""

from collections.abc import Awaitable, Callable
from typing import Any

MAX_SETTINGS_REQUEST_BYTES = 512 * 1024


class SettingsRequestBodyLimitMiddleware:
    """Buffer bounded settings writes and reject oversized bodies before parsing."""

    def __init__(self, app: Any, max_body_bytes: int = MAX_SETTINGS_REQUEST_BYTES) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if (
            scope.get("type") != "http"
            or scope.get("method") not in {"POST", "PUT", "PATCH"}
            or not str(scope.get("path", "")).startswith("/api/settings")
        ):
            await self.app(scope, receive, send)
            return

        messages: list[dict[str, Any]] = []
        total = 0
        more_body = True
        while more_body:
            message = await receive()
            messages.append(message)
            if message.get("type") == "http.request":
                total += len(message.get("body", b""))
                if total > self.max_body_bytes:
                    await self._send_too_large(send)
                    return
                more_body = bool(message.get("more_body", False))
            else:
                more_body = False

        index = 0

        async def replay_receive() -> dict[str, Any]:
            nonlocal index
            if index < len(messages):
                message = messages[index]
                index += 1
                return message
            return {"type": "http.request", "body": b"", "more_body": False}

        await self.app(scope, replay_receive, send)

    @staticmethod
    async def _send_too_large(
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        body = '{"detail":"设置请求体不能超过 524288 字节。"}'.encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
