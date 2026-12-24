"""
----------
- lockout -
----------

Failed sign-in lockout (32.2): `[hub.auth] max_failures` failures within `lockout` lock the
account and the client address for `lockout`, counted separately for each. Counts and locks
live in this process's memory: a restart clears them, and separate processes do not share them.

An attempt holds a place in both counts from the moment it starts until it ends, so attempts
arriving together cannot pass the limit. An unknown name is counted like a known one, and the
unknown names kept are capped (the oldest goes first); accounts are never dropped by the cap.
"""

# System Imports
import asyncio
import ipaddress
from collections import OrderedDict
from datetime import datetime
from types import TracebackType
from typing import Final, Self

# Local Imports
from udl.clock import Clock
from udl.config import AuthSettings
from udl.errors import RateLimited

MAX_NAMES: Final[int] = 10_000

Key = tuple[str, str]


class Attempt:
    """One sign-in check, holding a place in the account's and the client's counts."""

    def __init__(self, lockout: Lockout, user: str, keys: tuple[Key, Key], *, known: bool) -> None:
        self._lockout = lockout
        self._user = user
        self._keys = keys
        self._known = known
        self._done = False

    async def __aenter__(self) -> Self:
        self._lockout.start(self._user, self._keys, known=self._known)
        return self

    def failed(self) -> datetime | None:
        """The check failed: its place becomes a failure."""
        if self._done:
            return None
        self._done = True
        self._lockout.release(self._keys)
        return self._lockout.record_failure(self._user, self._keys, known=self._known)

    def succeeded(self) -> None:
        """The check passed: the account's failures are cleared and the place is given back."""
        if self._done:
            return
        self._done = True
        self._lockout.release(self._keys)
        self._lockout.clear_user(self._user)

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if not self._done:
            self._done = True
            self._lockout.release(self._keys)
            if exc_type is not None and issubclass(exc_type, asyncio.CancelledError):
                self._lockout.record_failure(self._user, self._keys, known=self._known)


class Lockout:
    """Count failed sign-ins per user and per client address, and lock each when its failures
    reach `max_failures` within `lockout`."""

    def __init__(self, settings: AuthSettings, clock: Clock) -> None:
        self.settings = settings
        self._clock = clock
        self._failures: dict[Key, list[datetime]] = {}
        self._locked: dict[Key, datetime] = {}
        self._in_progress: dict[Key, int] = {}
        self._names: OrderedDict[str, None] = OrderedDict()

    @staticmethod
    def _client_key(client: str) -> str:
        """A client address as counted: an IPv6 address is counted by its /64."""
        try:
            address = ipaddress.ip_address(client)
        except ValueError:
            return client
        if address.version == 6:
            return str(ipaddress.IPv6Network((address, 64), strict=False))
        return str(address)

    def _keys(self, user: str, client: str) -> tuple[Key, Key]:
        return (("user", user), ("client", self._client_key(client)))

    def _prune(self, now: datetime) -> None:
        """Drop failure counts and locks whose time has passed."""
        since = now - self.settings.lockout
        for key in list(self._failures):
            recent = [at for at in self._failures[key] if at > since]
            if recent:
                self._failures[key] = recent
            else:
                del self._failures[key]
        for key in list(self._locked):
            if self._locked[key] <= now:
                del self._locked[key]

    def _recent(self, key: Key, now: datetime) -> list[datetime]:
        since = now - self.settings.lockout
        recent = [at for at in self._failures.get(key, []) if at > since]
        if recent:
            self._failures[key] = recent
        else:
            self._failures.pop(key, None)
        return recent

    def _active_lock(self, keys: tuple[Key, Key], now: datetime) -> datetime | None:
        until: datetime | None = None
        for key in keys:
            locked = self._locked.get(key)
            if locked is None:
                continue
            if locked <= now:
                del self._locked[key]
                continue
            until = locked if until is None or locked > until else until
        return until

    def _touch_name(self, user: str, *, known: bool) -> None:
        if known:
            self._names.pop(user, None)
            return
        self._names[user] = None
        self._names.move_to_end(user)
        while len(self._names) > MAX_NAMES:
            oldest, _ = self._names.popitem(last=False)
            key = ("user", oldest)
            self._failures.pop(key, None)
            self._locked.pop(key, None)

    def account_limit(self) -> int:
        """The number of failures and attempts in progress an account may have."""
        return self.settings.max_failures

    def address_limit(self) -> int:
        """The number of failures and attempts in progress an address may have."""
        return self.settings.max_failures

    def _limit(self, key: Key) -> int:
        return self.account_limit() if key[0] == "user" else self.address_limit()

    def start(self, user: str, keys: tuple[Key, Key], *, known: bool) -> None:
        """Check the counts and take the attempt's place, with no await in between. `keys` is
        the user key and the client key from `_keys`; `known` says whether `user` has an account
        (an unknown name enters the capped list, a known one leaves it)."""
        now = self._clock.now()
        self._prune(now)
        if self._active_lock(keys, now) is not None:
            raise RateLimited(
                "Too many sign-in attempts: try again later",
                hint="Wait for the lock to end before trying again.",
            )
        for key in keys:
            recent = self._recent(key, now)
            if len(recent) + self._in_progress.get(key, 0) >= self._limit(key):
                raise RateLimited(
                    "Too many sign-in attempts: Try again in a moment.",
                    retry_after=1,
                )
        self._touch_name(user, known=known)
        for key in keys:
            self._in_progress[key] = self._in_progress.get(key, 0) + 1

    def release(self, keys: tuple[Key, Key]) -> None:
        """Give back an attempt's place in both counts."""
        for key in keys:
            count = self._in_progress.get(key, 0)
            if count <= 1:
                self._in_progress.pop(key, None)
            else:
                self._in_progress[key] = count - 1

    def record_failure(self, user: str, keys: tuple[Key, Key], *, known: bool) -> datetime | None:
        """Count a failure for both keys and return the lock's end when one starts."""
        now = self._clock.now()
        self._prune(now)
        if self._active_lock(keys, now) is not None:
            return None
        self._touch_name(user, known=known)
        until: datetime | None = None
        for key in keys:
            recent = [*self._recent(key, now), now]
            self._failures[key] = recent
            if len(recent) >= self._limit(key):
                locked = now + self.settings.lockout
                self._locked[key] = locked
                self._failures.pop(key, None)
                until = locked if until is None or locked > until else until
        return until

    def attempt(self, user: str, client: str, *, known: bool = True) -> Attempt:
        """One attempt as `user` from `client`: it holds a place until it succeeds or fails."""
        return Attempt(self, user, self._keys(user, client), known=known)

    def locked_until(self, user: str, client: str) -> datetime | None:
        """When the lock ends, or None if neither the user nor the client is locked."""
        now = self._clock.now()
        self._prune(now)
        return self._active_lock(self._keys(user, client), now)

    def is_locked(self, user: str, client: str) -> bool:
        """Whether a sign-in as `user` from `client` is refused now."""
        return self.locked_until(user, client) is not None

    def clear_user(self, user: str) -> None:
        """Clear the user's failures (for example after an admin reset)."""
        self._prune(self._clock.now())
        self._failures.pop(("user", user), None)
