"""
-------------
- tokens.py -
-------------

Personal access tokens (32.5): issuing one (shown once, stored hashed), listing and revoking
them, and checking a presented token against its workspace, scope and expiry. `udl login` is
32.9's; the HTTP/MCP authentication is 32.6's. This module is the record and its checks.
"""

# System Imports
import hashlib
import re
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

# Local Imports
from udl.clock import Clock, SystemClock
from udl.db.manager import DBManager
from udl.db.records import NAME_LENGTH, NAME_PATTERN, RecordQuery
from udl.errors import NotAllowed
from udl.hub.records import WorkspaceName
from udl.people.access_changes import notify_access_changed
from udl.people.records import (
    DEFAULT_TOKEN_LIFETIME,
    MAX_TOKEN_LIFETIME,
    TOKEN_PREFIX,
    AccessToken,
    TokenScope,
    User,
    UserHandle,
    UserStatus,
)

__all__ = [
    "DEFAULT_TOKEN_LIFETIME",
    "MAX_TOKEN_LIFETIME",
    "TOKEN_PREFIX",
    "AccessTokens",
    "IssuedToken",
    "hash_token",
    "prefix_of",
]

PREFIX_LENGTH: Final = len(TOKEN_PREFIX) + 8
"""How many characters of a token are its shown prefix."""

USED_AT_INTERVAL: Final = timedelta(minutes=1)
"""How often a token's `last_used_at` is written: at most once a minute."""


def hash_token(token: str) -> str:
    """The SHA-256 (hex) of a token: what an AccessToken keeps, never the token itself."""
    return hashlib.sha256(token.encode()).hexdigest()


def prefix_of(token: str) -> str:
    """The shown prefix of a token: `udl_pat_` and its next eight characters."""
    return token[:PREFIX_LENGTH]


@dataclass(frozen=True)
class IssuedToken:
    """A newly issued personal token: `token` is shown here once, and never stored."""

    token: str
    access_token: AccessToken


def _known_scope(value: str) -> TokenScope:
    """`value` when it is a known token scope, else NotAllowed."""
    if value == "read":
        return "read"
    if value == "write":
        return "write"
    if value == "admin":
        return "admin"
    raise NotAllowed(
        f"Unknown token scope {value!r}",
        hint="Choose one or more of: read, write, admin.",
    )


class AccessTokens:
    """The hub's personal access tokens: issue, list, revoke, and check a presented token."""

    def __init__(self, hub: DBManager, *, clock: Clock | None = None) -> None:
        self._hub = hub
        self._clock = clock or SystemClock()

    async def issue(
        self,
        user: UserHandle,
        name: str,
        *,
        scopes: Sequence[str],
        workspaces: Sequence[WorkspaceName] | None = None,
        expires_at: datetime | None = None,
        allow_long: bool = False,
    ) -> IssuedToken:
        """Issue a token for `user` named `name`, with `scopes` and optional `workspaces`.

        The token is returned once in `IssuedToken.token`; only its prefix and hash are stored.
        `expires_at` defaults to 90 days; it may not be more than a year away unless
        `allow_long` (a hub admin's choice)."""
        now = self._clock.now()
        if expires_at is not None:
            if expires_at.tzinfo is None or expires_at.utcoffset() is None:
                raise NotAllowed(
                    "A personal token's expiry must include a time zone",
                    hint="Pass an aware datetime (for example, in UTC).",
                )
            if expires_at <= now:
                raise NotAllowed(
                    "A personal token must expire in the future",
                    hint="Give an expiry after now, or leave it unset for 90 days.",
                )
        expiry = expires_at or now + DEFAULT_TOKEN_LIFETIME
        if expiry > now + MAX_TOKEN_LIFETIME and not allow_long:
            raise NotAllowed(
                "A personal token may last at most a year",
                hint="Ask a hub admin to issue one that lasts longer.",
            )
        if not 1 <= len(name) <= NAME_LENGTH or not re.fullmatch(NAME_PATTERN, name):
            raise NotAllowed(
                "A personal token needs a valid name",
                hint=(
                    f"Use 1 to {NAME_LENGTH} letters, digits, or ._:- "
                    "starting with a letter or digit."
                ),
            )
        if not scopes:
            raise NotAllowed(
                "A personal token needs at least one scope",
                hint="Choose one or more of: read, write, admin.",
            )
        unique_scopes: list[TokenScope] = []
        for scope in scopes:
            known = _known_scope(scope)
            if known not in unique_scopes:
                unique_scopes.append(known)
        found_user = await self._user(user)
        if found_user is None:
            raise NotAllowed(
                f"Unknown user {user!r}",
                hint="Create the user before issuing a token.",
            )
        if found_user.status is not UserStatus.ACTIVE:
            raise NotAllowed(
                f"User {user!r} is not active",
                hint="Activate the user before issuing a token.",
            )
        token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
        record = AccessToken(
            user=user,
            user_id=found_user.id,
            name=name,
            prefix=prefix_of(token),
            hash=hash_token(token),
            workspaces=list(workspaces) if workspaces is not None else None,
            scopes=unique_scopes,
            expires_at=expiry,
        )
        stored = await self._hub.upsert_record(record)
        return IssuedToken(token=token, access_token=stored)

    async def list(self, user: UserHandle | None = None) -> list[AccessToken]:
        """The tokens (for `user` when given), oldest first."""
        query = RecordQuery(where={"user": user}) if user is not None else RecordQuery()
        found = await self._hub.list_records(AccessToken, query)
        return sorted(found, key=lambda one: (one.created_at, one.id))

    async def get(self, token_id: UUID) -> AccessToken | None:
        """The token with this id, or None."""
        return await self._hub.get_record(AccessToken, token_id)

    async def revoke(self, token_id: UUID) -> bool:
        """Revoke the token with this id: it stops working at once. True when it existed."""
        found = await self._hub.get_record(AccessToken, token_id)
        if found is None:
            return False
        deleted = await self._hub.delete_record(AccessToken, token_id)
        if deleted:
            notify_access_changed(user_id=found.user_id, credential=found.prefix)
        return deleted

    async def by_hash(self, digest: str) -> AccessToken | None:
        """The token with this SHA-256 (hex), or None."""
        found = await self._hub.list_records(
            AccessToken, RecordQuery(where={"hash": digest}, limit=1)
        )
        return found[0] if found else None

    async def verify(
        self,
        token: str,
        *,
        workspace: WorkspaceName | None = None,
        scope: TokenScope | None = None,
    ) -> AccessToken | None:
        """The token's record when `token` is known, its user is active, and it is unexpired and
        allowed for `workspace` and `scope`; otherwise None. Does not note its use (see `use`).

        `workspace=None` only skips the token's own workspace limit; it does not mean the user
        may use any workspace. Whoever calls this (32.6) must still check the user's membership
        of the workspace it is serving."""
        found = await self.by_hash(hash_token(token))
        if found is None:
            return None
        if not found.allows(workspace=workspace, scope=scope, now=self._clock.now()):
            return None
        user = await self._user(found.user)
        if user is None or user.status is not UserStatus.ACTIVE or user.id != found.user_id:
            return None
        return found

    async def use(
        self,
        token: str,
        *,
        workspace: WorkspaceName | None = None,
        scope: TokenScope | None = None,
    ) -> AccessToken | None:
        """`verify`, and when it passes, note `last_used_at` on the token (at most once a
        minute). Never writes the record back if it was revoked or changed since the check."""
        found = await self.verify(token, workspace=workspace, scope=scope)
        if found is None:
            return None
        now = self._clock.now()
        if found.last_used_at is not None and now - found.last_used_at < USED_AT_INTERVAL:
            return found
        updated = found.model_copy(update={"last_used_at": now})
        if await self._hub.swap_record(found, updated):
            return await self.get(found.id)
        return await self.verify(token, workspace=workspace, scope=scope)

    async def _user(self, handle: UserHandle) -> User | None:
        """The user with `handle` on the hub, or None."""
        found = await self._hub.list_records(User, RecordQuery(where={"handle": handle}, limit=1))
        return found[0] if found else None
