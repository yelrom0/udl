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
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

# Package Imports
from udl.db.manager import DBManager
from udl.db.records import Record, RecordQuery
from udl.errors import DuplicateKey, PluginError, UDLError
from udl.people.access_changes import notify_access_changed
from udl.people.records import Membership, User, UserStatus
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import names
from udl.plugins.apps.orch.agents import SessionState
from udl.plugins.apps.orch.chat import chat_secret_ref
from udl.plugins.apps.orch.models import (
    CANCELLED,
    DONE,
    MERGED,
    MOVED,
    ActionState,
    NoteKind,
    OwnerKind,
)
from udl.plugins.apps.orch.records import (
    Agent,
    Chat,
    ChatToken,
    HumanAction,
    Link,
    Message,
    NameRewrite,
    Note,
    NoteRecords,
    Question,
    Review,
    StateChange,
    Task,
    is_rewritten,
)
from udl.plugins.secrets.base import SecretStore

log = logging.getLogger(__name__)

_CLOSED_TASK_STATES: Final = frozenset({DONE, CANCELLED, MERGED, MOVED})
"""Task states that are no longer open (a note is only left on an open task)."""

CHAT_IDLE: Final = timedelta(hours=24)
"""How long a chat's token keeps working with its chat untouched, by default (27.11)."""


async def _end_chat(
    records: AppRecords,
    chat: Chat,
    *,
    reason: str,
    secrets: SecretStore | None = None,
) -> None:
    """End `chat` (if it is not already ended), deleting its tokens and its secret."""
    if chat.state is not SessionState.ENDED:
        await records.save(
            chat.model_copy(update={"state": SessionState.ENDED, "last_error": reason})
        )
    for token in await records.list(ChatToken, RecordQuery(where={"chat": chat.id})):
        await records.delete(ChatToken, token.id)
        notify_access_changed(credential=str(token.id))
    if secrets is not None:
        with contextlib.suppress(UDLError, PluginError):
            await secrets.delete(chat_secret_ref(chat.id))


async def _end_stale_chats(
    records: AppRecords,
    *,
    now: datetime,
    idle: timedelta,
    secrets: SecretStore | None = None,
) -> None:
    """End chats whose token's life has already run out, before the rewrite saves them: saving
    stamps `updated_at`, which is what a chat's token's life is counted from, so a chat that
    was over would otherwise come alive again (32.8).

    Every chat past its time, ended or not, loses its tokens and its secret: a chat that is
    already ended but still has a token would otherwise be saved by the rewrite and its token
    would work for another day."""
    for chat in await records.list(Chat, RecordQuery()):
        if now - chat.updated_at <= idle:
            continue
        await _end_chat(
            records,
            chat,
            reason=f"Untouched for {idle.total_seconds() / 3600:g} hours, so udl ended it.",
            secrets=secrets,
        )


async def has_membership(hub: DBManager, workspace: str, handle: str) -> bool:
    """Whether `handle` is a member of `workspace` on the hub (whatever their account status)."""
    found = await hub.list_records(
        Membership, RecordQuery(where={"user": handle, "workspace": workspace}, limit=1)
    )
    return bool(found)


async def member_of(hub: DBManager, workspace: str, handle: str) -> tuple[User | None, str | None]:
    """The hub user `handle` and their role in `workspace` (None if they are not a member), or
    (None, None) when there is no such user."""
    users = await hub.list_records(User, RecordQuery(where={"handle": handle}, limit=1))
    if not users:
        return None, None
    user = users[0]
    memberships = await hub.list_records(
        Membership, RecordQuery(where={"user": handle, "workspace": workspace}, limit=1)
    )
    role = str(memberships[0].role) if memberships else None
    return user, role


def may_act(user: User, role: str | None) -> bool:
    """Whether an active hub user with `role` in the workspace may act there (a hub admin may
    act without a membership)."""
    return user.status is UserStatus.ACTIVE and (role is not None or user.hub_admin)


async def active_member(
    hub: DBManager, workspace: str, handle: str
) -> tuple[User, str | None] | None:
    """The active hub user `handle` and their role in `workspace`, or None when they cannot act
    there."""
    user, role = await member_of(hub, workspace, handle)
    if user is None or not may_act(user, role):
        return None
    return user, role


async def is_active_member(hub: DBManager, workspace: str, handle: str) -> bool:
    """Whether `handle` may act in `workspace` on the hub (an active member or hub admin)."""
    return await active_member(hub, workspace, handle) is not None


async def first_admin_handle(hub: DBManager) -> str | None:
    """The handle of the hub's first active hub admin, for the agents that have no owner yet
    (32.8). None when there is no active hub admin: such agents stay with the server's owner."""
    users = await hub.list_records(User, RecordQuery())
    admins = [one for one in users if one.hub_admin and one.status is UserStatus.ACTIVE]
    if not admins:
        return None
    return sorted(admins, key=lambda one: (one.created_at, one.handle))[0].handle


async def _assign_agent_owners(records: AppRecords, hub: DBManager) -> None:
    """Give every agent without an owner the hub's first admin (32.8)."""
    handle = await first_admin_handle(hub)
    if handle is None:
        return
    for agent in await records.list(Agent, RecordQuery()):
        while not agent.owner:
            if await records.swap(agent, agent.model_copy(update={"owner": handle})):
                break
            again = await records.get(Agent, agent.id)
            if again is None:
                break
            agent = again


async def rewrite(
    records: AppRecords,
    *,
    hub: DBManager | None,
    workspace: str | None,
    idle: timedelta = CHAT_IDLE,
    now: datetime | None = None,
    secrets: SecretStore | None = None,
) -> bool:
    """Rewrite stored old person names to `user:<handle>` once. Returns whether it did the
    rewrite (False when the mark was already there).

    Standalone: every old person name becomes `user:<handle>`. On a hub: the owner becomes
    `user:owner`, a member of the workspace becomes `user:<handle>`, and any other name stays
    as it is. An open task or action with such an unmapped name gets a system note saying so;
    such a chat goes to `user:owner`. Events and transcripts stay as they are. A chat whose
    token's life (`idle`, 24 hours by default) ran out before `now` is ended first, not
    revived."""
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

    await _end_stale_chats(records, now=now or datetime.now(UTC), idle=idle, secrets=secrets)
    # (A chat whose person is not a member ends before it is saved to `user:owner`, so its token
    # cannot outlive the rewrite.)
    for chat in await records.list(Chat, RecordQuery()):
        if chat.owner.startswith(names.LEGACY_PREFIX) and await resolve(chat.owner) is None:
            await _end_chat(
                records,
                chat,
                reason="Its owner is not a member of this workspace, so udl ended it.",
                secrets=secrets,
            )

    async def rewrite_fields[R: Record](
        kind: type[R], fields: tuple[str, ...], *, fallback: str | None = None
    ) -> list[object]:
        changed: list[object] = []
        for found in await records.list(kind, RecordQuery()):
            current = found
            while True:
                updates: dict[str, str] = {}
                for field in fields:
                    old = getattr(current, field)
                    if isinstance(old, str) and old.startswith(names.LEGACY_PREFIX):
                        new = await resolve(old)
                        if new is None:
                            new = fallback
                        if new is not None and new != old:
                            updates[field] = new
                if not updates:
                    break
                wanted = current.model_copy(update=updates)
                if await records.swap(current, wanted):
                    changed.append(wanted)
                    break
                # (The record changed while the rewrite was reading it: read it again and
                # apply the update to what is there now, so the other change is not lost.)
                again = await records.get(kind, current.id)
                if again is None:
                    break
                current = again
        return changed

    await rewrite_fields(Task, ("assignee", "updated_by"))
    await rewrite_fields(HumanAction, ("assignee",))
    await rewrite_fields(Question, ("asked_by", "answered_by"))
    await rewrite_fields(Message, ("author",))
    await rewrite_fields(Note, ("author",))
    await rewrite_fields(StateChange, ("by",))
    await rewrite_fields(Review, ("by",))
    await rewrite_fields(Link, ("added_by",))
    # (Chats whose old owner matched nobody go to udl's owner, not to nobody.)
    await rewrite_fields(Chat, ("owner",), fallback=names.make("owner"))
    await rewrite_fields(ChatToken, ("owner",), fallback=names.make("owner"))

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
                f"Still assigned to {task.assignee!r}, who isn't a member of this workspace. "
                "Assign it to somebody.",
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
                f"Still assigned to {action.assignee!r}, who isn't a member of this workspace. "
                "Assign it to somebody.",
            )

    with contextlib.suppress(DuplicateKey):  # (another starter wrote the mark first)
        await records.save(NameRewrite())
    return True


async def _say_once(records: AppRecords, owner_kind: OwnerKind, owner: UUID, text: str) -> None:
    """Leave a system note on `owner_kind`/`owner` unless the same one is already there (so an
    interrupted rewrite that runs again does not repeat it)."""
    notes = NoteRecords(records)
    for note in await notes.for_owner(owner_kind, owner):
        if note.note_kind is NoteKind.SYSTEM and note.author == "udl" and note.text == text:
            return
    await notes.system(owner_kind, owner, text)
