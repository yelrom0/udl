"""
----------
- lockout -
----------

Failed sign-in lockout (32.2): `[hub.auth] max_failures` failures within `lockout` lock the
account and the client address for `lockout`, counted separately for each. Counts and locks
live in this process's memory: a restart clears them, and separate processes do not share them.
"""

# System Imports
import ipaddress
from datetime import datetime

# Local Imports
from udl.clock import Clock
from udl.config import AuthSettings


class Lockout:
    """Count failed sign-ins per user and per client address, and lock each when its failures
    reach `max_failures` within `lockout`."""

    def __init__(self, settings: AuthSettings, clock: Clock) -> None:
        self.settings = settings
        self._clock = clock
        self._failures: dict[tuple[str, str], list[datetime]] = {}
        self._locked: dict[tuple[str, str], datetime] = {}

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

    def _keys(self, user: str, client: str) -> tuple[tuple[str, str], tuple[str, str]]:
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

    def _recent(self, key: tuple[str, str], now: datetime) -> list[datetime]:
        since = now - self.settings.lockout
        recent = [at for at in self._failures.get(key, []) if at > since]
        if recent:
            self._failures[key] = recent
        else:
            self._failures.pop(key, None)
        return recent

    def locked_until(self, user: str, client: str) -> datetime | None:
        """When the lock ends, or None if neither the user nor the client is locked."""
        now = self._clock.now()
        self._prune(now)
        until: datetime | None = None
        for key in self._keys(user, client):
            locked = self._locked.get(key)
            if locked is None:
                continue
            if locked <= now:
                del self._locked[key]
                continue
            until = locked if until is None or locked > until else until
        return until

    def is_locked(self, user: str, client: str) -> bool:
        """Whether a sign-in as `user` from `client` is refused now."""
        return self.locked_until(user, client) is not None

    def fail(self, user: str, client: str, *, known: bool = True) -> datetime | None:
        """Record a failed sign-in and return the lock's end when one starts (or is active).
        An unknown name is counted for the client address only."""
        now = self._clock.now()
        self._prune(now)
        existing = self.locked_until(user, client)
        if existing is not None:
            return existing
        until: datetime | None = None
        keys = self._keys(user, client) if known else (("client", self._client_key(client)),)
        for key in keys:
            recent = [*self._recent(key, now), now]
            self._failures[key] = recent
            if len(recent) >= self.settings.max_failures:
                locked = now + self.settings.lockout
                self._locked[key] = locked
                self._failures.pop(key, None)
                until = locked if until is None or locked > until else until
        return until

    def succeeded(self, user: str, client: str) -> None:
        """A successful sign-in clears the user's failures, not the client address's; an active
        lock stays until it expires."""
        self._prune(self._clock.now())
        key = ("user", user)
        self._failures.pop(key, None)
