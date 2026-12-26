"""
------------------
- memberships.py -
------------------

A workspace's memberships in the hub's database (32.1): setting a role, removing a member, and
keeping every workspace with at least one owner.
"""

# System Imports
import asyncio
from collections.abc import Awaitable, Callable, Sequence
from weakref import WeakValueDictionary

# Local Imports
from udl.db.manager import DBManager
from udl.db.records import Record, RecordQuery
from udl.errors import NotAllowed
from udl.hub.records import WorkspaceName
from udl.people.access_changes import notify_access_changed
from udl.people.records import (
    AccessRule,
    Membership,
    Role,
    RoleBinding,
    User,
    UserHandle,
    UserStatus,
)

LAST_OWNER = "A workspace must keep at least one owner"
"""What removing or demoting a workspace's only owner says."""
LAST_OWNER_HINT = "Make another member an owner before removing or demoting this one."
"""What to do about a refused removal or demotion."""

# One lock per (hub database, workspace), shared by every Memberships in this process. Weak
# values: a lock is kept only while a change is holding or waiting for it.
_LOCKS: WeakValueDictionary[tuple[tuple[tuple[str, str, str], ...], str], asyncio.Lock] = (
    WeakValueDictionary()
)


async def active_owners(hub: DBManager, workspace: WorkspaceName) -> list[Membership]:
    """The workspace's owners whose account is active (the ones that keep it from locking
    itself out)."""
    owners = await hub.list_records(
        Membership, RecordQuery(where={"workspace": workspace, "role": Role.OWNER})
    )
    if not owners:
        return []
    users = await hub.list_records(
        User,
        RecordQuery(among={"handle": frozenset(owner.user for owner in owners)}),
    )
    active_handles = {user.handle for user in users if user.status is UserStatus.ACTIVE}
    return [owner for owner in owners if owner.user in active_handles]


class Memberships:
    """A workspace's memberships: every change keeps at least one owner."""

    def __init__(
        self,
        hub: DBManager,
        *,
        on_removed: Callable[[UserHandle, WorkspaceName], Awaitable[None]],
    ) -> None:
        self._hub = hub
        self._on_removed = on_removed

    def _database_key(self) -> tuple[tuple[str, str, str], ...]:
        """What identifies the hub's database across managers and Memberships."""
        connections = self._hub.connections
        if any(connection.plugin == "memory" for connection in connections):
            # (Each memory manager is a database of its own, not shared by its URL.)
            return (("memory", str(id(self._hub)), ""),)
        return tuple(
            (connection.name, connection.plugin, connection.url) for connection in connections
        )

    def _lock_for(self, workspace: WorkspaceName) -> asyncio.Lock:
        key = (self._database_key(), workspace)
        lock = _LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _LOCKS[key] = lock
        return lock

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

    async def set(
        self,
        user: UserHandle,
        workspace: WorkspaceName,
        role: Role,
        *,
        also: Sequence[Record] = (),
    ) -> Membership:
        """Give `user` `role` in `workspace`, creating or updating their membership.

        `also` records are written in the same batch as the membership. Raises NotAllowed
        when that would demote the workspace's only owner."""
        wanted = role
        async with self._lock_for(workspace):
            existing = await self.get(user, workspace)
            if existing is None:
                new = Membership(user=user, workspace=workspace, role=wanted)
                if also:
                    created = await self._hub.upsert_records([new, *also])
                    membership = created[0]
                    if not isinstance(membership, Membership):
                        raise RuntimeError("the created record is not a membership")
                    created_membership = membership
                else:
                    created_membership = await self._hub.upsert_record(new)
                await self._drop_person_access(user, workspace)
                return created_membership
            demoting = existing.role is Role.OWNER and wanted is not Role.OWNER
            if demoting:
                await self._keep_owner(workspace)
            changed = existing.model_copy(update={"role": wanted})
            if also:
                stored = await self._hub.upsert_records([changed, *also])
                updated = stored[0]
                if not isinstance(updated, Membership):
                    raise RuntimeError("the updated record is not a membership")
            else:
                updated = await self._hub.upsert_record(changed)
            if demoting:
                await self._ensure_owner(workspace, existing, also=also)

            await self._notify_user(user)
            return updated

    async def remove(self, user: UserHandle, workspace: WorkspaceName) -> bool:
        """Remove `user` from `workspace`: True when they were a member.

        Raises NotAllowed when they are the workspace's only owner."""
        async with self._lock_for(workspace):
            existing = await self.get(user, workspace)
            if existing is None:
                return False
            removing_owner = existing.role is Role.OWNER
            if removing_owner:
                await self._keep_owner(workspace)
            await self._on_removed(user, workspace)
            removed = await self._hub.delete_record(Membership, existing.id)
            if not removed:
                return False
            await self._drop_person_access(user, workspace)
            if removing_owner:
                await self._ensure_owner(workspace, existing)
            await self._notify_user(user)
            return True

    async def _drop_person_access(self, user: UserHandle, workspace: WorkspaceName) -> None:
        """Take away a departing member's own bindings and access rules in the workspace."""
        subject = f"user:{user}"
        for binding in await self._hub.list_records(
            RoleBinding, RecordQuery(where={"workspace": workspace, "subject": subject})
        ):
            await self._hub.delete_record(RoleBinding, binding.id)
        for rule in await self._hub.list_records(
            AccessRule, RecordQuery(where={"workspace": workspace, "subject": subject})
        ):
            await self._hub.delete_record(AccessRule, rule.id)

    async def _notify_user(self, handle: UserHandle) -> None:
        found = await self._hub.list_records(User, RecordQuery(where={"handle": handle}, limit=1))
        if found:
            notify_access_changed(user_id=found[0].id)

    async def _owners(self, workspace: WorkspaceName) -> list[Membership]:
        return await active_owners(self._hub, workspace)

    async def _keep_owner(self, workspace: WorkspaceName) -> None:
        """Refuse when `workspace` has no other owner to keep it."""
        if len(await self._owners(workspace)) <= 1:
            raise NotAllowed(LAST_OWNER, hint=LAST_OWNER_HINT)

    async def _ensure_owner(
        self, workspace: WorkspaceName, previous: Membership, *, also: Sequence[Record] = ()
    ) -> None:
        """Undo a change when another writer left `workspace` with no owner.

        The hub's database refuses Lease records (they are runtime-scoped, RecordScope.RUNTIME,
        and not HUB-scoped), so membership changes cannot take a lease there. Within one process
        the lock above serializes them;
        across processes a change is written and immediately checked and undone here, which is
        acceptable for these rare admin operations: the gap is only the time of one write and
        one read, and a crash in it is a rare operator event (never a normal request path).
        """
        if await self._owners(workspace):
            return
        await self._hub.upsert_record(previous)
        for record in also:
            await self._hub.delete_record(type(record), record.id)
        raise NotAllowed(LAST_OWNER, hint=LAST_OWNER_HINT)
