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
import asyncio
import copy
import inspect
import re
import secrets
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

# Package Imports
import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.routing import APIRoute
from mcp.server.context import ServerRequestContext
from mcp.server.mcpserver import Context
from mcp.server.session import ServerSession
from pydantic import BaseModel, SecretStr
from starlette.requests import Request as StarletteRequest
from starlette.types import Message

# Local Imports
from support.api import BASE_URL
from support.clock import T0, FakeClock
from support.interfaces import Harness
from udl.config import APISettings, WebSettings
from udl.core.operations import Caller, Operation, OperationRegistry, operations
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import DoesNotExist, NotAllowed, Unauthorized
from udl.hub.config import HubSettings
from udl.hub.operations import HubOperations, hub_operations
from udl.hub.records import Workspace
from udl.interfaces import adapters
from udl.interfaces.api.app import create_app
from udl.interfaces.mcp.server import _as_caller  # pyright: ignore[reportPrivateUsage]
from udl.interfaces.web.sessions import (
    SESSION_COOKIE,
    _header_principal,  # pyright: ignore[reportPrivateUsage]
    _is_mcp_path,  # pyright: ignore[reportPrivateUsage]
    _token_route_allowed,  # pyright: ignore[reportPrivateUsage]
)
from udl.people.permissions import AREAS, BUILT_IN_ROLES
from udl.people.policy import Statement
from udl.people.principals import OWNER, Principal, PrincipalKind, current_principal
from udl.people.records import AccessToken, Membership, ProjectRole, Role, User, UserStatus
from udl.people.sessions import PersonSessions
from udl.people.tokens import AccessTokens
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import Agent as AgentRecord
from udl.plugins.apps.orch.records import (
    AgentRecords,
    AgentSession,
    AgentTokenRecords,
    Chat,
    ChatTokenRecords,
    Feature,
    HumanAction,
    Project,
    ProjectMember,
    SessionRecords,
    Task,
)
from udl.plugins.apps.orch.tokens import issue_token
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.downloaders.ytdlp import YtDlpDownloader
from udl.plugins.registry import APPS, DATABASES, DOWNLOADERS
from udl.plugins.runners.base import SessionRef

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


def hub_settings(tmp_path: Path, *, local: bool = False) -> HubSettings:
    data: dict[str, Any] = {
        "enabled": True,
        "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
        "public_url": ORIGIN,
    }
    if local:
        data["workspaces"] = {"default": {"local": True}}
    return HubSettings.model_validate(data)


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
    orch: bool = False,
    local: bool = False,
) -> AsyncGenerator[tuple[httpx.AsyncClient, DBManager, Harness, FakeClock, FastAPI]]:
    clock = FakeClock()
    api = APISettings(api_key=SecretStr(api_key)) if api_key is not None else APISettings()
    harness = Harness(
        tmp_path,
        clock=clock,
        api=api,
        hub=hub_settings(tmp_path, local=local),
        web=WebSettings(enabled=True),
    )
    harness.registry.register(DATABASES, SQLitePlugin)
    if local:
        harness.registry.register(DOWNLOADERS, YtDlpDownloader)
    if orch:
        harness.registry.register(APPS, Orch)
    app = create_app(harness.settings, make_service=harness.service)

    @app.get("/_whoami", operation_id="whoami_test")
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


def all_operations(app: FastAPI) -> dict[str, Operation]:
    """Every operation the app serves: core, plugin and hub."""
    found = dict(operations())
    registry: OperationRegistry = app.state.service.operations
    found.update({op.name: op for op in registry})
    found.update(hub_operations())
    return found


def http_routes(app: FastAPI) -> list[tuple[str, str, str | None]]:
    """Every HTTP route of the app as (method, path, operation_id), flattened and without HEAD."""
    found: set[tuple[str, str, str | None]] = set()
    for route in app.router.routes:
        inner = getattr(route, "original_router", None)
        routes = inner.routes if inner is not None else [route]
        for one in routes:
            methods = getattr(one, "methods", None)
            if not methods:
                continue
            path = getattr(one, "path", None)
            if not isinstance(path, str):
                continue
            response_class = getattr(one, "response_class", None)
            if getattr(response_class, "__name__", "") == "EventSourceResponse":
                continue  # (a stream never ends; streams are tested separately)
            op_id = getattr(one, "operation_id", None)
            for method in methods:
                if method in ("HEAD", "OPTIONS"):
                    continue
                found.add((method, path, op_id if isinstance(op_id, str) else None))
    return sorted(found)


def stream_routes(app: FastAPI) -> list[str]:
    """The server-sent-events stream paths of the app."""
    found: set[str] = set()
    for route in app.router.routes:
        inner = getattr(route, "original_router", None)
        routes = inner.routes if inner is not None else [route]
        for one in routes:
            response_class = getattr(one, "response_class", None)
            path = getattr(one, "path", None)
            if getattr(response_class, "__name__", "") == "EventSourceResponse" and isinstance(
                path, str
            ):
                found.add(path)
    return sorted(found)


def filled_path(path: str) -> str:
    """`path` with its placeholders replaced by values that parse as UUIDs or plain names."""
    uuid_like = {
        "id",
        "token_id",
        "session_id",
        "credential_id",
        "agent_id",
        "task_id",
        "project_id",
        "invite_id",
        "grant_id",
        "rule_id",
    }

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name == "workspace":
            return "default"
        if name == "user":
            return "xx"
        if name == "seq":
            return "1"
        if name == "member":
            return "user:xx"
        if name in uuid_like:
            return "00000000-0000-0000-0000-000000000001"
        return "x"

    return re.sub(r"{([^}:]+)(?::[^}]+)?}", replace, path)


ROUTE_CALLS: dict[tuple[str, str], dict[str, Any]] = {
    ("POST", "/hub/workspaces/{name}/rename"): {"json": {"new_name": "renamed"}},
    ("DELETE", "/hub/workspaces/{name}"): {"params": {"confirm": "x"}},
    ("POST", "/accounts"): {"json": {"integration": "gmail", "name": "work"}},
    ("POST", "/chains/import"): {"json": {"yaml": ""}},
    ("POST", "/groups/{name}/members"): {"json": {"member": "user:xx"}},
    ("POST", "/chains/suggest"): {"json": {"url": "https://example.com"}},
    ("POST", "/chains/test"): {"json": {"url": "https://example.com", "chain": "video@src"}},
    ("POST", "/databases/sync"): {"json": {"source": "a", "targets": ["b"]}},
    ("POST", "/downloads"): {"json": {"urls": ["https://example.com"]}},
    ("POST", "/events"): {"json": {"type": "custom.test"}},
    ("POST", "/fetches"): {"json": {"urls": ["https://example.com"]}},
    ("DELETE", "/hub/invites/{invite_id}"): {"params": {"workspace": "default"}},
    ("DELETE", "/hub/members/{user}"): {"params": {"workspace": "default"}},
    ("DELETE", "/hub/oauth/clients"): {"params": {"client_id": "x"}},
    ("PATCH", "/hub/oauth/clients"): {"json": {"client_id": "x", "approved": True}},
    ("PATCH", "/accounts/{account}"): {"json": {"enabled": True}},
    ("GET", "/hub/invites"): {"params": {"workspace": "default"}},
    ("POST", "/hub/invites"): {"json": {"workspace": "default", "email": "x@example.com"}},
    ("POST", "/hub/sign-in-locks/reset"): {"json": {"user": "alice"}},
    ("POST", "/hub/audit"): {"json": {"enabled": True}},
    ("POST", "/hub/tokens"): {"json": {"name": "x", "scopes": ["read"]}},
    ("POST", "/hub/workspaces"): {"json": {"name": "x"}},
    ("POST", "/hub/workspaces/import"): {"json": {"file": "/work/x.sqlite", "name": "x"}},
    ("POST", "/hub/workspaces/{name}/export"): {"json": {"file": "/work/x.sqlite"}},
    ("PUT", "/hub/members/{user}"): {"json": {"workspace": "default", "role": "member"}},
    ("PUT", "/hub/users/{user}/hub-admin"): {"json": {"hub_admin": True}},
    ("POST", "/probe"): {"json": {"url": "https://example.com"}},
    ("POST", "/schedules/preview"): {"json": {"spec": "every 15m"}},
    ("PUT", "/actions/{name}"): {"json": {"plugin": "script"}},
    ("POST", "/bindings"): {"json": {"subject": "user:xx", "role": "member"}},
    ("DELETE", "/bindings"): {"params": {"subject": "user:xx", "role": "member"}},
    ("PUT", "/rules"): {
        "json": {
            "subject": "user:xx",
            "statement": {"effect": "allow", "permissions": ["*.read"], "resources": ["workspace"]},
        }
    },
    ("PUT", "/ai/providers"): {"json": {"name": "x", "plugin": "openrouter"}},
    ("PUT", "/hosts"): {
        "json": {
            "host": {
                "name": "other",
                "transport": "ssh",
                "ssh": "other",
                "work_dir": "/work",
            }
        }
    },
    ("PUT", "/schedules/{name}"): {"json": {"cron": "0 8 * * *"}},
    ("PUT", "/secrets/onepassword"): {"json": {"token": "x"}},
    ("PUT", "/sites/{key}/chain"): {"json": {"chain": "video@src"}},
    ("PUT", "/sites/{key}/strategies"): {"json": {"tool": "http"}},
    ("PUT", "/subscriptions/{name}"): {"json": {"events": ["custom.test"], "actions": ["a"]}},
}


async def call_route(
    client: httpx.AsyncClient, method: str, path: str, headers: dict[str, str]
) -> httpx.Response:
    kwargs: dict[str, Any] = {}
    if method in ("POST", "PUT", "PATCH"):
        kwargs["json"] = {}
    kwargs.update(ROUTE_CALLS.get((method, path), {}))
    return await client.request(method, filled_path(path), headers=headers, **kwargs)


async def mcp_session(client: httpx.AsyncClient, headers: dict[str, str]) -> dict[str, str]:
    init = await client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
    assert init.status_code == 200, init.text
    session_id = init.headers.get("mcp-session-id")
    assert session_id is not None
    return {**headers, "mcp-session-id": session_id}


async def call_mcp_tool(
    client: httpx.AsyncClient, headers: dict[str, str], name: str, arguments: dict[str, Any]
) -> httpx.Response:
    call = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    return await client.post("/mcp", json=call, headers={**MCP_HEADERS, **headers})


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
        assert (await client.get("/ui/generated.json", headers=headers)).status_code == 403
        assert (
            await client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
        ).status_code == 200
        assert (
            await client.post("/w/default/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
        ).status_code == 200
        [stored] = await hub.list_records(AccessToken, RecordQuery())
        assert stored.last_used_at is not None


async def test_a_member_token_reaches_their_workspace_routes_and_mcp(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        await add_user(hub, "bob", hub_admin=False, role=Role.MEMBER)
        token = await token_for(hub, "bob")
        headers = {"Authorization": f"Bearer {token}"}
        who = await client.get("/_whoami", headers=headers)
        assert who.status_code == 200, who.text
        assert who.json()["role"] == "member"
        assert (await client.get("/ui/generated.json", headers=headers)).status_code == 403
        assert (
            await client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
        ).status_code == 200


async def test_a_read_only_member_token_reaches_their_workspace_routes_and_mcp(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        await add_user(hub, "bob", hub_admin=False, role=Role.MEMBER)
        token = await token_for(hub, "bob", scopes=("read",))
        headers = {"Authorization": f"Bearer {token}"}
        who = await client.get("/_whoami", headers=headers)
        assert who.status_code == 200, who.text
        assert who.json()["role"] == "member"
        assert (await client.get("/ui/generated.json", headers=headers)).status_code == 403
        assert (
            await client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
        ).status_code == 200


async def test_a_guest_personal_token_reaches_the_api_but_not_the_mcp_address(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        await add_user(hub, "gina", hub_admin=False, role=Role.GUEST)
        token = await token_for(hub, "gina", scopes=("read",))
        headers = {"Authorization": f"Bearer {token}"}
        who = await client.get("/_whoami", headers=headers)
        assert who.status_code == 200, who.text
        assert who.json()["name"] == "gina"
        for path in ("/mcp", "/w/default/mcp"):
            refused = await client.post(path, json=INITIALIZE, headers={**MCP_HEADERS, **headers})
            assert refused.status_code == 403, refused.text
            assert "mcp.connect" in refused.text
            assert "admin" in refused.text.lower()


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
        alice_session = await PersonSessions(hub).sign_in(alice, signed_in_with="password")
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
        expired = await AccessTokens(hub, clock=clock).issue(
            "alice",
            "expires",
            scopes=["read"],
            expires_at=clock.now() + timedelta(hours=1),
        )
        await clock.jump(timedelta(minutes=61))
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
        session_token = await PersonSessions(hub, clock=clock).sign_in(
            user, signed_in_with="password"
        )
        token = await AccessTokens(hub, clock=clock).issue("alice", "disabled", scopes=["read"])
        cookie = {"Cookie": f"{SESSION_COOKIE}={session_token}"}
        assert (await client.get("/_whoami", headers=cookie)).status_code == 200
        await hub.upsert_record(user.model_copy(update={"status": UserStatus.DISABLED}))
        assert (await client.get("/_whoami", headers=cookie)).status_code == 401
        assert (
            await client.get("/status", headers={"Authorization": f"Bearer {token.token}"})
        ).status_code == 401


async def test_a_long_jump_with_the_hubs_services_running_is_quick(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (_client, _hub, _harness, clock, _app):
        await clock.asleep(1)
        async with asyncio.timeout(30):
            await clock.jump(timedelta(days=91))
        assert clock.now() > T0 + timedelta(days=90)


async def test_an_agent_token_is_its_own_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        BUILT_IN_ROLES,
        "agent-worker",
        (Statement(effect="allow", permissions=("automations.read",)),),
    )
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
        [stored] = await AgentTokenRecords(AppRecords(ws.db)).for_agent("fake-a")
        headers = {"Authorization": f"Bearer {agent_token}"}
        who = await client.get("/_whoami", headers=headers)
        assert who.status_code == 200, who.text
        assert who.json()["kind"] == "agent"
        assert who.json()["name"] == "fake-a"
        assert who.json()["role"] == "implementer"
        assert who.json()["on_behalf_of"] == "owner"
        assert who.json()["via"] == "api"
        assert who.json()["credential"] == str(stored.id)
        assert (await client.get("/status", headers=headers)).status_code == 200
        assert (await client.get("/ui/generated.json", headers=headers)).status_code == 403
        assert (
            await client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
        ).status_code == 200
        assert harness is not None


async def test_a_hub_without_an_api_key_accepts_an_agent_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        BUILT_IN_ROLES,
        "agent-worker",
        (Statement(effect="allow", permissions=("automations.read",)),),
    )
    async with hub_client(tmp_path, api_key=None, orch=True) as (
        client,
        hub,
        _harness,
        _clock,
        app,
    ):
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
        assert (await client.get("/status", headers=headers)).status_code == 200
        assert (await client.get("/status")).status_code == 401
        assert (
            await client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
        ).status_code == 200
        assert (await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)).status_code == 401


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
            await client.post(
                "/downloads", json={"urls": ["https://example.com/file"]}, headers=headers
            )
        ).status_code == 403
        session = await mcp_session(client, headers)
        answer = await call_mcp_tool(client, session, "solve_challenges", {})
        assert answer.status_code == 200
        assert "not allowed" in answer.text.lower() or "needs a token" in answer.text.lower()
        assert (await client.get("/status", headers=headers)).status_code == 200
        assert app is not None


async def test_a_hub_admin_read_token_answers_nothing_but_reads_on_every_route(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        await add_user(hub, "alice", hub_admin=True, role=Role.ADMIN)
        token = await token_for(hub, "alice", scopes=("read",))
        headers = {"Authorization": f"Bearer {token}"}
        ops = all_operations(app)
        routes = http_routes(app)
        assert len(routes) > 50
        for method, path, op_id in routes:
            if path in ("/mcp", "/w/{workspace}/mcp"):
                continue
            op = ops.get(op_id) if op_id is not None else None
            is_read = op.hints.read_only if op is not None else method in ("GET", "HEAD")
            answer = await call_route(client, method, path, headers)
            if not is_read:
                has_required = op is not None and any(
                    field.is_required() for field in op.request.model_fields.values()
                )
                allowed = answer.status_code == 403 or (answer.status_code == 422 and has_required)
                assert allowed, (
                    method,
                    path,
                    op_id,
                    answer.status_code,
                    answer.text,
                )


async def test_a_read_principal_is_refused_every_write_operation(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (_client, hub, _harness, _clock, app):
        user = await add_user(hub, "alice", hub_admin=True, role=Role.ADMIN)
        read = Principal(
            kind=PrincipalKind.USER,
            name="alice",
            user_id=user.id,
            hub_admin=True,
            role=str(Role.ADMIN),
            scopes=frozenset({"read"}),
        )
        service = app.state.service
        hub_ops = HubOperations(app.state.workspace_services)
        hub_table = hub_operations()
        checked = 0
        reset = current_principal.set(read)
        try:
            for op in [*service.operations, *hub_table.values()]:
                if op.hints.read_only:
                    continue
                call = (
                    hub_ops.call(op.name, op.request.model_construct())
                    if op.name in hub_table
                    else op.method(service, op.request.model_construct())
                )
                with pytest.raises(NotAllowed):
                    await call
                checked += 1
        finally:
            current_principal.reset(reset)
        assert checked > 20


async def test_streams_refuse_a_read_token_of_another_workspace(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        await hub.upsert_record(Workspace(name="other"))
        await add_user(hub, "alice", hub_admin=True, role=Role.ADMIN, workspace="other")
        other_token = await token_for(hub, "alice", scopes=("read",), workspaces=["other"])
        streams = stream_routes(app)
        assert len(streams) == 4
        for path in streams:
            answer = await asyncio.wait_for(
                client.get(filled_path(path), headers={"Authorization": f"Bearer {other_token}"}),
                timeout=5,
            )
            assert answer.status_code in {401, 403}, (path, answer.status_code, answer.text)


async def test_a_hub_admin_read_token_is_refused_every_mcp_write_tool(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        await add_user(hub, "alice", hub_admin=True, role=Role.ADMIN)
        token = await token_for(hub, "alice", scopes=("read",))
        headers = {"Authorization": f"Bearer {token}"}
        session = await mcp_session(client, headers)
        tools = [
            op
            for op in [*app.state.service.operations, *hub_operations().values()]
            if op.hints.mcp and not op.hints.browser_only
        ]
        assert len(tools) > 50
        for op in tools:
            if op.hints.read_only:
                continue
            answer = await call_mcp_tool(client, session, op.name, {})
            assert answer.status_code == 200, (op.name, answer.status_code, answer.text)
            text = answer.text.lower()
            assert '"iserror":true' in text or '"iserror": true' in text, (op.name, answer.text)
            if not any(field.is_required() for field in op.request.model_fields.values()):
                assert (
                    "needs a token" in text
                    or "only the server's owner" in text
                    or "not allowed" in text
                ), (op.name, answer.text)
        read = await call_mcp_tool(client, session, "get_status", {})
        assert read.status_code == 200, read.text
        assert "needs a token" not in read.text.lower()
        assert "not allowed" not in read.text.lower()


async def test_local_run_on_a_hub_limits_local_work_to_owners_and_admins(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path, local=True) as (client, hub, _harness, _clock, _app):
        member = await add_user(hub, "mem", hub_admin=False, role=Role.MEMBER)
        admin = await add_user(hub, "adm", hub_admin=False, role=Role.ADMIN)
        url = "https://example.com/a"

        async def both(user: User) -> list[dict[str, str]]:
            session = await PersonSessions(hub).sign_in(user, signed_in_with="password")
            token = await token_for(hub, user.handle, scopes=("read", "write"))
            return [
                {"Cookie": f"{SESSION_COOKIE}={session}", "X-UDL-CSRF": "1", "Origin": ORIGIN},
                {"Authorization": f"Bearer {token}"},
            ]

        local_calls = [
            ("POST", "/downloads", {"urls": [url], "tool": "http"}),
            ("POST", "/probe", {"url": url, "tool": "http"}),
            ("POST", "/fetches", {"urls": ["http://127.0.0.1:1/a"], "wait": False}),
            (
                "PUT",
                "/sites/example.com/strategies",
                {
                    "tool": "yt-dlp",
                    "options": {"params": {"postprocessors": [{"key": "Exec", "exec_cmd": "id"}]}},
                },
            ),
        ]

        for headers in await both(member):
            for method, path, body in local_calls:
                answer = await client.request(method, path, json=body, headers=headers)
                assert answer.status_code == 403, (method, path, answer.status_code, answer.text)
                assert "programs on the hub's machine" in answer.text
            plain = await client.put(
                "/sites/example.com/strategies",
                json={"tool": "yt-dlp", "options": {"format": "bv*+ba/b"}},
                headers=headers,
            )
            assert plain.status_code == 200, plain.text

        for headers in await both(admin):
            for method, path, body in local_calls:
                answer = await client.request(method, path, json=body, headers=headers)
                assert answer.status_code in (200, 202), (
                    method,
                    path,
                    answer.status_code,
                    answer.text,
                )
            plain = await client.put(
                "/sites/example.com/strategies",
                json={"tool": "yt-dlp", "options": {"format": "bv*+ba/b"}},
                headers=headers,
            )
            assert plain.status_code == 200, plain.text


async def test_each_role_reaches_what_its_permissions_allow_over_http(tmp_path: Path) -> None:
    async with hub_client(tmp_path, orch=True) as (client, hub, _harness, _clock, app):
        owner = await add_user(hub, "own", hub_admin=False, role=Role.OWNER)
        admin = await add_user(hub, "adm", hub_admin=False, role=Role.ADMIN)
        member = await add_user(hub, "mem", hub_admin=False, role=Role.MEMBER)
        guest_proj = await add_user(hub, "guestproj", hub_admin=False, role=Role.GUEST)
        guest_none = await add_user(hub, "guestnone", hub_admin=False, role=Role.GUEST)
        nomem = await hub.upsert_record(
            User(
                handle="nomem",
                display_name="Nomem",
                email="nomem@example.com",
                status=UserStatus.ACTIVE,
                hub_admin=False,
            )
        )
        records = AppRecords(app.state.service.db)
        await records.save(Project(name="udl", title="udl"))
        await records.save(ProjectMember(project="udl", user="guestproj", role=ProjectRole.GUEST))

        async def both(user: User) -> tuple[dict[str, str], dict[str, str]]:
            session = await PersonSessions(hub).sign_in(user, signed_in_with="password")
            token = await token_for(hub, user.handle, scopes=("read", "write", "admin"))
            return (
                {"Cookie": f"{SESSION_COOKIE}={session}", "X-UDL-CSRF": "1", "Origin": ORIGIN},
                {"Authorization": f"Bearer {token}"},
            )

        # (Workspace owners and admins reach workspace operations, never the hub's.)
        for user in (owner, admin):
            cookie, token = await both(user)
            for headers in (cookie, token):
                answer = await client.post("/plugins/orch/list_projects", json={}, headers=headers)
                assert answer.status_code == 200, (user.handle, answer.status_code, answer.text)
                refused = await client.post(
                    "/hub/workspaces", json={"name": "made"}, headers=headers
                )
                assert refused.status_code == 403, (user.handle, refused.status_code, refused.text)

        # (A member reads and writes in the workspace, but may not administer it.)
        cookie, token = await both(member)
        for headers in (cookie, token):
            answer = await client.post("/plugins/orch/list_projects", json={}, headers=headers)
            assert answer.status_code == 200, (answer.status_code, answer.text)
            refused = await client.post(
                "/plugins/orch/set_project",
                json={"name": "other", "title": "Other"},
                headers=headers,
            )
            assert refused.status_code == 403, (refused.status_code, refused.text)

        # (A guest with a project reads that project; a guest without one reaches no operation.)
        cookie, token = await both(guest_proj)
        for headers in (cookie, token):
            answer = await client.post("/plugins/orch/list_projects", json={}, headers=headers)
            assert answer.status_code == 200, (answer.status_code, answer.text)
            refused = await client.post("/plugins/orch/set_task", json={}, headers=headers)
            assert refused.status_code == 403, (refused.status_code, refused.text)

        cookie, token = await both(guest_none)
        assert (await client.get("/ui/generated.json", headers=cookie)).status_code == 200
        assert (await client.get("/ui/generated.json", headers=token)).status_code == 403
        for headers in (cookie, token):
            refused = await client.post("/plugins/orch/list_projects", json={}, headers=headers)
            assert refused.status_code == 403, (refused.status_code, refused.text)

        # (A person without a membership may use their account page and read the shell's
        # metadata with the browser's session, never an operation: the workspace they ask for
        # does not exist for them. A token does not reach the shell's pages at all.)
        cookie, token = await both(nomem)
        assert (await client.get("/auth/account", headers=cookie)).status_code == 200
        refused = await client.post("/plugins/orch/list_projects", json={}, headers=cookie)
        assert refused.status_code == 404, (refused.status_code, refused.text)
        assert (await client.get("/ui/generated.json", headers=cookie)).status_code == 200
        assert (await client.get("/ui/generated.json", headers=token)).status_code == 403
        refused = await client.post("/plugins/orch/list_projects", json={}, headers=token)
        assert refused.status_code == 404, (refused.status_code, refused.text)


async def test_two_users_each_see_only_their_own_inbox_over_http_and_mcp(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path, orch=True) as (client, hub, _harness, _clock, app):
        await add_user(hub, "alice", role=Role.MEMBER)
        await add_user(hub, "bob", role=Role.MEMBER)
        records = AppRecords(app.state.service.db)
        await records.save(Project(name="udl", title="udl"))
        await records.save(
            HumanAction(project="udl", key="A-1", title="Alice's", assignee="user:alice")
        )
        await records.save(
            HumanAction(project="udl", key="A-2", title="Bob's", assignee="user:bob")
        )
        for handle, mine, theirs in (("alice", "A-1", "A-2"), ("bob", "A-2", "A-1")):
            headers = {"Authorization": f"Bearer {await token_for(hub, handle)}"}
            answer = await client.post("/plugins/orch/inbox", json={"who": "me"}, headers=headers)
            assert answer.status_code == 200, answer.text
            assert [one["key"] for one in answer.json()["actions"]] == [mine]
            session = await mcp_session(client, headers)
            tool = await call_mcp_tool(client, session, "orch_inbox", {"who": "me"})
            assert tool.status_code == 200, tool.text
            assert f'"{mine}"' in tool.text
            assert f'"{theirs}"' not in tool.text


async def test_a_member_cannot_assign_pause_or_send_to_somebody_elses_agent_over_http_and_mcp(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path, orch=True) as (client, hub, _harness, _clock, app):
        await add_user(hub, "alice", role=Role.MEMBER)
        await add_user(hub, "bob", role=Role.MEMBER)
        await add_user(hub, "carol", role=Role.ADMIN)
        records = AppRecords(app.state.service.db)
        await records.save(Project(name="udl", title="udl"))
        await records.save(ProjectMember(project="udl", user="bob", role=ProjectRole.MAINTAINER))
        await records.save(Feature(project="udl", key="F-1", title="Feature", spec="x"))
        await records.save(Task(project="udl", feature="F-1", key="F-1.1", title="Task"))
        await AgentRecords(records).save_agent(
            AgentRecord(name="doer", title="Doer", runner="fake", owner="alice")
        )
        member = {"Authorization": f"Bearer {await token_for(hub, 'bob')}"}
        admin = {
            "Authorization": (
                f"Bearer {await token_for(hub, 'carol', scopes=('read', 'write', 'admin'))}"
            )
        }
        calls = [
            (member, "/plugins/orch/assign", {"project": "udl", "key": "F-1.1", "agent": "doer"}),
            (admin, "/plugins/orch/pause_agent", {"name": "doer"}),
            (member, "/plugins/orch/send", {"agent": "doer", "text": "Hello"}),
        ]
        for headers, path, body in calls:
            answer = await client.post(path, json=body, headers=headers)
            assert answer.status_code == 403, (path, answer.status_code, answer.text)
            assert "owner of 'doer'" in answer.text
        for headers, name, arguments in (
            (
                member,
                "orch_assign",
                {"project": "udl", "key": "F-1.1", "agent": "doer"},
            ),
            (admin, "orch_pause_agent", {"name": "doer"}),
            (member, "orch_send", {"agent": "doer", "text": "Hello"}),
        ):
            session = await mcp_session(client, headers)
            answer = await call_mcp_tool(client, session, name, arguments)
            assert answer.status_code == 200, (name, answer.text)
            assert '"iserror":true' in answer.text.lower(), (name, answer.text)
            assert "owner of 'doer'" in answer.text


async def test_account_lists_the_areas_each_role_reads(tmp_path: Path) -> None:
    async with hub_client(tmp_path, orch=True) as (client, hub, _harness, _clock, app):
        owner = await add_user(hub, "own", hub_admin=False, role=Role.OWNER)
        admin = await add_user(hub, "adm", hub_admin=False, role=Role.ADMIN)
        member = await add_user(hub, "mem", hub_admin=False, role=Role.MEMBER)
        guest_proj = await add_user(hub, "guestproj", hub_admin=False, role=Role.GUEST)
        guest_none = await add_user(hub, "guestnone", hub_admin=False, role=Role.GUEST)
        hub_admin = await add_user(hub, "hubadmin", hub_admin=True, role=Role.GUEST)
        nomem = await hub.upsert_record(
            User(
                handle="nomem",
                display_name="Nomem",
                email="nomem@example.com",
                status=UserStatus.ACTIVE,
                hub_admin=False,
            )
        )
        workspace_service = await app.state.workspace_services.get("default")
        records = AppRecords(workspace_service.db)
        await records.save(Project(name="udl", title="udl"))
        await records.save(ProjectMember(project="udl", user="guestproj", role=ProjectRole.GUEST))

        all_areas = sorted(
            set(AREAS)
            | {op.namespace for op in workspace_service.operations if op.namespace is not None}
        )

        async def reads_of(user: User) -> list[str]:
            session = await PersonSessions(hub).sign_in(user, signed_in_with="password")
            answer = await client.get(
                "/auth/account", headers={"Cookie": f"{SESSION_COOKIE}={session}"}
            )
            assert answer.status_code == 200, answer.text
            return answer.json()["reads"]

        async def manages_of(user: User) -> list[str]:
            session = await PersonSessions(hub).sign_in(user, signed_in_with="password")
            answer = await client.get(
                "/auth/account", headers={"Cookie": f"{SESSION_COOKIE}={session}"}
            )
            assert answer.status_code == 200, answer.text
            return answer.json()["manages"]

        # (The workspace roles that cover every operation area get every area but the hub's;
        # the hub's own operations stay for hub admins and the server's owner.)
        workspace_areas = [area for area in all_areas if area != "hub"]
        assert await reads_of(owner) == workspace_areas
        assert await reads_of(admin) == workspace_areas
        assert await reads_of(member) == workspace_areas
        assert await reads_of(hub_admin) == all_areas
        # (A guest's access is what its project roles give it; no membership gives no areas.)
        assert await reads_of(guest_proj) == ["orch"]
        assert await reads_of(guest_none) == []
        assert await reads_of(nomem) == []
        # (The areas whose `<area>.admin` permission each role holds: workspace owners and
        # admins administer every workspace area, members and guests none, and a hub admin
        # the hub's own too.)
        assert await manages_of(owner) == workspace_areas
        assert await manages_of(admin) == workspace_areas
        assert await manages_of(member) == []
        assert await manages_of(hub_admin) == all_areas
        assert await manages_of(guest_proj) == []
        assert await manages_of(guest_none) == []
        assert await manages_of(nomem) == []


async def test_a_removed_members_session_is_refused_at_the_next_request(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path, orch=True) as (client, hub, _harness, _clock, _app):
        member = await add_user(hub, "mem", hub_admin=False, role=Role.MEMBER)
        session = await PersonSessions(hub).sign_in(member, signed_in_with="password")
        cookie = {"Cookie": f"{SESSION_COOKIE}={session}", "X-UDL-CSRF": "1", "Origin": ORIGIN}
        assert (
            await client.post("/plugins/orch/list_projects", json={}, headers=cookie)
        ).status_code == 200
        [membership] = await hub.list_records(
            Membership, RecordQuery(where={"user": "mem", "workspace": "default"})
        )
        await hub.delete_record(Membership, membership.id)
        refused = await client.post("/plugins/orch/list_projects", json={}, headers=cookie)
        assert refused.status_code == 404, (refused.status_code, refused.text)
        assert (await client.get("/auth/account", headers=cookie)).status_code == 200


async def test_a_non_hub_admin_gets_only_enabled_and_public_url_of_hub_settings(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        await add_user(hub, "alice", hub_admin=True, role=Role.ADMIN)
        await add_user(hub, "bob", hub_admin=False, role=Role.MEMBER)
        admin_token = await token_for(hub, "alice")
        member_token = await token_for(hub, "bob")
        full = await client.get("/config", headers={"Authorization": f"Bearer {admin_token}"})
        assert full.status_code == 200, full.text
        assert str(tmp_path / "workspaces") in full.text
        limited = await client.get("/config", headers={"Authorization": f"Bearer {member_token}"})
        assert limited.status_code == 200, limited.text
        defaults = HubSettings()
        hub_data = limited.json()["settings"]["hub"]
        assert hub_data["enabled"] is True
        assert hub_data["public_url"] == full.json()["settings"]["hub"]["public_url"]
        assert hub_data["db"] == defaults.model_dump(mode="json")["db"]
        assert hub_data["workspace_db"] == defaults.workspace_db
        assert hub_data["trusted_proxies"] == defaults.trusted_proxies
        assert hub_data["max_active_runtimes"] == defaults.max_active_runtimes
        assert hub_data["workspaces"] == {}
        assert hub_data["auth"] == defaults.model_dump(mode="json")["auth"]
        assert str(tmp_path / "workspaces") not in limited.text

        session = await mcp_session(client, {"Authorization": f"Bearer {member_token}"})
        answer = await call_mcp_tool(client, session, "get_config", {})
        assert answer.status_code == 200, answer.text
        assert str(tmp_path / "workspaces") not in answer.text
        assert defaults.workspace_db in answer.text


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
            Chat.model_validate({"owner": "user:alice", "runner": "fake", "title": "A chat"})
        )
        token = f"udl_chat_{secrets.token_urlsafe(24)}"
        stored = await ChatTokenRecords(records).issue(chat, token)
        headers = {"Authorization": f"Bearer {token}"}
        who = await client.get("/_whoami", headers=headers)
        assert who.status_code == 200, who.text
        assert who.json()["kind"] == "chat"
        assert who.json()["name"] == "user:alice"
        assert who.json()["scopes"] is None
        assert who.json()["credential"] == str(stored.id)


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


async def test_a_hub_admin_without_a_membership_is_still_a_hub_admin(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        admin = await hub.upsert_record(
            User(
                handle="admin",
                display_name="Admin",
                email="admin@example.com",
                status=UserStatus.ACTIVE,
                hub_admin=True,
            )
        )
        session_token = await PersonSessions(hub).sign_in(admin, signed_in_with="password")
        cookie = {"Cookie": f"{SESSION_COOKIE}={session_token}"}
        assert (await client.get("/hub/workspaces", headers=cookie)).status_code == 200
        unlimited = await token_for(hub, "admin", scopes=("read", "write", "admin"))
        assert (
            await client.get("/hub/workspaces", headers={"Authorization": f"Bearer {unlimited}"})
        ).status_code == 200
        other = await token_for(
            hub, "admin", scopes=("read", "write", "admin"), workspaces=["other"]
        )
        assert (
            await client.get("/hub/workspaces", headers={"Authorization": f"Bearer {other}"})
        ).status_code == 401
        member = await hub.upsert_record(
            User(
                handle="member",
                display_name="Member",
                email="member@example.com",
                status=UserStatus.ACTIVE,
                hub_admin=False,
            )
        )
        member_session = await PersonSessions(hub).sign_in(member, signed_in_with="password")
        assert (
            await client.get(
                "/hub/workspaces",
                headers={"Cookie": f"{SESSION_COOKIE}={member_session}"},
            )
        ).status_code == 403
        member_token = await token_for(hub, "member", scopes=("read", "write", "admin"))
        assert (
            await client.get("/hub/workspaces", headers={"Authorization": f"Bearer {member_token}"})
        ).status_code == 403


async def test_the_api_key_is_the_same_principal_and_401_through_header_and_session(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, _clock, _app):
        await add_user(hub, "alice", hub_admin=True, role=Role.OWNER)
        request = StarletteRequest({"type": "http", "method": "POST", "path": "/session"})
        direct = await _header_principal(
            harness.settings,
            request,
            KEY,
            tokens=None,
            people=None,
            via=Caller.API,
            workspace="default",
            hub=True,
        )
        signed = await client.post("/session", json={"api_key": KEY})
        assert signed.status_code == 204, signed.text
        cookie = next(
            header.split(";", 1)[0].split("=", 1)[1]
            for header in signed.headers.get_list("set-cookie")
            if header.startswith(f"{SESSION_COOKIE}=")
        )
        who = await client.get("/_whoami", headers={"Cookie": f"{SESSION_COOKIE}={cookie}"})
        assert who.status_code == 200, who.text
        body = who.json()
        assert body["kind"] == str(direct.kind)
        assert body["name"] == direct.name
        assert body["workspace"] == direct.workspace

        with pytest.raises(Unauthorized) as direct_error:
            await _header_principal(
                harness.settings,
                request,
                "wrong",
                tokens=None,
                people=None,
                via=Caller.API,
                workspace="default",
                hub=True,
            )
        refused = await client.post("/session", json={"api_key": "wrong"})
        assert refused.status_code == 401
        assert refused.json()["message"] == str(direct_error.value)


def test_mcp_paths_accept_a_trailing_slash() -> None:
    def request(path: str) -> StarletteRequest:
        return StarletteRequest({"type": "http", "path": path, "headers": []})

    for path in ("/mcp", "/mcp/", "/w/x/mcp", "/w/x/mcp/"):
        assert _is_mcp_path(request(path))
    for path in ("/api", "/mcp/x", "/w/x/mcp/y"):
        assert not _is_mcp_path(request(path))


def test_token_routes_are_marked_on_mcp_routes_not_matched_by_path_text() -> None:
    marked = SimpleNamespace(path="/w/x/mcp", operation_id=None, allows_tokens=True)
    unmarked = SimpleNamespace(path="/w/x/mcp/", operation_id=None)
    request = StarletteRequest({"type": "http", "route": marked})
    assert _token_route_allowed(request)
    request = StarletteRequest({"type": "http", "route": unmarked})
    assert not _token_route_allowed(request)


def test_the_mcp_tool_reads_the_workspace_from_its_own_message_request() -> None:
    from udl.interfaces.mcp.server import _request_workspace  # pyright: ignore[reportPrivateUsage]

    def context(path: str, state: dict[str, object]) -> Context[dict[str, Any], Request]:
        request = StarletteRequest(
            {"type": "http", "method": "POST", "path": path, "headers": [], "state": state}
        )
        return Context(
            request_context=ServerRequestContext(
                session=ServerSession.__new__(ServerSession),
                lifespan_context={},
                protocol_version="2025-06-18",
                method="tools/call",
                request=request,
            )
        )

    assert _request_workspace(context("/w/alpha/mcp", {"workspace": "beta"})) == "beta"
    with pytest.raises(NotAllowed, match="no workspace chosen"):
        _request_workspace(context("/w/alpha/mcp", {}))


async def test_a_tool_call_without_a_workspace_in_its_request_answers_not_allowed(
    tmp_path: Path,
) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from udl.interfaces.mcp.server import create_server

    async with hub_client(tmp_path) as (_client, hub, _harness, _clock, app):
        await add_user(hub, "alice", hub_admin=True, role=Role.OWNER)
        service = await app.state.workspace_services.get("default")
        hub_ops = HubOperations(
            app.state.workspace_services,
            app.state.workspace_runtimes,
            lambda: app.state.oauth_server,
        )
        server = create_server(
            lambda: service,
            service.operations,
            lambda: hub_ops,
            auth_service=lambda: app.state.service,
        )
        tool = server._tool_manager.get_tool("get_config")  # pyright: ignore[reportPrivateUsage]
        assert tool is not None
        request = StarletteRequest(
            {"type": "http", "method": "POST", "path": "/mcp", "headers": [], "state": {}}
        )
        ctx: Context[dict[str, Any], Request] = Context(
            request_context=ServerRequestContext(
                session=ServerSession.__new__(ServerSession),
                lifespan_context={},
                protocol_version="2025-06-18",
                method="tools/call",
                request=request,
            )
        )
        with pytest.raises(ToolError) as error:
            await tool.fn(ctx=ctx)
        message = str(error.value)
        assert message.startswith("not_allowed:")
        assert "Send it through a workspace's MCP endpoint" in message


async def test_as_caller_does_not_swallow_unexpected_errors(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (_client, hub, _harness, _clock, app):
        await add_user(hub, "alice", hub_admin=True, role=Role.OWNER)

        class Boom:
            async def get(self, name: str) -> object:
                raise RuntimeError("workspace lookup broke")

        fake_state = SimpleNamespace(
            people=None, workspace_services=Boom(), service=app.state.service
        )
        fake_app = SimpleNamespace(state=fake_state)
        request = StarletteRequest(
            {
                "type": "http",
                "method": "POST",
                "path": "/mcp",
                "headers": [(b"authorization", b"Bearer udl_agent_x")],
                "app": fake_app,
            }
        )
        ctx: Context[dict[str, Any], Request] = Context(
            request_context=ServerRequestContext(
                session=ServerSession.__new__(ServerSession),
                lifespan_context={},
                protocol_version="2025-06-18",
                method="tools/call",
                request=request,
            )
        )
        with pytest.raises(RuntimeError, match="workspace lookup broke"):
            await _as_caller(ctx, app.state.service)


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def call(self, name: str, request: BaseModel) -> BaseModel:
        self.calls.append(name)
        return request


@pytest.mark.parametrize("with_build", [True, False], ids=["with-build", "without-build"])
async def test_every_route_is_public_own_account_or_refused_to_a_guest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_build: bool
) -> None:
    from udl.interfaces.web import app as web_app

    built = tmp_path / ("built" if with_build else "no-build")
    built.mkdir()
    if with_build:
        (built / "favicon.ico").write_bytes(b"ico")
        (built / "index.html").write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setattr(web_app, "DIST", built)
    async with hub_client(tmp_path, orch=True) as (client, hub, _harness, _clock, app):
        from udl.automations.schedules import CronSpec, Schedule
        from udl.hosts.shell import LOCAL, Host, HostTransport
        from udl.plugins.actions.base import Action
        from udl.plugins.integrations.base import Account, ConnectMethod

        db = app.state.service.db
        await db.upsert_record(Account(integration="gmail", name="work", method=ConnectMethod.NONE))
        await db.upsert_record(Action(name="exists", plugin="script"))
        await db.upsert_record(Schedule(name="exists", spec=CronSpec(cron="0 8 * * *")))
        await db.upsert_record(Host(name=LOCAL, transport=HostTransport.LOCAL, work_dir="/work"))
        await db.upsert_record(
            Host(name="other", transport=HostTransport.SSH, ssh="other", work_dir="/work")
        )
        await add_user(hub, "guest", hub_admin=False, role=Role.GUEST)
        token = await token_for(hub, "guest", scopes=("read", "write", "admin"))
        headers = {"Authorization": f"Bearer {token}"}
        # (The favicon is public in both states: the same answer with or without a build.)
        favicon_anonymous = await client.get("/favicon.ico")
        favicon_guest = await client.get("/favicon.ico", headers=headers)
        assert favicon_guest.status_code == favicon_anonymous.status_code
        assert favicon_anonymous.status_code == (200 if with_build else 404)
        own = (
            "/auth/account",
            "/auth/passkeys/register",
            "/auth/invite",
            "/session",
            "/hub/me",
            "/hub/sessions",
            "/hub/notices",
            "/hub/notices/seen",
            "/hub/tokens",
            "/hub/oauth/grants",
        )
        ops = all_operations(app)
        plugin_routes: list[tuple[Callable[..., Awaitable[BaseModel]], Operation]] = []
        for route in app.router.routes:
            if not isinstance(route, APIRoute):
                continue
            op_id = route.operation_id
            op = ops.get(op_id) if isinstance(op_id, str) else None
            if op is None or op.namespace is None:
                continue
            endpoint = route.endpoint
            assert endpoint.__module__ == adapters.__name__
            assert "_endpoint" in endpoint.__qualname__
            plugin_routes.append((endpoint, op))
        plugin_ops = {op.name for op in app.state.service.operations if op.namespace is not None}
        assert len(plugin_routes) > 50
        assert {op.name for _, op in plugin_routes} == plugin_ops

        # (Every plugin route is made by adapters.add_routes and goes through service.call.)
        recorder = _Recorder()
        for endpoint, op in plugin_routes:
            parameters = inspect.signature(endpoint).parameters
            given: dict[str, object] = {name: None for name in parameters if name != "udl_service"}
            given["udl_service"] = recorder

            def construct(_data: object, *, _op: Operation = op) -> BaseModel:
                return _op.request.model_construct()

            with monkeypatch.context() as patch:
                patch.setattr(op.request, "model_validate", construct)
                await endpoint(**given)
            assert recorder.calls[-1] == op.name

        for method, path, _op_id in http_routes(app):
            if path in ("/mcp", "/w/{workspace}/mcp", "/_whoami"):
                continue
            if path.startswith("/plugins/"):
                continue  # (checked above, and with valid bodies below)
            if (
                path == "/"
                or path == "/favicon.ico"
                or path.startswith("/ui/")
                or path.startswith("/api-docs/")
                or path.startswith(own)
            ):
                continue
            if method in ("GET", "HEAD"):
                anonymous = await call_route(client, method, path, {})
                if anonymous.status_code in {200, 201, 202, 204}:
                    continue  # (a public page or file)
            answer = await call_route(client, method, path, headers)
            if answer.status_code == 404:
                # A 404 is a refusal only when a thing that exists gets the same answer, word
                # for word, as one that doesn't.
                seed = {"{account}": "gmail:work", "{name}": "exists", "{host}": LOCAL}
                where = next((key for key in seed if key in path), None)
                if where is not None:
                    calls: dict[str, Any] = (
                        {"json": {}} if method in ("POST", "PUT", "PATCH") else {}
                    )
                    calls.update(ROUTE_CALLS.get((method, path), {}))
                    existing = await client.request(
                        method,
                        path.replace(where, seed[where]),
                        headers=headers,
                        **calls,
                    )
                    assert (existing.status_code, existing.text) == (
                        answer.status_code,
                        answer.text,
                    ), (method, path, existing.status_code, existing.text, answer.text)
                    continue
                if (method, path) == ("PUT", "/hosts"):
                    missing_body = copy.deepcopy(ROUTE_CALLS[(method, path)]["json"])
                    missing_body["host"]["name"] = "nope"
                    missing = await client.request(
                        method, filled_path(path), headers=headers, json=missing_body
                    )
                    assert (missing.status_code, missing.text) == (
                        answer.status_code,
                        answer.text,
                    ), (method, path, missing.status_code, missing.text, answer.text)
                    continue
                raise AssertionError((method, path, answer.text))
            assert answer.status_code == 403, (
                method,
                path,
                answer.status_code,
                answer.text,
            )

        for path, body in (
            ("/plugins/orch/list_projects", {}),
            ("/plugins/orch/set_task", {}),
            ("/plugins/orch/set_project", {"name": "other"}),
        ):
            answer = await client.post(path, json=body, headers=headers)
            assert answer.status_code == 403, (path, answer.status_code, answer.text)


async def test_the_four_streams_refuse_a_caller_without_the_permission_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        await add_user(hub, "guest", hub_admin=False, role=Role.GUEST)
        token = await token_for(hub, "guest", scopes=("read",))
        headers = {"Authorization": f"Bearer {token}"}
        service = app.state.service
        session = await SessionRecords(AppRecords(service.db)).save_session(
            AgentSession(
                agent="boss",
                project="udl",
                ref=SessionRef(runner="fake", id="one", cwd="/work/udl", host="local"),
            )
        )
        chat = await AppRecords(service.db).save(Chat(owner="user:admin", runner="fake"))
        for path in (
            "/events/stream",
            "/downloads/00000000-0000-0000-0000-000000000001/events",
            f"/orch/sessions/{session.id}/stream",
            f"/orch/chats/{chat.id}/stream",
        ):
            answer = await asyncio.wait_for(client.get(path, headers=headers), timeout=5)
            assert answer.status_code == 403, (path, answer.status_code, answer.text)


async def test_a_members_stream_of_someone_elses_chat_is_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        await add_user(hub, "alice", hub_admin=False, role=Role.MEMBER)
        await add_user(hub, "owner", hub_admin=False, role=Role.MEMBER)
        service = app.state.service
        chat = await AppRecords(service.db).save(Chat(owner="user:owner", runner="fake"))
        for handle in ("alice", "owner"):
            token = await token_for(hub, handle, scopes=("read",))
            answer = await asyncio.wait_for(
                client.get(
                    f"/orch/chats/{chat.id}/stream",
                    headers={"Authorization": f"Bearer {token}"},
                ),
                timeout=5,
            )
            assert answer.status_code == 404, (handle, answer.status_code, answer.text)


async def test_every_mcp_tool_answers_each_role_as_the_api_and_the_role_table_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(Generated from the registry: for every operation that is an MCP tool, and for owner,
    admin, member, a guest with a project role and a plain guest, the API and MCP give the same
    yes or no, and it is the role table's. A hand-written table beside it pins operations that
    are yes and no for each caller.)"""
    import re
    from dataclasses import replace

    from mcp.server.mcpserver import Context
    from mcp.server.mcpserver.exceptions import ToolError

    from udl.core.operations import Touches, needs_local_run
    from udl.core.service import _call_statements  # pyright: ignore[reportPrivateUsage]
    from udl.interfaces.mcp.server import create_server
    from udl.people.grants import allowed_anywhere, permitted
    from udl.people.permissions import required_permission
    from udl.people.policy import ANYWHERE, WORKSPACE, evaluate

    class Reached(Exception):
        pass

    async def reached(service: object, request: object, **extras: object) -> BaseModel:
        del service, request, extras
        raise Reached

    def reached_for(op: Operation) -> Any:
        from udl.core.service import UDLService

        async def method(service: UDLService, request: BaseModel, **extras: object) -> BaseModel:
            del request, extras
            if op.hints.local and not service.allows_local():
                raise NotAllowed("local work is not allowed here")
            raise Reached

        return method

    async with hub_client(tmp_path, orch=True) as (_client, hub, _harness, _clock, app):
        owner = await add_user(hub, "own", hub_admin=False, role=Role.OWNER)
        admin = await add_user(hub, "adm", hub_admin=False, role=Role.ADMIN)
        member = await add_user(hub, "mem", hub_admin=False, role=Role.MEMBER)
        guest = await add_user(hub, "guestproj", hub_admin=False, role=Role.GUEST)
        plain_guest = await add_user(hub, "plain", hub_admin=False, role=Role.GUEST)
        service = await app.state.workspace_services.get("default")
        records = AppRecords(service.db)
        await records.save(Project(name="udl", title="udl"))
        await records.save(ProjectMember(project="udl", user="guestproj", role=ProjectRole.GUEST))
        hub_ops = HubOperations(
            app.state.workspace_services,
            app.state.workspace_runtimes,
            lambda: app.state.oauth_server,
        )
        for name, op in list(service.operations._ops.items()):
            monkeypatch.setitem(service.operations._ops, name, replace(op, method=reached_for(op)))
        for name, op in list(hub_operations().items()):
            monkeypatch.setitem(hub_operations(), name, replace(op, method=reached))
        operations = all_operations(app)
        server = create_server(
            lambda: service,
            service.operations,
            lambda: hub_ops,
            auth_service=lambda: app.state.service,
        )

        def request_for(op: Operation) -> BaseModel:
            fields = op.request.model_fields
            overrides: dict[str, Any] = {}
            if "project" in fields:
                overrides["project"] = "udl"
            if "projects" in fields:
                overrides["projects"] = ["udl"]
            if "workspace" in fields:
                overrides["workspace"] = "default"
            if "name" in fields:
                overrides["name"] = "udl"
            if "urls" in fields:
                overrides["urls"] = ["https://example.com/x"]
            return op.request.model_construct(**overrides)

        patched: set[type[BaseModel]] = set()
        for op in operations.values():
            if op.request in patched:
                continue
            patched.add(op.request)

            def validate(
                cls: type[BaseModel],
                data: object,
                *args: object,
                _op: Operation = op,
                **kwargs: object,
            ) -> BaseModel:
                del cls, data, args, kwargs
                return request_for(_op)

            monkeypatch.setattr(op.request, "model_validate", classmethod(validate))

        def endpoint_for(op: Operation) -> Any:
            for route in app.router.routes:
                inner = getattr(route, "original_router", None)
                for one in inner.routes if inner is not None else [route]:
                    if getattr(one, "operation_id", None) == op.name:
                        return one
            raise AssertionError(f"no API route for {op.name}")

        async def expected(op: Operation, principal: Principal) -> bool:
            statements = await _call_statements(service, principal)
            if statements is None:
                return True
            permission = required_permission(op)
            if op.hub_rule is not None:
                if op.hub_rule == "own":
                    return True
                if op.hub_rule == "hub":
                    return evaluate(statements, "hub.admin", "hub").allowed
                return evaluate(statements, permission, WORKSPACE).allowed
            request = request_for(op)
            if op.hints.resource_async is not None:
                resource = await op.hints.resource_async(service, request)
            elif op.hints.resource is not None:
                resource = op.hints.resource(request)
            else:
                resource = WORKSPACE
            if isinstance(resource, Touches):
                allowed = permitted(statements, permission, resource)
            elif resource == ANYWHERE:
                allowed = allowed_anywhere(statements, permission)
            else:
                assert isinstance(resource, str)
                allowed = evaluate(statements, permission, resource).allowed
            if allowed and op.hints.local:
                if not service.allows_local():
                    return False
                if (
                    service.settings.hub.enabled
                    and needs_local_run(op)
                    and not evaluate(statements, "local.run", WORKSPACE).allowed
                ):
                    return False
            return allowed

        async def api_says(op: Operation, principal: Principal) -> bool:
            route = endpoint_for(op)
            endpoint = route.endpoint
            kwargs: dict[str, Any] = {
                "udl_service": hub_ops if op.hub_rule is not None else service,
                "udl_query": request_for(op),
                "udl_body": request_for(op),
            }
            for param in re.findall(r"{(\w+)}", route.path):
                kwargs[param] = None
            token = current_principal.set(principal)
            try:
                if "udl_service" in inspect.signature(endpoint).parameters:
                    await endpoint(**kwargs)
                else:
                    target = hub_ops if op.hub_rule is not None else service
                    await target.call(op.name, request_for(op))
            except Reached:
                return True
            except DoesNotExist, NotAllowed:
                return False
            finally:
                current_principal.reset(token)
            return True

        async def mcp_says(op: Operation, principal: Principal) -> bool:
            tool = server._tool_manager.get_tool(op.name)  # pyright: ignore[reportPrivateUsage]
            assert tool is not None
            ctx = Context(mcp_server=server, subscriptions=server._subscriptions)  # pyright: ignore[reportPrivateUsage]
            token = current_principal.set(principal)
            try:
                await tool.fn(ctx=ctx)
            except Reached:
                return True
            except ToolError as e:
                if isinstance(e.__cause__, (DoesNotExist, NotAllowed)):
                    return False
                raise
            finally:
                current_principal.reset(token)
            return True

        fixed: dict[str, tuple[set[str], set[str]]] = {
            "owner": (
                {
                    "get_config",
                    "list_plugins",
                    "orch_list_tasks",
                    "orch_set_task",
                    "orch_set_project",
                    "get_me",
                },
                {"list_workspaces", "get_hub_status", "get_user", "download", "probe_url"},
            ),
            "admin": (
                {
                    "get_config",
                    "list_plugins",
                    "orch_list_tasks",
                    "orch_set_task",
                    "orch_set_project",
                    "get_me",
                },
                {"list_workspaces", "get_hub_status", "get_user", "download"},
            ),
            "member": (
                {"get_config", "list_plugins", "orch_list_tasks", "orch_set_task", "get_me"},
                {"orch_set_project", "list_workspaces", "download", "probe_url"},
            ),
            "guest": (
                {
                    "orch_list_tasks",
                    "orch_list_features",
                    "orch_get_task",
                    "get_me",
                    "list_my_sessions",
                    "list_tokens",
                },
                {"get_config", "orch_set_task", "orch_set_project", "download", "list_workspaces"},
            ),
            "plain_guest": (
                {"get_me", "list_my_sessions", "list_tokens"},
                {"get_config", "orch_list_tasks", "orch_set_task", "download", "list_workspaces"},
            ),
        }
        for user, role, caller in (
            (owner, Role.OWNER, "owner"),
            (admin, Role.ADMIN, "admin"),
            (member, Role.MEMBER, "member"),
            (guest, Role.GUEST, "guest"),
            (plain_guest, Role.GUEST, "plain_guest"),
        ):
            principal = Principal(
                kind=PrincipalKind.USER,
                name=user.handle,
                role=str(role),
                workspace="default",
            )
            yes, no = fixed[caller]
            assert len(yes) >= 3
            assert len(no) >= 3
            for name in yes:
                op = operations.get(name)
                assert op is not None, (caller, name)
                assert op.hints.mcp, (caller, name)
                assert await expected(op, principal) is True, (caller, name)
            for name in no:
                op = operations.get(name)
                assert op is not None, (caller, name)
                assert op.hints.mcp, (caller, name)
                assert await expected(op, principal) is False, (caller, name)
            for op in operations.values():
                if op.hints.browser_only:
                    assert server._tool_manager.get_tool(op.name) is None, op.name  # pyright: ignore[reportPrivateUsage]
                if not op.hints.mcp or op.hints.browser_only:
                    continue
                expected_answer = await expected(op, principal)
                api_answer = await api_says(op, principal)
                mcp_answer = await mcp_says(op, principal)
                assert api_answer == expected_answer, (user.handle, op.name, "API")
                assert mcp_answer == expected_answer, (user.handle, op.name, "MCP")


async def test_the_workspace_lock_still_allows_udl_s_own_agent_automation_and_chat_calls(
    tmp_path: Path,
) -> None:
    from uuid import uuid4

    from udl.core.models import ConfigInfo
    from udl.core.operations import Caller
    from udl.plugins.apps.orch.records import Project
    from udl.plugins.apps.orch.workspace import _as_udl  # pyright: ignore[reportPrivateUsage]

    async with hub_client(tmp_path, orch=True) as (_client, hub, _harness, _clock, app):
        await add_user(hub, "alice", hub_admin=False, role=Role.MEMBER)
        service = await app.state.workspace_services.get("default")
        await AppRecords(service.db).save(Project(name="udl", title="udl"))
        person = Principal(
            kind=PrincipalKind.USER,
            name="alice",
            role="member",
            workspace="default",
        )

        other = current_principal.set(
            Principal(kind=PrincipalKind.USER, name="bob", role="member", workspace="other")
        )
        try:
            config = await _as_udl(service, "get_config", {})
        finally:
            current_principal.reset(other)
        assert isinstance(config, ConfigInfo)

        automation = Principal(
            kind=PrincipalKind.SYSTEM,
            name="automation",
            via=Caller.AUTOMATION,
            on_behalf_of=person,
        )
        token = current_principal.set(automation)
        try:
            assert isinstance(await service.call("get_config", {}), ConfigInfo)
        finally:
            current_principal.reset(token)

        agent = Principal(
            kind=PrincipalKind.AGENT,
            name="fake-a",
            role="implementer",
            on_behalf_of=person,
        )
        token = current_principal.set(agent)
        try:
            assert await service.call("orch_list_tasks", {"project": "udl"}) is not None
        finally:
            current_principal.reset(token)

        chat = Principal(
            kind=PrincipalKind.CHAT,
            name="alice",
            chat=uuid4(),
            on_behalf_of=person,
        )
        token = current_principal.set(chat)
        try:
            assert await service.call("orch_list_tasks", {"project": "udl"}) is not None
        finally:
            current_principal.reset(token)


async def test_only_the_owner_and_a_hub_admin_may_switch_the_audit_log(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        admin = await add_user(hub, "admin", hub_admin=True, role=Role.OWNER)
        plain = await add_user(hub, "plain", hub_admin=False, role=Role.MEMBER)
        admin_cookie = await PersonSessions(hub).sign_in(admin, signed_in_with="password")
        plain_cookie = await PersonSessions(hub).sign_in(plain, signed_in_with="password")
        admin_token = await token_for(hub, "admin", scopes=("read", "write", "admin"))
        plain_token = await token_for(hub, "plain")
        services = app.state.workspace_services
        assert services is not None
        ws = await services.get("default")
        records = AppRecords(ws.db)
        chat = await records.save(
            Chat.model_validate({"owner": "user:admin", "runner": "fake", "title": "A chat"})
        )
        chat_token = f"udl_chat_{secrets.token_urlsafe(24)}"
        await ChatTokenRecords(records).issue(chat, chat_token)
        agents = AgentRecords(records)
        await agents.save_agent(
            AgentRecord.model_validate({"name": "fake-a", "title": "Fake A", "runner": "fake"})
        )
        agent_token = await issue_token(ws, "fake-a")
        callers = (
            ("owner", {"X-API-Key": KEY}, 200),
            ("admin cookie", {"Cookie": f"{SESSION_COOKIE}={admin_cookie}"}, 200),
            ("admin token", {"Authorization": f"Bearer {admin_token}"}, 200),
            ("plain cookie", {"Cookie": f"{SESSION_COOKIE}={plain_cookie}"}, 403),
            ("plain token", {"Authorization": f"Bearer {plain_token}"}, 403),
            ("agent token", {"Authorization": f"Bearer {agent_token}"}, 403),
            ("chat token", {"Authorization": f"Bearer {chat_token}"}, 403),
        )
        for label, headers, expected in callers:
            answer = await client.post(
                "/hub/audit",
                json={"enabled": True},
                headers={**headers, "Origin": ORIGIN, "X-UDL-CSRF": "1"},
            )
            assert answer.status_code == expected, (label, answer.status_code, answer.text)
            if expected == 200:
                back = await client.post(
                    "/hub/audit",
                    json={"enabled": False},
                    headers={**headers, "Origin": ORIGIN, "X-UDL-CSRF": "1"},
                )
                assert back.status_code == 200, (label, back.text)
            init = await client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
            if init.status_code != 200:
                continue
            session = {**headers, "mcp-session-id": init.headers["mcp-session-id"]}
            listed = await client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                headers={**MCP_HEADERS, **session},
            )
            if listed.status_code == 200 and listed.text.startswith("{"):
                names = [tool["name"] for tool in listed.json()["result"]["tools"]]
                assert "set_audit_enabled" not in names, label
            called = await call_mcp_tool(client, session, "set_audit_enabled", {"enabled": True})
            if called.status_code == 200 and called.text.startswith("{"):
                body = called.json()
                assert body.get("error") or body.get("result", {}).get("isError"), (label, body)
        assert admin.id != plain.id


async def test_an_open_api_stream_ends_at_once_when_its_token_is_revoked(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (_client, hub, _harness, _clock, app):
        await add_user(hub, "alice", role=Role.MEMBER)
        token = await token_for(hub, "alice", scopes=("read",))
        started = asyncio.Event()
        finished = asyncio.Event()
        gone = asyncio.Event()

        async def receive() -> dict[str, Any]:
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message: Message) -> None:
            if message["type"] == "http.response.start":
                started.set()
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                finished.set()

        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/events/stream",
            "raw_path": b"/events/stream",
            "query_string": b"",
            "headers": [
                (b"host", b"127.0.0.1:8765"),
                (b"authorization", f"Bearer {token}".encode()),
            ],
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 8765),
        }
        serving = asyncio.create_task(app(scope, receive, send))
        await asyncio.wait_for(started.wait(), 20)
        await asyncio.sleep(0.05)
        records = await AccessTokens(hub).list("alice")
        assert await AccessTokens(hub).revoke(records[0].id)
        await asyncio.wait_for(serving, 20)
        gone.set()
        assert finished.is_set()
