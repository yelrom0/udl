"""
------------------
- leaks_trace.py -
------------------

A probe for `test_conftest.py`, never collected on its own (its name isn't `test_*`): a test that
leaves an open socket in a reference cycle, with the fixture `test_fetch.py` has, so a child pytest
shows what it reports. The socket is opened 40 frames deep inside an asyncio task, as anyio's
connect is: the udl caller is far back in the stack, so only a deep trace that drops the asyncio
noise names it.
"""

# System Imports
import asyncio
import gc
import socket

# Local Imports
from support import trace_sockets as _trace

trace_sockets = _trace.trace_sockets
"""The fixture under test (imported, so pytest applies it here)."""

gc.disable()


def _open(depth: int, held: list[object]) -> None:
    """(A deep stack, as anyio's happy-eyeballs connect has, so the udl caller is far back.)"""
    if depth:
        _open(depth - 1, held)
        return
    held.append(socket.socket())


async def _inside_a_task(held: list[object]) -> None:
    """(Open it as a task does, so asyncio's own frames fill the stack above the udl caller.)"""
    _open(40, held)


def test_a_socket_is_left_open() -> None:
    """(The list holds itself and the socket, so only a collection frees them.)"""
    held: list[object] = []
    held.append(held)
    asyncio.run(_inside_a_task(held))
