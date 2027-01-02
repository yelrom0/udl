"""Remote MCP authorization (32.9): the client, grant, token and device flows."""

# System Imports
import asyncio
import json
import secrets
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final
from urllib.parse import parse_qs, quote, urlsplit
from uuid import uuid4

# Package Imports
import httpx
import httpx2
import pytest
from fastapi import FastAPI
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import AnyUrl, SecretStr

# Local Imports
from support.api import BASE_URL
from support.clock import FakeClock
from support.engine import connection
from support.interfaces import Harness
from support.oauth_clients import (
    approve,
    authorize,
    cookie_for,
    exchange,
    issue_code,
    page_headers,
    pkce,
    register,
)
from udl.config import APISettings, DBSettings, Settings, WebSettings
from udl.core.jobs import InstanceLock
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.models import Site
from udl.db.records import RecordQuery
from udl.hub.config import HubSettings
from udl.hub.records import Workspace, WorkspaceStatus
from udl.interfaces.api.app import create_app
from udl.people.oauth_server import (
    AuthorizationCode,
    AuthorizationRequest,
    DevicePending,
    OAuthClientError,
    OAuthError,
    OAuthFetchError,
    OAuthServer,
)
from udl.people.records import (
    AccessToken,
    Membership,
    OAuthClient,
    OAuthClientSource,
    OAuthGrant,
    Role,
    User,
    UserStatus,
)
from udl.people.tokens import AccessTokens
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import DATABASES

KEY: Final = "s3cret"
ORIGIN: Final = "http://localhost:8765"
MCP_HEADERS: Final = {"Accept": "application/json, text/event-stream"}
BEARER: Final = "Bearer"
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


def hub_settings(
    tmp_path: Path, *, public_url: str | None = ORIGIN, registration: str = "open"
) -> HubSettings:
    data: dict[str, object] = {
        "enabled": True,
        "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
        "oauth": {"enabled": True, "registration": registration},
    }
    if public_url is not None:
        data["public_url"] = public_url
    return HubSettings.model_validate(data)


@asynccontextmanager
async def hub_client(
    tmp_path: Path, *, public_url: str | None = ORIGIN, registration: str = "open"
) -> AsyncGenerator[tuple[httpx.AsyncClient, FakeClock, FastAPI]]:
    clock = FakeClock()
    harness = Harness(
        tmp_path,
        clock=clock,
        api=APISettings(api_key=SecretStr(KEY)),
        hub=hub_settings(tmp_path, public_url=public_url, registration=registration),
        web=WebSettings(enabled=True),
    )
    harness.registry.register(DATABASES, SQLitePlugin)
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        hub = app.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="default"))
        yield client, clock, app


@asynccontextmanager
async def real_hub_client(
    tmp_path: Path,
) -> AsyncGenerator[tuple[httpx.AsyncClient, FakeClock, FastAPI]]:
    clock = FakeClock()
    harness = Harness(
        tmp_path,
        clock=clock,
        api=APISettings(api_key=SecretStr(KEY)),
        hub=hub_settings(tmp_path),
        web=WebSettings(enabled=True),
    )
    harness.registry.register(DATABASES, SQLitePlugin)
    calls = 0

    def make_service(config: Settings) -> UDLService:
        nonlocal calls
        calls += 1
        db = DBManager(
            DBSettings(connections=[connection(primary=True)]),
            harness.registry,
            clock=clock,
        )
        return UDLService(
            config,
            registry=harness.registry,
            databases=db,
            clock=clock,
            secrets=harness.secrets,
            cookies=harness.cookies,
            lock=InstanceLock(tmp_path / f"lock-{calls}"),
            progress_interval=0,
        )

    app = create_app(harness.settings, make_service=make_service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        hub = app.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="default"))
        yield client, clock, app


def _hub(app: FastAPI) -> DBManager:
    return app.state.workspace_services.hub


async def _add_user(
    hub: DBManager,
    handle: str,
    *,
    workspace: str = "acme",
    role: Role = Role.OWNER,
    hub_admin: bool = True,
) -> User:
    if not await hub.list_records(Workspace, RecordQuery(where={"name": workspace})):
        await hub.upsert_record(Workspace(name=workspace))
    user = await hub.upsert_record(
        User(
            handle=handle,
            display_name=handle.title(),
            email=f"{handle}@example.com",
            status=UserStatus.ACTIVE,
            hub_admin=hub_admin,
        )
    )
    await hub.upsert_record(Membership(user=handle, workspace=workspace, role=role))
    return user


async def test_registration_open_makes_an_approved_public_client(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        client_id = await register(client)
        [record] = await _hub(app).list_records(OAuthClient, RecordQuery())
        assert record.client_id == client_id
        assert record.approved is True
        assert record.source.value == "registered"
        assert record.redirect_uris == ["http://localhost:12345/callback"]
        bad = await client.post(
            "/oauth/register",
            json={"redirect_uris": ["http://evil.example/cb"], "client_name": "Bad"},
        )
        assert bad.status_code == 400
        assert bad.json()["error"] == "invalid_client_metadata"


async def test_registration_closed_removes_the_endpoint_and_refuses(tmp_path: Path) -> None:
    async with hub_client(tmp_path, registration="closed") as (client, _clock, _app):
        metadata = await client.get("/.well-known/oauth-authorization-server")
        assert "registration_endpoint" not in metadata.json()
        refused = await client.post(
            "/oauth/register",
            json={"redirect_uris": ["http://localhost:12345/cb"], "client_name": "x"},
        )
        assert refused.status_code == 403


async def test_authorization_code_flow_reaches_mcp_and_the_token_is_bound(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        await hub.upsert_record(Workspace(name="other"))
        await hub.upsert_record(Membership(user="alice", workspace="other", role=Role.MEMBER))
        client_id = await register(client)
        verifier, challenge = pkce()
        code, redirect = await issue_code(
            client,
            app,
            user,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            allowed_scopes=["read"],
        )
        query = parse_qs(urlsplit(redirect).query)
        assert query["state"] == ["abc"]
        assert query["iss"] == [ORIGIN]
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert exchanged.status_code == 200, exchanged.text
        body = exchanged.json()
        assert body["access_token"].startswith("udl_oat_")
        assert body["refresh_token"].startswith("udl_ort_")
        assert body["token_type"] == BEARER
        assert body["expires_in"] == 3600
        assert body["scope"] == "read"
        access = body["access_token"]
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {access}"}
        assert (
            await client.post("/w/acme/mcp", json=INITIALIZE, headers=headers)
        ).status_code == 200
        assert (await client.post("/mcp", json=INITIALIZE, headers=headers)).status_code == 403
        assert (
            await client.post("/w/other/mcp", json=INITIALIZE, headers=headers)
        ).status_code == 403
        assert (
            await client.get("/status", headers={"Authorization": f"Bearer {access}"})
        ).status_code == 403
        [grant] = await hub.list_records(OAuthGrant, RecordQuery())
        assert grant.workspace == "acme"
        assert grant.scopes == ["read"]
        assert grant.client_id == client_id
        assert access not in grant.access_hash
        await clock.jump(timedelta(hours=1, seconds=1))
        assert (
            await client.post("/w/acme/mcp", json=INITIALIZE, headers=headers)
        ).status_code == 401


async def test_a_root_mcp_grant_uses_the_chosen_workspace_and_refuses_another_header(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        await hub.upsert_record(Workspace(name="other"))
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client,
            app,
            user,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            resource=f"{ORIGIN}/mcp",
            workspace="acme",
        )
        exchanged = await exchange(
            client,
            code=code,
            client_id=client_id,
            verifier=verifier,
            resource=f"{ORIGIN}/mcp",
        )
        assert exchanged.status_code == 200, exchanged.text
        access = exchanged.json()["access_token"]
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {access}"}
        assert (await client.post("/mcp", json=INITIALIZE, headers=headers)).status_code == 200
        assert (
            await client.post(
                "/mcp", json=INITIALIZE, headers={**headers, "X-UDL-Workspace": "acme"}
            )
        ).status_code == 200
        assert (
            await client.post(
                "/mcp", json=INITIALIZE, headers={**headers, "X-UDL-Workspace": "other"}
            )
        ).status_code == 403
        assert (
            await client.post("/w/acme/mcp", json=INITIALIZE, headers=headers)
        ).status_code == 403


async def test_a_person_lists_and_revokes_their_oauth_grants(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        alice = await _add_user(hub, "alice")
        bob = await _add_user(hub, "bob", role=Role.MEMBER, hub_admin=False)
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, alice, client_id=client_id, verifier=verifier, challenge=challenge
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert exchanged.status_code == 200, exchanged.text
        access = exchanged.json()["access_token"]
        [grant] = await hub.list_records(OAuthGrant, RecordQuery())
        alice_headers = {
            **page_headers(await cookie_for(app, alice)),
            "X-UDL-Workspace": "acme",
        }
        listed = await client.get("/hub/oauth/grants", headers=alice_headers)
        assert listed.status_code == 200, listed.text
        assert [row["id"] for row in listed.json()["grants"]] == [str(grant.id)]
        bob_headers = {
            **page_headers(await cookie_for(app, bob)),
            "X-UDL-Workspace": "acme",
        }
        assert (await client.get("/hub/oauth/grants", headers=bob_headers)).json()["grants"] == []
        refused = await client.delete(f"/hub/oauth/grants/{grant.id}", headers=bob_headers)
        assert refused.status_code == 404, refused.text
        key_refused = await client.delete(
            f"/hub/oauth/grants/{grant.id}", headers={"X-API-Key": KEY}
        )
        assert key_refused.status_code == 404, key_refused.text
        revoked = await client.delete(f"/hub/oauth/grants/{grant.id}", headers=alice_headers)
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["revoked"] is True
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {access}"}
        assert (
            await client.post("/w/acme/mcp", json=INITIALIZE, headers=headers)
        ).status_code == 401


async def test_only_a_hub_admin_lists_and_deletes_oauth_clients(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        alice = await _add_user(hub, "alice", role=Role.ADMIN, hub_admin=False)
        root = await _add_user(hub, "root")
        client_id = await register(client, name="Test app")
        alice_headers = {
            **page_headers(await cookie_for(app, alice)),
            "X-UDL-Workspace": "acme",
        }
        root_headers = {
            **page_headers(await cookie_for(app, root)),
            "X-UDL-Workspace": "acme",
        }
        assert (await client.get("/hub/oauth/clients", headers=alice_headers)).status_code == 403
        listed = await client.get("/hub/oauth/clients", headers=root_headers)
        assert listed.status_code == 200, listed.text
        assert [row["client_id"] for row in listed.json()["clients"]] == [client_id]
        deleted = await client.delete(
            "/hub/oauth/clients", params={"client_id": client_id}, headers=root_headers
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted"] is True
        assert await hub.list_records(OAuthClient, RecordQuery()) == []
        again = await client.delete(
            "/hub/oauth/clients", params={"client_id": client_id}, headers=root_headers
        )
        assert again.status_code == 404, again.text


async def test_an_oauth_access_token_is_limited_to_its_grant_workspace(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        alice = await _add_user(hub, "alice")
        await hub.upsert_record(Workspace(name="other"))
        await hub.upsert_record(Membership(user="alice", workspace="other", role=Role.ADMIN))
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, alice, client_id=client_id, verifier=verifier, challenge=challenge
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert exchanged.status_code == 200, exchanged.text
        access = exchanged.json()["access_token"]
        server = app.state.oauth_server
        assert server is not None
        principal = await server.access_principal(
            access, resource=f"{ORIGIN}/w/acme/mcp", workspace_header=None
        )
        assert principal.workspaces == frozenset({"acme"})
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {access}"}
        init = await client.post("/w/acme/mcp", json=INITIALIZE, headers=headers)
        assert init.status_code == 200, init.text
        session = {**headers, "mcp-session-id": init.headers["mcp-session-id"]}

        async def call(name: str, arguments: dict[str, str]) -> str:
            answer = await client.post(
                "/w/acme/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
                headers=session,
            )
            assert answer.status_code == 200, answer.text
            return answer.text

        own = await call("list_users", {"workspace": "acme"})
        assert '"iserror":true' not in own.lower(), own
        other = await call("list_users", {"workspace": "other"})
        assert '"iserror":true' in other.lower(), other
        assert "is not allowed for workspace" in other, other
        own_account = await call("list_my_sessions", {})
        assert '"iserror":true' in own_account.lower(), own_account
        assert "is about your whole account" in own_account, own_account


@pytest.mark.parametrize("also_default", [False, True])
async def test_a_root_mcp_grant_for_a_workspace_reads_and_writes_that_workspace(
    tmp_path: Path, also_default: bool
) -> None:
    async with real_hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        await hub.upsert_record(Workspace(name="beta"))
        user = await _add_user(hub, "alice", workspace="beta")
        if also_default:
            await hub.upsert_record(Membership(user="alice", workspace="default", role=Role.OWNER))
        workspaces = app.state.workspace_services
        beta_service = await workspaces.get("beta")
        default_service = await workspaces.get("default")
        await beta_service.db.upsert_site(Site(key="beta.example", name="Beta"))
        await default_service.db.upsert_site(Site(key="default.example", name="Default"))
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client,
            app,
            user,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            resource=f"{ORIGIN}/mcp",
            workspace="beta",
        )
        exchanged = await exchange(
            client,
            code=code,
            client_id=client_id,
            verifier=verifier,
            resource=f"{ORIGIN}/mcp",
        )
        assert exchanged.status_code == 200, exchanged.text
        access = exchanged.json()["access_token"]
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {access}"}
        init = await client.post("/mcp", json=INITIALIZE, headers=headers)
        assert init.status_code == 200, init.text
        session = {**headers, "mcp-session-id": init.headers["mcp-session-id"]}

        async def call(name: str, arguments: dict[str, str]) -> str:
            answer = await client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
                headers=session,
            )
            assert answer.status_code == 200, answer.text
            return answer.text

        listed = await call("list_sites", {})
        assert "beta.example" in listed, listed
        assert "default.example" not in listed, listed
        deleted = await call("delete_site", {"site": "beta.example"})
        assert '"iserror":true' not in deleted.lower(), deleted
        assert await beta_service.db.get_site("beta.example") is None
        assert await default_service.db.get_site("default.example") is not None


async def test_an_mcp_session_runs_each_message_as_its_own_token_and_workspace(
    tmp_path: Path,
) -> None:
    async with real_hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        await hub.upsert_record(Workspace(name="beta"))
        alice = await _add_user(hub, "alice", workspace="beta")
        bob = await _add_user(hub, "bob", workspace="default", role=Role.MEMBER, hub_admin=False)
        workspaces = app.state.workspace_services
        beta_service = await workspaces.get("beta")
        default_service = await workspaces.get("default")
        await beta_service.db.upsert_site(Site(key="beta.example", name="Beta"))
        await default_service.db.upsert_site(Site(key="default.example", name="Default"))
        client_id = await register(client)
        tokens: dict[str, str] = {}
        for handle, user, workspace in (
            ("alice", alice, "beta"),
            ("bob", bob, "default"),
        ):
            verifier, challenge = pkce()
            code, _ = await issue_code(
                client,
                app,
                user,
                client_id=client_id,
                verifier=verifier,
                challenge=challenge,
                resource=f"{ORIGIN}/mcp",
                workspace=workspace,
            )
            exchanged = await exchange(
                client,
                code=code,
                client_id=client_id,
                verifier=verifier,
                resource=f"{ORIGIN}/mcp",
            )
            assert exchanged.status_code == 200, exchanged.text
            tokens[handle] = exchanged.json()["access_token"]
        alice_headers = {**MCP_HEADERS, "Authorization": f"Bearer {tokens['alice']}"}
        bob_headers = {**MCP_HEADERS, "Authorization": f"Bearer {tokens['bob']}"}
        init = await client.post("/mcp", json=INITIALIZE, headers=alice_headers)
        assert init.status_code == 200, init.text
        session_id = init.headers["mcp-session-id"]

        async def call(headers: dict[str, str], name: str, arguments: dict[str, str]) -> str:
            answer = await client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
                headers={**headers, "mcp-session-id": session_id},
            )
            assert answer.status_code == 200, answer.text
            return answer.text

        me = await call(bob_headers, "get_me", {})
        assert '"iserror":true' not in me.lower(), me
        assert "bob" in me, me
        assert "default" in me, me
        listed = await call(bob_headers, "list_sites", {})
        assert "default.example" in listed, listed
        assert "beta.example" not in listed, listed


async def test_a_grant_for_beta_works_at_its_workspace_path(tmp_path: Path) -> None:
    async with real_hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        await hub.upsert_record(Workspace(name="beta"))
        user = await _add_user(hub, "alice", workspace="beta")
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client,
            app,
            user,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            resource=f"{ORIGIN}/w/beta/mcp",
            workspace="beta",
        )
        exchanged = await exchange(
            client,
            code=code,
            client_id=client_id,
            verifier=verifier,
            resource=f"{ORIGIN}/w/beta/mcp",
        )
        assert exchanged.status_code == 200, exchanged.text
        access = exchanged.json()["access_token"]
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {access}"}
        init = await client.post("/w/beta/mcp", json=INITIALIZE, headers=headers)
        assert init.status_code == 200, init.text
        assert (await client.post("/mcp", json=INITIALIZE, headers=headers)).status_code == 403


async def test_disabling_a_user_deletes_their_oauth_grants(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        await _add_user(hub, "alice")
        bob = await _add_user(hub, "bob", role=Role.MEMBER, hub_admin=False)
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client,
            app,
            bob,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            scope="read",
            allowed_scopes=["read"],
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert exchanged.status_code == 200, exchanged.text
        access = exchanged.json()["access_token"]
        refresh = str(exchanged.json()["refresh_token"])
        assert len(await hub.list_records(OAuthGrant, RecordQuery())) == 1
        owner = {"X-API-Key": KEY}
        disabled = await client.post("/hub/users/bob/disable", headers=owner)
        assert disabled.status_code == 200, disabled.text
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []
        mcp = {**MCP_HEADERS, "Authorization": f"Bearer {access}"}
        assert (await client.post("/w/acme/mcp", json=INITIALIZE, headers=mcp)).status_code == 401
        enabled = await client.post("/hub/users/bob/enable", headers=owner)
        assert enabled.status_code == 200, enabled.text
        assert (await client.post("/w/acme/mcp", json=INITIALIZE, headers=mcp)).status_code == 401
        refreshed = await client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": client_id,
                "resource": f"{ORIGIN}/w/acme/mcp",
            },
        )
        assert refreshed.status_code == 400, refreshed.text


async def test_a_code_works_once_and_a_second_use_revokes_the_grant(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        first = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert first.status_code == 200, first.text
        access = first.json()["access_token"]
        second = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert second.status_code == 400
        assert second.json()["error"] == "invalid_grant"
        call = await client.post(
            "/w/acme/mcp",
            json=INITIALIZE,
            headers={**MCP_HEADERS, "Authorization": f"Bearer {access}"},
        )
        assert call.status_code == 401
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []


async def test_refresh_rotates_and_a_reused_refresh_token_revokes_the_grant(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        refresh = str(exchanged.json()["refresh_token"])
        current = refresh
        for _ in range(3):
            rotated = await client.post(
                "/oauth/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": current,
                    "client_id": client_id,
                    "resource": f"{ORIGIN}/w/acme/mcp",
                },
            )
            assert rotated.status_code == 200, rotated.text
            current = rotated.json()["refresh_token"]
        reused = await client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": client_id,
                "resource": f"{ORIGIN}/w/acme/mcp",
            },
        )
        assert reused.status_code == 400
        assert reused.json()["error"] == "invalid_grant"
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []
        newest = await client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": current,
                "client_id": client_id,
            },
        )
        assert newest.status_code == 400


async def test_two_refreshes_at_once_one_wins_and_the_other_revokes_the_grant(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        refresh = str(exchanged.json()["refresh_token"])
        server: OAuthServer = app.state.oauth_server
        results = await asyncio.gather(
            server.refresh_grant(refresh_token=refresh, client_id=client_id),
            server.refresh_grant(refresh_token=refresh, client_id=client_id),
            return_exceptions=True,
        )
        successes = [one for one in results if isinstance(one, dict)]
        failures = [one for one in results if isinstance(one, OAuthError)]
        assert len(successes) == 1, results
        assert len(failures) == 1, results
        assert failures[0].error == "invalid_grant"
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"response_type": "token"}, "invalid_request"),
        ({"method": "plain"}, "invalid_request"),
        ({"challenge": ""}, "invalid_request"),
        ({"resource": "https://elsewhere.example/mcp"}, "invalid_target"),
        ({"scope": "admin"}, "invalid_scope"),
    ],
)
async def test_authorize_refusals_redirect_back_with_error_state_and_iss(
    tmp_path: Path, change: dict[str, str], error: str
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        _ = await _add_user(_hub(app), "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        kwargs: dict[str, str] = {
            "client_id": client_id,
            "verifier": verifier,
            "challenge": challenge,
        }
        kwargs.update(change)
        answer = await authorize(client, **kwargs)
        assert answer.status_code == 302, answer.text
        query = parse_qs(urlsplit(answer.headers["location"]).query)
        assert query["error"] == [error]
        assert query["state"] == ["abc"]
        assert query["iss"] == [ORIGIN]


async def test_authorize_unknown_client_or_redirect_is_an_error_page_never_a_redirect(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        _ = await _add_user(_hub(app), "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        unknown = await authorize(
            client, client_id="udl_oc_unknown", verifier=verifier, challenge=challenge
        )
        assert unknown.status_code == 400
        assert "location" not in unknown.headers
        wrong = await authorize(
            client,
            client_id=client_id,
            redirect_uri="http://localhost:12345/other",
            verifier=verifier,
            challenge=challenge,
        )
        assert wrong.status_code == 400
        assert "location" not in wrong.headers
        other_port = await authorize(
            client,
            client_id=client_id,
            redirect_uri="http://localhost:54321/callback",
            verifier=verifier,
            challenge=challenge,
        )
        assert other_port.status_code == 302
        assert other_port.headers["location"].startswith("/ui/authorize#")


async def test_an_authorize_error_message_is_html_escaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        server: OAuthServer = app.state.oauth_server

        async def refuse(params: Mapping[str, str], *, address: str = "") -> None:
            raise OAuthClientError("<script>alert(1)</script>")

        monkeypatch.setattr(server, "authorize", refuse)
        response = await client.get("/oauth/authorize")
        assert response.status_code == 400
        assert "<script>alert(1)</script>" not in response.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text


async def test_exchange_requires_the_verifier_redirect_and_resource(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        wrong_verifier = await exchange(client, code=code, client_id=client_id, verifier="x" * 50)
        assert wrong_verifier.status_code == 400
        wrong_redirect = await exchange(
            client,
            code=code,
            client_id=client_id,
            verifier=verifier,
            redirect_uri="http://localhost:12345/other",
        )
        assert wrong_redirect.status_code == 400
        wrong_resource = await exchange(
            client,
            code=code,
            client_id=client_id,
            verifier=verifier,
            resource=f"{ORIGIN}/w/other/mcp",
        )
        assert wrong_resource.status_code == 400
        wrong_client = await exchange(
            client, code=code, client_id="udl_oc_other", verifier=verifier
        )
        assert wrong_client.status_code == 400


async def test_page_answer_checks_workspace_scopes_and_answers_once(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        await hub.upsert_record(Workspace(name="other"))
        client_id = await register(client)
        verifier, challenge = pkce()
        start = await authorize(client, client_id=client_id, verifier=verifier, challenge=challenge)
        request_id = start.headers["location"].split("#", 1)[1]
        cookie = await cookie_for(app, user)
        page = await client.get(f"/auth/oauth/requests/{request_id}", headers=cookie)
        assert page.status_code == 200, page.text
        assert page.json() == {
            "client_name": "Test app",
            "redirect_host": "localhost",
            "local": True,
            "workspaces": ["acme"],
            "scopes": ["read", "write"],
            "approved": True,
            "workspace": "acme",
            "refusal": None,
        }
        wrong_workspace = await approve(client, app, user, request_id=request_id, workspace="other")
        assert wrong_workspace.status_code == 400
        too_wide = await approve(
            client, app, user, request_id=request_id, workspace="acme", scopes=["read", "admin"]
        )
        assert too_wide.status_code == 400
        allowed = await approve(
            client, app, user, request_id=request_id, workspace="acme", scopes=["read"]
        )
        assert allowed.status_code == 200, allowed.text
        again = await approve(client, app, user, request_id=request_id)
        assert again.status_code == 400
        keyed = await client.get(f"/auth/oauth/requests/{request_id}", headers={"X-API-Key": KEY})
        assert keyed.status_code == 401


async def test_revoke_ends_a_grant_and_unknown_tokens_are_200(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        access = exchanged.json()["access_token"]
        refresh = str(exchanged.json()["refresh_token"])
        assert (
            await client.post("/oauth/revoke", data={"token": "udl_oat_unknown"})
        ).status_code == 200
        assert (await client.post("/oauth/revoke", data={"token": refresh})).status_code == 200
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []
        refused = await client.post(
            "/w/acme/mcp",
            json=INITIALIZE,
            headers={**MCP_HEADERS, "Authorization": f"Bearer {access}"},
        )
        assert refused.status_code == 401


async def test_disabled_person_or_removed_member_is_felt_at_the_next_call(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        access = exchanged.json()["access_token"]
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {access}"}
        await hub.swap_record(user, user.model_copy(update={"status": UserStatus.DISABLED}))
        assert (
            await client.post("/w/acme/mcp", json=INITIALIZE, headers=headers)
        ).status_code == 401
        await hub.upsert_record(user)
        [membership] = await hub.list_records(
            Membership, RecordQuery(where={"user": "alice", "workspace": "acme"})
        )
        await hub.delete_record(Membership, membership.id)
        assert (
            await client.post("/w/acme/mcp", json=INITIALIZE, headers=headers)
        ).status_code == 403


async def test_cimd_document_needs_admin_approval_when_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path, registration="admin_approval") as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        url = "https://client.example/oauth/client.json"

        class FakeFetcher:
            async def fetch(self, address: str) -> tuple[bytes, dict[str, str]]:
                assert address == url
                return (
                    b'{"client_id":"https://client.example/oauth/client.json",'
                    b'"client_name":"Document app",'
                    b'"redirect_uris":["http://localhost:12345/callback"]}',
                    {"content-type": "application/json", "cache-control": "max-age=600"},
                )

        server: OAuthServer = app.state.oauth_server
        monkeypatch.setattr(server, "_fetcher", FakeFetcher())
        verifier, challenge = pkce()
        start = await authorize(client, client_id=url, verifier=verifier, challenge=challenge)
        assert start.status_code == 302, start.text
        request_id = start.headers["location"].split("#", 1)[1]
        cookie = await cookie_for(app, user)
        page = await client.get(f"/auth/oauth/requests/{request_id}", headers=cookie)
        assert page.status_code == 200, page.text
        assert page.json()["approved"] is False
        [record] = await hub.list_records(OAuthClient, RecordQuery())
        assert record.client_id == url
        assert record.source.value == "document"
        assert record.approved is False


async def test_chatgpts_document_signs_in_as_a_public_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # What https://chatgpt.com/oauth/client.json said on 29 December 2026: it can sign in
    # without a client secret, and prefers a signed assertion, which this hub doesn't take.
    url = "https://chatgpt.com/oauth/client.json"
    redirect_uri = "https://chatgpt.com/connector_platform_oauth_redirect"
    document = {
        "client_id": url,
        "client_uri": "https://chatgpt.com/",
        "client_ip_ranges_uri": "https://openai.com/chatgpt-connectors-oauth.json",
        "redirect_uris": [redirect_uri],
        "client_name": "ChatGPT",
        "logo_uri": "https://persistent.oaistatic.com/sonic/misc/openai-logo.png",
        "token_endpoint_auth_method": "private_key_jwt",
        "token_endpoint_auth_methods_supported": ["none", "private_key_jwt"],
        "grant_types": [
            "authorization_code",
            "refresh_token",
            "urn:ietf:params:oauth:grant-type:jwt-bearer",
        ],
        "response_types": ["code"],
        "token_endpoint_auth_signing_alg": "RS256",
        "jwks_uri": "https://chatgpt.com/oauth/jwks.json",
    }

    class ChatGPTFetcher:
        async def fetch(self, address: str) -> tuple[bytes, dict[str, str]]:
            assert address == url
            return json.dumps(document).encode(), {
                "content-type": "application/json; charset=utf-8"
            }

    async with hub_client(tmp_path) as (client, _clock, app):
        user = await _add_user(_hub(app), "alice")
        monkeypatch.setattr(app.state.oauth_server, "_fetcher", ChatGPTFetcher())
        verifier, challenge = pkce()
        code, redirect = await issue_code(
            client,
            app,
            user,
            client_id=url,
            verifier=verifier,
            challenge=challenge,
            redirect_uri=redirect_uri,
        )
        assert redirect.startswith(redirect_uri)
        exchanged = await exchange(
            client, code=code, client_id=url, verifier=verifier, redirect_uri=redirect_uri
        )
        assert exchanged.status_code == 200, exchanged.text
        assert exchanged.json()["access_token"]


async def test_a_failed_document_fetch_is_invalid_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        url = "https://client.example/oauth/client.json"

        class BadFetcher:
            async def fetch(self, address: str) -> tuple[bytes, dict[str, str]]:
                raise OAuthFetchError("The client document is larger than 10 KB")

        server: OAuthServer = app.state.oauth_server
        monkeypatch.setattr(server, "_fetcher", BadFetcher())
        verifier, challenge = pkce()
        start = await authorize(client, client_id=url, verifier=verifier, challenge=challenge)
        assert start.status_code == 400
        assert "location" not in start.headers
        assert "larger than 10 KB" not in start.text
        assert "not a public address" not in start.text


async def test_device_grant_gives_a_personal_token_and_polls(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        started = await client.post(
            "/oauth/device_authorization",
            data={"client_id": "udl-cli", "scope": "read write", "name": "my-laptop"},
        )
        assert started.status_code == 200, started.text
        body = started.json()
        user_code = body["user_code"]
        assert len(user_code) == 9
        assert user_code[4] == "-"
        assert not set(user_code.replace("-", "")) & set("AEIOU")
        device_code = body["device_code"]
        assert body["verification_uri"] == f"{ORIGIN}/ui/device"
        assert "verification_uri_complete" not in body
        pending = await client.post(
            "/oauth/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": device_code,
                "client_id": "udl-cli",
            },
        )
        assert pending.status_code == 400
        assert pending.json()["error"] == "authorization_pending"
        too_soon = await client.post(
            "/oauth/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": device_code,
                "client_id": "udl-cli",
            },
        )
        assert too_soon.status_code == 400
        assert too_soon.json()["error"] == "slow_down"
        cookie = await cookie_for(app, user)
        page = await client.get(
            "/auth/oauth/device", params={"user_code": user_code}, headers=cookie
        )
        assert page.status_code == 200, page.text
        assert page.json()["workspaces"] == ["acme"]
        assert page.json()["name"] == "my-laptop"
        approved = await client.post(
            "/auth/oauth/device",
            params={"user_code": user_code},
            json={"allow": True, "workspace": "acme", "scopes": ["read"]},
            headers=page_headers(cookie),
        )
        assert approved.status_code == 200, approved.text
        issued = await client.post(
            "/oauth/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": device_code,
                "client_id": "udl-cli",
            },
        )
        assert issued.status_code == 200, issued.text
        token = issued.json()
        assert token["access_token"].startswith("udl_pat_")
        assert "refresh_token" not in token
        [stored] = await hub.list_records(AccessToken, RecordQuery())
        assert stored.name == "my-laptop"
        assert stored.scopes == ["read"]
        assert stored.workspaces == ["acme"]
        assert stored.user == "alice"
        again = await client.post(
            "/oauth/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": device_code,
                "client_id": "udl-cli",
            },
        )
        assert again.status_code == 400
        assert again.json()["error"] == "expired_token"


async def test_a_device_approval_for_a_workspace_deleted_elsewhere_is_refused(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        started = await client.post(
            "/oauth/device_authorization",
            data={"client_id": "udl-cli", "scope": "read", "name": "laptop"},
        )
        assert started.status_code == 200, started.text
        body = started.json()
        cookie = await cookie_for(app, user)
        approved = await client.post(
            "/auth/oauth/device",
            params={"user_code": body["user_code"]},
            json={"allow": True, "workspace": "acme", "scopes": ["read"]},
            headers=page_headers(cookie),
        )
        assert approved.status_code == 200, approved.text
        # (Another process deletes the workspace and its memberships; this server's memory
        # still holds the approved device.)
        for membership in await hub.list_records(
            Membership, RecordQuery(where={"workspace": "acme"})
        ):
            await hub.delete_record(Membership, membership.id)
        for workspace in await hub.list_records(Workspace, RecordQuery(where={"name": "acme"})):
            await hub.delete_record(Workspace, workspace.id)
        polled = await client.post(
            "/oauth/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": body["device_code"],
                "client_id": "udl-cli",
            },
        )
        assert polled.status_code == 400, polled.text
        assert polled.json()["error"] == "access_denied"
        assert await hub.list_records(AccessToken, RecordQuery()) == []


async def test_a_device_approval_for_a_suspended_workspace_is_refused(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        started = await client.post(
            "/oauth/device_authorization",
            data={"client_id": "udl-cli", "scope": "read", "name": "laptop"},
        )
        assert started.status_code == 200, started.text
        body = started.json()
        cookie = await cookie_for(app, user)
        approved = await client.post(
            "/auth/oauth/device",
            params={"user_code": body["user_code"]},
            json={"allow": True, "workspace": "acme", "scopes": ["read"]},
            headers=page_headers(cookie),
        )
        assert approved.status_code == 200, approved.text
        [workspace] = await hub.list_records(Workspace, RecordQuery(where={"name": "acme"}))
        await hub.upsert_record(workspace.model_copy(update={"status": WorkspaceStatus.SUSPENDED}))
        polled = await client.post(
            "/oauth/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": body["device_code"],
                "client_id": "udl-cli",
            },
        )
        assert polled.status_code == 400, polled.text
        assert polled.json()["error"] == "access_denied"
        assert await hub.list_records(AccessToken, RecordQuery()) == []


async def test_a_member_connects_a_client_with_only_the_read_scope(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "bob", role=Role.MEMBER, hub_admin=False)
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client,
            app,
            user,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            scope="read",
            allowed_scopes=["read"],
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert exchanged.status_code == 200, exchanged.text
        access = exchanged.json()["access_token"]
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {access}"}
        init = await client.post("/w/acme/mcp", json=INITIALIZE, headers=headers)
        assert init.status_code == 200, init.text
        session = {**headers, "mcp-session-id": init.headers["mcp-session-id"]}
        answer = await client.post(
            "/w/acme/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "get_status", "arguments": {}},
            },
            headers=session,
        )
        assert answer.status_code == 200, answer.text
        assert '"iserror":true' not in answer.text.lower(), answer.text


async def test_a_guest_is_refused_on_the_consent_page_and_at_the_answer(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "bob", role=Role.GUEST, hub_admin=False)
        client_id = await register(client)
        verifier, challenge = pkce()
        start = await authorize(client, client_id=client_id, verifier=verifier, challenge=challenge)
        assert start.status_code == 302, start.text
        request_id = start.headers["location"].split("#", 1)[1]
        cookie = await cookie_for(app, user)
        page = await client.get(f"/auth/oauth/requests/{request_id}", headers=cookie)
        assert page.status_code == 200, page.text
        assert page.json()["workspaces"] == []
        assert "mcp.connect" in str(page.json()["refusal"])
        assert "admin" in str(page.json()["refusal"]).lower()
        answered = await client.post(
            f"/auth/oauth/requests/{request_id}",
            json={"allow": True, "workspace": "acme", "scopes": ["read"]},
            headers=page_headers(cookie),
        )
        assert answered.status_code == 400, answered.text
        assert "mcp.connect" in answered.text
        assert "admin" in answered.text.lower()

        # (The device page stays as it is: `udl login` signs in udl's own CLI.)
        started = await client.post(
            "/oauth/device_authorization",
            data={"client_id": "udl-cli", "scope": "read write", "name": "laptop"},
        )
        assert started.status_code == 200, started.text
        code = started.json()["user_code"]
        device = await client.get("/auth/oauth/device", params={"user_code": code}, headers=cookie)
        assert device.status_code == 200, device.text
        assert device.json()["workspaces"] == ["acme"]
        allowed = await client.post(
            "/auth/oauth/device",
            params={"user_code": code},
            json={"allow": True, "workspace": "acme", "scopes": ["read"]},
            headers=page_headers(cookie),
        )
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["status"] == "approved"


async def test_a_person_with_no_workspace_is_told_to_ask_for_an_invitation(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await hub.upsert_record(
            User(
                handle="bob",
                display_name="Bob",
                email="bob@example.com",
                status=UserStatus.ACTIVE,
                hub_admin=False,
            )
        )
        client_id = await register(client)
        verifier, challenge = pkce()
        start = await authorize(
            client,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            resource=f"{ORIGIN}/mcp",
        )
        assert start.status_code == 302, start.text
        request_id = start.headers["location"].split("#", 1)[1]
        cookie = await cookie_for(app, user)
        page = await client.get(f"/auth/oauth/requests/{request_id}", headers=cookie)
        assert page.status_code == 200, page.text
        assert page.json()["workspaces"] == []
        refusal = str(page.json()["refusal"])
        assert "not a member of any workspace" in refusal
        assert "invite" in refusal
        assert "mcp.connect" not in refusal


@pytest.mark.parametrize(
    ("hub_admin", "what_to_do"),
    [
        (True, "You are a hub admin: add yourself to it under Settings, Members."),
        (False, "Ask a hub admin to add you to it."),
    ],
)
async def test_a_person_outside_the_workspace_is_told_how_to_get_in(
    tmp_path: Path, hub_admin: bool, what_to_do: str
) -> None:
    """(45.64) A hub admin who isn't a member was told to ask a hub admin."""
    async with hub_client(tmp_path) as (client, _clock, app):
        user = await _hub(app).upsert_record(
            User(
                handle="bob",
                display_name="Bob",
                email="bob@example.com",
                status=UserStatus.ACTIVE,
                hub_admin=hub_admin,
            )
        )
        client_id = await register(client)
        verifier, challenge = pkce()
        start = await authorize(
            client,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            resource=f"{ORIGIN}/w/acme/mcp",
        )
        request_id = start.headers["location"].split("#", 1)[1]
        cookie = await cookie_for(app, user)

        page = await client.get(f"/auth/oauth/requests/{request_id}", headers=cookie)
        assert page.json()["refusal"] == (f"You are not a member of workspace 'acme'. {what_to_do}")

        answered = await client.post(
            f"/auth/oauth/requests/{request_id}",
            json={"allow": True, "workspace": "acme", "scopes": ["read"]},
            headers=page_headers(cookie),
        )
        assert answered.status_code == 400, answered.text
        assert "You are not a member of workspace 'acme'" in answered.text
        assert what_to_do in answered.text


async def test_a_person_with_workspaces_but_no_mcp_connect_is_told_the_permission(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "bob", role=Role.GUEST, hub_admin=False)
        client_id = await register(client)
        verifier, challenge = pkce()
        start = await authorize(
            client,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            resource=f"{ORIGIN}/mcp",
        )
        assert start.status_code == 302, start.text
        request_id = start.headers["location"].split("#", 1)[1]
        cookie = await cookie_for(app, user)
        page = await client.get(f"/auth/oauth/requests/{request_id}", headers=cookie)
        assert page.status_code == 200, page.text
        assert page.json()["workspaces"] == []
        refusal = str(page.json()["refusal"])
        assert "mcp.connect" in refusal
        assert "any workspace" in refusal
        assert "admin" in refusal.lower()


async def test_a_hub_admin_who_is_a_guest_in_a_workspace_may_connect(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "bob", role=Role.GUEST, hub_admin=True)
        client_id = await register(client)
        verifier, challenge = pkce()
        start = await authorize(
            client,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            resource=f"{ORIGIN}/mcp",
        )
        assert start.status_code == 302, start.text
        request_id = start.headers["location"].split("#", 1)[1]
        cookie = await cookie_for(app, user)
        page = await client.get(f"/auth/oauth/requests/{request_id}", headers=cookie)
        assert page.status_code == 200, page.text
        assert page.json()["workspaces"] == ["acme"]
        issued = await AccessTokens(hub, clock=clock).issue("bob", "bob-token", scopes=["read"])
        answer = await client.post(
            "/w/acme/mcp",
            json=INITIALIZE,
            headers={**MCP_HEADERS, "Authorization": f"Bearer {issued.token}"},
        )
        assert answer.status_code == 200, answer.text


async def test_a_person_with_mcp_connect_in_one_of_two_workspaces_is_offered_that_one(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "bob", role=Role.MEMBER, hub_admin=False)
        await hub.upsert_record(Workspace(name="other"))
        await hub.upsert_record(Membership(user="bob", workspace="other", role=Role.GUEST))
        client_id = await register(client)
        verifier, challenge = pkce()
        start = await authorize(
            client,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            resource=f"{ORIGIN}/mcp",
        )
        assert start.status_code == 302, start.text
        request_id = start.headers["location"].split("#", 1)[1]
        cookie = await cookie_for(app, user)
        page = await client.get(f"/auth/oauth/requests/{request_id}", headers=cookie)
        assert page.status_code == 200, page.text
        assert page.json()["workspaces"] == ["acme"]
        refused = await client.post(
            f"/auth/oauth/requests/{request_id}",
            json={"allow": True, "workspace": "other", "scopes": ["read"]},
            headers=page_headers(cookie),
        )
        assert refused.status_code == 400, refused.text
        assert "mcp.connect" in refused.text


async def test_losing_mcp_connect_refuses_the_code_exchange(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "bob", role=Role.MEMBER, hub_admin=False)
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        [membership] = await hub.list_records(Membership, RecordQuery(where={"user": "bob"}))
        await hub.upsert_record(membership.model_copy(update={"role": Role.GUEST}))
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert exchanged.status_code == 400, exchanged.text
        assert "mcp.connect" in exchanged.text
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []


async def test_losing_mcp_connect_ends_a_running_client_at_the_next_call_and_refresh(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "bob", role=Role.MEMBER, hub_admin=False)
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert exchanged.status_code == 200, exchanged.text
        access = exchanged.json()["access_token"]
        refresh = str(exchanged.json()["refresh_token"])
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {access}"}
        assert (
            await client.post("/w/acme/mcp", json=INITIALIZE, headers=headers)
        ).status_code == 200

        [membership] = await hub.list_records(Membership, RecordQuery(where={"user": "bob"}))
        await hub.upsert_record(membership.model_copy(update={"role": Role.GUEST}))
        refused = await client.post("/w/acme/mcp", json=INITIALIZE, headers=headers)
        assert refused.status_code == 403, refused.text
        assert "mcp.connect" in refused.text
        assert "admin" in refused.text.lower()
        refreshed = await client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": client_id,
                "resource": f"{ORIGIN}/w/acme/mcp",
            },
        )
        assert refreshed.status_code == 400, refreshed.text
        assert "mcp.connect" in refreshed.text
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []


async def test_device_grant_is_only_for_the_cli_and_wrong_codes_are_limited(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        refused = await client.post(
            "/oauth/device_authorization",
            data={"client_id": "someone-else", "scope": "read", "name": "x"},
        )
        assert refused.status_code == 401
        cookie = await cookie_for(app, user)
        for _ in range(10):
            wrong = await client.get(
                "/auth/oauth/device", params={"user_code": "AAAA-AAAA"}, headers=cookie
            )
            assert wrong.status_code == 404, wrong.text
        limited = await client.get(
            "/auth/oauth/device", params={"user_code": "AAAA-AAAA"}, headers=cookie
        )
        assert limited.status_code == 429


class _MemoryStorage:
    def __init__(self) -> None:
        self.tokens: object | None = None
        self.client_info: object | None = None

    async def get_tokens(self) -> object | None:
        return self.tokens

    async def set_tokens(self, tokens: object) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> object | None:
        return self.client_info

    async def set_client_info(self, client_info: object) -> None:
        self.client_info = client_info


async def _sdk_connect(
    app: FastAPI,
    client: httpx.AsyncClient,
    user: User,
    *,
    server_url: str,
    metadata_url: str | None = None,
) -> tuple[httpx2.Response, _MemoryStorage]:
    import httpx2
    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata

    storage = _MemoryStorage()
    captured: dict[str, str] = {}

    async def redirect_handler(url: str) -> None:
        answer = await client.get(url, follow_redirects=False)
        assert answer.status_code == 302, answer.text
        request_id = answer.headers["location"].split("#", 1)[1]
        cookie = await cookie_for(app, user)
        answered = await client.post(
            f"/auth/oauth/requests/{request_id}",
            json={"allow": True, "workspace": "acme", "scopes": ["read", "write"]},
            headers=page_headers(cookie),
        )
        assert answered.status_code == 200, answered.text
        captured["redirect"] = answered.json()["redirect_to"]

    async def callback_handler() -> AuthorizationCodeResult:
        query = parse_qs(urlsplit(captured["redirect"]).query)
        return AuthorizationCodeResult(
            code=query["code"][0],
            state=query["state"][0],
            iss=query["iss"][0],
        )

    provider = OAuthClientProvider(
        server_url=server_url,
        client_metadata=OAuthClientMetadata(
            client_name="SDK test app",
            redirect_uris=[AnyUrl("http://localhost:12345/callback")],
            token_endpoint_auth_method="none",  # noqa: S106
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
        ),
        storage=storage,  # pyright: ignore[reportArgumentType]
        redirect_handler=redirect_handler,
        callback_handler=callback_handler,
        client_metadata_url=metadata_url,
    )
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=BASE_URL,
        auth=provider,
        headers=MCP_HEADERS,
    ) as sdk:
        response = await sdk.post("/w/acme/mcp", json=INITIALIZE)
        assert response.status_code == 200, response.text
        session_id = response.headers.get("mcp-session-id")
        assert session_id is not None
        call: dict[str, object] = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "get_status", "arguments": {}},
        }
        tool = await sdk.post("/w/acme/mcp", json=call, headers={"mcp-session-id": session_id})
    return tool, storage


async def test_the_mcp_sdk_connects_from_the_401_through_registration(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        response, storage = await _sdk_connect(app, client, user, server_url=f"{ORIGIN}/w/acme/mcp")
        assert response.status_code == 200, response.text
        assert '"iserror":true' not in response.text.lower()
        assert storage.tokens is not None
        [record] = await hub.list_records(OAuthClient, RecordQuery())
        assert record.source.value == "registered"


async def test_the_mcp_sdk_connects_from_the_401_through_a_metadata_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        url = "https://client.example/oauth/client.json"

        class FakeFetcher:
            async def fetch(self, address: str) -> tuple[bytes, dict[str, str]]:
                return (
                    b'{"client_id":"https://client.example/oauth/client.json",'
                    b'"client_name":"SDK document app",'
                    b'"redirect_uris":["http://localhost:12345/callback"],'
                    b'"token_endpoint_auth_method":"none"}',
                    {"content-type": "application/json"},
                )

        monkeypatch.setattr(app.state.oauth_server, "_fetcher", FakeFetcher())
        response, storage = await _sdk_connect(
            app,
            client,
            user,
            server_url=f"{ORIGIN}/w/acme/mcp",
            metadata_url=url,
        )
        assert response.status_code == 200, response.text
        assert '"iserror":true' not in response.text.lower()
        assert storage.tokens is not None
        [record] = await hub.list_records(OAuthClient, RecordQuery())
        assert record.source.value == "document"


async def test_admin_approval_holds_for_a_registered_client(tmp_path: Path) -> None:
    async with hub_client(tmp_path, registration="admin_approval") as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        start = await authorize(client, client_id=client_id, verifier=verifier, challenge=challenge)
        assert start.status_code == 302
        request_id = start.headers["location"].split("#", 1)[1]
        cookie = await cookie_for(app, user)
        page = await client.get(f"/auth/oauth/requests/{request_id}", headers=cookie)
        assert page.status_code == 200, page.text
        assert page.json()["approved"] is False
        refused = await approve(client, app, user, request_id=request_id)
        assert refused.status_code == 400
        [record] = await hub.list_records(OAuthClient, RecordQuery())
        await hub.upsert_record(record.model_copy(update={"approved": True}))
        allowed = await approve(client, app, user, request_id=request_id)
        assert allowed.status_code == 200, allowed.text
        redirect = str(allowed.json()["redirect_to"])
        code = parse_qs(urlsplit(redirect).query)["code"][0]
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert exchanged.status_code == 200, exchanged.text
        access = exchanged.json()["access_token"]
        [record] = await hub.list_records(OAuthClient, RecordQuery())
        await hub.upsert_record(record.model_copy(update={"approved": False}))
        call = await client.post(
            "/w/acme/mcp",
            json=INITIALIZE,
            headers={**MCP_HEADERS, "Authorization": f"Bearer {access}"},
        )
        assert call.status_code == 401


async def test_an_admin_approves_a_waiting_program_and_the_person_can_go_on(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path, registration="admin_approval") as (client, _clock, app):
        hub = _hub(app)
        alice = await _add_user(hub, "alice", role=Role.MEMBER, hub_admin=False)
        root = await _add_user(hub, "root")
        client_id = await register(client, name="Waiting app")
        verifier, challenge = pkce()
        start = await authorize(client, client_id=client_id, verifier=verifier, challenge=challenge)
        assert start.status_code == 302
        request_id = start.headers["location"].split("#", 1)[1]
        waiting = await approve(client, app, alice, request_id=request_id)
        assert waiting.status_code == 400
        assert "An admin must allow this program first" in waiting.text
        alice_headers = {
            **page_headers(await cookie_for(app, alice)),
            "X-UDL-Workspace": "acme",
        }
        refused = await client.patch(
            "/hub/oauth/clients",
            json={"client_id": client_id, "approved": True},
            headers=alice_headers,
        )
        assert refused.status_code == 403, refused.text
        root_headers = {
            **page_headers(await cookie_for(app, root)),
            "X-UDL-Workspace": "acme",
        }
        approved = await client.patch(
            "/hub/oauth/clients",
            json={"client_id": client_id, "approved": True},
            headers=root_headers,
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["approved"] is True
        allowed = await approve(client, app, alice, request_id=request_id)
        assert allowed.status_code == 200, allowed.text
        redirect = str(allowed.json()["redirect_to"])
        code = parse_qs(urlsplit(redirect).query)["code"][0]
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert exchanged.status_code == 200, exchanged.text
        access = exchanged.json()["access_token"]
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {access}"}
        assert (
            await client.post("/w/acme/mcp", json=INITIALIZE, headers=headers)
        ).status_code == 200
        refused_again = await client.patch(
            "/hub/oauth/clients",
            json={"client_id": client_id, "approved": False},
            headers=root_headers,
        )
        assert refused_again.status_code == 200, refused_again.text
        assert refused_again.json()["approved"] is False
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []
        assert (
            await client.post("/w/acme/mcp", json=INITIALIZE, headers=headers)
        ).status_code == 401
        missing = await client.patch(
            "/hub/oauth/clients",
            json={"client_id": "udl_oc_nope", "approved": True},
            headers=root_headers,
        )
        assert missing.status_code == 404, missing.text


async def test_declining_an_unapproved_client_redirects_with_access_denied(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path, registration="admin_approval") as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        start = await authorize(client, client_id=client_id, verifier=verifier, challenge=challenge)
        assert start.status_code == 302
        request_id = start.headers["location"].split("#", 1)[1]
        refused = await approve(client, app, user, request_id=request_id, allow=False)
        assert refused.status_code == 200, refused.text
        redirect = str(refused.json()["redirect_to"])
        query = parse_qs(urlsplit(redirect).query)
        assert query["error"] == ["access_denied"]
        assert query["state"] == ["abc"]


async def test_authorization_code_lives_sixty_seconds(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        redirect_uri = "https://example.com/callback"
        client_id = await register(client, redirect_uri=redirect_uri)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client,
            app,
            user,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            redirect_uri=redirect_uri,
        )
        await clock.advance(timedelta(seconds=61))
        expired = await exchange(
            client,
            code=code,
            client_id=client_id,
            verifier=verifier,
            redirect_uri=redirect_uri,
        )
        assert expired.status_code == 400
        assert expired.json()["error"] == "invalid_grant"
        assert expired.json()["error_description"] == (
            "This sign-in took too long. Start it again in the program."
        )
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []


@pytest.mark.parametrize(
    ("redirect_uri", "lifetime"),
    [
        ("http://localhost:12345/callback", timedelta(minutes=10)),
        ("http://127.0.0.1:12345/callback", timedelta(minutes=10)),
        ("http://[::1]:12345/callback", timedelta(minutes=10)),
        ("https://localhost.example.com/callback", timedelta(seconds=60)),
    ],
)
async def test_a_code_lives_ten_minutes_on_this_computer_and_a_minute_elsewhere(
    tmp_path: Path, redirect_uri: str, lifetime: timedelta
) -> None:
    """A program on this computer gets ten minutes to be pasted into its terminal elsewhere;
    every other program gets sixty seconds (32.33)."""
    async with hub_client(tmp_path) as (client, clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client, redirect_uri=redirect_uri)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client,
            app,
            user,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            redirect_uri=redirect_uri,
        )
        await clock.advance(lifetime - timedelta(seconds=1))
        just_before = await exchange(
            client,
            code=code,
            client_id=client_id,
            verifier=verifier,
            redirect_uri=redirect_uri,
        )
        assert just_before.status_code == 200, just_before.text

        second, _ = await issue_code(
            client,
            app,
            user,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            redirect_uri=redirect_uri,
        )
        await clock.advance(lifetime + timedelta(seconds=1))
        just_after = await exchange(
            client,
            code=second,
            client_id=client_id,
            verifier=verifier,
            redirect_uri=redirect_uri,
        )
        assert just_after.status_code == 400
        assert just_after.json()["error"] == "invalid_grant"
        assert just_after.json()["error_description"] == (
            "This sign-in took too long. Start it again in the program."
        )


async def test_a_loopback_code_is_still_used_once_and_needs_its_proof(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        wrong = await exchange(client, code=code, client_id=client_id, verifier="not-the-verifier")
        assert wrong.status_code == 400
        assert wrong.json()["error_description"] == "The PKCE verifier does not match"
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []

        first = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert first.status_code == 200, first.text
        assert len(await hub.list_records(OAuthGrant, RecordQuery())) == 1
        again = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert again.status_code == 400
        assert again.json()["error_description"] == "This authorization code was already used"
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []


async def test_the_answer_says_how_long_the_address_works(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        start = await authorize(client, client_id=client_id, verifier=verifier, challenge=challenge)
        request_id = start.headers["location"].split("#", 1)[1]
        answered = await approve(client, app, user, request_id=request_id)
        assert answered.status_code == 200, answered.text
        assert answered.json()["expires_in"] == 600

        remote_uri = "https://example.com/callback"
        remote_id = await register(client, redirect_uri=remote_uri, name="Remote app")
        start = await authorize(
            client,
            client_id=remote_id,
            verifier=verifier,
            challenge=challenge,
            redirect_uri=remote_uri,
        )
        request_id = start.headers["location"].split("#", 1)[1]
        answered = await approve(client, app, user, request_id=request_id)
        assert answered.status_code == 200, answered.text
        assert answered.json()["expires_in"] == 60


async def test_registration_validates_the_name_and_redirect_addresses(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, _app):
        bad_cases: tuple[dict[str, object], ...] = (
            {"client_name": "x" * 81, "redirect_uris": ["http://localhost/cb"]},
            {"client_name": "bad\nname", "redirect_uris": ["http://localhost/cb"]},
            {"client_name": "ok", "redirect_uris": ["https://example.com/cb#frag"]},
            {"client_name": "ok", "redirect_uris": []},
            {
                "client_name": "ok",
                "redirect_uris": ["http://localhost/cb"],
                "token_endpoint_auth_method": "client_secret_basic",
            },
        )
        for bad in bad_cases:
            answer = await client.post("/oauth/register", json=bad)
            assert answer.status_code == 400, bad
            assert answer.json()["error"] == "invalid_client_metadata"


async def test_a_registered_client_unused_for_a_day_is_swept(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, clock, app):
        hub = _hub(app)
        first = await register(client, name="Old client")
        await clock.jump(timedelta(hours=24, seconds=1))
        second = await register(client, name="New client")
        stored = await hub.list_records(OAuthClient, RecordQuery())
        assert {one.client_id for one in stored} == {second}
        assert first != second


async def test_token_answers_are_no_store(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert exchanged.headers["cache-control"] == "no-store"
        metadata = await client.get("/.well-known/oauth-authorization-server")
        assert metadata.headers["cache-control"] == "no-store"
        protected = await client.get("/.well-known/oauth-protected-resource/w/acme/mcp")
        assert protected.headers["cache-control"] == "no-store"


async def test_device_denied_and_scope_subset(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        started = await client.post(
            "/oauth/device_authorization",
            data={"client_id": "udl-cli", "scope": "read write", "name": "laptop"},
        )
        body = started.json()
        code = body["user_code"]
        cookie = await cookie_for(app, user)
        too_wide = await client.post(
            "/auth/oauth/device",
            params={"user_code": code},
            json={"allow": True, "workspace": "acme", "scopes": ["admin"]},
            headers=page_headers(cookie),
        )
        assert too_wide.status_code == 400
        denied = await client.post(
            "/auth/oauth/device",
            params={"user_code": code},
            json={"allow": False},
            headers=page_headers(cookie),
        )
        assert denied.status_code == 200
        assert denied.json()["status"] == "denied"
        polled = await client.post(
            "/oauth/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": body["device_code"],
                "client_id": "udl-cli",
            },
        )
        assert polled.status_code == 400
        assert polled.json()["error"] == "access_denied"


async def test_last_used_at_never_undoes_a_rotation(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        refresh = str(exchanged.json()["refresh_token"])
        [old] = await hub.list_records(OAuthGrant, RecordQuery())
        await clock.advance(timedelta(minutes=2))
        server: OAuthServer = app.state.oauth_server
        await server._note_grant_used(old)  # pyright: ignore[reportPrivateUsage]
        [touched] = await hub.list_records(OAuthGrant, RecordQuery())
        assert old.last_used_at is not None
        assert touched.last_used_at is not None
        assert touched.last_used_at > old.last_used_at
        rotated = await server.refresh_grant(refresh_token=refresh, client_id=client_id)
        new_refresh = str(rotated["refresh_token"])
        [current] = await hub.list_records(OAuthGrant, RecordQuery())
        assert current.refresh_hash != touched.refresh_hash
        await server._note_grant_used(touched)  # pyright: ignore[reportPrivateUsage]
        [after] = await hub.list_records(OAuthGrant, RecordQuery())
        assert after.refresh_hash == current.refresh_hash
        again = await server.refresh_grant(refresh_token=new_refresh, client_id=client_id)
        assert "access_token" in again


async def test_document_validation_and_register_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import udl.people.oauth_server as module

    async with hub_client(tmp_path) as (client, _clock, app):
        server = app.state.oauth_server
        url = "https://client.example/meta.json"

        class Doc:
            def __init__(self) -> None:
                self.body = b"{}"
                self.headers: dict[str, str] = {"content-type": "application/json"}

        doc = Doc()

        async def fake_fetch(self: object, _url: str) -> tuple[bytes, Mapping[str, str]]:
            return doc.body, doc.headers

        monkeypatch.setattr(module.HttpDocumentFetcher, "fetch", fake_fetch)
        base = {
            "client_id": url,
            "client_name": "Doc",
            "redirect_uris": ["http://localhost/cb"],
        }

        def set_doc(update: dict[str, object], headers: dict[str, str] | None = None) -> None:
            doc.body = json.dumps({**base, **update}).encode()
            doc.headers = headers or {"content-type": "application/json"}

        bad_docs: list[tuple[dict[str, object], dict[str, str] | None]] = [
            ({}, {"content-type": "text/plain"}),
            ({"client_id": "https://other.example/meta.json"}, None),
            ({"client_name": ""}, None),
            ({"token_endpoint_auth_method": "client_secret_basic"}, None),
            ({"redirect_uris": []}, None),
            ({"redirect_uris": ["http://example.com/cb"]}, None),
        ]
        for update, headers in bad_docs:
            set_doc(update, headers)
            with pytest.raises(OAuthError) as caught:
                await server.resolve_client(url)
            assert caught.value.error == "invalid_client"

        doc.body = b"not json"
        doc.headers = {"content-type": "application/json"}
        with pytest.raises(OAuthError):
            await server.resolve_client(url)

        set_doc({}, {"content-type": "application/json", "cache-control": "max-age=abc"})
        record = await server.resolve_client(url)
        assert record.approved
        assert await server.resolve_client(url) == record

        # Registration and route validation errors.
        payloads: list[object] = [
            [1],
            {"redirect_uris": []},
            {"redirect_uris": ["http://example.com/cb"]},
            {
                "redirect_uris": ["http://localhost/cb"],
                "token_endpoint_auth_method": "client_secret_basic",
            },
            {"redirect_uris": ["http://localhost/cb"], "grant_types": ["implicit"]},
            {"redirect_uris": ["http://localhost/cb"], "response_types": ["token"]},
            {"redirect_uris": ["http://localhost/cb"], "client_name": ""},
        ]
        for payload in payloads:
            answer = await client.post("/oauth/register", json=payload)
            assert answer.status_code in (400,), (payload, answer.text)
        assert (
            await client.get("/.well-known/oauth-protected-resource/foo/bar")
        ).status_code == 404
        assert (await client.get("/.well-known/oauth-protected-resource/w//mcp")).status_code == 404
        token_answer = await client.post("/oauth/token", data={"grant_type": "other"})
        assert token_answer.json()["error"] == "unsupported_grant_type"
        assert (await client.post("/oauth/revoke", data={})).status_code == 200

        user = await _add_user(_hub(app), "alice")
        cookie = await cookie_for(app, user)
        missing = str(uuid4())
        assert (
            await client.get(f"/auth/oauth/requests/{missing}", headers=cookie)
        ).status_code == 404
        bodies: list[object] = [
            [1],
            {"allow": "yes"},
            {"allow": True, "workspace": 3},
            {"allow": True, "workspace": "acme", "scopes": "read"},
        ]
        for body in bodies:
            answer = await client.post(
                f"/auth/oauth/requests/{missing}", json=body, headers=page_headers(cookie)
            )
            assert answer.status_code == 400, (body, answer.text)
        refused = await client.post(
            f"/auth/oauth/requests/{missing}",
            json={"allow": True, "workspace": "acme", "scopes": ["read"]},
            headers=page_headers(cookie),
        )
        assert refused.status_code == 400


async def test_device_route_errors(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        user = await _add_user(_hub(app), "alice")
        cookie = await cookie_for(app, user)
        assert (
            await client.post("/oauth/device_authorization", data={"client_id": "wrong"})
        ).status_code == 401
        assert (
            await client.post(
                "/oauth/device_authorization",
                data={"client_id": "udl-cli", "scope": "nonsense"},
            )
        ).status_code == 400
        assert (
            await client.post(
                "/oauth/device_authorization",
                data={"client_id": "udl-cli", "name": ""},
            )
        ).status_code == 400
        assert (
            await client.get(
                "/auth/oauth/device", params={"user_code": "ZZZZ-ZZZZ"}, headers=cookie
            )
        ).status_code == 404
        device_bodies: list[object] = [
            [1],
            {"allow": "yes"},
            {"allow": True, "workspace": 3},
            {"allow": True, "workspace": "acme", "scopes": "read"},
        ]
        for body in device_bodies:
            answer = await client.post(
                "/auth/oauth/device",
                json=body,
                headers=page_headers(cookie),
            )
            assert answer.status_code == 400, (body, answer.text)
        assert (
            await client.post(
                "/auth/oauth/device",
                json={"allow": True, "workspace": "acme", "scopes": ["read"]},
                headers=page_headers(cookie),
            )
        ).status_code == 404
        assert (
            await client.post(
                "/oauth/token",
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "client_id": "wrong",
                    "device_code": "x",
                },
            )
        ).status_code == 401
        unknown = await client.post(
            "/oauth/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": "udl-cli",
                "device_code": "unknown",
            },
        )
        assert unknown.json()["error"] == "invalid_grant"


async def test_an_expired_device_code_stays_expired_token_while_remembered(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, clock, _app):
        started = await client.post(
            "/oauth/device_authorization",
            data={"client_id": "udl-cli", "scope": "read", "name": "old"},
        )
        assert started.status_code == 200, started.text
        device_code = started.json()["device_code"]
        await clock.advance(timedelta(minutes=10, seconds=1))
        expired = await client.post(
            "/oauth/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": "udl-cli",
                "device_code": device_code,
            },
        )
        assert expired.status_code == 400
        assert expired.json()["error"] == "expired_token"


# ---------------------------------------------------------------------------------------------
# 32.9 review: concurrent codes, rotation, sweeps, limits, bad input
# ---------------------------------------------------------------------------------------------


async def test_one_code_and_one_device_code_used_at_once_never_make_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "ada")
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        server: OAuthServer = app.state.oauth_server
        real_membership = server._membership  # pyright: ignore[reportPrivateUsage]

        async def slow_membership(*args: object, **kwargs: object) -> object:
            await asyncio.sleep(0.02)
            return await real_membership(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(server, "_membership", slow_membership)
        responses = await asyncio.gather(
            *[exchange(client, code=code, client_id=client_id, verifier=verifier) for _ in range(3)]
        )
        assert all(response.status_code == 400 for response in responses)
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []

        started = await client.post(
            "/oauth/device_authorization", data={"client_id": "udl-cli", "name": "x"}
        )
        body = started.json()
        approved = await client.post(
            "/auth/oauth/device",
            params={"user_code": body["user_code"]},
            json={"allow": True, "workspace": "acme"},
            headers=page_headers(await cookie_for(app, user)),
        )
        assert approved.status_code == 200, approved.text
        import udl.people.tokens as tokens_module

        original_issue = tokens_module.AccessTokens.issue

        async def slow_issue(self: object, *args: object, **kwargs: object) -> object:
            await asyncio.sleep(0.02)
            return await original_issue(self, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(tokens_module.AccessTokens, "issue", slow_issue)
        polled = await asyncio.gather(
            *[
                client.post(
                    "/oauth/token",
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                        "device_code": body["device_code"],
                        "client_id": "udl-cli",
                    },
                )
                for _ in range(3)
            ]
        )
        assert sorted(response.status_code for response in polled) == [200, 400, 400]
        assert all(response.status_code < 500 for response in polled)
        assert len(await hub.list_records(AccessToken, RecordQuery())) == 1


async def test_a_refresh_while_the_access_token_is_used_still_rotates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "ada")
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        refresh = str(exchanged.json()["refresh_token"])
        await clock.advance(timedelta(seconds=300))
        server: OAuthServer = app.state.oauth_server
        real_membership = server._membership  # pyright: ignore[reportPrivateUsage]

        async def slow_membership(*args: object, **kwargs: object) -> object:
            found = await real_membership(*args, **kwargs)  # type: ignore[arg-type]
            [grant] = await hub.list_records(OAuthGrant, RecordQuery())
            await server._note_grant_used(grant)  # pyright: ignore[reportPrivateUsage]
            return found

        monkeypatch.setattr(server, "_membership", slow_membership)
        rotated = await client.post(
            "/oauth/token",
            data={"grant_type": "refresh_token", "refresh_token": refresh, "client_id": client_id},
        )
        assert rotated.status_code == 200, rotated.text
        assert len(await hub.list_records(OAuthGrant, RecordQuery())) == 1


async def test_a_client_with_a_grant_survives_the_sweep_and_expired_grants_are_swept(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "ada")
        client_id = await register(client)
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert exchanged.status_code == 200, exchanged.text
        await clock.jump(timedelta(hours=60))
        await register(client, name="somebody else")
        stored = await hub.list_records(OAuthClient, RecordQuery())
        assert client_id in {one.client_id for one in stored}
        refreshed = await client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": exchanged.json()["refresh_token"],
                "client_id": client_id,
            },
        )
        assert refreshed.status_code == 200, refreshed.text
        await clock.jump(timedelta(days=31))
        server: OAuthServer = app.state.oauth_server
        await server.sweep_unused_clients()
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []


async def test_registration_sweeps_at_most_once_an_hour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, clock, app):
        server: OAuthServer = app.state.oauth_server
        calls = 0
        original = server.sweep_unused_clients

        async def counted() -> int:
            nonlocal calls
            calls += 1
            return await original()

        monkeypatch.setattr(server, "sweep_unused_clients", counted)
        await register(client, name="one")
        assert calls == 1
        await register(client, name="two")
        assert calls == 1
        await clock.advance(timedelta(minutes=59, seconds=59))
        await register(client, name="three")
        assert calls == 1
        await clock.advance(timedelta(seconds=2))
        await register(client, name="four")
        assert calls == 2


async def test_authorize_and_device_start_are_limited_per_address(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, clock, _app):
        client_id = await register(client)
        verifier, challenge = pkce()
        for _ in range(30):
            answer = await authorize(
                client, client_id=client_id, verifier=verifier, challenge=challenge
            )
            assert answer.status_code == 302, answer.text
        refused = await authorize(
            client, client_id=client_id, verifier=verifier, challenge=challenge
        )
        assert refused.status_code == 429, refused.text
        await clock.advance(timedelta(minutes=1, seconds=1))
        allowed = await authorize(
            client, client_id=client_id, verifier=verifier, challenge=challenge
        )
        assert allowed.status_code == 302, allowed.text
        for _ in range(30):
            started = await client.post(
                "/oauth/device_authorization", data={"client_id": "udl-cli", "name": "x"}
            )
            assert started.status_code == 200, started.text
        refused_device = await client.post(
            "/oauth/device_authorization", data={"client_id": "udl-cli", "name": "x"}
        )
        assert refused_device.status_code == 429, refused_device.text


async def test_waiting_requests_are_capped_per_address_and_evict_from_the_busiest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import udl.people.oauth_server as module

    async with hub_client(tmp_path) as (client, _clock, app):
        _hub(app)
        await _add_user(_hub(app), "ada")
        client_id = await register(client)
        _verifier, challenge = pkce()
        server: OAuthServer = app.state.oauth_server
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "http://localhost:12345/callback",
            "state": "abc",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": f"{ORIGIN}/w/acme/mcp",
            "scope": "read write",
        }
        for _ in range(25):
            await server.authorize(params, address="10.0.0.1")
        assert len(server._requests) == 20  # pyright: ignore[reportPrivateUsage]
        monkeypatch.setattr(module, "REQUEST_CAPACITY", 2)
        server._requests.clear()  # pyright: ignore[reportPrivateUsage]
        first = await server.authorize(params, address="10.0.0.1")
        second = await server.authorize(params, address="10.0.0.1")
        third = await server.authorize(params, address="10.0.0.2")
        assert first.request_id not in server._requests  # pyright: ignore[reportPrivateUsage]
        assert second.request_id in server._requests  # pyright: ignore[reportPrivateUsage]
        assert third.request_id in server._requests  # pyright: ignore[reportPrivateUsage]


async def test_ipv6_addresses_are_counted_by_their_64_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import udl.people.oauth_server as module

    async with hub_client(tmp_path) as (client, _clock, app):
        _hub(app)
        await _add_user(_hub(app), "ada")
        client_id = await register(client)
        _verifier, challenge = pkce()
        server: OAuthServer = app.state.oauth_server
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "http://localhost:12345/callback",
            "state": "abc",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": f"{ORIGIN}/w/acme/mcp",
            "scope": "read write",
        }
        for index in range(25):
            await server.authorize(params, address=f"2001:db8:1:2::{index + 1}")
        assert len(server._requests) == 20  # pyright: ignore[reportPrivateUsage]
        monkeypatch.setattr(module, "REQUEST_CAPACITY", 2)
        server._requests.clear()  # pyright: ignore[reportPrivateUsage]
        first = await server.authorize(params, address="2001:db8:1:2::1")
        second = await server.authorize(params, address="2001:db8:1:2::2")
        third = await server.authorize(params, address="2001:db8:1:3::1")
        assert first.request_id not in server._requests  # pyright: ignore[reportPrivateUsage]
        assert second.request_id in server._requests  # pyright: ignore[reportPrivateUsage]
        assert third.request_id in server._requests  # pyright: ignore[reportPrivateUsage]


async def test_device_requests_evict_from_the_busiest_address_when_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import udl.people.oauth_server as module

    async with hub_client(tmp_path) as (_client, _clock, app):
        _hub(app)
        await _add_user(_hub(app), "ada")
        server: OAuthServer = app.state.oauth_server
        monkeypatch.setattr(module, "REQUEST_CAPACITY", 2)
        first = await server.device_authorization(
            client_id="udl-cli", scope="read", name="one", address="10.0.0.1"
        )
        second = await server.device_authorization(
            client_id="udl-cli", scope="read", name="two", address="10.0.0.1"
        )
        third = await server.device_authorization(
            client_id="udl-cli", scope="read", name="three", address="10.0.0.2"
        )
        assert first["user_code"] not in server._device_codes  # pyright: ignore[reportPrivateUsage]
        assert second["user_code"] in server._device_codes  # pyright: ignore[reportPrivateUsage]
        assert third["user_code"] in server._device_codes  # pyright: ignore[reportPrivateUsage]


async def test_document_fetches_are_limited_per_address_and_at_once(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (_client, clock, app):
        _hub(app)
        server: OAuthServer = app.state.oauth_server
        _verifier, challenge = pkce()
        calls = 0
        gate = asyncio.Event()

        class Fetcher:
            async def fetch(self, url: str) -> tuple[bytes, dict[str, str]]:
                nonlocal calls
                calls += 1
                await gate.wait()
                return (
                    (
                        '{"client_id":"' + url + '","client_name":"x",'
                        '"redirect_uris":["http://localhost:12345/callback"]}'
                    ).encode(),
                    {"content-type": "application/json"},
                )

        server._fetcher = Fetcher()  # pyright: ignore[reportPrivateUsage]
        params = {
            "response_type": "code",
            "client_id": "https://client.example/0",
            "redirect_uri": "http://localhost:12345/callback",
            "state": "abc",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": f"{ORIGIN}/w/acme/mcp",
            "scope": "read write",
        }
        gate.set()
        for index in range(10):
            await server.authorize(
                {**params, "client_id": f"https://client.example/{index}"}, address="10.0.0.1"
            )
        with pytest.raises(OAuthError) as error:
            await server.authorize(
                {**params, "client_id": "https://client.example/10"}, address="10.0.0.1"
            )
        assert error.value.status == 429
        await clock.advance(timedelta(minutes=1, seconds=1))
        calls = 0
        gate = asyncio.Event()
        tasks = [
            asyncio.create_task(
                server.authorize(
                    {**params, "client_id": f"https://client.example/x{index}"},
                    address=f"10.0.1.{index}",
                )
            )
            for index in range(6)
        ]
        await asyncio.sleep(0)
        gate.set()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert sum(isinstance(one, OAuthError) and one.status == 429 for one in results) == 1
        assert calls == 5


async def test_document_fetch_times_forget_quiet_addresses(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (_client, clock, app):
        _hub(app)
        server: OAuthServer = app.state.oauth_server
        _verifier, challenge = pkce()

        class Fetcher:
            async def fetch(self, url: str) -> tuple[bytes, dict[str, str]]:
                return (
                    (
                        '{"client_id":"' + url + '","client_name":"x",'
                        '"redirect_uris":["http://localhost:12345/callback"]}'
                    ).encode(),
                    {"content-type": "application/json"},
                )

        server._fetcher = Fetcher()  # pyright: ignore[reportPrivateUsage]
        quiet = clock.now() - timedelta(minutes=5)
        recent = clock.now() - timedelta(seconds=30)
        server._document_fetch_times["10.9.9.9"] = [quiet]  # pyright: ignore[reportPrivateUsage]
        server._document_fetch_times["10.8.8.8"] = [recent]  # pyright: ignore[reportPrivateUsage]
        await server.authorize(
            {
                "response_type": "code",
                "client_id": "https://client.example/quiet",
                "redirect_uri": "http://localhost:12345/callback",
                "state": "abc",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": f"{ORIGIN}/w/acme/mcp",
                "scope": "read write",
            },
            address="10.0.0.1",
        )
        assert "10.9.9.9" not in server._document_fetch_times  # pyright: ignore[reportPrivateUsage]
        assert "10.8.8.8" in server._document_fetch_times  # pyright: ignore[reportPrivateUsage]
        assert "10.0.0.1" in server._document_fetch_times  # pyright: ignore[reportPrivateUsage]


async def test_a_document_client_is_stored_only_when_a_signed_in_person_opens_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import udl.people.oauth_server as module

    async with hub_client(tmp_path, registration="admin_approval") as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "ada")
        server: OAuthServer = app.state.oauth_server
        fetched = 0

        class Fetcher:
            async def fetch(self, url: str) -> tuple[bytes, dict[str, str]]:
                nonlocal fetched
                fetched += 1
                return (
                    (
                        '{"client_id":"' + url + '","client_name":"x",'
                        '"redirect_uris":["http://localhost:12345/callback"]}'
                    ).encode(),
                    {"content-type": "application/json"},
                )

        server._fetcher = Fetcher()  # pyright: ignore[reportPrivateUsage]
        verifier, challenge = pkce()
        start = await authorize(
            client,
            client_id="https://client.example/meta.json",
            verifier=verifier,
            challenge=challenge,
        )
        assert start.status_code == 302, start.text
        assert await hub.list_records(OAuthClient, RecordQuery()) == []
        request_id = start.headers["location"].split("#", 1)[1]
        page = await client.get(
            f"/auth/oauth/requests/{request_id}", headers=await cookie_for(app, user)
        )
        assert page.status_code == 200, page.text
        [record] = await hub.list_records(OAuthClient, RecordQuery())
        assert record.approved is False
        assert fetched == 1
        monkeypatch.setattr(module, "DOCUMENT_CACHE_MAX", 2)
        server._documents.clear()  # pyright: ignore[reportPrivateUsage]
        for index in range(3):
            await server.authorize(
                {
                    "response_type": "code",
                    "client_id": f"https://client.example/c{index}",
                    "redirect_uri": "http://localhost:12345/callback",
                    "state": "abc",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "resource": f"{ORIGIN}/w/acme/mcp",
                    "scope": "read write",
                },
                address=f"10.0.2.{index}",
            )
        assert len(server._documents) <= 2  # pyright: ignore[reportPrivateUsage]


async def test_bad_input_answers_below_500_and_the_challenge_header_is_encoded(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "ada")
        cookie = await cookie_for(app, user)
        client_id = await register(client)
        verifier, challenge = pkce()
        bad_port = await authorize(
            client,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            resource="http://localhost:99999999/mcp",
        )
        assert bad_port.status_code < 500
        bad_client = await authorize(
            client, client_id="https://[", verifier=verifier, challenge=challenge
        )
        assert bad_client.status_code < 500
        bad_register = await client.post(
            "/oauth/register", json={"client_name": "x", "redirect_uris": ["http://["]}
        )
        assert bad_register.status_code == 400
        bad_request_id = await client.get("/auth/oauth/requests/nope", headers=cookie)
        assert bad_request_id.status_code == 404
        bad_challenge = await authorize(
            client, client_id=client_id, verifier=verifier, challenge="é" * 43
        )
        assert bad_challenge.status_code < 500
        code, _ = await issue_code(
            client, app, user, client_id=client_id, verifier=verifier, challenge=challenge
        )
        bad_verifier = await exchange(client, code=code, client_id=client_id, verifier="é" * 43)
        assert bad_verifier.status_code == 400
        emoji = await client.post("/w/%F0%9F%98%80/mcp", json=INITIALIZE, headers=MCP_HEADERS)
        assert emoji.status_code == 401
        assert emoji.headers["www-authenticate"].encode("latin-1")
        newline = await client.post(
            "/w/a%0d%0aX-Evil:%201/mcp", json=INITIALIZE, headers=MCP_HEADERS
        )
        assert newline.status_code == 401
        header = newline.headers["www-authenticate"]
        assert "\r" not in header
        assert "\n" not in header
        assert "%0D%0A" in header


async def test_a_refused_oauth_access_token_challenge_says_invalid_token(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, _app):
        refused = await client.post(
            "/mcp",
            json=INITIALIZE,
            headers={**MCP_HEADERS, "Authorization": "Bearer udl_oat_unknown"},
        )
        assert refused.status_code == 401
        assert 'error="invalid_token"' in refused.headers["www-authenticate"]
        plain = await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
        assert plain.status_code == 401
        assert 'error="invalid_token"' not in plain.headers["www-authenticate"]


class _FailingFetcher:
    async def fetch(self, url: str) -> tuple[bytes, Mapping[str, str]]:
        raise OAuthFetchError("not fetched in this test")


async def _any_text_answers_below_500(tmp_path: Path, text: str) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "ada")
        cookie = await cookie_for(app, user)
        page_hdrs = page_headers(cookie)
        client_id = await register(client)
        _verifier, challenge = pkce()
        app.state.oauth_server._fetcher = _FailingFetcher()
        valid = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "http://localhost:12345/callback",
            "state": "abc",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": f"{ORIGIN}/w/acme/mcp",
            "scope": "read write",
        }
        for name in valid:
            response = await client.get(
                "/oauth/authorize",
                params={**valid, name: text},
                follow_redirects=False,
            )
            assert response.status_code < 500, (name, text, response.status_code, response.text)
        response = await client.post(
            "/oauth/register", json={"client_name": text, "redirect_uris": [text]}
        )
        assert response.status_code < 500
        response = await client.get(f"/auth/oauth/requests/{quote(text, safe='')}", headers=cookie)
        assert response.status_code < 500
        for name in (
            "code",
            "client_id",
            "redirect_uri",
            "code_verifier",
            "resource",
            "refresh_token",
        ):
            response = await client.post(
                "/oauth/token", data={"grant_type": "authorization_code", name: text}
            )
            assert response.status_code < 500, (name, text, response.status_code, response.text)
        response = await client.post(
            "/oauth/device_authorization",
            data={"client_id": "udl-cli", "scope": text, "name": text},
        )
        assert response.status_code < 500
        response = await client.get(
            "/auth/oauth/device", params={"user_code": text}, headers=cookie
        )
        assert response.status_code < 500
        response = await client.post(
            "/auth/oauth/device",
            params={"user_code": text},
            json={"allow": True, "workspace": text, "scopes": [text]},
            headers=page_hdrs,
        )
        assert response.status_code < 500
        response = await client.post(
            f"/w/{quote(text, safe='')}/mcp", json=INITIALIZE, headers=MCP_HEADERS
        )
        assert response.status_code < 500


@settings(max_examples=15, deadline=None)
@given(text=st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=30))
def test_any_text_in_any_oauth_parameter_answers_below_500(
    tmp_path_factory: pytest.TempPathFactory, text: str
) -> None:
    asyncio.run(_any_text_answers_below_500(tmp_path_factory.mktemp("oauth-text"), text))


async def test_page_request_says_when_the_resource_names_the_workspace(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        user = await _add_user(hub, "alice")
        client_id = await register(client)
        verifier, challenge = pkce()
        start = await authorize(client, client_id=client_id, verifier=verifier, challenge=challenge)
        request_id = start.headers["location"].split("#", 1)[1]
        cookie = await cookie_for(app, user)
        page = await client.get(f"/auth/oauth/requests/{request_id}", headers=cookie)
        assert page.status_code == 200, page.text
        assert page.json()["workspace"] == "acme"

        root = await authorize(
            client,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            resource=f"{ORIGIN}/mcp",
        )
        root_id = root.headers["location"].split("#", 1)[1]
        root_page = await client.get(f"/auth/oauth/requests/{root_id}", headers=cookie)
        assert root_page.status_code == 200, root_page.text
        assert root_page.json()["workspace"] is None


async def test_connected_programs_lists_and_disconnects_grants(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        hub = _hub(app)
        alice = await _add_user(hub, "alice")
        bob = await hub.upsert_record(
            User(
                handle="bob",
                display_name="Bob",
                email="bob@example.com",
                status=UserStatus.ACTIVE,
            )
        )
        await hub.upsert_record(Membership(user="bob", workspace="acme", role=Role.MEMBER))
        client_id = await register(client, name="Editor")
        verifier, challenge = pkce()
        code, _ = await issue_code(
            client,
            app,
            alice,
            client_id=client_id,
            verifier=verifier,
            challenge=challenge,
            allowed_scopes=["read"],
        )
        exchanged = await exchange(client, code=code, client_id=client_id, verifier=verifier)
        assert exchanged.status_code == 200, exchanged.text
        access = exchanged.json()["access_token"]
        [grant] = await hub.list_records(OAuthGrant, RecordQuery())
        assert (
            await client.post(
                "/w/acme/mcp",
                json=INITIALIZE,
                headers={**MCP_HEADERS, "Authorization": f"Bearer {access}"},
            )
        ).status_code == 200

        cookie = await cookie_for(app, alice)
        listed = await client.get("/auth/account/oauth/grants", headers=cookie)
        assert listed.status_code == 200, listed.text
        [shown] = listed.json()["grants"]
        assert shown == {
            "id": str(grant.id),
            "client_name": "Editor",
            "workspace": "acme",
            "scopes": ["read"],
            "created_at": grant.created_at.isoformat(),
            "last_used_at": grant.last_used_at.isoformat() if grant.last_used_at else None,
        }
        assert shown["last_used_at"] is not None

        bob_cookie = await cookie_for(app, bob)
        assert (await client.get("/auth/account/oauth/grants", headers=bob_cookie)).json() == {
            "grants": []
        }
        refused = await client.delete(
            f"/auth/account/oauth/grants/{grant.id}", headers=page_headers(bob_cookie)
        )
        assert refused.status_code == 404
        disconnected = await client.delete(
            f"/auth/account/oauth/grants/{grant.id}", headers=page_headers(cookie)
        )
        assert disconnected.status_code == 200, disconnected.text
        assert disconnected.json() == {"revoked": True}
        assert await hub.list_records(OAuthGrant, RecordQuery()) == []
        assert (
            await client.post(
                "/w/acme/mcp",
                json=INITIALIZE,
                headers={**MCP_HEADERS, "Authorization": f"Bearer {access}"},
            )
        ).status_code == 401


async def test_connected_programs_routes_are_for_signed_in_people_only(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, app):
        user = await _add_user(_hub(app), "alice")
        cookie = await cookie_for(app, user)
        assert (await client.get("/auth/account/oauth/grants")).status_code == 401
        assert (
            await client.get("/auth/account/oauth/grants", headers={"X-API-Key": KEY})
        ).status_code == 401
        assert (await client.delete("/auth/account/oauth/grants/nope")).status_code == 401
        missing = await client.delete(
            "/auth/account/oauth/grants/nope", headers=page_headers(cookie)
        )
        assert missing.status_code == 404


async def test_auth_methods_says_whether_oauth_is_on(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, _app):
        answer = await client.get("/auth/methods")
        assert answer.status_code == 200
        assert answer.json() == {"people": True, "oauth": True}


async def test_a_redirect_uri_has_a_length_limit_at_registration(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _clock, _app):
        base = "https://example.com/"
        at_limit = base + "a" * (2048 - len(base))
        ok = await client.post(
            "/oauth/register",
            json={"client_name": "ok", "redirect_uris": [at_limit]},
        )
        assert ok.status_code == 201, ok.text
        too_long = await client.post(
            "/oauth/register",
            json={"client_name": "long", "redirect_uris": [at_limit + "a"]},
        )
        assert too_long.status_code == 400, too_long.text


async def test_registered_clients_are_capped_and_evict_the_busiest_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (_client, clock, app):
        hub = _hub(app)
        server = app.state.oauth_server
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_MAX", 3)
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_LOW_WATER", 2)

        async def register(address: str) -> str:
            answer = await server.register_client(
                {"client_name": "x", "redirect_uris": ["https://example.com/cb"]},
                address=address,
            )
            return str(answer["client_id"])

        quiet = await register("198.51.100.1")
        await clock.advance(timedelta(seconds=1))
        busy: list[str] = []
        for _ in range(3):
            busy.append(await register("203.0.113.1"))
            await clock.advance(timedelta(seconds=1))
        found = [
            one
            for one in await hub.list_records(OAuthClient, RecordQuery())
            if one.source is OAuthClientSource.REGISTERED
        ]
        ids = {one.client_id for one in found}
        assert len(ids) == 2
        assert quiet in ids
        assert busy[-1] in ids
        assert busy[0] not in ids


async def test_concurrent_registrations_do_not_pass_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (_client, _clock, app):
        hub = _hub(app)
        server = app.state.oauth_server
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_MAX", 2)
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_LOW_WATER", 1)

        async def register() -> None:
            await server.register_client(
                {"client_name": "x", "redirect_uris": ["https://example.com/cb"]},
                address="203.0.113.1",
            )

        await asyncio.gather(*(register() for _ in range(6)))
        found = [
            one
            for one in await hub.list_records(OAuthClient, RecordQuery())
            if one.source is OAuthClientSource.REGISTERED
        ]
        assert len(found) <= 2


async def test_granted_clients_do_not_count_toward_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (_client, clock, app):
        hub = _hub(app)
        server = app.state.oauth_server
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_MAX", 10)
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_LOW_WATER", 5)

        async def register(address: str) -> str:
            answer = await server.register_client(
                {"client_name": "x", "redirect_uris": ["https://example.com/cb"]},
                address=address,
            )
            return str(answer["client_id"])

        granted = [await register(f"198.51.100.{index}") for index in range(1, 5)]
        for client_id in granted:
            example = OAuthGrant.example()
            await hub.upsert_record(
                example.model_copy(
                    update={
                        "client_id": client_id,
                        "family_hash": secrets.token_hex(32),
                        "access_hash": secrets.token_hex(32),
                        "refresh_hash": secrets.token_hex(32),
                        "access_expires_at": clock.now() + timedelta(hours=1),
                        "refresh_expires_at": clock.now() + timedelta(hours=1),
                    }
                )
            )
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_MAX", 2)
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_LOW_WATER", 1)
        fresh = await register("203.0.113.1")
        found = [
            one
            for one in await hub.list_records(OAuthClient, RecordQuery())
            if one.source is OAuthClientSource.REGISTERED
        ]
        assert {one.client_id for one in found} == {*granted, fresh}


@pytest.mark.parametrize("kind", ["request", "code", "device"])
async def test_clients_in_progress_stay_when_the_cap_is_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from udl.people.oauth_server import AuthorizationCode, AuthorizationRequest, DevicePending

    async with hub_client(tmp_path) as (_client, clock, app):
        server = app.state.oauth_server
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_MAX", 10)
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_LOW_WATER", 5)

        async def register(address: str) -> str:
            answer = await server.register_client(
                {"client_name": "x", "redirect_uris": ["https://example.com/cb"]},
                address=address,
            )
            return str(answer["client_id"])

        busy = await register("198.51.100.1")
        other = await register("198.51.100.2")
        now = clock.now()
        if kind == "request":
            server._requests[uuid4()] = AuthorizationRequest(
                id=uuid4(),
                client_id=busy,
                client_name="x",
                redirect_uri="https://example.com/cb",
                state=None,
                code_challenge="c",
                resource=server.root_resource(),
                scopes=(),
                expires_at=now + timedelta(minutes=5),
            )
        elif kind == "code":
            server._codes["h"] = AuthorizationCode(
                code_hash="h",
                client_id=busy,
                redirect_uri="https://example.com/cb",
                resource=server.root_resource(),
                scopes=(),
                workspace="default",
                user_id=uuid4(),
                user_handle="alice",
                code_challenge="c",
                expires_at=now + timedelta(minutes=5),
            )
        else:
            server._devices["h"] = DevicePending(
                device_hash="h",
                user_code="ABCD",
                client_id=busy,
                name="x",
                scopes=(),
                expires_at=now + timedelta(minutes=5),
            )
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_MAX", 2)
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_LOW_WATER", 1)
        fresh = await register("203.0.113.1")
        hub = _hub(app)
        found = [
            one.client_id
            for one in await hub.list_records(OAuthClient, RecordQuery())
            if one.source is OAuthClientSource.REGISTERED
        ]
        assert busy in found
        assert fresh in found
        assert other not in found


def test_a_client_document_redirect_uri_has_the_same_length_limit() -> None:
    from udl.people.oauth_server import _parse_document  # pyright: ignore[reportPrivateUsage]

    base = "https://example.com/"
    at_limit = base + "a" * (2048 - len(base))
    url = "https://example.com/client.json"

    def body(uri: str) -> bytes:
        return json.dumps(
            {
                "client_id": url,
                "client_name": "doc",
                "redirect_uris": [uri],
                "token_endpoint_auth_method": "none",
            }
        ).encode()

    headers = {"content-type": "application/json"}
    now = datetime.now(UTC)
    good = _parse_document(body(at_limit), url, headers, now)
    assert at_limit in good.redirect_uris
    with pytest.raises(OAuthFetchError):
        _parse_document(body(at_limit + "a"), url, headers, now)


@pytest.mark.parametrize(
    ("methods", "accepted"),
    [
        ({}, True),
        ({"token_endpoint_auth_method": "none"}, True),
        ({"token_endpoint_auth_method": "private_key_jwt"}, False),
        ({"token_endpoint_auth_methods_supported": ["private_key_jwt", "none"]}, True),
        ({"token_endpoint_auth_methods_supported": ["private_key_jwt"]}, False),
        ({"token_endpoint_auth_methods_supported": []}, False),
        # The list says what the client can do; the single method is only its preference.
        (
            {
                "token_endpoint_auth_method": "private_key_jwt",
                "token_endpoint_auth_methods_supported": ["none", "private_key_jwt"],
            },
            True,
        ),
        (
            {
                "token_endpoint_auth_method": "none",
                "token_endpoint_auth_methods_supported": ["private_key_jwt"],
            },
            False,
        ),
    ],
)
def test_a_client_document_must_offer_the_public_client_method(
    methods: dict[str, object], accepted: bool
) -> None:
    from udl.people.oauth_server import _parse_document  # pyright: ignore[reportPrivateUsage]

    url = "https://example.com/client.json"
    body = json.dumps(
        {
            "client_id": url,
            "client_name": "doc",
            "redirect_uris": ["https://example.com/callback"],
            **methods,
        }
    ).encode()
    headers = {"content-type": "application/json"}

    if accepted:
        assert _parse_document(body, url, headers, datetime.now(UTC)).name == "doc"
    else:
        with pytest.raises(OAuthFetchError, match="Only public clients"):
            _parse_document(body, url, headers, datetime.now(UTC))


async def test_after_a_restart_the_oldest_registered_client_is_evicted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.people.oauth_server import OAuthServer

    async with hub_client(tmp_path) as (_client, clock, app):
        hub = _hub(app)
        server = app.state.oauth_server
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_MAX", 10)
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_LOW_WATER", 5)

        async def register(on: OAuthServer, address: str) -> str:
            answer = await on.register_client(
                {"client_name": "x", "redirect_uris": ["https://example.com/cb"]},
                address=address,
            )
            return str(answer["client_id"])

        old = await register(server, "198.51.100.1")
        await clock.advance(timedelta(seconds=1))
        newer = await register(server, "198.51.100.2")
        restarted = OAuthServer(hub, app.state.settings, clock=clock)
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_MAX", 2)
        monkeypatch.setattr("udl.people.oauth_server.REGISTERED_LOW_WATER", 2)
        fresh = await register(restarted, "203.0.113.1")
        found = [
            one.client_id
            for one in await hub.list_records(OAuthClient, RecordQuery())
            if one.source is OAuthClientSource.REGISTERED
        ]
        assert old not in found
        assert newer in found
        assert fresh in found


async def test_forget_client_drops_its_address_and_open_entries(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (_client, _clock, app):
        server = app.state.oauth_server
        assert server is not None
        kept = "udl_oc_kept"
        gone = "udl_oc_gone"
        server._client_addresses[kept] = "198.51.100.1"
        server._client_addresses[gone] = "203.0.113.1"
        now = datetime.now(UTC)
        server._requests = {
            uuid4(): AuthorizationRequest(
                id=uuid4(),
                client_id=gone,
                client_name="x",
                redirect_uri="https://example.com/cb",
                state=None,
                code_challenge="x",
                resource="https://example.com/mcp",
                scopes=(),
                expires_at=now,
            ),
            uuid4(): AuthorizationRequest(
                id=uuid4(),
                client_id=kept,
                client_name="x",
                redirect_uri="https://example.com/cb",
                state=None,
                code_challenge="x",
                resource="https://example.com/mcp",
                scopes=(),
                expires_at=now,
            ),
        }
        server._codes = {
            "gone": AuthorizationCode(
                code_hash="gone",
                client_id=gone,
                redirect_uri="https://example.com/cb",
                resource="https://example.com/mcp",
                scopes=(),
                workspace="demo",
                user_id=uuid4(),
                user_handle="alice",
                code_challenge="x",
                expires_at=now,
            ),
            "kept": AuthorizationCode(
                code_hash="kept",
                client_id=kept,
                redirect_uri="https://example.com/cb",
                resource="https://example.com/mcp",
                scopes=(),
                workspace="demo",
                user_id=uuid4(),
                user_handle="alice",
                code_challenge="x",
                expires_at=now,
            ),
        }
        server._devices = {
            "gone": DevicePending(
                device_hash="gone",
                user_code="AAAA",
                client_id=gone,
                name="x",
                scopes=(),
                expires_at=now,
            ),
            "kept": DevicePending(
                device_hash="kept",
                user_code="BBBB",
                client_id=kept,
                name="x",
                scopes=(),
                expires_at=now,
            ),
        }
        server._device_codes = {"AAAA": "gone", "BBBB": "kept"}
        server.forget_client(gone)
        assert gone not in server._client_addresses
        assert kept in server._client_addresses
        assert [one.client_id for one in server._requests.values()] == [kept]
        assert list(server._codes) == ["kept"]
        assert list(server._devices) == ["kept"]
        assert server._device_codes == {"BBBB": "kept"}
