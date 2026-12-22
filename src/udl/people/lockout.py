"""
----------
- lockout -
----------

Failed sign-in lockout (32.2): `[hub.auth] max_failures` failures within `lockout` lock the
account and the client address for `lockout`, counted separately for each.
"""

# System Imports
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
    def _keys(user: str, client: str) -> tuple[tuple[str, str], tuple[str, str]]:
        return (("user", user), ("client", client))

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

    def fail(self, user: str, client: str) -> datetime | None:
        """Record a failed sign-in and return the lock's end when one starts (or is active)."""
        now = self._clock.now()
        existing = self.locked_until(user, client)
        if existing is not None:
            return existing
        until: datetime | None = None
        for key in self._keys(user, client):
            recent = [*self._recent(key, now), now]
            self._failures[key] = recent
            if len(recent) >= self.settings.max_failures:
                locked = now + self.settings.lockout
                self._locked[key] = locked
                self._failures.pop(key, None)
                until = locked if until is None or locked > until else until
        return until

    def succeeded(self, user: str, client: str) -> None:
        """A successful sign-in clears the failures for this user and this client."""
        for key in self._keys(user, client):
            self._failures.pop(key, None)
            self._locked.pop(key, None)
