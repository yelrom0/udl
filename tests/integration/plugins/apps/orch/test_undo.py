"""
----------------
- test_undo.py -
----------------

Taking back an answer or a finished to-do (45.45). Nothing that was said goes away: the question or
the to-do is open again, and a correction stands behind what was written, in the thread and on every
task and feature that heard it.

These run through `service.call()`, as every interface calls the operations.
"""

# System Imports
import asyncio
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import AbstractContextManager
from contextvars import Token
from pathlib import Path

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.engine import registry, settings
from udl.automations.events import EventRecord
from udl.config import APISettings
from udl.core.service import UDLService
from udl.db.records import Record, RecordQuery
from udl.errors import DatabaseError, DoesNotExist, NotAllowed
from udl.people.principals import Principal as Caller
from udl.people.principals import PrincipalKind, current_principal
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import actions as acted
from udl.plugins.apps.orch import questions as asked
from udl.plugins.apps.orch.agents import AgentRole, ManagerPowers
from udl.plugins.apps.orch.models import (
    BLOCKED,
    DONE,
    IN_PROGRESS,
    MERGED,
    OPEN,
    QUEUED,
    Action,
    ActionState,
    ActionWhen,
    AQuestion,
    NoteKind,
    OwnerKind,
    Principal,
    Question,
    QuestionState,
)
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.queue import queue_of
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Feature,
    FeatureRecords,
    Note,
    NoteRecords,
    Project,
    ProjectRecords,
    QuestionRecords,
    Task,
    TaskRecords,
)
from udl.plugins.registry import APPS

AGENT: str = "deepseek-b"
"""The agent that asks."""
MANAGER: str = "ernie-c"
"""Its manager, which may answer."""
PERSON: str = "user:owner"
"""The person the tests answer as."""


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[UDLService]:
    """A service with a project, an agent with two queued tasks, and its manager."""
    plugins = registry()
    plugins.register(APPS, Orch)
    async with UDLService(
        settings(tmp_path, api=APISettings(api_key=SecretStr("test-key"))), registry=plugins
    ) as running:
        records = AppRecords(running.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        features = FeatureRecords(records)
        await features.save_feature(Feature(project="udl", key="F-1", title="Undo"))
        agents = AgentRecords(records)
        await agents.save_agent(
            Agent(
                name=MANAGER,
                title=MANAGER,
                runner="fake",
                host="local",
                role=AgentRole.MANAGER,
                manages=ManagerPowers(answer=True),
            )
        )
        await agents.save_agent(
            Agent(name=AGENT, title=AGENT, runner="fake", host="local", manager=MANAGER)
        )
        tasks = TaskRecords(records)
        for key in ("F-1.1", "F-1.2"):
            task = Task(project="udl", feature="F-1", key=key, title=key, assignee=AGENT)
            await tasks.save_task(task)
            await tasks.move(task, QUEUED, by=Principal(kind="system", role="assign"))
        yield running


@pytest.fixture(autouse=True)
def as_person() -> Iterator[None]:
    """The caller is a person, unless a test says otherwise."""
    with current_principal.set(Caller(kind=PrincipalKind.OWNER, name="owner")):
        yield


def as_agent(
    name: str, role: AgentRole = AgentRole.MANAGER
) -> AbstractContextManager[Token[Caller | None]]:
    """The caller is the agent called `name` for a while."""
    return current_principal.set(Caller(kind=PrincipalKind.AGENT, name=name, role=role))


async def ask(service: UDLService, *, blocking: bool = False, features: Sequence[str] = ()) -> str:
    """A question to the people about the first task; its key."""
    found = await service.call(
        "orch_ask",
        {
            "project": "udl",
            "task": "F-1.1",
            "title": "Which repo?",
            "options": ["api", "web"],
            "blocking": blocking,
            "features": list(features),
        },
    )
    assert isinstance(found, Question)
    return found.key


async def answer(service: UDLService, key: str, said: str) -> None:
    """Answer question `key`."""
    await service.call("orch_answer", {"project": "udl", "key": key, "answer": said})


async def undo_answer(service: UDLService, key: str, **more: str) -> Question:
    """Take the answer of question `key` back."""
    found = await service.call("orch_undo_answer", {"project": "udl", "key": key, **more})
    assert isinstance(found, Question)
    return found


async def undo_action(service: UDLService, key: str, **more: str) -> Action:
    """Open the finished to-do `key` again."""
    found = await service.call("orch_undo_action", {"project": "udl", "key": key, **more})
    assert isinstance(found, Action)
    return found


async def thread(service: UDLService, key: str) -> list[tuple[str, str]]:
    """Who said what on question `key`, oldest first."""
    found = await service.call("orch_get_question", {"project": "udl", "key": key})
    assert isinstance(found, AQuestion)
    return [(one.author, one.text) for one in found.thread]


async def task_of(service: UDLService, key: str) -> Task:
    """The task called `key`."""
    found = await TaskRecords(AppRecords(service.db)).task("udl", key)
    assert found is not None
    return found


async def notes_of(service: UDLService, kind: OwnerKind, owner: Task | Feature) -> list[Note]:
    """The notes on `owner` that somebody wrote (udl's own lines left out), oldest first."""
    found = await NoteRecords(AppRecords(service.db)).for_owner(kind, owner.id)
    return [note for note in found if note.note_kind is not NoteKind.SYSTEM]


async def events_of(service: UDLService, type_: str) -> list[dict[str, object]]:
    """What the events of `type_` say, oldest first."""
    found = await service.db.list_records(EventRecord, RecordQuery(where={"type": type_}))
    return [dict(one.data) for one in sorted(found, key=lambda one: one.occurred_at)]


async def to_do(service: UDLService, *, task: str | None = None) -> str:
    """A to-do for a person; its key."""
    found = await service.call(
        "orch_set_action", {"project": "udl", "title": "Send the key", "task": task}
    )
    assert isinstance(found, Action)
    return found.key


async def finish(service: UDLService, key: str, result: str = "Sent it.") -> None:
    """Finish the to-do `key`."""
    await service.call("orch_finish_action", {"project": "udl", "key": key, "result": result})


async def person_s_task(service: UDLService, key: str = "F-1.3") -> str:
    """A person's task in its queue; the key of the to-do that came with it."""
    await service.call(
        "orch_set_task",
        {"project": "udl", "feature": "F-1", "key": key, "title": key, "task_kind": "human"},
    )
    await service.call("orch_assign", {"project": "udl", "key": key, "agent": "user:claude"})
    found = await acted.ActionRecords(AppRecords(service.db)).actions("udl", task=key)
    return found[0].key


# ---------------------------------------------------------------------------------------------
# An answer
# ---------------------------------------------------------------------------------------------


async def test_a_question_is_open_again_and_keeps_what_was_said(service: UDLService) -> None:
    key = await ask(service)
    await answer(service, key, "api")

    found = await undo_answer(service, key)

    assert (found.state, found.answer, found.answered_by) == (QuestionState.OPEN, None, None)
    assert found.options == ["api", "web"]
    assert (await thread(service, key))[-2:] == [
        (PERSON, "api"),
        (PERSON, 'Correction: the answer "api" was a mistake. This question is open again.'),
    ]


async def test_the_correction_can_say_why(service: UDLService) -> None:
    key = await ask(service)
    await answer(service, key, "api")

    await undo_answer(service, key, why="I meant the other one.")

    assert (await thread(service, key))[-1][1] == (
        'Correction: the answer "api" was a mistake. This question is open again. '
        "I meant the other one."
    )


async def test_a_long_answer_is_named_by_its_first_line(service: UDLService) -> None:
    """(The whole answer stands right above it, or in the decision note before it.)"""
    key = await ask(service)
    await answer(service, key, f"{'Use the api repo ' * 20}\n\n- and this\n- and that")

    await undo_answer(service, key)

    said = (await thread(service, key))[-1][1]
    assert said.startswith('Correction: the answer "Use the api repo Use')
    assert '…" was a mistake.' in said
    assert "and this" not in said
    assert len(said) < 250


async def test_every_task_and_feature_that_heard_the_answer_hears_the_correction(
    service: UDLService,
) -> None:
    key = await ask(service, features=["F-1"])
    await answer(service, key, "api")

    await undo_answer(service, key)

    feature = await FeatureRecords(AppRecords(service.db)).feature("udl", "F-1")
    assert feature is not None
    for kind, owner in (
        (OwnerKind.TASK, await task_of(service, "F-1.1")),
        (OwnerKind.FEATURE, feature),
    ):
        answered, corrected = await notes_of(service, kind, owner)
        assert answered.text == f"{key}, answered by {PERSON}: api"
        assert corrected.text == (
            f'{key}, correction by {PERSON}: the answer "api" was a mistake. '
            "The question is open again."
        )
        assert (corrected.note_kind, corrected.author) == (NoteKind.DECISION, PERSON)


async def test_a_task_nobody_began_since_waits_on_its_question_again(service: UDLService) -> None:
    key = await ask(service, blocking=True)
    await answer(service, key, "api")
    assert (await task_of(service, "F-1.1")).state == QUEUED

    await undo_answer(service, key)

    task = await task_of(service, "F-1.1")
    assert (task.state, task.blocked_on) == (BLOCKED, key)

    await answer(service, key, "web")

    task = await task_of(service, "F-1.1")
    assert (task.state, task.position) == (QUEUED, 0)


async def test_a_task_that_is_being_worked_on_stays_in_work(service: UDLService) -> None:
    key = await ask(service, blocking=True)
    await answer(service, key, "api")
    tasks = TaskRecords(AppRecords(service.db))
    await tasks.move(
        await task_of(service, "F-1.1"), IN_PROGRESS, by=Principal(kind="human", name="claude")
    )

    await undo_answer(service, key)

    assert (await task_of(service, "F-1.1")).state == IN_PROGRESS


async def test_a_question_that_didn_t_block_blocks_nothing_when_it_opens_again(
    service: UDLService,
) -> None:
    key = await ask(service)
    await answer(service, key, "api")

    await undo_answer(service, key)

    assert (await task_of(service, "F-1.1")).state == QUEUED


async def test_only_an_answered_question_is_taken_back(service: UDLService) -> None:
    key = await ask(service)

    with pytest.raises(NotAllowed, match="isn't answered"):
        await undo_answer(service, key)

    await service.call("orch_close_question", {"project": "udl", "key": key, "outcome": "Old."})
    with pytest.raises(NotAllowed, match="isn't answered"):
        await undo_answer(service, key)
    with pytest.raises(DoesNotExist):
        await undo_answer(service, "Q-99")


async def test_an_agent_takes_back_only_answers_to_what_was_asked_of_it(
    service: UDLService,
) -> None:
    other = "ernie-d"
    await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(
            name=other,
            title=other,
            runner="fake",
            host="local",
            role=AgentRole.MANAGER,
            manages=ManagerPowers(answer=True),
        )
    )
    with as_agent(AGENT, AgentRole.IMPLEMENTER):
        key = await ask(service)
    with as_agent(MANAGER):
        await answer(service, key, "api")

    with as_agent(other), pytest.raises(NotAllowed, match=f"it is asked of '{MANAGER}'"):
        await undo_answer(service, key)
    with as_agent(AGENT, AgentRole.IMPLEMENTER), pytest.raises(NotAllowed):
        await undo_answer(service, key)

    with as_agent(MANAGER):
        assert (await undo_answer(service, key)).state is QuestionState.OPEN


async def test_open_pages_hear_of_it_and_of_the_second_answer(service: UDLService) -> None:
    """(Each answer is news of its own: a page that is open must not keep showing the first.)"""
    key = await ask(service)
    await answer(service, key, "api")
    await undo_answer(service, key)
    await answer(service, key, "web")
    await undo_answer(service, key)

    reopened = {"project": "udl", "question": key, "task": "F-1.1", "by": PERSON}
    assert await events_of(service, "orch.question.reopened") == [reopened, reopened]
    answered = await events_of(service, "orch.question.answered")
    assert [one["answer"] for one in answered] == ["api", "web"]


async def test_taking_an_answer_back_is_one_write(service: UDLService) -> None:
    """(Half of it would be an open question whose task still says what was decided.)"""
    key = await ask(service, blocking=True)
    await answer(service, key, "api")

    class _CannotWriteNotes(AppRecords):
        async def save_all[R: Record](self, records: Sequence[R]) -> list[R]:
            if any(isinstance(one, Note) for one in records):
                raise DatabaseError("the note could not be written")
            return await super().save_all(records)

    with pytest.raises(DatabaseError):
        await asked.undo(QuestionRecords(_CannotWriteNotes(service.db)), project="udl", key=key)

    still = await service.call("orch_get_question", {"project": "udl", "key": key})
    assert isinstance(still, AQuestion)
    assert still.question.state is QuestionState.ANSWERED
    assert (await task_of(service, "F-1.1")).state == QUEUED


# ---------------------------------------------------------------------------------------------
# A finished to-do
# ---------------------------------------------------------------------------------------------


async def test_a_finished_to_do_is_open_again(service: UDLService) -> None:
    key = await to_do(service)
    await finish(service, key)

    found = await undo_action(service, key)

    assert (found.state, found.result) == (ActionState.OPEN, None)
    await finish(service, key, "Now it's sent.")


async def test_its_task_keeps_the_result_and_hears_the_correction(service: UDLService) -> None:
    key = await to_do(service, task="F-1.1")
    await finish(service, key)

    await undo_action(service, key, why="It bounced.")

    result, corrected = await notes_of(service, OwnerKind.TASK, await task_of(service, "F-1.1"))
    assert result.text == "Sent it."
    assert corrected.text == (
        f'Correction: {key} isn\'t done after all. Its result was: "Sent it." It bounced.'
    )
    assert (corrected.note_kind, corrected.author) == (NoteKind.PROGRESS, PERSON)


async def test_a_person_s_task_goes_back_to_where_it_was(service: UDLService) -> None:
    await person_s_task(service, "F-1.3")
    key = await person_s_task(service, "F-1.4")
    before = await task_of(service, "F-1.4")
    await finish(service, key)
    assert (await task_of(service, "F-1.4")).state == MERGED

    await undo_action(service, key)

    after = await task_of(service, "F-1.4")
    assert (after.state, after.assignee) == (before.state, "user:claude")
    queue = await queue_of(TaskRecords(AppRecords(service.db)), project="udl", agent="user:claude")
    assert [(one.key, one.position) for one in queue] == [("F-1.4", 0), ("F-1.3", 1)]

    await finish(service, key)
    assert (await task_of(service, "F-1.4")).state == MERGED


async def test_a_person_s_task_that_waited_on_a_question_waits_on_it_again(
    service: UDLService,
) -> None:
    key = await person_s_task(service)
    asked_in = await service.call(
        "orch_ask", {"project": "udl", "task": "F-1.3", "title": "Which?", "blocking": True}
    )
    assert isinstance(asked_in, Question)
    await finish(service, key)
    assert (await task_of(service, "F-1.3")).blocked_on is None

    await undo_action(service, key)

    task = await task_of(service, "F-1.3")
    assert (task.state, task.blocked_on) == (BLOCKED, asked_in.key)


async def blocked_and_finished(service: UDLService) -> tuple[str, str]:
    """A person's task, `F-1.3`, that waited on a question when its to-do was finished; the keys
    of the to-do and the question."""
    await person_s_task(service, "F-1.4")
    key = await person_s_task(service, "F-1.3")
    asked_in = await service.call(
        "orch_ask", {"project": "udl", "task": "F-1.3", "title": "Which?", "blocking": True}
    )
    assert isinstance(asked_in, Question)
    await finish(service, key)
    return key, asked_in.key


async def test_a_task_whose_question_was_answered_meanwhile_waits_on_nothing(
    service: UDLService,
) -> None:
    """(What the answer would have done had the task still waited: first in the person's list.)"""
    key, question = await blocked_and_finished(service)
    await answer(service, question, "The left one.")

    await undo_action(service, key)

    task = await task_of(service, "F-1.3")
    assert (task.state, task.blocked_on, task.assignee) == (QUEUED, None, "user:claude")
    queue = await queue_of(TaskRecords(AppRecords(service.db)), project="udl", agent="user:claude")
    assert [(one.key, one.position) for one in queue] == [("F-1.3", 0), ("F-1.4", 1)]


async def test_a_task_whose_question_was_closed_meanwhile_still_waits_for_a_person(
    service: UDLService,
) -> None:
    """(Closing a question unblocks nothing, whether its task was finished or not.)"""
    key, question = await blocked_and_finished(service)
    await service.call(
        "orch_close_question", {"project": "udl", "key": question, "outcome": "Not needed."}
    )

    await undo_action(service, key)

    task = await task_of(service, "F-1.3")
    assert (task.state, task.blocked_on) == (BLOCKED, question)


async def waits_for(service: UDLService, task: str, title: str = "Then this") -> str:
    """A to-do that is due once `task` is merged; its key."""
    found = await service.call(
        "orch_set_action", {"project": "udl", "title": title, "when": "after", "after": task}
    )
    assert isinstance(found, Action)
    return found.key


async def due(service: UDLService, key: str) -> tuple[str, str | None]:
    """When the to-do `key` is due, and after which task."""
    found = await acted.ActionRecords(AppRecords(service.db)).action("udl", key)
    assert found is not None
    return found.when.value, found.after


async def test_what_was_due_only_because_of_it_waits_again(service: UDLService) -> None:
    key = await person_s_task(service, "F-1.3")
    waiting = [await waits_for(service, "F-1.3"), await waits_for(service, "F-1.3", "And this")]
    elsewhere = await waits_for(service, "F-1.1")
    at_once = await to_do(service)
    await finish(service, key)
    assert [await due(service, one) for one in waiting] == [("now", None), ("now", None)]

    await undo_action(service, key)

    assert [await due(service, one) for one in waiting] == [("after", "F-1.3")] * 2
    assert await due(service, elsewhere) == ("after", "F-1.1")
    assert await due(service, at_once) == ("now", None)

    await finish(service, key)
    assert [await due(service, one) for one in waiting] == [("now", None), ("now", None)]


async def test_what_was_done_or_put_off_meanwhile_stays_as_it_is(service: UDLService) -> None:
    key = await person_s_task(service, "F-1.3")
    done, later = await waits_for(service, "F-1.3"), await waits_for(service, "F-1.3", "Later")
    await finish(service, key)
    await finish(service, done, "Did that already.")
    actions = acted.ActionRecords(AppRecords(service.db))
    put_off = await actions.action("udl", later)
    assert put_off is not None
    await actions.save_action(put_off.model_copy(update={"when": ActionWhen.LATER}))

    await undo_action(service, key)

    assert await due(service, done) == ("now", None)
    assert await due(service, later) == ("later", None)


async def test_a_person_s_task_nobody_had_goes_back_to_nobody(service: UDLService) -> None:
    await service.call(
        "orch_set_task",
        {"project": "udl", "feature": "F-1", "key": "F-1.3", "title": "x", "task_kind": "human"},
    )
    key = await to_do(service, task="F-1.3")
    await finish(service, key)
    assert (await task_of(service, "F-1.3")).state == MERGED

    await undo_action(service, key)

    task = await task_of(service, "F-1.3")
    assert (task.state, task.assignee, task.position) == (OPEN, None, None)


async def test_a_task_that_went_on_since_stays_where_it_is(service: UDLService) -> None:
    key = await person_s_task(service)
    await finish(service, key)
    tasks = TaskRecords(AppRecords(service.db))
    await tasks.move(await task_of(service, "F-1.3"), DONE, by=Principal(kind="human", name="a"))

    await undo_action(service, key)

    assert (await task_of(service, "F-1.3")).state == DONE


async def test_a_to_do_that_didn_t_merge_its_task_leaves_it_merged(service: UDLService) -> None:
    """(The second to-do finished on a task that was merged already moved nothing.)"""
    first = await person_s_task(service)
    await finish(service, first)
    second = await to_do(service, task="F-1.3")
    await finish(service, second)

    await undo_action(service, second)

    assert (await task_of(service, "F-1.3")).state == MERGED


async def test_only_a_finished_to_do_is_opened_again(service: UDLService) -> None:
    key = await to_do(service)
    with pytest.raises(NotAllowed, match="isn't done"):
        await undo_action(service, key)

    await service.call("orch_drop_action", {"project": "udl", "key": key})
    with pytest.raises(NotAllowed, match="isn't done"):
        await undo_action(service, key)
    with pytest.raises(DoesNotExist):
        await undo_action(service, "A-99")


async def test_a_to_do_opened_twice_at_once_is_corrected_once(service: UDLService) -> None:
    key = await to_do(service, task="F-1.1")
    await finish(service, key)

    done = await asyncio.gather(
        undo_action(service, key), undo_action(service, key), return_exceptions=True
    )

    assert sorted(type(one).__name__ for one in done) == ["Action", "NotAllowed"]
    assert len(await notes_of(service, OwnerKind.TASK, await task_of(service, "F-1.1"))) == 2


async def test_open_pages_hear_of_a_to_do_each_time(service: UDLService) -> None:
    key = await to_do(service)
    await finish(service, key)
    await undo_action(service, key)
    await finish(service, key)

    said = {"project": "udl", "action": key, "by": PERSON}
    assert await events_of(service, "orch.action.reopened") == [said]
    assert await events_of(service, "orch.action.finished") == [said, said]
