"""
-------------
- leaving.py -
-------------

What a deleted workspace leaves behind (32.18): its memberships, invitations, OAuth grants,
token limits and default workspace are forgotten, and the OAuth server's in-memory state for
it is dropped.
"""

# System Imports
from __future__ import annotations

# Local Imports
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.people.oauth_server import OAuthServer
from udl.people.records import AccessToken, Invite, Membership, OAuthGrant, User

__all__ = ["forget_workspace"]


async def forget_workspace(hub: DBManager, workspace: str) -> None:
    """Take away every hub record that names `workspace`, and its live OAuth state."""
    for membership in await hub.list_records(
        Membership, RecordQuery(where={"workspace": workspace})
    ):
        await hub.delete_record(Membership, membership.id)
    for invite in await hub.list_records(Invite, RecordQuery(where={"workspace": workspace})):
        await hub.delete_record(Invite, invite.id)
    for grant in await hub.list_records(OAuthGrant, RecordQuery(where={"workspace": workspace})):
        await hub.delete_record(OAuthGrant, grant.id)
    for token in await hub.list_records(AccessToken, RecordQuery()):
        if token.workspaces is None or workspace not in token.workspaces:
            continue
        left = [name for name in token.workspaces if name != workspace]
        if left:
            await hub.upsert_record(token.model_copy(update={"workspaces": left}))
        else:
            await hub.delete_record(AccessToken, token.id)
    for user in await hub.list_records(User, RecordQuery(where={"default_workspace": workspace})):
        await hub.upsert_record(user.model_copy(update={"default_workspace": None}))
    OAuthServer.forget_live_workspace(workspace)
