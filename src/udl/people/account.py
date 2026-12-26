"""
-------------
- account.py -
-------------

A person's own account actions (32.10): their browser sessions and personal tokens. The web
routes and the hub operations both call these functions, so there is one copy of the rules.
"""

# System Imports
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

# Local Imports
from udl.clock import Clock, SystemClock
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import DoesNotExist, NotAllowed
from udl.hub.records import WorkspaceName
from udl.people.records import AccessToken, Membership, PersonSession, User
from udl.people.sessions import PersonSessions
from udl.people.tokens import AccessTokens, IssuedToken

__all__ = [
    "issue_token",
    "list_sessions",
    "list_tokens",
    "revoke_own_session",
    "revoke_own_token",
]


async def list_sessions(
    hub: DBManager, user_id: UUID, *, clock: Clock | None = None
) -> list[PersonSession]:
    """The user's browser sessions, newest first."""
    return await PersonSessions(hub, clock=clock or SystemClock()).for_user(user_id)


async def revoke_own_session(
    hub: DBManager, user_id: UUID, session_id: UUID, *, clock: Clock | None = None
) -> bool:
    """End one of the user's own sessions; another's or an unknown id is DoesNotExist."""
    sessions = PersonSessions(hub, clock=clock or SystemClock())
    target = await sessions.get(session_id)
    if target is None:
        raise DoesNotExist("No such session")
    if target.user_id != user_id:
        raise DoesNotExist("No such session", hidden=True)
    return await sessions.revoke(target.id)


async def list_tokens(
    hub: DBManager, user: User, *, clock: Clock | None = None
) -> list[AccessToken]:
    """The user's personal tokens, oldest first."""
    tokens = await AccessTokens(hub, clock=clock or SystemClock()).list(user.handle)
    return [token for token in tokens if token.user_id == user.id]


async def issue_token(
    hub: DBManager,
    user: User,
    name: str,
    *,
    scopes: Sequence[str],
    workspaces: Sequence[WorkspaceName] | None = None,
    expires_at: datetime | None = None,
    allow_long: bool = False,
    clock: Clock | None = None,
) -> IssuedToken:
    """Issue a personal token for `user`, checking their workspace memberships first."""
    if workspaces is not None:
        memberships = await hub.list_records(Membership, RecordQuery(where={"user": user.handle}))
        member_of = {membership.workspace for membership in memberships}
        if any(workspace not in member_of for workspace in workspaces):
            raise NotAllowed(
                "You are not a member of that workspace",
                hint="Ask a hub admin to add you to the workspace first.",
            )
    return await AccessTokens(hub, clock=clock or SystemClock()).issue(
        user.handle,
        name,
        scopes=scopes,
        workspaces=workspaces,
        expires_at=expires_at,
        allow_long=allow_long,
    )


async def revoke_own_token(
    hub: DBManager, user: User, token_id: UUID, *, clock: Clock | None = None
) -> bool:
    """Revoke one of the user's own tokens; another's or an unknown id is DoesNotExist."""
    tokens = AccessTokens(hub, clock=clock or SystemClock())
    found = await tokens.get(token_id)
    if found is None:
        raise DoesNotExist("No such personal token")
    if found.user_id != user.id:
        raise DoesNotExist("No such personal token", hidden=True)
    return await tokens.revoke(token_id)
