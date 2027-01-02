"""
-----------
- kept.py -
-----------

The pulls read from GitHub lately (45.56). Reading one takes six requests or more, and a list
that shows twenty of them is drawn again on every change, so a list takes a pull that was read a
moment ago. What decides something (a merge, whether a pull is ready) asks GitHub.

A pull is dropped as soon as udl knows it changed: the watcher saw it, or udl did it itself.
"""

# System Imports
import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final
from weakref import WeakValueDictionary

# Local Imports
from udl.clock import Clock

__all__ = ["MAX_AGE", "KeptPulls"]

MAX_AGE: Final = 300
"""The oldest answer anybody may ask for, in seconds: a change the watcher can't see (a repository
it doesn't watch) shows after that at the latest."""
_MOST: Final = 500
"""How many pulls are kept; the ones asked for longest ago go first."""
_AT_ONCE: Final = 8
"""How many pulls are read at once for lists: GitHub refuses more than a hundred requests at a
time, and each pull is five beside each other."""

type _Key = tuple[str, str, int]


@dataclass(frozen=True, slots=True)
class _Kept[T]:
    """A pull as it was read, and when that began."""

    pull: T
    at: datetime


class KeptPulls[T]:
    """The pulls read lately, by account, repository and number."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._kept: OrderedDict[_Key, _Kept[T]] = OrderedDict()
        # (The reads under way, each by an object of its own: a change empties a pull's.)
        self._under_way: dict[_Key, set[object]] = {}
        # (A lock lives as long as somebody waits for it.)
        self._locks: WeakValueDictionary[_Key, asyncio.Lock] = WeakValueDictionary()
        self._at_once = asyncio.Semaphore(_AT_ONCE)

    async def read(
        self,
        account: str,
        repo: str,
        number: int,
        ask: Callable[[], Awaitable[T]],
        *,
        max_age: int = 0,
    ) -> T:
        """The pull, as it was read at most `max_age` seconds ago, or else as `ask()` reads it now
        (always, with 0). Several who ask at once for one that isn't kept wait for one read. A
        read that fails is nobody else's: the next one asks again."""
        key = (account, repo.casefold(), number)
        if max_age <= 0:
            return await self._ask(key, ask)
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            found = self._young(key, max_age)
            if found is not None:
                return found.pull
            async with self._at_once:
                return await self._ask(key, ask)

    def forget(self, account: str, repo: str, number: int) -> None:
        """Drop a pull that changed; one that is being read right now isn't kept either."""
        key = (account, repo.casefold(), number)
        self._kept.pop(key, None)
        self._under_way.pop(key, None)

    def _young(self, key: _Key, max_age: int) -> _Kept[T] | None:
        """The pull kept under `key`, unless it is older than `max_age` seconds."""
        found = self._kept.get(key)
        if found is None or self._clock.now() - found.at > timedelta(seconds=max_age):
            return None
        self._kept.move_to_end(key)
        return found

    async def _ask(self, key: _Key, ask: Callable[[], Awaitable[T]]) -> T:
        """Read the pull now, and keep it unless it changed meanwhile (or a later read was
        quicker)."""
        at, this = self._clock.now(), object()
        self._under_way.setdefault(key, set()).add(this)
        try:
            pull = await ask()
            unchanged = this in self._under_way.get(key, ())
        finally:
            others = self._under_way.get(key)
            if others is not None:
                others.discard(this)
                if not others:
                    del self._under_way[key]
        before = self._kept.get(key)
        if unchanged and (before is None or before.at <= at):
            self._kept[key] = _Kept(pull, at)
            self._kept.move_to_end(key)
            while len(self._kept) > _MOST:
                self._kept.popitem(last=False)
        return pull
