"""
---------------
- remembered.py -
---------------

What udl remembers for a while (45.38): an answer that is cheap to reuse (a provider's models, a
harness's health and models, a sign-in's health), with the clock it was read by. A stale answer is
still answered at once (`renewing: true`) and read again once behind for everyone asking. A
question never read waits at most `WAIT` for the answer, then says it is still being read. A
change forgets the right keys and throws away a late answer from before it. Closing cancels and
waits for every read still running, so nothing is left when udl closes.
"""

# System Imports
import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast

# Local Imports
from udl.clock import Clock

log = logging.getLogger(__name__)

WAIT: timedelta = timedelta(seconds=5)
"""How long a question never read waits for its first answer."""
FAILED_RETRY: timedelta = timedelta(seconds=30)
"""How long a failed read is remembered before it is tried again."""

Key = tuple[str, ...]


class ReadFailed(Exception):
    """A read that failed as expected (a machine is off, a provider refused): its message is
    what the row says, and it is not logged as an unexpected error."""


@dataclass(frozen=True)
class Found[T]:
    """What a read found: the answer, or None when the thing is not there."""

    found: T | None


@dataclass(frozen=True)
class RememberedAnswer[T]:
    """What memory could answer now, and whether a new read is still behind it."""

    value: T | None
    renewing: bool = False
    problem: str | None = None


@dataclass
class _Entry[T]:
    value: T | None
    at: datetime
    problem: str | None = None


class Remembered:
    """Answers remembered per key, with an injected clock and tasks closed with the service."""

    def __init__(self, clock: Clock, *, wait: timedelta = WAIT) -> None:
        self._clock = clock
        self._wait = wait
        self._entries: dict[Key, _Entry[object]] = {}
        self._tasks: dict[Key, asyncio.Task[None]] = {}
        self._generations: dict[Key, int] = {}
        self._keeps: dict[str, int] = {}
        self._closed = False

    async def read[T](
        self,
        key: Key,
        load: Callable[[], Awaitable[T]],
        *,
        ttl: timedelta,
        fresh: bool = False,
        keep: int | None = None,
        may_start: Callable[[], bool] | None = None,
    ) -> RememberedAnswer[T]:
        """The remembered answer for `key`, or load it. `fresh` reads anew and waits for it.
        `keep` bounds a family (the key's first part) to its newest entries; `may_start`
        decides whether a new read may begin (otherwise the caller gets what is known now)."""
        if self._closed:
            return RememberedAnswer(None, False, "udl is closing")
        generation = self._generations.get(key, 0)
        entry = self._entries.get(key)
        if not fresh and entry is not None:
            self._use_keep(key, keep)
            limit = FAILED_RETRY if entry.problem is not None else ttl
            stale = self._clock.now() - entry.at > limit
            if stale:
                running = self._tasks.get(key)
                if (running is None or running.done()) and (may_start is None or may_start()):
                    self._start(key, load, generation)
            return RememberedAnswer(
                cast(T, entry.value),
                renewing=key in self._tasks,
                problem=entry.problem,
            )
        running = self._tasks.get(key)
        if running is not None and not running.done():
            self._use_keep(key, keep)
            task = running
        else:
            if may_start is not None and not may_start():
                if entry is not None:
                    return RememberedAnswer(
                        cast(T, entry.value), renewing=False, problem=entry.problem
                    )
                return RememberedAnswer(None, renewing=True, problem=None)
            self._use_keep(key, keep)
            task = self._start(key, load, generation)
        if fresh:
            await asyncio.wait({task})
        else:
            try:
                async with self._clock.timeout(self._wait):
                    await asyncio.wait({task})
            except TimeoutError:
                current = self._entries.get(key)
                if current is not None:
                    return RememberedAnswer(
                        cast(T, current.value), renewing=True, problem=current.problem
                    )
                return RememberedAnswer(None, renewing=True, problem=None)
        current = self._entries.get(key)
        if current is None:
            if self._closed:
                return RememberedAnswer(None, renewing=False, problem="udl is closing")
            # (A change forgot it while this read was in flight: its late answer is thrown away,
            # and the caller is told a new read is needed rather than that nothing is there.)
            return RememberedAnswer(None, renewing=True, problem=None)
        return RememberedAnswer(cast(T, current.value), renewing=False, problem=current.problem)

    def _use_keep(self, key: Key, keep: int | None) -> None:
        if keep is None:
            self._keeps.pop(key[0], None)
        else:
            self._keeps[key[0]] = keep

    def running(self, family: str) -> int:
        """How many reads of `family` are still running."""
        return sum(1 for key, task in self._tasks.items() if key[0] == family and not task.done())

    def forget(self, *prefix: str) -> None:
        """Forget every key equal to or under `prefix`, and throw away reads still running."""
        for key in list(self._entries):
            if key[: len(prefix)] == prefix:
                self._forget_key(key)
        for key in list(self._tasks):
            if key[: len(prefix)] == prefix:
                self._forget_key(key)

    def _forget_key(self, key: Key) -> None:
        self._generations[key] = self._generations.get(key, 0) + 1
        self._entries.pop(key, None)
        task = self._tasks.pop(key, None)
        if task is not None and not task.done():
            task.cancel()

    def _start[T](
        self, key: Key, load: Callable[[], Awaitable[T]], generation: int
    ) -> asyncio.Task[None]:
        running = self._tasks.get(key)
        if running is not None and not running.done():
            return running
        task = asyncio.create_task(
            self._load(key, load, generation), name=f"udl remembered {key[0]}"
        )
        self._tasks[key] = task
        return task

    async def _load[T](self, key: Key, load: Callable[[], Awaitable[T]], generation: int) -> None:
        try:
            value = await load()
        except asyncio.CancelledError:
            return
        except ReadFailed as failure:
            if self._generations.get(key, 0) != generation:
                return
            reason = str(failure) or "it failed without saying why"
            self._record_failure(key, reason)
            return
        except Exception as error:  # noqa: BLE001 - (an unexpected failure is a problem, not a crash)
            if self._generations.get(key, 0) != generation:
                return
            log.warning("Remembered read %s failed with %s", key, type(error).__name__)
            self._record_failure(key, f"udl could not read it ({type(error).__name__})")
            return
        finally:
            if self._tasks.get(key) is asyncio.current_task():
                self._tasks.pop(key, None)
        if self._generations.get(key, 0) != generation:
            return
        self._store(key, _Entry(cast(object, value), self._clock.now(), None))

    def _store(self, key: Key, entry: _Entry[object]) -> None:
        """Keep an entry, newest first, and drop the oldest beyond its family's bound."""
        self._entries.pop(key, None)
        self._entries[key] = entry
        self._trim(key)

    def _trim(self, key: Key) -> None:
        keep = self._keeps.get(key[0])
        if keep is None:
            return
        family = key[0]
        same = [one for one in self._entries if one[0] == family]
        while len(same) > keep:
            oldest = same.pop(0)
            self._entries.pop(oldest, None)
            self._generations.pop(oldest, None)

    def _record_failure(self, key: Key, reason: str) -> None:
        old = self._entries.get(key)
        if old is not None and old.value is not None:
            old.problem = reason
            old.at = self._clock.now()
            self._store(key, old)
        else:
            self._store(key, _Entry(None, self._clock.now(), reason))

    async def close(self) -> None:
        """Cancel and wait for every read still running (the service is going down)."""
        self._closed = True
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            with contextlib.suppress(Exception):
                await asyncio.gather(*tasks, return_exceptions=True)
        self._entries.clear()
        self._keeps.clear()
