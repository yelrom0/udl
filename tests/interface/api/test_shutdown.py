"""
-------------
- test_shutdown.py -
-------------

When the server is told to stop, a live stream ends by itself and closes its bus subscription
(42.12), before the lifespan shutdown closes the service.
"""

# System Imports
import asyncio
import os
import socket
import subprocess
import sys
import textwrap
import time
from collections.abc import AsyncIterator
from pathlib import Path

# Package Imports
import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.requests import Request
from starlette.routing import Route
from starlette.types import Message, Scope, Send

# Local Imports
from support.e2e import free_port
from support.interfaces import Harness
from support.tasks import held
from udl.config import APISettings, AutomationsSettings
from udl.errors import ErrorCode, ErrorInfo
from udl.interfaces.api.app import create_app


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(
        tmp_path,
        api=APISettings(allowed_output_roots=[tmp_path / "out"]),
        automations=AutomationsSettings(enabled=False, scripts_dir=tmp_path / "scripts"),
    )


@pytest.fixture
async def app(harness: Harness) -> AsyncIterator[FastAPI]:
    made = create_app(harness.settings, make_service=harness.service)
    async with held(made.router.lifespan_context(made)):
        yield made


async def test_stopping_ends_the_events_stream_and_closes_its_bus_subscription(
    app: FastAPI,
) -> None:
    started = asyncio.Event()
    gone = asyncio.Event()
    body: list[bytes] = []

    async def receive() -> Message:
        await gone.wait()
        return {"type": "http.disconnect"}

    ended: list[bool] = []

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            started.set()
        elif message["type"] == "http.response.body":
            body.append(message.get("body", b""))
            if not message.get("more_body", False):
                ended.append(True)

    serving = asyncio.create_task(app(_scope("/events/stream"), receive, send))
    await asyncio.wait_for(started.wait(), 2)
    service = app.state.service
    assert service.bus.listener_count == 1

    app.state.stopping.set()

    await asyncio.wait_for(serving, 2)
    assert service.bus.listener_count == 0
    assert gone.is_set() is False
    assert ended == [True]


def _scope(path: str, method: str = "GET") -> Scope:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1:8765")],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8765),
    }


def _recorder() -> tuple[list[Message], Send]:
    messages: list[Message] = []

    async def send(message: Message) -> None:
        messages.append(message)

    return messages, send


async def test_a_slow_request_that_finishes_within_the_grace_keeps_its_answer(
    app: FastAPI,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow(request: Request) -> JSONResponse:
        entered.set()
        await release.wait()
        return JSONResponse({"ok": True})

    app.router.routes.append(Route("/slow", slow))
    messages, send = _recorder()

    async def receive() -> Message:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    serving = asyncio.create_task(app(_scope("/slow"), receive, send))
    await asyncio.wait_for(entered.wait(), 2)
    app.state.stopping.set()
    await asyncio.sleep(0.05)
    release.set()
    await asyncio.wait_for(serving, 2)
    starts = [m for m in messages if m["type"] == "http.response.start"]
    bodies = [m for m in messages if m["type"] == "http.response.body"]
    assert starts[0]["status"] == 200
    assert b"ok" in b"".join(m.get("body", b"") for m in bodies)
    assert bodies[-1].get("more_body", False) is False


async def test_a_request_that_does_not_finish_in_the_grace_gets_a_503(app: FastAPI) -> None:
    entered = asyncio.Event()

    async def slow(request: Request) -> JSONResponse:
        entered.set()
        await asyncio.Event().wait()
        return JSONResponse({"ok": True})

    app.router.routes.append(Route("/slow", slow))
    messages, send = _recorder()

    async def receive() -> Message:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    serving = asyncio.create_task(app(_scope("/slow"), receive, send))
    await asyncio.wait_for(entered.wait(), 2)
    started = asyncio.get_running_loop().time()
    app.state.stopping.set()
    await asyncio.wait_for(serving, 5)
    elapsed = asyncio.get_running_loop().time() - started
    starts = [m for m in messages if m["type"] == "http.response.start"]
    bodies = [m for m in messages if m["type"] == "http.response.body"]
    assert starts[0]["status"] == 503
    headers = {name.lower(): value for name, value in starts[0]["headers"]}
    assert headers[b"connection"] == b"close"
    assert headers[b"retry-after"] == b"1"
    assert 2.5 <= elapsed <= 4.5
    info = ErrorInfo.model_validate_json(b"".join(m.get("body", b"") for m in bodies))
    assert info.code is ErrorCode.SERVER_BUSY
    assert "stopping" in info.message
    assert bodies[-1].get("more_body", False) is False


async def test_a_client_that_goes_away_while_not_stopping_ends_the_stream(app: FastAPI) -> None:
    started = asyncio.Event()
    gone = asyncio.Event()

    async def receive() -> Message:
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            started.set()

    serving = asyncio.create_task(app(_scope("/events/stream"), receive, send))
    await asyncio.wait_for(started.wait(), 2)
    assert app.state.service.bus.listener_count == 1
    gone.set()
    await asyncio.wait_for(serving, 2)
    assert app.state.service.bus.listener_count == 0


async def test_a_started_non_stream_response_is_left_incomplete_when_stopping(
    app: FastAPI,
) -> None:
    entered = asyncio.Event()

    async def slow(request: Request) -> StreamingResponse:
        async def body() -> AsyncIterator[bytes]:
            entered.set()
            yield b"partial"
            await asyncio.Event().wait()

        return StreamingResponse(body(), media_type="application/octet-stream")

    app.router.routes.append(Route("/slow", slow))
    messages, send = _recorder()

    async def receive() -> Message:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    serving = asyncio.create_task(app(_scope("/slow"), receive, send))
    await asyncio.wait_for(entered.wait(), 2)
    await asyncio.sleep(0.05)
    app.state.stopping.set()
    await asyncio.wait_for(serving, 5)
    bodies = [m for m in messages if m["type"] == "http.response.body"]
    assert bodies, messages
    assert any(m.get("more_body", False) for m in bodies)
    assert all(m.get("more_body", False) for m in bodies)


async def test_cancelling_the_middleware_task_propagates_cancellation(app: FastAPI) -> None:
    entered = asyncio.Event()

    async def slow(request: Request) -> JSONResponse:
        entered.set()
        await asyncio.Event().wait()
        return JSONResponse({"ok": True})

    app.router.routes.append(Route("/slow", slow))
    _, send = _recorder()

    async def receive() -> Message:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    serving = asyncio.create_task(app(_scope("/slow"), receive, send))
    await asyncio.wait_for(entered.wait(), 2)
    serving.cancel()
    with pytest.raises(asyncio.CancelledError):
        await serving


def _probe_script(tmp_path: Path) -> Path:
    script = tmp_path / "granian_stopping_probe.py"
    script.write_text(
        textwrap.dedent(
            """
            import asyncio
            import os

            from granian import Granian
            from granian.constants import Interfaces
            from starlette.applications import Starlette
            from starlette.responses import Response, StreamingResponse
            from starlette.routing import Route
            from udl.interfaces.api.stopping import StopRequests

            stopping = asyncio.Event()

            async def length(request):
                async def body():
                    yield b"partial"
                    await asyncio.sleep(60)
                return StreamingResponse(
                    body(), media_type="application/octet-stream", headers={"Content-Length": "100"}
                )

            async def chunked(request):
                async def body():
                    yield b"partial"
                    await asyncio.sleep(60)
                return StreamingResponse(body(), media_type="application/octet-stream")

            async def health(request):
                return Response("ok")

            async def stop(request):
                stopping.set()
                return Response("stopped")

            inner = Starlette(routes=[
                Route("/health", health),
                Route("/length", length),
                Route("/chunked", chunked),
                Route("/stop", stop),
            ])
            app = StopRequests(inner, stopping, grace=0.1)

            if __name__ == "__main__":
                Granian(
                    "granian_stopping_probe:app",
                    address="127.0.0.1",
                    port=int(os.environ["GRANIAN_PROBE_PORT"]),
                    interface=Interfaces.ASGI,
                    workers=1,
                ).serve()
            """
        )
    )
    return script


def _read_until(sock: socket.socket, marker: bytes) -> bytes:
    data = b""
    sock.settimeout(10)
    while marker not in data:
        chunk = sock.recv(65536)
        if not chunk:
            break
        data += chunk
    return data


def _run_abort_probe(tmp_path: Path, path: str) -> bytes:
    script = _probe_script(tmp_path)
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
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                httpx.get(f"{url}/health", timeout=1).raise_for_status()
                break
            except httpx.HTTPError:
                if process.poll() is not None or time.monotonic() > deadline:
                    output = process.stdout.read().decode() if process.stdout else ""
                    pytest.fail(f"Granian did not start:\n{output}")
                time.sleep(0.1)
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(
                f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".encode()
            )
            data = _read_until(sock, b"partial")
            httpx.get(f"{url}/stop", timeout=5).raise_for_status()
            sock.settimeout(5)
            try:
                while True:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    data += chunk
            except TimeoutError:
                pytest.fail("the connection stayed open after stopping")
            return data
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        if process.stdout is not None:
            process.stdout.close()


def test_a_started_non_stream_response_aborts_over_a_real_socket(tmp_path: Path) -> None:
    length = _run_abort_probe(tmp_path, "/length")
    head, _, body = length.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200")
    assert b"content-length: 100" in head.lower()
    assert body == b"partial"

    chunked = _run_abort_probe(tmp_path, "/chunked")
    head, _, body = chunked.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200")
    assert b"transfer-encoding: chunked" in head.lower()
    assert b"partial" in body
    assert b"0\r\n\r\n" not in body
