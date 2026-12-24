"""
------------------
- test_streams.py -
------------------

`guarded_stream` (32.7): a stream asks for its permission again at each check, ends when the
caller may no longer have it, and closes its source when it ends.
"""

# System Imports
import asyncio
import contextlib
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

# Package Imports
import pytest

# Local Imports
from udl.errors import NotAllowed
from udl.interfaces import streams
from udl.people.access_changes import notify_access_changed
from udl.people.principals import Principal, PrincipalKind, current_principal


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


async def test_a_stream_listens_before_its_opening_check_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check_started = asyncio.Event()
    release_check = asyncio.Event()
    queues: list[asyncio.Queue[str]] = []

    async def authenticate(_request: Any) -> None:
        return None

    async def require(_service: Any, _permission: str, _resource: str) -> None:
        check_started.set()
        await release_check.wait()

    monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
    monkeypatch.setattr(streams, "require_permission", require)
    monkeypatch.setattr(streams, "STREAM_RECHECK_SECONDS", 60.0)

    async def source() -> AsyncGenerator[str]:
        queue: asyncio.Queue[str] = asyncio.Queue()
        queues.append(queue)
        yield await queue.get()

    request: Any = SimpleNamespace()
    service: Any = SimpleNamespace()
    stream: AsyncGenerator[str] = streams.guarded_stream(request, service, "events.read", source())
    try:
        pending = asyncio.create_task(anext(stream))
        await asyncio.wait_for(check_started.wait(), 1)
        for queue in queues:
            queue.put_nowait("early")
        release_check.set()
        assert await asyncio.wait_for(pending, 1) == "early"
    finally:
        release_check.set()
        await stream.aclose()


async def test_a_refused_opening_check_sends_nothing_even_if_an_event_arrives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check_started = asyncio.Event()
    release_check = asyncio.Event()
    queues: list[asyncio.Queue[str]] = []
    closed = False

    async def authenticate(_request: Any) -> None:
        return None

    async def require(_service: Any, _permission: str, _resource: str) -> None:
        check_started.set()
        await release_check.wait()
        raise NotAllowed("not allowed")

    monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
    monkeypatch.setattr(streams, "require_permission", require)
    monkeypatch.setattr(streams, "STREAM_RECHECK_SECONDS", 60.0)

    async def source() -> AsyncGenerator[str]:
        nonlocal closed
        try:
            queue: asyncio.Queue[str] = asyncio.Queue()
            queues.append(queue)
            yield await queue.get()
        finally:
            closed = True

    request: Any = SimpleNamespace()
    service: Any = SimpleNamespace()
    stream: AsyncGenerator[str] = streams.guarded_stream(request, service, "events.read", source())
    try:
        pending = asyncio.create_task(anext(stream))
        await asyncio.wait_for(check_started.wait(), 1)
        for queue in queues:
            queue.put_nowait("early")
        release_check.set()
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(pending, 1)
        assert closed
    finally:
        release_check.set()
        await stream.aclose()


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


async def test_an_open_stream_ends_at_once_when_its_credential_is_revoked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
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
    monkeypatch.setattr(streams, "STREAM_RECHECK_SECONDS", 60.0)
    closed = False

    async def source() -> AsyncGenerator[int]:
        nonlocal closed
        try:
            await asyncio.Event().wait()
            yield 1
        finally:
            closed = True

    principal = Principal(kind=PrincipalKind.USER, name="alice", user_id=user_id, credential="tok")
    token = current_principal.set(principal)
    try:
        request: Any = SimpleNamespace()
        service: Any = SimpleNamespace()
        stream: AsyncGenerator[int] = streams.guarded_stream(
            request, service, "events.read", source()
        )
        pending = asyncio.create_task(anext(stream))
        await asyncio.sleep(0.05)
        notify_access_changed(user_id=user_id, credential="tok")
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(pending, 2)
        assert calls >= 1
        assert closed
    finally:
        current_principal.reset(token)


async def test_a_signal_for_another_credential_does_not_end_a_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    async def authenticate(_request: Any) -> None:
        return None

    async def require(_service: Any, _permission: str, _resource: str) -> None:
        nonlocal calls
        calls += 1

    monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
    monkeypatch.setattr(streams, "require_permission", require)
    monkeypatch.setattr(streams, "STREAM_RECHECK_SECONDS", 60.0)
    gate = asyncio.Event()

    async def source() -> AsyncGenerator[str]:
        yield "one"
        await gate.wait()
        yield "two"

    principal = Principal(kind=PrincipalKind.USER, name="alice", user_id=uuid4(), credential="tok")
    token = current_principal.set(principal)
    try:
        request: Any = SimpleNamespace()
        service: Any = SimpleNamespace()
        stream: AsyncGenerator[str] = streams.guarded_stream(
            request, service, "events.read", source()
        )
        assert await asyncio.wait_for(anext(stream), 1) == "one"
        pending = asyncio.create_task(anext(stream))
        await asyncio.sleep(0.05)
        notify_access_changed(user_id=uuid4(), credential="other")
        await asyncio.sleep(0.05)
        assert not pending.done()
        gate.set()
        assert await asyncio.wait_for(pending, 1) == "two"
        await stream.aclose()
    finally:
        current_principal.reset(token)


async def test_an_open_mcp_stream_ends_at_once_when_access_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import SecretStr
    from starlette.types import Message, Receive, Scope, Send

    from udl.config import APISettings, Settings
    from udl.errors import Unauthorized
    from udl.interfaces.api import app as api_app
    from udl.interfaces.api.app import KeyRequired
    from udl.interfaces.security import API_KEY_HEADER

    started = asyncio.Event()
    finished = asyncio.Event()

    async def inner(_scope: Scope, _receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        started.set()
        await asyncio.Event().wait()

    guarded = KeyRequired(inner, Settings(api=APISettings(api_key=SecretStr("k"))))

    async def receive() -> Message:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body" and not message.get("more_body", False):
            finished.set()

    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "query_string": b"",
        "headers": [
            (b"host", b"127.0.0.1:8765"),
            (API_KEY_HEADER.lower().encode(), b"k"),
        ],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8765),
        "app": SimpleNamespace(state=SimpleNamespace()),
    }
    serving = asyncio.create_task(guarded(scope, receive, send))
    await asyncio.wait_for(started.wait(), 2)

    async def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise Unauthorized("This credential is no longer valid")

    monkeypatch.setattr(api_app, "authenticate", refuse)
    notify_access_changed()
    await asyncio.wait_for(serving, 2)
    assert finished.is_set()


async def test_an_open_mcp_post_runs_to_its_end_and_its_answer_is_not_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import SecretStr
    from starlette.types import Message, Receive, Scope, Send

    from udl.config import APISettings, Settings
    from udl.errors import Unauthorized
    from udl.interfaces.api import app as api_app
    from udl.interfaces.api.app import KeyRequired
    from udl.interfaces.security import API_KEY_HEADER

    started = asyncio.Event()
    release = asyncio.Event()
    stored = asyncio.Event()
    finished = asyncio.Event()
    bodies: list[bytes] = []

    async def inner(_scope: Scope, _receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        started.set()
        await release.wait()
        stored.set()
        await send({"type": "http.response.body", "body": b"the answer", "more_body": False})

    guarded = KeyRequired(inner, Settings(api=APISettings(api_key=SecretStr("k"))))

    async def receive() -> Message:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body":
            bodies.append(message.get("body", b""))
            if not message.get("more_body", False):
                finished.set()

    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "query_string": b"",
        "headers": [
            (b"host", b"127.0.0.1:8765"),
            (API_KEY_HEADER.lower().encode(), b"k"),
        ],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8765),
        "app": SimpleNamespace(state=SimpleNamespace()),
    }
    serving = asyncio.create_task(guarded(scope, receive, send))
    await asyncio.wait_for(started.wait(), 2)

    async def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise Unauthorized("This credential is no longer valid")

    monkeypatch.setattr(api_app, "authenticate", refuse)
    notify_access_changed()
    await asyncio.sleep(0.05)
    assert not serving.done()
    release.set()
    await asyncio.wait_for(serving, 2)
    assert stored.is_set()
    assert finished.is_set()
    assert b"the answer" not in b"".join(bodies)


async def test_a_signal_that_leaves_access_in_place_keeps_the_stream_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = asyncio.Event()

    async def authenticate(_request: Any) -> None:
        return None

    async def require(_service: Any, _permission: str, _resource: str) -> None:
        return None

    monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
    monkeypatch.setattr(streams, "require_permission", require)
    monkeypatch.setattr(streams, "STREAM_RECHECK_SECONDS", 60.0)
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
        assert await asyncio.wait_for(anext(stream), 1) == "one"
        pending = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        notify_access_changed()
        await asyncio.sleep(0.05)
        assert not pending.done()
        gate.set()
        assert await asyncio.wait_for(pending, 1) == "two"
    finally:
        await stream.aclose()
    assert closed


@pytest.mark.parametrize("group", [False, True])
async def test_an_open_mcp_get_stream_ends_when_the_app_swallows_the_send_error(
    group: bool,
) -> None:
    from starlette.types import Message, Receive, Scope, Send

    from udl.errors import Unauthorized
    from udl.interfaces.streams import McpAccessStream

    started = asyncio.Event()
    trigger = asyncio.Event()
    finished = asyncio.Event()

    async def inner(_scope: Scope, _receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        started.set()
        await trigger.wait()

        async def send_event() -> None:
            await send({"type": "http.response.body", "body": b"event", "more_body": True})

        if group:
            with contextlib.suppress(ExceptionGroup):
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(send_event())
        else:
            with contextlib.suppress(Exception):
                await send_event()

    calls = 0

    async def recheck(_watcher: Any) -> Principal | Unauthorized | NotAllowed:
        nonlocal calls
        calls += 1
        if calls == 1:
            return Principal(kind=PrincipalKind.USER, name="alice", credential="tok")
        return Unauthorized("This credential is no longer valid")

    async def refuse(_error: Any) -> None:
        return None

    async def receive() -> Message:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body" and not message.get("more_body", False):
            finished.set()

    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8765),
    }
    stream = McpAccessStream(inner, scope, receive, "GET", send, recheck, refuse, lambda: None)
    serving = asyncio.create_task(stream.run())
    await asyncio.wait_for(started.wait(), 2)
    stream.watcher.changed = True
    trigger.set()
    await asyncio.wait_for(serving, 2)
    assert finished.is_set()


@pytest.mark.parametrize("where", ["before", "after", "nested", "swallowed"])
async def test_an_mcp_get_stream_ends_once_when_the_app_lets_the_end_through(
    where: str,
) -> None:
    from starlette.types import Message, Receive, Scope, Send

    from udl.errors import NotAllowed
    from udl.interfaces.streams import McpAccessStream

    user_id = uuid4()
    who = Principal(kind=PrincipalKind.USER, name="alice", user_id=user_id)
    sent: list[str] = []
    refused: list[str] = []
    calls = 0

    async def send(message: Message) -> None:
        sent.append(message["type"])

    async def recheck(_watcher: Any) -> Principal | NotAllowed:
        nonlocal calls
        calls += 1
        if calls == 1:
            return who
        return NotAllowed("ended")

    async def refuse(error: Any) -> None:
        refused.append(str(error))

    async def receive() -> Message:
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    start: Message = {"type": "http.response.start", "status": 200, "headers": []}
    body: Message = {"type": "http.response.body", "body": b"x", "more_body": True}

    async def inner(_scope: Scope, _receive: Receive, send: Send) -> None:
        notify_access_changed(user_id=user_id)
        await send(start)
        await send(body)

    async def nested(_scope: Scope, _receive: Receive, send: Send) -> None:
        async def send_start() -> None:
            await send(start)

        async def first() -> None:
            async with asyncio.TaskGroup() as group:
                group.create_task(send_start())

        notify_access_changed(user_id=user_id)
        async with asyncio.TaskGroup() as group:
            group.create_task(first())

    async def after_start(_scope: Scope, _receive: Receive, send: Send) -> None:
        await send(start)
        notify_access_changed(user_id=user_id)
        await send(body)

    async def swallowed(_scope: Scope, _receive: Receive, send: Send) -> None:
        notify_access_changed(user_id=user_id)
        with contextlib.suppress(Exception):
            await send(start)

    apps = {"before": inner, "after": after_start, "nested": nested, "swallowed": swallowed}
    token = current_principal.set(who)
    try:
        stream = McpAccessStream(
            apps[where],
            {"type": "http", "method": "GET"},
            receive,
            "GET",
            send,
            recheck,
            refuse,
            lambda: None,
        )
        await asyncio.wait_for(stream.run(), 2)
    finally:
        current_principal.reset(token)
    finishes = [one for one in sent if one == "http.response.body"]
    assert len(refused) + len(finishes) == 1


@pytest.mark.parametrize("where", ["before", "after"])
@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_an_mcp_app_error_of_its_own_is_raised_when_access_did_not_end(
    where: str, method: str
) -> None:
    from starlette.types import Message, Receive, Scope, Send

    from udl.interfaces.streams import McpAccessStream

    who = Principal(kind=PrincipalKind.USER, name="alice")

    async def recheck(_watcher: Any) -> Principal:
        return who

    async def refuse(_error: Any) -> None:
        return None

    async def receive() -> Message:
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(_message: Message) -> None:
        return None

    start: Message = {"type": "http.response.start", "status": 200, "headers": []}

    async def inner(_scope: Scope, _receive: Receive, send: Send) -> None:
        if where == "after":
            await send(start)
        raise ValueError("the app's own error")

    stream = McpAccessStream(
        inner,
        {"type": "http", "method": method},
        receive,
        method,
        send,
        recheck,
        refuse,
        lambda: None,
    )
    with pytest.raises(ValueError, match="the app's own error"):
        await asyncio.wait_for(stream.run(), 2)
