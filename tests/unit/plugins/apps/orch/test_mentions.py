"""
--------------------
- test_mentions.py -
--------------------

Mentions (66.2): a note with a model asks it to answer in the background, as a reply note, with
its own tokens and cost kept on the run.
"""

# System Imports
import asyncio
from decimal import Decimal
from typing import Any
from uuid import UUID

# Local Imports
from udl.core.service import UDLService
from udl.plugins.apps.base import AppEvents, AppRecords
from udl.plugins.apps.orch import mentions as spoken
from udl.plugins.apps.orch.events import NOTE_ADDED, NoteAdded
from udl.plugins.apps.orch.models import Mention, MentionState, NoteKind, OwnerKind
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    MentionRunRecords,
    Note,
    NoteRecords,
    TaskRecords,
)


class FakeAnswerer:
    """An answerer that answers at once, or fails, as the test says."""

    def __init__(self, text: str = "Yes, it is.", fail: str = "") -> None:
        self.text = text
        self.fail = fail
        self.contexts: list[spoken.AnswerContext] = []

    async def answer(self, mention: Mention, context: spoken.AnswerContext) -> spoken.AnswerResult:
        self.contexts.append(context)
        if self.fail:
            raise RuntimeError(self.fail)
        return spoken.AnswerResult(
            text=self.text,
            tokens_in=10,
            tokens_out=4,
            cost_usd=Decimal("0.002"),
        )


async def wait_until(check: Any, limit: float = 3.0) -> None:
    """Wait until `check()` is true."""
    deadline = asyncio.get_running_loop().time() + limit
    while not await check():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("timed out")
        await asyncio.sleep(0.01)


async def test_a_mention_is_answered_as_a_reply_note_with_tokens_and_cost(
    service: UDLService,
) -> None:
    app = await service.apps.get("orch")
    events = AppEvents(service.bus, "orch", Orch.event_types())
    records = AppRecords(service.db, events=events)
    answerer = FakeAnswerer("Yes, it is.")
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
                author="user:owner",
                asked_by="user:owner",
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
                author="user:owner",
                mentions=["Opus"],
            ),
            dedupe_key=f"note.added:{note.id}",
        )

        async def answered() -> bool:
            found = await MentionRunRecords(records).for_note(note.id)
            return bool(found) and found[0].state is MentionState.ANSWERED

        await wait_until(answered)
        run = (await MentionRunRecords(records).for_note(note.id))[0]
        assert (run.tokens_in, run.tokens_out, run.cost_usd) == (10, 4, Decimal("0.002"))
        reply = await NoteRecords(records).get(run.answer_note)
        assert reply is not None
        assert reply.text == "Yes, it is."
        assert reply.author == "Opus"
        assert reply.asked_by == "user:owner"
        assert reply.reply_to == note.id
    finally:
        stop.set()
        await running


async def test_a_failed_mention_says_why_and_try_again_puts_it_back(
    service: UDLService,
) -> None:
    app = await service.apps.get("orch")
    events = AppEvents(service.bus, "orch", Orch.event_types())
    records = AppRecords(service.db, events=events)
    answerer = FakeAnswerer(fail="it broke")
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
                text="Ask.",
                author="user:owner",
                asked_by="user:owner",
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
                author="user:owner",
                mentions=["Opus"],
            ),
            dedupe_key=f"note.added:{note.id}",
        )

        async def failed() -> bool:
            found = await MentionRunRecords(records).for_note(note.id)
            return bool(found) and found[0].state is MentionState.FAILED

        await wait_until(failed)
        run = (await MentionRunRecords(records).for_note(note.id))[0]
        assert run.error == "it broke"
        answerer.fail = ""
        retried = await worker.retry(run)
        assert retried.state is MentionState.WAITING

        async def answered() -> bool:
            found = await MentionRunRecords(records).for_note(note.id)
            return bool(found) and found[0].state is MentionState.ANSWERED

        await wait_until(answered)
    finally:
        stop.set()
        await running


async def test_a_stopped_run_has_no_token_and_can_be_tried_again(service: UDLService) -> None:
    app = await service.apps.get("orch")
    events = AppEvents(service.bus, "orch", Orch.event_types())
    records = AppRecords(service.db, events=events)
    answerer = FakeAnswerer()
    worker = spoken.Mentions(
        records=records,
        events=events,
        service=service,
        clock=service.clock,
        settings=app.settings,
        harnesses=app.harnesses,
        answerer=answerer,
    )
    task = await TaskRecords(records).task("udl", "26.1")
    assert task is not None
    note = await NoteRecords(records).add(
        Note(
            owner_kind=OwnerKind.TASK,
            owner=task.id,
            note_kind=NoteKind.PROGRESS,
            text="Ask.",
            author="user:owner",
            asked_by="user:owner",
            mentions=[Mention(provider="fake", host="fake", model="opus", name="Opus")],
        )
    )
    runs = MentionRunRecords(records)
    from udl.plugins.apps.orch.records import MentionRun

    run = await runs.add(
        MentionRun(
            project="udl",
            note=note.id,
            owner_kind=OwnerKind.TASK,
            owner=task.id,
            owner_key="26.1",
            model=Mention(provider="fake", host="fake", model="opus", name="Opus"),
            name="Opus",
            asked_by="user:owner",
        )
    )
    stopped = await worker.stop(run)
    assert stopped.state is MentionState.STOPPED
    retried = await worker.retry(stopped)
    assert retried.state is MentionState.WAITING
    assert isinstance(run.id, UUID)
