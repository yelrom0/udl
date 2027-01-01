"""
----------------------------
- test_web_preferences.py -
----------------------------

What the web UI remembers (45.6): a person's preferences in the hub's database, the owner's on
the primary one, read and written only by the browser that is signed in.
"""

# System Imports
import asyncio
import json
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

# Package Imports
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from starlette.requests import Request
from starlette.types import Message, Receive, Scope, Send

# Local Imports
from support.api import BASE_URL, client_for
from support.clock import FakeClock
from support.interfaces import Harness
from udl.config import APISettings, WebSettings
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import NotAllowed
from udl.hub.config import HubSettings
from udl.hub.records import Workspace, WorkspaceStatus
from udl.interfaces.api.app import create_app
from udl.interfaces.web.preferences import MAX_KEYS, MAX_VALUE_BYTES, Preferences
from udl.interfaces.web.records import UIPreference
from udl.interfaces.web.sessions import (
    CSRF_HEADER,
    CSRF_VALUE,
    SESSION_COOKIE,
    _token_route_allowed,  # pyright: ignore[reportPrivateUsage]
)
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import Membership, PersonPreference, Role, User, UserStatus
from udl.people.tokens import AccessTokens

KEY = "s3cret"
ORIGIN = "http://localhost:8765"
WRITE = {CSRF_HEADER: CSRF_VALUE, "Origin": ORIGIN}


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "public_url": ORIGIN,
        }
    )


def secured(tmp_path: Path) -> Harness:
    return Harness(
        tmp_path,
        api=APISettings(api_key=SecretStr(KEY)),
        web=WebSettings(enabled=True),
    )


@asynccontextmanager
async def hub_client(
    tmp_path: Path,
) -> AsyncGenerator[tuple[httpx.AsyncClient, FastAPI, DBManager, Harness]]:
    harness = Harness(
        tmp_path,
        clock=FakeClock(),
        api=APISettings(api_key=SecretStr(KEY)),
        hub=hub_settings(),
        web=WebSettings(enabled=True),
    )
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        hub = app.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="default"))
        await hub.upsert_record(Workspace(name="other"))
        for handle in ("alice", "bob"):
            user = await hub.upsert_record(
                User(
                    handle=handle,
                    display_name=handle.title(),
                    email=f"{handle}@example.com",
                    status=UserStatus.ACTIVE,
                    hub_admin=handle == "alice",
                )
            )
            for workspace in ("default", "other"):
                await hub.upsert_record(
                    Membership(user=user.handle, workspace=workspace, role=Role.OWNER)
                )
        yield client, app, hub, harness


async def person_cookie(client: httpx.AsyncClient, app: FastAPI, handle: str) -> None:
    hub = app.state.workspace_services.hub
    user = await hub.list_records(User, RecordQuery(where={"handle": handle}, limit=1))
    token = await app.state.person_sessions.sign_in(user[0], signed_in_with="password")
    client.cookies.set(SESSION_COOKIE, token)


async def owner_cookie(client: httpx.AsyncClient) -> None:
    answer = await client.post("/session", json={"api_key": KEY})
    assert answer.status_code == 204, answer.text
    for header in answer.headers.get_list("set-cookie"):
        if header.startswith(f"{SESSION_COOKIE}="):
            client.cookies.set(SESSION_COOKIE, header.split(";", 1)[0].split("=", 1)[1])
            return
    raise AssertionError("no session cookie")


async def put(
    client: httpx.AsyncClient,
    key: str,
    value: Mapping[str, object],
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return await client.put(
        f"/session/preferences/{key}",
        json={"value": value},
        headers=WRITE if headers is None else headers,
    )


async def test_two_people_on_one_hub_never_see_or_change_each_others(tmp_path: Path) -> None:
    async with (
        hub_client(tmp_path) as (client, app, _hub, _harness),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL) as other,
    ):
        await person_cookie(client, app, "alice")
        await person_cookie(other, app, "bob")
        alice = await put(client, "menu.favourites", {"entries": ["sites"]})
        bob = await put(other, "menu.favourites", {"entries": ["downloads"]})
        alice_seen = await client.get("/session/preferences")
        bob_seen = await other.get("/session/preferences")

    assert alice.status_code == 204
    assert bob.status_code == 204
    assert alice_seen.json() == {"menu.favourites": {"entries": ["sites"]}}
    assert bob_seen.json() == {"menu.favourites": {"entries": ["downloads"]}}


async def test_the_same_person_in_two_browsers_and_two_workspaces_gets_the_same(
    tmp_path: Path,
) -> None:
    async with (
        hub_client(tmp_path) as (client, app, _hub, _harness),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL) as second,
    ):
        await person_cookie(client, app, "alice")
        await person_cookie(second, app, "alice")
        await put(client, "board.view", {"value": "kanban"})
        one = await client.get("/session/preferences")
        two = await second.get("/session/preferences")
        other = await second.get("/session/preferences", headers={"X-UDL-Workspace": "other"})

    assert one.json() == {"board.view": {"value": "kanban"}}
    assert two.json() == one.json()
    assert other.json() == one.json()


async def test_the_owners_browser_on_a_hub_and_on_a_single_udl(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _app, _hub, harness):
        await owner_cookie(client)
        stored = await put(client, "theme.note", {"text": "dark"})
        seen = await client.get("/session/preferences")
        records = await harness.db.list_records(UIPreference, RecordQuery())

    assert stored.status_code == 204
    assert seen.json() == {"theme.note": {"text": "dark"}}
    assert [(one.key, one.value) for one in records] == [("theme.note", {"text": "dark"})]

    single_harness = Harness(tmp_path / "single", web=WebSettings(enabled=True))
    async with client_for(single_harness) as single:
        put_answer = await put(single, "theme.note", {"text": "light"}, headers={})
        single_seen = await single.get("/session/preferences")
    assert put_answer.status_code == 204
    assert single_seen.json() == {"theme.note": {"text": "light"}}


async def test_an_unsiged_in_browser_is_refused(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        read = await client.get("/session/preferences")
        write = await client.put("/session/preferences/theme", json={"value": {"a": 1}})

    assert read.status_code == 401
    assert write.status_code == 401


async def test_a_bad_key_is_a_400(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, app, _hub, _harness):
        await person_cookie(client, app, "alice")
        for bad in ("Bad", "has space", "a" * 81, "slash/name"):
            answer = await client.put(
                f"/session/preferences/{bad}", json={"value": {}}, headers=WRITE
            )
            assert answer.status_code in {400, 404}, (bad, answer.status_code)


async def test_a_value_over_16_kib_is_refused(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, app, _hub, _harness):
        await person_cookie(client, app, "alice")
        too_big = {"text": "x" * MAX_VALUE_BYTES}
        assert len(json.dumps(too_big, separators=(",", ":")).encode()) > MAX_VALUE_BYTES
        answer = await put(client, "big", too_big)

    assert answer.status_code == 400


async def test_the_101st_key_is_refused(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, app, _hub, _harness):
        await person_cookie(client, app, "alice")
        for index in range(MAX_KEYS):
            answer = await put(client, f"key{index}", {"n": index})
            assert answer.status_code == 204
        over = await put(client, f"key{MAX_KEYS}", {"n": MAX_KEYS})

    assert over.status_code == 400


async def test_two_new_keys_at_once_at_the_limit_leave_only_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, app, hub, _harness):
        await person_cookie(client, app, "alice")
        for index in range(MAX_KEYS - 1):
            answer = await put(client, f"key{index}", {"n": index})
            assert answer.status_code == 204
        original = hub.list_records
        barrier = asyncio.Barrier(2)

        async def synced(
            kind: type[PersonPreference], query: RecordQuery
        ) -> list[PersonPreference]:
            found = await original(kind, query)
            if kind is PersonPreference and "key" not in query.where and len(found) == MAX_KEYS - 1:
                await barrier.wait()
            return found

        monkeypatch.setattr(hub, "list_records", synced)
        answers = await asyncio.gather(
            put(client, "new.a", {"n": 1}), put(client, "new.b", {"n": 2})
        )
        stored = await original(PersonPreference, RecordQuery())

    assert sorted(answer.status_code for answer in answers) == [204, 400]
    assert len(stored) == MAX_KEYS


async def test_two_writes_of_one_key_at_the_same_time_leave_one_record(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, app, hub, _harness):
        await person_cookie(client, app, "alice")
        answers = await asyncio.gather(
            put(client, "same.key", {"n": 1}), put(client, "same.key", {"n": 2})
        )
        stored = await hub.list_records(PersonPreference, RecordQuery(where={"key": "same.key"}))
        seen = await client.get("/session/preferences")

    assert [answer.status_code for answer in answers] == [204, 204]
    assert len(stored) == 1
    assert seen.json()["same.key"] in ({"n": 1}, {"n": 2})


async def test_a_preference_can_be_forgotten(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, app, _hub, _harness):
        await person_cookie(client, app, "alice")
        await put(client, "one", {"a": 1})
        await put(client, "two", {"b": 2})
        gone = await client.delete("/session/preferences/one", headers=WRITE)
        missing = await client.delete("/session/preferences/nope", headers=WRITE)
        seen = await client.get("/session/preferences")

    assert gone.status_code == 204
    assert missing.status_code == 204
    assert seen.json() == {"two": {"b": 2}}


async def test_a_write_with_a_persons_cookie_needs_the_csrf_header_and_origin(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, app, _hub, _harness):
        await person_cookie(client, app, "alice")
        no_csrf = await client.put("/session/preferences/one", json={"value": {"a": 1}})
        bad_origin = await client.put(
            "/session/preferences/one",
            json={"value": {"a": 1}},
            headers={CSRF_HEADER: CSRF_VALUE, "Origin": "https://evil.example"},
        )
        read = await client.get("/session/preferences")

    assert no_csrf.status_code == 403
    assert bad_origin.status_code == 403
    assert read.json() == {}


async def test_a_read_token_cannot_reach_preferences(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, app, hub, _harness):
        await person_cookie(client, app, "alice")
        token = (await AccessTokens(hub).issue("alice", "test", scopes=("read",))).token
        headers = {"Authorization": f"Bearer {token}", **WRITE}
        read = await client.get("/session/preferences", headers=headers)
        write = await put(client, "one", {"a": 1}, headers=headers)
        delete = await client.delete("/session/preferences/one", headers=headers)

    assert read.status_code == 403
    assert write.status_code == 403
    assert delete.status_code == 403
    assert read.json()["message"] == "A token may only call operations and their streams"
    assert write.json()["message"] == "A token may only call operations and their streams"
    assert delete.json()["message"] == "A token may only call operations and their streams"


async def test_a_token_reaches_mcp_at_the_hub_and_a_workspace_but_not_preferences(
    tmp_path: Path,
) -> None:
    mcp_headers = {"Accept": "application/json, text/event-stream"}
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }
    async with hub_client(tmp_path) as (client, _app, hub, _harness):
        token = (await AccessTokens(hub).issue("alice", "test", scopes=("read",))).token
        headers = {"Authorization": f"Bearer {token}", **mcp_headers}
        for path in ("/mcp", "/w/default/mcp"):
            init = await client.post(path, json=initialize, headers=headers)
            assert init.status_code == 200, (path, init.text)
        prefs = await client.get(
            "/session/preferences", headers={"Authorization": f"Bearer {token}"}
        )
        assert prefs.status_code == 403


async def test_every_plain_route_without_a_token_declaration_is_named(tmp_path: Path) -> None:
    from fastapi.routing import APIRoute
    from starlette.routing import Route

    async with hub_client(tmp_path) as (_client, app, _hub, _harness):
        plain: set[str] = set()
        for route in app.router.routes:
            inner = getattr(route, "original_router", None)
            routes = inner.routes if inner is not None else [route]
            for one in routes:
                if not isinstance(one, Route) or isinstance(one, APIRoute):
                    continue
                if getattr(one, "operation_id", None) or getattr(one, "allows_tokens", False):
                    continue
                for method in getattr(one, "methods", None) or {"GET"}:
                    if method not in ("HEAD", "OPTIONS"):
                        plain.add(f"{method} {one.path}")
        assert plain == {
            "DELETE /auth/account/oauth/grants/{grant_id}",
            "DELETE /auth/account/passkeys/{credential_id}",
            "DELETE /auth/account/sessions/{session_id}",
            "DELETE /auth/account/tokens/{token_id}",
            "DELETE /session",
            "DELETE /session/preferences/{key}",
            "GET /",
            "GET /.well-known/oauth-authorization-server",
            "GET /.well-known/oauth-protected-resource",
            "GET /.well-known/oauth-protected-resource/{rest:path}",
            "GET /.well-known/udl-audit-keys.json",
            "GET /accounts/callback",
            "GET /api-docs/{path:path}",
            "GET /favicon.ico",
            "GET /auth/account",
            "GET /auth/account/oauth/grants",
            "GET /auth/account/passkeys",
            "GET /auth/account/sessions",
            "GET /auth/account/tokens",
            "GET /auth/methods",
            "GET /auth/oauth/device",
            "GET /auth/oauth/requests/{request_id}",
            "GET /docs",
            "GET /healthz",
            "GET /oauth/authorize",
            "GET /openapi.json",
            "GET /readyz",
            "GET /redoc",
            "GET /session/preferences",
            "GET /session/workspaces",
            "GET /ui/assets/{path:path}",
            "GET /ui/generated.json",
            "GET /ui/plugins.json",
            "GET /ui/plugins/{name}/{path:path}",
            "GET /ui/{path:path}",
            "PATCH /auth/account/passkeys/{credential_id}",
            "POST /auth/account/confirm",
            "POST /auth/account/confirm/options",
            "POST /auth/account/password",
            "POST /auth/account/password/confirm",
            "POST /auth/account/password/setup",
            "POST /auth/account/sessions/sign-out-others",
            "POST /auth/account/tokens",
            "POST /auth/account/totp/confirm",
            "POST /auth/account/totp/setup",
            "POST /auth/device/approve",
            "POST /auth/device/inspect",
            "POST /auth/device/start",
            "POST /auth/device/status",
            "POST /auth/invite/accept",
            "POST /auth/invite/lookup",
            "POST /auth/invite/passkey/options",
            "POST /auth/invite/passkey/verify",
            "POST /auth/invite/password/options",
            "POST /auth/oauth/device",
            "POST /auth/oauth/requests/{request_id}",
            "POST /auth/passkeys/register/options",
            "POST /auth/passkeys/register/verify",
            "POST /auth/passkeys/sign-in/options",
            "POST /auth/passkeys/sign-in/verify",
            "POST /auth/reset/lookup",
            "POST /auth/reset/passkey/options",
            "POST /auth/reset/passkey/verify",
            "POST /auth/reset/password/accept",
            "POST /auth/reset/password/options",
            "POST /auth/sign-in",
            "POST /oauth/device_authorization",
            "POST /oauth/register",
            "POST /oauth/revoke",
            "POST /oauth/token",
            "POST /session",
            "PUT /session/preferences/{key}",
        }


def test_a_route_with_an_endpoint_and_no_route_refuses_a_token() -> None:
    assert (
        _token_route_allowed(Request({"type": "http", "method": "GET", "path": "/", "headers": []}))
        is True
    )
    assert (
        _token_route_allowed(
            Request(
                {
                    "type": "http",
                    "method": "GET",
                    "path": "/session/preferences",
                    "headers": [],
                    "endpoint": lambda: None,
                }
            )
        )
        is False
    )


async def test_the_preferences_class_picks_the_kind_and_validates(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (_client, _app, hub, harness):
        user = (await hub.list_records(User, RecordQuery(where={"handle": "alice"}, limit=1)))[0]
        prefs = Preferences(harness.db, hub=hub)
        with pytest.raises(ValueError, match="lowercase"):
            await prefs.set("Bad", {})
        with pytest.raises(ValueError, match="bytes of JSON"):
            await prefs.set("ok", {"text": "x" * MAX_VALUE_BYTES})
        with pytest.raises(NotAllowed):
            await prefs.all()
        agent = current_principal.set(
            Principal(kind=PrincipalKind.AGENT, name="a", role="implementer")
        )
        try:
            with pytest.raises(NotAllowed):
                await prefs.set("agent.key", {"one": 1})
        finally:
            current_principal.reset(agent)
        nameless = current_principal.set(
            Principal(kind=PrincipalKind.USER, name="alice", user_id=None)
        )
        try:
            with pytest.raises(NotAllowed):
                await prefs.set("nameless.key", {"one": 1})
        finally:
            current_principal.reset(nameless)
        owner = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            await prefs.set("owner.key", {"one": 1})
            assert await prefs.all() == {"owner.key": {"one": 1}}
            assert await harness.db.list_records(UIPreference, RecordQuery()) != []
        finally:
            current_principal.reset(owner)
        person = current_principal.set(
            Principal(kind=PrincipalKind.USER, name="alice", user_id=user.id)
        )
        try:
            await prefs.set("person.key", {"one": 1})
            assert await prefs.all() == {"person.key": {"one": 1}}
            assert await hub.list_records(PersonPreference, RecordQuery()) != []
            assert {
                record.key for record in await harness.db.list_records(UIPreference, RecordQuery())
            } == {"owner.key"}
        finally:
            current_principal.reset(person)


async def test_workspaces_menu_lists_what_a_signed_in_person_may_open(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, app, hub, _harness):
        await hub.upsert_record(Workspace(name="third"))
        await hub.upsert_record(Workspace(name="paused", status=WorkspaceStatus.SUSPENDED))
        await person_cookie(client, app, "bob")
        answer = await client.get("/session/workspaces")
        assert answer.status_code == 200, answer.text
        assert answer.json() == {"workspaces": ["default", "other"], "renamed": {}}
        await owner_cookie(client)
        answer = await client.get("/session/workspaces")
        assert answer.status_code == 200, answer.text
        assert answer.json() == {"workspaces": ["default", "other", "third"], "renamed": {}}


async def test_a_stream_workspace_in_the_address_and_a_different_header_are_refused(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _app, _hub, _harness):
        await owner_cookie(client)
        answer = await client.get(
            "/events/stream?workspace=other",
            headers={"X-UDL-Workspace": "default"},
        )
        assert answer.status_code == 403, answer.text
        assert answer.json()["code"] == "not_allowed"


def test_both_preference_kinds_have_the_right_scope_and_never_sync() -> None:
    from udl.db.records import RecordScope, SyncRule

    assert PersonPreference.scope is RecordScope.HUB
    assert PersonPreference.sync is SyncRule.NEVER
    assert PersonPreference.unique == (("user_id", "key"),)
    assert UIPreference.scope is RecordScope.RUNTIME
    assert UIPreference.sync is SyncRule.NEVER
    assert UIPreference.unique == (("key",),)
    assert PersonPreference.example().key == "menu.favourites"
    assert UIPreference.example().key == "menu.favourites"


async def ask_stream(app: FastAPI, token: str, workspace: str) -> int:
    started = asyncio.Event()
    status: list[int] = []
    incoming: asyncio.Queue[Message] = asyncio.Queue()

    async def receive() -> Message:
        return await incoming.get()

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            status.append(int(message["status"]))
            started.set()

    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/events/stream",
        "raw_path": b"/events/stream",
        "query_string": f"workspace={workspace}".encode(),
        "headers": [
            (b"host", b"127.0.0.1:8765"),
            (b"cookie", f"{SESSION_COOKIE}={token}".encode()),
        ],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8765),
    }
    task = asyncio.create_task(app(scope, receive, send))
    await asyncio.wait_for(started.wait(), 2)
    incoming.put_nowait({"type": "http.disconnect"})
    try:
        await asyncio.wait_for(task, 2)
    except TimeoutError:
        task.cancel()
    return status[0]


async def test_a_stream_opens_in_the_workspace_named_in_its_address(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, app, hub, _harness):
        await hub.upsert_record(Workspace(name="third"))
        await hub.upsert_record(Workspace(name="paused", status=WorkspaceStatus.SUSPENDED))
        await person_cookie(client, app, "bob")
        token = client.cookies.get(SESSION_COOKIE)
        assert token
        assert await ask_stream(app, token, "other") == 200
        for refused in ("third", "paused", "gone"):
            got = await ask_stream(app, token, refused)
            assert got in {403, 404}, (refused, got)


async def test_an_open_stream_closes_when_the_person_is_removed_from_its_workspace(
    tmp_path: Path,
) -> None:
    from udl.people.memberships import Memberships

    async with hub_client(tmp_path) as (client, app, hub, _harness):
        await person_cookie(client, app, "bob")
        token = client.cookies.get(SESSION_COOKIE)
        assert token
        started = asyncio.Event()
        ended = asyncio.Event()
        incoming: asyncio.Queue[Message] = asyncio.Queue()
        status: list[int] = []

        async def receive() -> Message:
            return await incoming.get()

        async def send(message: Message) -> None:
            if message["type"] == "http.response.start":
                status.append(int(message["status"]))
                started.set()
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                ended.set()

        scope: Scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/events/stream",
            "raw_path": b"/events/stream",
            "query_string": b"workspace=other",
            "headers": [
                (b"host", b"127.0.0.1:8765"),
                (b"cookie", f"{SESSION_COOKIE}={token}".encode()),
            ],
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 8765),
        }
        task = asyncio.create_task(app(scope, receive, send))
        try:
            await asyncio.wait_for(started.wait(), 2)
            assert status[0] == 200

            async def noop(_user: str, _workspace: str) -> None:
                return None

            memberships = Memberships(hub, on_removed=noop)
            assert await memberships.remove("bob", "other")
            await asyncio.wait_for(ended.wait(), 2)
        finally:
            incoming.put_nowait({"type": "http.disconnect"})
            try:
                await asyncio.wait_for(task, 2)
            except TimeoutError:
                task.cancel()
        answer = await client.get("/session/workspaces")
        assert answer.json() == {"workspaces": ["default"], "renamed": {}}


async def test_the_workspace_in_the_address_is_ignored_on_every_other_route() -> None:
    import re

    from udl.core.operations import current_workspace
    from udl.interfaces.api.app import CalledThroughTheAPI

    seen: list[str] = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append(current_workspace.get() or "default")

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(_message: Message) -> None:
        return None

    app = CalledThroughTheAPI(inner, stream_patterns=(re.compile("^/stream$"),))
    for path, expected in (("/other", "default"), ("/stream", "other")):
        scope: Scope = {
            "type": "http",
            "method": "GET",
            "path": path,
            "query_string": b"workspace=other",
            "headers": [],
        }
        await app(scope, receive, send)
        assert seen[-1] == expected

    # A request without a workspace goes to `default`, never to the person's last used one.
    await app(
        {"type": "http", "method": "GET", "path": "/other", "query_string": b"", "headers": []},
        receive,
        send,
    )
    assert seen[-1] == "default"
