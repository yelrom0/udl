"""
--------------------
- trace_sockets.py -
--------------------

The fixture `tests/interface/api/test_fetch.py` has, shared with the probe that tests it: as the
module ends, report any socket still open — where it was allocated (tracemalloc) and, more to the
point, the asyncio call graph that opened it. anyio's happy-eyeballs connect opens the socket in a
`start_soon` child task, so the udl caller is not on the recorded stack at any depth;
`asyncio.format_call_graph()` follows awaiters across tasks and names it. Temporary
(fetch-leak-trace): once the `::1` socket leak names its opener, remove it.
"""

# System Imports
import asyncio
import contextlib
import gc
import linecache
import logging
import socket
import sys
import tracemalloc
from collections.abc import Iterable, Iterator

# Package Imports
import pytest

log = logging.getLogger(__name__)
"""The module's log: an unclosed socket is reported here as the module ends."""

_NOISE = ("/pluggy/", "/_pytest/", "/asyncio/")
"""Path fragments of the test runner's frames: dropped so the udl caller shows."""

graphs: dict[int, str] = {}
"""The asyncio call graph that opened each socket, by `id(socket)`, while the fixture is active."""

active = False
"""Whether sockets are being recorded (only while a module's fixture is running)."""

_hook_installed = False
"""Whether the audit hook is in place (it is permanent, so installed once a process)."""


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


def record(event: object, args: tuple[object, ...]) -> None:
    """(An audit hook: as a socket is created, record the call graph that opened it — which,
    unlike the allocation stack, crosses into the task that awaited the connect.)"""
    if event != "socket.__new__" or not active:
        return
    # (A freed socket's id can be reused, so drop any stale graph first: a socket created
    # outside a task has no graph, and the old entry would name the wrong opener.)
    key = id(args[0])
    graphs.pop(key, None)
    # (Best effort: a graph that fails is no graph — never let recording break a test.)
    with contextlib.suppress(BaseException):
        graphs[key] = asyncio.format_call_graph()


def _unclosed() -> list[str]:
    """What is still open, each with where it was allocated and the call graph that opened it, as
    text (never the socket itself: a logged socket is kept alive by the record, and the leak would
    be hidden)."""
    said: list[str] = []
    for one in gc.get_objects():
        if not isinstance(one, socket.socket) or one.fileno() == -1:
            continue
        graph = graphs.get(id(one))
        trace = tracemalloc.get_object_traceback(one)
        allocation = frames_text(trace) if trace is not None else "  (no allocation trace)\n"
        opened = graph or "  (no call graph: created outside a task, or before the fixture)\n"
        said.append(f"UNCLOSED SOCKET {one!r}\n  allocated at:\n{allocation}  opened by:\n{opened}")
    return said


@pytest.fixture(scope="module", autouse=True)
def trace_sockets() -> Iterator[None]:
    """(Trace this module's allocations, record the call graph of each socket it opens, and as it
    ends name any socket still open. A no-op when tracing is already on, so a worker-wide trace is
    left alone.)"""
    global active, _hook_installed
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start(60)
    if not _hook_installed:
        sys.addaudithook(record)
        _hook_installed = True
    active = True
    try:
        yield
    finally:
        active = False
        try:
            for said in _unclosed():
                log.warning("%s", said)
        finally:
            graphs.clear()
            if not tracing:
                tracemalloc.stop()
