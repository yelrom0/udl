"""Access changes: a signal that a credential or a person's access has ended.

Raised after the change has been stored. Open streams and MCP connections wait on it so they
stop at once rather than at their next periodic permission check.
"""

# System Imports
import asyncio
import contextlib
import threading
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from uuid import UUID

# Local Imports
from udl.people.principals import Principal

__all__ = [
    "AccessChanged",
    "AccessWatcher",
    "notify_access_changed",
    "watch_access_changes",
]


@dataclass(frozen=True)
class AccessChanged:
    """A stored access change: a person, a credential, or both (None matches all)."""

    user_id: UUID | None = None
    credential: str | None = None


class AccessWatcher:
    """A watcher for access changes matching a principal."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        predicate: Callable[[AccessChanged], bool],
    ) -> None:
        self._loop = loop
        self._predicate = predicate
        self.event = asyncio.Event()

    def matches(self, change: AccessChanged) -> bool:
        return self._predicate(change)

    def wake(self) -> None:
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self.event.set)

    def reset(self) -> None:
        self.event.clear()

    def close(self) -> None:
        _watchers.discard(self)


_watchers: weakref.WeakSet[AccessWatcher] = weakref.WeakSet()
_lock: Final = threading.Lock()


def _principal_ids(principal: Principal | None) -> set[UUID]:
    if principal is None:
        return set()
    ids: set[UUID] = set()
    if principal.user_id is not None:
        ids.add(principal.user_id)
    if principal.on_behalf_of is not None and principal.on_behalf_of.user_id is not None:
        ids.add(principal.on_behalf_of.user_id)
    return ids


def watch_access_changes(principal: Principal | None) -> AccessWatcher:
    """Watch access changes that end `principal`'s credential or access."""
    ids = _principal_ids(principal)
    credential = principal.credential if principal is not None else None

    def predicate(change: AccessChanged) -> bool:
        if change.user_id is not None and change.user_id not in ids:
            return False
        return not (change.credential is not None and change.credential != credential)

    watcher = AccessWatcher(asyncio.get_running_loop(), predicate)
    with _lock:
        _watchers.add(watcher)
    return watcher


def notify_access_changed(*, user_id: UUID | None = None, credential: str | None = None) -> None:
    """Tell waiting streams that an access change has been stored."""
    change = AccessChanged(user_id=user_id, credential=credential)
    with _lock:
        watchers = list(_watchers)
    for watcher in watchers:
        if watcher.matches(change):
            watcher.wake()
