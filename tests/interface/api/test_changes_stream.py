"""
----------------------
- test_changes_stream.py -
----------------------

/events/stream sends a `udl.changed` notice when a drawn record is written, with no content.
"""

# System Imports
import asyncio
import json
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
from udl.db.changes import ChangeNotice
from udl.db.models import DownloadRecord, Site
from udl.interfaces.api.app import create_app
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import Counter, Project, Task
from udl.plugins.registry import APPS


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    made = Harness(
        tmp_path,
        api=APISettings(allowed_output_roots=[tmp_path / "out"]),
        automations=AutomationsSettings(enabled=False, scripts_dir=tmp_path / "scripts"),
    )
    made.registry.register(APPS, Orch)
    return made


@pytest.fixture
async def app(harness: Harness) -> AsyncIterator[FastAPI]:
    made = create_app(harness.settings, make_service=harness.service)
    async with held(made.router.lifespan_context(made)):
        yield made


async def stream(app: FastAPI, count: int, then: Any) -> list[dict[str, Any]]:
    body: list[bytes] = []
    events: list[dict[str, Any]] = []
    gone = asyncio.Event()
    started = asyncio.Event()

    async def receive() -> Message:
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            started.set()
        elif message["type"] == "http.response.body":
            body.append(message.get("body", b""))
            events[:] = _sse(b"".join(body).decode())
            if len(events) >= count:
                gone.set()

    scope = {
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
    await asyncio.sleep(0.05)
    await then()
    await asyncio.wait_for(gone.wait(), 2)
    await asyncio.wait_for(serving, 2)
    return events[:count]


def _sse(text: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for block in text.split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if line and not line.startswith(":")
        )
        if fields:
            found.append(
                {"event": fields.get("event"), "data": json.loads(fields.get("data", "null"))}
            )
    return found


async def test_a_saved_task_sends_a_changed_notice(app: FastAPI) -> None:
    service = app.state.service

    async def happen() -> None:
        await service.db.upsert_record(Project(name="P", title="Project"))
        await service.db.upsert_record(Task(project="P", feature="F", key="T", title="Task"))

    heard = await stream(app, 2, happen)

    assert [found["event"] for found in heard] == ["udl.changed", "udl.changed"]
    assert heard[1]["data"] == {
        "workspace": "default",
        "kind": "orch_task",
        "resource": "feature:P/F",
    }


async def test_an_undrawn_record_sends_nothing(app: FastAPI) -> None:
    service = app.state.service

    async def happen() -> None:
        await service.db.upsert_record(Counter(project="P", prefix="c"))
        await service.db.upsert_record(Project(name="P", title="Project"))

    heard = await stream(app, 1, happen)

    assert heard == [
        {
            "event": "udl.changed",
            "data": {"workspace": "default", "kind": "orch_project", "resource": "project:P"},
        }
    ]


async def test_a_saved_site_and_a_download_send_their_notices(app: FastAPI) -> None:
    service = app.state.service

    async def happen() -> None:
        await service.db.upsert_site(Site.model_validate({"key": "example.com"}))
        await service.db.add_download(
            DownloadRecord.model_validate(
                {"url": "https://example.com/v/1", "site_key": "example.com"}
            )
        )

    heard = await stream(app, 2, happen)

    assert [found["data"] for found in heard] == [
        {"workspace": "default", "kind": "site", "resource": "workspace"},
        {"workspace": "default", "kind": "download", "resource": "workspace"},
    ]


async def test_a_lagged_reader_gets_the_lagged_marker(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = app.state.service

    async def lagging() -> AsyncIterator[ChangeNotice]:
        yield ChangeNotice(workspace="*", kind="*", resource="*")
        await asyncio.Event().wait()
        yield ChangeNotice(workspace="*", kind="*", resource="*")

    monkeypatch.setattr(service.db.changes, "notices", lagging)

    async def happen() -> None:
        await asyncio.sleep(0)

    heard = await stream(app, 1, happen)

    assert heard == [{"event": "lagged", "data": {"lagged": True}}]
