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

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            started.set()
        elif message["type"] == "http.response.body":
            body.append(message.get("body", b""))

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
