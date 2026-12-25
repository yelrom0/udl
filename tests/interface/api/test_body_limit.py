"""
----------------------
- test_body_limit.py -
----------------------

A stranger cannot fill udl's memory with a large request body (61.8): the API's body limit is
64 KB on the routes that need no credential and 4 MB elsewhere, refused before reading when
Content-Length says so and counted while reading otherwise.
"""

# System Imports
import asyncio
import contextlib
import json
import os
import socket
import subprocess
import sys
import textwrap
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

# Package Imports
import httpx
import pytest
from fastapi import FastAPI, Request
from pydantic import SecretStr
from starlette.routing import BaseRoute
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Local Imports
from support.clock import FakeClock
from support.interfaces import Harness
from support.ports import free_port
from udl.config import APISettings, Settings, WebSettings
from udl.db.manager import DBManager
from udl.errors import ErrorCode, ErrorInfo
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.interfaces.body_limit import (
    BODY_LIMIT_AUTH,
    BODY_LIMIT_OTHER,
    BODY_MEMORY_CAP,
    BodyLimit,
    limit_for_path,
)
from udl.interfaces.web.sessions import SESSION_COOKIE, caller_known
from udl.people.principals import OWNER, current_principal
from udl.people.records import Membership, Role, User, UserStatus
from udl.people.sessions import PersonSessions
from udl.people.tokens import AccessTokens
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.records import Agent as AgentRecord
from udl.plugins.apps.orch.records import AgentRecords
from udl.plugins.apps.orch.tokens import issue_token
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import DATABASES

CHUNK = 64 * 1024


def _hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "public_url": "http://localhost:8765",
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "workspace_db": f"sqlite:///{tmp_path}/workspaces/{{workspace}}.db",
            "oauth": {"enabled": True},
        }
    )


def _hub_harness(tmp_path: Path) -> Harness:
    return Harness(
        tmp_path,
        api=APISettings(api_key=SecretStr(KEY)),
        hub=_hub_settings(tmp_path),
        web=WebSettings(enabled=True),
    )


KEY = "s3cret"
ORIGIN = "http://localhost:8765"
# Twenty bodies this size (each counted above the free 64 KB) fill the shared cap exactly
# (leaving 4 bytes), so a 1 MB request from a signed-in caller has no room unless the strangers
# are refused before their bytes are counted.
_STALLED_BODY = BODY_MEMORY_CAP // 20 - 1 + BODY_LIMIT_AUTH


def _body_limit_of(app: FastAPI) -> BodyLimit:
    node: object = app.middleware_stack
    while node is not None:
        if isinstance(node, BodyLimit):
            return node
        node = getattr(node, "app", None)
    raise AssertionError("BodyLimit middleware is not in the app's stack")


def _cookie_from(response: httpx.Response) -> str:
    for header in response.headers.get_list("set-cookie"):
        if header.startswith(f"{SESSION_COOKIE}="):
            return header.split(";", 1)[0].split("=", 1)[1]
    raise AssertionError("no session cookie")


async def _add_user(hub: DBManager, handle: str, *, hub_admin: bool = True) -> User:
    user = await hub.upsert_record(
        User(
            handle=handle,
            display_name=handle.title(),
            email=f"{handle}@example.com",
            status=UserStatus.ACTIVE,
            hub_admin=hub_admin,
        )
    )
    await hub.upsert_record(Membership(user=handle, workspace="default", role=Role.OWNER))
    return user


@asynccontextmanager
async def _hub_app(
    tmp_path: Path,
) -> AsyncGenerator[tuple[FastAPI, httpx.AsyncClient, DBManager, FakeClock, BodyLimit]]:
    clock = FakeClock()
    harness = Harness(
        tmp_path,
        clock=clock,
        api=APISettings(api_key=SecretStr(KEY)),
        hub=HubSettings.model_validate(
            {
                "enabled": True,
                "public_url": ORIGIN,
                "db": [
                    {
                        "name": "hub",
                        "plugin": "memory",
                        "url": "memory://",
                        "primary": True,
                    }
                ],
                "workspace_db": f"sqlite:///{tmp_path}/workspaces/{{workspace}}.db",
            }
        ),
        web=WebSettings(enabled=True),
    )
    harness.registry.register(DATABASES, SQLitePlugin)
    app = create_app(harness.settings, make_service=harness.service)

    @app.post("/_echo", operation_id="echo_test")
    async def echo(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    app.middleware_stack = app.build_middleware_stack()
    limit = _body_limit_of(app)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client,
    ):
        services = app.state.workspace_services
        assert services is not None
        hub: DBManager = services.hub
        await hub.upsert_record(Workspace(name="default"))
        await hub.upsert_record(Workspace(name="acme"))
        yield app, client, hub, clock, limit


def _walk_routes(routes: Sequence[BaseRoute]) -> list[BaseRoute]:
    found: list[BaseRoute] = []
    for route in routes:
        nested = getattr(route, "routes", None)
        if nested is not None:
            found.extend(_walk_routes(list(nested)))
        else:
            found.append(route)
    return found


def _routes() -> list[tuple[str, str, str]]:
    """Every POST/PUT/PATCH/DELETE route of a standalone udl and of a hub."""
    settings = Settings()
    hub_settings = settings.model_copy(
        update={
            "hub": HubSettings.model_validate(
                {
                    "enabled": True,
                    "public_url": "http://localhost:8765",
                    "db": [
                        {
                            "name": "hub",
                            "plugin": "memory",
                            "url": "memory://",
                            "primary": True,
                        }
                    ],
                    "workspace_db": "sqlite:///{workspace}.db",
                }
            )
        }
    )
    found: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for label, app_settings in (("standalone", settings), ("hub", hub_settings)):
        app = create_app(app_settings)
        for route in _walk_routes(list(app.routes)):
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None)
            if not path:
                continue
            if methods is None:
                write_methods = ["POST"]
            else:
                write_methods = [
                    method
                    for method in methods
                    if method.upper() in ("POST", "PUT", "PATCH", "DELETE")
                ]
            for method in write_methods:
                key = (label, method.upper(), path)
                if key not in seen:
                    seen.add(key)
                    found.append(key)
    return found


ROUTES = _routes()


def _scope(
    path: str,
    method: str = "POST",
    *,
    headers: dict[str, str] | None = None,
) -> Scope:
    sent_headers = [
        (b"host", b"localhost:8765"),
        (b"content-type", b"application/json"),
        (b"origin", b"http://localhost:8765"),
        (b"x-udl-csrf", b"1"),
    ]
    for name, value in (headers or {}).items():
        sent_headers.append((name.lower().encode(), value.encode()))
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "scheme": "http",
        "server": ("localhost", 8765),
        "client": ("203.0.113.9", 5555),
        "headers": sent_headers,
    }


async def _call(
    app: ASGIApp,
    path: str,
    method: str = "POST",
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    chunked: bool = False,
    chunks: int = 0,
) -> tuple[int, dict[str, str], dict[str, object] | None, int]:
    """Call the ASGI app; returns status, headers, JSON body and how many body chunks were read."""
    status = 0
    response_headers: dict[str, str] = {}
    body_parts: list[bytes] = []
    read = 0
    remaining = 1 if body is not None else chunks

    async def receive() -> Message:
        nonlocal read, remaining
        await asyncio.sleep(0)
        if remaining <= 0:
            return {"type": "http.request", "body": b"", "more_body": False}
        remaining -= 1
        read += 1
        if body is not None:
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.request", "body": b"x" * CHUNK, "more_body": remaining > 0}

    async def send(message: Message) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = int(message["status"])
            for name, value in message.get("headers", []):
                response_headers[name.decode().lower()] = value.decode()
        elif message["type"] == "http.response.body":
            body_parts.append(message.get("body", b""))

    if chunked:
        headers = {**(headers or {}), "Transfer-Encoding": "chunked"}
    await app(_scope(path, method, headers=headers), receive, send)
    payload: dict[str, object] | None = json.loads(b"".join(body_parts)) if body_parts else None
    return status, response_headers, payload, read


_HAS_PROC = Path("/proc/self/status").exists()


def _rss_mb() -> int:
    with Path("/proc/self/status").open() as status:
        for line in status:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) // 1024
    raise AssertionError("VmRSS is missing")


async def _peak_rss_during(call: Callable[[], Awaitable[None]]) -> int | None:
    if not _HAS_PROC:
        await call()
        return None
    before = _rss_mb()
    peak = before
    stop = asyncio.Event()

    async def watch() -> None:
        nonlocal peak
        while not stop.is_set():
            peak = max(peak, _rss_mb())
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=0.001)

    watcher = asyncio.create_task(watch())
    try:
        await call()
    finally:
        stop.set()
        await watcher
    return peak - before


def test_the_limit_is_64_kb_without_a_credential_and_4_mb_elsewhere() -> None:
    for path in (
        "/auth/sign-in",
        "/session",
        "/auth/invite/lookup",
        "/oauth/token",
        "/oauth/register",
    ):
        assert limit_for_path(path) == BODY_LIMIT_AUTH
    for path in ("/downloads", "/mcp", "/w/acme/mcp", "/sites", "/healthz"):
        assert limit_for_path(path) == BODY_LIMIT_OTHER


async def test_the_limit_leaves_lifespan_and_websockets_alone() -> None:
    seen: list[str] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append(scope["type"])

    async def receive() -> Message:
        raise AssertionError

    async def send(message: Message) -> None:
        raise AssertionError

    middleware = BodyLimit(app)
    await middleware({"type": "lifespan"}, receive, send)
    await middleware({"type": "websocket"}, receive, send)

    assert seen == ["lifespan", "websocket"]


async def test_bodies_up_to_64_kb_are_never_counted() -> None:
    held: list[int] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            if message["type"] != "http.request" or not message.get("more_body"):
                break
        held.append(middleware.held_bytes)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    middleware = BodyLimit(app)
    status, _, _, _ = await _call(middleware, "/other", body=b"x" * BODY_LIMIT_AUTH, chunked=True)
    assert status == 200
    assert held == [0]
    assert middleware.held_bytes == 0


async def test_the_shared_count_is_released_when_a_request_ends_in_every_way() -> None:
    seen: list[int] = []

    async def answered_app(scope: Scope, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            if message["type"] != "http.request" or not message.get("more_body"):
                break
        seen.append(middleware.held_bytes)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    middleware = BodyLimit(answered_app)
    status, _, _, _ = await _call(middleware, "/other", body=b"x" * (128 * 1024))
    assert status == 200
    assert seen == [128 * 1024 - BODY_LIMIT_AUTH]
    assert middleware.held_bytes == 0

    # Refused with a 413 after counting some bytes.
    big_seen: list[int] = []

    async def big_app(scope: Scope, receive: Receive, send: Send) -> None:
        while True:
            try:
                message = await receive()
            except BaseException:
                big_seen.append(middleware.held_bytes)
                raise
            if message["type"] != "http.request" or not message.get("more_body"):
                break
            big_seen.append(middleware.held_bytes)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    middleware = BodyLimit(big_app)
    status, _, _, _ = await _call(
        middleware, "/other", headers={"Transfer-Encoding": "chunked"}, chunks=65
    )
    assert status == 413
    assert max(big_seen) == BODY_LIMIT_OTHER - BODY_LIMIT_AUTH
    assert middleware.held_bytes == 0

    # The caller gone: the app stops when receive says disconnect.
    async def gone_app(scope: Scope, receive: Receive, send: Send) -> None:
        message = await receive()
        assert message["type"] == "http.request"
        assert middleware.held_bytes == 128 * 1024 - BODY_LIMIT_AUTH
        second = await receive()
        assert second["type"] == "http.disconnect"

    middleware = BodyLimit(gone_app)
    disconnect = False

    async def receive_disconnect() -> Message:
        nonlocal disconnect
        if not disconnect:
            disconnect = True
            return {"type": "http.request", "body": b"x" * (128 * 1024), "more_body": True}
        return {"type": "http.disconnect"}

    async def noop_send(message: Message) -> None:
        pass

    await middleware(_scope("/other"), receive_disconnect, noop_send)
    assert middleware.held_bytes == 0

    # An exception from the app.
    async def broken_app(scope: Scope, receive: Receive, send: Send) -> None:
        message = await receive()
        assert message["type"] == "http.request"
        assert middleware.held_bytes == 128 * 1024 - BODY_LIMIT_AUTH
        raise RuntimeError("broken")

    middleware = BodyLimit(broken_app)
    with pytest.raises(RuntimeError, match="broken"):
        await _call(middleware, "/other", body=b"x" * (128 * 1024))
    assert middleware.held_bytes == 0


async def test_a_hundred_large_bodies_at_once_stay_under_the_cap_and_small_ones_still_pass() -> (
    None
):
    release = asyncio.Event()
    statuses: list[int] = []
    finished = 0
    blocked = 0
    settled = asyncio.Event()

    def check_settled() -> None:
        if finished + blocked >= 100:
            settled.set()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        nonlocal blocked
        body: list[bytes] = []
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            body.append(bytes(message.get("body", b"")))
            if not message.get("more_body"):
                break
            if sum(len(part) for part in body) >= BODY_LIMIT_OTHER:
                blocked += 1
                check_settled()
                await release.wait()
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    middleware = BodyLimit(app)

    async def one_large() -> int:
        nonlocal finished
        status = 0
        try:

            async def receive() -> Message:
                await asyncio.sleep(0)
                return {"type": "http.request", "body": bytes(bytearray(CHUNK)), "more_body": True}

            async def send(message: Message) -> None:
                nonlocal status
                if message["type"] == "http.response.start":
                    status = int(message["status"])

            await middleware(_scope("/other"), receive, send)
            return status
        finally:
            finished += 1
            check_settled()

    peak_held = 0

    async def run() -> None:
        nonlocal peak_held
        tasks = [asyncio.create_task(one_large()) for _ in range(100)]
        await asyncio.wait_for(settled.wait(), timeout=10)
        peak_held = middleware.held_bytes
        # A small request in the middle of them is still answered.
        status, _, _, _ = await _call(middleware, "/auth/small", body=b"{}")
        assert status == 200
        release.set()
        statuses.extend(await asyncio.gather(*tasks))

    rise = await _peak_rss_during(run)
    assert peak_held >= BODY_MEMORY_CAP - BODY_LIMIT_OTHER, (
        f"only {peak_held} bytes were held; the 64 MB cap should be reached"
    )
    if rise is not None:
        assert rise < 80, f"memory rose by {rise} MB"
    assert statuses.count(200) == 16, statuses.count(200)
    assert statuses.count(503) == 84
    assert middleware.held_bytes == 0


async def test_one_byte_under_the_limit_passes_and_one_over_does_not() -> None:
    seen: list[int] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        total = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            total += len(message.get("body", b""))
            if not message.get("more_body"):
                break
        seen.append(total)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    middleware = BodyLimit(app)
    for path, limit in (("/auth/x", BODY_LIMIT_AUTH), ("/other", BODY_LIMIT_OTHER)):
        status, _, _, _ = await _call(
            middleware, path, headers={"Content-Length": str(limit - 1)}, body=b"x" * (limit - 1)
        )
        assert status == 200, path
        assert seen[-1] == limit - 1
        status, _, payload, read = await _call(
            middleware, path, headers={"Content-Length": str(limit + 1)}, body=b"x" * (limit + 1)
        )
        assert status == 413, path
        assert read == 0
        assert ErrorInfo.model_validate(payload).code is ErrorCode.REQUEST_TOO_LARGE
        assert payload is not None
        message = payload["message"]
        assert isinstance(message, str)
        assert ("64 KB" if limit == BODY_LIMIT_AUTH else "4 MB") in message


@pytest.mark.parametrize(("server", "method", "path"), ROUTES)
async def test_every_write_route_refuses_a_body_over_its_limit_before_reading(
    server: str, method: str, path: str
) -> None:
    settings = Settings()
    if server == "hub":
        settings = settings.model_copy(
            update={"hub": settings.hub.model_copy(update={"enabled": True})}
        )
    app = create_app(settings)
    concrete = path
    while "{" in concrete:
        start = concrete.index("{")
        end = concrete.index("}", start)
        concrete = concrete[:start] + "x" + concrete[end + 1 :]
    limit = limit_for_path(concrete)
    status, headers, payload, read = await _call(
        app,
        concrete,
        method,
        headers={"Content-Length": str(limit + 1)},
        chunks=0,
    )
    assert status == 413, (server, method, path)
    assert read == 0
    assert headers.get("connection") == "close"
    info = ErrorInfo.model_validate(payload)
    assert info.code is ErrorCode.REQUEST_TOO_LARGE
    assert ("64 KB" if limit == BODY_LIMIT_AUTH else "4 MB") in info.message


@pytest.mark.parametrize(
    ("path", "limit"),
    [
        ("/auth/sign-in", BODY_LIMIT_AUTH),
        ("/session", BODY_LIMIT_AUTH),
        ("/auth/invite/lookup", BODY_LIMIT_AUTH),
        ("/oauth/register", BODY_LIMIT_AUTH),
        ("/downloads", BODY_LIMIT_OTHER),
    ],
)
@pytest.mark.parametrize("kind", ["chunked", "wrong-content-length"])
async def test_the_bytes_are_counted_while_read_and_the_reading_stops_at_the_limit(
    tmp_path: Path, path: str, limit: int, kind: str
) -> None:
    harness = _hub_harness(tmp_path)
    app = create_app(harness.settings, make_service=harness.service)
    needed = limit // CHUNK + 3
    headers = {"X-API-Key": KEY}
    headers |= {"Transfer-Encoding": "chunked"} if kind == "chunked" else {"Content-Length": "10"}
    status, response_headers, payload, read = await _call(
        app,
        path,
        headers=headers,
        chunks=needed,
    )
    assert status == 413, (path, kind)
    assert response_headers.get("connection") == "close"
    assert ErrorInfo.model_validate(payload).code is ErrorCode.REQUEST_TOO_LARGE
    assert read == limit // CHUNK + 1


@pytest.mark.parametrize(
    ("path", "limit"),
    [
        ("/auth/sign-in", BODY_LIMIT_AUTH),
        ("/session", BODY_LIMIT_AUTH),
        ("/auth/invite/lookup", BODY_LIMIT_AUTH),
        ("/oauth/register", BODY_LIMIT_AUTH),
        ("/downloads", BODY_LIMIT_OTHER),
    ],
)
async def test_a_large_body_does_not_make_udl_keep_more_than_the_limit(
    tmp_path: Path, path: str, limit: int
) -> None:
    harness = _hub_harness(tmp_path)
    app = create_app(harness.settings, make_service=harness.service)
    # 20 MB sent in 64 KB chunks: before the limit, every chunk would be kept.
    chunks = (20 * 1024 * 1024) // CHUNK

    outcome: list[int] = []

    async def send_big() -> None:
        status, _, _, read = await _call(app, path, headers={"X-API-Key": KEY}, chunks=chunks)
        outcome.extend([status, read])

    rise = await _peak_rss_during(send_big)
    if rise is not None:
        assert rise < 10, f"memory rose by {rise} MB"
    assert outcome[0] == 413
    assert outcome[1] == limit // CHUNK + 1


async def test_a_body_error_inside_a_task_group_is_still_a_413_or_503() -> None:
    async def grouped(scope: Scope, receive: Receive, send: Send) -> None:
        async def read() -> None:
            while True:
                message = await receive()
                if not message.get("more_body"):
                    break

        async with asyncio.TaskGroup() as group:
            group.create_task(read())

    middleware = BodyLimit(grouped)
    status, _, payload, _ = await _call(
        middleware, "/other", headers={"Transfer-Encoding": "chunked"}, chunks=65
    )
    assert status == 413
    assert ErrorInfo.model_validate(payload).code is ErrorCode.REQUEST_TOO_LARGE
    assert middleware.held_bytes == 0

    busy = BodyLimit(grouped, memory_cap=0)
    status, _, payload, _ = await _call(
        busy, "/other", headers={"Transfer-Encoding": "chunked"}, chunks=2
    )
    assert status == 503
    assert ErrorInfo.model_validate(payload).code is ErrorCode.SERVER_BUSY
    assert busy.held_bytes == 0


async def _stalled_call(
    app: FastAPI, headers: dict[str, str], stall: asyncio.Event
) -> tuple[int, dict[str, str], dict[str, object] | None]:
    status = 0
    response_headers: dict[str, str] = {}
    body_parts: list[bytes] = []
    sent = False

    async def receive() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {
                "type": "http.request",
                "body": b"x" * _STALLED_BODY,
                "more_body": True,
            }
        await stall.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = int(message["status"])
            for name, value in message.get("headers", []):
                response_headers[name.decode().lower()] = value.decode()
        elif message["type"] == "http.response.body":
            body_parts.append(message.get("body", b""))

    await app(_scope("/downloads", "POST", headers=headers), receive, send)
    payload: dict[str, object] | None = json.loads(b"".join(body_parts)) if body_parts else None
    return status, response_headers, payload


@pytest.mark.parametrize("who", ["none", "wrong-key", "revoked-token", "ended-session"])
async def test_a_stranger_cannot_hold_body_bytes(tmp_path: Path, who: str) -> None:
    async with _hub_app(tmp_path) as (app, client, hub, clock, limit):
        headers: dict[str, str] = {}
        if who == "wrong-key":
            headers = {"X-API-Key": "wrong"}
        elif who == "revoked-token":
            await _add_user(hub, "alice")
            issued = await AccessTokens(hub, clock=clock).issue("alice", "revoked", scopes=["read"])
            await AccessTokens(hub).revoke(issued.access_token.id)
            headers = {"Authorization": f"Bearer {issued.token}"}
        elif who == "ended-session":
            signed = await client.post("/session", json={"api_key": KEY})
            assert signed.status_code == 204
            cookie = _cookie_from(signed)
            ended = await client.delete(
                "/session", headers={"Cookie": f"{SESSION_COOKIE}={cookie}"}
            )
            assert ended.status_code == 204
            headers = {"Cookie": f"{SESSION_COOKIE}={cookie}"}
        stall = asyncio.Event()
        tasks = [asyncio.create_task(_stalled_call(app, headers, stall)) for _ in range(20)]
        await asyncio.sleep(0)
        status, _, payload, _ = await _call(
            app, "/_echo", headers={"X-API-Key": KEY}, body=b"x" * (1024 * 1024)
        )
        assert status == 200, payload
        assert payload == {"size": 1024 * 1024}
        results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=10)
        assert [result[0] for result in results] == [401] * 20
        assert limit.held_bytes == 0
        stall.set()


async def test_a_refused_caller_stays_refused_on_the_next_receive() -> None:
    seen: list[BaseException] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        for _ in range(2):
            try:
                await receive()
            except BaseException as exc:  # noqa: BLE001 - _UnknownCaller is a BaseException
                seen.append(exc)
        if seen:
            raise seen[0]

    async def unknown(scope: Scope) -> bool:
        return False

    limit = BodyLimit(app, caller_known=unknown)
    status, headers, payload, _ = await _call(
        limit,
        "/downloads",
        headers={"Content-Length": str(2 * 1024 * 1024)},
        body=b"x" * CHUNK,
    )
    assert len(seen) == 2
    assert all(type(exc).__name__ == "_UnknownCaller" for exc in seen)
    assert status == 401
    assert headers.get("connection") == "close"
    assert ErrorInfo.model_validate(payload).code is ErrorCode.UNAUTHORIZED
    assert limit.held_bytes == 0


async def test_a_large_body_without_a_credential_gets_a_401_with_connection_close(
    tmp_path: Path,
) -> None:
    async with _hub_app(tmp_path) as (app, _client, _hub, _clock, limit):
        status, headers, payload, read = await _call(
            app, "/downloads", body=b"x" * (2 * 1024 * 1024)
        )
        assert status == 401
        assert headers.get("connection") == "close"
        assert ErrorInfo.model_validate(payload).code is ErrorCode.UNAUTHORIZED
        assert read == 1
        assert limit.held_bytes == 0
        status, headers, payload, read = await _call(
            app, "/downloads", headers={"Content-Length": str(2 * 1024 * 1024)}, chunks=0
        )
        assert status == 401
        assert headers.get("connection") == "close"
        assert ErrorInfo.model_validate(payload).code is ErrorCode.UNAUTHORIZED
        assert read == 0


async def test_a_large_body_passes_for_every_known_caller(tmp_path: Path) -> None:
    async with _hub_app(tmp_path) as (app, client, hub, clock, _limit):
        alice = await _add_user(hub, "alice", hub_admin=True)
        personal = await AccessTokens(hub, clock=clock).issue(
            "alice", "personal", scopes=["read", "write"]
        )
        services = app.state.workspace_services
        assert services is not None
        acme = await services.get("acme")
        await AgentRecords(AppRecords(acme.db)).save_agent(
            AgentRecord.model_validate({"name": "fake-a", "title": "Fake A", "runner": "fake"})
        )
        agent_token = await issue_token(acme, "fake-a")
        signed = await client.post("/session", json={"api_key": KEY})
        assert signed.status_code == 204
        server_cookie = _cookie_from(signed)
        person_cookie = await PersonSessions(hub, clock=clock).sign_in(
            alice, signed_in_with="password"
        )
        body = b"x" * BODY_LIMIT_OTHER
        cases = {
            "api-key": {"X-API-Key": KEY},
            "personal-token": {"Authorization": f"Bearer {personal.token}"},
            "agent-token": {"Authorization": f"Bearer {agent_token}", "X-UDL-Workspace": "acme"},
            "server-session": {"Cookie": f"{SESSION_COOKIE}={server_cookie}"},
            "person-session": {"Cookie": f"{SESSION_COOKIE}={person_cookie}"},
        }
        for name, headers in cases.items():
            status, _, payload, _ = await _call(app, "/_echo", headers=headers, body=body)
            assert status == 200, (name, payload)
            assert payload == {"size": BODY_LIMIT_OTHER}, name


async def test_a_udl_without_a_key_or_hub_knows_everybody() -> None:
    app = create_app(Settings())

    @app.post("/_echo", operation_id="echo_test")
    async def echo(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    app.middleware_stack = app.build_middleware_stack()
    status, _, payload, _ = await _call(app, "/_echo", body=b"x" * BODY_LIMIT_OTHER)
    assert status == 200, payload
    assert payload == {"size": BODY_LIMIT_OTHER}


async def test_caller_known_changes_nothing(tmp_path: Path) -> None:
    async with _hub_app(tmp_path) as (app, client, hub, clock, _limit):
        alice = await _add_user(hub, "alice", hub_admin=True)
        person_cookie = await PersonSessions(hub, clock=clock).sign_in(
            alice, signed_in_with="password"
        )
        signed = await client.post("/session", json={"api_key": KEY})
        assert signed.status_code == 204
        server_cookie = _cookie_from(signed)
        await clock.jump(timedelta(hours=2))
        [before_person] = await PersonSessions(hub, clock=clock).for_user(alice.id)
        before_server = await app.state.sessions.record(server_cookie)
        assert before_server is not None
        settings = app.state.settings
        people = app.state.people
        saved = current_principal.set(OWNER)
        try:
            for cookie, before, is_person in (
                (person_cookie, before_person, True),
                (server_cookie, before_server, False),
            ):
                scope = _scope("/_echo", "POST", headers={"Cookie": f"{SESSION_COOKIE}={cookie}"})
                scope["app"] = app
                request = Request(scope)
                assert await caller_known(settings, request, people=people)
                assert current_principal.get() is OWNER
                if is_person:
                    [after_person] = await PersonSessions(hub, clock=clock).for_user(alice.id)
                    assert after_person.last_seen_at == before.last_seen_at
                    assert after_person.expires_at == before.expires_at
                else:
                    after_server = await app.state.sessions.record(cookie)
                    assert after_server is not None
                    assert after_server.last_seen_at == before.last_seen_at
                    assert after_server.expires_at == before.expires_at
        finally:
            current_principal.reset(saved)


def _port_taken(output: str) -> bool:
    lowered = output.lower()
    return any(
        marker in lowered
        for marker in ("address already in use", "eaddrinuse", "failed to bind", "bind error")
    )


def test_real_granian_refuses_a_large_body_before_reading_it(tmp_path: Path) -> None:
    script = tmp_path / "granian_body_limit_probe.py"
    script.write_text(
        textwrap.dedent(
            """
            import os

            from granian import Granian
            from granian.constants import Interfaces
            from udl.config import (
                APISettings,
                AutomationsSettings,
                DBConnectionConfig,
                DBSettings,
                SecretsSettings,
                Settings,
                WebSettings,
            )
            from udl.hub.config import HubSettings
            from udl.interfaces.api.app import create_app

            port = int(os.environ["GRANIAN_PROBE_PORT"])
            settings = Settings(
                api=APISettings(host="127.0.0.1", port=port),
                db=DBSettings(
                    connections=[
                        DBConnectionConfig(
                            name="local", plugin="memory", url="memory://", primary=True
                        )
                    ]
                ),
                automations=AutomationsSettings(enabled=False),
                secrets=SecretsSettings(store="memory"),
                web=WebSettings(enabled=True),
                hub=HubSettings.model_validate(
                    {
                        "enabled": True,
                        "public_url": f"http://127.0.0.1:{port}",
                        "db": [
                            {
                                "name": "hub",
                                "plugin": "memory",
                                "url": "memory://",
                                "primary": True,
                            }
                        ],
                        "workspace_db": "sqlite:///__TMP__/w/{workspace}.db",
                    }
                ),
            )
            app = create_app(settings)

            if __name__ == "__main__":
                Granian(
                    "granian_body_limit_probe:app",
                    address="127.0.0.1",
                    port=port,
                    interface=Interfaces.ASGI,
                    workers=1,
                ).serve()
            """
        ).replace("__TMP__", str(tmp_path))
    )
    answers: list[str] = []
    for attempt in range(2):
        port = free_port()
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(
            [str(tmp_path), env["PYTHONPATH"]] if env.get("PYTHONPATH") else [str(tmp_path)]
        )
        env["GRANIAN_PROBE_PORT"] = str(port)
        process = subprocess.Popen(  # noqa: S603 - the interpreter running the tests
            [sys.executable, str(script)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
        )
        url = f"http://127.0.0.1:{port}"
        started = False
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    httpx.get(f"{url}/healthz", timeout=1).raise_for_status()
                    started = True
                    break
                except httpx.HTTPError:
                    if process.poll() is not None or time.monotonic() > deadline:
                        output = process.stdout.read().decode() if process.stdout else ""
                        if attempt == 0 and _port_taken(output):
                            break
                        pytest.fail(f"Granian did not start:\n{output}")
                    time.sleep(0.1)
            if not started:
                continue
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(
                    b"POST /auth/sign-in HTTP/1.1\r\n"
                    b"Host: 127.0.0.1\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Content-Length: 200000000\r\n\r\n"
                )
                answers.append(sock.recv(65536).decode("utf-8", errors="replace"))
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                with contextlib.suppress(OSError):
                    sock.sendall(
                        b"POST /auth/sign-in HTTP/1.1\r\n"
                        b"Host: 127.0.0.1\r\n"
                        b"Content-Type: application/json\r\n"
                        b"Origin: http://127.0.0.1\r\n"
                        b"X-UDL-CSRF: 1\r\n"
                        b"Transfer-Encoding: chunked\r\n\r\n"
                        + (b"10000\r\n" + b"x" * CHUNK + b"\r\n")
                        * 2
                    )
                answers.append(sock.recv(65536).decode("utf-8", errors="replace"))
            break
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
            if process.stdout is not None:
                process.stdout.close()
    else:
        pytest.fail("Granian could not bind a free port twice")
    answer, chunked_answer = answers
    assert answer.startswith("HTTP/1.1 413"), answer
    assert "connection: close" in answer.lower()
    assert chunked_answer.startswith("HTTP/1.1 413"), chunked_answer
