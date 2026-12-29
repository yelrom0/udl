"""45.38: answers remembered for a while, renewing behind, named failures, and close."""

# System Imports
import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from udl.core.remembered import ReadFailed, Remembered

TTL = timedelta(minutes=10)


async def test_an_answer_is_remembered_and_stale_answers_renew_behind() -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)
    calls = 0
    release = asyncio.Event()

    async def load() -> str:
        nonlocal calls
        calls += 1
        if calls > 1:
            await release.wait()
        return f"answer {calls}"

    first = await memory.read(("a",), load, ttl=TTL)
    second = await memory.read(("a",), load, ttl=TTL)
    assert (first.value, first.renewing, calls) == ("answer 1", False, 1)
    assert (second.value, second.renewing, calls) == ("answer 1", False, 1)

    await clock.advance(TTL + timedelta(seconds=1))
    stale = await memory.read(("a",), load, ttl=TTL)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert (stale.value, stale.renewing, calls) == ("answer 1", True, 2)
    # (A second caller does not start a second read behind the first.)
    again = await memory.read(("a",), load, ttl=TTL)
    assert again.renewing is True
    assert calls == 2
    release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    renewed = await memory.read(("a",), load, ttl=TTL)
    assert (renewed.value, renewed.renewing) == ("answer 2", False)
    await memory.close()


async def test_a_first_read_waits_at_most_five_seconds_then_renews() -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)
    release = asyncio.Event()

    async def load() -> str:
        await release.wait()
        return "later"

    waiting = asyncio.create_task(memory.read(("slow",), load, ttl=TTL))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    await clock.advance(timedelta(seconds=5))
    answer = await waiting
    assert answer.value is None
    assert answer.renewing is True
    assert answer.problem is None
    release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    later = await memory.read(("slow",), load, ttl=TTL)
    assert later.value == "later"
    await memory.close()


async def test_a_failure_is_named_and_a_refresh_failure_keeps_the_last_answer() -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)
    fail = False

    async def load() -> str:
        if fail:
            raise ReadFailed("machine is down")
        return "old"

    assert (await memory.read(("x",), load, ttl=TTL)).value == "old"
    fail = True
    await clock.advance(TTL + timedelta(seconds=1))
    stale = await memory.read(("x",), load, ttl=TTL)
    assert stale.value == "old"
    assert stale.renewing is True
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    named = await memory.read(("x",), load, ttl=TTL)
    assert named.value == "old"
    assert named.problem == "machine is down"
    await memory.close()


async def test_fresh_waits_for_a_new_answer_and_forget_drops_a_late_one() -> None:
    clock = FakeClock()
    memory = Remembered[int](clock)
    calls = 0

    async def load() -> int:
        nonlocal calls
        calls += 1
        return calls

    assert (await memory.read(("n",), load, ttl=TTL)).value == 1
    assert (await memory.read(("n",), load, ttl=TTL, fresh=True)).value == 2
    assert calls == 2
    memory.forget("n")
    assert (await memory.read(("n",), load, ttl=TTL)).value == 3
    await memory.close()


async def test_ten_questions_at_once_ask_once() -> None:
    clock = FakeClock()
    memory = Remembered[int](clock)
    calls = 0
    release = asyncio.Event()

    async def load() -> int:
        nonlocal calls
        calls += 1
        await release.wait()
        return 7

    tasks = [asyncio.create_task(memory.read(("same",), load, ttl=TTL)) for _ in range(10)]
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    release.set()
    answers = await asyncio.gather(*tasks)
    assert calls == 1
    assert all(answer.value == 7 for answer in answers)
    await memory.close()


async def test_a_failure_is_tried_again_after_30_seconds_whatever_the_ttl() -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)
    calls = 0
    fail = True

    async def load() -> str:
        nonlocal calls
        calls += 1
        if fail:
            raise ReadFailed("down")
        return "up"

    failed = await memory.read(("p",), load, ttl=TTL)
    assert failed.value is None
    assert failed.problem == "down"
    await clock.advance(timedelta(seconds=29))
    still = await memory.read(("p",), load, ttl=TTL)
    assert still.renewing is False
    assert still.problem == "down"
    assert calls == 1
    fail = False
    await clock.advance(timedelta(seconds=2))
    retrying = await memory.read(("p",), load, ttl=TTL)
    assert retrying.renewing is True
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    up = await memory.read(("p",), load, ttl=TTL)
    assert (up.value, up.problem, up.renewing) == ("up", None, False)
    await memory.close()


async def test_fresh_waits_for_the_answer_without_the_five_seconds() -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)
    release = asyncio.Event()

    async def load() -> str:
        await release.wait()
        return "slow but fresh"

    fresh = asyncio.create_task(memory.read(("f",), load, ttl=TTL, fresh=True))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    await clock.advance(timedelta(seconds=10))
    assert not fresh.done()
    release.set()
    answer = await fresh
    assert (answer.value, answer.renewing) == ("slow but fresh", False)
    await memory.close()


async def test_an_unexpected_exception_is_logged_with_its_type_not_its_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)

    async def load() -> str:
        raise KeyError("secret-token")

    with caplog.at_level("WARNING"):
        answer = await memory.read(("log",), load, ttl=TTL)
    assert answer.problem == "udl could not read it (KeyError)"
    assert "KeyError" in caplog.text
    assert "log" in caplog.text
    assert "secret-token" not in caplog.text
    await memory.close()


async def test_a_known_failure_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)

    async def load() -> str:
        raise ReadFailed("the machine is off")

    with caplog.at_level("WARNING"):
        answer = await memory.read(("known",), load, ttl=TTL)
    assert answer.problem == "the machine is off"
    assert caplog.text == ""
    await memory.close()


async def test_forgotten_before_the_first_step_answers_renewing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)

    async def load() -> str:
        return "never"

    def start(
        key: tuple[str, ...], loader: Callable[[], Awaitable[str]], generation: int
    ) -> asyncio.Task[None]:
        task = Remembered[str]._start(memory, key, loader, generation)  # pyright: ignore[reportPrivateUsage]
        memory.forget(key[0])
        return task

    monkeypatch.setattr(memory, "_start", start)
    answer = await memory.read(("early",), load, ttl=TTL)
    assert (answer.value, answer.renewing, answer.problem) == (None, True, None)
    await memory.close()


async def test_forgotten_while_waiting_answers_renewing() -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)
    release = asyncio.Event()

    async def load() -> str:
        await release.wait()
        return "late"

    waiting = asyncio.create_task(memory.read(("middle",), load, ttl=TTL))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    memory.forget("middle")
    answer = await waiting
    assert (answer.value, answer.renewing, answer.problem) == (None, True, None)
    await memory.close()


async def test_keep_bounds_a_family_to_the_newest_entries_and_drops_their_generations() -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)

    async def load() -> str:
        return "answer"

    for index in range(300):
        key = ("github-reference", str(index))
        await memory.read(key, load, ttl=TTL, keep=256)
        memory.forget(*key)
    for index in range(1000):
        await memory.read(("github-reference", str(index)), load, ttl=TTL, keep=256)
    entries = [
        key
        for key in memory._entries  # pyright: ignore[reportPrivateUsage]
        if key[0] == "github-reference"
    ]
    assert len(entries) == 256
    assert ("github-reference", "0") not in memory._entries  # pyright: ignore[reportPrivateUsage]
    assert ("github-reference", "999") in memory._entries  # pyright: ignore[reportPrivateUsage]
    assert all(
        key in memory._entries  # pyright: ignore[reportPrivateUsage]
        for key in memory._generations  # pyright: ignore[reportPrivateUsage]
    )
    await memory.close()


async def test_keys_refused_by_may_start_leave_nothing_remembered() -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)

    async def load() -> str:
        return "never"

    def deny() -> bool:
        return False

    for index in range(1000):
        await memory.read(("github-reference", str(index)), load, ttl=TTL, keep=256, may_start=deny)
    assert memory._entries == {}  # pyright: ignore[reportPrivateUsage]
    assert memory._tasks == {}  # pyright: ignore[reportPrivateUsage]
    assert memory._generations == {}  # pyright: ignore[reportPrivateUsage]
    assert memory._keeps == {}  # pyright: ignore[reportPrivateUsage]
    await memory.close()


async def test_a_read_forgotten_before_its_first_step_does_not_count_as_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)

    async def load() -> str:
        return "never"

    def start(
        key: tuple[str, ...], loader: Callable[[], Awaitable[str]], generation: int
    ) -> asyncio.Task[None]:
        task = Remembered[str]._start(memory, key, loader, generation)  # pyright: ignore[reportPrivateUsage]
        memory.forget(key[0])
        return task

    monkeypatch.setattr(memory, "_start", start)
    answer = await memory.read(
        ("github-reference", "early"), load, ttl=TTL, keep=256, may_start=lambda: True
    )
    assert memory.running("github-reference") == 0
    assert (answer.value, answer.renewing, answer.problem) == (None, True, None)
    await memory.close()


async def test_running_counts_started_reads_by_family() -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)
    release = asyncio.Event()

    async def load() -> str:
        await release.wait()
        return "done"

    waiting = asyncio.create_task(memory.read(("github-reference", "a"), load, ttl=TTL))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert memory.running("github-reference") == 1
    assert memory.running("other") == 0
    release.set()
    assert (await waiting).value == "done"
    assert memory.running("github-reference") == 0
    await memory.close()


async def test_close_cancels_and_waits_for_a_read_still_running() -> None:
    clock = FakeClock()
    memory = Remembered[str](clock)
    stopped = False

    async def load() -> str:
        nonlocal stopped
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped = True
            raise
        return "never"

    waiting = asyncio.create_task(memory.read(("z",), load, ttl=TTL))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    await memory.close()
    assert stopped is True
    await clock.advance(timedelta(seconds=10))
    answer = await waiting
    assert answer.value is None
    assert answer.renewing is False
