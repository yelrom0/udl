"""
-------------
- leaving.py -
-------------

What a deleted workspace leaves behind (32.18): its memberships, invitations, OAuth grants,
token limits and default workspace are forgotten, and the OAuth server's in-memory state for
it is dropped. When a workspace is renamed (57.10), they follow it to its new name instead.
"""

# System Imports
from collections.abc import Callable
from typing import Final
from uuid import UUID

# Local Imports
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import DuplicateKey
from udl.people.access_changes import notify_access_changed
from udl.people.records import (
    AccessNotice,
    AccessRule,
    AccessToken,
    CustomRole,
    Group,
    GroupMember,
    Invite,
    Membership,
    OAuthGrant,
    RoleBinding,
    User,
)

__all__ = ["follow_workspace", "forget_workspace"]

_OF_A_WORKSPACE: Final = (
    Membership,
    GroupMember,
    Group,
    AccessRule,
    RoleBinding,
    CustomRole,
    Invite,
    AccessNotice,
    OAuthGrant,
)
"""The hub's records that are one workspace's, by its name in `workspace`."""


async def forget_workspace(
    hub: DBManager,
    workspace: str,
    forget_oauth: Callable[[str], None] | None = None,
) -> None:
    """Take away every hub record that names `workspace`, and call `forget_oauth` for its live
    OAuth state."""
    memberships = await hub.list_records(Membership, RecordQuery(where={"workspace": workspace}))
    handles = {membership.user for membership in memberships}
    for membership in memberships:
        await hub.delete_record(Membership, membership.id)
    for member in await hub.list_records(GroupMember, RecordQuery(where={"workspace": workspace})):
        await hub.delete_record(GroupMember, member.id)
    for group in await hub.list_records(Group, RecordQuery(where={"workspace": workspace})):
        await hub.delete_record(Group, group.id)
    for rule in await hub.list_records(AccessRule, RecordQuery(where={"workspace": workspace})):
        await hub.delete_record(AccessRule, rule.id)
    for binding in await hub.list_records(RoleBinding, RecordQuery(where={"workspace": workspace})):
        await hub.delete_record(RoleBinding, binding.id)
    for role in await hub.list_records(CustomRole, RecordQuery(where={"workspace": workspace})):
        await hub.delete_record(CustomRole, role.id)
    changed_users: set[UUID] = {
        user.id for user in await hub.list_records(User, RecordQuery()) if user.handle in handles
    }
    for invite in await hub.list_records(Invite, RecordQuery(where={"workspace": workspace})):
        await hub.delete_record(Invite, invite.id)
    for notice in await hub.list_records(AccessNotice, RecordQuery(where={"workspace": workspace})):
        await hub.delete_record(AccessNotice, notice.id)
    for grant in await hub.list_records(OAuthGrant, RecordQuery(where={"workspace": workspace})):
        await hub.delete_record(OAuthGrant, grant.id)
        notify_access_changed(user_id=grant.user_id, credential=grant.client_id)
    for token in await hub.list_records(AccessToken, RecordQuery()):
        if token.workspaces is None or workspace not in token.workspaces:
            continue
        left = [name for name in token.workspaces if name != workspace]
        if left:
            await hub.upsert_record(token.model_copy(update={"workspaces": left}))
            notify_access_changed(user_id=token.user_id, credential=token.prefix)
        else:
            await hub.delete_record(AccessToken, token.id)
            notify_access_changed(user_id=token.user_id, credential=token.prefix)
    for user_id in changed_users:
        notify_access_changed(user_id=user_id)
    for user in await hub.list_records(User, RecordQuery(where={"default_workspace": workspace})):
        await hub.upsert_record(user.model_copy(update={"default_workspace": None}))
    if forget_oauth is not None:
        forget_oauth(workspace)


async def follow_workspace(hub: DBManager, old: str, new: str) -> None:
    """Make every hub record that names the workspace `old` name `new`, which it is called now.
    Running it again moves what an earlier run left; a record `new` already has one like (somebody
    was invited again meanwhile) wins over the old one. An OAuth grant keeps its `resource`: the
    address the program was given still leads to the workspace."""
    handles = {
        membership.user
        for membership in await hub.list_records(Membership, RecordQuery(where={"workspace": old}))
    }
    for kind in _OF_A_WORKSPACE:
        for record in await hub.list_records(kind, RecordQuery(where={"workspace": old})):
            try:
                await hub.upsert_record(record.model_copy(update={"workspace": new}))
            except DuplicateKey:
                await hub.delete_record(kind, record.id)
            if isinstance(record, OAuthGrant):
                notify_access_changed(user_id=record.user_id, credential=record.client_id)
    for token in await hub.list_records(AccessToken, RecordQuery()):
        if token.workspaces is None or old not in token.workspaces:
            continue
        names = list(dict.fromkeys(new if name == old else name for name in token.workspaces))
        await hub.upsert_record(token.model_copy(update={"workspaces": names}))
        notify_access_changed(user_id=token.user_id, credential=token.prefix)
    for user in await hub.list_records(User, RecordQuery()):
        if user.default_workspace == old:
            await hub.upsert_record(user.model_copy(update={"default_workspace": new}))
        if user.handle in handles:
            notify_access_changed(user_id=user.id)
