"""
------------------
- memberships.py -
------------------

A workspace's memberships in the hub's database (32.1): setting a role, removing a member, and
keeping every workspace with at least one owner.
"""

# Local Imports
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import NotAllowed
from udl.hub.records import WorkspaceName
from udl.people.records import Membership, Role, UserHandle

LAST_OWNER = "A workspace must keep at least one owner"
"""What removing or demoting a workspace's only owner says."""


class Memberships:
    """A workspace's memberships: every change keeps at least one owner."""

    def __init__(self, hub: DBManager) -> None:
        self._hub = hub

    async def for_workspace(self, workspace: WorkspaceName) -> list[Membership]:
        """The memberships of `workspace`."""
        return await self._hub.list_records(Membership, RecordQuery(where={"workspace": workspace}))

    async def for_user(self, user: UserHandle) -> list[Membership]:
        """The memberships of `user`, in every workspace."""
        return await self._hub.list_records(Membership, RecordQuery(where={"user": user}))

    async def get(self, user: UserHandle, workspace: WorkspaceName) -> Membership | None:
        """`user`'s membership of `workspace`, or None."""
        found = await self._hub.list_records(
            Membership, RecordQuery(where={"user": user, "workspace": workspace}, limit=1)
        )
        return found[0] if found else None

    async def set(self, user: UserHandle, workspace: WorkspaceName, role: Role) -> Membership:
        """Give `user` `role` in `workspace`, creating or updating their membership.

        Raises NotAllowed when that would demote the workspace's only owner."""
        wanted = Role(role)
        existing = await self.get(user, workspace)
        if existing is None:
            return await self._hub.upsert_record(
                Membership(user=user, workspace=workspace, role=wanted)
            )
        if existing.role is Role.OWNER and wanted is not Role.OWNER:
            await self._keep_owner(workspace)
        return await self._hub.upsert_record(existing.model_copy(update={"role": wanted}))

    async def remove(self, user: UserHandle, workspace: WorkspaceName) -> bool:
        """Remove `user` from `workspace`: True when they were a member.

        Raises NotAllowed when they are the workspace's only owner."""
        existing = await self.get(user, workspace)
        if existing is None:
            return False
        if existing.role is Role.OWNER:
            await self._keep_owner(workspace)
        return await self._hub.delete_record(Membership, existing.id)

    async def _keep_owner(self, workspace: WorkspaceName) -> None:
        """Refuse when `workspace` has no other owner to keep it."""
        owners = await self._hub.list_records(
            Membership, RecordQuery(where={"workspace": workspace, "role": Role.OWNER})
        )
        if len(owners) <= 1:
            raise NotAllowed(
                LAST_OWNER,
                hint="Make another member an owner before removing or demoting this one.",
            )
