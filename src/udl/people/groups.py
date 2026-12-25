"""
------------
- groups.py -
------------

Groups of people and agents (57.1): a workspace's named groups, kept in the hub's database
(or, on a standalone udl, in its own database). A group holds only people and agents, never
another group; a group managed by a provider is read-only by hand.
"""

# System Imports
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING
from uuid import uuid4

# Local Imports
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import AlreadyExists, ConfigError, DoesNotExist, DuplicateKey, NotAllowed
from udl.people.access_changes import notify_access_changed
from udl.people.records import (
    GROUP_MEMBER_PATTERN,
    Group,
    GroupMember,
    Membership,
    UserHandle,
)

if TYPE_CHECKING:
    from udl.automations.bus import EventBus

_MEMBER = re.compile(GROUP_MEMBER_PATTERN)

Changed = Callable[[Group, list[str], list[str]], Awaitable[None]]
"""Called with a group and the members added and removed (names only)."""

AgentExists = Callable[[str], Awaitable[bool]]
"""Whether an agent of that name exists in the workspace."""


class Groups:
    """A workspace's groups: listing, changing, members and deleting them."""

    def __init__(
        self,
        db: DBManager,
        *,
        agent_exists: AgentExists,
        hub: bool = True,
        workspace: str = "default",
        on_changed: Changed | None = None,
        owner: UserHandle = "owner",
    ) -> None:
        self._db = db
        self._agent_exists = agent_exists
        self._hub = hub
        self._workspace = workspace
        self._on_changed = on_changed
        self._owner = owner

    @property
    def workspace(self) -> str:
        return self._workspace

    async def list(self) -> list[Group]:
        """The workspace's groups, by name."""
        found = await self._db.list_records(
            Group, RecordQuery(where={"workspace": self._workspace})
        )
        return sorted(found, key=lambda group: group.name)

    async def get(self, name: str) -> Group:
        """The group called `name`. Raises DoesNotExist when there is none."""
        found = await self._db.list_records(
            Group, RecordQuery(where={"workspace": self._workspace, "name": name}, limit=1)
        )
        if not found:
            raise DoesNotExist(
                f"No group called {name!r} in workspace {self._workspace!r}",
                hint="List the groups with `udl groups`.",
            )
        return found[0]

    async def members(self, name: str) -> list[GroupMember]:
        """The members of the group called `name`, by name."""
        await self.get(name)
        found = await self._db.list_records(
            GroupMember, RecordQuery(where={"workspace": self._workspace, "group": name})
        )
        return sorted(found, key=lambda member: member.member)

    async def all_members(self) -> list[GroupMember]:
        """Every group membership of the workspace, in one query."""
        found = await self._db.list_records(
            GroupMember, RecordQuery(where={"workspace": self._workspace})
        )
        return sorted(found, key=lambda member: (member.group, member.member))

    async def set(
        self,
        name: str,
        *,
        title: str | None = None,
        description: str | None = None,
        managed_by: str = "people",
    ) -> Group:
        """Create the group called `name`, or change its title and description.

        A group managed by a provider is read-only by hand."""
        existing = await self._find(name)
        if existing is not None:
            if existing.managed_by != "people":
                raise NotAllowed(
                    f"The group {name!r} is managed by {existing.managed_by}",
                    hint="Change it in the provider that manages it.",
                )
            updates: dict[str, object] = {}
            if title is not None:
                updates["title"] = title
            if description is not None:
                updates["description"] = description
            if managed_by != existing.managed_by:
                raise NotAllowed(
                    "A group's manager cannot be changed by hand",
                    hint="Create a new group with the manager it should have.",
                )
            if not updates:
                return existing
            changed = await self._db.upsert_record(existing.model_copy(update=updates))
            await self._changed(changed, [], [])
            return changed
        try:
            group = Group(
                workspace=self._workspace,
                name=name,
                title=title or "",
                description=description or "",
                managed_by=managed_by,
            )
        except ValueError as error:
            raise ConfigError(
                f"The group {name!r} is not valid: {error}",
                hint="Use a lowercase name and people or provider:<name> for its manager.",
            ) from None
        try:
            created = await self._db.upsert_record(group)
        except DuplicateKey:
            raise AlreadyExists(
                f"A group called {name!r} already exists in workspace {self._workspace!r}",
                hint="Change it with set_group instead.",
            ) from None
        await self._changed(created, [], [])
        return created

    async def validate_add(self, name: str, member: str) -> Group:
        """Check that `member` may be added to the group called `name`, without changing it."""
        group = await self.get(name)
        self._check_mutable(group)
        await self._check_member(member)
        return group

    async def validate_remove(self, name: str, member: str) -> GroupMember | None:
        """The group membership to remove, after checking the group is mutable; None if absent."""
        group = await self.get(name)
        self._check_mutable(group)
        return await self._find_member(name, member)

    async def add(self, name: str, member: str, *, added_by: str = "") -> GroupMember:
        """Add `member` (`user:<handle>` or `agent:<name>`) to the group called `name`."""
        group = await self.validate_add(name, member)
        existing = await self._find_member(name, member)
        if existing is not None:
            return existing
        try:
            stored = await self._db.upsert_record(
                GroupMember(
                    workspace=self._workspace,
                    group=name,
                    member=member,
                    added_by=added_by,
                    managed_by="people",
                )
            )
        except DuplicateKey:
            existing = await self._find_member(name, member)
            if existing is not None:
                return existing
            raise
        await self._changed(group, [member], [])
        notify_access_changed(handle=member)
        return stored

    async def remove(self, name: str, member: str) -> bool:
        """Remove `member` from the group called `name`; True when they were in it."""
        group = await self.get(name)
        self._check_mutable(group)
        existing = await self._find_member(name, member)
        if existing is None:
            return False
        removed = await self._db.delete_record(GroupMember, existing.id)
        if removed:
            await self._changed(group, [], [member])
            notify_access_changed(handle=member)
        return removed

    async def delete(self, name: str) -> bool:
        """Delete a group and its memberships."""
        group = await self.get(name)
        self._check_mutable(group)
        members = await self.members(name)
        for member in members:
            await self._db.delete_record(GroupMember, member.id)
        deleted = await self._db.delete_record(Group, group.id)
        if deleted:
            await self._changed(group, [], [one.member for one in members])
            for one in members:
                notify_access_changed(handle=one.member)
        return deleted

    async def remove_member_everywhere(self, member: str) -> int:
        """Take `member` out of every group of this workspace. Returns how many were removed."""
        found = await self._db.list_records(
            GroupMember, RecordQuery(where={"workspace": self._workspace, "member": member})
        )
        removed = 0
        for record in found:
            if await self._db.delete_record(GroupMember, record.id):
                removed += 1
                group = await self._find(record.group)
                if group is not None:
                    await self._changed(group, [], [member])
                    notify_access_changed(handle=member)
        return removed

    async def _find(self, name: str) -> Group | None:
        found = await self._db.list_records(
            Group, RecordQuery(where={"workspace": self._workspace, "name": name}, limit=1)
        )
        return found[0] if found else None

    async def _find_member(self, name: str, member: str) -> GroupMember | None:
        found = await self._db.list_records(
            GroupMember,
            RecordQuery(
                where={"workspace": self._workspace, "group": name, "member": member}, limit=1
            ),
        )
        return found[0] if found else None

    def _check_mutable(self, group: Group) -> None:
        if group.managed_by != "people":
            raise NotAllowed(
                f"The group {group.name!r} is managed by {group.managed_by}",
                hint="Change it in the provider that manages it.",
            )

    async def _check_member(self, member: str) -> None:
        if member.startswith("group:"):
            raise NotAllowed(
                "Groups cannot nest: a group cannot be a member of another group",
                hint="Add the people and agents themselves instead.",
            )
        if _MEMBER.fullmatch(member) is None:
            raise ConfigError(
                f"{member!r} is not a group member",
                hint="Name a member user:<handle> or agent:<name>.",
            )
        kind, _, name = member.partition(":")
        if kind == "user":
            if self._hub:
                found = await self._db.list_records(
                    Membership,
                    RecordQuery(where={"workspace": self._workspace, "user": name}, limit=1),
                )
                if not found:
                    raise NotAllowed(
                        f"{name!r} is not a member of workspace {self._workspace!r}",
                        hint="Add them to the workspace before adding them to a group.",
                    )
            elif name != self._owner:
                raise NotAllowed(
                    f"{name!r} is not the owner of this udl",
                    hint="On a standalone udl only its owner and its agents are people here.",
                )
            return
        if not await self._agent_exists(name):
            raise NotAllowed(
                f"No agent called {name!r} in this workspace",
                hint="Create the agent before adding it to a group.",
            )

    async def _changed(self, group: Group, added: Sequence[str], removed: Sequence[str]) -> None:
        if self._on_changed is None:
            return
        await self._on_changed(group, list(added), list(removed))


async def publish_group_changed(
    bus: EventBus,
    workspace: str,
    group: str,
    added: Sequence[str],
    removed: Sequence[str],
) -> None:
    """Publish `people.group.changed` for a group of `workspace`, with the member names only."""
    from udl.automations.bus import NewEvent
    from udl.automations.events import GroupChangedData

    data = GroupChangedData(
        workspace=workspace,
        group=group,
        added=list(added),
        removed=list(removed),
    )
    await bus.publish(
        NewEvent(
            type="people.group.changed",
            data=data.model_dump(mode="json"),
            dedupe_key=uuid4().hex,
        )
    )
