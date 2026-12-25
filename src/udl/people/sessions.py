"""
------------
- sessions -
------------

People's web sessions (32.4): a signed-in person's browser keeps a 256-bit token in the same
cookie the owner's browser uses, and only its SHA-256 is stored, as a `PersonSession` record in
the hub's database. A session lives for 12 hours, sliding when used (written at most once an
hour, with `swap_record` so a revoked session never comes back), and never past 30 days from
its creation.
"""

# System Imports
import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

# Local Imports
from udl.clock import Clock, SystemClock
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import ConfirmationRequired, NotAllowed
from udl.people.access_changes import notify_access_changed
from udl.people.principals import Principal, PrincipalKind
from udl.people.records import PersonSession, User, UserStatus

PERSON_SESSION_IDLE: Final = timedelta(hours=12)
"""How long a person's session lives after its last use."""

PERSON_SESSION_MAX: Final = timedelta(days=30)
"""The longest a person's session lasts, however often it is used."""

PERSON_SESSION_SLIDE_INTERVAL: Final = timedelta(hours=1)
"""How often a used session is written again and its cookie renewed."""

CONFIRMED_FOR: Final = timedelta(minutes=10)
"""How long a confirmation lasts before a sensitive change asks again."""


def is_confirmed(session: PersonSession, now: datetime) -> bool:
    """Whether `session` has a confirmation recent enough at `now`."""
    return session.confirmed_at is not None and now - session.confirmed_at <= CONFIRMED_FOR


async def require_confirmed(db: DBManager | None, who: Principal | None, now: datetime) -> None:
    """Refuse a signed-in person whose session was not confirmed recently enough at `now`."""
    if who is None or who.kind is not PrincipalKind.USER:
        return
    session = None
    if db is not None and who.credential is not None:
        try:
            session = await db.get_record(PersonSession, UUID(who.credential))
        except ValueError:
            session = None
    if session is None or not is_confirmed(session, now):
        raise ConfirmationRequired(
            "Confirm it's you first",
            hint="Confirm with your password or a passkey.",
        )


def hash_session_token(token: str) -> str:
    """The SHA-256 (hex) of a person's session token: what is stored, never the token itself."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class PersonSessions:
    """People's web sessions in the hub's database: sign in, check, slide and sign out."""

    def __init__(self, hub: DBManager, *, clock: Clock | None = None) -> None:
        self._hub = hub
        self._clock = clock or SystemClock()

    def _now(self) -> datetime:
        return self._clock.now()

    async def sign_in(
        self,
        user: User,
        *,
        ip: str = "",
        user_agent: str = "",
        signed_in_with: str,
    ) -> str:
        """A new session token for `user` (who must be active)."""
        if user.status is not UserStatus.ACTIVE:
            raise NotAllowed(
                "Only an active user may sign in",
                hint="Ask a hub admin to activate the account.",
            )
        await self._sweep()
        token = secrets.token_urlsafe(32)  # (256 bits)
        now = self._now()
        await self._hub.upsert_record(
            PersonSession(
                user=user.handle,
                user_id=user.id,
                token_hash=hash_session_token(token),
                expires_at=now + PERSON_SESSION_IDLE,
                last_seen_at=now,
                ip=ip[:64],
                user_agent=user_agent[:80],
                signed_in_with=signed_in_with,
                confirmed_at=now,
            )
        )
        return token

    async def _find(self, token: str | None) -> PersonSession | None:
        if not token:
            return None
        found = await self._hub.list_records(
            PersonSession,
            RecordQuery(where={"token_hash": hash_session_token(token)}, limit=1),
        )
        return found[0] if found else None

    async def get(self, session_id: UUID) -> PersonSession | None:
        """The session with this id, or None."""
        return await self._hub.get_record(PersonSession, session_id)

    async def check(self, token: str | None, *, slide: bool = True) -> PersonSession | None:
        """The live session for `token`, sliding it when it is due (unless `slide`); None when
        unknown, expired, or past its 30-day cap (dropping an expired record)."""
        record, _slid = await self.check_and_slide(token, slide=slide)
        return record

    async def check_and_slide(
        self, token: str | None, *, slide: bool = True
    ) -> tuple[PersonSession | None, bool]:
        """`check`, and whether this call slid (rewrote) the session."""
        record = await self._find(token)
        if record is None:
            return None, False
        now = self._now()
        max_expiry = record.created_at + PERSON_SESSION_MAX
        if record.expires_at <= now or max_expiry <= now:
            await self._hub.delete_record(PersonSession, record.id)
            return None, False
        if not slide or now - record.last_seen_at < PERSON_SESSION_SLIDE_INTERVAL:
            return record, False
        updated = record.model_copy(
            update={
                "last_seen_at": now,
                "expires_at": min(now + PERSON_SESSION_IDLE, max_expiry),
            }
        )
        if await self._hub.swap_record(record, updated):
            return updated, True
        # (Another request changed or revoked it: read again, and never write it back.)
        return await self._check_after_lost_swap(token), False

    async def _check_after_lost_swap(self, token: str | None) -> PersonSession | None:
        record = await self._find(token)
        if record is None:
            return None
        now = self._now()
        if record.expires_at <= now or record.created_at + PERSON_SESSION_MAX <= now:
            await self._hub.delete_record(PersonSession, record.id)
            return None
        return record

    async def sign_out(self, token: str | None) -> bool:
        """End the session `token` names: True when there was one."""
        record = await self._find(token)
        if record is None:
            return False
        return await self._revoke_record(record)

    async def revoke(self, session_id: UUID) -> bool:
        """End the session with this id: True when there was one."""
        record = await self._hub.get_record(PersonSession, session_id)
        if record is None:
            return False
        return await self._revoke_record(record)

    async def _revoke_record(self, record: PersonSession) -> bool:
        deleted = await self._hub.delete_record(PersonSession, record.id)
        if deleted:
            notify_access_changed(user_id=record.user_id, credential=str(record.id))
        return deleted

    async def for_user(self, user_id: UUID) -> list[PersonSession]:
        """The user's sessions, newest first."""
        found = await self._hub.list_records(PersonSession, RecordQuery(where={"user_id": user_id}))
        return sorted(found, key=lambda one: (one.created_at, one.id), reverse=True)

    async def sign_out_others(self, user_id: UUID, *, keep: UUID | None = None) -> int:
        """End every session of `user_id` except `keep` (if given); return how many ended."""
        ended = 0
        for record in await self.for_user(user_id):
            if keep is not None and record.id == keep:
                continue
            if await self._revoke_record(record):
                ended += 1
        return ended

    async def sign_out_with(self, user_id: UUID, signed_in_with: str) -> int:
        """End every session of `user_id` that was signed in with `signed_in_with`."""
        ended = 0
        for record in await self.for_user(user_id):
            if record.signed_in_with != signed_in_with:
                continue
            if await self._revoke_record(record):
                ended += 1
        return ended

    async def sign_out_everywhere(self, user_id: UUID) -> int:
        """End every session of `user_id`; return how many ended."""
        return await self.sign_out_others(user_id, keep=None)

    async def _sweep(self) -> None:
        now = self._now()
        for record in await self._hub.list_records(
            PersonSession, RecordQuery(before={"expires_at": now})
        ):
            await self._hub.delete_record(PersonSession, record.id)
