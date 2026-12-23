"""
----------------------
- name_rewrite.py -
----------------------

Reading and rewriting people's names in orch's stored records (32.8). Inputs and filters accept
the old person spelling as `user:<handle>`, while stored records are rewritten once when
`udl serve` starts the orch service, before the dispatcher does.
"""

# System Imports
import contextlib
import logging
from typing import Final
from uuid import UUID

# Package Imports
from udl.db.manager import DBManager
from udl.db.records import Record, RecordQuery
from udl.errors import DuplicateKey
from udl.people.records import Membership, Role, User, UserStatus
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import names
from udl.plugins.apps.orch.models import (
    CANCELLED,
    DONE,
    MERGED,
    MOVED,
    ActionState,
    OwnerKind,
)
from udl.plugins.apps.orch.records import (
    Agent,
    Chat,
    ChatToken,
    Counter,
    HumanAction,
    Link,
    Message,
    Note,
    Question,
    StateChange,
    Task,
)

log = logging.getLogger(__name__)

MARK_PROJECT: Final = "udl"
MARK_PREFIX: Final = "__names_rewritten__"
"""The counter row that says the rewrite is through in this database."""

_CLOSED_TASK_STATES: Final = frozenset({DONE, CANCELLED, MERGED, MOVED})
"""Task states that are no longer open (a note is only left on an open task)."""


async def is_rewritten(records: AppRecords) -> bool:
    """Whether the rewrite has run through in `records`' database."""
    found = await records.list(
        Counter, RecordQuery(where={"project": MARK_PROJECT, "prefix": MARK_PREFIX}, limit=1)
    )
    return bool(found)


async def matching_values(records: AppRecords, wanted: str) -> list[str]:
    """The stored spellings that match input `wanted`: the new spelling, and the old one while
    the rewrite has not run through."""
    normalized = names.normalize(wanted)
    if not names.is_person(normalized) or await is_rewritten(records):
        return [normalized]
    handle = names.handle(normalized) or ""
    legacy = f"{names.LEGACY_PREFIX}{handle}"
    return [normalized, legacy] if legacy != normalized else [normalized]


async def has_membership(hub: DBManager, workspace: str, handle: str) -> bool:
    """Whether `handle` is a member of `workspace` on the hub (whatever their account status)."""
    found = await hub.list_records(
        Membership, RecordQuery(where={"user": handle, "workspace": workspace}, limit=1)
    )
    return bool(found)


async def is_active_member(hub: DBManager, workspace: str, handle: str) -> bool:
    """Whether `handle` is an active member of `workspace` on the hub."""
    if not await has_membership(hub, workspace, handle):
        return False
    users = await hub.list_records(User, RecordQuery(where={"handle": handle}, limit=1))
    if not users:
        return True  # (a membership without an account row is still a membership)
    return users[0].status is UserStatus.ACTIVE


async def first_admin_handle(hub: DBManager) -> str | None:
    """The handle of the hub's first admin (a hub admin user, else the first workspace owner or
    admin), for the agents that have no owner yet (32.8)."""
    users = await hub.list_records(User, RecordQuery())
    admins = [one for one in users if one.hub_admin]
    if admins:
        return sorted(admins, key=lambda one: (one.created_at, one.handle))[0].handle
    members = await hub.list_records(Membership, RecordQuery())
    for role in (Role.OWNER, Role.ADMIN):
        found = [one for one in members if one.role is role]
        if found:
            return sorted(found, key=lambda one: (one.created_at, one.user))[0].user
    return None


async def _assign_agent_owners(records: AppRecords, hub: DBManager) -> None:
    """Give every agent without an owner the hub's first admin (32.8)."""
    handle = await first_admin_handle(hub)
    if handle is None:
        return
    for agent in await records.list(Agent, RecordQuery()):
        if not agent.owner:
            await records.save(agent.model_copy(update={"owner": handle}))


async def rewrite(records: AppRecords, *, hub: DBManager | None, workspace: str | None) -> bool:
    """Rewrite stored old person names to `user:<handle>` once. Returns whether it did the
    rewrite (False when the mark was already there).

    Standalone: every old person name becomes `user:<handle>`. On a hub: the owner becomes
    `user:owner`, a member of the workspace becomes `user:<handle>`, and any other name stays
    as it is. An open task or action with such an unmapped name gets a system note saying so;
    such a chat goes to `user:owner`. Events and transcripts stay as they are."""
    if hub is not None:
        await _assign_agent_owners(records, hub)
    if await is_rewritten(records):
        return False
    resolved: dict[str, str | None] = {}

    async def resolve(old: str) -> str | None:
        handle = names.legacy_handle(old)
        if handle is None:
            return None
        if handle == "owner":
            return names.make("owner")
        if hub is None:
            return names.make(handle)
        if handle not in resolved:
            resolved[handle] = (
                names.make(handle)
                if await has_membership(hub, workspace or "default", handle)
                else None
            )
        return resolved[handle]

    async def rewrite_fields[R: Record](kind: type[R], fields: tuple[str, ...]) -> list[object]:
        changed: list[object] = []
        for found in await records.list(kind, RecordQuery()):
            updates: dict[str, str] = {}
            for field in fields:
                old = getattr(found, field)
                if isinstance(old, str) and old.startswith(names.LEGACY_PREFIX):
                    new = await resolve(old)
                    if new is not None and new != old:
                        updates[field] = new
            if updates:
                saved = await records.save(found.model_copy(update=updates))
                changed.append(saved)
        return changed

    await rewrite_fields(Task, ("assignee",))
    await rewrite_fields(HumanAction, ("assignee",))
    await rewrite_fields(Question, ("asked_by", "answered_by"))
    await rewrite_fields(Message, ("author",))
    await rewrite_fields(Note, ("author",))
    await rewrite_fields(StateChange, ("by",))
    await rewrite_fields(Link, ("added_by",))
    await rewrite_fields(Chat, ("owner",))
    await rewrite_fields(ChatToken, ("owner",))

    # (Chats whose old owner matched nobody go to udl's owner, not to nobody.)
    for found in await records.list(Chat, RecordQuery()):
        if found.owner.startswith(names.LEGACY_PREFIX) and await resolve(found.owner) is None:
            await records.save(found.model_copy(update={"owner": names.make("owner")}))
    for found in await records.list(ChatToken, RecordQuery()):
        if found.owner.startswith(names.LEGACY_PREFIX) and await resolve(found.owner) is None:
            await records.save(found.model_copy(update={"owner": names.make("owner")}))

    # (An open task or action whose old name matched nobody keeps it and says so once.)
    for task in await records.list(Task, RecordQuery()):
        if (
            task.assignee
            and task.assignee.startswith(names.LEGACY_PREFIX)
            and await resolve(task.assignee) is None
            and task.state not in _CLOSED_TASK_STATES
        ):
            await _say_once(
                records,
                OwnerKind.TASK,
                task.id,
                f"Assignee {task.assignee!r} is not a member of this workspace, so it belongs to "
                "nobody.",
            )
    for action in await records.list(HumanAction, RecordQuery()):
        if (
            action.assignee
            and action.assignee.startswith(names.LEGACY_PREFIX)
            and await resolve(action.assignee) is None
            and action.state is ActionState.OPEN
        ):
            await _say_once(
                records,
                OwnerKind.ACTION,
                action.id,
                f"Assignee {action.assignee!r} is not a member of this workspace, so it belongs "
                "to nobody.",
            )

    with contextlib.suppress(DuplicateKey):  # (another starter wrote the mark first)
        await records.save(Counter(project=MARK_PROJECT, prefix=MARK_PREFIX, last=1))
    return True


async def _say_once(records: AppRecords, owner_kind: OwnerKind, owner: UUID, text: str) -> None:
    """Leave a system note on `owner_kind`/`owner` unless the same one is already there (so an
    interrupted rewrite that runs again does not repeat it)."""
    from udl.plugins.apps.orch.records import NoteRecords

    notes = NoteRecords(records)
    for note in await notes.for_owner(owner_kind, owner):
        if note.note_kind.value == "system" and note.author == "udl" and note.text == text:
            return
    await notes.system(owner_kind, owner, text)
