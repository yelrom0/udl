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
from udl.db.records import Record, RecordQuery, record_kind
from udl.errors import AlreadyExists, ConfigError, DoesNotExist, DuplicateKey, InUse, NotAllowed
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
        hub: bool = True,
        workspace: str = "default",
        agent_exists: AgentExists | None = None,
        on_changed: Changed | None = None,
        owner: UserHandle = "owner",
    ) -> None:
        self._db = db
        self._hub = hub
        self._workspace = workspace
        self._agent_exists = agent_exists
        self._on_changed = on_changed
        self._owner = owner

    @property
    def workspace(self) -> str:
        return self._workspace

    async def list(self) -> list[Group]:
        """The workspace's groups, by slug."""
        found = await self._db.list_records(
            Group, RecordQuery(where={"workspace": self._workspace})
        )
        return sorted(found, key=lambda group: group.slug)

    async def get(self, slug: str) -> Group:
        """The group called `slug`. Raises DoesNotExist when there is none."""
        found = await self._db.list_records(
            Group, RecordQuery(where={"workspace": self._workspace, "slug": slug}, limit=1)
        )
        if not found:
            raise DoesNotExist(
                f"No group called {slug!r} in workspace {self._workspace!r}",
                hint="List the groups with `udl groups`.",
            )
        return found[0]

    async def members(self, slug: str) -> list[GroupMember]:
        """The members of the group called `slug`, by name."""
        await self.get(slug)
        found = await self._db.list_records(
            GroupMember, RecordQuery(where={"workspace": self._workspace, "group": slug})
        )
        return sorted(found, key=lambda member: member.member)

    async def set(
        self,
        slug: str,
        *,
        title: str | None = None,
        description: str | None = None,
        managed_by: str = "people",
    ) -> Group:
        """Create the group called `slug`, or change its title and description.

        A group managed by a provider is read-only by hand."""
        existing = await self._find(slug)
        if existing is not None:
            if existing.managed_by != "people":
                raise NotAllowed(
                    f"The group {slug!r} is managed by {existing.managed_by}",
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
            return await self._db.upsert_record(existing.model_copy(update=updates))
        try:
            group = Group(
                workspace=self._workspace,
                slug=slug,
                title=title or "",
                description=description or "",
                managed_by=managed_by,
            )
        except ValueError as error:
            raise ConfigError(
                f"The group {slug!r} is not valid: {error}",
                hint="Use a lowercase slug and people or provider:<name> for its manager.",
            ) from None
        try:
            return await self._db.upsert_record(group)
        except DuplicateKey:
            raise AlreadyExists(
                f"A group called {slug!r} already exists in workspace {self._workspace!r}",
                hint="Change it with set_group instead.",
            ) from None

    async def add(self, slug: str, member: str) -> GroupMember:
        """Add `member` (`user:<handle>` or `agent:<name>`) to the group called `slug`."""
        group = await self.get(slug)
        self._check_mutable(group)
        await self._check_member(member)
        existing = await self._find_member(slug, member)
        if existing is not None:
            return existing
        stored = await self._db.upsert_record(
            GroupMember(workspace=self._workspace, group=slug, member=member)
        )
        await self._changed(group, [member], [])
        return stored

    async def remove(self, slug: str, member: str) -> bool:
        """Remove `member` from the group called `slug`; True when they were in it."""
        group = await self.get(slug)
        self._check_mutable(group)
        existing = await self._find_member(slug, member)
        if existing is None:
            return False
        removed = await self._db.delete_record(GroupMember, existing.id)
        if removed:
            await self._changed(group, [], [member])
        return removed

    async def delete(self, slug: str, *, force: bool = False) -> bool:
        """Delete a group and its memberships.

        Raises InUse while a role binding names the group, unless `force` is true (which deletes
        those bindings too)."""
        group = await self.get(slug)
        self._check_mutable(group)
        bindings = await self._bindings_for_group(group)
        if bindings and not force:
            labels = ", ".join(self._binding_label(binding) for binding in bindings)
            raise InUse(
                f"The group {slug!r} is named by role bindings: {labels}",
                hint="Remove those bindings, or delete the group with force to remove them too.",
            )
        if bindings:
            for binding in bindings:
                await self._db.delete_record(type(binding), binding.id)
        members = await self.members(slug)
        for member in members:
            await self._db.delete_record(GroupMember, member.id)
        deleted = await self._db.delete_record(Group, group.id)
        if deleted and members:
            await self._changed(group, [], [one.member for one in members])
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
        return removed

    async def binding_labels(self, slug: str) -> list[str]:
        """The role bindings that name the group called `slug`, as readable labels."""
        group = await self.get(slug)
        return [self._binding_label(binding) for binding in await self._bindings_for_group(group)]

    async def _find(self, slug: str) -> Group | None:
        found = await self._db.list_records(
            Group, RecordQuery(where={"workspace": self._workspace, "slug": slug}, limit=1)
        )
        return found[0] if found else None

    async def _find_member(self, slug: str, member: str) -> GroupMember | None:
        found = await self._db.list_records(
            GroupMember,
            RecordQuery(
                where={"workspace": self._workspace, "group": slug, "member": member}, limit=1
            ),
        )
        return found[0] if found else None

    def _check_mutable(self, group: Group) -> None:
        if group.managed_by != "people":
            raise NotAllowed(
                f"The group {group.slug!r} is managed by {group.managed_by}",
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
        if not await self._agent_stands(name):
            raise NotAllowed(
                f"No agent called {name!r} in this workspace",
                hint="Create the agent before adding it to a group.",
            )

    async def _agent_stands(self, name: str) -> bool:
        if self._agent_exists is not None:
            return await self._agent_exists(name)
        kind = _record_kind("orch_agent")
        if kind is None:
            return False
        if "name" in kind.indexed:
            found = await self._db.list_records(kind, RecordQuery(where={"name": name}, limit=1))
            return bool(found)
        found = await self._db.list_records(kind, RecordQuery())
        return any(getattr(record, "name", None) == name for record in found)

    async def _bindings_for_group(self, group: Group) -> list[Record]:
        kind = _record_kind("role_binding")
        if kind is None:
            return []
        if "workspace" in kind.indexed:
            found = await self._db.list_records(
                kind, RecordQuery(where={"workspace": group.workspace})
            )
        else:
            found = await self._db.list_records(kind, RecordQuery())
        subject = f"group:{group.slug}"
        return [one for one in found if getattr(one, "subject", None) == subject]

    def _binding_label(self, binding: Record) -> str:
        role = getattr(binding, "role", "")
        resource = getattr(binding, "resource", "")
        return f"{role} on {resource}"

    async def _changed(self, group: Group, added: Sequence[str], removed: Sequence[str]) -> None:
        if self._on_changed is None or not (added or removed):
            return
        await self._on_changed(group, list(added), list(removed))


def _record_kind(name: str) -> type[Record] | None:
    """The record kind called `name`, when it has been registered (e.g. role_binding, from 57.2)."""
    try:
        return record_kind(name)
    except KeyError:
        return None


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
