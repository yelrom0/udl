"""
--------------------
- trace_sockets.py -
--------------------

The fixture `tests/interface/api/test_fetch.py` has, shared with the probe that tests it: trace
allocations for one module, and as it ends report any socket still open with the traceback that
opened it, sockets a session fixture opened for the whole run included. The trace is deep (60
frames) and the report drops the test runner's own frames (pluggy, _pytest, asyncio), so a real
leak's udl caller — far back under anyio's connect — is named, not buried. Temporary
(fetch-leak-trace): once the `::1` socket leak names its opener, remove it.
"""

# System Imports
import gc
import linecache
import logging
import socket
import tracemalloc
from collections.abc import Iterable, Iterator

# Package Imports
import pytest

log = logging.getLogger(__name__)
"""The module's log: an unclosed socket is reported here as the module ends."""

_NOISE = ("/pluggy/", "/_pytest/", "/asyncio/")
"""Path fragments of the test runner's frames: dropped so the udl caller shows."""


def frames_text(frames: Iterable[tracemalloc.Frame]) -> str:
    """The frames as text (file, line and source), the test runner's own (pluggy, _pytest,
    asyncio) left out."""
    said: list[str] = []
    for frame in frames:
        if any(part in frame.filename for part in _NOISE):
            continue
        source = linecache.getline(frame.filename, frame.lineno).strip()
        said.append(f'  File "{frame.filename}", line {frame.lineno}\n    {source}\n')
    return "".join(said)


def _unclosed() -> list[str]:
    """What is still open, each with the traceback that opened it, as text (never the socket
    itself: a logged socket is kept alive by the record, and the leak would be hidden)."""
    said: list[str] = []
    for one in gc.get_objects():
        if not isinstance(one, socket.socket) or one.fileno() == -1:
            continue
        trace = tracemalloc.get_object_traceback(one)
        if trace is not None:
            said.append(f"UNCLOSED SOCKET {one!r} allocated at:\n{frames_text(trace)}")
    return said


@pytest.fixture(scope="module", autouse=True)
def trace_sockets() -> Iterator[None]:
    """(Trace this module's allocations, and as it ends name where any unclosed socket was
    opened. A no-op when tracing is already on, so a worker-wide trace is left alone.)"""
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start(60)
    try:
        yield
    finally:
        try:
            for said in _unclosed():
                log.warning("%s", said)
        finally:
            if not tracing:
                tracemalloc.stop()
