"""
--------------------------
- test_principals_hub.py -
--------------------------

Who a caller is on a hub (32.6): every credential kind reaches the API, /mcp, /w/<name>/mcp
and the web UI's own routes as one principal, or is refused. On a hub no credential is never
the owner; a person's role is read from the membership at each request; two credentials that
disagree are refused; and current_principal does not leak from one request to the next.
"""

# System Imports
import secrets
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

# Package Imports
import httpx
import pytest
from fastapi import FastAPI, Request
from pydantic import SecretStr

# Local Imports
from support.api import BASE_URL
from support.clock import FakeClock
from support.interfaces import Harness
from udl.config import APISettings, WebSettings
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.interfaces.web.sessions import SESSION_COOKIE
from udl.people.principals import OWNER, PrincipalKind, current_principal
from udl.people.records import AccessToken, Membership, Role, User, UserStatus
from udl.people.sessions import PersonSessions
from udl.people.tokens import AccessTokens
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.agents import AgentRole
from udl.plugins.apps.orch.records import Agent as AgentRecord
from udl.plugins.apps.orch.records import AgentRecords, Chat, ChatTokenRecords
from udl.plugins.apps.orch.tokens import ROLE_OPERATIONS, issue_token
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import DATABASES

KEY = "s3cret"
ORIGIN = "http://localhost:8765"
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


def hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
            "public_url": ORIGIN,
        }
    )


async def add_user(
    hub: DBManager,
    handle: str,
    *,
    hub_admin: bool = False,
    status: UserStatus = UserStatus.ACTIVE,
    role: Role = Role.MEMBER,
    workspace: str = "default",
) -> User:
    user = await hub.upsert_record(
        User(
            handle=handle,
            display_name=handle.title(),
            email=f"{handle}@example.com",
            status=status,
            hub_admin=hub_admin,
        )
    )
    await hub.upsert_record(Membership(user=handle, workspace=workspace, role=role))
    return user


@asynccontextmanager
async def hub_client(
    tmp_path: Path,
    *,
    api_key: str | None = KEY,
) -> AsyncGenerator[tuple[httpx.AsyncClient, DBManager, Harness, FakeClock, FastAPI]]:
    clock = FakeClock()
    api = APISettings(api_key=SecretStr(api_key)) if api_key is not None else APISettings()
    harness = Harness(
        tmp_path,
        clock=clock,
        api=api,
        hub=hub_settings(tmp_path),
        web=WebSettings(enabled=True),
    )
    harness.registry.register(DATABASES, SQLitePlugin)
    app = create_app(harness.settings, make_service=harness.service)

    @app.get("/_whoami")
    async def whoami(request: Request) -> dict[str, Any]:
        principal = current_principal.get()
        if principal is None:
            return {"none": True}
        return {
            "kind": str(principal.kind),
            "name": principal.name,
            "role": principal.role,
            "workspace": principal.workspace,
            "via": str(principal.via) if principal.via is not None else None,
            "credential": principal.credential,
            "scopes": sorted(principal.scopes) if principal.scopes is not None else None,
            "on_behalf_of": (
                str(principal.on_behalf_of.kind) if principal.on_behalf_of is not None else None
            ),
        }

    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        hub = app.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="default"))
        yield client, hub, harness, clock, app


async def token_for(
    hub: DBManager,
    handle: str,
    *,
    scopes: tuple[str, ...] = ("read", "write"),
    workspaces: list[str] | None = None,
) -> str:
    issued = await AccessTokens(hub).issue(handle, "test", scopes=scopes, workspaces=workspaces)
    return issued.token


async def test_a_hub_without_an_api_key_answers_no_one_as_owner(tmp_path: Path) -> None:
    async with hub_client(tmp_path, api_key=None) as (client, hub, _harness, _clock, _app):
        await add_user(hub, "alice", hub_admin=True, role=Role.OWNER)
        for headers in ({}, {"X-API-Key": "anything"}, {"Authorization": "Bearer anything"}):
            assert (await client.get("/status", headers=headers)).status_code == 401
            assert (await client.get("/ui/generated.json", headers=headers)).status_code == 401
            assert (
                await client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
            ).status_code == 401
            assert (
                await client.post(
                    "/w/default/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers}
                )
            ).status_code == 401


async def test_a_standalone_without_a_key_is_still_the_owner(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.registry.register(DATABASES, SQLitePlugin)
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        assert (await client.get("/status")).status_code == 200
        for headers in (
            {"Authorization": "Bearer unknown"},
            {"Authorization": "Basic abc"},
            {"X-API-Key": "unknown"},
        ):
            assert (await client.get("/status", headers=headers)).status_code == 200, headers
        for token in ("udl_agent_unknown", "udl_chat_unknown"):
            assert (
                await client.get("/status", headers={"Authorization": f"Bearer {token}"})
            ).status_code == 401, token


async def test_a_personal_token_is_its_user_with_role_and_scopes(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        await add_user(hub, "alice", hub_admin=True, role=Role.ADMIN)
        token = await token_for(hub, "alice", scopes=("read", "admin"))
        headers = {"Authorization": f"Bearer {token}"}
        who = await client.get("/_whoami", headers=headers)
        assert who.status_code == 200, who.text
        assert who.json() == {
            "kind": "user",
            "name": "alice",
            "role": "admin",
            "workspace": "default",
            "via": "api",
            "credential": token[:16],
            "scopes": ["admin", "read"],
            "on_behalf_of": None,
        }
        assert (await client.get("/status", headers=headers)).status_code == 200
        assert (await client.get("/ui/generated.json", headers=headers)).status_code == 200
        assert (
            await client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
        ).status_code == 200
        assert (
            await client.post("/w/default/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
        ).status_code == 200
        [stored] = await hub.list_records(AccessToken, RecordQuery())
        assert stored.last_used_at is not None


async def test_a_plain_users_token_reaches_only_people_routes_until_policy(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        await add_user(hub, "bob", hub_admin=False, role=Role.MEMBER)
        token = await token_for(hub, "bob")
        headers = {"Authorization": f"Bearer {token}"}
        assert (await client.get("/_whoami", headers=headers)).status_code == 403
        assert (await client.get("/ui/generated.json", headers=headers)).status_code == 403
        assert (
            await client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
        ).status_code == 403


async def test_a_role_changed_between_requests_counts_at_once(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        await add_user(hub, "alice", hub_admin=True, role=Role.ADMIN)
        token = await token_for(hub, "alice")
        headers = {"Authorization": f"Bearer {token}"}
        assert (await client.get("/_whoami", headers=headers)).json()["role"] == "admin"
        [membership] = await hub.list_records(Membership, RecordQuery(where={"user": "alice"}))
        await hub.upsert_record(membership.model_copy(update={"role": Role.MEMBER}))
        assert (await client.get("/_whoami", headers=headers)).json()["role"] == "member"


async def test_two_credentials_that_disagree_are_refused(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        alice = await add_user(hub, "alice", hub_admin=True, role=Role.OWNER)
        await add_user(hub, "bob", hub_admin=True, role=Role.OWNER)
        alice_token = await token_for(hub, "alice")
        bob_token = await token_for(hub, "bob")
        alice_session = await PersonSessions(hub).sign_in(alice)
        cookie = {"Cookie": f"{SESSION_COOKIE}={alice_session}"}
        assert (
            await client.get("/status", headers={**cookie, "Authorization": f"Bearer {bob_token}"})
        ).status_code == 401
        assert (
            await client.get(
                "/status", headers={**cookie, "Authorization": f"Bearer {alice_token}"}
            )
        ).status_code == 200
        assert (
            await client.get(
                "/status",
                headers={"Authorization": f"Bearer {alice_token}", "X-API-Key": bob_token},
            )
        ).status_code == 401
        assert (
            await client.get(
                "/status",
                headers={"Authorization": f"Bearer {alice_token}", "X-API-Key": "wrong"},
            )
        ).status_code == 401


async def test_revoked_expired_unknown_malformed_and_disabled_are_refused(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        user = await add_user(hub, "alice", hub_admin=True, role=Role.OWNER)
        issued = await AccessTokens(hub, clock=clock).issue("alice", "short", scopes=["read"])
        headers = {"Authorization": f"Bearer {issued.token}"}
        assert (await client.get("/status", headers=headers)).status_code == 200
        await AccessTokens(hub).revoke(issued.access_token.id)
        assert (await client.get("/status", headers=headers)).status_code == 401
        expired = await AccessTokens(hub, clock=clock).issue("alice", "expires", scopes=["read"])
        await clock.advance(timedelta(days=91))
        assert (
            await client.get("/status", headers={"Authorization": f"Bearer {expired.token}"})
        ).status_code == 401
        for bad in (
            {"Authorization": "Bearer udl_pat_unknown"},
            {"Authorization": "Bearer udl_agent_unknown"},
            {"Authorization": "Bearer"},
            {"Authorization": "Basic abc"},
            {"X-API-Key": "wrong"},
        ):
            assert (await client.get("/status", headers=bad)).status_code == 401, bad
        session_token = await PersonSessions(hub, clock=clock).sign_in(user)
        token = await AccessTokens(hub, clock=clock).issue("alice", "disabled", scopes=["read"])
        cookie = {"Cookie": f"{SESSION_COOKIE}={session_token}"}
        assert (await client.get("/_whoami", headers=cookie)).status_code == 200
        await hub.upsert_record(user.model_copy(update={"status": UserStatus.DISABLED}))
        assert (await client.get("/_whoami", headers=cookie)).status_code == 401
        assert (
            await client.get("/status", headers={"Authorization": f"Bearer {token.token}"})
        ).status_code == 401


async def test_an_agent_token_is_its_own_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(ROLE_OPERATIONS, AgentRole.IMPLEMENTER, frozenset({"get_status"}))
    async with hub_client(tmp_path) as (client, hub, harness, _clock, app):
        await add_user(hub, "alice", hub_admin=True, role=Role.OWNER)
        services = app.state.workspace_services
        assert services is not None
        ws = await services.get("default")
        agents = AgentRecords(AppRecords(ws.db))
        await agents.save_agent(
            AgentRecord.model_validate({"name": "fake-a", "title": "Fake A", "runner": "fake"})
        )
        agent_token = await issue_token(ws, "fake-a")
        headers = {"Authorization": f"Bearer {agent_token}"}
        who = await client.get("/_whoami", headers=headers)
        assert who.status_code == 200, who.text
        assert who.json()["kind"] == "agent"
        assert who.json()["name"] == "fake-a"
        assert who.json()["role"] == "implementer"
        assert who.json()["on_behalf_of"] == "owner"
        assert who.json()["via"] == "api"
        assert (await client.get("/status", headers=headers)).status_code == 200
        assert (await client.get("/ui/generated.json", headers=headers)).status_code == 200
        assert (
            await client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
        ).status_code == 200
        assert harness is not None


async def test_current_principal_is_not_left_over_from_the_request_before(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        await add_user(hub, "alice", hub_admin=True, role=Role.OWNER)
        token = await token_for(hub, "alice")
        response = await client.get("/status", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
        assert current_principal.get() is None
        refused = await client.get("/status", headers={"Authorization": "Bearer wrong"})
        assert refused.status_code == 401
        assert current_principal.get() is None
        assert OWNER.kind is PrincipalKind.OWNER


async def test_a_read_token_cannot_change_things_through_the_api_or_mcp(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        await add_user(hub, "alice", hub_admin=True, role=Role.ADMIN)
        token = await token_for(hub, "alice", scopes=("read",))
        headers = {"Authorization": f"Bearer {token}"}
        assert (
            await client.post("/hub/workspaces", json={"name": "made-by-read"}, headers=headers)
        ).status_code == 403
        assert (
            await client.post("/orch/projects", json={"name": "p1"}, headers=headers)
        ).status_code == 403
        call = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "orch_set_project", "arguments": {"request": {"name": "p2"}}},
        }
        answer = await client.post("/mcp", json=call, headers={**MCP_HEADERS, **headers})
        assert answer.status_code == 200
        assert "not allowed" in answer.text.lower() or "needs a token" in answer.text.lower()
        assert (await client.get("/status", headers=headers)).status_code == 200
        assert app is not None


async def test_account_and_sign_in_routes_refuse_tokens(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        await add_user(hub, "alice", hub_admin=True, role=Role.ADMIN)
        await add_user(hub, "bob", hub_admin=False, role=Role.MEMBER)
        for handle in ("alice", "bob"):
            token = await token_for(hub, handle, scopes=("read", "write", "admin"))
            headers = {"Authorization": f"Bearer {token}"}
            for method, path, body in (
                ("POST", "/auth/passkeys/register/options", {"user": handle}),
                ("POST", "/auth/account/tokens", {"name": "x", "scopes": ["admin"]}),
                ("GET", "/auth/account", None),
                ("POST", "/session", {"api_key": KEY}),
                ("DELETE", "/session", None),
                ("POST", "/web/pairing", {}),
            ):
                answer = await client.request(method, path, json=body, headers=headers)
                assert answer.status_code == 403, (handle, method, path, answer.status_code)


async def test_pairing_and_paired_browsers_are_the_owners_alone(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        await add_user(hub, "alice", hub_admin=True, role=Role.ADMIN)
        token = await token_for(hub, "alice", scopes=("read", "admin"))
        headers = {"Authorization": f"Bearer {token}"}
        assert (await client.post("/web/pairing", json={}, headers=headers)).status_code == 403
        assert (await client.get("/web/browsers", headers=headers)).status_code == 403
        owner = await client.post("/web/pairing", json={}, headers={"X-API-Key": KEY})
        assert owner.status_code == 200, owner.text


async def test_basic_authorization_is_ignored_beside_a_session(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        await add_user(hub, "alice", hub_admin=True, role=Role.OWNER)
        signed = await client.post("/session", json={"api_key": KEY})
        assert signed.status_code == 204, signed.text
        token = None
        for header in signed.headers.get_list("set-cookie"):
            if header.startswith(f"{SESSION_COOKIE}="):
                token = header.split(";", 1)[0].split("=", 1)[1]
        assert token is not None
        cookie = {"Cookie": f"{SESSION_COOKIE}={token}"}
        answer = await client.get(
            "/_whoami", headers={**cookie, "Authorization": "Basic dXNlcjpwdw=="}
        )
        assert answer.status_code == 200, answer.text
        assert answer.json()["kind"] == "owner"
        keyed = await client.get(
            "/_whoami", headers={"X-API-Key": KEY, "Authorization": "Basic dXNlcjpwdw=="}
        )
        assert keyed.status_code == 200, keyed.text
        assert keyed.json()["kind"] == "owner"


async def test_a_chat_token_is_its_own_caller(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        await add_user(hub, "alice", hub_admin=True, role=Role.OWNER)
        services = app.state.workspace_services
        assert services is not None
        ws = await services.get("default")
        records = AppRecords(ws.db)
        chat = await records.save(
            Chat.model_validate({"owner": "human:alice", "runner": "fake", "title": "A chat"})
        )
        token = f"udl_chat_{secrets.token_urlsafe(24)}"
        await ChatTokenRecords(records).issue(chat, token)
        headers = {"Authorization": f"Bearer {token}"}
        who = await client.get("/_whoami", headers=headers)
        assert who.status_code == 200, who.text
        assert who.json()["kind"] == "chat"
        assert who.json()["name"] == "human:alice"
        assert who.json()["scopes"] is None


async def test_the_owners_paired_browser_on_a_hub_is_the_owner(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        await add_user(hub, "alice", hub_admin=True, role=Role.OWNER)
        pairing = await client.post("/web/pairing", json={}, headers={"X-API-Key": KEY})
        assert pairing.status_code == 200, pairing.text
        link = pairing.json()["links"][0]
        code = link.split("#", 1)[1]
        signed = await client.post("/session", json={"pairing": code})
        assert signed.status_code == 204, signed.text
        token = None
        for header in signed.headers.get_list("set-cookie"):
            if header.startswith(f"{SESSION_COOKIE}="):
                token = header.split(";", 1)[0].split("=", 1)[1]
        assert token is not None
        who = await client.get("/_whoami", headers={"Cookie": f"{SESSION_COOKIE}={token}"})
        assert who.status_code == 200, who.text
        assert who.json()["kind"] == "owner"
        assert who.json()["workspace"] == "default"
        assert who.json()["scopes"] is None
