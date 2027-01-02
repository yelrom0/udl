"""
----------------
- test_kept.py -
----------------

The pulls read lately (45.56): how many are kept, which go first, and that a slow read from before
never takes the place of a later one (what the plugin does with them is in test_plugin.py)
"""

# System Imports
import asyncio
from datetime import timedelta

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from udl.plugins.integrations.github.kept import KeptPulls


async def test_the_ones_asked_for_longest_ago_go_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("udl.plugins.integrations.github.kept._MOST", 2)
    kept: KeptPulls[int] = KeptPulls(FakeClock())
    asked: list[int] = []

    async def read(number: int) -> int:
        async def ask() -> int:
            asked.append(number)
            return number

        return await kept.read("github:work", "acme/widgets", number, ask, max_age=60)

    for number in (1, 2, 1, 3, 1, 2):
        assert await read(number) == number

    assert asked == [1, 2, 3, 2], "3 took 2's place, as 1 had just been asked for"


async def test_a_slow_read_from_before_does_not_replace_a_later_one() -> None:
    clock = FakeClock()
    kept: KeptPulls[str] = KeptPulls(clock)
    answer = asyncio.Event()

    async def slow() -> str:
        await answer.wait()
        return "old"

    async def quick() -> str:
        return "new"

    async def never() -> str:
        raise AssertionError("it is kept")

    before = asyncio.create_task(kept.read("github:work", "acme/widgets", 7, slow))
    await asyncio.sleep(0)
    await clock.advance(timedelta(seconds=1))
    assert await kept.read("github:work", "acme/widgets", 7, quick) == "new"
    answer.set()
    assert await before == "old"

    assert await kept.read("github:work", "ACME/Widgets", 7, never, max_age=60) == "new"


async def test_at_most_eight_pulls_are_read_at_once_for_lists() -> None:
    kept: KeptPulls[int] = KeptPulls(FakeClock())
    now = most = 0

    async def ask() -> int:
        nonlocal now, most
        now += 1
        most = max(most, now)
        await asyncio.sleep(0)
        now -= 1
        return now

    await asyncio.gather(
        *(kept.read("github:work", "acme/widgets", n, ask, max_age=60) for n in range(1, 30))
    )

    assert most == 8
