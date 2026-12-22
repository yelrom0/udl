"""
------------------
- test_clock.py -
------------------

FakeClock's `asleep` helper waits in real time for the sleepers a test expects before moving
the clock.
"""

# System Imports
import asyncio
from datetime import UTC, datetime, timedelta

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock

T0 = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


async def test_asleep_waits_until_sleepers_are_registered() -> None:
    clock = FakeClock()
    first = asyncio.create_task(clock.sleep(timedelta(seconds=10)))
    second = asyncio.create_task(clock.sleep(timedelta(seconds=20)))
    try:
        await clock.asleep(1)
        await clock.asleep(2)
        await clock.asleep(1, when=T0 + timedelta(seconds=20))
    finally:
        first.cancel()
        second.cancel()
        await asyncio.gather(first, second, return_exceptions=True)


async def test_asleep_reports_when_no_matching_sleeper_arrives() -> None:
    clock = FakeClock()
    with pytest.raises(AssertionError, match="expected 1 sleeper"):
        await clock.asleep(1, limit=0.02)
