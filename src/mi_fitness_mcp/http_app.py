"""HTTP (Streamable HTTP + Legacy SSE) ASGI transport for Mi Fitness MCP."""

from __future__ import annotations

import hmac
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any
from urllib.parse import parse_qs

import uvicorn
from mcp.server import Server
from mcp.server.sse import SseServerTransport
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)


class _StreamableHTTPHandler:
    """ASGI handler delegating `/mcp` requests to StreamableHTTPSessionManager."""

    def __init__(self, session_manager: StreamableHTTPSessionManager) -> None:
        self.session_manager = session_manager

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.session_manager.handle_request(scope, receive, send)


class _SSEHandler:
    """ASGI handler managing legacy `/sse` MCP sessions."""

    def __init__(self, mcp_server: Server, sse_transport: SseServerTransport) -> None:
        self.mcp_server = mcp_server
        self.sse_transport = sse_transport

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            async with self.sse_transport.connect_sse(scope, receive, send) as streams:
                await self.mcp_server.run(
                    streams[0],
                    streams[1],
                    self.mcp_server.create_initialization_options(),
                )
        except ValueError:
            # Validation errors already sent an HTTP response inside connect_sse.
            return


class _SSEMessageHandler:
    """ASGI handler for legacy `/messages` POST payloads."""

    def __init__(self, sse_transport: SseServerTransport) -> None:
        self.sse_transport = sse_transport

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.sse_transport.handle_post_message(scope, receive, send)


class AuthAndPrefixMiddleware:
    """Protect HTTP MCP endpoints with an optional secret token.

    Supports either a secret URL prefix (`/t/<token>/mcp`, `/t/<token>/sse`),
    `Authorization: Bearer <token>`, `X-API-Key: <token>`, or `?token=<token>`.
    """

    _PUBLIC_PATHS = frozenset({"/healthz"})
    _OAUTH_DISCOVERY_PREFIX = "/.well-known/"

    def __init__(self, app: ASGIApp, auth_token: str | None = None) -> None:
        self.app = app
        self.auth_token = auth_token

    @staticmethod
    def _extract_token_from_headers(scope: Scope) -> str | None:
        for raw_name, raw_value in scope.get("headers", []):
            name = raw_name.decode("latin-1").lower()
            value = raw_value.decode("latin-1").strip()
            if name == "authorization":
                parts = value.split(None, 1)
                if len(parts) == 2 and parts[0].lower() == "bearer":
                    return parts[1].strip()
            elif name == "x-api-key" and value:
                return value
        return None

    @staticmethod
    def _extract_token_from_query(scope: Scope) -> str | None:
        query = scope.get("query_string", b"").decode("latin-1")
        if not query:
            return None
        params = parse_qs(query, keep_blank_values=False)
        values = params.get("token")
        return values[0] if values else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "/")
        if path in self._PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return

        # Return 404 (without WWW-Authenticate) for OAuth discovery probes so
        # non-OAuth MCP clients proceed directly using the URL or Bearer header.
        if path.startswith(self._OAUTH_DISCOVERY_PREFIX):
            response = JSONResponse({"error": "Not found"}, status_code=404)
            await response(scope, receive, send)
            return

        if not self.auth_token:
            await self.app(scope, receive, send)
            return

        if path.startswith("/t/"):
            remainder = path[3:]
            token_part, sep, rest = remainder.partition("/")
            if token_part and hmac.compare_digest(token_part, self.auth_token):
                stripped_path = f"/{rest}" if sep and rest else "/"
                updated_scope = dict(scope)
                updated_scope["path"] = stripped_path
                updated_scope["raw_path"] = stripped_path.encode("latin-1")
                existing_root = scope.get("root_path", "").rstrip("/")
                updated_scope["root_path"] = f"{existing_root}/t/{token_part}"
                await self.app(updated_scope, receive, send)
                return

        candidate = self._extract_token_from_headers(scope) or self._extract_token_from_query(
            scope
        )
        if candidate and hmac.compare_digest(candidate, self.auth_token):
            await self.app(scope, receive, send)
            return

        response = JSONResponse(
            {"error": "Unauthorized"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
        await response(scope, receive, send)


async def _healthz(_request: Request) -> Response:
    return JSONResponse({"status": "ok", "server": "mi-fitness-mcp"})


async def _index(_request: Request) -> Response:
    return JSONResponse(
        {
            "status": "ok",
            "server": "mi-fitness-mcp",
            "transports": {
                "streamable_http": "/mcp",
                "sse": "/sse",
            },
        }
    )


def create_http_mcp_app(
    mcp_server: Server,
    *,
    auth_token: str | None = None,
    json_response: bool = False,
    stateless: bool = False,
    runtime_lifespan: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
) -> ASGIApp:
    """Create a Starlette ASGI app serving MCP over Streamable HTTP and SSE."""
    session_manager = StreamableHTTPSessionManager(
        app=mcp_server,
        json_response=json_response,
        stateless=stateless,
        # Allow reverse-proxied / tunneled Host headers while binding locally.
        security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    sse_transport = SseServerTransport("/messages")

    @asynccontextmanager
    async def lifespan(_starlette_app: Starlette) -> AsyncIterator[None]:
        if runtime_lifespan is not None:
            async with runtime_lifespan(), session_manager.run():
                yield
        else:
            async with session_manager.run():
                yield

    streamable_handler = _StreamableHTTPHandler(session_manager)
    sse_handler = _SSEHandler(mcp_server, sse_transport)
    sse_message_handler = _SSEMessageHandler(sse_transport)

    routes = [
        Route("/healthz", endpoint=_healthz, methods=["GET"]),
        Route("/", endpoint=_index, methods=["GET"]),
        Route("/mcp", endpoint=streamable_handler, methods=["GET", "POST", "DELETE"]),
        Route("/mcp/", endpoint=streamable_handler, methods=["GET", "POST", "DELETE"]),
        Route("/sse", endpoint=sse_handler, methods=["GET"]),
        Route("/sse/", endpoint=sse_handler, methods=["GET"]),
        Route("/messages", endpoint=sse_message_handler, methods=["POST"]),
        Route("/messages/", endpoint=sse_message_handler, methods=["POST"]),
    ]

    starlette_app = Starlette(routes=routes, lifespan=lifespan)
    protected_app = AuthAndPrefixMiddleware(starlette_app, auth_token=auth_token)
    return CORSMiddleware(
        protected_app,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Accept",
            "Mcp-Session-Id",
            "MCP-Protocol-Version",
            "Last-Event-ID",
            "X-API-Key",
        ],
        expose_headers=["Mcp-Session-Id"],
    )


async def serve_http(
    mcp_server: Server,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    auth_token: str | None = None,
    json_response: bool = False,
    stateless: bool = False,
    runtime_lifespan: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
    log_level: str = "info",
) -> None:
    """Serve the Mi Fitness MCP server over HTTP (Streamable HTTP + SSE)."""
    asgi_app = create_http_mcp_app(
        mcp_server,
        auth_token=auth_token,
        json_response=json_response,
        stateless=stateless,
        runtime_lifespan=runtime_lifespan,
    )
    config = uvicorn.Config(
        asgi_app,
        host=host,
        port=port,
        log_level=log_level,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
    )
    server = uvicorn.Server(config)
    await server.serve()
