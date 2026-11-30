"""
------------------
- leaks_plain.py -
------------------

A probe for `test_conftest.py`, never collected on its own (its name isn't `test_*`): a test that
leaves an open socket in a reference cycle, with no fixture, so a child pytest shows what the
warning says without one.
"""

# System Imports
import gc
import socket

gc.disable()


def test_a_socket_is_left_open() -> None:
    """(The list holds itself and the socket, so only a collection frees them.)"""
    held: list[object] = [socket.socket()]
    held.append(held)
