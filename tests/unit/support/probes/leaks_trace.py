"""
------------------
- leaks_trace.py -
------------------

A probe for `test_conftest.py`, never collected on its own (its name isn't `test_*`): a test that
leaves an open socket in a reference cycle, with the fixture `test_fetch.py` has, so a child pytest
shows what it reports. The socket is opened in a TaskGroup child task, as anyio's happy-eyeballs
connect does: the udl caller awaits the group in the parent task, so its frame is not on the
allocation stack at any depth — only the asyncio call graph names it.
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


async def _open_in_a_child_task(held: list[object]) -> None:
    """(Open the socket in a child task, as anyio's connect does, and keep it in a cycle so only
    a collection frees it.)"""
    held.append(socket.socket())
    held.append(held)


async def _open(held: list[object]) -> None:
    """(Await the child task, as the udl caller awaits anyio's connect.)"""
    async with asyncio.TaskGroup() as group:
        group.create_task(_open_in_a_child_task(held))


def test_a_socket_is_left_open() -> None:
    """(The list holds itself and the socket, so only a collection frees them.)"""
    held: list[object] = []
    asyncio.run(_open(held))
