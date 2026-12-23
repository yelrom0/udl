"""A probe for test_conftest.py's slow-test watchdog, run only by child pytest."""

# System Imports
import asyncio
import contextlib
import os
import threading
import time
from unittest.mock import patch


def _watchdogs() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith("udl-slow-test-watch:")]


async def _forever() -> None:
    await asyncio.sleep(60)


async def test_an_async_test_that_stands_still() -> None:
    assert len(_watchdogs()) == 1
    task = asyncio.create_task(_forever(), name="standstill-task")
    await asyncio.sleep(float(os.environ.get("PROBE_SLEEP", "0")))
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def test_a_quick_test() -> None:
    assert len(_watchdogs()) == 1


def test_a_sync_test_that_stands_still() -> None:
    assert len(_watchdogs()) == 1
    time.sleep(float(os.environ.get("PROBE_SLEEP", "0")))


def test_a_slow_test_when_collecting_tasks_raises() -> None:
    with patch("gc.get_objects", side_effect=RuntimeError("odd proxy")):
        time.sleep(float(os.environ.get("PROBE_SLEEP", "0")))
