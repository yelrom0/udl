"""
-----------------
- questions.py -
-----------------

Questions (28.1): what an agent cannot answer itself, asked of the agent's manager when that
manager may answer, and of the humans when it may not.

A question is `Q-<n>` of its project, and its thread is its `Message`s — the question's own text
first, then a follow-up from either side (`reply()`). What it is about is its `Link`s (26.4): the
task it was asked in, and any other task or feature it names, so an answer has somewhere to land.

A blocking one moves its task to `blocked` with the question's key on it, so the agent's loop
leaves it and takes the next queued task (27.7). Answering it (`answer()`) writes a `decision` note
on every task and feature it names and puts the task back at the front of its queue — all of it in
one write (27.3a's rule: half of it is a question marked answered with nothing to show for it).

`undo()` takes an answer back (45.45): the question is open again, and a correction is said wherever
the answer was.

`escalate()` passes a question up: to the asker's manager's manager when that one may answer, and
to the humans at the top. `close()` is for a question nobody answers, with what was done instead.
"""

# System Imports
import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING

# Package Imports
from pydantic import BaseModel

# Local Imports
from udl.clock import Clock
from udl.db.records import Record
from udl.errors import DoesNotExist, InUse, NotAllowed
from udl.plugins.apps.orch import queue as queues
from udl.plugins.apps.orch import transitions
from udl.plugins.apps.orch.addressing import HUMANS, normalize
from udl.plugins.apps.orch.corrections import in_a_line, with_why
from udl.plugins.apps.orch.events import (
    QUESTION_ANSWERED,
    QUESTION_ASKED,
    QUESTION_CLOSED,
    QUESTION_REOPENED,
    QuestionAnswered,
    QuestionAsked,
    QuestionClosed,
    QuestionReopened,
)
from udl.plugins.apps.orch.models import (
    BLOCKED,
    QUEUED,
    NoteKind,
    OwnerKind,
    Principal,
    QuestionState,
)
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Counters,
    Feature,
    FeatureRecords,
    Link,
    LinkRecords,
    Message,
    Note,
    ProjectRecords,
    Question,
    QuestionRecords,
    Task,
    TaskRecords,
    move_note,
)

if TYPE_CHECKING:
    from udl.core.service import UDLService

__all__ = [
    "QUESTIONS",
    "answer",
    "ask",
    "block",
    "close",
    "escalate",
    "reply",
    "route",
    "undo",
]

log = logging.getLogger(__name__)

QUESTIONS = "Q-"
"""What a question's key is counted from (`Q-1`, `Q-2` …)."""

_Named = tuple[OwnerKind, Task | Feature]
"""A task or a feature a question names, with which of the two it is."""


async def ask(
    questions: QuestionRecords,
    *,
    project: str,
    task: str,
    title: str,
    text: str = "",
    options: Sequence[str] = (),
    blocking: bool = False,
    tasks: Sequence[str] = (),
    features: Sequence[str] = (),
    asked_by: str = "",
    to: str | None = None,
    clock: Clock | None = None,
    service: UDLService | None = None,
) -> Question:
    """Ask `title` in `task`, of `to` (an address, orch.addressing) when one is given; else of the
    asker's manager when that manager may answer, and of the humans otherwise. A blocking question
    moves `task` to `blocked`, in the same write — and its move is in the task's history, on the
    app's clock (27.10: the blocked hours are not work).

    Raises DoesNotExist when the project, the task, or one of the tasks or features it names is
    not there, and NotAllowed when the task is one the table does not let go to `blocked` (a
    `done` one, say) — before anything is written."""
    await ProjectRecords(questions.records).require(project)
    tasks_of = TaskRecords(questions.records)
    asked_in = await tasks_of.task(project, task)
    if asked_in is None:
        raise DoesNotExist(f"There is no task called {task!r} in {project!r}")
    if blocking and asked_in.state == BLOCKED:
        # (One question at a time: a second one would overwrite what the task waits on, and the
        # first would then be answered into nothing (the review's fifth).)
        raise InUse(
            f"{task!r} already waits on {asked_in.blocked_on or 'a question'}",
            hint=(
                "Answer the question it waits on, and ask again if it still stands. Closing it "
                "does not unblock the task: a person moves it on, or it is answered."
            ),
        )
    named = await _named(questions, project=project, tasks=tasks, features=features)
    if to is None:
        to = await route(questions, asked_by=asked_by, service=service)
    number = await Counters(questions.records).claim(project, QUESTIONS)
    asked = Question(
        project=project,
        key=f"{QUESTIONS}{number}",
        asked_by=asked_by,
        to=normalize(to),
        title=title,
        text=text,
        options=list(options),
        blocking=blocking,
        task=task,
    )
    also: list[Record] = [
        asked,
        Message(question=asked.id, text=text or title, author=asked_by or "udl"),
        _link(asked, OwnerKind.TASK, task, title=asked_in.title),
        *(_link(asked, kind, one.key, title=one.title) for kind, one in named),
    ]
    if blocking:
        # (The move goes through the tasks' own save, so the question and the block are still one
        # write, and the move is published and in the history as any other move is.)
        moved, note = _blocking(asked_in, asked, asked_by=asked_by)
        await TaskRecords(questions.records, clock=clock).save_all([moved], also=[*also, note])
    else:
        await questions.records.save_all(also)
    await _told(
        questions,
        QUESTION_ASKED.name,
        QuestionAsked(
            project=asked.project,
            question=asked.key,
            task=asked.task or "",
            blocking=asked.blocking,
            asked_by=asked.asked_by,
            to=asked.to,
        ),
        key=f"question.asked:{asked.id}",
    )
    return asked


async def _told(questions: QuestionRecords, event_type: str, data: BaseModel, *, key: str) -> None:
    """Publish `data` as `event_type` once (28.5), when these records publish at all: a question
    is how a person hears of what an agent needs, and an event that cannot be published is not
    worth failing the question for."""
    events = questions.records.events
    if events is None:
        return
    try:
        await events.emit(event_type, data, dedupe_key=key)
    except Exception:
        log.warning("The %s event could not be published", event_type, exc_info=True)


async def block(
    questions: QuestionRecords,
    *,
    project: str,
    task: str,
    reason: str,
    asked_by: str = "",
    to: str | None = None,
    clock: Clock | None = None,
    service: UDLService | None = None,
) -> Question:
    """`ask()`, blocking: only a person can do this (the card's `orch_block`)."""
    return await ask(
        questions,
        project=project,
        task=task,
        title=reason,
        text=reason,
        blocking=True,
        asked_by=asked_by,
        to=to,
        clock=clock,
        service=service,
    )


async def route(
    questions: QuestionRecords, *, asked_by: str, service: UDLService | None = None
) -> str:
    """Who a question asked by `asked_by` goes to: its manager when that manager is one and may
    answer, and the humans otherwise."""
    asker = await AgentRecords(questions.records).agent(asked_by) if asked_by else None
    return await _up_from(questions, asker, service=service)


async def answer(
    questions: QuestionRecords,
    *,
    project: str,
    key: str,
    answer: str,
    by: Principal | None = None,
    clock: Clock | None = None,
) -> Question:
    """Answer the question called `key`: it is `answered`, a `decision` note says so on every task
    and feature it names, and a task it blocked is `queued` again at the front of its agent's
    queue — all of it in one write.

    Raises DoesNotExist when there is no such question, and NotAllowed when it is not open."""
    found = await _question(questions, project=project, key=key)
    if found.state is not QuestionState.OPEN:
        raise NotAllowed(
            f"{key!r} is already {found.state.value}",
            hint="A question is answered once: a follow-up is `orch_reply`, and "
            "`orch_undo_answer` takes a wrong answer back.",
        )
    who = (by.who if by is not None else "") or "human"
    said = f"{found.key}, answered by {who}: {answer}"
    answered = found.model_copy(
        update={"state": QuestionState.ANSWERED, "answer": answer, "answered_by": who}
    )
    message = Message(question=found.id, text=answer, author=who)
    also: list[Record] = [
        answered,
        message,
        *await _decisions(questions, found, text=said, author=who),
    ]
    moved, notes = await _unblocked(questions, found)
    if moved:
        await TaskRecords(questions.records, clock=clock).save_all(moved, also=[*also, *notes])
    else:
        await questions.records.save_all(also)
    await _told(
        questions,
        QUESTION_ANSWERED.name,
        QuestionAnswered(
            project=answered.project,
            question=answered.key,
            task=answered.task or "",
            by=answered.answered_by or "",
            answer=answered.answer or "",
        ),
        # (By the message, not the question: after an undo its second answer is news too.)
        key=f"question.answered:{message.id}",
    )
    return answered


async def undo(
    questions: QuestionRecords,
    *,
    project: str,
    key: str,
    why: str = "",
    by: Principal | None = None,
    clock: Clock | None = None,
) -> Question:
    """Take the answer of the question called `key` back (45.45): it is `open` again. Its thread
    keeps the answer, with a correction behind it, and so do the tasks and features it names. The
    task it blocked waits on it again when nobody has begun it since — all of it in one write.

    What an agent has done with the answer is not undone: a task in work stays in work, and the
    correction tells its agent.

    Raises DoesNotExist when there is no such question, and NotAllowed when it is not answered."""
    found = await _question(questions, project=project, key=key)
    if found.state is not QuestionState.ANSWERED:
        raise NotAllowed(
            f"{key!r} isn't answered: it is {found.state.value}",
            hint="Only an answer can be taken back.",
        )
    who = (by.who if by is not None else "") or "human"
    mistake = f'the answer "{in_a_line(found.answer or "")}" was a mistake.'
    opened = found.model_copy(
        update={
            "state": QuestionState.OPEN,
            "answer": None,
            "answered_by": None,
            "delivered": False,
        }
    )
    message = Message(
        question=found.id,
        text=with_why(f"Correction: {mistake} This question is open again.", why),
        author=who,
    )
    corrected = with_why(
        f"{found.key}, correction by {who}: {mistake} The question is open again.", why
    )
    also: list[Record] = [
        opened,
        message,
        *await _decisions(questions, found, text=corrected, author=who),
    ]
    tasks = TaskRecords(questions.records, clock=clock)
    task = await tasks.task(project, found.task) if found.task is not None else None
    if found.blocking and task is not None and task.state == QUEUED:
        moved, note = _blocking(task, opened, asked_by="")
        await tasks.save_all([moved], also=[*also, note])
    else:
        await questions.records.save_all(also)
    await _told(
        questions,
        QUESTION_REOPENED.name,
        QuestionReopened(
            project=opened.project, question=opened.key, task=opened.task or "", by=who
        ),
        key=f"question.reopened:{message.id}",
    )
    return opened


async def reply(
    questions: QuestionRecords, *, project: str, key: str, text: str, by: Principal | None = None
) -> Message:
    """Add `text` to the question's thread, from whoever says it (either side).

    Raises DoesNotExist when there is no such question, and NotAllowed when it is closed: what
    comes after a closed question is another question."""
    found = await _question(questions, project=project, key=key)
    if found.state is QuestionState.CLOSED:
        raise NotAllowed(
            f"{key!r} is closed",
            hint="Ask again in the task: a closed question is history.",
        )
    return await questions.say(found, text, author=(by.who if by is not None else "") or "human")


async def escalate(
    questions: QuestionRecords,
    *,
    project: str,
    key: str,
    why: str = "",
    by: Principal | None = None,
    service: UDLService | None = None,
) -> Question:
    """Pass the question up: to the manager's manager when that one may answer, and to the humans
    at the top. A blocked task stays blocked (it still waits for the answer).

    Raises DoesNotExist when there is no such question, and NotAllowed when it is not open."""
    found = await _question(questions, project=project, key=key)
    if found.state is not QuestionState.OPEN:
        raise NotAllowed(
            f"{key!r} is already {found.state.value}",
            hint="Only an open question is passed up.",
        )
    if found.to == HUMANS:
        raise NotAllowed(
            f"{key!r} is already the humans'",
            hint="There is nowhere above the humans: say why in a reply, or close it.",
        )
    # (Above an agent is its manager; above a person, a role or a group is everybody, and so it
    # is when the agent is gone.)
    asked_of = await AgentRecords(questions.records).agent(found.to)
    up = await _up_from(questions, asked_of, service=service)
    said = why or f"Passed up to {up}."
    author = (by.who if by is not None else "") or "udl"
    saved = await questions.records.save_all(
        [
            found.model_copy(update={"to": up, "escalated": True}),
            Message(question=found.id, text=said, author=author),
        ]
    )
    return next(one for one in saved if isinstance(one, Question))


async def close(
    questions: QuestionRecords,
    *,
    project: str,
    key: str,
    outcome: str,
    by: Principal | None = None,
) -> Question:
    """Close the question called `key` with what was done about it instead. A task a blocking
    question left blocked stays blocked: closing is not answering.

    Raises DoesNotExist when there is no such question, and NotAllowed when it is not open."""
    found = await _question(questions, project=project, key=key)
    if found.state is not QuestionState.OPEN:
        raise NotAllowed(
            f"{key!r} is already {found.state.value}",
            hint="Only an open question is closed.",
        )
    who = (by.who if by is not None else "") or "human"
    saved = await questions.save_question(
        found.model_copy(update={"state": QuestionState.CLOSED, "outcome": outcome})
    )
    await _told(
        questions,
        QUESTION_CLOSED.name,
        QuestionClosed(project=saved.project, question=saved.key, by=who),
        key=f"question.closed:{saved.id}",
    )
    return saved


async def named(questions: QuestionRecords, question: Question) -> list[_Named]:
    """The tasks and features `question` names (its links, in the order it names them)."""
    links = await LinkRecords(questions.records).for_owner(
        question.project, OwnerKind.QUESTION, question.key
    )
    found: list[_Named] = []
    for link in links:
        key = link.url.removeprefix("udl:")
        if link.link_kind == "task":
            task = await TaskRecords(questions.records).task(question.project, key)
            if task is not None:
                found.append((OwnerKind.TASK, task))
        elif link.link_kind == "feature":
            feature = await FeatureRecords(questions.records).feature(question.project, key)
            if feature is not None:
                found.append((OwnerKind.FEATURE, feature))
    return found


async def _up_from(
    questions: QuestionRecords, agent: Agent | None, *, service: UDLService | None = None
) -> str:
    """Who is above `agent`: its manager when that one is a manager with `answer`, else up its
    own managers to the first that may, and the humans at the top."""
    from udl.plugins.apps.orch.agents import powers_of

    agents = AgentRecords(questions.records)
    seen: set[str] = set()
    found = agent
    while found is not None and found.manager is not None:
        if found.manager in seen:
            break  # (AgentRecords refuses to store a cycle; this is only a guard)
        seen.add(found.manager)
        manager = await agents.agent(found.manager)
        if manager is None:
            break
        may_answer = (
            (await powers_of(service, manager)).answer
            if service is not None
            else manager.powers().answer
        )
        if manager.role == "manager" and may_answer:
            return manager.name
        found = manager
    return HUMANS


def _blocking(task: Task, question: Question, *, asked_by: str) -> tuple[Task, Record]:
    """`task` moved to `blocked`, waiting on `question`, and the note that says so — planned here
    so the question and the block are one write (the history is the save's, as for any move)."""
    who = (
        Principal(kind="agent", name=asked_by, role="block")
        if asked_by and task.assignee == asked_by
        else Principal(kind="system", role="block")
    )
    moved = transitions.move(task, BLOCKED, by=who, note=question.key)
    return moved, move_note(task, moved, who)


async def block_with(
    questions: QuestionRecords,
    *,
    project: str,
    task: str,
    question: Question,
    asked_by: str = "",
    why: str = "",
    clock: Clock | None = None,
) -> Task:
    """Block `task` on `question` (an open one it already has): one write, and the note that says
    what it waits on.

    A task already blocked is left blocked, whatever it waits on — it is waiting already, and a
    `blocked → blocked` move is one the table refuses — and `why` (the reason it is waiting now:
    a stall, a failed session) is said on the question's thread, so the manager reads it beside
    the question it was asked.

    Raises DoesNotExist when there is no such task."""
    tasks = TaskRecords(questions.records)
    found = await tasks.task(project, task)
    if found is None:
        raise DoesNotExist(f"There is no task called {task!r} in {project!r}")
    said = [Message(question=question.id, text=why, author="udl")] if why else []
    if found.state == BLOCKED:
        if said:
            await questions.records.save_all(said)
        return found
    moved, note = _blocking(found, question, asked_by=asked_by)
    saved = await TaskRecords(questions.records, clock=clock).save_all([moved], also=[*said, note])
    return next(one for one in saved if one.id == moved.id)


async def _unblocked(
    questions: QuestionRecords, question: Question
) -> tuple[list[Task], list[Record]]:
    """What answering `question` writes besides the answer: its task, when it is blocked on this
    question, back to `queued` at the front of its agent's queue (the rest renumbered) — the
    tasks to save, and the notes that say so."""
    if question.task is None:
        return [], []
    tasks = TaskRecords(questions.records)
    found = await tasks.task(question.project, question.task)
    if found is None or found.state != BLOCKED or found.blocked_on != question.key:
        # (Not blocked on this question: it was answered mid-work, or it has moved on since.)
        return [], []
    who = Principal(kind="system", role="assign")
    placed = transitions.move(found, QUEUED, by=who).model_copy(update={"position": 0})
    others = [
        one
        for one in await queues.queue_of(
            tasks, project=question.project, agent=found.assignee or ""
        )
        if one.key != found.key
    ]
    renumbered = [
        one.model_copy(update={"position": number + 1}) for number, one in enumerate(others)
    ]
    return [placed, *renumbered], [move_note(found, placed, who)]


async def _decisions(
    questions: QuestionRecords, question: Question, *, text: str, author: str
) -> list[Record]:
    """The `decision` notes answering `question` writes: one on every task and feature it names."""
    return [
        Note(owner_kind=kind, owner=owner.id, note_kind=NoteKind.DECISION, text=text, author=author)
        for kind, owner in await named(questions, question)
    ]


def _link(question: Question, kind: OwnerKind, key: str, *, title: str) -> Link:
    """The link from `question` to the task or feature called `key` (26.4: `udl:<key>`)."""
    return Link(
        project=question.project,
        owner_kind=OwnerKind.QUESTION,
        owner=question.key,
        link_kind="task" if kind is OwnerKind.TASK else "feature",
        url=f"udl:{key}",
        title=title or key,
        added_by=question.asked_by,
    )


async def _named(
    questions: QuestionRecords,
    *,
    project: str,
    tasks: Sequence[str],
    features: Sequence[str],
) -> list[_Named]:
    """The tasks and features a question names, each one there (DoesNotExist otherwise)."""
    found: list[_Named] = []
    for key in tasks:
        task = await TaskRecords(questions.records).task(project, key)
        if task is None:
            raise DoesNotExist(f"There is no task called {key!r} in {project!r}")
        found.append((OwnerKind.TASK, task))
    for key in features:
        feature = await FeatureRecords(questions.records).feature(project, key)
        if feature is None:
            raise DoesNotExist(f"There is no feature called {key!r} in {project!r}")
        found.append((OwnerKind.FEATURE, feature))
    return found


async def _question(questions: QuestionRecords, *, project: str, key: str) -> Question:
    """The question called `key` of `project`. Raises DoesNotExist when there is none."""
    found = await questions.question(project, key)
    if found is None:
        raise DoesNotExist(f"There is no question called {key!r} in {project!r}")
    return found
