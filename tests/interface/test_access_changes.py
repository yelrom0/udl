"""
-------------------------
- test_access_changes.py -
-------------------------

Real connections end when access ends: the event and download streams and an MCP connection
stop at once when a token, session, grant or membership goes away, and stay open when access
only grows.
"""

# System Imports
import asyncio
import secrets
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Final
from uuid import UUID

# Package Imports
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from starlette.types import Message

# Local Imports
from support.api import BASE_URL
from support.clock import FakeClock
from support.engine import script
from support.interfaces import SLOW, A, Harness
from support.oauth_clients import sign_in_client
from udl.automations.bus import NewEvent
from udl.config import APISettings, DBConnectionConfig, DBSettings, WebSettings
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.hub.config import HubSettings, WorkspaceSettings
from udl.hub.operations import HubOperations
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.interfaces.web.sessions import SESSION_COOKIE
from udl.people.access_changes import notify_access_changed
from udl.people.operations import (
    DeleteOAuthClientRequest,
    DisableUserRequest,
    RemoveMemberRequest,
    RevokeOAuthGrantRequest,
    SetMembershipRequest,
)
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import AccessToken, Membership, ProjectRole, Role, User, UserStatus
from udl.people.tokens import AccessTokens, hash_token
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.records import (
    Agent as AgentRecord,
)
from udl.plugins.apps.orch.records import (
    AgentRecords,
    AgentTokenRecords,
    Chat,
    ChatRecords,
    ChatTokenRecords,
    Project,
    ProjectMember,
)
from udl.plugins.apps.orch.tokens import issue_token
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


def hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [
                {
                    "name": "hub",
                    "plugin": "sqlite",
                    "url": f"sqlite:///{tmp_path / 'hub.db'}",
                    "primary": True,
                }
            ],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
            "public_url": ORIGIN,
            "oauth": {"enabled": True, "registration": "open"},
        }
    )


async def add_user(
    hub: DBManager,
    handle: str,
    *,
    role: Role = Role.MEMBER,
    workspace: str = "default",
) -> User:
    user = await hub.upsert_record(
        User(
            handle=handle,
            display_name=handle.title(),
            email=f"{handle}@example.com",
            status=UserStatus.ACTIVE,
        )
    )
    await hub.upsert_record(Membership(user=handle, workspace=workspace, role=role))
    return user


@asynccontextmanager
async def hub_client(
    tmp_path: Path, *, audit: dict[str, object] | None = None
) -> AsyncGenerator[tuple[httpx.AsyncClient, DBManager, Harness, FakeClock, FastAPI]]:
    clock = FakeClock()
    extra: dict[str, Any] = {} if audit is None else {"audit": audit}

    harness = Harness(
        tmp_path,
        clock=clock,
        api=APISettings(api_key=SecretStr(KEY)),
        hub=hub_settings(tmp_path),
        web=WebSettings(enabled=True),
        **extra,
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


class Stream:
    """An open ASGI stream: the bodies it sent and when it ended."""

    def __init__(self) -> None:
        self.bodies: list[str] = []
        self.started = asyncio.Event()
        self.finished = asyncio.Event()

    def text(self) -> str:
        return "".join(self.bodies)


async def open_stream(
    app: FastAPI,
    path: str,
    token: str | None = None,
    *,
    cookie: str | None = None,
    method: str = "GET",
    query: bytes = b"",
    body: bytes = b"",
    extra_headers: dict[str, str] | None = None,
) -> tuple[asyncio.Task[None], Stream]:
    """Open `path` on `app` as an ASGI request, authenticated by a bearer token or a cookie."""
    stream = Stream()
    incoming: asyncio.Queue[Message] = asyncio.Queue()
    if body:
        incoming.put_nowait({"type": "http.request", "body": body, "more_body": False})

    async def receive() -> Message:
        return await incoming.get()

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            stream.started.set()
        if message["type"] == "http.response.body":
            chunk = message.get("body", b"")
            if chunk:
                stream.bodies.append(chunk.decode("utf-8", "replace"))
            if not message.get("more_body", False):
                stream.finished.set()

    headers: list[tuple[bytes, bytes]] = [(b"host", b"127.0.0.1:8765")]
    if token is not None:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    if cookie is not None:
        headers.append((b"cookie", f"{SESSION_COOKIE}={cookie}".encode()))
    if body:
        headers.append((b"content-type", b"application/json"))
        headers.append((b"content-length", str(len(body)).encode()))
    for key, value in (extra_headers or {}).items():
        headers.append((key.lower().encode(), value.encode()))
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query,
        "headers": headers,
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8765),
    }
    task = asyncio.create_task(app(scope, receive, send))
    return task, stream


async def wait_for_text(stream: Stream, needle: str, *, within: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + within
    while needle not in stream.text():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"{needle!r} not in {stream.text()!r}")
        await asyncio.sleep(0.01)


async def end_stream(task: asyncio.Task[None], stream: Stream) -> None:
    await asyncio.wait_for(task, 2)
    assert stream.finished.is_set()


async def test_an_open_api_stream_ends_at_once_when_its_token_is_revoked(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (_client, hub, _harness, _clock, app):
        await add_user(hub, "alice", role=Role.MEMBER)
        token = await token_for(hub, "alice", scopes=("read",))
        task, stream = await open_stream(app, "/events/stream", token)
        await asyncio.wait_for(stream.started.wait(), 2)
        await asyncio.sleep(0.05)
        records = await AccessTokens(hub).list("alice")
        assert await AccessTokens(hub).revoke(records[0].id)
        await end_stream(task, stream)


async def test_an_event_stream_whose_access_ends_still_writes_its_closing_entry(
    tmp_path: Path,
) -> None:
    import hashlib

    from udl.audit.log import AuditLog

    async with hub_client(tmp_path, audit={"enabled": True}) as (
        _client,
        hub,
        _harness,
        _clock,
        app,
    ):
        await add_user(hub, "alice", role=Role.MEMBER)
        token = await token_for(hub, "alice", scopes=("read",))
        service = await app.state.workspace_services.get("default")
        task, stream = await open_stream(app, "/events/stream", token)
        await asyncio.wait_for(stream.started.wait(), 2)
        await service.bus.publish(NewEvent(type="custom.hello", data={"marker": "A"}))
        await wait_for_text(stream, "A")
        records = await AccessTokens(hub).list("alice")
        assert await AccessTokens(hub).revoke(records[0].id)
        await end_stream(task, stream)
        entries = await AuditLog(service.db, service.audit_log).entries()
        stream_entries = [one for one in entries if one.action.startswith("stream.")]
        assert [one.action for one in stream_entries] == ["stream.opened", "stream.closed"]
        _opened, closed = stream_entries
        assert closed.request["stream"] == "/events/stream"
        assert closed.request["items"] == 1
        assert closed.request["digest"] != hashlib.sha256().hexdigest()


async def test_the_event_published_right_after_a_revocation_never_arrives(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (_client, hub, _harness, _clock, app):
        await add_user(hub, "alice", role=Role.MEMBER)
        token = await token_for(hub, "alice", scopes=("read",))
        service = await app.state.workspace_services.get("default")
        task, stream = await open_stream(app, "/events/stream", token)
        await asyncio.wait_for(stream.started.wait(), 2)
        await service.bus.publish(NewEvent(type="custom.hello", data={"marker": "A"}))
        await wait_for_text(stream, "A")
        records = await AccessTokens(hub).list("alice")
        assert await AccessTokens(hub).revoke(records[0].id)
        await service.bus.publish(NewEvent(type="custom.hello", data={"marker": "B"}))
        await end_stream(task, stream)
        assert "B" not in stream.text()


async def _personal_token(hub: DBManager, app: FastAPI, user: User) -> tuple[str, str]:
    return "bearer", await token_for(hub, str(user.handle), scopes=("read",))


async def _end_personal_token(hub: DBManager, app: FastAPI, user: User, credential: str) -> None:
    for token in await AccessTokens(hub).list(str(user.handle)):
        await AccessTokens(hub).revoke(token.id)


async def _browser_session(hub: DBManager, app: FastAPI, user: User) -> tuple[str, str]:
    token = await app.state.person_sessions.sign_in(user, signed_in_with="password")

    return "cookie", token


async def _end_browser_session(hub: DBManager, app: FastAPI, user: User, credential: str) -> None:
    found = await app.state.person_sessions.check(credential)
    assert found is not None
    assert await app.state.person_sessions.revoke(found.id)


async def _end_everywhere(hub: DBManager, app: FastAPI, user: User, credential: str) -> None:
    assert await app.state.person_sessions.sign_out_everywhere(user.id) >= 1


async def _disable_user(hub: DBManager, app: FastAPI, user: User, credential: str) -> None:
    ops = HubOperations(app.state.workspace_services)
    await ops.disable_user(DisableUserRequest(user=str(user.handle)))


async def _remove_member(hub: DBManager, app: FastAPI, user: User, credential: str) -> None:
    ops = HubOperations(app.state.workspace_services)
    await ops.remove_member(RemoveMemberRequest(user=str(user.handle), workspace="default"))


async def _lower_role(hub: DBManager, app: FastAPI, user: User, credential: str) -> None:
    ops = HubOperations(app.state.workspace_services)
    await ops.set_membership(
        SetMembershipRequest(user=str(user.handle), workspace="default", role=Role.GUEST)
    )


async def _owner_session(hub: DBManager, app: FastAPI, user: User) -> tuple[str, str]:
    token = await app.state.sessions.sign_in("test browser")
    return "cookie", token


async def _end_owner_session(hub: DBManager, app: FastAPI, user: User, credential: str) -> None:
    await app.state.sessions.sign_out(credential)


Opener = Callable[[DBManager, FastAPI, User], Awaitable[tuple[str, str]]]
Ender = Callable[[DBManager, FastAPI, User, str], Awaitable[None]]

WAYS: Final[list[tuple[str, Opener, Ender]]] = [
    ("personal token", _personal_token, _end_personal_token),
    ("browser session", _browser_session, _end_browser_session),
    ("sign out everywhere", _browser_session, _end_everywhere),
    ("disable the user", _personal_token, _disable_user),
    ("remove the member", _personal_token, _remove_member),
    ("lower the role", _personal_token, _lower_role),
    ("owner's browser", _owner_session, _end_owner_session),
]


@pytest.mark.parametrize(("name", "opener", "ender"), WAYS, ids=[way[0] for way in WAYS])
async def test_every_way_of_ending_access_ends_the_event_stream_at_once(
    tmp_path: Path,
    name: str,
    opener: Opener,
    ender: Ender,
) -> None:
    async with hub_client(tmp_path) as (_client, hub, _harness, _clock, app):
        user = await add_user(hub, "alice", role=Role.MEMBER)
        service = await app.state.workspace_services.get("default")
        mode, credential = await opener(hub, app, user)
        if mode == "cookie":
            task, stream = await open_stream(app, "/events/stream", cookie=credential)
        else:
            task, stream = await open_stream(app, "/events/stream", credential)
        await asyncio.wait_for(stream.started.wait(), 2)
        await service.bus.publish(NewEvent(type="custom.hello", data={"marker": "A"}))
        await wait_for_text(stream, "A")
        await ender(hub, app, user, credential)
        await service.bus.publish(NewEvent(type="custom.hello", data={"marker": "B"}))
        await end_stream(task, stream)
        assert "B" not in stream.text()


async def test_a_raised_role_keeps_the_stream_open(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (_client, hub, _harness, _clock, app):
        user = await add_user(hub, "alice", role=Role.MEMBER)
        service = await app.state.workspace_services.get("default")
        token = await token_for(hub, "alice", scopes=("read",))
        task, stream = await open_stream(app, "/events/stream", token)
        await asyncio.wait_for(stream.started.wait(), 2)
        ops = HubOperations(app.state.workspace_services)
        await ops.set_membership(
            SetMembershipRequest(user=str(user.handle), workspace="default", role=Role.ADMIN)
        )
        await service.bus.publish(NewEvent(type="custom.hello", data={"marker": "A"}))
        await wait_for_text(stream, "A")
        assert not stream.finished.is_set()
        records = await AccessTokens(hub).list("alice")
        await AccessTokens(hub).revoke(records[0].id)
        await end_stream(task, stream)


async def test_another_credential_of_the_same_person_keeps_the_stream_open(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (_client, hub, _harness, _clock, app):
        await add_user(hub, "alice", role=Role.MEMBER)
        service = await app.state.workspace_services.get("default")
        token = await token_for(hub, "alice", scopes=("read",))
        other = await token_for(hub, "alice", scopes=("read",))
        task, stream = await open_stream(app, "/events/stream", token)
        await asyncio.wait_for(stream.started.wait(), 2)
        records = await AccessTokens(hub).list("alice")
        own_record = next(one for one in records if one.hash == hash_token(token))
        other_record = next(one for one in records if one.hash == hash_token(other))
        await AccessTokens(hub).revoke(other_record.id)
        await service.bus.publish(NewEvent(type="custom.hello", data={"marker": "A"}))
        await wait_for_text(stream, "A")
        assert not stream.finished.is_set()
        await AccessTokens(hub).revoke(own_record.id)
        await end_stream(task, stream)


async def test_a_revocation_whose_write_fails_raises_no_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raised: list[tuple[UUID | None, str | None, str | None]] = []
    original = notify_access_changed

    def spy(
        *, user_id: UUID | None = None, credential: str | None = None, handle: str | None = None
    ) -> None:
        raised.append((user_id, credential, handle))
        original(user_id=user_id, credential=credential, handle=handle)

    async def failed_delete(kind: object, record_id: UUID) -> bool:
        return False

    monkeypatch.setattr("udl.people.tokens.notify_access_changed", spy)
    async with hub_client(tmp_path) as (_client, hub, _harness, _clock, _app):
        await add_user(hub, "alice", role=Role.MEMBER)
        await token_for(hub, "alice", scopes=("read",))
        records = await AccessTokens(hub).list("alice")
        monkeypatch.setattr(hub, "delete_record", failed_delete)
        assert not await AccessTokens(hub).revoke(records[0].id)
        assert raised == []


async def test_a_change_by_another_process_ends_the_stream_at_the_next_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("udl.interfaces.streams.STREAM_RECHECK_SECONDS", 0.05)
    async with hub_client(tmp_path) as (_client, hub, harness, _clock, app):
        await add_user(hub, "alice", role=Role.MEMBER)
        token = await token_for(hub, "alice", scopes=("read",))
        records = await AccessTokens(hub).list("alice")
        task, stream = await open_stream(app, "/events/stream", token)
        await asyncio.wait_for(stream.started.wait(), 2)
        connection = next(c for c in hub.connections if c.plugin == "sqlite")
        settings = DBSettings(
            connections=[
                DBConnectionConfig(name="hub", plugin="sqlite", url=connection.url, primary=True)
            ]
        )
        second = DBManager(settings, harness.registry)
        await second.connect()
        try:
            assert await second.delete_record(AccessToken, records[0].id)
        finally:
            await second.close()
        await end_stream(task, stream)


async def test_a_running_mcp_write_finishes_but_its_answer_is_not_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    original = HubOperations.create_workspace

    async def slow(self: HubOperations, request: Any) -> Any:
        entered.set()
        await release.wait()
        return await original(self, request)

    import udl.hub.operations as hub_ops_module

    monkeypatch.setattr(HubOperations, "create_workspace", slow)
    monkeypatch.setattr(hub_ops_module, "_hub_operations", None)
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        user = await add_user(hub, "alice", role=Role.ADMIN)
        await hub.upsert_record(user.model_copy(update={"hub_admin": True}))
        token = await token_for(hub, "alice", scopes=("read", "write", "admin"))
        headers = await _mcp_headers_for(client, token=token)
        body = (
            b'{"jsonrpc":"2.0","id":2,"method":"tools/call",'
            b'"params":{"name":"create_workspace","arguments":{"name":"made"}}}'
        )
        task, stream = await open_stream(
            app,
            "/mcp",
            token,
            method="POST",
            body=body,
            extra_headers={**headers, "Accept": "application/json, text/event-stream"},
        )
        await asyncio.wait_for(entered.wait(), 5)
        records = await AccessTokens(hub).list("alice")
        await AccessTokens(hub).revoke(records[0].id)
        release.set()
        await end_stream(task, stream)
        assert "made" in [one.name for one in await hub.list_records(Workspace, RecordQuery())]
        assert "result" not in stream.text()


async def test_an_open_mcp_get_stream_ends_at_once_when_its_token_is_revoked(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        await add_user(hub, "alice", role=Role.MEMBER)
        token = await token_for(hub, "alice", scopes=("read", "write"))
        headers = {
            **MCP_HEADERS,
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        init = await client.post("/mcp", json=INITIALIZE, headers=headers)
        assert init.status_code == 200, init.text
        session_id = init.headers.get("mcp-session-id")
        assert session_id is not None
        session_headers = {
            **headers,
            "mcp-session-id": session_id,
            "MCP-Protocol-Version": "2025-06-18",
        }
        await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=session_headers,
        )
        task, stream = await open_stream(
            app,
            "/mcp",
            token,
            extra_headers={
                "Accept": "text/event-stream",
                "mcp-session-id": session_id,
                "MCP-Protocol-Version": "2025-06-18",
            },
        )
        await asyncio.sleep(0.1)
        records = await AccessTokens(hub).list("alice")
        assert await AccessTokens(hub).revoke(records[0].id)
        await end_stream(task, stream)


async def test_an_mcp_stream_whose_access_ends_still_writes_its_closing_entry(
    tmp_path: Path,
) -> None:
    import hashlib

    from udl.audit.log import AuditLog

    async with hub_client(tmp_path, audit={"enabled": True}) as (
        client,
        hub,
        _harness,
        _clock,
        app,
    ):
        await add_user(hub, "alice", role=Role.MEMBER)
        token = await token_for(hub, "alice", scopes=("read", "write"))
        headers = {
            **MCP_HEADERS,
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        init = await client.post("/mcp", json=INITIALIZE, headers=headers)
        assert init.status_code == 200, init.text
        session_id = init.headers.get("mcp-session-id")
        assert session_id is not None
        session_headers = {
            **headers,
            "mcp-session-id": session_id,
            "MCP-Protocol-Version": "2025-06-18",
        }
        await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=session_headers,
        )
        service = await app.state.workspace_services.get("default")
        task, stream = await open_stream(
            app,
            "/mcp",
            token,
            extra_headers={
                "Accept": "text/event-stream",
                "mcp-session-id": session_id,
                "MCP-Protocol-Version": "2025-06-18",
            },
        )
        await asyncio.sleep(0.1)
        records = await AccessTokens(hub).list("alice")
        assert await AccessTokens(hub).revoke(records[0].id)
        await end_stream(task, stream)
        entries = await AuditLog(service.db, service.audit_log).entries()
        stream_entries = [one for one in entries if one.action.startswith("stream.")]
        assert [one.action for one in stream_entries] == ["stream.opened", "stream.closed"]
        _opened, closed = stream_entries
        assert closed.request["stream"] == "/mcp"
        assert closed.request["items"] == 0
        assert closed.request["digest"] == hashlib.sha256().hexdigest()


async def _mcp_headers_for(
    client: httpx.AsyncClient,
    *,
    token: str | None = None,
    cookie: str | None = None,
) -> dict[str, str]:
    headers: dict[str, str] = dict(MCP_HEADERS)
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if cookie is not None:
        headers["Cookie"] = f"{SESSION_COOKIE}={cookie}"
    init = await client.post("/mcp", json=INITIALIZE, headers=headers)
    assert init.status_code == 200, init.text
    session_id = init.headers.get("mcp-session-id")
    assert session_id is not None
    headers["mcp-session-id"] = session_id
    headers["MCP-Protocol-Version"] = "2025-06-18"
    await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=headers,
    )
    return headers


async def _agent_token(hub: DBManager, app: FastAPI, user: User) -> tuple[str, str]:
    ws = await app.state.workspace_services.get("default")
    records = AppRecords(ws.db)
    await AgentRecords(records).save_agent(
        AgentRecord.model_validate({"name": "fake-a", "title": "Fake A", "runner": "fake"})
    )
    token = await issue_token(ws, "fake-a")
    return "bearer", token


async def _end_agent_token(hub: DBManager, app: FastAPI, user: User, credential: str) -> None:
    ws = await app.state.workspace_services.get("default")
    assert await AgentTokenRecords(AppRecords(ws.db)).delete_for("fake-a")


async def _chat_token(hub: DBManager, app: FastAPI, user: User) -> tuple[str, str]:
    ws = await app.state.workspace_services.get("default")
    records = AppRecords(ws.db)
    chat = await records.save(
        Chat.model_validate({"owner": f"user:{user.handle}", "runner": "fake", "title": "A chat"})
    )
    token = f"udl_chat_{secrets.token_urlsafe(24)}"
    await ChatTokenRecords(records).issue(chat, token)
    return "bearer", token


async def _end_chat_token(hub: DBManager, app: FastAPI, user: User, credential: str) -> None:
    ws = await app.state.workspace_services.get("default")
    records = AppRecords(ws.db)
    for chat in await ChatRecords(records).of(f"user:{user.handle}"):
        assert await ChatTokenRecords(records).delete_for(chat.id)


async def _oauth_grant(hub: DBManager, app: FastAPI, user: User) -> tuple[str, str]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE_URL
    ) as client:
        granted = await sign_in_client(client, app, user, workspace="default")
    app.state.oauth_test = granted
    return "bearer", granted.access_token


async def _end_oauth_grant(hub: DBManager, app: FastAPI, user: User, credential: str) -> None:
    ops = HubOperations(app.state.workspace_services)
    granted = app.state.oauth_test
    who = Principal(
        kind=PrincipalKind.USER,
        name=str(user.handle),
        user_id=user.id,
        workspace="default",
    )
    token = current_principal.set(who)

    try:
        await ops.revoke_oauth_grant(RevokeOAuthGrantRequest(grant_id=granted.grant.id))
    finally:
        current_principal.reset(token)


async def _end_oauth_revoke(hub: DBManager, app: FastAPI, user: User, credential: str) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE_URL
    ) as client:
        answer = await client.post("/oauth/revoke", data={"token": credential})
        assert answer.status_code == 200, answer.text


async def _end_oauth_refresh_twice(
    hub: DBManager, app: FastAPI, user: User, credential: str
) -> None:
    granted = app.state.oauth_test
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE_URL
    ) as client:
        data = {
            "grant_type": "refresh_token",
            "refresh_token": granted.refresh_token,
            "client_id": granted.client_id,
            "resource": f"{str(app.state.settings.hub.public_url).rstrip('/')}/mcp",
        }
        first = await client.post("/oauth/token", data=data)
        assert first.status_code == 200, first.text
        second = await client.post("/oauth/token", data=data)
        assert second.status_code == 400, second.text
        assert second.json()["error"] == "invalid_grant"


async def _end_oauth_client_deleted(
    hub: DBManager, app: FastAPI, user: User, credential: str
) -> None:
    ops = HubOperations(app.state.workspace_services)
    granted = app.state.oauth_test
    await ops.delete_oauth_client(DeleteOAuthClientRequest(client_id=granted.client_id))


MCP_ONLY_WAYS: Final[list[tuple[str, Opener, Ender]]] = [
    ("agent token", _agent_token, _end_agent_token),
    ("chat token", _chat_token, _end_chat_token),
    ("OAuth grant revoked", _oauth_grant, _end_oauth_grant),
    ("OAuth token revoked", _oauth_grant, _end_oauth_revoke),
    ("OAuth refresh reused", _oauth_grant, _end_oauth_refresh_twice),
    ("OAuth client deleted", _oauth_grant, _end_oauth_client_deleted),
]


MCP_GET_WAYS: Final[list[tuple[str, Opener, Ender]]] = [
    *MCP_ONLY_WAYS,
    *[
        way
        for way in WAYS
        if way[0] != "browser session"
        and way[0] != "sign out everywhere"
        and way[0] != "owner's browser"
    ],
]


@pytest.mark.parametrize(
    ("name", "opener", "ender"), MCP_GET_WAYS, ids=[way[0] for way in MCP_GET_WAYS]
)
async def test_every_way_of_ending_access_ends_an_mcp_get_stream_at_once(
    tmp_path: Path,
    name: str,
    opener: Opener,
    ender: Ender,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        await add_user(hub, "bob", role=Role.OWNER)
        user = await add_user(hub, "alice", role=Role.MEMBER)
        mode, credential = await opener(hub, app, user)
        if mode == "cookie":
            headers = await _mcp_headers_for(client, cookie=credential)
            task, stream = await open_stream(
                app,
                "/mcp",
                cookie=credential,
                extra_headers={"Accept": "text/event-stream", **headers},
            )
        else:
            headers = await _mcp_headers_for(client, token=credential)
            task, stream = await open_stream(
                app,
                "/mcp",
                credential,
                extra_headers={"Accept": "text/event-stream", **headers},
            )
        await asyncio.sleep(0.1)
        await ender(hub, app, user, credential)
        await end_stream(task, stream)


async def test_an_open_stream_ends_when_its_reader_leaves_the_group_that_gave_it_access(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        await add_user(hub, "alice", role=Role.GUEST)
        token = await token_for(hub, "alice", scopes=("read",))
        admin = {"X-API-Key": KEY, "X-UDL-Workspace": "default"}
        made = await client.put(
            "/roles/reader",
            json={
                "statements": [
                    {"effect": "allow", "permissions": ["events.read"], "resources": ["workspace"]}
                ]
            },
            headers=admin,
        )
        assert made.status_code == 200, made.text
        assert (await client.put("/groups/readers", json={}, headers=admin)).status_code == 200
        bound = await client.post(
            "/bindings",
            json={"subject": "group:readers", "role": "reader", "resource": "workspace"},
            headers=admin,
        )
        assert bound.status_code == 200, bound.text
        joined = await client.post(
            "/groups/readers/members", json={"member": "user:alice"}, headers=admin
        )
        assert joined.status_code == 200, joined.text
        task, stream = await open_stream(app, "/events/stream", token)
        await asyncio.wait_for(stream.started.wait(), 2)
        left = await client.delete("/groups/readers/members/user:alice", headers=admin)
        assert left.status_code == 200, left.text
        await end_stream(task, stream)


async def test_a_stream_ends_when_the_groups_binding_that_gave_it_access_is_removed(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        await add_user(hub, "alice", role=Role.GUEST)
        token = await token_for(hub, "alice", scopes=("read",))
        admin = {"X-API-Key": KEY, "X-UDL-Workspace": "default"}
        made = await client.put(
            "/roles/reader",
            json={
                "statements": [
                    {"effect": "allow", "permissions": ["events.read"], "resources": ["workspace"]}
                ]
            },
            headers=admin,
        )
        assert made.status_code == 200, made.text
        assert (await client.put("/groups/readers", json={}, headers=admin)).status_code == 200
        assert (
            await client.post(
                "/bindings",
                json={"subject": "group:readers", "role": "reader", "resource": "workspace"},
                headers=admin,
            )
        ).status_code == 200
        joined = await client.post(
            "/groups/readers/members", json={"member": "user:alice"}, headers=admin
        )
        assert joined.status_code == 200, joined.text
        task, stream = await open_stream(app, "/events/stream", token)
        await asyncio.wait_for(stream.started.wait(), 2)
        removed = await client.request(
            "DELETE",
            "/bindings",
            params={"subject": "group:readers", "role": "reader", "resource": "workspace"},
            headers=admin,
        )
        assert removed.status_code == 200, removed.text
        await end_stream(task, stream)


def test_notify_access_changed_refuses_a_bare_handle() -> None:
    from udl.people.access_changes import notify_access_changed

    with pytest.raises(ValueError, match="kind-prefixed"):
        notify_access_changed(handle="alice")


@pytest.mark.parametrize(
    ("principal", "handle"),
    [
        (Principal(kind=PrincipalKind.USER, name="alice"), "user:alice"),
        (Principal(kind=PrincipalKind.USER, name="alice"), "group:readers"),
        (Principal(kind=PrincipalKind.AGENT, name="bot"), "agent:bot"),
        (Principal(kind=PrincipalKind.AGENT, name="bot"), "group:readers"),
    ],
)
async def test_access_change_signals_reach_the_watcher_of_a_person_or_agent(
    principal: Principal, handle: str
) -> None:
    from udl.people.access_changes import AccessChanged, watch_access_changes

    watcher = watch_access_changes(principal)
    try:
        assert watcher.matches(AccessChanged(handle=handle))
    finally:
        watcher.close()


async def test_a_person_named_like_an_agent_is_not_woken_for_the_agent() -> None:
    from udl.people.access_changes import AccessChanged, watch_access_changes

    watcher = watch_access_changes(Principal(kind=PrincipalKind.USER, name="bot"))
    try:
        assert not watcher.matches(AccessChanged(handle="agent:bot"))
    finally:
        watcher.close()


async def test_a_signal_is_sent_before_the_event_and_a_failing_event_still_wakes(
    tmp_path: Path,
) -> None:
    from udl.people.access_changes import watch_access_changes
    from udl.people.groups import Groups

    async with hub_client(tmp_path) as (_client, hub, _harness, _clock, _app):
        await add_user(hub, "alice", role=Role.MEMBER)
        armed = False

        async def fail(*_: object) -> None:
            if armed:
                raise RuntimeError("the event bus is down")

        async def no_agent(_name: str) -> bool:
            return False

        groups = Groups(
            hub, workspace="default", on_changed=fail, agent_exists=no_agent
        )
        await groups.set("readers")
        watcher = watch_access_changes(Principal(kind=PrincipalKind.USER, name="alice"))
        armed = True
        try:
            with pytest.raises(RuntimeError):
                await groups.add("readers", "user:alice")
            assert watcher.changed
        finally:
            watcher.close()


_ACCESS_WAY_KINDS: Final = (
    "AccessToken",
    "OAuthGrant",
    "PersonSession",
    "WebSession",
    "Membership",
    "GroupMember",
    "AgentToken",
    "ChatToken",
    "ProjectMember",
    "User",
    "RoleBinding",
    "AccessRule",
    "CustomRole",
)
# Named like access records but not credentials or memberships: an agent's run and its log.
_ACCESS_KINDS: Final = (*_ACCESS_WAY_KINDS, "AgentSession", "SessionEvent", "MentionToken")
_RECORD_CALLS: Final = {"delete_record", "delete", "swap_record", "swap", "upsert_record", "save"}
# Functions that name an access record and call one of the six but do not end access.
_NO_SIGNAL_NEEDED: Final[dict[tuple[str, str], str]] = {
    ("auth/passkeys.py", "remove"): "removes a second factor, not a live session",
    ("auth/passkeys.py", "rename"): "renames a passkey, keeps access",
    ("hub/operations.py", "invite_user"): "a new invitation is made",
    ("people/memberships.py", "_ensure_owner"): "a new owner membership is made",
    ("people/oauth_server.py", "sweep_unused_clients"): "expired already",
    ("people/oauth_server.py", "_evict_registered"): "unused already",
    ("people/oauth_server.py", "_new_grant"): "a new grant is made",
    ("people/oauth_server.py", "refresh_grant"): "signals through _delete_grant",
    ("people/oauth_server.py", "_note_grant_used"): "only last used",
    ("people/roles.py", "save_role"): "the service operation signals after the write",
    ("people/roles.py", "delete_role"): "the service operation signals after the write",
    ("people/roles.py", "bind_role"): "the service operation signals after the write",
    ("people/roles.py", "unbind_role"): "the service operation signals after the write",
    ("people/roles.py", "delete_binding"): "the service operation signals after the write",
    ("people/roles.py", "set_access_rule"): "the service operation signals after the write",
    ("people/roles.py", "delete_access_rule"): "the service operation signals after the write",
    ("people/memberships.py", "_drop_person_access"): "the caller signals the membership end",
    ("people/sessions.py", "sign_in"): "a new session is made",
    ("people/sessions.py", "check_and_slide"): "expired already",
    ("people/sessions.py", "_check_after_lost_swap"): "expired already",
    ("people/sessions.py", "_sweep"): "expired already",
    ("people/tokens.py", "issue"): "a new token is made",
    ("people/tokens.py", "use"): "only last used",
    ("plugins/apps/orch/name_rewrite.py", "rewrite"): "renames a handle, keeps access",
    (
        "plugins/apps/orch/plugin.py",
        "person_removed",
    ): "removes project members in bulk; each delete signals",
    ("plugins/apps/orch/records.py", "touch"): "only last used",
    ("interfaces/web/people.py", "create_invited_account"): "a new account is made",
    ("interfaces/web/sessions.py", "sign_in"): "a new session is made",
    ("interfaces/web/sessions.py", "check"): "expired already",
    ("interfaces/web/sessions.py", "_sweep_sessions"): "expired already",
}


def test_every_access_record_change_is_in_a_function_that_signals() -> None:
    import ast

    source_root = Path(__file__).resolve().parents[2] / "src" / "udl"
    missing: list[tuple[str, str, str]] = []
    for path in source_root.rglob("*.py"):
        text = path.read_text()
        tree = ast.parse(text)
        relative = path.relative_to(source_root).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if (relative, node.name) in _NO_SIGNAL_NEEDED:
                continue
            named = any(
                isinstance(inner, ast.Name) and inner.id in _ACCESS_WAY_KINDS
                for inner in ast.walk(node)
            )
            if not named:
                continue
            calls = [
                inner.func.attr
                for inner in ast.walk(node)
                if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute)
            ]
            if not any(name in _RECORD_CALLS for name in calls):
                continue
            signals = any(
                isinstance(inner, ast.Call)
                and (
                    (
                        isinstance(inner.func, ast.Attribute)
                        and inner.func.attr in ("notify_access_changed", "_notify_user")
                    )
                    or (
                        isinstance(inner.func, ast.Name)
                        and inner.func.id == "notify_access_changed"
                    )
                )
                for inner in ast.walk(node)
            )
            if not signals:
                missing.append((relative, node.name, "record call without signal"))
    assert missing == []


def test_every_record_kind_named_like_access_is_in_the_access_kinds() -> None:
    from udl.db.records import record_kinds

    names = {kind.__name__ for kind in record_kinds()}
    access = {
        name
        for name in names
        if any(
            word in name.lower()
            for word in ("token", "session", "grant", "member", "binding", "rule", "role")
        )
    }
    assert access <= set(_ACCESS_KINDS), access - set(_ACCESS_KINDS)


async def test_an_open_download_stream_ends_at_once_when_its_token_is_revoked(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    hub_config = hub_settings(tmp_path).model_copy(
        update={"workspaces": {"default": WorkspaceSettings(local=True)}}
    )
    harness = Harness(
        tmp_path,
        clock=clock,
        api=APISettings(api_key=SecretStr(KEY), allowed_output_roots=[tmp_path]),
        hub=hub_config,
        web=WebSettings(enabled=True),
        probe_order=["http"],
        tools={"http": {**script({A: SLOW}), "chunk_size": 20}},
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
        user = await add_user(hub, "alice", role=Role.ADMIN)
        await hub.upsert_record(user.model_copy(update={"hub_admin": True}))
        token = await token_for(hub, "alice", scopes=("read", "write", "admin"))
        posted = await client.post(
            "/downloads", json={"urls": [A]}, headers={"Authorization": f"Bearer {token}"}
        )
        assert posted.status_code == 202, posted.text
        [job] = posted.json()["jobs"]
        task, stream = await open_stream(app, f"/downloads/{job['id']}/events", token)
        await wait_for_text(stream, "queued")
        records = await AccessTokens(hub).list("alice")
        assert await AccessTokens(hub).revoke(records[0].id)
        await end_stream(task, stream)
        later = await client.get(f"/downloads/{job['id']}", headers={"X-API-Key": KEY})
        assert later.status_code == 200
        assert later.json()["status"] != "cancelled"


async def test_a_guest_project_member_is_refused_on_events_and_mcp(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, app):
        await add_user(hub, "alice", role=Role.GUEST)
        records = AppRecords(app.state.service.db)
        await records.save(Project(name="udl", title="udl"))
        await records.save(ProjectMember(project="udl", user="alice", role=ProjectRole.GUEST))
        token = await token_for(hub, "alice", scopes=("read",))
        events = await client.get("/events/stream", headers={"Authorization": f"Bearer {token}"})
        assert events.status_code == 403, events.text
        assert events.json()["code"] == "not_allowed", events.text
        mcp = await client.post(
            "/mcp",
            json=INITIALIZE,
            headers={"Authorization": f"Bearer {token}", **MCP_HEADERS},
        )
        assert mcp.status_code == 403, mcp.text
        assert mcp.json()["code"] == "not_allowed", mcp.text
