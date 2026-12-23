"""
------------------------
- test_name_rewrite.py -
------------------------

Stored person names in orch are rewritten once when the service starts (32.8): standalone every
old `human:<handle>` becomes `user:<handle>`; on a hub only a workspace member's name does, the
rest stay (and open tasks/actions say so, once), and a chat whose old owner matched nobody goes
to udl's owner. The rewrite is idempotent and interrupted runs finish.
"""

# System Imports
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.clock import FakeClock
from support.engine import databases, registry, settings
from udl.config import DBConnectionConfig, SecretsSettings
from udl.db.manager import DBManager
from udl.db.records import RecordQuery, record_kinds
from udl.errors import DoesNotExist
from udl.people.principals import Principal, PrincipalKind
from udl.people.records import Membership, Role, User, UserStatus
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import name_rewrite
from udl.plugins.apps.orch.agents import SessionState
from udl.plugins.apps.orch.chat import chat_secret_ref
from udl.plugins.apps.orch.models import ActionWhen, NoteKind, OwnerKind
from udl.plugins.apps.orch.plugin import Orch, chat_for
from udl.plugins.apps.orch.records import (
    Chat,
    ChatRecords,
    ChatToken,
    ChatTokenRecords,
    Counter,
    HumanAction,
    Link,
    Message,
    Note,
    Project,
    ProjectRecords,
    Question,
    Review,
    StateChange,
    Task,
    TaskRecords,
    is_rewritten,
)
from udl.plugins.apps.orch.tokens import OrchTokens
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import DATABASES
from udl.plugins.secrets.memory import MemorySecretStore


def _orch_db(tmp_path: Path, *, clock: FakeClock | None = None) -> DBManager:
    plugins = registry()
    plugins.register(DATABASES, SQLitePlugin)
    connection = DBConnectionConfig(
        name="local",
        plugin="sqlite",
        url=f"sqlite:///{tmp_path / 'orch.db'}",
        primary=True,
    )
    return databases(settings(tmp_path, connections=[connection]), plugins, clock=clock)


async def _seed(
    records: AppRecords,
) -> tuple[Task, HumanAction, Question, Message, Note, StateChange, Link, Chat, ChatToken]:
    task = await records.save(
        Task(
            project="udl",
            feature="F-1",
            key="F-1.1",
            title="Do it",
            task_kind="human",
            assignee="human:alice",
        )
    )
    action = await records.save(
        HumanAction(
            project="udl",
            key="A-1",
            title="Do it",
            assignee="human:alice",
            when=ActionWhen.NOW,
        )
    )
    question = await records.save(
        Question(
            project="udl",
            key="Q-1",
            title="Which?",
            asked_by="human:alice",
            answered_by="human:alice",
        )
    )
    message = await records.save(
        Message(question=question.id, text="human:alice said", author="human:alice")
    )
    note = await records.save(
        Note(
            owner_kind=OwnerKind.TASK,
            owner=task.id,
            note_kind=NoteKind.PROGRESS,
            text="human:alice did it",
            author="human:alice",
        )
    )
    change = await records.save(
        StateChange(
            task=task.id,
            from_state="open",
            to_state="queued",
            at=datetime.now(UTC),
            by="human:alice",
        )
    )
    link = await records.save(
        Link(
            project="udl",
            owner_kind=OwnerKind.TASK,
            owner="F-1.1",
            link_kind="pull",
            url="https://github.com/example/repo/pull/1",
            added_by="human:alice",
        )
    )
    chat = await records.save(Chat(owner="human:alice", runner="claude-code"))
    token = await records.save(ChatToken(chat=chat.id, owner="human:alice", hash="h"))
    return task, action, question, message, note, change, link, chat, token


async def _close(db: DBManager) -> None:
    await db.close()


@pytest.mark.asyncio
async def test_standalone_rewrites_every_stored_name_and_is_idempotent(tmp_path: Path) -> None:
    db = _orch_db(tmp_path)
    await db.connect()
    try:
        records = AppRecords(db)
        (
            made_task,
            made_action,
            made_question,
            made_message,
            made_note,
            made_change,
            made_link,
            made_chat,
            made_token,
        ) = await _seed(records)
        assert await name_rewrite.rewrite(records, hub=None, workspace=None) is True
        task = await db.get_record(Task, made_task.id)
        assert task is not None
        assert task.assignee == "user:alice"
        action = await db.get_record(HumanAction, made_action.id)
        assert action is not None
        assert action.assignee == "user:alice"
        question = await db.get_record(Question, made_question.id)
        assert question is not None
        assert (question.asked_by, question.answered_by) == ("user:alice", "user:alice")
        message = await db.get_record(Message, made_message.id)
        assert message is not None
        assert message.author == "user:alice"
        note = await db.get_record(Note, made_note.id)
        assert note is not None
        assert note.author == "user:alice"
        assert note.text == "human:alice did it"
        change = await db.get_record(StateChange, made_change.id)
        assert change is not None
        assert change.by == "user:alice"
        link = await db.get_record(Link, made_link.id)
        assert link is not None
        assert link.added_by == "user:alice"
        chat = await db.get_record(Chat, made_chat.id)
        assert chat is not None
        assert chat.owner == "user:alice"
        token = await db.get_record(ChatToken, made_token.id)
        assert token is not None
        assert token.owner == "user:alice"

        assert await name_rewrite.rewrite(records, hub=None, workspace=None) is False
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_every_stored_person_name_field_is_rewritten(tmp_path: Path) -> None:
    """(A new person-name field in an orch record must be rewritten too: the test seeds every
    one with the old spelling and looks for `human:` in all stored orch data afterwards.)"""
    db = _orch_db(tmp_path)
    await db.connect()
    try:
        records = AppRecords(db)
        legacy = "human:alice"
        task = await records.save(
            Task(
                project="udl",
                feature="F-1",
                key="F-1.1",
                title="x",
                assignee=legacy,
                updated_by=legacy,
            )
        )
        await records.save(
            Note(
                owner_kind=OwnerKind.TASK,
                owner=task.id,
                note_kind=NoteKind.PROGRESS,
                text="x",
                author=legacy,
            )
        )
        await records.save(
            Link(
                project="udl",
                owner_kind=OwnerKind.TASK,
                owner="F-1.1",
                link_kind="pull",
                url="https://github.com/example/repo/pull/1",
                added_by=legacy,
            )
        )
        chat = await records.save(Chat(owner=legacy, runner="claude-code"))
        await records.save(ChatToken(chat=chat.id, owner=legacy, hash="h"))
        await records.save(
            HumanAction(project="udl", key="A-1", title="x", assignee=legacy, when=ActionWhen.NOW)
        )
        question = await records.save(
            Question(project="udl", key="Q-1", title="x", asked_by=legacy, answered_by=legacy)
        )
        await records.save(Message(question=question.id, text="x", author=legacy))
        await records.save(
            StateChange(
                task=task.id,
                from_state="open",
                to_state="queued",
                at=datetime.now(UTC),
                by=legacy,
            )
        )
        await records.save(
            Review(project="udl", task="F-1.1", head="abc", verdict="approve", by=legacy)
        )

        assert await name_rewrite.rewrite(records, hub=None, workspace=None) is True

        kinds = [kind for kind in record_kinds() if kind.kind.startswith("orch_")]
        assert kinds
        assert {kind.kind for kind in Orch.record_kinds()} <= {kind.kind for kind in kinds}
        for kind in kinds:
            for one in await db.list_records(kind, RecordQuery()):
                for field, value in one.model_dump(mode="json").items():
                    if isinstance(value, str) and "human:" in value:
                        raise AssertionError(f"{kind.__name__}.{field} still has {value!r}")
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_the_mark_is_not_a_counter_of_a_project_called_udl(tmp_path: Path) -> None:
    db = _orch_db(tmp_path)
    await db.connect()
    try:
        records = AppRecords(db)
        assert await name_rewrite.rewrite(records, hub=None, workspace=None) is True
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await records.save(Counter(project="udl", prefix="F-", last=1))

        assert await ProjectRecords(records).delete_project("udl") is True

        assert await is_rewritten(records) is True
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_a_membership_without_an_account_is_not_an_active_member(tmp_path: Path) -> None:
    db = _orch_db(tmp_path)
    hub = databases(settings(tmp_path / "hub"), registry())
    await db.connect()
    await hub.connect()
    try:
        await hub.upsert_record(Membership(user="ghost", workspace="acme", role=Role.MEMBER))
        assert await name_rewrite.is_active_member(hub, "acme", "ghost") is False

        user = await hub.upsert_record(
            User(handle="ghost", email="ghost@example.com", status=UserStatus.DISABLED)
        )
        assert await name_rewrite.is_active_member(hub, "acme", "ghost") is False

        await hub.upsert_record(user.model_copy(update={"status": UserStatus.ACTIVE}))
        assert await name_rewrite.is_active_member(hub, "acme", "ghost") is True
    finally:
        await _close(db)
        await _close(hub)


@pytest.mark.asyncio
async def test_a_chat_that_was_over_before_the_rewrite_is_not_revived(tmp_path: Path) -> None:
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    db = _orch_db(tmp_path, clock=clock)
    await db.connect()
    try:
        records = AppRecords(db)
        chat = await records.save(Chat(owner="human:alice", runner="claude-code"))
        token = await records.save(ChatToken(chat=chat.id, owner="human:alice", hash="h"))
        ended = await records.save(
            Chat(owner="human:alice", runner="claude-code", state=SessionState.ENDED)
        )
        ended_token = await records.save(ChatToken(chat=ended.id, owner="human:alice", hash="h2"))
        secrets = MemorySecretStore(SecretsSettings(store="memory"))
        for one in (chat, ended):
            await secrets.set(chat_secret_ref(one.id), SecretStr("token"))
        await clock.advance(timedelta(hours=25))
        fresh = await records.save(Chat(owner="human:alice", runner="claude-code"))
        fresh_token = await records.save(ChatToken(chat=fresh.id, owner="human:alice", hash="h3"))
        await secrets.set(chat_secret_ref(fresh.id), SecretStr("token"))

        assert (
            await name_rewrite.rewrite(
                records, hub=None, workspace=None, now=clock.now(), secrets=secrets
            )
            is True
        )

        for old, old_token in ((chat, token), (ended, ended_token)):
            found = await db.get_record(Chat, old.id)
            assert found is not None
            assert found.state is SessionState.ENDED
            assert found.owner == "user:alice"
            assert await db.get_record(ChatToken, old_token.id) is None
            assert await secrets.get(chat_secret_ref(old.id)) is None
        found = await db.get_record(Chat, fresh.id)
        assert found is not None
        assert found.state is SessionState.STARTING
        assert await db.get_record(ChatToken, fresh_token.id) is not None
        assert await secrets.get(chat_secret_ref(fresh.id)) is not None
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_a_chat_of_a_person_who_is_not_a_member_is_ended_before_it_goes_to_owner(
    tmp_path: Path,
) -> None:
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    db = _orch_db(tmp_path, clock=clock)
    hub = databases(settings(tmp_path / "hub"), registry())
    await db.connect()
    await hub.connect()
    try:
        await hub.upsert_record(
            User(handle="alice", email="alice@example.com", status=UserStatus.ACTIVE)
        )
        await hub.upsert_record(Membership(user="alice", workspace="acme", role=Role.MEMBER))
        records = AppRecords(db)
        chat = await records.save(Chat(owner="human:gone", runner="claude-code"))
        token = await ChatTokenRecords(records).issue(chat, "udl_chat_gone")
        secrets = MemorySecretStore(SecretsSettings(store="memory"))
        await secrets.set(chat_secret_ref(chat.id), SecretStr("token"))
        await clock.advance(timedelta(minutes=1))

        assert (
            await name_rewrite.rewrite(
                records,
                hub=hub,
                workspace="acme",
                now=clock.now(),
                secrets=secrets,
            )
            is True
        )

        found = await db.get_record(Chat, chat.id)
        assert found is not None
        assert found.state is SessionState.ENDED
        assert found.owner == "user:owner"
        assert await db.get_record(ChatToken, token.id) is None
        assert await secrets.get(chat_secret_ref(chat.id)) is None
        assert await OrchTokens(records, clock=clock).principal_for("udl_chat_gone") is None
    finally:
        await _close(db)
        await _close(hub)


@pytest.mark.asyncio
async def test_a_change_made_while_rewriting_is_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    db = _orch_db(tmp_path, clock=clock)
    await db.connect()
    try:
        records = AppRecords(db)
        task = await records.save(
            Task(
                project="udl",
                feature="F-1",
                key="F-1.1",
                title="Before",
                assignee="human:alice",
            )
        )
        original = records.swap
        calls = 0

        async def swap_with_a_change(old: Task, new: Task) -> bool:
            nonlocal calls
            calls += 1
            if calls == 1:
                await clock.advance(timedelta(seconds=1))
                current = await records.get(Task, old.id)
                assert current is not None
                await records.save(current.model_copy(update={"title": "Changed"}))
            return await original(old, new)

        monkeypatch.setattr(records, "swap", swap_with_a_change)
        assert await name_rewrite.rewrite(records, hub=None, workspace=None) is True

        found = await db.get_record(Task, task.id)
        assert found is not None
        assert (found.title, found.assignee) == ("Changed", "user:alice")
        assert calls == 2
    finally:
        await _close(db)


@pytest.mark.asyncio
async def test_an_interrupted_rewrite_finishes_on_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _orch_db(tmp_path)
    hub = databases(settings(tmp_path / "hub"), registry())
    await db.connect()
    await hub.connect()
    try:
        await hub.upsert_record(
            User(handle="alice", email="alice@example.com", status=UserStatus.ACTIVE)
        )
        await hub.upsert_record(Membership(user="alice", workspace="acme", role=Role.MEMBER))
        records = AppRecords(db)
        (
            made_task,
            made_action,
            made_question,
            made_message,
            made_note,
            made_change,
            made_link,
            made_chat,
            made_token,
        ) = await _seed(records)
        bob_task = await records.save(
            Task(
                project="udl",
                feature="F-1",
                key="F-1.2",
                title="Bob's",
                task_kind="human",
                assignee="human:bob",
                state="queued",
            )
        )
        bob_action = await records.save(
            HumanAction(
                project="udl", key="A-2", title="Bob's", assignee="human:bob", when=ActionWhen.NOW
            )
        )
        original = records.swap
        calls = 0

        async def fail_after_three(old: Task, new: Task) -> bool:
            nonlocal calls
            if calls == 3:
                raise RuntimeError("interrupted")
            calls += 1
            return await original(old, new)

        monkeypatch.setattr(records, "swap", fail_after_three)
        with pytest.raises(RuntimeError, match="interrupted"):
            await name_rewrite.rewrite(records, hub=hub, workspace="acme")
        assert calls == 3
        assert await is_rewritten(records) is False

        monkeypatch.setattr(records, "swap", original)
        assert await name_rewrite.rewrite(records, hub=hub, workspace="acme") is True

        # Every kind of record is rewritten, whichever run did it.
        found = await db.get_record(Task, made_task.id)
        assert found is not None
        assert found.assignee == "user:alice"
        found = await db.get_record(HumanAction, made_action.id)
        assert found is not None
        assert found.assignee == "user:alice"
        found = await db.get_record(Question, made_question.id)
        assert found is not None
        assert (found.asked_by, found.answered_by) == ("user:alice", "user:alice")
        found = await db.get_record(Message, made_message.id)
        assert found is not None
        assert found.author == "user:alice"
        found = await db.get_record(Note, made_note.id)
        assert found is not None
        assert found.author == "user:alice"
        found = await db.get_record(StateChange, made_change.id)
        assert found is not None
        assert found.by == "user:alice"
        found = await db.get_record(Link, made_link.id)
        assert found is not None
        assert found.added_by == "user:alice"
        found = await db.get_record(Chat, made_chat.id)
        assert found is not None
        assert found.owner == "user:alice"
        found = await db.get_record(ChatToken, made_token.id)
        assert found is not None
        assert found.owner == "user:alice"
        # Unmatched names stay, and their notes are there once each.
        found = await db.get_record(Task, bob_task.id)
        assert found is not None
        assert found.assignee == "human:bob"
        found = await db.get_record(HumanAction, bob_action.id)
        assert found is not None
        assert found.assignee == "human:bob"
        for owner in (bob_task.id, bob_action.id):
            notes = [
                one
                for one in await db.list_records(Note, RecordQuery(where={"owner": owner}))
                if one.note_kind is NoteKind.SYSTEM and one.author == "udl"
            ]
            assert len(notes) == 1
        assert await name_rewrite.rewrite(records, hub=hub, workspace="acme") is False
        for owner in (bob_task.id, bob_action.id):
            notes = [
                one
                for one in await db.list_records(Note, RecordQuery(where={"owner": owner}))
                if one.note_kind is NoteKind.SYSTEM and one.author == "udl"
            ]
            assert len(notes) == 1
    finally:
        await _close(db)
        await _close(hub)


@pytest.mark.asyncio
async def test_a_hub_rewrites_only_members_and_leaves_unmatched_names(tmp_path: Path) -> None:
    db = _orch_db(tmp_path)
    hub = databases(settings(tmp_path / "hub"), registry())
    await db.connect()
    await hub.connect()
    try:
        await hub.upsert_record(
            User(handle="alice", email="alice@example.com", status=UserStatus.ACTIVE)
        )
        await hub.upsert_record(Membership(user="alice", workspace="acme", role=Role.MEMBER))
        records = AppRecords(db)
        alice_task = await records.save(
            Task(
                project="udl",
                feature="F-1",
                key="F-1.1",
                title="Alice's",
                task_kind="human",
                assignee="human:alice",
                state="queued",
            )
        )
        bob_task = await records.save(
            Task(
                project="udl",
                feature="F-1",
                key="F-1.2",
                title="Nobody's",
                task_kind="human",
                assignee="human:bob",
                state="queued",
            )
        )
        bob_action = await records.save(
            HumanAction(
                project="udl", key="A-1", title="x", assignee="human:bob", when=ActionWhen.NOW
            )
        )
        alice_chat = await records.save(Chat(owner="human:alice", runner="claude-code"))
        bob_chat = await records.save(Chat(owner="human:bob", runner="claude-code"))
        bob_token = await records.save(ChatToken(chat=bob_chat.id, owner="human:bob", hash="h"))

        assert await name_rewrite.rewrite(records, hub=hub, workspace="acme") is True

        found = await db.get_record(Task, alice_task.id)
        assert found is not None
        assert found.assignee == "user:alice"
        found = await db.get_record(Task, bob_task.id)
        assert found is not None
        assert found.assignee == "human:bob"
        notes = await records.list(Note)
        expected = (
            "Still assigned to 'human:bob', who isn't a member of this workspace. "
            "Assign it to somebody."
        )
        assert [note.text for note in notes if note.owner == bob_task.id] == [expected]
        assert [note.text for note in notes if note.owner == bob_action.id] == [expected]
        assert len([n for n in notes if n.owner == bob_task.id]) == 1
        found_action = await db.get_record(HumanAction, bob_action.id)
        assert found_action is not None
        assert found_action.assignee == "human:bob"
        assert len([n for n in notes if n.owner == bob_action.id]) == 1
        found_chat = await db.get_record(Chat, alice_chat.id)
        assert found_chat is not None
        assert found_chat.owner == "user:alice"
        found_chat = await db.get_record(Chat, bob_chat.id)
        assert found_chat is not None
        assert found_chat.owner == "user:owner"
        assert found_chat.state is SessionState.ENDED
        assert await db.get_record(ChatToken, bob_token.id) is None

        # (bob takes the handle afterwards: neither the old task nor the old chat becomes his.)
        await hub.upsert_record(
            User(handle="bob", email="bob@example.com", status=UserStatus.ACTIVE)
        )
        await hub.upsert_record(Membership(user="bob", workspace="acme", role=Role.MEMBER))
        assert await TaskRecords(records).tasks("udl", assignee="user:bob") == []
        assert await ChatRecords(records).of("user:bob") == []
        with pytest.raises(DoesNotExist):
            await chat_for(
                records,
                bob_chat.id,
                Principal(kind=PrincipalKind.USER, name="bob"),
            )
    finally:
        await _close(db)
        await _close(hub)
