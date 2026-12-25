"""
----------------
- test_clock.py -
----------------

FakeClock's `asleep` helper waits in real time for the sleepers a test expects before moving
the clock.
"""

# System Imports
import asyncio
from datetime import UTC, datetime, timedelta

# Package Imports
import pytest

# Local Imports
import support.clock as clock_support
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


async def test_jump_wakes_due_sleepers_once_and_leaves_rescheduled_ones_alone() -> None:
    clock = FakeClock()
    woken: list[str] = []

    async def sleeper(at: timedelta, label: str, *, reschedule: bool = False) -> None:
        await clock.sleep(at)
        woken.append(label)
        if reschedule:
            await clock.sleep(timedelta(seconds=5))
            woken.append(f"{label}-again")

    tasks = [
        asyncio.create_task(sleeper(timedelta(seconds=10), "first", reschedule=True)),
        asyncio.create_task(sleeper(timedelta(seconds=20), "second")),
        asyncio.create_task(sleeper(timedelta(seconds=30), "third")),
        asyncio.create_task(sleeper(timedelta(seconds=40), "later")),
    ]
    try:
        await clock.asleep(4)
        await clock.jump(timedelta(seconds=30))
        assert clock.now() == T0 + timedelta(seconds=30)
        assert woken == ["first", "second", "third"]
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_advance_stops_after_too_many_wake_ups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    monkeypatch.setattr(clock_support, "_ADVANCE_WAKES", 3)

    async def every_second() -> None:
        while True:
            await clock.sleep(timedelta(seconds=1))

    task = asyncio.create_task(every_second())
    try:
        await clock.asleep(1)
        until = T0 + timedelta(days=1)
        with pytest.raises(AssertionError) as caught:
            await clock.advance(timedelta(days=1))
        message = str(caught.value)
        assert until.isoformat() in message
        assert (T0 + timedelta(seconds=3)).isoformat() in message
        assert "jump" in message
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
