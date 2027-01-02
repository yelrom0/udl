"""
-------------
- events.py -
-------------

The events orch publishes (28.5): what happened to its tasks, its questions and its people's
actions — so a subscription can tell a person, or another tool, without polling the API.

Each type is one of `Orch.event_types()`, so `udl events types` lists it with its schema, its
example and the fields a filter names. They are published where the thing happens and once: a
task's move in `TaskRecords.save_all()` (the one write every move goes through, and the same
batch as its history), a question in `orch.questions`, an action in `orch.actions`, and an idle
agent in the dispatcher.

Text in an event is data, never an instruction: a subscription's action renders it, and a
session that reads one is told so by its own prompt.
"""

# System Imports
from collections.abc import Sequence
from typing import Final

# Package Imports
from pydantic import BaseModel, ConfigDict, Field

# Local Imports
from udl.automations.events import EventType
from udl.core.contracts import PermissionService
from udl.db.models import JsonObject

__all__ = [
    "ACTION_DROPPED",
    "ACTION_FINISHED",
    "ACTION_NEEDED",
    "ACTION_REOPENED",
    "AGENT_IDLE",
    "GATE_ENDED",
    "GATE_STARTED",
    "HOST_HEALTHY",
    "HOST_UNHEALTHY",
    "MENTION_CHANGED",
    "MODEL_SWITCHED",
    "NOTE_ADDED",
    "QUESTION_ANSWERED",
    "QUESTION_ASKED",
    "QUESTION_CLOSED",
    "QUESTION_REOPENED",
    "REPORT_WRITTEN",
    "TASK_BLOCKED",
    "TASK_CHANGED",
    "ActionDropped",
    "ActionFinished",
    "ActionNeeded",
    "ActionReopened",
    "AgentIdle",
    "GateEnded",
    "GateStarted",
    "HostHealthy",
    "HostUnhealthy",
    "MentionChanged",
    "ModelSwitched",
    "NoteAdded",
    "QuestionAnswered",
    "QuestionAsked",
    "QuestionClosed",
    "QuestionReopened",
    "ReportWritten",
    "TaskBlocked",
    "TaskChanged",
]


class _Model(BaseModel):
    model_config = ConfigDict(
        frozen=True, extra="forbid", populate_by_name=True, use_attribute_docstrings=True
    )


class HostIssueSaid(_Model):
    """One issue a host has, as an event carries it (27.13)."""

    host: str
    """The host."""
    kind: str
    """What is wrong (`memory`, `disk`, `btrfs_unallocated` …)."""
    detail: str
    """The numbers, in a line."""


class HostUnhealthy(_Model):
    """A host is in trouble (27.13): what a check found that a person or a tool should know."""

    host: str
    """The host."""
    issues: list[HostIssueSaid] = Field(default_factory=list[HostIssueSaid])
    """The issues this check opened (the ones already open are not news again)."""


class HostHealthy(_Model):
    """A host is healthy again (27.13): what cleared, so a subscription can say it is over."""

    host: str
    """The host."""
    cleared: list[HostIssueSaid] = Field(default_factory=list[HostIssueSaid])
    """The issues that cleared since the last check."""


class TaskChanged(_Model):
    """A task moved from one state to another (28.5): every move, whoever made it."""

    project: str
    """The project the task is in."""
    task: str
    """The task, by key (`27.6`)."""
    from_: str = Field(alias="from")
    """The state it was in."""
    to: str
    """The state it is in now."""
    by: str = "udl"
    """Who moved it: an agent's name, `user:<handle>`, or `udl`."""


class NoteAdded(_Model):
    """A note was written on an item, with the models it asked (66.2)."""

    project: str
    """The project the item is in."""
    owner_kind: str
    """The kind of item (`task`, `feature`, `question`, `action`)."""
    owner: str
    """The item's key."""
    note: str
    """The note's id."""
    author: str = ""
    """Who wrote it."""
    mentions: list[str] = Field(default_factory=list[str])
    """The models the note asked, by short name."""


class MentionChanged(_Model):
    """A mention run started, answered, failed or was stopped (66.2)."""

    project: str
    """The project the item is in."""
    owner_kind: str
    """The kind of item (`task`, `feature`, `question`, `action`)."""
    owner: str
    """The item's key."""
    note: str
    """The note that asked."""
    run: str
    """The run's id."""
    name: str
    """The model's short name."""
    state: str
    """Where the run is (`waiting`, `answering`, `answered`, `failed`, `stopped`)."""
    error: str = ""
    """Why it failed, when it did."""


class TaskBlocked(_Model):
    """A task is blocked: it waits on a question, or on something a person must do (28.5)."""

    project: str
    """The project the task is in."""
    task: str
    """The task, by key."""
    on: str = ""
    """What it waits on: a question's key, or the note the move gave it."""


class QuestionAsked(_Model):
    """An agent (or a person) asked a question it cannot answer itself (28.1, 28.5)."""

    project: str
    """The project the question is in."""
    question: str
    """The question, by key (`Q-1`)."""
    task: str = ""
    """The task it was asked in, when it was asked in one."""
    blocking: bool = False
    """Whether the task waits for the answer."""
    asked_by: str = ""
    """Who asked it: an agent's name, or `user:<handle>`."""
    to: str = "humans"
    """Who it is asked of: an agent's name (its manager), or `humans`."""


class QuestionAnswered(_Model):
    """A question was answered (28.1, 28.5)."""

    project: str
    """The project the question is in."""
    question: str
    """The question, by key."""
    task: str = ""
    """The task it was asked in, when it was asked in one."""
    by: str = ""
    """Who answered it: an agent's name, or `user:<handle>`."""
    answer: str = ""
    """What the answer says."""


class QuestionClosed(_Model):
    """A question was closed without an answer (28.1, 45.17)."""

    project: str
    """The project the question is in."""
    question: str
    """The question, by key."""
    by: str = ""
    """Who closed it: an agent's name, or `user:<handle>`."""


class QuestionReopened(_Model):
    """An answer was taken back, so its question is open again (45.45)."""

    project: str
    """The project the question is in."""
    question: str
    """The question, by key."""
    task: str = ""
    """The task it was asked in, when it was asked in one."""
    by: str = ""
    """Who took it back: an agent's name, or `user:<handle>`."""


class ActionFinished(_Model):
    """A person finished an action (28.2, 45.17)."""

    project: str
    """The project the action is in."""
    action: str
    """The action, by key (`A-1`)."""
    by: str = ""
    """Who finished it: an agent's name, or `user:<handle>`."""


class ActionDropped(_Model):
    """A person dropped an action (28.2, 45.17)."""

    project: str
    """The project the action is in."""
    action: str
    """The action, by key (`A-1`)."""
    by: str = ""
    """Who dropped it: an agent's name, or `user:<handle>`."""


class ActionReopened(_Model):
    """A finished action turned out not to be done, so it is open again (45.45)."""

    project: str
    """The project the action is in."""
    action: str
    """The action, by key (`A-1`)."""
    by: str = ""
    """Who opened it again: an agent's name, or `user:<handle>`."""


class ReportWritten(_Model):
    """A supervisor wrote a report (45.33): what is going on, without its text."""

    project: str
    """The project the report is about."""
    author: str = ""
    """Who wrote it: an agent's name, or `user:<handle>`."""
    id: str
    """The report's id."""


class ActionNeeded(_Model):
    """Something only a person can do is needed (28.2, 28.5)."""

    project: str
    """The project the action is in."""
    action: str
    """The action, by key (`A-1`)."""
    task: str = ""
    """The task it is about, when it is about one."""
    when: str = "now"
    """When it is due: `now`, `after` a task, or `later`."""
    assignee: str = ""
    """The person it is for (`user:<handle>`), when it is for one."""


class AgentIdle(_Model):
    """An agent has nothing on its queue (28.5): its queue is empty and nothing is dispatched to
    it."""

    agent: str
    """The agent it is."""
    project: str = ""
    """A project it works (its own, or the first of every one it may work)."""


class ModelSwitched(_Model):
    """An agent moved to another model because the one it was on was out of quota or gone (44.1)."""

    agent: str
    """The agent."""
    task: str = ""
    """The task it was on, when it was on one."""
    from_: str = Field(alias="from")
    """The model it was on."""
    to: str
    """The model it moved to."""
    why: str = ""
    """What the harness said was wrong."""
    until: str | None = None
    """When the old model may be used again, when known."""


class AgentChanged(_Model):
    """An agent was made, edited, paused, resumed or deleted (29.6): what a tree draws, and what a
    page shows of it, is read again."""

    agent: str
    """The agent it is (the one that was deleted, too: its row is what went)."""
    project: str = ""
    """A project it works, when the change named one."""
    by: str = ""
    """The agent or person that made the change (62.14)."""
    person: str = ""
    """The person behind the maker, when an agent made it (62.14)."""


class GateStarted(_Model):
    """A gate job started running (63.1)."""

    project: str
    """The project the task is in."""
    task: str
    """The task whose gate it is."""
    agent: str
    """The agent whose push or check it is."""
    host: str
    """The host whose lane runs it."""
    job: str
    """The gate job's id."""
    check: str
    """The gate, or the name of a check."""
    state: str = "running"
    """The state it is in now."""
    seconds: float = 0.0
    """How long it has run so far."""


class GateEnded(_Model):
    """A gate job ended (63.1): passed, failed, stopped or void."""

    project: str
    """The project the task is in."""
    task: str
    """The task whose gate it is."""
    agent: str
    """The agent whose push or check it is."""
    host: str
    """The host whose lane runs it."""
    job: str
    """The gate job's id."""
    check: str
    """The gate, or the name of a check."""
    state: str
    """How it ended."""
    seconds: float = 0.0
    """How long it ran."""


GATE_STARTED: Final = EventType(
    name="orch.gate.started",
    data=GateStarted,
    summary="A gate job started running",
    example=GateStarted(
        project="udl",
        task="63.1",
        agent="deepseek-a",
        host="local",
        job="0a1b2c3d-0000-0000-0000-000000000000",
        check="gate",
        state="running",
        seconds=0.0,
    ),
    subject=lambda event: f"Gate job {event.job} started for {event.task}",
    source="orch",
)
"""What orch publishes when a gate job starts running (63.1)."""

GATE_ENDED: Final = EventType(
    name="orch.gate.ended",
    data=GateEnded,
    summary="A gate job ended",
    example=GateEnded(
        project="udl",
        task="63.1",
        agent="deepseek-a",
        host="local",
        job="0a1b2c3d-0000-0000-0000-000000000000",
        check="gate",
        state="passed",
        seconds=12.5,
    ),
    subject=lambda event: f"Gate job {event.job} ended: {event.state}",
    source="orch",
)
"""What orch publishes when a gate job ends (63.1)."""

TASK_CHANGED: Final = EventType(
    name="orch.task.changed",
    data=TaskChanged,
    summary="A task moved from one state to another",
    example=TaskChanged(
        project="udl", task="28.5", **{"from": "queued", "to": "in_progress"}, by="deepseek-b"
    ),
    subject=lambda event: f"Task {event.task} went from {event.from_} to {event.to}",
    source="orch",
)
"""What orch publishes when any task moves (28.5: every move, from every path)."""

TASK_BLOCKED: Final = EventType(
    name="orch.task.blocked",
    data=TaskBlocked,
    summary="A task is blocked, waiting on a question or on a person",
    example=TaskBlocked(project="udl", task="28.5", on="Q-1"),
    subject=lambda event: f"Task {event.task} is blocked on {event.on or 'a person'}",
    source="orch",
)
"""What orch publishes when a task moves to `blocked` (28.5)."""


async def for_whom_it_is(
    service: PermissionService, events: Sequence[JsonObject]
) -> Sequence[bool]:
    """Which events of a question or a to-do the caller may see: those of an item they see."""
    from udl.plugins.apps.orch.addressing import sees_items_of  # (it reads what publishes these)

    return await sees_items_of(service, events)


QUESTION_ASKED: Final = EventType(
    name="orch.question.asked",
    data=QuestionAsked,
    summary="An agent asked a question it cannot answer itself",
    example=QuestionAsked(
        project="udl",
        question="Q-1",
        task="28.5",
        blocking=True,
        asked_by="deepseek-b",
        to="humans",
    ),
    subject=lambda event: (
        f"Question {event.question}: {event.task or 'no task'}"
        + (" (blocking)" if event.blocking else "")
    ),
    source="orch",
    seen_by=for_whom_it_is,
)
"""What orch publishes when a question is asked (28.1, 28.5)."""

QUESTION_ANSWERED: Final = EventType(
    name="orch.question.answered",
    data=QuestionAnswered,
    summary="A question was answered",
    example=QuestionAnswered(
        project="udl", question="Q-1", task="28.5", by="user:claude", answer="The first one."
    ),
    subject=lambda event: f"Question {event.question} answered by {event.by}",
    source="orch",
    seen_by=for_whom_it_is,
)
"""What orch publishes when a question is answered (28.1, 28.5)."""

QUESTION_CLOSED: Final = EventType(
    name="orch.question.closed",
    data=QuestionClosed,
    summary="A question was closed without an answer",
    example=QuestionClosed(project="udl", question="Q-1", by="user:claude"),
    subject=lambda event: f"Question {event.question} closed by {event.by or 'someone'}",
    source="orch",
    seen_by=for_whom_it_is,
)
"""What orch publishes when a question is closed (28.1, 45.17)."""

QUESTION_REOPENED: Final = EventType(
    name="orch.question.reopened",
    data=QuestionReopened,
    summary="An answer was taken back",
    example=QuestionReopened(project="udl", question="Q-1", task="28.5", by="user:claude"),
    subject=lambda event: f"Question {event.question} opened again by {event.by or 'someone'}",
    source="orch",
    seen_by=for_whom_it_is,
)
"""What orch publishes when an answer is taken back (45.45)."""

ACTION_FINISHED: Final = EventType(
    name="orch.action.finished",
    data=ActionFinished,
    summary="A person finished an action",
    example=ActionFinished(project="udl", action="A-1", by="user:claude"),
    subject=lambda event: f"Action {event.action} finished by {event.by or 'someone'}",
    source="orch",
    seen_by=for_whom_it_is,
)
"""What orch publishes when a person's action is finished (28.2, 45.17)."""

ACTION_DROPPED: Final = EventType(
    name="orch.action.dropped",
    data=ActionDropped,
    summary="A person dropped an action",
    example=ActionDropped(project="udl", action="A-1", by="user:claude"),
    subject=lambda event: f"Action {event.action} dropped by {event.by or 'someone'}",
    source="orch",
    seen_by=for_whom_it_is,
)
"""What orch publishes when a person's action is dropped (28.2, 45.17)."""

ACTION_REOPENED: Final = EventType(
    name="orch.action.reopened",
    data=ActionReopened,
    summary="A finished action was opened again",
    example=ActionReopened(project="udl", action="A-1", by="user:claude"),
    subject=lambda event: f"Action {event.action} opened again by {event.by or 'someone'}",
    source="orch",
    seen_by=for_whom_it_is,
)
"""What orch publishes when a finished action is opened again (45.45)."""

REPORT_WRITTEN: Final = EventType(
    name="orch.report.written",
    data=ReportWritten,
    summary="A supervisor wrote a report",
    example=ReportWritten(
        project="udl",
        author="claude",
        id="7f3a1c2e-9d4a-4a37-8c1e-0d2b7a5c9e11",
    ),
    subject=lambda event: f"A report on {event.project} by {event.author or 'someone'}",
    source="orch",
)
"""What orch publishes when a supervisor's report is written (45.33)."""

ACTION_NEEDED: Final = EventType(
    name="orch.action.needed",
    data=ActionNeeded,
    summary="Something only a person can do is needed",
    example=ActionNeeded(
        project="udl", action="A-1", task="28.5", when="now", assignee="user:claude"
    ),
    subject=lambda event: f"Action {event.action} is {event.when}: {event.assignee or 'anyone'}",
    source="orch",
    seen_by=for_whom_it_is,
)
"""What orch publishes when a person's action is planned, or becomes due (28.2, 28.5)."""

AGENT_IDLE: Final = EventType(
    name="orch.agent.idle",
    data=AgentIdle,
    summary="An agent has nothing on its queue",
    example=AgentIdle(agent="deepseek-b", project="udl"),
    subject=lambda event: f"{event.agent} has nothing to do",
    source="orch",
)
"""What orch publishes when an agent's queue is empty and it goes idle (28.5)."""

AGENT_CHANGED: Final = EventType(
    name="orch.agent.changed",
    data=AgentChanged,
    summary="An agent was made, edited, paused, resumed or deleted",
    example=AgentChanged(agent="deepseek-b"),
    subject=lambda event: f"{event.agent} changed",
    source="orch",
)
"""What orch publishes when an agent itself changes (29.6): the tree and its page read again."""

MODEL_SWITCHED: Final = EventType(
    name="orch.agent.model_switched",
    data=ModelSwitched,
    summary="An agent moved to another model",
    example=ModelSwitched(
        agent="deepseek-b",
        task="44.1",
        **{"from": "openrouter/a/free", "to": "openrouter/b/free"},
        why="out of quota",
        until="2026-12-23T13:00:00+00:00",
    ),
    subject=lambda event: f"{event.agent} switched from {event.from_} to {event.to}",
    source="orch",
)
"""What orch publishes when an agent's model is out and it moves to the next (44.1)."""
HOST_UNHEALTHY: Final = EventType(
    name="orch.host.unhealthy",
    data=HostUnhealthy,
    summary="A host is in trouble",
    example=HostUnhealthy(
        host="jeff-wiggle",
        issues=[
            HostIssueSaid(
                host="jeff-wiggle",
                kind="btrfs_unallocated",
                detail="/home/yelrom0 has 0 B unallocated",
            )
        ],
    ),
    subject=lambda event: f"{event.host} is in trouble: {len(event.issues)} issue(s)",
    source="orch",
)
"""What orch publishes when a check finds a host in trouble (27.13)."""

HOST_HEALTHY: Final = EventType(
    name="orch.host.healthy",
    data=HostHealthy,
    summary="A host is healthy again",
    example=HostHealthy(
        host="jeff-wiggle",
        cleared=[
            HostIssueSaid(
                host="jeff-wiggle",
                kind="btrfs_unallocated",
                detail="/home/yelrom0 has 0 B unallocated",
            )
        ],
    ),
    subject=lambda event: f"{event.host} is healthy again",
    source="orch",
)
"""What orch publishes when a check finds a host healthy again (27.13)."""

NOTE_ADDED: Final = EventType(
    name="orch.note.added",
    data=NoteAdded,
    summary="A note was written on an item",
    example=NoteAdded(
        project="udl",
        owner_kind="task",
        owner="66.2",
        note="0b9a1f8e-6a5f-4d1f-9a52-2d0e7f1a3c48",
        author="user:claude",
        mentions=["sonnet"],
    ),
    subject=lambda event: f"A note on {event.owner_kind} {event.owner}",
    source="orch",
)
"""What orch publishes when a note is written (66.2)."""

MENTION_CHANGED: Final = EventType(
    name="orch.mention.changed",
    data=MentionChanged,
    summary="A mention run changed state",
    example=MentionChanged(
        project="udl",
        owner_kind="task",
        owner="66.2",
        note="0b9a1f8e-6a5f-4d1f-9a52-2d0e7f1a3c48",
        run="6f1c2f0e-9d4a-4a37-8c1e-0d2b7a5c9e11",
        name="sonnet",
        state="answered",
    ),
    subject=lambda event: f"@{event.name} {event.state} on {event.owner}",
    source="orch",
)
"""What orch publishes when a mention run changes state (66.2)."""
