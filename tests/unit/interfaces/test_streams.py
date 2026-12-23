"""
------------------
- test_streams.py -
------------------

`guarded_stream` (32.7): a stream asks for its permission again at each check, ends when the
caller may no longer have it, and closes its source when it ends.
"""

# System Imports
import asyncio
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any

# Package Imports
import pytest

# Local Imports
from udl.errors import NotAllowed
from udl.interfaces import streams


async def test_an_open_stream_ends_at_the_next_check_when_the_caller_may_not_have_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    async def authenticate(_request: Any) -> None:
        return None

    async def require(_service: Any, _permission: str, _resource: str) -> None:
        nonlocal calls
        calls += 1
        if calls >= 2:
            raise NotAllowed("no longer allowed")

    monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
    monkeypatch.setattr(streams, "require_permission", require)
    monkeypatch.setattr(streams, "STREAM_RECHECK_SECONDS", 0.001)
    closed = False

    async def source() -> AsyncGenerator[int]:
        nonlocal closed
        try:
            await asyncio.Event().wait()
            yield 1
        finally:
            closed = True

    request: Any = SimpleNamespace()
    service: Any = SimpleNamespace()
    heard: list[int] = [
        one async for one in streams.guarded_stream(request, service, "events.read", source())
    ]
    assert heard == []
    assert calls >= 2
    assert closed


async def test_a_stream_that_still_may_keeps_its_events_across_a_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    gate = asyncio.Event()

    async def authenticate(_request: Any) -> None:
        return None

    async def require(_service: Any, _permission: str, _resource: str) -> None:
        nonlocal calls
        calls += 1

    monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
    monkeypatch.setattr(streams, "require_permission", require)
    monkeypatch.setattr(streams, "STREAM_RECHECK_SECONDS", 0.001)
    closed = False

    async def source() -> AsyncGenerator[str]:
        nonlocal closed
        try:
            yield "one"
            await gate.wait()
            yield "two"
        finally:
            closed = True

    request: Any = SimpleNamespace()
    service: Any = SimpleNamespace()
    stream: AsyncGenerator[str] = streams.guarded_stream(request, service, "events.read", source())
    try:
        first = await asyncio.wait_for(anext(stream), 1)
        pending = asyncio.create_task(anext(stream))
        for _ in range(200):
            if calls >= 1:
                break
            await asyncio.sleep(0.001)
        assert calls >= 1
        gate.set()
        second = await asyncio.wait_for(pending, 1)
        assert (first, second) == ("one", "two")
    finally:
        await stream.aclose()
    assert closed
