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
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

# Package Imports
import httpx
import pytest
from starlette.routing import BaseRoute
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Local Imports
from support.e2e import free_port
from support.interfaces import Harness
from udl.config import Settings, WebSettings
from udl.errors import ErrorCode, ErrorInfo
from udl.hub.config import HubSettings
from udl.interfaces.api.app import create_app
from udl.interfaces.body_limit import (
    BODY_LIMIT_AUTH,
    BODY_LIMIT_OTHER,
    BodyLimit,
    limit_for_path,
)

CHUNK = 64 * 1024


def _hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "public_url": "http://localhost:8765",
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "workspace_db": f"sqlite:///{tmp_path}/workspaces/{{workspace}}.db",
        }
    )


def _hub_harness(tmp_path: Path) -> Harness:
    return Harness(
        tmp_path,
        hub=_hub_settings(tmp_path),
        web=WebSettings(enabled=True),
    )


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


def _rss_mb() -> int:
    with Path("/proc/self/status").open() as status:
        for line in status:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) // 1024
    raise AssertionError("VmRSS is missing")


async def _peak_rss_during(call: Callable[[], Awaitable[None]]) -> int:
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
    for path in ("/auth/sign-in", "/session", "/auth/invite/lookup", "/oauth/token"):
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

    async def run() -> None:
        tasks = [asyncio.create_task(one_large()) for _ in range(100)]
        await asyncio.wait_for(settled.wait(), timeout=10)
        # A small request in the middle of them is still answered.
        status, _, _, _ = await _call(middleware, "/auth/small", body=b"{}")
        assert status == 200
        release.set()
        statuses.extend(await asyncio.gather(*tasks))

    rise = await _peak_rss_during(run)
    assert rise > 40, f"memory rose by {rise} MB; the 64 MB should be held"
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
    headers = {"Transfer-Encoding": "chunked"} if kind == "chunked" else {"Content-Length": "10"}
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
        status, _, _, read = await _call(app, path, chunks=chunks)
        outcome.extend([status, read])

    rise = await _peak_rss_during(send_big)
    assert rise < 10, f"memory rose by {rise} MB"
    assert outcome[0] == 413
    assert outcome[1] == limit // CHUNK + 1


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
