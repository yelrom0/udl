"""
--------------------
- trace_sockets.py -
--------------------

The fixture `tests/interface/api/test_fetch.py` has, shared with the probe that tests it: trace
allocations for one module, and as it ends report any socket still open with the traceback that
opened it, sockets a session fixture opened for the whole run included. Temporary
(fetch-leak-trace): once the `::1` socket leak names its opener, remove it.
"""

# System Imports
import gc
import logging
import socket
import tracemalloc
from collections.abc import Iterator

# Package Imports
import pytest

log = logging.getLogger(__name__)
"""The module's log: an unclosed socket is reported here as the module ends."""


def _unclosed() -> list[str]:
    """What is still open, each with the traceback that opened it, as text (never the socket
    itself: a logged socket is kept alive by the record, and the leak would be hidden)."""
    said: list[str] = []
    for one in gc.get_objects():
        if not isinstance(one, socket.socket) or one.fileno() == -1:
            continue
        trace = tracemalloc.get_object_traceback(one)
        if trace is not None:
            said.append(f"UNCLOSED SOCKET {one!r} allocated at:\n{''.join(trace.format())}")
    return said


@pytest.fixture(scope="module", autouse=True)
def trace_sockets() -> Iterator[None]:
    """(Trace this module's allocations, and as it ends name where any unclosed socket was
    opened. A no-op when tracing is already on, so a worker-wide trace is left alone.)"""
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start(25)
    try:
        yield
    finally:
        try:
            for said in _unclosed():
                log.warning("%s", said)
        finally:
            if not tracing:
                tracemalloc.stop()
