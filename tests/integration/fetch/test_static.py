"""
------------------
- test_static.py -
------------------

HttpStatic's plain requests (udl.fetch.ladder): what it does when a request is cancelled as its
connection is being made
"""

# System Imports
import asyncio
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


async def test_a_request_cancelled_as_its_connection_is_made_leaves_no_socket_open(
    antibot: AntiBotSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(anyio's happy-eyeballs connect opens the socket in a child task; cancelled as it
    connects, the awaiting request lost the stream, and the socket stayed open until garbage
    collection — the `::1` leak in 12.6's CI. Here the request is cancelled the moment its
    connection is made.)"""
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

    assert connected(antibot.port) == []
