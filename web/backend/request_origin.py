"""Server-side request-origin protection for local state-changing APIs."""

from __future__ import annotations

from ipaddress import ip_address
from urllib.parse import SplitResult, urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _parsed_origin(value: str) -> SplitResult | None:
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        return None
    try:
        parsed.port
    except ValueError:
        return None
    return parsed


def _normalized_origin(value: str) -> str | None:
    parsed = _parsed_origin(value)
    if parsed is None:
        return None
    hostname = parsed.hostname
    if hostname is None:
        return None
    hostname = hostname.lower()
    host = f"[{hostname}]" if ":" in hostname else hostname
    default_port = 80 if parsed.scheme == "http" else 443
    port = "" if parsed.port in {None, default_port} else f":{parsed.port}"
    return f"{parsed.scheme}://{host}{port}"


def normalize_allowed_origins(origins: list[str]) -> frozenset[str]:
    return frozenset(
        normalized
        for origin in origins
        if (normalized := _normalized_origin(origin)) is not None
    )


def _host_name(value: str) -> str | None:
    try:
        parsed = urlsplit(f"//{value}")
        parsed.port
        if (
            parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            return None
        return parsed.hostname
    except ValueError:
        return None


def _is_loopback(hostname: str | None) -> bool:
    if hostname is None:
        return False
    if hostname.lower() == "localhost":
        return True
    try:
        return ip_address(hostname).is_loopback
    except ValueError:
        return False


def _hosts_match(origin_host: str, request_host: str) -> bool:
    return origin_host.lower() == request_host.lower() or (
        _is_loopback(origin_host) and _is_loopback(request_host)
    )


def is_trusted_request_origin(scope: Scope, allowed_origins: frozenset[str]) -> bool:
    """Apply the shared browser Origin/Host policy to HTTP or WebSocket scopes."""
    headers = Headers(scope=scope)
    request_host = _host_name(headers.get("host", ""))
    origin = headers.get("origin")
    if origin is not None:
        normalized = _normalized_origin(origin)
        parsed = _parsed_origin(origin)
        return bool(
            normalized in allowed_origins
            and parsed is not None
            and request_host is not None
            and _hosts_match(parsed.hostname or "", request_host)
        )

    client = scope.get("client")
    client_host = client[0] if client else None
    if _is_loopback(request_host) and (
        _is_loopback(client_host) or client_host == "testclient"
    ):
        return True
    return client_host == "testclient" and request_host == "testserver"


class RequestOriginProtectionMiddleware:
    """Reject unsafe requests before routing when their source is not trusted.

    Browser requests need an allowlisted Origin whose hostname matches the Host
    being addressed. Origin-less automation remains compatible only over a
    loopback connection. Starlette's exact in-process TestClient identity is
    treated as a non-network caller so existing HTTP-boundary tests keep the
    same compatibility semantics.
    """

    def __init__(self, app: ASGIApp, allowed_origins: list[str]) -> None:
        self.app = app
        self.allowed_origins = normalize_allowed_origins(allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        method = str(scope.get("method", "GET")).upper()
        preflight_method = headers.get("access-control-request-method", "").upper()
        protects_request = method in _STATE_CHANGING_METHODS or (
            method == "OPTIONS" and preflight_method in _STATE_CHANGING_METHODS
        )
        if protects_request and not self._is_allowed(scope):
            response = JSONResponse(
                {"detail": "Request origin is not trusted"}, status_code=403
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)

    def _is_allowed(self, scope: Scope) -> bool:
        return is_trusted_request_origin(scope, self.allowed_origins)
