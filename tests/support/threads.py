"""Finding and waiting for aiosqlite's worker threads in tests."""

# System Imports
import asyncio
import threading


def aiosqlite_workers() -> set[threading.Thread]:
    """The aiosqlite connections' worker threads running now (a thread's default name ends with
    its target's)."""
    return {t for t in threading.enumerate() if t.name.endswith("(_connection_worker_thread)")}


async def workers_ended(before: set[threading.Thread]) -> None:
    """Wait for the aiosqlite workers started since `before` to end, while this test's loop is
    still open.

    A connect that fails leaves its worker to stop on its own: aiosqlite (0.22.1) queues the stop
    with a future on this loop and never awaits it, and the worker's last act is a callback on that
    loop. If the test has ended first, the loop is closed, the worker raises "Event loop is closed",
    and the warning fails whichever test runs next on the worker (CI's four workers on four cores
    did, and so does pinning this module to one core).

    A worker that has already ended is not listed, so finding none is no failure here; that the
    workers are found by their name at all is test_an_open_connections_worker_is_found_by_name's."""
    for worker in aiosqlite_workers() - before:
        await asyncio.to_thread(worker.join, 10)
        assert not worker.is_alive(), f"{worker.name} did not end"
