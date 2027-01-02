"""
------------
- notices.py -
------------

What other people change about a person's access (32.28): notices they see in udl, kept for a
year, and marked seen when they have read them.
"""

# System Imports
from datetime import datetime, timedelta
from uuid import UUID

# Local Imports
from udl.db.manager import DBManager
from udl.db.models import utcnow
from udl.db.records import RecordQuery
from udl.people.principals import Principal, PrincipalKind
from udl.people.records import AccessNotice, AccessNoticeKind, UserHandle

ACCESS_NOTICE_KEEP = timedelta(days=365)
"""How long an access notice is kept."""

__all__ = [
    "ACCESS_NOTICE_KEEP",
    "actor_label",
    "list_access_notices",
    "make_access_notice",
    "mark_access_notices_seen",
    "prune_access_notices",
    "record_access_notice",
]


def actor_label(who: Principal | None = None) -> str | None:
    """How a notice's `by` names `who` (None when there is no caller)."""
    from udl.people.principals import current_principal

    caller = who if who is not None else current_principal.get()
    if caller is None:
        return None
    if caller.kind is PrincipalKind.OWNER:
        return "owner"
    if caller.kind is PrincipalKind.USER:
        return caller.name
    return f"{caller.kind.value}: {caller.name}"


def make_access_notice(
    *,
    user: UserHandle,
    user_id: UUID,
    what: AccessNoticeKind,
    workspace: str | None = None,
    by: Principal | None = None,
    at: datetime | None = None,
    even_own: bool = False,
    actor: str | None = None,
) -> AccessNotice | None:
    """The notice for `user` when somebody else made the change (None when they did).

    `even_own=True` writes the notice also when the person made the change themselves
    (signing in on another device, adding a password), and `actor` names what made it
    (that browser)."""
    from udl.people.principals import current_principal

    caller = by if by is not None else current_principal.get()
    if caller is None:
        return None
    if caller.kind is PrincipalKind.USER and caller.user_id == user_id and not even_own:
        return None
    label = actor if actor is not None else actor_label(caller)
    if label is None:
        return None
    if what is AccessNoticeKind.PASSKEY_ADDED and caller.kind is PrincipalKind.OWNER:
        label = "the server's owner"
    return AccessNotice(
        user_id=user_id,
        what=what,
        workspace=workspace,
        by=label,
        at=at if at is not None else utcnow(),
    )


async def record_access_notice(
    hub: DBManager,
    *,
    user: UserHandle,
    user_id: UUID,
    what: AccessNoticeKind,
    workspace: str | None = None,
    by: Principal | None = None,
    at: datetime | None = None,
    even_own: bool = False,
    actor: str | None = None,
) -> AccessNotice | None:
    """Write a notice for `user` when somebody else made the change (None when they did)."""
    notice = make_access_notice(
        user=user,
        user_id=user_id,
        what=what,
        workspace=workspace,
        by=by,
        at=at,
        even_own=even_own,
        actor=actor,
    )
    if notice is None:
        return None
    return await hub.upsert_record(notice)


async def prune_access_notices(hub: DBManager, *, now: datetime | None = None) -> int:
    """Remove access notices older than a year; returns how many were removed."""
    moment = now or utcnow()
    return await hub.prune_records(AccessNotice, moment - ACCESS_NOTICE_KEEP)


async def list_access_notices(
    hub: DBManager, user_id: UUID, *, now: datetime | None = None
) -> list[AccessNotice]:
    """A person's own access notices from the last year, newest first."""
    moment = now or utcnow()
    found = await hub.list_records(AccessNotice, RecordQuery(where={"user_id": user_id}))
    found = [notice for notice in found if notice.at >= moment - ACCESS_NOTICE_KEEP]
    found.sort(key=lambda notice: (notice.at, notice.id), reverse=True)
    return found


async def mark_access_notices_seen(
    hub: DBManager, user_id: UUID, *, now: datetime | None = None, until: datetime | None = None
) -> int:
    """Mark a person's unseen notices as seen: all of them, or those up to `until` (the newest
    one that they were shown); returns how many were marked."""
    moment = now or utcnow()
    unseen = [
        notice
        for notice in await list_access_notices(hub, user_id, now=moment)
        if notice.seen_at is None and (until is None or notice.at <= until)
    ]
    if not unseen:
        return 0
    marked = [notice.model_copy(update={"seen_at": moment}) for notice in unseen]
    await hub.upsert_records(marked)
    return len(marked)
