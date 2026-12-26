"""
----------------------------
- test_mentions_access.py -
----------------------------

A mention's run keeps only who asked, and looks that person up fresh at every check: access
taken away, hub admin taken away or the person disabled ends the run as failed with a
sentence, and no answer is written.
"""

# System Imports
import asyncio
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import Membership, ProjectRole, Role, User, UserStatus
from udl.plugins.apps.base import AppEvents, AppRecords
from udl.plugins.apps.orch import mentions as spoken
from udl.plugins.apps.orch.events import NOTE_ADDED, NoteAdded
from udl.plugins.apps.orch.models import (
    AnswersSeen,
    Mention,
    MentionableList,
    MentionRunInfo,
    MentionState,
    MergePolicy,
    NoteInfo,
    NoteKind,
    OwnerKind,
)
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Feature,
    FeatureRecords,
    MentionRun,
    MentionRunRecords,
    Note,
    NoteRecords,
    Project,
    ProjectMember,
    ProjectRecords,
    Repo,
    RepoRecords,
    TaskRecords,
)
from udl.plugins.apps.orch.records import Task as TaskRecord


class BlockingAnswerer:
    """An answerer that starts, waits for the test, then gives its answer."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def answer(self, mention: Mention, context: spoken.AnswerContext) -> spoken.AnswerResult:
        self.started.set()
        await self.release.wait()
        return spoken.AnswerResult(text="Yes.", tokens_in=1, tokens_out=1, cost_usd=Decimal("0"))

    async def stop(self) -> None:
        self.release.set()


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )


@pytest.fixture
async def hub_service(tmp_path: Path) -> AsyncIterator[tuple[UDLService, DBManager]]:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(settings(tmp_path), registry=registry, workspace="acme", hub_db=hub) as service,
    ):
        await hub.upsert_record(
            User(handle="alice", display_name="Alice", status=UserStatus.ACTIVE)
        )
        await hub.upsert_record(Membership(user="alice", workspace="acme", role=Role.GUEST))
        records = AppRecords(service.db)
        await ProjectRecords(records).save_project(
            Project(
                name="udl",
                title="udl",
                description="What udl is.",
                merge=MergePolicy.HUMAN,
                review_bot="claude[bot]",
                rules="Never push to main.",
            )
        )
        await RepoRecords(records).save_repo(
            Repo(
                project="udl",
                name="udl",
                github="yelrom0/udl",
                account="github:yelrom0",
                checkouts={"local": "~/Documents/code/udl"},
            )
        )
        await FeatureRecords(records).save_feature(
            Feature(project="udl", key="26", title="Work tracking", spec="Phase 26.", order=26)
        )
        for key, title, spec in (
            ("26.1", "Projects and repos", "The plan's 26.1 card."),
            ("26.2", "Features and tasks", "The plan's 26.2 card."),
        ):
            await TaskRecords(records).save_task(
                TaskRecord(project="udl", feature="26", key=key, title=title, spec=spec)
            )
        await records.save(ProjectMember(project="udl", user="alice", role=ProjectRole.CONTRIBUTOR))
        yield service, hub


async def wait_until(check: Any, limit: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + limit
    while not await check():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("timed out")
        await asyncio.sleep(0.01)


async def _run_until_failed(service: UDLService, change: Any) -> tuple[Any, list[Note]]:
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    events = AppEvents(service.bus, "orch", Orch.event_types())
    records = AppRecords(service.db, events=events)
    answerer = BlockingAnswerer()
    worker = spoken.Mentions(
        records=records,
        events=events,
        service=service,
        clock=service.clock,
        settings=app.settings,
        harnesses=app.harnesses,
        answerer=answerer,
    )
    stop = asyncio.Event()
    running = asyncio.create_task(worker.run(stop))
    try:
        await worker.listening.wait()
        task = await TaskRecords(records).task("udl", "26.1")
        assert task is not None
        note = await NoteRecords(records).add(
            Note(
                owner_kind=OwnerKind.TASK,
                owner=task.id,
                note_kind=NoteKind.PROGRESS,
                text="Is this still needed?",
                author="user:alice",
                asked_by="user:alice",
                mentions=[Mention(provider="fake", host="fake", model="opus", name="Opus")],
            )
        )
        await events.emit(
            NOTE_ADDED.name,
            NoteAdded(
                project="udl",
                owner_kind="task",
                owner="26.1",
                note=str(note.id),
                author="user:alice",
                mentions=["Opus"],
            ),
            dedupe_key=f"note.added:{note.id}",
        )
        await asyncio.wait_for(answerer.started.wait(), 3)
        await change()
        answerer.release.set()

        async def failed() -> bool:
            found = await MentionRunRecords(records).for_note(note.id)
            return bool(found) and found[0].state is MentionState.FAILED

        await wait_until(failed)
        run = (await MentionRunRecords(records).for_note(note.id))[0]
        notes = await NoteRecords(records).for_owner(OwnerKind.TASK, task.id)
        return run, notes
    finally:
        stop.set()
        await running


async def test_access_taken_away_in_the_middle_ends_the_run_without_an_answer(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _ = hub_service
    records = AppRecords(service.db)
    member = (
        await records.list(
            ProjectMember, __import__("udl.db.records", fromlist=["RecordQuery"]).RecordQuery()
        )
    )[0]

    async def change() -> None:
        await records.delete(ProjectMember, member.id)

    run, notes = await _run_until_failed(service, change)
    assert run.state is MentionState.FAILED
    assert run.error is not None
    assert "no longer" in run.error
    assert run.answer_note is None
    assert [one for one in notes if one.reply_to is not None] == []


async def test_hub_admin_taken_away_between_asking_and_answering_fails_the_run(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    records = AppRecords(service.db)
    alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
    await hub.update_record(alice.model_copy(update={"hub_admin": True}))
    for membership in await hub.list_records(Membership, RecordQuery()):
        await hub.delete_record(Membership, membership.id)
    for member in await records.list(ProjectMember):
        await records.delete(ProjectMember, member.id)

    async def change() -> None:
        alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        await hub.update_record(alice.model_copy(update={"hub_admin": False}))

    run, notes = await _run_until_failed(service, change)
    assert run.state is MentionState.FAILED
    assert run.error is not None
    assert "no longer" in run.error
    assert run.answer_note is None
    assert [one for one in notes if one.reply_to is not None] == []


async def test_a_disabled_person_s_mention_fails_without_an_answer(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service

    async def change() -> None:
        alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        await hub.update_record(alice.model_copy(update={"status": UserStatus.DISABLED}))

    run, notes = await _run_until_failed(service, change)
    assert run.state is MentionState.FAILED
    assert run.error is not None
    assert "no longer" in run.error
    assert run.answer_note is None
    assert [one for one in notes if one.reply_to is not None] == []


async def test_reads_leave_seen_at_alone_and_the_mark_operation_sets_only_own_answers(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _ = hub_service
    records = AppRecords(service.db)
    member = (await records.list(ProjectMember))[0]
    await records.save(member.model_copy(update={"role": ProjectRole.VIEWER}))
    task = await TaskRecords(records).task("udl", "26.1")
    assert task is not None
    note = await NoteRecords(records).add(
        Note(
            owner_kind=OwnerKind.TASK,
            owner=task.id,
            note_kind=NoteKind.PROGRESS,
            text="Ask.",
            author="user:alice",
            asked_by="user:alice",
            mentions=[Mention(provider="fake", host="fake", model="opus", name="Opus")],
        )
    )

    async def add_run(asked_by: str) -> MentionRun:
        return await records.save(
            MentionRun(
                project="udl",
                note=note.id,
                owner_kind=OwnerKind.TASK,
                owner=task.id,
                owner_key="26.1",
                model=Mention(provider="fake", host="fake", model="opus", name="Opus"),
                name="Opus",
                state=MentionState.ANSWERED,
                asked_by=asked_by,
            )
        )

    async def mark() -> AnswersSeen:
        return AnswersSeen.model_validate(
            (
                await service.call(
                    "orch_mark_answers_seen",
                    {"project": "udl", "owner_kind": "task", "owner": "26.1"},
                )
            ).model_dump()
        )

    alice_run = await add_run("user:alice")
    owner_run = await add_run("user:owner")
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        await service.call("orch_get_task", {"project": "udl", "key": "26.1"})
        before = await MentionRunRecords(records).get(alice_run.id)
        assert before is not None
        assert before.seen_at is None
        assert (await mark()).marked == 1
        after = await MentionRunRecords(records).get(alice_run.id)
        assert after is not None
        assert after.seen_at is not None
        still = await MentionRunRecords(records).get(owner_run.id)
        assert still is not None
        assert still.seen_at is None
        assert (await mark()).marked == 0
    finally:
        current_principal.reset(token)

    token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
    try:
        assert (await mark()).marked == 1
    finally:
        current_principal.reset(token)
    after_owner = await MentionRunRecords(records).get(owner_run.id)
    assert after_owner is not None
    assert after_owner.seen_at is not None

    await add_run("user:owner")
    token = current_principal.set(None)
    try:
        assert (await mark()).marked == 1
    finally:
        current_principal.reset(token)

    for principal in (
        Principal(
            kind=PrincipalKind.USER,
            name="alice",
            scopes=frozenset({"read", "write"}),
        ),
        Principal(kind=PrincipalKind.AGENT, name="claude", role="reviewer"),
    ):
        token = current_principal.set(principal)
        try:
            with pytest.raises(NotAllowed, match="browser"):
                await mark()
        finally:
            current_principal.reset(token)


async def test_harness_models_are_offered_accepted_and_retried_only_with_workspace_rights(
    hub_service: tuple[UDLService, DBManager], monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from udl.plugins.runners.base import RunnerHealth, RunnerModel
    from udl.plugins.runners.manage import RunnerStatus, RunnerStatusList

    service, hub = hub_service
    records = AppRecords(service.db)
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    op = service.operations.get("orch_list_runners")

    async def offered(_service: UDLService, _request: Any) -> RunnerStatusList:
        return RunnerStatusList(
            items=[
                RunnerStatus(
                    host="local",
                    runner="claude-code",
                    health=RunnerHealth(installed=True, signed_in=True),
                    models=[RunnerModel(id="claude-sonnet", name="sonnet")],
                )
            ]
        )

    monkeypatch.setitem(service.operations._ops, "orch_list_runners", replace(op, method=offered))  # pyright: ignore[reportPrivateUsage]
    task = await TaskRecords(records).task("udl", "26.1")
    assert task is not None
    note = await NoteRecords(records).add(
        Note(
            owner_kind=OwnerKind.TASK,
            owner=task.id,
            note_kind=NoteKind.PROGRESS,
            text="Ask @sonnet.",
            author="user:alice",
            asked_by="user:alice",
        )
    )
    failed = await records.save(
        MentionRun(
            project="udl",
            note=note.id,
            owner_kind=OwnerKind.TASK,
            owner=task.id,
            owner_key="26.1",
            model=Mention(runner="claude-code", host="local", model="claude-sonnet", name="sonnet"),
            name="sonnet",
            state=MentionState.FAILED,
            asked_by="user:alice",
        )
    )

    async def check(role: Role, may: bool) -> None:
        membership = (await hub.list_records(Membership, RecordQuery(where={"user": "alice"})))[0]
        await hub.update_record(membership.model_copy(update={"role": role}))
        token = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
        try:
            listed = MentionableList.model_validate(await service.call("orch_list_mentionable", {}))
            assert ("sonnet" in [one.name for one in listed.models]) is may
            if may:
                made = await service.call(
                    "orch_add_note",
                    {
                        "owner_kind": "task",
                        "owner": "26.1",
                        "text": "Ask @sonnet.",
                        "mentions": ["sonnet"],
                    },
                )
                assert isinstance(made, NoteInfo)
                assert made.mentions
                retried = await service.call("orch_retry_mention", {"run": str(failed.id)})
                assert isinstance(retried, MentionRunInfo)
                assert retried.state == MentionState.WAITING
                await records.save(failed.model_copy(update={"state": MentionState.FAILED}))
            else:
                with pytest.raises(NotAllowed):
                    await service.call(
                        "orch_add_note",
                        {
                            "owner_kind": "task",
                            "owner": "26.1",
                            "text": "Ask @sonnet.",
                            "mentions": ["sonnet"],
                        },
                    )
                with pytest.raises(NotAllowed):
                    await service.call("orch_retry_mention", {"run": str(failed.id)})
        finally:
            current_principal.reset(token)

    await check(Role.MEMBER, True)
    await check(Role.GUEST, False)
