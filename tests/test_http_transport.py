import asyncio
import json
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
import respx
import uvicorn
from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client

from mi_fitness_mcp import server
from mi_fitness_mcp.config import Config
from mi_fitness_mcp.http_app import create_http_mcp_app
from mi_fitness_mcp.runtime import create_runtime
from mi_fitness_mcp.storage import Database


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(autouse=True)
def offline_http():
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as mock_router:
        mock_router.route(host="127.0.0.1").pass_through()
        yield


@asynccontextmanager
async def _running_http_server(auth_token: str | None = "test-secret-token"):
    port = _find_free_port()
    asgi_app = create_http_mcp_app(server.app, auth_token=auth_token)
    uv_config = uvicorn.Config(
        asgi_app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
    )
    uv_server = uvicorn.Server(uv_config)
    task = asyncio.create_task(uv_server.serve())
    try:
        while not uv_server.started:
            if task.done():
                await task
                raise RuntimeError("Uvicorn server exited before startup completed")
            await asyncio.sleep(0.02)
        yield f"http://127.0.0.1:{port}"
    finally:
        uv_server.should_exit = True
        await task


@pytest.mark.asyncio
async def test_http_auth_and_discovery_endpoints(monkeypatch):
    fake_runtime = SimpleNamespace(
        config=Config(mode="not_configured"),
        adapter=None,
        sync_service=None,
        query_service=None,
    )
    monkeypatch.setattr(server, "runtime", cast(Any, fake_runtime))

    async with _running_http_server("top-secret-token") as base_url, httpx.AsyncClient() as client:
        health = await client.get(f"{base_url}/healthz")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        oauth_probe = await client.get(f"{base_url}/.well-known/oauth-protected-resource")
        assert oauth_probe.status_code == 404
        assert "www-authenticate" not in oauth_probe.headers

        unauth_mcp = await client.post(f"{base_url}/mcp", json={})
        assert unauth_mcp.status_code == 401

        wrong_prefix = await client.post(f"{base_url}/t/wrong-token/mcp", json={})
        assert wrong_prefix.status_code == 401


@pytest.mark.asyncio
async def test_streamable_http_works_via_secret_prefix_and_bearer(monkeypatch):
    fake_runtime = SimpleNamespace(
        config=Config(mode="not_configured"),
        adapter=None,
        sync_service=None,
        query_service=None,
    )
    monkeypatch.setattr(server, "runtime", cast(Any, fake_runtime))
    token = "secret-band10-token"

    async with _running_http_server(token) as base_url:
        # 1. URL-only secret prefix (no custom Authorization header needed)
        async with streamable_http_client(f"{base_url}/t/{token}/mcp") as (
            read_stream,
            write_stream,
            _,
        ), ClientSession(read_stream, write_stream) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            status_res = await session.call_tool("get_connection_status", {})

        assert init.serverInfo.name == "mi-fitness-mcp"
        assert len(tools.tools) == len(server.TOOL_REGISTRY)
        status_payload = json.loads(status_res.content[0].text)
        assert status_payload["mode"] == "not_configured"

        # 2. Standard Bearer Authorization header on /mcp
        async with (
            httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as auth_client,
            streamable_http_client(f"{base_url}/mcp", http_client=auth_client) as (
                read_stream,
                write_stream,
                _,
            ),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            tools_bearer = await session.list_tools()
            assert len(tools_bearer.tools) == len(server.TOOL_REGISTRY)


@pytest.mark.asyncio
async def test_legacy_sse_works_via_secret_prefix(monkeypatch):
    fake_runtime = SimpleNamespace(
        config=Config(mode="not_configured"),
        adapter=None,
        sync_service=None,
        query_service=None,
    )
    monkeypatch.setattr(server, "runtime", cast(Any, fake_runtime))
    token = "sse-secret-token"

    async with _running_http_server(token) as base_url:
        async with (
            sse_client(f"{base_url}/t/{token}/sse") as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            init = await session.initialize()
            tools = await session.list_tools()
            status_res = await session.call_tool("get_connection_status", {})

        assert init.serverInfo.name == "mi-fitness-mcp"
        assert len(tools.tools) == len(server.TOOL_REGISTRY)
        status_payload = json.loads(status_res.content[0].text)
        assert status_payload["mode"] == "not_configured"


@pytest.mark.asyncio
async def test_ensure_runtime_reloads_when_configured_after_start(monkeypatch, tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"mode": "not_configured"}), encoding="utf-8")

    closed: list[str] = []

    class _FakeRuntime:
        def __init__(self, mode: str, adapter: Any = None):
            self.config = Config(mode=cast(Any, mode))
            self.adapter = adapter
            self.sync_service = None
            self.query_service = None

        async def close(self):
            closed.append(self.config.mode)

    initial_runtime = _FakeRuntime("not_configured", adapter=None)
    reloaded_adapter = SimpleNamespace(is_connected=lambda: True)
    reloaded_runtime = _FakeRuntime("mi_fitness_cloud", adapter=reloaded_adapter)

    async def _fake_create_runtime(config: Config, credentials):
        assert config.mode == "mi_fitness_cloud"
        assert credentials == ("12345", "pass-tok")
        return reloaded_runtime

    monkeypatch.setattr(server, "runtime", cast(Any, initial_runtime))
    monkeypatch.setattr(server, "_runtime_managed", True)
    monkeypatch.setattr(server, "_runtime_reload_lock", None)
    monkeypatch.setattr(server, "get_config_path", lambda: cfg_path)
    monkeypatch.setattr(
        server, "load_config", lambda: Config(**json.loads(cfg_path.read_text(encoding="utf-8")))
    )
    monkeypatch.setattr(server, "load_mi_fitness_token", lambda: ("12345", "pass-tok"))
    monkeypatch.setattr(server, "create_runtime", _fake_create_runtime)

    try:
        current = await server._ensure_runtime()
        assert current is initial_runtime

        cfg_path.write_text(json.dumps({"mode": "mi_fitness_cloud", "region": "sg"}), encoding="utf-8")
        refreshed = await server._ensure_runtime()
        assert refreshed is reloaded_runtime
        assert closed == ["not_configured"]
    finally:
        monkeypatch.setattr(server, "_runtime_managed", False)
        monkeypatch.setattr(server, "runtime", None)


@pytest.mark.asyncio
async def test_create_runtime_uses_cached_user_id_when_offline(tmp_path):
    db_path = tmp_path / "cached.db"
    db = Database(db_path)
    cast(Any, db).update_sync_success(
        "sleep", "2026-11-30T00:00:00+00:00", 5, "mi_fitness", "user-cached-1"
    )

    cfg = Config(mode="mi_fitness_cloud", region="sg", database_path=db_path)
    rt = await create_runtime(cfg, (None, None))
    try:
        assert rt.adapter is None
        assert rt.query_service.user_id == "user-cached-1"
    finally:
        await rt.close()
