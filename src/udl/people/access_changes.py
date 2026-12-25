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
from udl.people.principals import Principal, PrincipalKind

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
    handle: str | None = None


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
        self.changed = False
        self._lock: Final = threading.Lock()

    def matches(self, change: AccessChanged) -> bool:
        return self._predicate(change)

    def wake(self) -> None:
        with self._lock:
            self.changed = True
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self.event.set)

    def reset(self) -> None:
        with self._lock:
            self.changed = False
        self.event.clear()

    def close(self) -> None:
        with _lock:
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


def _principal_names(principal: Principal) -> set[str]:
    """The handles a principal is named by: by its kind, never a bare name (so a person called
    `bot` is not woken for the agent `bot`)."""
    prefix = {
        PrincipalKind.USER: "user",
        PrincipalKind.OWNER: "user",
        PrincipalKind.AGENT: "agent",
        PrincipalKind.CHAT: "chat",
        PrincipalKind.DEVICE: "device",
        PrincipalKind.SYSTEM: "system",
        PrincipalKind.PUBLIC: "public",
    }.get(principal.kind, principal.kind.value)
    names = {f"{prefix}:{principal.name}"}
    if principal.kind in (PrincipalKind.USER, PrincipalKind.OWNER):
        names.add(f"human:{principal.name}")
    return names


def watch_access_changes(principal: Principal | None) -> AccessWatcher:
    """Watch access changes that end `principal`'s credential or access."""
    ids = _principal_ids(principal)
    credential = principal.credential if principal is not None else None
    names: set[str] = set()
    if principal is not None:
        names.update(_principal_names(principal))
        if principal.on_behalf_of is not None:
            names.update(_principal_names(principal.on_behalf_of))

    def predicate(change: AccessChanged) -> bool:
        if change.user_id is not None and change.user_id not in ids:
            return False
        if (
            change.handle is not None
            and change.handle not in names
            and not change.handle.startswith("group:")
        ):
            return False
        return not (change.credential is not None and change.credential != credential)

    watcher = AccessWatcher(asyncio.get_running_loop(), predicate)
    with _lock:
        _watchers.add(watcher)
    return watcher


def notify_access_changed(
    *, user_id: UUID | None = None, credential: str | None = None, handle: str | None = None
) -> None:
    """Tell waiting streams that an access change has been stored.

    `handle` must be a kind-prefixed handle (`user:<name>`, `agent:<name>`, `group:<name>`,
    `role:<name>`): a bare name matches nobody and is refused here."""
    if handle is not None and ":" not in handle:
        raise ValueError(f"an access change's handle must be kind-prefixed, not {handle!r}")
    change = AccessChanged(user_id=user_id, credential=credential, handle=handle)
    with _lock:
        watchers = list(_watchers)
    for watcher in watchers:
        if watcher.matches(change):
            watcher.wake()


async def wait_for_access[T](
    watcher: AccessWatcher, deadline: float, other: asyncio.Task[T]
) -> tuple[bool, bool]:
    """Wait for `other` to finish, the watcher to wake, or `deadline`; returns whether `other`
    finished and whether the caller must check access again. The flag is looked at first, so a
    signal that arrived while the caller was busy is not lost."""
    if watcher.changed:
        return other.done(), True
    loop = asyncio.get_running_loop()
    timeout = max(0.0, deadline - loop.time())
    wait_task = asyncio.create_task(asyncio.sleep(timeout))
    access_task = asyncio.create_task(watcher.event.wait())
    try:
        done, _ = await asyncio.wait(
            {other, wait_task, access_task}, return_when=asyncio.FIRST_COMPLETED
        )
        return other in done, access_task in done or wait_task in done
    finally:
        for task in (wait_task, access_task):
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
