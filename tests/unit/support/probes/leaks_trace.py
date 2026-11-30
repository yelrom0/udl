"""
------------------
- leaks_trace.py -
------------------

A probe for `test_conftest.py`, never collected on its own (its name isn't `test_*`): a test that
leaves an open socket in a reference cycle, with the fixture `test_fetch.py` has, so a child pytest
shows what it reports.
"""

# System Imports
import gc
import socket

# Local Imports
from support import trace_sockets as _trace

trace_sockets = _trace.trace_sockets
"""The fixture under test (imported, so pytest applies it here)."""

gc.disable()


def test_a_socket_is_left_open() -> None:
    """(The list holds itself and the socket, so only a collection frees them.)"""
    held: list[object] = [socket.socket()]
    held.append(held)
