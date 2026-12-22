"""
------------------
- test_static.py -
------------------

HttpStatic's plain requests (udl.fetch.ladder): what it does when a request is cancelled as its
connection is being made, and how it reaches the proxy the environment names
"""

# System Imports
import asyncio
import contextlib
import gc
import http.cookiejar
import socket
from collections.abc import Awaitable, Callable
from datetime import timedelta
from functools import partial

# Package Imports
import pytest

# Local Imports
from support.antibot import AntiBotSite
from udl.config import FetchSettings
from udl.fetch.ladder import HttpStatic
from udl.process import CancelToken

PROXY_VARIABLES = (
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
)
"""The variables httpx reads proxies from (both cases, and no-proxy)."""


async def _cancel_after_connect[**P, R](
    connect: Callable[P, Awaitable[R]],
    task: asyncio.Task[object],
    *args: P.args,
    **kwargs: P.kwargs,
) -> R:
    """`connect`, cancelling `task` the moment the connection is made."""
    made = await connect(*args, **kwargs)
    task.cancel()
    return made


def connected(port: int) -> list[socket.socket]:
    """The open client sockets connected to `port`."""
    found: list[socket.socket] = []
    for one in gc.get_objects():
        if not isinstance(one, socket.socket) or one.fileno() == -1:
            continue
        try:
            peer = one.getpeername()
        except OSError:
            continue
        if isinstance(peer, tuple) and peer[1] == port:
            found.append(one)
    return found


async def _wait_until_closed(port: int) -> None:
    """Wait for the sockets connected to `port` to close (the late close of a cancelled
    connect, which happens in the background after the cancel returns)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5
    while connected(port) and loop.time() < deadline:  # noqa: ASYNC110 - (a socket's close has no event)
        await asyncio.sleep(0.01)


async def _serve_proxy(seen: list[str]) -> tuple[str, asyncio.Server]:
    """A plain HTTP proxy on a free port of 127.0.0.1: records each request line and answers."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await reader.readuntil(b"\r\n\r\n")
        except asyncio.IncompleteReadError, ConnectionError:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
            return
        seen.append(request.split(b"\r\n", 1)[0].decode())
        body = b"through the proxy"
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: "
            + str(len(body)).encode()
            + b"\r\nConnection: close\r\n\r\n"
            + body
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return f"http://127.0.0.1:{port}", server


async def test_a_request_cancelled_as_its_connection_is_made_leaves_no_socket_open(
    antibot: AntiBotSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(anyio's happy-eyeballs connect opens the socket in a child task; cancelled as it
    connects, the awaiting request lost the stream, and the socket stayed open until garbage
    collection — the `::1` leak in 12.6's CI. Here the request is cancelled the moment its
    connection is made; the cancel returns at once, and the socket is closed once the connect
    finishes.)"""
    loop = asyncio.get_running_loop()
    static = HttpStatic(FetchSettings(timeout=timedelta(seconds=10)))
    task: asyncio.Task[object] = asyncio.create_task(
        static._get(  # pyright: ignore[reportPrivateUsage]
            antibot.url("/docs"), {}, http.cookiejar.CookieJar()
        )
    )
    monkeypatch.setattr(
        loop, "create_connection", partial(_cancel_after_connect, loop.create_connection, task)
    )

    with pytest.raises(asyncio.CancelledError):
        await task
    await _wait_until_closed(antibot.port)

    assert connected(antibot.port) == []


async def test_a_page_fetch_goes_through_the_proxy_in_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(HttpStatic gives its client no transport of its own, so httpx reads HTTP_PROXY from the
    environment and mounts a proxy transport, as it did before 12.6's fix.)"""
    seen: list[str] = []
    proxy, server = await _serve_proxy(seen)
    for name in PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTP_PROXY", proxy)
    static = HttpStatic(FetchSettings(timeout=timedelta(seconds=10)))
    try:
        page = await static.get(
            "http://proxied.invalid/page",
            headers={},
            jar=http.cookiejar.CookieJar(),
            cancel=CancelToken(),
        )
    finally:
        server.close()
        await server.wait_closed()

    assert page.status == 200
    assert page.body == b"through the proxy"
    assert seen == ["GET http://proxied.invalid/page HTTP/1.1"]


async def test_a_request_cancelled_as_its_proxy_connection_is_made_leaves_no_socket_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(Connects made through a proxy have the same guarantee: cancelled as the proxy connection
    is made, the request gets CancelledError at once and the socket is closed once the connect
    finishes.)"""
    seen: list[str] = []
    proxy, server = await _serve_proxy(seen)
    for name in PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTP_PROXY", proxy)
    port = server.sockets[0].getsockname()[1]
    loop = asyncio.get_running_loop()
    static = HttpStatic(FetchSettings(timeout=timedelta(seconds=10)))
    task: asyncio.Task[object] = asyncio.create_task(
        static._get(  # pyright: ignore[reportPrivateUsage]
            "http://proxied.invalid/page", {}, http.cookiejar.CookieJar()
        )
    )
    monkeypatch.setattr(
        loop, "create_connection", partial(_cancel_after_connect, loop.create_connection, task)
    )
    try:
        with pytest.raises(asyncio.CancelledError):
            await task
        await _wait_until_closed(port)

        assert connected(port) == []
    finally:
        server.close()
        await server.wait_closed()
