"""
---------------
- records.py -
---------------

The orchestrator's records: a Project and a Repo (26.2), a Feature and a Task (26.3), the
Counter that hands out their keys, and the agents that do the work (27.1): an Agent, an
AgentSession and a SessionEvent. Links and notes are 26.4's and 26.5's. Each is a udl record
(udl.db.records), so every database plugin stores it the same way, and the record contract
round-trips its example.

A Project is unique by its name; a Repo by its project and its name together (two projects may
each have a repo called udl), and repos are also looked up by GitHub (`yelrom0/udl`), which is
how a webhook's event finds its repo. A Feature is unique by its project and key, a Task by its
project and key (both as the card says).

The fields are typed with the same aliases orch.models uses, so what a shape refuses a record
refuses too — one rule, in one place.

An agent's hierarchy is a forest, and that is checked where an agent is saved: a manager must be
another agent whose role is manager, and no chain of managers may reach itself. A session's
events are its transcript: history, which db sync copies once it happened.

ProjectRecords, RepoRecords, FeatureRecords, TaskRecords, Counters, AgentRecords and
SessionRecords are the typed way to read and write them: an app holds an AppRecords, and these
sit over it, so nothing here knows about a database.
"""

# System Imports
import hashlib
import logging
from collections.abc import Collection, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal, Self
from uuid import UUID
from weakref import WeakKeyDictionary

# Package Imports
from pydantic import (
    AwareDatetime,
    Field,
    JsonValue,
    NonNegativeInt,
    PositiveInt,
    ValidationInfo,
    field_validator,
    model_validator,
)

from udl.clock import Clock
from udl.config import Duration

# Local Imports
from udl.db.manager import DBManager
from udl.db.models import JsonObject, utcnow
from udl.db.records import Name, Record, RecordQuery, RecordScope, SyncRule
from udl.errors import (
    ConfigError,
    DatabaseError,
    DoesNotExist,
    DuplicateKey,
    InUse,
    NotAllowed,
)
from udl.people.access_changes import notify_access_changed
from udl.people.records import ProjectRole, UserHandle
from udl.plugins.apps.base import AppRecords, watch_records
from udl.plugins.apps.orch import names
from udl.plugins.apps.orch.agents import (
    AgentRole,
    AnAgentEvent,
    ManagerPowers,
    SessionState,
    fallback_problem,
)
from udl.plugins.apps.orch.events import (
    TASK_BLOCKED,
    TASK_CHANGED,
    TaskBlocked,
    TaskChanged,
)
from udl.plugins.apps.orch.guard_runs import GuardResult
from udl.plugins.apps.orch.models import (
    BLOCKED,
    CANCELLED,
    DEFAULT_GUARD_FILES,
    DONE,
    IN_PROGRESS,
    MERGED,
    MOVED,
    OPEN,
    QUEUED,
    UNNAMED_CHAT,
    ActionState,
    ActionWhen,
    BranchName,
    ChatAbout,
    ChatPermissionState,
    CheckedBranchPattern,
    FeatureStatus,
    Gate,
    GatePurpose,
    GateState,
    GitHubAccount,
    GitHubSlug,
    HostName,
    Key,
    LinkKind,
    ManagerVerdict,
    Markdown,
    MarkdownSpec,
    Mention,
    MentionState,
    MergePolicy,
    NoteKind,
    OwnerKind,
    Principal,
    Promotion,
    PullReader,
    PullState,
    QuestionState,
    ReportText,
    Size,
    Spec,
    State,
    Tag,
    TaskKind,
    TestCommand,
    Text,
    Title,
    URLText,
    WaitKind,
    default_repo_guards,
    guards_from_old,
    is_object_dict,
    period_ordered,
)
from udl.plugins.apps.orch.models import (
    Guard as Guard,
)
from udl.plugins.apps.orch.models import (
    GuardValue as GuardValue,
)
from udl.plugins.runners.base import SessionRef, TextDelta

if TYPE_CHECKING:
    from udl.core.service import UDLService


class DecisionKind(StrEnum):
    """A decision a project role may make (32.7)."""

    ANSWER = "answer"
    ASSIGN = "assign"
    MERGE = "merge"
    DONE = "done"
    ACCEPT_PROPOSAL = "accept_proposal"


def _default_decisions() -> dict[DecisionKind, list[ProjectRole]]:
    return {kind: [ProjectRole.MAINTAINER] for kind in DecisionKind}


class Project(Record):
    """A project: a body of work, its repos (Repo) and its merge policy.

    `promotion` names the branches after a repo's base, in order (["rc", "main"]); a project
    whose base is its last branch has none (udl), and its reviewer's merge is its review.
    `rules` is the markdown every agent on this project is given: the ground rules."""

    kind = "orch_project"
    indexed = ("name",)
    unique = (("name",),)
    model_config = {"hide_input_in_errors": True}  # noqa: RUF012

    name: Name
    title: Title
    description: Markdown = ""
    merge: MergePolicy = MergePolicy.HUMAN
    """Who merges a ready PR (O-D3)."""
    promotion: Promotion = Field(default_factory=list)
    """The branches after the repo's base, in order; empty for udl."""
    review_bot: str | None = None
    """The review bot's login (e.g. claude[bot]), whose verdict a ready PR waits on."""
    rules: Markdown = ""
    """The ground rules, as markdown, given to every agent on this project."""
    auto_merge: bool = False
    """Whether a merger merges this project's ready pulls by itself (28.7)."""
    merger: str | None = None
    """The agent that merges them (28.7)."""
    decisions: dict[DecisionKind, list[ProjectRole]] = Field(default_factory=_default_decisions)
    """Which project roles may make each decision (32.7): default maintainers."""
    stack: bool = False
    """Whether a task may start on top of one that is not merged yet (63.4)."""
    guards: dict[Name, Guard] = Field(default_factory=dict)
    """Guards for all its repos; a repo's guard of the same name replaces it."""
    guard_files: list[str] = Field(default_factory=lambda: list(DEFAULT_GUARD_FILES))
    """Files whose change means a branch changes its own guards."""
    run_in: Literal["host", "container"] | None = None
    """Where its guards run by default: the host or a container (None: the host)."""
    image: str | None = None
    """The container image for its guards that run in a container."""
    containerfile: str | None = None
    """A Containerfile path in the repo, for its guards that run in a container."""

    @model_validator(mode="after")
    def _container_default(self) -> Self:
        if self.run_in == "container" and not (self.image or self.containerfile):
            raise ValueError(
                "a project whose guards run in a container needs an image or a containerfile"
            )
        if self.run_in != "container" and (
            self.image is not None or self.containerfile is not None
        ):
            raise ValueError("an image is only for guards that run in a container")
        return self

    @model_validator(mode="after")
    def _fill_decisions(self) -> Self:
        """Every decision has its roles: one left out keeps the default maintainers."""
        for kind in DecisionKind:
            self.decisions.setdefault(kind, [ProjectRole.MAINTAINER])
        return self

    @classmethod
    def example(cls) -> Self:
        return cls(
            name="udl",
            title="udl",
            description="What udl is: the local model server and the work it tracks.",
            merge=MergePolicy.HUMAN,
            review_bot="claude[bot]",
            rules="Never push to main.",
        )


class ProjectMember(Record):
    """A person's role in one orch project (32.7): a workspace record."""

    kind = "orch_project_member"
    indexed = ("project", "user")
    unique = (("project", "user"),)

    project: Name
    user: UserHandle
    role: ProjectRole

    @classmethod
    def example(cls) -> Self:
        return cls(project="udl", user="alice", role=ProjectRole.CONTRIBUTOR)


def _project_member_changed(record: ProjectMember) -> None:
    """Tell waiting streams when a project member's role changes or the member is removed."""
    notify_access_changed(handle=f"user:{record.user}")


watch_records(ProjectMember, _project_member_changed)


class Repo(Record):
    """A repo of a project: its GitHub repository, its account, its base branch, its gate argv,
    its main checkout on each host, and how its task branches are named."""

    kind = "orch_repo"
    indexed = ("project", "name", "github")
    unique = (("project", "name"),)
    model_config = {"hide_input_in_errors": True}  # noqa: RUF012

    project: Name
    name: Name
    github: GitHubSlug
    """owner/repo, as GitHub names it."""
    account: GitHubAccount
    """The github:<name> account udl reaches it through (25.4)."""
    base_branch: BranchName = "main"
    """The branch PRs go into."""
    sign_commits: bool | None = None
    """Whether udl signs the commits it pushes (None: as soon as its account has a signing key)."""
    guards: dict[Name, GuardValue] = Field(default_factory=default_repo_guards)
    """Its guards (62.4): name → Guard, or off; old `gate` and `checks` are read as guards."""
    tests: dict[Name, TestCommand] = Field(default_factory=dict)
    """Named test commands an agent may run (63.7): name → command."""
    gate_cleanup: Gate | None = None
    """An argv run in the worktree after a gate that was stopped (27.12)."""
    checkouts: dict[HostName, str] = Field(default_factory=dict)
    """Host name → the main checkout's path there."""
    branch_pattern: CheckedBranchPattern = "{type}/{key}-{slug}"
    """How its task branches are named (23.1)."""
    run_in: Literal["host", "container"] | None = None
    """Where its guards run by default: the host or a container (None: the project's, else host)."""
    image: str | None = None
    """The container image for its guards that run in a container."""
    containerfile: str | None = None
    """A Containerfile path in the repo, for its guards that run in a container."""

    @model_validator(mode="after")
    def _container_default(self) -> Self:
        if self.run_in == "container" and not (self.image or self.containerfile):
            raise ValueError(
                "a repo whose guards run in a container needs an image or a containerfile"
            )
        if self.run_in != "container" and (
            self.image is not None or self.containerfile is not None
        ):
            raise ValueError("an image is only for guards that run in a container")
        return self

    @model_validator(mode="before")
    @classmethod
    def _read_old_gate_and_checks(cls, value: object) -> object:
        if is_object_dict(value):
            return guards_from_old(value)
        return value

    @classmethod
    def example(cls) -> Self:
        return cls(
            project="udl",
            name="udl",
            github="yelrom0/udl",
            account="github:yelrom0",
            base_branch="main",
            guards={
                "gate": Guard(command=["make", "check"], title="gate", on="push"),
                "unit": Guard(command=["make", "test-unit"], title="unit", on="request"),
            },
            checkouts={"local": "~/Documents/code/udl"},
            branch_pattern="{type}/{key}-{slug}",
        )


class Feature(Record):
    """A feature: a goal with a spec, the top tier (udl's 26.3, or an imported 22)."""

    kind = "orch_feature"
    indexed = ("project", "key", "order")
    unique = (("project", "key"),)

    project: Name
    """The project it belongs to."""
    key: Key
    """Its key within the project (`F-<n>`, or an imported key like `22`)."""
    title: Title
    """What it is, in a line."""
    spec: MarkdownSpec = ""
    """Its spec, as markdown."""
    status: FeatureStatus = "planned"
    """Where it is: its own setting, or what its tasks make it (`FeatureRecords` keeps it in
    step with them unless it is `parked`, which is what a person sets it to by hand)."""
    order: int = 0
    """Where it sits among its project's features."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            project="udl",
            key="26",
            title="Work tracking: projects, features, tasks, links",
            spec="The plan's Phase 26, as its section reads.",
            status="active",
            order=26,
        )


class Task(Record):
    """A task: one piece of a feature that one agent (or one human) does, usually one PR.

    Its `state` is set only by `orch.transitions.move()`: no code path writes it directly."""

    kind = "orch_task"
    indexed = ("project", "feature", "key", "state", "assignee", "position")
    unique = (("project", "key"),)

    project: Name
    """The project it belongs to."""
    feature: Key
    """The feature it is part of (its key)."""
    key: Key
    """Its key within the project (`<feature key>.<n>`, or the key it was given)."""
    title: Title
    """What it is, in a line."""
    spec: MarkdownSpec = ""
    """Its spec, as markdown (its card, when it was imported)."""
    task_kind: TaskKind = "build"
    """What kind of work it is: a build, a person's, or a review's. (Not `kind`: `kind` is the
    record's own name.)"""
    state: State = OPEN
    """Where it is (the Concepts table); set only by move() (orch.transitions)."""
    needs: list[str] = Field(default_factory=list)
    """The tasks that must be done first, by key."""
    repo: str | None = None
    """The repo it is done in (a repo of its project), or None."""
    assignee: str | None = None
    """An agent's name, or `user:<handle>`; None while it is nobody's."""
    position: int | None = None
    """Its place in its assignee's queue."""
    hold: str | None = None
    """Why it is held (built now, merged later), or None."""
    blocked_on: str | None = None
    """The question's key or free text it waits on, while it is blocked."""
    branch: str | None = None
    """The branch it is done on, once it has one."""
    worktree: str | None = None
    """The worktree it is done in, once the dispatcher has made one."""
    stacked_on: str | None = None
    """The task below this one, by key, when its branch is built on that task (63.4)."""
    base_sha: str | None = None
    """The commit this task's branch was made off, when it is stacked on another task (63.4)."""
    updated_by: str = ""
    """Who last moved it (a role, or an agent's name)."""
    size: Size | None = None
    """How big it is (None: not sized yet, which is how a task written before 26.8 reads)."""
    tags: list[Tag] = Field(default_factory=list[Tag])
    """What it is, for finding it again (29.15): lowercase slugs, sorted, without repeats (a set
    in meaning, a list in storage: every database plugin keeps a record as JSON)."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            project="udl",
            feature="26",
            key="26.2",
            title="Projects and repos",
            spec="The plan's 26.2 card.",
            state="merged",
            needs=["26.1"],
            repo="udl",
            tags=["docs", "ui"],
            branch="feat/26.2-projects",
            updated_by="ernie-c",
        )


class Note(Record):
    """A note on a task or a feature (26.5): what was done, a decision, a finding, a review, or
    what udl itself says (a state change, a task moved to another agent's queue).

    Append-only: there is no update, and a correction is another note. Its `owner` is the record
    it is about (a task's or a feature's id), so a note is found by it whatever its key becomes.
    (Its kind is `note_kind`: `kind` is the record's own name.)"""

    kind = "orch_note"
    indexed = ("owner_kind", "owner")

    owner_kind: OwnerKind
    """What it is about: a feature, a task, a question or an action."""
    owner: UUID
    """The id of the record it is about."""
    note_kind: NoteKind = NoteKind.PROGRESS
    """What kind of note it is; `system` is what udl itself writes."""
    text: Markdown
    """What it says, as markdown."""
    author: str = "udl"
    """Who wrote it: an agent's name, `user:<handle>`, or `udl`."""
    at: AwareDatetime = Field(default_factory=utcnow)
    """When it was written."""
    reply_to: UUID | None = None
    """The note this one replies to (same owner; one level deep, 66.1)."""
    mentions: list[Mention] = Field(default_factory=list[Mention])
    """The models this note asks with `@` (a choice, never searched from the text)."""
    asked_by: str = ""
    """Who asked the mentions, when there are any."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            owner_kind=OwnerKind.TASK,
            owner=UUID("6f1c2f0e-9d4a-4a37-8c1e-0d2b7a5c9e11"),
            note_kind=NoteKind.SYSTEM,
            text="Moved to deepseek-b's queue: ernie-c must stop working on it.",
            author="udl",
        )


class AgentReport(Record):
    """A supervisor's summary of what is going on (45.33): immutable once written; its author
    or somebody who may write to its project can delete it."""

    kind = "orch_report"
    indexed = ("project", "at")

    project: Name
    """The project it is about."""
    author: str = ""
    """Who wrote it: an agent's name, or `user:<handle>`."""
    agent: Name | None = None
    """The agent that wrote it, when an agent did."""
    session: UUID | None = None
    """The session the agent wrote it in, when it has one."""
    text: ReportText
    """What it says, as markdown (1 to 16 KiB)."""
    period_from: AwareDatetime | None = None
    """The start of the period it covers."""
    period_to: AwareDatetime | None = None
    """The end of the period it covers."""
    at: AwareDatetime = Field(default_factory=utcnow)
    """When it was written."""

    @model_validator(mode="after")
    def _check_period(self) -> Self:
        period_ordered(self.period_from, self.period_to)
        return self

    @classmethod
    def example(cls) -> Self:
        return cls(
            project="udl",
            author="claude",
            agent="claude",
            session=UUID("7f3a1c2e-9d4a-4a37-8c1e-0d2b7a5c9e11"),
            text="## What is going on\n\nAll quiet on the build.",
            period_from=datetime(2026, 12, 26, 12, 0, tzinfo=UTC),
            period_to=datetime(2026, 12, 26, 12, 30, tzinfo=UTC),
            at=datetime(2026, 12, 26, 12, 30, tzinfo=UTC),
        )


class StateChange(Record):
    """A task's move, kept as history (27.10): where it went, when, and by whom.

    It is written in the same write as the move itself (26.3's `move()` and `save_all`), so a
    task's history is complete — it is what a working time is made of. History, so db sync copies
    it once it happened (`SyncRule.ENDED`). (`from_state` and `to_state`, because `from` is a
    keyword.)"""

    kind = "orch_state_change"
    indexed = ("task", "at")
    sync = SyncRule.ENDED

    task: UUID
    """The task it is of (its id, so a key's changes do not lose it)."""
    from_state: State
    """Where it was."""
    to_state: State
    """Where it went."""
    at: AwareDatetime
    """When it went there."""
    by: str
    """Who moved it: an agent's name, `user:<handle>`, or `udl`."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            task=UUID("6f1c2f0e-9d4a-4a37-8c1e-0d2b7a5c9e11"),
            from_state=QUEUED,
            to_state=IN_PROGRESS,
            at=datetime(2026, 11, 22, 9, 30, tzinfo=UTC),
            by="deepseek-a",
        )


class Wait(Record):
    """A stretch the agent of a task held no turn (27.10): its PR's checks or the review bot were
    pending, or its harness was out of quota. A wait that has not ended is open (`end` is None),
    and `timing` counts it to now."""

    kind = "orch_wait"
    indexed = ("task", "start")
    sync = SyncRule.ENDED

    task: UUID
    """The task whose agent was waiting (its id)."""
    wait_kind: WaitKind
    """Why it waited (not `kind`: a record's `kind` is the name of its kind)."""
    start: AwareDatetime
    """When the wait began."""
    end: AwareDatetime | None = None
    """When it ended (None: still waiting)."""

    def ended(self) -> bool:
        """Whether it has ended: an open wait is this runtime's, not history."""
        return self.end is not None

    @classmethod
    def example(cls) -> Self:
        return cls(
            task=UUID("6f1c2f0e-9d4a-4a37-8c1e-0d2b7a5c9e11"),
            wait_kind="ci",
            start=datetime(2026, 11, 22, 10, 0, tzinfo=UTC),
            end=datetime(2026, 11, 22, 10, 20, tzinfo=UTC),
        )


class Link(Record):
    """A link: a typed pointer from a feature, task, question or action to something else.

    A link is unique on its project, what it hangs on and its URL: two projects that each have
    a task `1.1` each link the same PR as their own, and a feature and a task with the same key
    never share one. It is looked up by its URL (what finds it) and by its owner (what hangs on
    it)."""

    kind = "orch_link"
    indexed = ("project", "owner_kind", "owner", "url")
    unique = (("project", "owner_kind", "owner", "url"),)

    project: Name
    """The project whose work it is a link to (the owner's project)."""
    owner_kind: OwnerKind
    """What it hangs on."""
    owner: str
    """What it hangs on, by key (the task's key, `Q-7`)."""
    link_kind: LinkKind
    """What it points at (not `kind`: a record's `kind` is the name of its kind)."""
    url: URLText
    """The canonical form of the URL (a `udl:` one for an internal kind)."""
    title: Text = ""
    """What it is called, when it has been seen."""
    state: PullState = Field(default_factory=PullState)
    """What is known about it (for a pull: its state, head sha, checks and review)."""
    added_by: Text = ""
    """Who added it (an agent, `user:<handle>`, `scan`, or empty)."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            project="udl",
            owner_kind=OwnerKind.TASK,
            owner="26.2",
            link_kind="pull",
            url="https://github.com/yelrom0/udl/pull/33",
            title="Projects and repos",
            state=PullState(state="merged", checks="pass"),
            added_by="ernie-c",
        )


class HumanAction(Record):
    """Something only a person can do (28.2), as it is stored: what orch.models.Action is.

    Its key is `A-<n>` of its project's counter, and it is unique by it. `after` is the task it
    waits for (it becomes `now` when that one merges, `orch.actions.become_now`), and `task` is
    the task it is about, whose notes its result is written to."""

    kind = "orch_action"
    indexed = ("project", "key", "state", "when", "assignee", "task")
    unique = (("project", "key"),)

    key: Key
    """Its key within the project (`A-<n>`)."""
    project: Name
    """The project it belongs to."""
    title: Title
    """What is to be done, in a line."""
    text: Markdown = ""
    """What it says, as markdown."""
    when: ActionWhen = ActionWhen.NOW
    """When it is due: now, after a task, or later."""
    after: Key | None = None
    """The task it waits for, while `when` is `after`."""
    task: Key | None = None
    """The task it is about, when it is about one."""
    assignee: str | None = None
    """Who it is for: a person (`user:<handle>`), an agent's name, a role (`role:<name>`), a
    group (`group:<name>`), or None for everybody who may write."""
    made_by: str = ""
    """Who made it: an agent's name, or `user:<handle>` (empty: udl itself, or before 45.55)."""
    state: ActionState = ActionState.OPEN
    """Where it is: open, done or dropped."""
    result: Markdown | None = None
    """What came of it: its result, or why it was dropped."""
    task_was: State | None = None
    """The state its task was in when finishing this merged it (45.45: what an undo goes back
    to), or None when it moved no task."""
    task_was_of: str | None = None
    """Who that task was assigned to then."""
    task_waited_on: str | None = None
    """What that task waited on then, when it was blocked."""
    made_due: list[Key] = Field(default_factory=list[Key])
    """The to-dos that waited `after` that task, and became `now` as it was merged: an undo lets
    them wait again."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            project="udl",
            key="A-1",
            title="Send the OpenRouter key to Liively",
            text="The one from 1Password, for the AI providers.",
            assignee="user:claude",
        )


class HostIssue(Record):
    """Something wrong with a host (27.13), as it is stored: one per host and kind while it
    lasts, closed when a check finds it gone.

    Its `kind` is the record's, so what is wrong is `issue` (the `HealthKind` it is). A record
    is looked up by its host and its issue, which is what keeps one check from opening a second
    one; `action` is the human action a person reads about it, when `on_breach` says to tell."""

    kind = "orch_host_issue"
    indexed = ("host", "issue", "closed_at", "action")

    host: Name
    """The host it is on."""
    issue: str
    """What is wrong: a `HealthKind`'s value (`memory`, `disk`, `btrfs_unallocated` …)."""
    detail: str = ""
    """The numbers, in a line."""
    hint: str = ""
    """What a person can do about it."""
    project: Name | None = None
    """The project the action for it is in, when one was raised."""
    action: Key | None = None
    """The human action a person reads about it (`A-<n>`), while it is open."""
    closed_at: AwareDatetime | None = None
    """When a check found it gone (None: it is still there)."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            host="jeff-wiggle",
            issue="btrfs_unallocated",
            detail="/home/yelrom0 has 0 B unallocated",
            hint="A data balance frees it: `sudo btrfs balance start -dusage=10 /home/yelrom0`.",
        )


class Question(Record):
    """Something an agent cannot answer itself (28.1), as it is stored: what orch.models.Question
    is.

    Its key is `Q-<n>` of its project's counter, and it is unique by it. `to` is who it is asked
    of (an address, orch.addressing), and `task` is the task it was asked in, which a blocking
    question moves to `blocked` (its `blocked_on` is the question's key) until it is answered or
    closed. Its thread is its `Message`s."""

    kind = "orch_question"
    indexed = ("project", "key", "state", "to", "task")
    unique = (("project", "key"),)

    key: Key
    """Its key within the project (`Q-<n>`)."""
    project: Name
    """The project it belongs to."""
    asked_by: str = ""
    """Who asked it: an agent's name, or `user:<handle>`."""
    to: str = "humans"
    """Who it is asked of: `humans`, a person (`user:<handle>`), an agent's name, a role
    (`role:<name>`) or a group (`group:<name>`)."""
    title: Title
    """What it is, in a line."""
    text: Markdown = ""
    """What it says, as markdown."""
    options: list[str] = Field(default_factory=list[str])
    """The answers it offers, when it offers any."""
    blocking: bool = False
    """Whether the task it was asked in waits for the answer."""
    task: Key | None = None
    """The task it was asked in (a blocking one moves it to `blocked`)."""
    state: QuestionState = QuestionState.OPEN
    """Where it is: open, answered or closed."""
    answer: Markdown | None = None
    """The answer, once there is one."""
    answered_by: str | None = None
    """Who answered it: an agent's name, or `user:<handle>`."""
    outcome: Markdown | None = None
    """What was done about it, when it is closed without an answer."""
    escalated: bool = False
    """Whether it was passed up from the agent it was asked of."""
    delivered: bool = False
    """Whether its answer has been told to the agent that asked (28.1: an answer is delivered
    into a session once, not on every prompt and not again into the next session)."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            project="udl",
            key="Q-1",
            asked_by="deepseek-b",
            to="humans",
            title="Which repo is 28.1 in?",
            text="`udl` has two repos, and the card names neither.",
            task="28.1",
            blocking=True,
        )


class Message(Record):
    """One thing said on a question (28.1): the question's own text first, then a follow-up from
    either side.

    It is history — appended, never replaced — and `question` is the question's id, so a thread
    is found by it whatever its key becomes."""

    kind = "orch_message"
    indexed = ("question",)

    question: UUID
    """The id of the question it is said on."""
    text: Markdown
    """What it says, as markdown."""
    author: str = ""
    """Who said it: an agent's name, `user:<handle>`, or `udl`."""
    at: AwareDatetime = Field(default_factory=utcnow)
    """When it was said."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            question=UUID("6f1c2f0e-9d4a-4a37-8c1e-0d2b7a5c9e11"),
            text="`udl` has two repos, and the card names neither.",
            author="deepseek-b",
        )


class Counter(Record):
    """One number a counter handed out: the compare-and-set claim of a key (`F-`, `Q-`, `A-`).

    Each claim is a record of its own and its number is part of its unique key, so the
    database's own uniqueness is the lock: two callers that read the same last number both try
    to store the next one, and the one that loses is told (DuplicateKey) and reads again. Two
    callers therefore never get the same number, also between udls on one database."""

    kind = "orch_counter"
    indexed = ("project", "prefix", "last")
    unique = (("project", "prefix", "last"),)

    project: Name
    """The project the numbers belong to."""
    prefix: str
    """What is counted (`F-` for features, `<feature key>.` for a feature's tasks)."""
    last: int = 0
    """The number this claim handed out."""

    @classmethod
    def example(cls) -> Self:
        return cls(project="udl", prefix="F-", last=26)


class NameRewrite(Record):
    """The mark that orch has rewritten stored person names to `user:<handle>` (32.8).

    One record of this kind in a database means the rewrite ran through, so later starts read
    nothing. It is a kind of its own, not a counter of a project: deleting a project called
    `udl` must not take it away."""

    kind = "orch_name_rewrite"
    indexed = ("mark",)
    unique = (("mark",),)

    mark: str = "names"
    """What was rewritten (there is one mark, `names`)."""

    @classmethod
    def example(cls) -> Self:
        return cls()


_rewritten: WeakKeyDictionary[DBManager, bool] = WeakKeyDictionary()
"""Databases whose `NameRewrite` mark has been seen (only a True is cached; a database's entry
goes when it does)."""


async def is_rewritten(records: AppRecords) -> bool:
    """Whether the rewrite has run through in `records`' database."""
    if _rewritten.get(records.db) is True:
        return True
    found = await records.list(NameRewrite, RecordQuery(limit=1))
    if found:
        _rewritten[records.db] = True
        return True
    return False


async def matching_values(records: AppRecords, wanted: str) -> list[str]:
    """The stored spellings that match input `wanted`: the new spelling, and the old one while
    the rewrite has not run through."""
    normalized = names.normalize(wanted)
    if not names.is_person(normalized) or await is_rewritten(records):
        return [normalized]
    handle = names.handle(normalized) or ""
    legacy = f"{names.LEGACY_PREFIX}{handle}"
    return [normalized, legacy] if legacy != normalized else [normalized]


class Agent(Record):
    """An agent, as it is stored: what orch.agents.Agent is (one shape, one place for its rules).

    It is unique by its name. A manager must be another agent whose role is manager, and a
    manager chain may not reach itself (AgentRecords checks both, since they are facts about the
    others)."""

    kind = "orch_agent"
    indexed = ("name", "role", "manager", "owner", "made_by")
    unique = (("name",),)

    name: Name
    made_by: Name | None = None
    """The agent or person that made it (None: made before 62.14, or by udl itself)."""
    owner: Name | None = None
    """The handle of the user who owns it (None: the server's owner)."""
    title: Title
    runner: Name

    @field_validator("owner", mode="before")
    @classmethod
    def _owner_or_none(cls, value: object) -> object:
        return None if value == "" else value

    runner_options: JsonObject = Field(default_factory=dict)
    model: str = ""
    fallbacks: list[str] = Field(default_factory=list[str])
    """Other models to try, in order, when this one is out of quota or gone (44.1)."""
    fallback_after: Duration = timedelta(minutes=10)
    """How long a limit may be before another model is tried (44.1): a shorter one waits."""
    fallback_retry: Duration = timedelta(hours=1)
    """How long an outage lasts when the harness gave no time (44.1)."""
    host: HostName = "local"
    role: AgentRole = AgentRole.IMPLEMENTER
    access: list[str] | None = None
    """The built-in or custom access roles it holds (57.4); None: read from `role` and
    `manages` (an empty list gives nothing)."""
    manager: Name | None = None
    manages: ManagerPowers = Field(default_factory=ManagerPowers)
    projects: list[Name] = Field(default_factory=list)
    brief: Markdown = ""
    max_nudges: PositiveInt = 3
    max_open_tasks: int = Field(default=3, ge=1, le=10)
    """How many tasks it may have in progress at once (63.3): more wait on its queue."""
    enabled: bool = True
    paused: bool = False
    offline: bool = False
    """Whether its host could not be reached: what a failed `check_host` sets, so no session is
    started there until it answers again (27.7)."""

    def access_roles(self) -> tuple[str, ...]:
        """The access roles it holds (57.4): its `access` list, or the built-in roles its old
        `role` and `manages` give it. An unknown or empty role gives nothing, never a default."""
        if self.access is not None:
            return tuple(self.access)
        from udl.people.permissions import agent_access_roles

        powers = tuple(
            power
            for power in ("assign", "answer", "review", "plan", "agents")
            if getattr(self.manages, power)
        )
        return agent_access_roles(str(self.role), powers)

    def powers(self) -> ManagerPowers:
        """The manager powers its built-in access roles give (57.4), agreeing with `manages`."""
        from udl.people.permissions import workspace_statements
        from udl.plugins.apps.orch.agents import powers_for_statements

        return powers_for_statements(
            [statement for name in self.access_roles() for statement in workspace_statements(name)]
        )

    last_news: str = ""
    """What a manager was last told about its reports (27.8): the same news again is no turn."""
    last_merge_news: str = ""
    """What a merger was last told about its ready pulls (28.7): the same list again is no turn
    (kept apart from `last_news`, so a manager's quiet tick does not wipe it)."""

    @model_validator(mode="after")
    def _fallbacks_are_models(self) -> Agent:
        problem = fallback_problem(self.model, self.fallbacks)
        if problem is not None:
            raise ValueError(problem)
        return self

    @field_validator("fallback_after", "fallback_retry")
    @classmethod
    def _positive_fallback_duration(cls, value: timedelta, info: ValidationInfo) -> timedelta:
        if value <= timedelta(0):
            raise ValueError(f"{info.field_name} must be greater than zero")
        return value

    @classmethod
    def example(cls) -> Self:
        return cls(
            name="deepseek-b",
            owner="alice",
            title="deepseek-b",
            runner="opencode",
            runner_options={"args": ["--model", "deepseek-v4"]},
            model="deepseek-v4",
            host="local",
            role=AgentRole.IMPLEMENTER,
            manager="claude",
            manages=ManagerPowers(),
            projects=["udl"],
            brief="Build the task on your queue, test-first.",
            max_nudges=3,
            max_open_tasks=3,
            enabled=True,
            paused=False,
        )


class AgentSession(Record):
    """A session an agent is in, as it is stored: one runtime's own (a session belongs to the udl
    that started it, on its host), so it is not synced; its transcript (SessionEvent) is."""

    kind = "orch_agent_session"
    indexed = ("agent", "task", "state", "model", "switched_from")
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER

    agent: Name
    project: str = ""
    """The project its task is in (its key is only unique within one)."""
    task: str = ""
    ref: SessionRef
    state: SessionState = SessionState.STARTING
    turns: NonNegativeInt = 0
    nudges: NonNegativeInt = 0
    failures: NonNegativeInt = 0
    """How many turns in a row failed (the dispatcher retries three times, 27.7)."""
    limited_until: AwareDatetime | None = None
    limits: NonNegativeInt = 0
    """How many times its runner limited it (a limited turn is not a turn, so this is what tells
    one limit from the next, 27.7)."""
    model: str = ""
    """What model this session was started with (44.1)."""
    switched_from: str = ""
    """The model this session took over from, when it switched (44.1)."""
    switched_at: AwareDatetime | None = None
    """When it switched (the clock's time, 44.1)."""
    tokens_in: NonNegativeInt = 0
    tokens_out: NonNegativeInt = 0
    cost: Decimal | None = None
    last_text: str = ""
    """What the last turn was told, so the same news is not told twice (27.7)."""
    last_error: str = ""
    """Why its last turn failed, as its runner said (what a retry reports, 27.7)."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            agent="deepseek-b",
            task="27.1",
            ref=SessionRef(runner="opencode", id="ses_7f3a", cwd="/work/udl", host="local"),
            state=SessionState.RUNNING,
            turns=2,
            nudges=0,
            limited_until=None,
            tokens_in=1200,
            tokens_out=340,
            cost=Decimal("0.03"),
            last_text="Tests first: the record contract covers the three kinds.",
        )


class GateJob(Record):
    """A gate job (63.1): one run of a repo's gate for a task's push or check, kept by the
    runtime that runs it (a job belongs to one udl, on its host), so it is not synced. One job
    of a task that has not ended at a time."""

    kind = "orch_gate_job"
    indexed = ("project", "task", "host", "state", "purpose")
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER

    project: Name
    """The project the task is in."""
    task: Key
    """The task whose gate this is."""
    agent: Name
    """The agent whose push or check it is."""
    host: HostName
    """The host whose lane runs it."""
    purpose: GatePurpose = GatePurpose.PUSH
    """Whether it is a push's gate or a named check (63.2)."""
    check: str = "gate"
    """The gate, or the name of a check from 63.2."""
    sha: str = ""
    """The commit the job runs on."""
    origin_sha: str = ""
    """Origin's tip of the branch when we looked ("" when it is not there yet)."""
    base: str = ""
    """The commit the branch was built on when the job was queued (63.2)."""
    state: GateState = GateState.WAITING
    """Where it is."""
    title: str = ""
    """The pull's title (empty for a check)."""
    body: Markdown = ""
    """The pull's body (empty for a check)."""
    queued_at: AwareDatetime
    """When it was queued."""
    started_at: AwareDatetime | None = None
    """When it began running (None: still waiting)."""
    ended_at: AwareDatetime | None = None
    """When it ended (None: still waiting or running)."""
    exit_code: int | None = None
    """The gate's exit code, when it ran to one."""
    output: str = ""
    """The end of what it printed, through the service's secret masker."""
    why: str = ""
    """Why it ended as it did (a failure's words, a stop's reason, why it is void)."""
    pull: str = ""
    """The pull request's URL, when the push opened or updated one."""
    attempts: NonNegativeInt = 0
    """How many times it has started (a restart while running gives it back once)."""
    told: bool = False
    """Whether its result has been told to the agent's session."""
    unit: str = ""
    """The unit udl made for it (empty: made from the record)."""
    invocation: str = ""
    """The unit's InvocationID when it started (another or none means the run is over)."""
    args: list[str] = Field(default_factory=list[str])
    """The arguments of a test run (63.7)."""
    minutes: int = 10
    """How long it may run before the reaper ends it (63.7)."""
    waited: bool = True
    """Whether the call that waited for it is still there (63.7)."""
    waited_at: AwareDatetime | None = None
    """When its waiter last said it was still waiting (63.7)."""
    guards: list[GuardResult] = Field(default_factory=list[GuardResult])
    """The guards a push ran or is running, in plan order (empty: a job from before 62.4)."""
    guard_files: list[str] = Field(default_factory=list[str])
    """The project's guard files this push changed."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            project="udl",
            task="27.1",
            agent="deepseek-b",
            host="local",
            purpose=GatePurpose.PUSH,
            check="gate",
            sha="0123456789abcdef0123456789abcdef01234567",
            origin_sha="fedcba9876543210fedcba9876543210fedcba98",
            base="1111111111111111111111111111111111111111",
            state=GateState.PASSED,
            title="It",
            body="What it says.",
            queued_at=datetime(2026, 11, 22, 10, 0, tzinfo=UTC),
            started_at=datetime(2026, 11, 22, 10, 0, 1, tzinfo=UTC),
            ended_at=datetime(2026, 11, 22, 10, 2, tzinfo=UTC),
            exit_code=0,
            output="ok",
            why="",
            pull="https://github.com/yelrom0/udl/pull/7",
            attempts=1,
            told=False,
        )


class ModelOutage(Record):
    """A model this agent cannot use for now (44.1): a live outage keeps it out of `choose`,
    and an expired one is ignored. Unique on the agent and model, so a new outage replaces it."""

    kind = "orch_model_outage"
    indexed = ("agent", "model")
    unique = (("agent", "model"),)

    agent: Name
    """The agent it is of."""
    model: str
    """The model that is out."""
    until: AwareDatetime
    """When it may be used again."""
    why: str = ""
    """What the harness said was wrong."""
    since: AwareDatetime
    """When the outage began."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            agent="deepseek-b",
            model="openrouter/deepseek/deepseek-v4.1-flash:free",
            until=utcnow() + timedelta(hours=1),
            why="model not found",
            since=utcnow(),
        )


class SessionEvent(Record):
    """One thing that happened in a session, as its runner said it: the transcript.

    It is history (a session's live view and, afterwards, its transcript), kept as long as
    `[apps.orch] session_days` says, and what db sync copies of it is the events that happened."""

    kind = "orch_session_event"
    indexed = ("agent", "session")
    scope = RecordScope.RUNTIME
    sync = SyncRule.ENDED

    agent: Name
    """The agent whose session it happened in."""
    session: UUID
    """The session (AgentSession.id)."""
    turn: NonNegativeInt = 0
    """The turn it happened in (0: before the first one)."""
    event: AnAgentEvent
    """What happened (its `kind` says which of the runner's events it is)."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            agent="deepseek-b",
            session=UUID("0b9a1f8e-6a5f-4d1f-9a52-2d0e7f1a3c48"),
            turn=2,
            event=TextDelta(text="The tests fail for the right reason; now the records."),
        )


def hash_token(token: str) -> str:
    """The SHA-256 of a token (hex): what an AgentToken keeps, so the token itself is never
    stored outside udl's secret store."""
    return hashlib.sha256(token.encode()).hexdigest()


class AgentToken(Record):
    """A token an agent calls udl with (27.2), as it is stored: its SHA-256, never the token
    itself (that is in udl's secret store, at apps/orch/agents/<name>/token).

    It is unique by its hash, so a token is found by hashing the one presented, and issuing one
    for an agent replaces the one it had (rotating)."""

    kind = "orch_agent_token"
    indexed = ("agent", "hash")
    unique = (("hash",),)

    agent: Name
    """The agent it belongs to."""
    hash: str
    """The SHA-256 of the token (hex)."""
    # (created_at is the record's own: when it was issued.)
    last_used_at: datetime | None = None
    """When it was last used, if it has been."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            agent="deepseek-a",
            hash=hashlib.sha256(b"udl_agent_example").hexdigest(),
            last_used_at=None,
        )


class MentionRun(Record):
    """One model asked by a note, and where its answer is (66.2): queued, answering, answered,
    failed or stopped. Its token is its own, read-only on the project."""

    kind = "orch_mention_run"
    indexed = (
        "note",
        "asked_by",
        "owner",
        "state",
        "project",
        "owner_kind",
        "ended_at",
        "model_key",
    )
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER

    project: Name
    """The project the note is on."""
    note: UUID
    """The note that asked."""
    owner_kind: OwnerKind
    """What the note is about."""
    owner: UUID
    """The id of the item the note is on."""
    owner_key: str
    """The key of the item the note is on."""
    model: Mention
    """The model asked."""
    model_key: str = ""
    """The model as `provider/name` for finding its runs, filled from `model`."""
    name: str = ""
    """The short name `@` used."""
    state: MentionState = MentionState.WAITING
    """Where its answer is."""
    asked_by: str = ""
    """Who wrote the note."""
    started_at: AwareDatetime = Field(default_factory=utcnow)
    """When it was first queued."""
    answered_at: AwareDatetime | None = None
    """When it answered."""
    ended_at: AwareDatetime | None = None
    """When it ended, however it ended."""
    error: str = ""
    """Why it failed, when it did."""
    answer_note: UUID | None = None
    """The reply it wrote."""
    seen_at: AwareDatetime | None = None
    """When the person it answered saw it in their inbox."""
    tokens_in: int | None = None
    """Tokens given to the model, when it says."""
    tokens_out: int | None = None
    """Tokens the model wrote, when it says."""
    cost_usd: Decimal | None = None
    """What it cost, when the provider says."""
    reply_to: UUID | None = None
    """The note this answer replies to (the asking note, or its thread's root)."""
    workspace: str | None = None
    """The workspace it runs in, for its token's principal."""

    @model_validator(mode="after")
    def _model_key_from_model(self) -> Self:
        self.model_key = (
            f"{self.model.provider}/{self.model.model}" if self.model.provider else self.model.model
        )
        return self

    @classmethod
    def example(cls) -> Self:
        return cls(
            project="udl",
            note=UUID("6f1c2f0e-9d4a-4a37-8c1e-0d2b7a5c9e11"),
            owner_kind=OwnerKind.TASK,
            owner=UUID("6f1c2f0e-9d4a-4a37-8c1e-0d2b7a5c9e12"),
            owner_key="66.2",
            model=Mention(provider="openrouter", host="openrouter", model="sonnet"),
            name="sonnet",
            asked_by="user:claude",
        )


class MentionToken(Record):
    """A mention run's own token (66.2): its SHA-256, never the token itself, read-only on the
    project for as long as the run answers."""

    kind = "orch_mention_token"
    indexed = ("run", "hash")
    unique = (("hash",),)
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER

    run: UUID
    """The run it is for."""
    owner: str
    """Who asked, so the token says whose it is."""
    hash: str
    """The SHA-256 of the token (hex)."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            run=UUID("6f1c2f0e-9d4a-4a37-8c1e-0d2b7a5c9e11"),
            owner="user:claude",
            hash=hashlib.sha256(b"udl_mention_example").hexdigest(),
        )


class Chat(Record):
    """A chat a person has with their own harness (27.11), as it is stored: their harness, in
    their folder, with the options they chose — not an agent's session, and not a task's.

    It is the person's, so only they (or a token issued for this chat) read it. Its transcript is
    the `SessionEvent`s of its session, as an agent's is, so the live view and the transcript are
    the same code. `permission_mode` is what the person asked for: `manual` is what makes a
    harness that can ask stop and ask udl."""

    kind = "orch_chat"
    indexed = ("owner", "state", "model", "provider")
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER

    owner: str
    """Who it is: `user:<handle>` (a person, as questions and actions name them)."""
    runner: Name
    """The harness it is in (`claude-code`)."""
    provider: str = ""
    """The AI provider it uses instead of a harness (66.3; empty for a harness)."""
    about: ChatAbout | None = None
    """What the chat belongs to (66.3): its item, note and quoted text."""
    model: str = ""
    """The model it was asked for (the harness's own default when empty)."""
    permission_mode: str = "manual"
    """The harness's permission mode (27.11: `manual` for a chat that may ask)."""
    host: HostName = "local"
    """The host its harness runs on."""
    directory: str = ""
    """The folder it works in."""
    temporary: bool = False
    """Whether `directory` is an empty folder udl made for this chat, removed with it (66.3)."""
    ref: SessionRef | None = None
    """Its harness's session, once it has started one."""
    state: SessionState = SessionState.STARTING
    """Where it is: starting, running, idle (it answered and waits), failed or ended."""
    title: Title = UNNAMED_CHAT
    """What it is about, in a line (what the person said first, until they say otherwise)."""
    turns: NonNegativeInt = 0
    """How many turns it has had."""
    tokens_in: NonNegativeInt = 0
    tokens_out: NonNegativeInt = 0
    cost: Decimal | None = None
    last_error: str = ""
    """Why its last turn failed, as its harness said (a chat that dies says so)."""
    last_text: str = ""
    """What its harness last said (what a list shows, and what a turn's answer is)."""
    pending: list[str] = Field(default_factory=list[str])
    """What the person said while a turn was running: each one is the next turn, in order
    (27.11: a chat takes one turn at a time)."""
    pending_drafts: list[str] = Field(default_factory=list[str])
    """The draft each queued turn was sent with, in the same order (66.3)."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            owner="user:claude",
            runner="claude-code",
            model="opus",
            permission_mode="manual",
            host="local",
            directory="/home/me/udl",
            ref=SessionRef(
                runner="claude-code",
                id="5b0e1c7a-4d4a-4f0e-9b2a-6f8d3c2e1a90",
                cwd="/home/me/udl",
                host="local",
            ),
            state=SessionState.IDLE,
            title="Why does the queue say 26.3 is ready?",
            turns=1,
            tokens_in=1200,
            tokens_out=300,
            cost=Decimal("0.0312"),
            last_text="It is ready because its pull's checks passed.",
        )


class ChatPermission(Record):
    """A permission a chat's harness asked for (27.11), as it is stored: what it wants to run,
    and what the person said.

    It is the chat's own, and it is answered by the person the chat is (or by the token that was
    issued for that chat). While it is pending, the harness's turn waits for it."""

    kind = "orch_chat_permission"
    indexed = ("chat", "state")
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER

    chat: UUID
    """The chat it was asked in."""
    owner: str = ""
    """Whose chat it is (`user:<handle>`): who is told that it waits (45.57)."""
    tool: str
    """The tool the harness wants to use (`Bash`, `Edit`, …)."""
    input: JsonObject = Field(default_factory=dict)
    """What it wants to use it on, as the harness asked."""
    state: ChatPermissionState = ChatPermissionState.PENDING
    """Where it is: waiting for the person, allowed, or denied."""
    message: Markdown = ""
    """Why it was denied, when the person said why."""

    allowed_for_chat: bool = False
    """Whether the person allowed this tool for the rest of the chat, not this call only."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            chat=UUID("0b9a1f8e-6a5f-4d1f-9a52-2d0e7f1a3c48"),
            tool="Bash",
            input={"command": "uv run pytest tests/unit -q"},
            state=ChatPermissionState.PENDING,
        )


class ChatToken(Record):
    """A token a chat's own client calls udl with (27.11), as it is stored: its SHA-256, never the
    token itself (that is in udl's secret store, at apps/orch/chats/<id>/token).

    It reaches one chat and nothing else: it reads that chat, sends it turns, answers its
    permissions and stops it. It is unique by its hash, so a token is found by hashing the one
    presented."""

    kind = "orch_chat_token"
    indexed = ("chat", "hash")
    unique = (("hash",),)

    chat: UUID
    """The chat it is for."""
    owner: str
    """Who the chat is (`user:<handle>`), so a chat's token says whose it is."""
    hash: str
    """The SHA-256 of the token (hex)."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            chat=UUID("0b9a1f8e-6a5f-4d1f-9a52-2d0e7f1a3c48"),
            owner="user:claude",
            hash=hashlib.sha256(b"udl_chat_example").hexdigest(),
        )


SCANNED: Final = "scan"
"""What a link's `added_by` says when a save's scan added it (not a person or an agent)."""

log = logging.getLogger(__name__)
"""Where a scan that could not read a text says so (it never breaks the save)."""


async def scan_links(
    records: AppRecords, project: str, owner_kind: OwnerKind, owner: str, text: str
) -> None:
    """Store the links a text makes (a GitHub URL, a task key in backticks), as links of
    `project`/`owner_kind`/`owner`, and drop the ones the text no longer has.

    A scan is a save's helper: it never breaks the save (a text with a URL udl cannot parse is
    saved, and the scan says so in the log), so a task's spec is never refused for a link's
    sake."""
    from udl.plugins.apps.orch.links import links_in

    try:
        wanted = {link.url: link for link in links_in(text, project=project)}
    except ValueError as error:  # (a URL that is not one: udl's own parser refusing it)
        log.warning("orch could not scan %s %s: %s", owner_kind, owner, error)
        return
    links = LinkRecords(records)
    for link in await links.for_owner(project, owner_kind, owner):
        if link.added_by == SCANNED and link.url not in wanted:
            await links.delete(link)
    for url, link in wanted.items():
        if any(found.url == url for found in await links.for_owner(project, owner_kind, owner)):
            continue
        await links.add(
            project=project,
            owner_kind=owner_kind,
            owner=owner,
            kind=link.link_kind,
            url=url,
            added_by=SCANNED,
        )


class ProjectRecords:
    """Where orch keeps its projects: over an app's records (udl.db.records), so they are
    stored as any other record is."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    @property
    def records(self) -> AppRecords:
        """The records the projects are kept in (what a RepoRecords is made over too)."""
        return self._records

    async def require(self, name: str) -> Project:
        """The project called `name`, or DoesNotExist (what saving a repo of it needs)."""
        found = await self.project(name)
        if found is None:
            raise DoesNotExist(f"There is no project called {name!r}")
        return found

    async def save_project(self, project: Project) -> Project:
        """Store `project` (by its id, so storing one again replaces it). Raises DuplicateKey
        for another project with the same name."""
        return await self._records.save(project)

    async def project(self, name: str) -> Project | None:
        """The project called `name`, or None when there is none."""
        found = await self._records.list(Project, RecordQuery(where={"name": name}))
        return found[0] if found else None

    async def projects(self) -> list[Project]:
        """Every project, by name."""
        return sorted(await self._records.list(Project, RecordQuery()), key=lambda p: p.name)

    async def delete_project(self, name: str) -> bool:
        """Delete the project called `name` and everything of it: its repos, features, tasks,
        their notes and the counters its keys came from. Returns whether there was one."""
        project = await self.project(name)
        if project is None:
            return False
        await _delete_actions(self._records, name)
        await _delete_questions(self._records, name)
        for kind in (Repo, Feature, Task, Counter):
            for record in await self._records.list(kind, RecordQuery(where={"project": name})):
                if isinstance(record, Task):
                    await _delete_notes(self._records, "task", record.id)
                    await _delete_links(self._records, record.project, "task", record.key)
                elif isinstance(record, Feature):
                    await _delete_notes(self._records, "feature", record.id)
                    await _delete_links(self._records, record.project, "feature", record.key)
                await self._records.delete(kind, record.id)
        return await self._records.delete(Project, project.id)


class RepoRecords:
    """Where orch keeps a project's repos: looked up by project and name, and by GitHub."""

    def __init__(self, records: AppRecords, projects: ProjectRecords | None = None) -> None:
        self._records = records
        self._projects = projects if projects is not None else ProjectRecords(records)

    async def save_repo(self, repo: Repo) -> Repo:
        """Store `repo` (by its id, so storing one again replaces it). Raises DoesNotExist when
        its project is not there, and DuplicateKey when the project already has a repo of that
        name."""
        await self._projects.require(repo.project)
        return await self._records.save(repo)

    async def repo(self, project: str, name: str) -> Repo | None:
        """The repo called `name` of `project`, or None when there is none."""
        found = await self._records.list(
            Repo, RecordQuery(where={"project": project, "name": name})
        )
        return found[0] if found else None

    async def repos(self, project: str) -> list[Repo]:
        """Every repo of `project`, by name."""
        found = await self._records.list(Repo, RecordQuery(where={"project": project}))
        return sorted(found, key=lambda repo: repo.name)

    async def repos_for(self, github: str) -> list[Repo]:
        """Every repo that is the GitHub repository `github` (owner/repo), by project then name."""
        found = await self._records.list(Repo, RecordQuery(where={"github": github}))
        return sorted(found, key=lambda repo: (repo.project, repo.name))

    async def delete_repo(self, project: str, name: str) -> bool:
        """Delete the repo called `name` of `project`. Returns whether there was one."""
        repo = await self.repo(project, name)
        return repo is not None and await self._records.delete(Repo, repo.id)

    async def account_for(self, project: str, github: str, *, service: UDLService) -> str | None:
        """The account of `project`'s repo whose GitHub is `github` (owner/repo, ignoring case),
        when that account is connected; otherwise None."""
        wanted = github.lower()
        repo = next(
            (one for one in await self.repos(project) if one.github.lower() == wanted), None
        )
        return None if repo is None else await self.account_of(repo, service=service)

    async def account_of(self, repo: Repo, *, service: UDLService) -> str | None:
        """The account of `repo`, when it is connected; otherwise None."""
        from udl.integrations.accounts import AccountRef

        ref = AccountRef.parse(repo.account)
        found = await service.accounts.find(ref.integration, ref.name)
        if found is None or found.connected_at is None:
            return None
        return repo.account


def choose_pull(links: Sequence[Link]) -> Link | None:
    """The pull that counts among `links` (63.4): an open one before a merged one before a
    closed one, and of those the newest by `created_at`, then by id; None when there is none."""
    found = [one for one in links if one.link_kind == "pull"]
    if not found:
        return None
    rank = {"open": 0, "merged": 1, "closed": 2}
    return max(
        found,
        key=lambda one: (-rank.get(one.state.state, 3), one.created_at, str(one.id)),
    )


class LinkRecords:
    """Where orch keeps its links: looked up by owner (what hangs on them) and by URL (what
    finds them), both ways.

    An owner is a project, what it hangs on (`owner_kind`) and its key together: two projects
    that each have a task `1.1` each link a PR of their own, and `for_owner`/`delete_for` touch
    only the one project's and the one kind's links."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    @property
    def records(self) -> AppRecords:
        """The records the links are kept in."""
        return self._records

    async def add(
        self,
        *,
        project: str,
        owner_kind: OwnerKind,
        owner: str,
        kind: LinkKind,
        url: str,
        title: str = "",
        state: PullState | None = None,
        added_by: str = "",
    ) -> Link:
        """Store a link to `url` on `project`/`owner_kind`/`owner` (canonicalised first), or
        give the stored one when it is there already (one URL, one link). Raises ValueError when
        the URL is not one the kind can point at."""
        from udl.plugins.apps.orch.links import canonical, is_github

        clean = canonical(url)
        if not clean.strip():
            raise ValueError("A link needs a URL")
        if kind in ("pull", "issue", "commit", "branch", "ci_run") and not is_github(clean):
            raise ValueError(f"A {kind} link needs a GitHub URL (not {url!r})")
        if kind == "url" and not clean.startswith(("http://", "https://", "udl:")):
            raise ValueError(f"A url link needs a URL (not {url!r})")
        for found in await self.by_url(clean):
            if (found.project, found.owner_kind, found.owner) == (project, owner_kind, owner):
                return found
        return await self._records.save(
            Link(
                project=project,
                owner_kind=owner_kind,
                owner=owner,
                link_kind=kind,
                url=clean,
                title=title,
                state=state or PullState(),
                added_by=added_by,
            )
        )

    async def get(self, link_id: UUID) -> Link | None:
        """The link with that id, or None when there is none."""
        return await self._records.get(Link, link_id)

    async def by_url(self, url: str) -> list[Link]:
        """Every link to `url` (canonicalised), by owner."""
        from udl.plugins.apps.orch.links import canonical

        found = await self._records.list(Link, RecordQuery(where={"url": canonical(url)}))
        return sorted(found, key=lambda link: (link.project, link.owner_kind, link.owner))

    async def for_url(self, url: str) -> list[Link]:
        """Every link to `url`, however it was written (canonicalised first)."""
        return await self.by_url(url)

    async def head_of(self, project: str, key: str) -> str | None:
        """The head a task's pull last had: the newest pull link of `key` that has one, or None
        when it has no pull udl knows (27.5's pushes, read by 27.8's reviews)."""
        found = [
            one
            for one in await self.for_owner(project, OwnerKind.TASK, key)
            if one.link_kind == "pull" and one.state.head_sha
        ]
        if not found:
            return None
        newest = max(found, key=lambda one: (one.updated_at, str(one.id)))
        return newest.state.head_sha

    async def for_owner(self, project: str, owner_kind: OwnerKind, owner: str) -> list[Link]:
        """Every link hanging on `project`/`owner_kind`/`owner`, by URL."""
        found = await self._records.list(
            Link,
            RecordQuery(where={"project": project, "owner_kind": owner_kind.value, "owner": owner}),
        )
        return sorted(found, key=lambda link: link.url)

    async def for_project(self, project: str) -> list[Link]:
        """Every link of `project`, by URL (45.15: one read for the whole merge list)."""
        found = await self._records.list(Link, RecordQuery(where={"project": project}))
        return sorted(found, key=lambda link: link.url)

    async def pull_of(self, project: str, key: str) -> Link | None:
        """The pull of task `key` that counts: an open one before a merged one before a closed
        one, and of those the newest by `created_at`, then by id; None when it has no pull."""
        return choose_pull(await self.for_owner(project, OwnerKind.TASK, key))

    async def save(self, link: Link) -> Link:
        """Store `link` as it is (what a refresh does)."""
        return await self._records.save(link)

    async def delete(self, link: Link) -> bool:
        """Delete `link`. Returns whether it was there."""
        return await self._records.delete(Link, link.id)

    async def delete_for(self, project: str, owner_kind: OwnerKind, owner: str) -> int:
        """Delete every link hanging on `project`/`owner_kind`/`owner` (what a deleted task or
        feature does). Returns how many went."""
        gone = await self.for_owner(project, owner_kind, owner)
        for link in gone:
            await self.delete(link)
        return len(gone)

    async def refresh(
        self, link: Link, *, github: PullReader, service: UDLService | None = None
    ) -> Link:
        """`link` with its state read again through `github_get_pull`, stored and given back.

        The link is the service's own: it is stored as it is, so what a pull is now is what a
        link says from now on. A link that is not a pull is given back unchanged."""
        from udl.plugins.apps.orch.links import refresh_pull

        refreshed = await refresh_pull(link, github=github, records=self._records, service=service)
        if refreshed == link:
            return link
        return await self.save(refreshed)


class FeatureRecords:
    """Where orch keeps its features: looked up by project and key."""

    def __init__(self, records: AppRecords, projects: ProjectRecords | None = None) -> None:
        self._records = records
        self._projects = projects if projects is not None else ProjectRecords(records)

    @property
    def records(self) -> AppRecords:
        """The records the features are kept in (what a TaskRecords is made over too)."""
        return self._records

    async def save_feature(self, feature: Feature) -> Feature:
        """Store `feature` (by its id, so storing one again replaces it). Raises DoesNotExist
        when its project is not there, and DuplicateKey when the project already has a feature
        of that key. Its spec is scanned as it is saved: a GitHub URL or a task key in backticks
        becomes a link of its own (26.4)."""
        await self._projects.require(feature.project)
        saved = await self._records.save(feature)
        await scan_links(
            self._records, feature.project, OwnerKind.FEATURE, feature.key, feature.spec
        )
        return saved

    async def feature(self, project: str, key: str) -> Feature | None:
        """The feature called `key` of `project`, or None when there is none."""
        found = await self._records.list(
            Feature, RecordQuery(where={"project": project, "key": key})
        )
        return found[0] if found else None

    async def features(self, project: str) -> list[Feature]:
        """Every feature of `project`, in its order and then by key."""
        found = await self._records.list(Feature, RecordQuery(where={"project": project}))
        return sorted(found, key=lambda feature: (feature.order, feature.key))

    async def create_feature(
        self,
        project: str,
        title: str,
        *,
        key: Key | None = None,
        spec: Spec = "",
        status: FeatureStatus = "planned",
        order: int = 0,
    ) -> Feature:
        """A feature of `project` with `key`, or the next `F-` number of its counter, stored.
        Raises DoesNotExist when the project is not there."""
        claimed = (
            key if key is not None else f"F-{await Counters(self._records).claim(project, 'F-')}"
        )
        return await self.save_feature(
            Feature(
                project=project,
                key=claimed,
                title=title,
                spec=spec,
                status=status,
                order=order,
            )
        )

    async def delete_feature(self, project: str, key: str) -> bool:
        """Delete the feature called `key` of `project`, and its tasks with it. Returns whether
        there was one."""
        feature = await self.feature(project, key)
        if feature is None:
            return False
        for task in await TaskRecords(self._records, self._projects).tasks(project, feature=key):
            await _delete_notes(self._records, "task", task.id)
            await _delete_links(self._records, task.project, "task", task.key)
            await _delete_actions(self._records, task.project, task.key)
            await self._records.delete(Task, task.id)
        await _delete_notes(self._records, "feature", feature.id)
        await _delete_links(self._records, feature.project, "feature", feature.key)
        return await self._records.delete(Feature, feature.id)


class TaskRecords:
    """Where orch keeps its tasks: looked up by project, feature, key, state and assignee."""

    def __init__(
        self,
        records: AppRecords,
        projects: ProjectRecords | None = None,
        *,
        clock: Clock | None = None,
    ) -> None:
        self._records = records
        self._projects = projects if projects is not None else ProjectRecords(records)
        self._clock = clock

    @property
    def records(self) -> AppRecords:
        """The records the tasks are kept in."""
        return self._records

    async def save_task(self, task: Task) -> Task:
        """Store `task` (by its id, so storing one again replaces it). Raises DoesNotExist when
        its project is not there, DuplicateKey when the project already has a task of that key,
        and NotAllowed when it would set the task's state: a new task is `open`, and an existing
        one's state changes only through `orch.transitions.move()` (the card's done-when). A
        task's feature must be there: a task always links back to one."""
        await self._projects.require(task.project)
        if (
            await FeatureRecords(self._records, self._projects).feature(task.project, task.feature)
            is None
        ):
            raise DoesNotExist(f"There is no feature {task.feature!r} in {task.project!r}")
        stored = await self._records.get(Task, task.id)
        if stored is not None and stored.state != task.state:
            raise NotAllowed(
                f"{task.key!r} would be saved in {task.state!r}, from {stored.state!r}",
                hint="A task's state changes through move() (orch.transitions), not a save.",
            )
        if stored is None and task.state != OPEN:
            raise NotAllowed(
                f"a new task cannot start in {task.state!r}",
                hint="A task is saved open, and then moved.",
            )
        saved = await self._store(task)
        await scan_links(self._records, task.project, OwnerKind.TASK, task.key, task.spec)
        return saved

    async def import_task(self, task: Task) -> Task:
        """Store `task` as a plan file has it, its state included (26.7).

        The one path that writes a state without a move: an import records what a plan says
        happened, and a plan's `[x]` is not a move of what udl is doing (`save_task`'s rule,
        which holds for every caller but this one). Its project and its feature must be there."""
        await self._projects.require(task.project)
        if (
            await FeatureRecords(self._records, self._projects).feature(task.project, task.feature)
            is None
        ):
            raise DoesNotExist(f"There is no feature {task.feature!r} in {task.project!r}")
        saved = await self._store(task)
        await scan_links(self._records, task.project, OwnerKind.TASK, task.key, task.spec)
        return saved

    async def save_all(self, tasks: Sequence[Task], *, also: Sequence[Record] = ()) -> list[Task]:
        """Store tasks as one write — all of them, or none — and `also` in the same write (a
        queue's system note, 26.5), keeping each feature's status in step with its tasks.

        What `save_task` checks of a new task is checked for every task: its project and its
        feature are there. Its state is not checked: a batch is a queue's own write, and the
        states in it are the ones `orch.transitions.move()` planned (the table), which
        `save_task`'s guard cannot see. Returns the stored tasks, in order.

        A task whose state the batch changes is also its history (27.10): one `StateChange`, in
        the same write, from the state it was stored in to the one it is in now, by whoever
        `updated_by` names — so no move lands without it (a save that leaves the state alone
        writes none, and an import is not a move: it goes through `import_all`, or `import_task`
        for one task)."""
        if not tasks and not also:
            return []
        features = FeatureRecords(self._records, self._projects)
        changes: list[StateChange] = []
        for task in tasks:
            await self._projects.require(task.project)
            if await features.feature(task.project, task.feature) is None:
                raise DoesNotExist(f"There is no feature {task.feature!r} in {task.project!r}")
            stored = await self._records.get(Task, task.id)
            if stored is None and task.state != OPEN:
                raise NotAllowed(
                    f"a new task cannot start in {task.state!r}",
                    hint="A task is saved open, and then moved.",
                )
            if stored is not None and stored.state != task.state:
                changes.append(
                    StateChange(
                        task=task.id,
                        from_state=stored.state,
                        to_state=task.state,
                        at=self._now(),
                        by=task.updated_by or "udl",
                    )
                )
        followed = await self._follow_all(tasks)
        batch: list[Record] = [*tasks, *followed, *changes, *also]
        saved = await self._records.save_all(batch)
        await self._published(tasks, changes)
        return [one for one in saved[: len(tasks)] if isinstance(one, Task)]

    async def _published(self, tasks: Sequence[Task], changes: Sequence[StateChange]) -> None:
        """Publish each change in `changes` as it happened (28.5): the task's move, and what only
        that move is — `blocked` on what it waits on, `merged`.

        It is the batch's own history that is published, keyed by it, so a move is one event
        however many paths write it, and a save that changes no state says nothing. An event
        that cannot be published is logged and does not undo the write: the record is the
        truth, the event is how something hears of it."""
        events = self._records.events
        if events is None or not changes:
            return
        by_id = {one.id: one for one in tasks}
        for change in changes:
            task = by_id.get(change.task)
            if task is None:
                continue
            try:
                await events.emit(
                    TASK_CHANGED.name,
                    TaskChanged(
                        project=task.project,
                        task=task.key,
                        **{"from": change.from_state, "to": change.to_state},
                        by=change.by,
                    ),
                    dedupe_key=f"task.changed:{change.id}",
                    occurred_at=change.at,
                )
                if change.to_state == BLOCKED:
                    await events.emit(
                        TASK_BLOCKED.name,
                        TaskBlocked(project=task.project, task=task.key, on=task.blocked_on or ""),
                        dedupe_key=f"task.blocked:{change.id}",
                        occurred_at=change.at,
                    )
            except Exception:
                log.warning("The move of %s could not be published", task.key, exc_info=True)

    async def import_all(
        self, records: Sequence[Record], *, open_features: Collection[tuple[str, str]] = frozenset()
    ) -> list[Record]:
        """Store an import's records — its features and its tasks — as one write, all or none.

        A plan's own path: a new task may carry the state the plan says (as `import_task`), and
        the features the batch's tasks belong to are written in the same batch with their status
        following those tasks, exactly as a one-at-a-time import did. Returns what was stored."""
        tasks = [one for one in records if isinstance(one, Task)]
        features = [one for one in records if isinstance(one, Feature)]
        rest = [one for one in records if not isinstance(one, (Task, Feature))]
        followed = await self._follow_all(tasks, in_batch=features, open_features=open_features)
        # (The followed features after the tasks: a feature the batch makes is written with the
        # status its tasks give it, not only with the one it was made with.)
        changed = {(one.project, one.key) for one in followed}
        kept = [one for one in features if (one.project, one.key) not in changed]
        saved = await self._records.save_all([*rest, *kept, *tasks, *followed])
        # (The batch's own order is not the caller's: what the caller gets back is its records,
        # with the followed features in place of the ones it planned.)
        by_key = {(one.project, one.key): one for one in saved if isinstance(one, (Feature, Task))}
        return [
            by_key.get((one.project, one.key), one) if isinstance(one, (Feature, Task)) else one
            for one in records
        ]

    async def _follow_all(
        self,
        tasks: Sequence[Task],
        *,
        in_batch: Sequence[Record] = (),
        open_features: Collection[tuple[str, str]] = frozenset(),
    ) -> list[Feature]:
        """The features whose status the batch changes, ready to be written with it.

        `in_batch` is what else the same write holds (an import's features): one the batch
        itself makes is read from there, not from the database, which does not have it yet."""
        planned = {(one.project, one.key): one for one in in_batch if isinstance(one, Feature)}
        changed: list[Feature] = []
        for project, key in sorted({(task.project, task.feature) for task in tasks}):
            feature = planned.get((project, key))
            if feature is None:
                feature = await FeatureRecords(self._records, self._projects).feature(project, key)
            if feature is None or feature.status == "parked":
                continue
            # (A task the batch writes is not stored yet, so it counts as itself — `save_all`'s
            # rule, which trusts a batch's states; one it updates stands for the record the
            # database already has of it, by id.)
            mine = {one.id: one for one in tasks if (one.project, one.feature) == (project, key)}
            stored = await self.tasks(project, feature=key)
            known = {one.id for one in stored}
            states = {mine.get(one.id, one).state for one in stored}
            states |= {one.state for one in mine.values() if one.id not in known}
            status = _status_of(states)
            if status == "done" and (project, key) in open_features:
                # (A phase whose own mark is `[ ]` is not done, whatever its tasks say: its Done
                # when may wait on something else, as Phase 29's did on 30.4.)
                status = "active"
            if status is not None and status != feature.status:
                changed.append(feature.model_copy(update={"status": status}))
        return changed

    async def move(self, task: Task, to: str, *, by: Principal, note: str = "") -> Task:
        """`task` moved to `to` by `by`, stored, and noted: the one path that sets a task's
        state (the table is orch.transitions', so what may move it is one rule in one place), and
        the one that says so in the task's history — a `system` note, `<from> → <to>, by <who>`
        (26.5), so a task's history reads as its card's notes do.

        The task and its note are one batch: a state change never lands without its history
        entry (the paths that plan their own moves — a queue's, a merge's — build the same note
        with `move_note` and write it in their batch)."""
        from udl.plugins.apps.orch.transitions import move

        moved = move(task, to, by=by, note=note)
        saved = await self.save_moved(task, moved, by=by)
        result = next((one for one in saved if one.id == moved.id), moved)
        if result.state == CANCELLED:
            await self.block_stacked_above(result, f"{result.key} was cancelled")
        return result

    async def block_stacked_above(self, below: Task, reason: str) -> list[Task]:
        """Move the tasks stacked on `below`, and every task stacked on those, to `blocked`
        with `reason`; answer them. (No batch path cancels a task — they only set ready, done,
        in progress, blocked, queued or open — and a push checks the chain again.)"""
        blocked: list[Task] = []
        for one in await self.tasks(below.project):
            if one.stacked_on != below.key or one.state in (
                BLOCKED,
                CANCELLED,
                DONE,
                MERGED,
                MOVED,
            ):
                continue
            try:
                moved = await self.move(
                    one,
                    BLOCKED,
                    by=Principal(kind="system", name="udl"),
                    note=reason,
                )
            except NotAllowed:
                continue
            blocked.append(moved)
            blocked.extend(await self.block_stacked_above(moved, reason))
        return blocked

    async def save_moved(self, task: Task, moved: Task, *, by: Principal) -> list[Task]:
        """`moved` (what `transitions.move()` made of `task`) stored with the note that says so,
        in one batch: a state change never lands without its history entry.

        This is `move()`'s own write. A path that plans several moves (a queue's reassign is two)
        builds the same note with `move_note()` and writes it in its own batch."""
        return await self.save_all([moved], also=[move_note(task, moved, by)])

    def _now(self) -> datetime:
        """When a history entry is written: the app's clock when it was given one (so a test's
        history and its waits share one), else the wall clock."""
        return self._clock.now() if self._clock is not None else utcnow()

    async def _store(self, task: Task) -> Task:
        """Store `task` as it is (a save's and a move's own path) and keep its feature's status
        in step with its tasks."""
        saved = await self._records.save(task)
        await self._follow(saved)
        return saved

    async def _follow(self, task: Task) -> None:
        """Keep `task`'s feature's status in step with its tasks: `active` once one is past
        `open` (and not cancelled), `done` when all of them are done or cancelled, `planned`
        while they are all open. A `parked` feature is what a person set by hand: left alone."""
        feature = await FeatureRecords(self._records, self._projects).feature(
            task.project, task.feature
        )
        if feature is None or feature.status == "parked":
            return
        tasks = await self.tasks(task.project, feature=task.feature)
        status = _status_of({found.state for found in tasks})
        if status is not None and status != feature.status:
            await self._records.save(feature.model_copy(update={"status": status}))

    async def task(self, project: str, key: str) -> Task | None:
        """The task called `key` of `project`, or None when there is none."""
        found = await self._records.list(Task, RecordQuery(where={"project": project, "key": key}))
        return found[0] if found else None

    async def tasks(
        self,
        project: str,
        *,
        feature: str | None = None,
        state: str | None = None,
        assignee: str | None = None,
    ) -> list[Task]:
        """The tasks of `project` that match what is given, by key. (`state` is filtered here:
        it is a state of the table, not a column a database indexes.)"""
        where: dict[str, JsonValue] = {"project": project}
        if feature is not None:
            where["feature"] = feature
        if assignee is None:
            found = await self._records.list(Task, RecordQuery(where=where))
        else:
            found: list[Task] = []
            values: list[str] = await matching_values(self._records, assignee)
            for value in values:
                found.extend(
                    await self._records.list(Task, RecordQuery(where={**where, "assignee": value}))
                )
        if state is not None:
            found = [task for task in found if task.state == state]
        return sorted(found, key=lambda task: task.key)

    async def create_task(
        self,
        project: str,
        feature: Key,
        title: str,
        *,
        key: Key | None = None,
        spec: Spec = "",
        task_kind: TaskKind = "build",
        repo: str | None = None,
        assignee: str | None = None,
        position: int | None = None,
        hold: str | None = None,
    ) -> Task:
        """A task of `feature` with `key`, or the next `<feature key>.` number of its counter,
        stored. Raises DoesNotExist when the project is not there."""
        claimed = (
            key
            if key is not None
            else f"{feature}.{await Counters(self._records).claim(project, f'{feature}.')}"
        )
        return await self.save_task(
            Task(
                project=project,
                feature=feature,
                key=claimed,
                title=title,
                spec=spec,
                task_kind=task_kind,
                repo=repo,
                assignee=assignee,
                position=position,
                hold=hold,
            )
        )

    async def delete_task(self, project: str, key: str) -> bool:
        """Delete the task called `key` of `project`, and its notes. Returns whether there was
        one."""
        task = await self.task(project, key)
        if task is None:
            return False
        await _delete_notes(self._records, "task", task.id)
        await _delete_links(self._records, task.project, "task", task.key)
        await _delete_actions(self._records, task.project, task.key)
        return await self._records.delete(Task, task.id)


def _status_of(states: set[str]) -> FeatureStatus | None:
    """The status a feature's tasks give it: `done` when all of them are done or cancelled,
    `active` once one is past `open`, `planned` while they are all open. None when it has no
    tasks at all (there is nothing to say)."""
    if not states:
        return None
    if states <= {DONE, CANCELLED}:
        return "done"
    if states - {OPEN, CANCELLED}:
        return "active"
    return "planned"


class Counters:
    """The counters a project's keys come from (`F-`, `Q-`, `A-`, and a feature's tasks).

    A number is claimed by compare-and-set: read the last one handed out, add one, and store it
    as a claim of its own. The database's uniqueness is the lock, so a caller that loses the
    race is told (DuplicateKey) and reads again."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    @property
    def records(self) -> AppRecords:
        """The records the counters are kept in."""
        return self._records

    async def claim(self, project: str, prefix: str) -> int:
        """The next number for `prefix` in `project` (`F-` → 1, then 2). Raises DoesNotExist
        when the project is not there.

        The claim is a row, and only the last one is kept: once a number is stored the older
        claims of that prefix go, so reading the last number is one row however long a project
        has been counting. Two callers claiming at once still cannot get the same number: both
        store the same `last`, and the database's uniqueness refuses one of them."""
        await ProjectRecords(self._records).require(project)
        for _ in range(10):  # (a caller that loses the race reads again, a few times)
            latest = await self.latest(project, prefix)
            nxt = Counter(
                project=project, prefix=prefix, last=1 if latest is None else latest.last + 1
            )
            try:
                saved = await self._records.save(nxt)
            except DuplicateKey:
                continue  # (someone claimed that number first)
            await self.keep(project, prefix, saved)
            return saved.last
        raise DatabaseError(
            f"Could not claim a {prefix} number in {project!r}: ten tries lost",
            hint="Another caller is claiming numbers as fast as this one: try again.",
        )

    async def latest(self, project: str, prefix: str) -> Counter | None:
        """The last number claimed for `prefix` in `project`, or None when none has been."""
        found = await self.claims(project, prefix)
        return max(found, key=lambda counter: counter.last) if found else None

    async def keep(self, project: str, prefix: str, saved: Counter) -> None:
        """Clear the claims of `prefix` older than `saved` (the one just stored). A claim newer
        than it — one another caller made meanwhile — is never cleared: clearing it would hand
        its number out twice."""
        for older in await self.claims(project, prefix):
            if older.last < saved.last:
                await self._records.delete(Counter, older.id)

    async def claims(self, project: str, prefix: str) -> list[Counter]:
        """The claims kept for `prefix` in `project` (the last one, and any a concurrent
        caller has not cleared yet)."""
        return await self._records.list(
            Counter, RecordQuery(where={"project": project, "prefix": prefix})
        )


class AgentRecords:
    """Where orch keeps its agents: over an app's records, with the hierarchy's rules checked as
    one is saved (a manager must be an agent whose role is manager, and no chain may reach
    itself)."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    @property
    def records(self) -> AppRecords:
        """The records the agents are kept in (what a SessionRecords is made over too)."""
        return self._records

    @property
    def tokens(self) -> AgentTokenRecords:
        """The tokens its agents call udl with (27.2)."""
        return AgentTokenRecords(self._records)

    async def save_agent(self, agent: Agent) -> Agent:
        """Store `agent` (by its id, so storing one again replaces it), after checking its place
        in the hierarchy. Raises DuplicateKey for another agent with the same name,
        DoesNotExist for a manager that is not there, and ConfigError for a manager that is not
        a manager, a chain that reaches itself, or a manager that has reports and is being
        renamed or is no longer a manager (its reports would be left pointing at nothing)."""
        await self._check_hierarchy(agent)
        await self._check_reports(agent)
        return await self._records.save(agent)

    async def agent(self, name: str) -> Agent | None:
        """The agent called `name`, or None when there is none."""
        found = await self._records.list(Agent, RecordQuery(where={"name": name}))
        return found[0] if found else None

    async def agents(self) -> list[Agent]:
        """Every agent, by name."""
        return sorted(await self._records.list(Agent, RecordQuery()), key=lambda one: one.name)

    async def reports(self, name: str) -> list[Agent]:
        """Every agent whose manager is `name`, by name (empty: it manages nobody)."""
        found = await self._records.list(Agent, RecordQuery(where={"manager": name}))
        return sorted(found, key=lambda one: one.name)

    async def delete_agent(self, name: str) -> bool:
        """Delete the agent called `name`, its sessions and their events, and the tokens it
        called udl with (so they stop working at once, whatever name comes next). Returns whether
        there was one. Raises InUse while it is another agent's manager: deleting it would
        leave its reports pointing at a name that is not there (they are moved, or its
        manager's, first)."""
        agent = await self.agent(name)
        if agent is None:
            return False
        reports = await self.reports(name)
        if reports:
            named = ", ".join(found.name for found in reports)
            raise InUse(f"The agent {name} is the manager of {named}: it cannot be deleted")
        held = [
            one.key
            for one in await self._records.list(Task, RecordQuery(where={"assignee": name}))
            if one.state in (QUEUED, IN_PROGRESS)
        ]
        if held:
            raise InUse(
                f"The agent {name} has {', '.join(sorted(held))} unfinished: it cannot be deleted",
                hint="Unassign them, or finish them, and delete it after.",
            )
        sessions = await self._records.list(AgentSession, RecordQuery(where={"agent": name}))
        for session in sessions:
            for event in await self._records.list(
                SessionEvent, RecordQuery(where={"session": session.id})
            ):
                await self._records.delete(SessionEvent, event.id)
            await self._records.delete(AgentSession, session.id)
        await self.tokens.delete_for(name)
        for alert in await self._records.list(UsageAlert, RecordQuery(where={"agent": name})):
            await self._records.delete(UsageAlert, alert.id)
        for outage in await self._records.list(ModelOutage, RecordQuery(where={"agent": name})):
            await self._records.delete(ModelOutage, outage.id)
        for child in await self._records.list(
            Agent, RecordQuery(where={"made_by": f"agent:{name}"})
        ):
            await self._records.save(child.model_copy(update={"made_by": agent.made_by}))
        return await self._records.delete(Agent, agent.id)

    async def _check_hierarchy(self, agent: Agent) -> None:
        """Refuse an agent whose manager is not there, is not a manager, or whose chain of
        managers reaches the agent itself (which is also the case when it manages itself)."""
        seen = [agent.name]
        manager = agent.manager
        while manager is not None:
            # (The cycle is checked before the lookup: coming back to an agent already seen is
            # the chain reaching itself, whatever the stored copy's role was.)
            if manager in seen:
                raise ConfigError(
                    f"{agent.name}'s manager chain reaches itself: {' -> '.join([*seen, manager])}"
                )
            seen.append(manager)
            found = await self.agent(manager)
            if found is None:
                raise DoesNotExist(f"There is no agent called {manager!r}")
            if found.role is not AgentRole.MANAGER:
                raise ConfigError(
                    f"The agent {agent.name} reports to {manager}, which is not a manager "
                    f"(its role is {found.role})"
                )
            manager = found.manager

    async def _check_reports(self, agent: Agent) -> None:
        """Refuse to rename a manager that has reports, or to save it without the manager role:
        either would leave its reports pointing at a name that is not a manager, or at none."""
        stored = await self._records.get(Agent, agent.id)
        if stored is None or stored.role is not AgentRole.MANAGER:
            return
        reports = await self.reports(stored.name)
        if not reports:
            return
        named = ", ".join(found.name for found in reports)
        if agent.name != stored.name:
            raise ConfigError(
                f"The agent {stored.name} has reports ({named}): it cannot be renamed"
            )
        if agent.role is not AgentRole.MANAGER:
            raise ConfigError(
                f"The agent {stored.name} has reports ({named}): it cannot stop being a manager"
            )


def move_note(task: Task, moved: Task, by: Principal) -> Note:
    """The `system` note a state change writes (26.5): `<from> → <to>, by <who>`.

    `who` is the caller's own name — the GitHub watcher's, a person's, an agent's — never
    guessed from the state it moved to, so a merge udl made itself is not the watcher's."""
    return Note(
        owner_kind=OwnerKind.TASK,
        owner=moved.id,
        note_kind=NoteKind.SYSTEM,
        text=f"{task.state} → {moved.state}, by {by.who}.",
        author="udl",
    )


class Review(Record):
    """A manager's verdict on a report's pull, for one head (27.8): what `orch_review_task`
    records, and what readiness asks for when the report's manager has the `review` power.

    It is per head, so a new push needs a new review: the verdict on the commit before it says
    nothing about this one."""

    kind = "orch_review"
    indexed = ("project", "task", "head")

    project: Name
    """The project it is in."""
    task: Key
    """The task whose pull it is about."""
    head: str
    """The commit it is about (the pull's head when the manager read it)."""
    verdict: ManagerVerdict
    """What the manager says: `approve`, or `changes`."""
    reasons: Markdown = ""
    """Why, as markdown (the changes it wants, or what it checked)."""
    by: str = ""
    """The manager's name."""
    at: AwareDatetime = Field(default_factory=utcnow)
    """When it said so."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            project="udl",
            task="27.8",
            head="dc1fd19aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            verdict="approve",
            reasons="It does what the card says.",
            by="deepseek-a",
        )


class ReviewRecords:
    """Where orch keeps its managers' reviews (27.8): read by task and head, newest first."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    async def save_review(self, review: Review) -> Review:
        """Keep `review`."""
        return await self._records.save(review)

    async def for_task(self, project: str, task: str) -> list[Review]:
        """Every review of `task`'s pull, newest first."""
        found = await self._records.list(
            Review, RecordQuery(where={"project": project, "task": task})
        )
        return sorted(found, key=lambda one: (one.at, one.created_at), reverse=True)

    async def for_project(self, project: str) -> list[Review]:
        """Every review of `project`, newest first (45.15: one read for the whole merge list)."""
        found = await self._records.list(Review, RecordQuery(where={"project": project}))
        return sorted(found, key=lambda one: (one.at, one.created_at), reverse=True)

    async def for_head(self, project: str, task: str, head: str) -> Review | None:
        """The newest review of `head` (None: nobody has looked at this head)."""
        for one in await self.for_task(project, task):
            if one.head == head:
                return one
        return None


class WaitRecords:
    """Where a task's waits are kept (27.10): opened while its agent holds no turn, and closed
    when it gets one again. One wait of a kind at a time — a tick that finds the wait already
    open leaves it as it is, so a long wait is one record, not one a tick."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    async def open_for(self, task: UUID) -> list[Wait]:
        """The waits of `task` that have not ended."""
        found = await self._records.list(Wait, RecordQuery(where={"task": task}))
        return [one for one in found if one.end is None]

    async def opening(self, task: UUID, kind: WaitKind, *, at: datetime) -> Wait:
        """The wait of `kind` `task` is in, opened at `at` when it has none: what the dispatcher
        calls each tick while the agent holds no turn.

        Only one wait is open at a time: opening a different kind closes the old one in the same
        write, so the hours a task took are never counted twice (27.10, 63.3)."""
        open_ones = await self.open_for(task)
        for wait in open_ones:
            if wait.wait_kind == kind:
                return wait
        closed = [one.model_copy(update={"end": at}) for one in open_ones]
        opened = Wait(task=task, wait_kind=kind, start=at)
        saved = await self._records.save_all([*closed, opened])
        return saved[-1]

    async def closing(self, task: UUID, *, at: datetime) -> list[Wait]:
        """Every wait of `task` that is still open, closed at `at`: what the dispatcher calls
        when the agent has a turn again."""
        open_ones = await self.open_for(task)
        return list(
            await self._records.save_all([one.model_copy(update={"end": at}) for one in open_ones])
        )


class FoundTest(Record):
    """A test an agent of udl started in its own terminal and that udl found (63.8)."""

    kind = "orch_found_test"
    indexed = ("host", "agent", "project", "task")
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER

    host: HostName
    """The host it runs on."""
    agent: Name
    """The agent whose session started it."""
    project: Name
    """The project the task is in."""
    task: Key
    """The task whose worktree it runs in."""
    name: str
    """The name of the repo test it runs."""
    command: str
    """The command, as an argv joined for showing."""
    argv: list[str] = Field(default_factory=list[str])
    """The repo test's argv."""
    first_seen: AwareDatetime
    """When udl first saw it."""
    pids: list[int] = Field(default_factory=list[int])
    """The processes of the run (the topmost and its descendants)."""
    starts: list[int] = Field(default_factory=list[int])
    """The start ticks of those processes, to refuse a reused pid."""
    worktree: str = ""
    """The worktree it runs in."""
    unit: str = ""
    """The unit whose cgroup holds it."""
    uid: int = 0
    """The user it runs as."""
    minutes: int = 10
    """The test's time limit, in minutes."""

    @classmethod
    def example(cls) -> Self:
        return cls(
            host="local",
            agent="deepseek-b",
            project="udl",
            task="63.8",
            name="unit",
            command="pytest -q",
            argv=["pytest", "-q"],
            first_seen=datetime.now(UTC),
            pids=[1234],
            starts=[100],
            worktree="/work/tree",
            unit="udl-session-deepseek-b-1",
            uid=1000,
        )


class FoundTestRecords:
    """Where found tests are kept (runtime only)."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    async def save(self, found: FoundTest) -> FoundTest:
        return await self._records.save(found)

    async def all(self) -> list[FoundTest]:
        return await self._records.list(FoundTest)

    async def by_id(self, found_id: UUID) -> FoundTest | None:
        return await self._records.get(FoundTest, found_id)

    async def delete(self, found_id: UUID) -> bool:
        return await self._records.delete(FoundTest, found_id)


class GateJobRecords:
    """Where orch keeps its gate jobs (63.1): one job of a task that has not ended at a time,
    waiting jobs per host oldest first, and the history newest first."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    async def save(self, job: GateJob) -> GateJob:
        """Store `job` (by its id, so storing one again replaces it)."""
        return await self._records.save(job)

    async def job(self, job_id: UUID) -> GateJob | None:
        """The job with that id, or None when there is none."""
        return await self._records.get(GateJob, job_id)

    async def jobs(
        self,
        *,
        project: str | None = None,
        task: str | None = None,
        host: str | None = None,
        state: GateState | None = None,
        purpose: GatePurpose | None = None,
        limit: int | None = None,
    ) -> list[GateJob]:
        """The jobs matching the given fields, newest first by when they were queued."""
        where: dict[str, object] = {}
        if project is not None:
            where["project"] = project
        if task is not None:
            where["task"] = task
        if host is not None:
            where["host"] = host
        if state is not None:
            where["state"] = state
        if purpose is not None:
            where["purpose"] = purpose
        found = await self._records.list(GateJob, RecordQuery(where=where, limit=limit))
        return sorted(found, key=lambda one: (one.queued_at, one.created_at), reverse=True)

    async def unfinished(self) -> list[GateJob]:
        """Every waiting or running job, oldest first."""
        waiting = await self.jobs(state=GateState.WAITING)
        running = await self.jobs(state=GateState.RUNNING)
        return sorted(waiting + running, key=lambda one: (one.queued_at, one.created_at))

    async def active_jobs(self, *, project: str, task: str) -> list[GateJob]:
        """The task's waiting or running jobs, oldest first."""
        waiting = await self.jobs(project=project, task=task, state=GateState.WAITING)
        running = await self.jobs(project=project, task=task, state=GateState.RUNNING)
        return sorted(waiting + running, key=lambda one: (one.queued_at, one.created_at))

    async def active(self, project: str, task: str) -> GateJob | None:
        """The task's job that has not ended, if it has one."""
        waiting = await self.jobs(project=project, task=task, state=GateState.WAITING, limit=1)
        running = await self.jobs(project=project, task=task, state=GateState.RUNNING, limit=1)
        found = sorted(waiting + running, key=lambda one: (one.queued_at, one.created_at))
        return found[0] if found else None

    async def latest(self, project: str, task: str) -> GateJob | None:
        """The task's newest job, whether or not it has ended."""
        found = await self.jobs(project=project, task=task, limit=1)
        return found[0] if found else None

    async def waiting(self, host: str) -> list[GateJob]:
        """`host`'s waiting jobs, oldest first."""
        found = await self.jobs(host=host, state=GateState.WAITING)
        return sorted(found, key=lambda one: (one.queued_at, one.created_at))

    async def running(self, host: str | None = None) -> list[GateJob]:
        """The running jobs (of `host`, or of every host), oldest first."""
        found = await self.jobs(host=host, state=GateState.RUNNING)
        return sorted(found, key=lambda one: (one.queued_at, one.created_at))

    async def prune(self, before: datetime) -> int:
        """Delete the ended jobs queued before `before` (what `[apps.orch] session_days` keeps
        is what the dispatcher passes here, 63.1). Returns how many."""
        deleted = 0
        for state in (GateState.PASSED, GateState.FAILED, GateState.STOPPED, GateState.VOID):
            for one in await self.jobs(state=state):
                if one.queued_at < before:
                    await self._records.delete(GateJob, one.id)
                    deleted += 1
        return deleted


class HostIssueRecords:
    """Where a host's issues are kept (27.13): the open ones, by host, and the closed ones for
    what they were.

    A check opens one per host and kind and closes it when the kind is gone, so a host that
    stays in trouble is one record and one action, not one a check."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    @property
    def records(self) -> AppRecords:
        """The records the issues are kept in."""
        return self._records

    async def open(self) -> list[HostIssue]:
        """Every issue no check has found gone, by host then kind."""
        found = await self._records.list(HostIssue, RecordQuery(where={"closed_at": None}))
        return sorted(found, key=lambda one: (one.host, one.issue))

    async def for_host(self, host: str) -> list[HostIssue]:
        """`host`'s open issues, by kind."""
        found = await self._records.list(
            HostIssue, RecordQuery(where={"host": host, "closed_at": None})
        )
        return sorted(found, key=lambda one: one.issue)

    async def save(self, issue: HostIssue) -> HostIssue:
        """Store `issue` (by its id, so storing one again replaces it)."""
        return await self._records.save(issue)

    async def close(self, issue: HostIssue, *, at: datetime) -> HostIssue:
        """Close `issue` at `at`: a check found it gone."""
        return await self._records.save(issue.model_copy(update={"closed_at": at}))


class NoteRecords:
    """Where orch keeps its notes: appended, and read by the record they are about, oldest
    first (so a task's history reads top to bottom, 26.5).

    There is no update: a note is never replaced, and a correction is another note. A note's
    `owner` is the record it is about (a task's or a feature's id), so it is found by it
    whatever that record's key becomes, and `author` is who wrote it — an agent, `user:<handle>`,
    or `udl` for what udl itself says."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    @property
    def records(self) -> AppRecords:
        """The records the notes are kept in."""
        return self._records

    async def add(self, note: Note) -> Note:
        """Store `note` (appended: a note is never replaced)."""
        return await self._records.save(note)

    async def get(self, note_id: UUID) -> Note | None:
        """The note with that id, or None when there is none."""
        return await self._records.get(Note, note_id)

    async def root(self, note: Note) -> UUID:
        """The root of `note`'s thread (itself when it is not a reply)."""
        current = note
        seen: set[UUID] = {current.id}
        while current.reply_to is not None and current.reply_to not in seen:
            parent = await self.get(current.reply_to)
            if parent is None:
                break
            seen.add(parent.id)
            current = parent
        return current.id

    async def for_owner(self, owner_kind: OwnerKind, owner: UUID) -> list[Note]:
        """Every note on the record `owner` of `owner_kind`, oldest first (then by when it was
        stored, so notes written in one tick keep their order)."""
        found = await self._records.list(
            Note, RecordQuery(where={"owner_kind": owner_kind.value, "owner": owner})
        )
        return sorted(found, key=lambda note: (note.at, note.created_at))

    async def for_owners(
        self,
        owner_kind: OwnerKind,
        owners: Collection[UUID],
    ) -> dict[UUID, list[Note]]:
        """The notes on each of `owners`, oldest first, in one read per 1,000 owners (45.15: one
        read for the whole merge list, asking only for those owners' notes). Every owner is in
        the answer, with an empty list when it has none."""
        wanted = set(owners)
        grouped: dict[UUID, list[Note]] = {owner: [] for owner in wanted}
        ordered = sorted(wanted)
        for start in range(0, len(ordered), 1_000):
            lot = frozenset(ordered[start : start + 1_000])
            found = await self._records.list(
                Note,
                RecordQuery(where={"owner_kind": owner_kind.value}, among={"owner": lot}),
            )
            for note in found:
                if note.owner in wanted:
                    grouped[note.owner].append(note)
        for notes in grouped.values():
            notes.sort(key=lambda note: (note.at, note.created_at))
        return grouped

    async def system(self, owner_kind: OwnerKind, owner: UUID, text: str) -> Note:
        """Write what udl itself says about `owner_kind`/`owner` (a state change, a move), as a
        `system` note by `udl`."""
        return await self.add(
            Note(
                owner_kind=owner_kind,
                owner=owner,
                note_kind=NoteKind.SYSTEM,
                text=text,
                author="udl",
            )
        )


class ReportRecords:
    """Where orch keeps the supervisor's reports (45.33): newest first, paged, one project or
    all of them."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    @property
    def records(self) -> AppRecords:
        """The records the reports are kept in."""
        return self._records

    async def add(self, report: AgentReport) -> AgentReport:
        """Store `report`."""
        return await self._records.save(report)

    async def get(self, report_id: UUID) -> AgentReport | None:
        """The report with that id, or None when there is none."""
        return await self._records.get(AgentReport, report_id)

    def _query(
        self,
        *,
        project: str | None = None,
        projects: frozenset[str] | None = None,
        until: AwareDatetime | None = None,
        limit: int | None = None,
        offset: int = 0,
        order_by: str | None = None,
    ) -> RecordQuery:
        chosen = projects
        if chosen is None and project is not None:
            chosen = frozenset({project})
        among = {"project": chosen} if chosen is not None else {}
        before = {"at": until} if until is not None else {}
        return RecordQuery(
            among=among, before=before, limit=limit, offset=offset, order_by=order_by
        )

    async def reports(
        self,
        *,
        project: str | None = None,
        projects: frozenset[str] | None = None,
        until: AwareDatetime | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[AgentReport]:
        """Reports newest first by `at`, then `created_at` and id, for `project`, `projects`
        or all, paged by the database; `until` keeps those whose `at` is before it."""
        query = self._query(
            project=project,
            projects=projects,
            until=until,
            limit=limit,
            offset=offset,
            order_by="at",
        )
        return await self._records.list(AgentReport, query)

    async def count(
        self,
        *,
        project: str | None = None,
        projects: frozenset[str] | None = None,
        until: AwareDatetime | None = None,
    ) -> int:
        """How many reports match, counted in the database without reading their text."""
        query = self._query(project=project, projects=projects, until=until)
        return await self._records.count(AgentReport, query)

    async def oldest_at(
        self,
        *,
        project: str | None = None,
        projects: frozenset[str] | None = None,
    ) -> AwareDatetime | None:
        """The oldest `at` among the reports, read in the database without their text."""
        query = self._query(project=project, projects=projects)
        return await self._records.oldest_at(AgentReport, query, "at")

    async def delete(self, report_id: UUID) -> bool:
        """Delete the report with that id. Returns whether there was one."""
        return await self._records.delete(AgentReport, report_id)


class QuestionRecords:
    """Where orch keeps its questions and their threads (28.1): read by project, key, state, who
    they are asked of and the task they were asked in.

    A question's thread is its `Message`s, oldest first, and the question's own text is the
    first of them — so what an agent asked, and every follow-up, reads top to bottom in one
    place."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    @property
    def records(self) -> AppRecords:
        """The records the questions are kept in."""
        return self._records

    async def save_question(self, question: Question) -> Question:
        """Store `question` (by its id, so storing one again replaces it)."""
        return await self._records.save(question)

    async def question(self, project: str, key: str) -> Question | None:
        """The question called `key` of `project`, or None when there is none."""
        found = await self._records.list(
            Question, RecordQuery(where={"project": project, "key": key})
        )
        return found[0] if found else None

    async def questions(
        self,
        project: str,
        *,
        state: QuestionState | str | None = OPEN,
        to: str | None = None,
        task: str | None = None,
    ) -> list[Question]:
        """The questions of `project` that match what is given, oldest first. `state` is None for
        every state."""
        where: dict[str, JsonValue] = {"project": project}
        if to is not None:
            where["to"] = to
        if task is not None:
            where["task"] = task
        found = await self._records.list(Question, RecordQuery(where=where))
        if state is not None:
            found = [question for question in found if question.state == state]
        return sorted(found, key=lambda question: question.created_at)

    async def thread(self, question: Question) -> list[Message]:
        """Everything said on `question`, oldest first (its own text included)."""
        found = await self._records.list(Message, RecordQuery(where={"question": question.id}))
        return sorted(found, key=lambda message: (message.at, message.created_at))

    async def say(self, question: Question, text: str, *, author: str) -> Message:
        """Append `text` to `question`'s thread, said by `author`."""
        return await self._records.save(Message(question=question.id, text=text, author=author))


class AgentTokenRecords:
    """Where orch keeps the tokens its agents call udl with: only their hashes (the token itself
    is in udl's secret store). One token per agent — issuing one replaces the one it had."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    async def issue(self, agent: str, token: str) -> AgentToken:
        """Keep the hash of `token` for `agent`, replacing any it had (so the old one stops
        working at once)."""
        digest = hash_token(token)
        for old in await self.for_agent(agent):
            await self._records.delete(AgentToken, old.id)
            notify_access_changed(credential=str(old.id))
        return await self._records.save(AgentToken(agent=agent, hash=digest, created_at=utcnow()))

    async def for_agent(self, agent: str) -> list[AgentToken]:
        """The tokens of `agent` (one, unless one is being rotated)."""
        return sorted(
            await self._records.list(AgentToken, RecordQuery(where={"agent": agent})),
            key=lambda one: one.created_at,
        )

    async def by_hash(self, digest: str) -> AgentToken | None:
        """The token with that hash, or None when there is none."""
        found = await self._records.list(AgentToken, RecordQuery(where={"hash": digest}))
        return found[0] if found else None

    async def touch(self, token: AgentToken) -> AgentToken:
        """Note that `token` was just used."""
        return await self._records.save(token.model_copy(update={"last_used_at": utcnow()}))

    async def delete_for(self, agent: str) -> bool:
        """Forget every token of `agent` (when it is deleted). Returns whether it had one."""
        found = await self.for_agent(agent)
        for token in found:
            await self._records.delete(AgentToken, token.id)
            notify_access_changed(credential=str(token.id))
        return bool(found)


class ChatRecords:
    """Where orch keeps people's chats (27.11): the ones a person has, and the permissions their
    harnesses asked for, in the order they were asked."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    async def of(self, owner: str) -> list[Chat]:
        """The chats of `owner`, the most recently spoken in first."""
        found = await self._records.list(Chat, RecordQuery(where={"owner": owner}))
        return sorted(
            found,
            key=lambda chat: (chat.updated_at, str(chat.id)),
            reverse=True,
        )

    async def by_id(self, chat: UUID) -> Chat | None:
        """The chat with that id, or None when there is none."""
        return await self._records.get(Chat, chat)

    async def permissions(self, chat: UUID) -> list[ChatPermission]:
        """What the harness of `chat` asked for, in the order it asked."""
        return sorted(
            await self._records.list(ChatPermission, RecordQuery(where={"chat": chat})),
            key=lambda asked: (asked.created_at, str(asked.id)),
        )

    async def pending(self, chat: UUID) -> ChatPermission | None:
        """The permission `chat`'s harness is waiting on, if it is waiting on one."""
        for asked in await self.permissions(chat):
            if asked.state is ChatPermissionState.PENDING:
                return asked
        return None

    async def delete(self, chat: Chat) -> None:
        """Forget `chat`, with what its harness asked and the token it was given (a chat that is
        gone is not asked about again)."""
        for asked in await self.permissions(chat.id):
            await self._records.delete(ChatPermission, asked.id)
        for event in await self._records.list(
            SessionEvent, RecordQuery(where={"session": chat.id})
        ):
            await self._records.delete(SessionEvent, event.id)
        await ChatTokenRecords(self._records).delete_for(chat.id)
        await self._records.delete(Chat, chat.id)


class ChatTokenRecords:
    """Where orch keeps the tokens a chat's own client calls udl with (27.11): only their
    hashes. One token per chat — issuing one replaces the one it had."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    async def issue(self, chat: Chat, token: str) -> ChatToken:
        """Keep the hash of `token` for `chat`, replacing any it had (so the old one stops
        working at once)."""
        for old in await self.for_chat(chat.id):
            await self._records.delete(ChatToken, old.id)
            notify_access_changed(credential=str(old.id))
        return await self._records.save(
            ChatToken(chat=chat.id, owner=chat.owner, hash=hash_token(token), created_at=utcnow())
        )

    async def for_chat(self, chat: UUID) -> list[ChatToken]:
        """The tokens of `chat` (one, unless one is being rotated)."""
        return await self._records.list(ChatToken, RecordQuery(where={"chat": chat}))

    async def by_hash(self, digest: str) -> ChatToken | None:
        """The token with that hash, or None when there is none."""
        found = await self._records.list(ChatToken, RecordQuery(where={"hash": digest}))
        return found[0] if found else None

    async def delete_for(self, chat: UUID) -> bool:
        """Forget every token of `chat` (when it is deleted). Returns whether it had one."""
        found = await self.for_chat(chat)
        for token in found:
            await self._records.delete(ChatToken, token.id)
            notify_access_changed(credential=str(token.id))
        return bool(found)


class MentionRunRecords:
    """Where orch keeps the answer runs of its notes' mentions (66.2)."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    async def add(self, run: MentionRun) -> MentionRun:
        """Store a new run."""
        return await self._records.save(run)

    async def get(self, run: UUID) -> MentionRun | None:
        """The run with that id, or None."""
        return await self._records.get(MentionRun, run)

    async def save(self, run: MentionRun) -> MentionRun:
        """Store a changed run."""
        return await self._records.save(run)

    async def for_note(self, note: UUID) -> list[MentionRun]:
        """Every run of `note`, oldest first."""
        found = await self._records.list(MentionRun, RecordQuery(where={"note": note}))
        return sorted(found, key=lambda one: (one.started_at, str(one.id)))

    async def for_notes(self, notes: Collection[UUID]) -> dict[UUID, list[MentionRun]]:
        """Every run of the given notes, in one indexed query, oldest first per note."""
        if not notes:
            return {}
        wanted = set(notes)
        found = await self._records.list(MentionRun, RecordQuery(among={"note": frozenset(wanted)}))
        grouped: dict[UUID, list[MentionRun]] = {note: [] for note in wanted}
        for one in found:
            grouped[one.note].append(one)
        return {
            note: sorted(runs, key=lambda one: (one.started_at, str(one.id)))
            for note, runs in grouped.items()
        }

    async def for_owner(self, project: str, owner_kind: OwnerKind, owner: UUID) -> list[MentionRun]:
        """Every run of an item, newest first."""
        found = await self._records.list(
            MentionRun,
            RecordQuery(where={"project": project, "owner_kind": owner_kind, "owner": owner}),
        )
        return sorted(found, key=lambda one: one.started_at, reverse=True)

    async def active(self) -> list[MentionRun]:
        """Every run that is waiting or answering, oldest first."""
        found = await self._records.list(
            MentionRun,
            RecordQuery(among={"state": frozenset({MentionState.WAITING, MentionState.ANSWERING})}),
        )
        return sorted(found, key=lambda one: (one.started_at, str(one.id)))

    async def prune(self, before: datetime) -> int:
        """Delete the ended runs whose end was before `before`; returns how many."""
        found = await self._records.list(MentionRun, RecordQuery(before={"ended_at": before}))
        for one in found:
            await self._records.delete(MentionRun, one.id)
        return len(found)

    async def for_asker(self, asked_by: str) -> list[MentionRun]:
        """Every run asked by `asked_by`, newest first."""
        found = await self._records.list(MentionRun, RecordQuery(where={"asked_by": asked_by}))
        return sorted(found, key=lambda one: one.started_at, reverse=True)

    async def answered_for(
        self,
        asked_by: str,
        *,
        project: str | None = None,
        unseen: bool = False,
        limit: int = 50,
    ) -> list[MentionRun]:
        """Answered runs asked by `asked_by`, newest first, capped after the filters."""
        where: dict[str, object] = {"asked_by": asked_by}
        if project is not None:
            where["project"] = project
        found = await self._records.list(MentionRun, RecordQuery(where=where))
        answered = [
            one
            for one in found
            if one.state is MentionState.ANSWERED
            and (not unseen or (one.seen_at is None and one.answer_note is not None))
        ]
        return sorted(answered, key=lambda one: one.answered_at or one.started_at, reverse=True)[
            :limit
        ]


class MentionTokenRecords:
    """Where orch keeps the tokens its mention runs call udl with (66.2): only their hashes."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    async def issue(self, run: MentionRun, token: str) -> MentionToken:
        """Keep the hash of `token` for `run`, replacing any it had."""
        for old in await self.for_run(run.id):
            await self._records.delete(MentionToken, old.id)
            notify_access_changed(credential=str(old.id))
        return await self._records.save(
            MentionToken(
                run=run.id,
                owner=run.asked_by,
                hash=hash_token(token),
                created_at=utcnow(),
            )
        )

    async def for_run(self, run: UUID) -> list[MentionToken]:
        """The tokens of `run`."""
        return await self._records.list(MentionToken, RecordQuery(where={"run": run}))

    async def by_hash(self, digest: str) -> MentionToken | None:
        """The token with that hash, or None."""
        found = await self._records.list(MentionToken, RecordQuery(where={"hash": digest}))
        return found[0] if found else None

    async def delete_for(self, run: UUID) -> bool:
        """Forget every token of `run`."""
        found = await self.for_run(run)
        for token in found:
            await self._records.delete(MentionToken, token.id)
            notify_access_changed(credential=str(token.id))
        return bool(found)


_CURRENT_SESSION_STATES = frozenset(
    state.value for state in SessionState if state not in (SessionState.ENDED, SessionState.WAITING)
)
UNENDED_SESSION_STATES = frozenset(
    state.value for state in SessionState if state is not SessionState.ENDED
)


class SessionRecords:
    """Where orch keeps its agents' sessions and their transcripts: the newest session first,
    the transcript in the order things happened."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    async def save_session(self, session: AgentSession) -> AgentSession:
        """Store `session` (by its id, so storing one again replaces it)."""
        return await self._records.save(session)

    async def session(self, session_id: UUID) -> AgentSession | None:
        """The session with that id, or None when there is none."""
        return await self._records.get(AgentSession, session_id)

    async def sessions(self, agent: str) -> list[AgentSession]:
        """Every session of `agent`, newest first."""
        found = await self._records.list(AgentSession, RecordQuery(where={"agent": agent}))
        return sorted(found, key=lambda one: one.created_at, reverse=True)

    async def current(self, agent: str) -> AgentSession | None:
        """The session whose turn it is for `agent`: its newest one that is neither ended nor
        set aside, or None when it has none."""
        found = await self._records.list(
            AgentSession,
            RecordQuery(
                where={"agent": agent},
                among={"state": frozenset(_CURRENT_SESSION_STATES)},
                limit=1,
            ),
        )
        return found[0] if found else None

    async def waiting(self, agent: str) -> list[AgentSession]:
        """The sessions of `agent` that are set aside (`WAITING`), newest first (63.3)."""
        return await self._records.list(
            AgentSession,
            RecordQuery(where={"agent": agent, "state": SessionState.WAITING}),
        )

    def current_or_waiting_in(self, found: Sequence[AgentSession]) -> AgentSession | None:
        """The session whose turn it is among `found` (newest first), or else the newest set-aside
        one (63.3)."""
        for one in found:
            if one.state not in (SessionState.ENDED, SessionState.WAITING):
                return one
        for one in found:
            if one.state is SessionState.WAITING:
                return one
        return None

    async def current_or_waiting(self, agent: str) -> AgentSession | None:
        """The session whose turn it is, or else the newest set-aside one (63.3)."""
        current = await self.current(agent)
        if current is not None:
            return current
        found = await self._records.list(
            AgentSession,
            RecordQuery(where={"agent": agent, "state": SessionState.WAITING}, limit=1),
        )
        return found[0] if found else None

    async def of_task(self, agent: str, task: str, project: str) -> AgentSession | None:
        """`agent`'s newest session on `task` in `project` that has not ended, or None (63.3).
        A session recorded before projects were kept (empty `project`) belongs to any."""
        found = await self._records.list(
            AgentSession,
            RecordQuery(
                where={"agent": agent, "task": task},
                among={"state": frozenset(UNENDED_SESSION_STATES)},
            ),
        )
        for one in found:
            if one.project in ("", project):
                return one
        return None

    async def save_event(self, event: SessionEvent) -> SessionEvent:
        """Store `event`, one thing that happened in its session."""
        return await self._records.save(event)

    async def prune(self, before: datetime) -> int:
        """Delete the session events that happened before `before` (what `[apps.orch]
        session_days` keeps is what the dispatcher passes here, 27.7). Returns how many."""
        return await self._records.prune(SessionEvent, before)

    async def transcript(self, session: UUID) -> list[SessionEvent]:
        """Everything that happened in `session`, in the order it happened (by its turn, then
        by when it was stored).

        One session's own events: it is bounded by that session's turns (one task's work), not
        by the store, so the page and the count an operation answers with come from this one
        read. A count query would have to be added to the database kind, and a manager-level
        count cannot sum across databases without counting a mirrored record twice."""
        found = await self._records.list(SessionEvent, RecordQuery(where={"session": session}))
        return sorted(found, key=lambda one: (one.turn, one.created_at))


class ModelOutageRecords:
    """Where orch keeps the models each agent cannot use for now (44.1)."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    @property
    def records(self) -> AppRecords:
        """The records the outages are kept in."""
        return self._records

    async def outages(self, agent: str) -> list[ModelOutage]:
        """Every outage stored for `agent` (expired ones too: the choice ignores them)."""
        return await self._records.list(ModelOutage, RecordQuery(where={"agent": agent}))

    async def outage(self, agent: str, model: str) -> ModelOutage | None:
        """The outage of `agent` for `model`, if one is stored."""
        found = await self._records.list(
            ModelOutage, RecordQuery(where={"agent": agent, "model": model})
        )
        return found[0] if found else None

    async def record(
        self, agent: str, model: str, *, until: AwareDatetime, why: str, since: AwareDatetime
    ) -> ModelOutage:
        """Store or replace the outage of `agent` for `model` (unique on the two)."""
        found = await self.outage(agent, model)
        if found is not None:
            return await self._records.save(
                found.model_copy(update={"until": until, "why": why, "since": since})
            )
        return await self._records.save(
            ModelOutage(agent=agent, model=model, until=until, why=why, since=since)
        )

    async def clear(self, agent: str, model: str) -> bool:
        """Delete the outage of `agent` for `model`; whether there was one."""
        found = await self.outage(agent, model)
        if found is None:
            return False
        await self._records.delete(ModelOutage, found.id)
        return True


async def _delete_actions(records: AppRecords, project: str, key: str | None = None) -> None:
    """Delete the human actions about or after the task called `key` in `project` — or, when
    `key` is None, every action of the project (28.2: what deleting a task takes with it, and a
    project's actions go with the project, so its `A-` numbers start over)."""
    for action in await records.list(HumanAction, RecordQuery(where={"project": project})):
        if key is None or key in (action.task, action.after):
            await records.delete(HumanAction, action.id)


async def _delete_questions(records: AppRecords, project: str) -> None:
    """Delete every question of `project`, with its thread and the notes and links on it (what
    deleting a project takes with it, so its `Q-` numbers start over)."""
    for question in await records.list(Question, RecordQuery(where={"project": project})):
        for message in await records.list(Message, RecordQuery(where={"question": question.id})):
            await records.delete(Message, message.id)
        await _delete_notes(records, "question", question.id)
        await _delete_links(records, project, "question", question.key)
        await records.delete(Question, question.id)


async def _delete_notes(records: AppRecords, owner_kind: str, owner: UUID) -> None:
    """Delete every note on the record `owner` of `owner_kind` (what deleting it takes with it)."""
    for note in await records.list(
        Note, RecordQuery(where={"owner_kind": owner_kind, "owner": owner})
    ):
        await records.delete(Note, note.id)


async def _delete_links(records: AppRecords, project: str, owner_kind: str, owner: str) -> None:
    """Delete every link hanging on the record `owner` of `owner_kind` in `project` (what
    deleting it takes with it, so a link never answers for a task that is gone)."""
    await LinkRecords(records).delete_for(project, OwnerKind(owner_kind), owner)


class UsageAlert(Record):
    """Where an agent's usage was last seen (27.15): one row per agent, so a crossing is
    published once — `low` or `out` when it changes, and back to `ok` without an event."""

    kind = "orch_usage_alert"
    indexed = ("agent",)
    unique = (("agent",),)

    agent: Name
    """The agent it is of."""
    usage_state: Literal["ok", "low", "out"]
    """Where its usage was last read."""
    at: AwareDatetime
    """When it was read."""

    @classmethod
    def example(cls) -> Self:
        return cls(agent="deepseek-b", usage_state="ok", at=utcnow())


class UsageAlertRecords:
    """Where the last-seen usage state is kept (27.15): one row per agent, so a crossing is
    published once and a return to `ok` is not an event."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    @property
    def records(self) -> AppRecords:
        """The records the states are kept in."""
        return self._records

    async def get(self, agent: str) -> UsageAlert | None:
        """`agent`'s last-seen state, or None when it has never been read."""
        found = await self._records.list(UsageAlert, RecordQuery(where={"agent": agent}))
        return found[0] if found else None

    async def save(self, alert: UsageAlert) -> UsageAlert:
        """Store `alert` (by its agent, so storing one again replaces it)."""
        found = await self.get(alert.agent)
        return await self._records.save(
            alert if found is None else alert.model_copy(update={"id": found.id})
        )
