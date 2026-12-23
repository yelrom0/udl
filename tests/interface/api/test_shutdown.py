"""
-------------
- test_shutdown.py -
-------------

When the server is told to stop, a live stream ends by itself and closes its bus subscription
(42.12), before the lifespan shutdown closes the service.
"""

# System Imports
import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

# Package Imports
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.requests import Request
from starlette.routing import Route
from starlette.types import Message

# Local Imports
from support.interfaces import Harness
from support.tasks import held
from udl.config import APISettings, AutomationsSettings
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

    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/events/stream",
        "raw_path": b"/events/stream",
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1:8765")],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8765),
    }
    serving = asyncio.create_task(app(scope, receive, send))
    await asyncio.wait_for(started.wait(), 2)
    service = app.state.service
    assert len(service.bus._listeners) == 1

    app.state.stopping.set()

    await asyncio.wait_for(serving, 2)
    assert service.bus._listeners == []
    assert gone.is_set() is False
    assert ended == [True]


def _scope(path: str, method: str = "GET") -> dict[str, Any]:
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


def _recorder() -> tuple[list[Message], Any]:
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
    assert 2.5 <= elapsed <= 4.5
    from udl.errors import ErrorInfo

    info = ErrorInfo.model_validate_json(b"".join(m.get("body", b"") for m in bodies))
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
    assert len(app.state.service.bus._listeners) == 1
    gone.set()
    await asyncio.wait_for(serving, 2)
    assert app.state.service.bus._listeners == []
