"""
-----------------------
- test_oauth_server.py -
-----------------------

Remote MCP authorization (32.9): discovery, the MCP 401, clients, the authorization code and
refresh grants, the device grant, and OAuth access tokens as principals at their own resource.
"""

# System Imports
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Final

# Package Imports
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

# Local Imports
from support.api import BASE_URL
from support.clock import FakeClock
from support.interfaces import Harness
from udl.config import APISettings, WebSettings
from udl.hub.config import HubSettings
from udl.interfaces.api.app import create_app
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import DATABASES

KEY: Final = "s3cret"
ORIGIN: Final = "http://localhost:8765"
MCP_HEADERS: Final = {"Accept": "application/json, text/event-stream"}
INITIALIZE: Final = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


def hub_settings(tmp_path: Path, *, public_url: str | None = ORIGIN) -> HubSettings:
    data: dict[str, object] = {
        "enabled": True,
        "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
        "oauth": {"enabled": True},
    }
    if public_url is not None:
        data["public_url"] = public_url
    return HubSettings.model_validate(data)


@asynccontextmanager
async def hub_client(
    tmp_path: Path,
    *,
    public_url: str | None = ORIGIN,
) -> AsyncGenerator[tuple[httpx.AsyncClient, FakeClock, FastAPI]]:
    clock = FakeClock()
    harness = Harness(
        tmp_path,
        clock=clock,
        api=APISettings(api_key=SecretStr(KEY)),
        hub=hub_settings(tmp_path, public_url=public_url),
        web=WebSettings(enabled=True),
    )
    harness.registry.register(DATABASES, SQLitePlugin)
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        yield client, clock, app


async def test_protected_resource_discovery_is_the_same_for_unknown_workspaces(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, _app):
        known = await client.get("/.well-known/oauth-protected-resource/w/default/mcp")
        unknown = await client.get("/.well-known/oauth-protected-resource/w/nobody/mcp")
        assert known.status_code == 200, known.text
        assert unknown.status_code == 200, unknown.text
        assert known.json() == {
            "resource": f"{ORIGIN}/w/default/mcp",
            "authorization_servers": [ORIGIN],
            "scopes_supported": ["read", "write"],
            "bearer_methods_supported": ["header"],
        }
        assert unknown.json() == {**known.json(), "resource": f"{ORIGIN}/w/nobody/mcp"}
        root = await client.get("/.well-known/oauth-protected-resource/mcp")
        assert root.status_code == 200, root.text
        assert root.json()["resource"] == f"{ORIGIN}/mcp"


async def test_authorization_server_metadata(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, _app):
        answer = await client.get("/.well-known/oauth-authorization-server")
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert body["issuer"] == ORIGIN
        assert body["authorization_endpoint"] == f"{ORIGIN}/oauth/authorize"
        assert body["token_endpoint"] == f"{ORIGIN}/oauth/token"
        assert body["registration_endpoint"] == f"{ORIGIN}/oauth/register"
        assert body["revocation_endpoint"] == f"{ORIGIN}/oauth/revoke"
        assert body["device_authorization_endpoint"] == f"{ORIGIN}/oauth/device_authorization"
        assert body["response_types_supported"] == ["code"]
        assert body["code_challenge_methods_supported"] == ["S256"]
        assert body["token_endpoint_auth_methods_supported"] == ["none"]
        assert body["client_id_metadata_document_supported"] is True
        assert body["authorization_response_iss_parameter_supported"] is True


async def test_an_mcp_address_without_a_credential_advertises_the_resource_metadata(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, _app):
        for path, metadata in (
            (
                "/w/default/mcp",
                f"{ORIGIN}/.well-known/oauth-protected-resource/w/default/mcp",
            ),
            ("/mcp", f"{ORIGIN}/.well-known/oauth-protected-resource/mcp"),
        ):
            answer = await client.post(path, json=INITIALIZE, headers={**MCP_HEADERS})
            assert answer.status_code == 401, answer.text
            header = answer.headers["www-authenticate"]
            assert header.startswith("Bearer "), header
            assert f'resource_metadata="{metadata}"' in header, header
            assert 'scope="read write"' in header, header
        # (The API's own 401 is unchanged.)
        api = await client.get("/status")
        assert api.status_code == 401
        assert api.headers["www-authenticate"] == "X-API-Key"


@pytest.mark.parametrize(
    "path",
    [
        "/.well-known/oauth-protected-resource/w/default/mcp",
        "/.well-known/oauth-authorization-server",
        "/oauth/register",
        "/oauth/token",
        "/oauth/revoke",
        "/oauth/device_authorization",
    ],
)
async def test_oauth_routes_are_404_without_a_hub_public_url(tmp_path: Path, path: str) -> None:
    async with hub_client(tmp_path, public_url=None) as (client, _clock, _app):
        method = "POST" if path.startswith("/oauth/") else "GET"
        answer = await client.request(method, path, json={})
        assert answer.status_code == 404, answer.text


async def test_oauth_routes_are_404_and_mcp_keeps_its_401_when_oauth_is_off(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    harness = Harness(
        tmp_path,
        clock=clock,
        api=APISettings(api_key=SecretStr(KEY)),
        hub=HubSettings.model_validate(
            {
                "enabled": True,
                "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
                "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
                "public_url": ORIGIN,
                "oauth": {"enabled": False},
            }
        ),
        web=WebSettings(enabled=True),
    )
    harness.registry.register(DATABASES, SQLitePlugin)
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        assert (await client.get("/.well-known/oauth-authorization-server")).status_code == 404
        assert (
            await client.get("/.well-known/oauth-protected-resource/w/default/mcp")
        ).status_code == 404
        assert (
            await client.post(
                "/oauth/register",
                json={"client_name": "x", "redirect_uris": ["http://localhost/cb"]},
            )
        ).status_code == 404
        refused = await client.post("/w/default/mcp", json=INITIALIZE, headers=MCP_HEADERS)
        assert refused.status_code == 401
        assert refused.headers["www-authenticate"] == "X-API-Key"
