"""
---------------
- test_hub_mcp.py -
---------------

MCP calls on a real hub app: the API and MCP answer the same for a plugin's operations in every
workspace, and a call is held to the person's role and the workspace they chose.
"""

# System Imports
import asyncio
import json
import sqlite3
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager, closing, suppress
from pathlib import Path
from typing import Any, Final

# Package Imports
import anyio
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

# Local Imports
from support.accounts import connected, issued, with_fake_integration
from support.api import BASE_URL
from support.clock import FakeClock
from support.interfaces import Harness
from udl.audit.log import AuditLog
from udl.audit.models import AuditVia, DecidedBy
from udl.config import APISettings, Settings, WebSettings
from udl.core.jobs import InstanceLock
from udl.core.service import UDLService
from udl.db.records import RecordQuery
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import DATABASES

KEY = "s3cret"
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
            "public_url": BASE_URL,
        }
    )


@asynccontextmanager
async def hub_app(
    tmp_path: Path,
) -> AsyncGenerator[tuple[httpx.AsyncClient, FastAPI, Harness, FakeClock]]:
    clock = FakeClock()
    harness = Harness(
        tmp_path,
        clock=clock,
        api=APISettings(api_key=SecretStr(KEY)),
        hub=hub_settings(tmp_path),
        web=WebSettings(enabled=True),
        audit={"enabled": True},
    )
    harness.registry.register(DATABASES, SQLitePlugin)
    fakes = with_fake_integration(harness)
    calls = 0

    def make_service(config: Settings) -> UDLService:
        nonlocal calls
        calls += 1
        return UDLService(
            config,
            registry=harness.registry,
            clock=clock,
            secrets=harness.secrets,
            cookies=harness.cookies,
            http=harness.http,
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
        for name in ("alpha", "beta"):
            await hub.upsert_record(Workspace(name=name))
            service = await app.state.workspace_services.get(name)
            await connected(
                service,
                "work",
                credentials=issued(fakes.server, clock, scope="fake.read fake.write"),
                access=["read", "write"],
            )
            fakes.plugin.feed("work").add("hello")
        yield client, app, harness, clock


def rpc_answer(response: httpx.Response) -> dict[str, Any]:
    if response.headers.get("content-type", "").startswith("application/json"):
        return response.json()
    for line in response.text.splitlines():
        if line.startswith("data: "):
            return json.loads(line.removeprefix("data: "))
    raise AssertionError(f"no JSON-RPC answer in {response.text!r}")


async def mcp_session(
    client: httpx.AsyncClient, path: str, headers: dict[str, str]
) -> dict[str, str]:
    init = await client.post(path, json=INITIALIZE, headers={**MCP_HEADERS, **headers})
    assert init.status_code == 200, init.text
    session_id = init.headers.get("mcp-session-id")
    assert session_id is not None
    return {**headers, **MCP_HEADERS, "mcp-session-id": session_id}


async def call_tool(
    client: httpx.AsyncClient,
    path: str,
    headers: dict[str, str],
    name: str,
    arguments: dict[str, Any],
) -> httpx.Response:
    return await client.post(
        path,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        headers=headers,
    )


async def test_an_integrations_operations_answer_the_same_over_the_api_and_mcp_in_every_workspace(
    tmp_path: Path,
) -> None:
    async with hub_app(tmp_path) as (client, app, _harness, _clock):
        assert app is not None
        for workspace in ("alpha", "beta"):
            path = f"/w/{workspace}/mcp"
            api_headers = {"X-API-Key": KEY, "X-UDL-Workspace": workspace}
            headers = {"X-API-Key": KEY}
            session = await mcp_session(client, path, headers)
            for name, body in (
                ("fake_version", {}),
                ("fake_list_things", {"account": "work"}),
                ("fake_do_thing", {"account": "work", "text": f"made in {workspace}"}),
            ):
                api = await client.post(
                    f"/integrations/fake/{name.removeprefix('fake_')}",
                    json=body,
                    headers=api_headers,
                )
                assert api.status_code == 200, (workspace, name, api.status_code, api.text)
                tool = await call_tool(client, path, session, name, body)
                assert tool.status_code == 200, (workspace, name, tool.status_code, tool.text)
                answer = rpc_answer(tool)["result"]
                assert not answer.get("isError"), (workspace, name, answer)
                structured = answer.get("structuredContent")
                assert structured is not None, (workspace, name, answer)
                if name == "fake_version" or name == "fake_list_things":
                    assert structured == api.json(), (workspace, name)
                else:
                    assert structured["account"] == api.json()["account"]
                    assert structured["thing"]["text"] == api.json()["thing"]["text"]


async def test_an_mcp_client_connecting_writes_its_audit_entry(tmp_path: Path) -> None:
    async with hub_app(tmp_path) as (client, app, _harness, _clock):
        services = app.state.workspace_services
        workspace = (
            await services.hub.list_records(
                Workspace, RecordQuery(where={"name": "alpha"}, limit=1)
            )
        )[0]
        service = await services.get("alpha")
        path = "/w/alpha/mcp"
        await mcp_session(client, path, {"X-API-Key": KEY})
        log = AuditLog(service.db, str(workspace.id))
        entries = await log.entries()
        connected = [one for one in entries if one.action == "mcp.connected"]
        assert len(connected) == 1
        assert connected[0].via is AuditVia.MCP
        assert connected[0].by is DecidedBy.AI
        assert connected[0].request == {"name": "test", "version": "1"}


async def test_an_mcp_call_writes_its_audit_entry(tmp_path: Path) -> None:
    async with hub_app(tmp_path) as (client, app, _harness, _clock):
        services = app.state.workspace_services
        workspace = (
            await services.hub.list_records(
                Workspace, RecordQuery(where={"name": "alpha"}, limit=1)
            )
        )[0]
        service = await services.get("alpha")
        path = "/w/alpha/mcp"
        session = await mcp_session(client, path, {"X-API-Key": KEY})
        log = AuditLog(service.db, str(workspace.id))
        before = len(await log.entries())

        read = await call_tool(client, path, session, "fake_list_things", {"account": "work"})
        assert read.status_code == 200
        entries = await log.entries()
        assert len(entries) == before + 1
        assert entries[-1].action == "fake_list_things"

        changed = await call_tool(
            client, path, session, "fake_do_thing", {"account": "work", "text": "audited"}
        )
        assert changed.status_code == 200
        entries = await log.entries()
        assert len(entries) == before + 2
        assert entries[-1].action == "fake_do_thing"
        assert entries[-1].via is AuditVia.MCP


@pytest.mark.parametrize("interface", ["api", "mcp"])
@pytest.mark.parametrize("where", ["operation", "entry"])
async def test_an_audit_entry_is_written_when_the_caller_is_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interface: str, where: str
) -> None:
    async with asyncio.timeout(20), hub_app(tmp_path) as (client, app, _harness, _clock):
        services = app.state.workspace_services
        workspace = (
            await services.hub.list_records(
                Workspace, RecordQuery(where={"name": "alpha"}, limit=1)
            )
        )[0]
        service = await services.get("alpha")
        op = service.operations.get("fake_do_thing")
        original_op = op.method
        started = anyio.Event()
        release = anyio.Event()
        written = anyio.Event()
        original_append = AuditLog.append

        async def hold(self: AuditLog, entry: object) -> object:
            if getattr(entry, "action", "") != "fake_do_thing":
                return await original_append(self, entry)  # type: ignore[arg-type]
            if where == "entry":
                started.set()
                await release.wait()
            result = await original_append(self, entry)  # type: ignore[arg-type]
            written.set()
            return result

        monkeypatch.setattr(AuditLog, "append", hold)
        if where == "operation":

            async def wait(_service: UDLService, request: object) -> object:
                started.set()
                await release.wait()
                return await original_op(_service, request)

            object.__setattr__(op, "method", wait)
        if interface == "api":

            async def send() -> None:
                await client.post(
                    "/integrations/fake/do_thing",
                    json={"account": "work", "text": "cancelled"},
                    headers={"X-API-Key": KEY, "X-UDL-Workspace": "alpha"},
                )
        else:
            session = await mcp_session(client, "/w/alpha/mcp", {"X-API-Key": KEY})

            async def send() -> None:
                await call_tool(
                    client,
                    "/w/alpha/mcp",
                    session,
                    "fake_do_thing",
                    {"account": "work", "text": "cancelled"},
                )

        with anyio.fail_after(10):
            async with anyio.create_task_group() as tg:
                tg.start_soon(send)
                await started.wait()
                tg.cancel_scope.cancel()
                release.set()
            await written.wait()
        object.__setattr__(op, "method", original_op)
        log = AuditLog(service.db, str(workspace.id))
        entries = await log.entries()
        expected = ["mcp.connected", "fake_do_thing"] if interface == "mcp" else ["fake_do_thing"]
        assert [entry.action for entry in entries] == expected


async def test_an_mcp_call_cancelled_by_notification_after_its_change_still_writes_its_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_app(tmp_path) as (client, app, _harness, _clock):
        services = app.state.workspace_services
        workspace = (
            await services.hub.list_records(
                Workspace, RecordQuery(where={"name": "alpha"}, limit=1)
            )
        )[0]
        service = await services.get("alpha")
        op = service.operations.get("fake_do_thing")
        original_op = op.method
        started = anyio.Event()
        release = anyio.Event()
        written = anyio.Event()
        original_append = AuditLog.append

        async def watch(self: AuditLog, entry: Any) -> Any:
            result = await original_append(self, entry)
            if getattr(entry, "action", "") == "fake_do_thing":
                written.set()
            return result

        monkeypatch.setattr(AuditLog, "append", watch)

        async def wait(_service: UDLService, request: Any) -> Any:
            result = await original_op(_service, request)
            started.set()
            await release.wait()
            return result

        object.__setattr__(op, "method", wait)
        path = "/w/alpha/mcp"
        session = await mcp_session(client, path, {"X-API-Key": KEY})

        async def send() -> None:
            await call_tool(
                client,
                path,
                session,
                "fake_do_thing",
                {"account": "work", "text": "cancelled by notification"},
            )

        with anyio.fail_after(10):
            async with anyio.create_task_group() as tg:
                tg.start_soon(send)
                await started.wait()
                note = await client.post(
                    path,
                    json={
                        "jsonrpc": "2.0",
                        "method": "notifications/cancelled",
                        "params": {"requestId": 2},
                    },
                    headers=session,
                )
                assert note.status_code in (200, 202), note.text
                release.set()
                await written.wait()
                tg.cancel_scope.cancel()
        object.__setattr__(op, "method", original_op)
        log = AuditLog(service.db, str(workspace.id))
        entries = await log.entries()
        assert [entry.action for entry in entries if entry.action == "fake_do_thing"] == [
            "fake_do_thing"
        ]


async def test_the_hub_stopping_while_an_mcp_call_is_written_keeps_its_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with asyncio.timeout(20):
        stack = AsyncExitStack()
        client, _app, _harness, _clock = await stack.enter_async_context(hub_app(tmp_path))
        release = anyio.Event()
        call: asyncio.Task[httpx.Response] | None = None
        try:
            started = anyio.Event()
            original_append = AuditLog.append

            async def hold(self: AuditLog, entry: object) -> object:
                if getattr(entry, "action", "") != "fake_do_thing":
                    return await original_append(self, entry)  # type: ignore[arg-type]
                started.set()
                await release.wait()
                return await original_append(self, entry)  # type: ignore[arg-type]

            monkeypatch.setattr(AuditLog, "append", hold)
            path = "/w/alpha/mcp"
            session = await mcp_session(client, path, {"X-API-Key": KEY})
            call = asyncio.create_task(
                call_tool(
                    client,
                    path,
                    session,
                    "fake_do_thing",
                    {"account": "work", "text": "stopping"},
                )
            )
            await started.wait()

            async def release_soon() -> None:
                await asyncio.sleep(0.1)
                release.set()

            releaser = asyncio.create_task(release_soon())
            try:
                await stack.aclose()
            finally:
                await releaser
            with suppress(BaseException):
                await call
        finally:
            release.set()
            if call is not None and not call.done():
                call.cancel()
                with suppress(BaseException):
                    await call
            await stack.aclose()
        with closing(sqlite3.connect(tmp_path / "workspaces" / "alpha.db")) as raw:
            actions = [
                row[0]
                for row in raw.execute(
                    "SELECT json_extract(data, '$.action') FROM record_audit_entry ORDER BY seq"
                )
            ]
        assert "fake_do_thing" in actions


async def test_an_api_and_an_mcp_call_carry_the_request_origin_and_id(tmp_path: Path) -> None:
    async with hub_app(tmp_path) as (client, app, _harness, _clock):
        services = app.state.workspace_services
        workspace = (
            await services.hub.list_records(
                Workspace, RecordQuery(where={"name": "alpha"}, limit=1)
            )
        )[0]
        service = await services.get("alpha")
        log = AuditLog(service.db, str(workspace.id))

        api = await client.post(
            "/integrations/fake/do_thing",
            json={"account": "work", "text": "from api"},
            headers={
                "X-API-Key": KEY,
                "X-UDL-Workspace": "alpha",
                "X-Request-ID": "req-api-1",
                "User-Agent": "audit-api",
            },
        )
        assert api.status_code == 200, api.text
        assert api.headers.get("x-request-id") == "req-api-1"
        api_entry = (await log.entries())[-1]
        assert api_entry.origin.request_id == "req-api-1"
        assert api_entry.origin.user_agent == "audit-api"
        assert api_entry.origin.address is not None
        assert api_entry.origin.interface is AuditVia.API

        path = "/w/alpha/mcp"
        session = await mcp_session(
            client,
            path,
            {
                "X-API-Key": KEY,
                "X-Request-ID": "req-mcp-1",
                "User-Agent": "audit-mcp",
            },
        )
        changed = await call_tool(
            client, path, session, "fake_do_thing", {"account": "work", "text": "from mcp"}
        )
        assert changed.status_code == 200, changed.text
        assert changed.headers.get("x-request-id") == "req-mcp-1"
        mcp_entry = (await log.entries())[-1]
        assert mcp_entry.origin.request_id == "req-mcp-1"
        assert mcp_entry.origin.user_agent == "audit-mcp"
        assert mcp_entry.origin.address is not None
        assert mcp_entry.origin.interface is AuditVia.MCP


async def test_an_mcp_client_connecting_listing_tools_and_calling_a_tool_is_recorded(
    tmp_path: Path,
) -> None:
    from udl.audit.contents import load_content

    async with hub_app(tmp_path) as (client, app, _harness, _clock):
        services = app.state.workspace_services
        workspace = (
            await services.hub.list_records(
                Workspace, RecordQuery(where={"name": "alpha"}, limit=1)
            )
        )[0]
        service = await services.get("alpha")
        path = "/w/alpha/mcp"
        session = await mcp_session(client, path, {"X-API-Key": KEY})
        listed = await client.post(
            path,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=session,
        )
        assert listed.status_code == 200, listed.text
        answer = await call_tool(client, path, session, "fake_list_things", {"account": "work"})
        assert answer.status_code == 200, answer.text
        structured = rpc_answer(answer)["result"]["structuredContent"]
        entries = list(await AuditLog(service.db, str(workspace.id)).entries())
        connected = [one for one in entries if one.action == "mcp.connected"]
        assert len(connected) == 1
        assert connected[0].request == {"name": "test", "version": "1"}
        assert connected[0].by is DecidedBy.AI
        calls = [one for one in entries if one.action == "fake_list_things"]
        assert len(calls) == 1, [one.action for one in entries]
        call = calls[0]
        assert call.via is AuditVia.MCP
        assert call.by is DecidedBy.AI
        assert call.log == str(workspace.id)
        assert call.request == {
            "account": "work",
            "contains": "",
            "page": None,
            "limit": 50,
        }
        answered = await load_content(service.db, str(workspace.id), call.answered)
        assert answered == structured


async def test_an_mcp_client_connecting_with_awkward_words_is_recorded_cleanly(
    tmp_path: Path,
) -> None:
    from pydantic import SecretStr as PydanticSecretStr

    from udl.audit.redact import MASK
    from udl.plugins.secrets.base import SecretRef

    async with hub_app(tmp_path) as (client, app, harness, _clock):
        services = app.state.workspace_services
        workspace = (
            await services.hub.list_records(
                Workspace, RecordQuery(where={"name": "alpha"}, limit=1)
            )
        )[0]
        service = await services.get("alpha")
        await harness.secrets.set(SecretRef("test/secret"), PydanticSecretStr("supersecret"))
        path = "/w/alpha/mcp"
        initialize = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {
                    "name": "badname",
                    "version": 1.5,
                    "token": "ghp_" + "a" * 30,
                    "secret": "supersecret",
                    "long": "x" * 5000,
                },
            },
        }
        answer = await client.post(
            path,
            content=json.dumps(initialize).encode(),
            headers={**MCP_HEADERS, "X-API-Key": KEY, "Content-Type": "application/json"},
        )
        assert answer.status_code == 200, answer.text
        entries = await AuditLog(service.db, str(workspace.id)).entries()
        connected = [one for one in entries if one.action == "mcp.connected"]
        assert len(connected) == 1
        request = connected[0].request
        assert request["name"] == "badname"
        assert request["version"] == "1.5"
        assert request["token"] == MASK
        assert request["secret"] == MASK
        assert isinstance(request["long"], dict)
        assert request["long"]["length"] == 5000
        head = request["long"]["head"]
        assert isinstance(head, str)
        assert head.startswith("x" * 10)
