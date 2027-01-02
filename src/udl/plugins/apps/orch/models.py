"""
-------------
- models.py -
-------------

The shapes of the orchestrator's operations (Phase 26): a project and its repos (26.2), a
feature and a task (26.3), a link (26.4) and a note (26.5). The records they are stored as are
in orch.records, typed with these same aliases, so a shape and a record say the same thing.

These are not records: they are what the operations take and answer, and what the cards' fields
say. Nothing here reaches outside udl: a project is a body of work, and the rules an agent on
it is given are the project's own text.
"""

# System Imports
import re
import string
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Final, Literal, Protocol, Self, TypeGuard, get_args
from uuid import UUID

# Package Imports
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveInt,
    StringConstraints,
    TypeAdapter,
    computed_field,
    field_validator,
    model_validator,
)

from udl.audit.redact import mask_secrets
from udl.automations.events import EventType
from udl.core.operations import ui_field
from udl.db.models import JsonObject
from udl.db.records import Name

# Local Imports
from udl.hosts.container import check_image

__all__ = [
    "AFTER",
    "BLOCKED",
    "BRANCH_PARTS",
    "CANCELLED",
    "DEFAULT_BRANCH_PATTERN",
    "DEFAULT_GATE",
    "DONE",
    "DROPPED",
    "IN_PROGRESS",
    "LATER",
    "MERGED",
    "MOVED",
    "NOW",
    "OPEN",
    "POINTS",
    "PROJECT_CHANGED",
    "QUEUED",
    "READY",
    "REF_MARKS",
    "REPORT_MAX_BYTES",
    "ROLE",
    "STATE",
    "STATE_MARK",
    "AQuestion",
    "Action",
    "ActionState",
    "ActionWhen",
    "Actions",
    "AddLinkRequest",
    "AddNoteRequest",
    "AgentLine",
    "AgentReportInfo",
    "AgentRole",
    "AgentStatus",
    "AnswerRequest",
    "AskRequest",
    "AssignTaskRequest",
    "BlockRequest",
    "BranchName",
    "BranchPattern",
    "ChatAbout",
    "ChatPermissionState",
    "CloseQuestionRequest",
    "DayProgress",
    "DayTask",
    "DeleteProjectRequest",
    "DeleteRepoRequest",
    "DeleteReportRequest",
    "DropActionRequest",
    "EscalateRequest",
    "Estimate",
    "EstimateRequest",
    "Feature",
    "FeatureInfo",
    "FeatureProgress",
    "FeatureStatus",
    "Features",
    "FindLinksRequest",
    "FinishActionRequest",
    "ForecastInfo",
    "Gate",
    "GateArg",
    "GateInfo",
    "GatePurpose",
    "GateRun",
    "GateState",
    "GateSummary",
    "Gates",
    "GatesRequest",
    "GetFeatureRequest",
    "GetGateRequest",
    "GetProjectRequest",
    "GetQuestionRequest",
    "GetTaskRequest",
    "GitHubAccount",
    "GitHubSlug",
    "Guard",
    "HealthIssue",
    "HealthKind",
    "HostHealth",
    "HostHealthList",
    "HostHealthRequest",
    "HostLine",
    "HostName",
    "ImportPlanRequest",
    "ImportReport",
    "Inbox",
    "InboxRequest",
    "Key",
    "Link",
    "LinkKind",
    "Links",
    "ListActionsRequest",
    "ListFeaturesRequest",
    "ListProjectsRequest",
    "ListQuestionsRequest",
    "ListTasksRequest",
    "ManagerVerdict",
    "MergePolicy",
    "MergerState",
    "Message",
    "ModelOutageShape",
    "ModelRow",
    "MoveTaskRequest",
    "MyTaskNote",
    "MyTaskRequest",
    "MyTaskResponse",
    "NoteInfo",
    "NoteKind",
    "OwnerKind",
    "PrStatusRequest",
    "Principal",
    "Progress",
    "ProgressRequest",
    "Project",
    "ProjectInfo",
    "Projects",
    "Promotion",
    "PullState",
    "PushRequest",
    "PushResult",
    "Question",
    "QuestionState",
    "Questions",
    "QueueEntry",
    "QueueRequest",
    "RateInfo",
    "RecentTask",
    "Reference",
    "ReferenceKind",
    "References",
    "ReferencesRequest",
    "RemoveLinkRequest",
    "ReorderQueueRequest",
    "ReplyRequest",
    "Repo",
    "ReportRequest",
    "ReportText",
    "Reports",
    "ReportsRequest",
    "ReviewVerdict",
    "Role",
    "SeriesPoint",
    "SetActionRequest",
    "SetFeatureRequest",
    "SetProjectRequest",
    "SetRepoRequest",
    "SetTaskRequest",
    "Size",
    "Sized",
    "Spec",
    "Split",
    "SplitTaskRequest",
    "State",
    "StopGateRequest",
    "SuggestRequest",
    "Suggestion",
    "Suggestions",
    "Task",
    "TaskCounts",
    "TaskInfo",
    "TaskKind",
    "TaskQueue",
    "Tasks",
    "Title",
    "Totals",
    "URLText",
    "UnassignTaskRequest",
    "UndoActionRequest",
    "UndoAnswerRequest",
    "WaitKind",
    "as_shape",
    "branch_pattern_problem",
    "render_branch",
    "slugify",
]

BRANCH_PARTS: tuple[str, ...] = ("type", "key", "slug")
"""What a branch pattern's {blocks} may be: the kind of change, the task's key, its slug."""

REF_MARKS: Final[str] = "~^:?*[\\"
"""What a git ref may not hold (git check-ref-format)."""

BranchName = Annotated[str, StringConstraints(pattern=r"^[^\s~^:?*\[\\]+$", max_length=200)]
"""A git branch's name (no whitespace, no ref punctuation)."""

GitHubSlug = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")]
"""A repository on GitHub: owner/repo."""

HostName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", max_length=64)]
"""The name of a host (as udl.hosts knows it)."""

GitHubAccount = Annotated[str, StringConstraints(pattern=r"^github:[A-Za-z0-9][A-Za-z0-9_.-]*$")]
"""A github account, as udl names one: github:<name> (25.4)."""

BranchPattern = Annotated[str, StringConstraints(max_length=200)]
"""A pattern like `{type}/{key}-{slug}`: udl's parts, and / - . _ between them."""

DEFAULT_BRANCH_PATTERN: str = "{type}/{key}-{slug}"
"""The pattern a repo gets unless it says otherwise (23.1's feat/<task>-<slug>)."""

DEFAULT_GATE: list[str] = ["make", "check"]
"""The gate argv a repo gets unless it says otherwise (23.1)."""

GateArg = Annotated[str, StringConstraints(min_length=1)]
"""One argument of a gate argv (an empty argument is a mistake, never meant)."""

Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", max_length=40)]
"""A feature's or a task's key within its project (`F-<n>`, `22`, `22.4`)."""

UNNAMED_CHAT: Final = "A chat"
"""What a chat is called until its person says something in it."""

SPEC_MAX: Final = 100_000
"""What a task's or a feature's spec may be (characters). Named for the refusal that says it."""

Spec = Annotated[str, StringConstraints(max_length=SPEC_MAX)]
"""A task's or a feature's spec, as markdown (`SPEC_MAX` is what an import refuses over)."""

URLText = Annotated[str, StringConstraints(min_length=1, max_length=2000)]
"""A URL, as it is stored (a `udl:` one for an internal kind)."""

Text = Annotated[str, StringConstraints(max_length=2000)]
"""A line of text (a link's title), as long as a title is."""


def _not_empty(text: str) -> str:
    """`text` with something in it. Raises ValueError otherwise."""
    if not text.strip():
        raise ValueError("is empty (a title says what it is)")
    return text


Title = Annotated[str, StringConstraints(min_length=1), AfterValidator(_not_empty)]

# (Text a page draws as markdown: the schema says so, so a generated page knows it.)
Markdown = Annotated[str, Field(json_schema_extra={"format": "markdown"})]
"""Text a page draws as markdown."""
MarkdownSpec = Annotated[Spec, Field(json_schema_extra={"format": "markdown"})]
"""A spec, as markdown (with the spec's limit)."""
MarkdownText = Annotated[Text, Field(json_schema_extra={"format": "markdown"})]
"""A short text, as markdown (with a line's limit)."""

TAG_MAX: Final = 32
"""What a tag may be (characters): a word to search for, not a sentence."""

Tag = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]*$", min_length=1, max_length=TAG_MAX),
]
"""A task's tag (29.15): a lowercase slug — `bug`, `docs`, `ui` — as `#bug` would be written."""


class OwnerKind(StrEnum):
    """What a note (or a link) is about: a feature or a task (26.4-26.5); a question or an
    action, with 28.x."""

    FEATURE = "feature"
    TASK = "task"
    QUESTION = "question"
    ACTION = "action"


class NoteKind(StrEnum):
    """What kind of note it is: what was done, a decision, a finding, a review, or what udl itself
    says (a state change, a task moved to another agent's queue)."""

    PROGRESS = "progress"
    DECISION = "decision"
    FINDING = "finding"
    REVIEW = "review"
    SYSTEM = "system"


class MentionKind(StrEnum):
    """What a mention asks: a model (66.1)."""

    MODEL = "model"


class MentionState(StrEnum):
    """Where a mention's answer is (66.2): waiting its turn, being answered, answered, failed or
    stopped."""

    WAITING = "waiting"
    ANSWERING = "answering"
    ANSWERED = "answered"
    FAILED = "failed"
    STOPPED = "stopped"


class Mention(BaseModel):
    """A model asked in a comment (66.1): a runner's model on its host, or an AI provider's."""

    kind: MentionKind = MentionKind.MODEL
    """What is asked (for now, a model)."""
    name: str = ""
    """The short name `@` used, when it was picked from `list_mentionable`."""
    runner: str | None = None
    """The runner it runs on, when it is a harness's model."""
    provider: str | None = None
    """The AI provider it belongs to, when it is a provider's model."""
    host: str | None = None
    """The host it runs on, when it is a runner's model."""
    model: str
    """The model's own name."""


class _Model(BaseModel):
    model_config = ConfigDict(
        frozen=True, extra="forbid", use_attribute_docstrings=True, hide_input_in_errors=True
    )


class MentionRunInfo(_Model):
    """One model asked by a note, and where its answer is (66.2)."""

    id: UUID
    """This run's id (what stopping or trying again names)."""
    note: UUID
    """The note that asked."""
    project: Name
    """The project the note is on."""
    owner_kind: OwnerKind
    """What the note is about."""
    owner_key: Key
    """The key of the item the note is on."""
    model: Mention
    """The model asked."""
    name: str
    """The model's short name (`@name`)."""
    state: MentionState
    """Where its answer is."""
    asked_by: str = ""
    """Who wrote the note."""
    started_at: AwareDatetime
    """When it was first queued."""
    answered_at: AwareDatetime | None = None
    """When it answered."""
    ended_at: AwareDatetime | None = None
    """When it ended, however it ended."""
    error: str = ""
    """Why it failed, when it did."""
    answer_note: UUID | None = None
    """The reply it wrote."""
    tokens_in: int | None = None
    """Tokens given to the model, when it says."""
    tokens_out: int | None = None
    """Tokens the model wrote, when it says."""
    cost_usd: Decimal | None = None
    """What it cost, when the provider says."""


class StopMentionRequest(_Model):
    """Stopping a mention's answer (66.2)."""

    run: UUID
    """The run to stop."""


class RetryMentionRequest(_Model):
    """Trying a failed or stopped mention again (66.2)."""

    run: UUID
    """The run to try again."""


class MentionAnswer(_Model):
    """An answer to a mention, for the inbox (66.2): one per answered run, newest first."""

    run: UUID
    """The run."""
    note: UUID
    """The note that asked."""
    answer_note: UUID | None = None
    """The reply it wrote."""
    project: Name
    """The project the note is on."""
    owner_kind: OwnerKind
    """What the note is about."""
    owner_key: Key
    """The key of the item the note is on."""
    name: str
    """The model's short name."""
    at: AwareDatetime
    """When it was answered."""


class Mentionable(BaseModel):
    """A model this person can use here, as `@` offers it (66.1)."""

    name: str
    """The short name `@` and `--mention` use (unique on this host: host/model when needed)."""
    kind: MentionKind = MentionKind.MODEL
    """What it is."""
    runner: str | None = None
    """The runner it runs on, when it is a harness's model."""
    provider: str | None = None
    """The AI provider it belongs to, when it is a provider's model."""
    host: str | None = None
    """Where it runs (a host, or the provider's service)."""
    model: str
    """The model's name."""
    costs_money: bool | None = None
    """Whether using it costs money per use; None when udl cannot tell."""


class ListMentionableRequest(BaseModel):
    """Which models this person can ask with `@`."""

    project: Name | None = None
    """The project (None: the only one, while udl has one)."""


class MentionableList(BaseModel):
    """The models this person can use here, each with its short name and where it runs."""

    models: list[Mentionable] = Field(default_factory=list[Mentionable])
    """The models, runners first then providers."""
    not_offered: list[str] = Field(default_factory=list[str])
    """Why some harness models were not offered here (e.g. a remote host with no hub_url)."""


class MergePolicy(StrEnum):
    """Who merges a ready PR (O-D3): a human, or the task's own agent when it is green."""

    HUMAN = "human"
    AGENT = "agent"


class ActionWhen(StrEnum):
    """When a person's action is due (28.2): now, after a task merges, or later."""

    NOW = "now"
    AFTER = "after"
    LATER = "later"


class ActionState(StrEnum):
    """Where an action is: still to do, done (with its result), or dropped."""

    OPEN = "open"
    DONE = "done"
    DROPPED = "dropped"


type State = Literal[
    "open", "queued", "in_progress", "blocked", "ready", "merged", "done", "moved", "cancelled"
]
"""A task's state (the Concepts table in planning/archive/02-agent-orchastrator.md)."""

STATE: Final[tuple[State, ...]] = get_args(State.__value__)
"""Every state a task is in (read from `State`, so there is one list of them)."""

type Role = Literal["assign", "start", "block", "ready", "merge", "review", "move", "cancel"]
"""What a caller is doing when it moves a task: one role per verb (26.3's table)."""

ROLE: Final[tuple[Role, ...]] = get_args(Role.__value__)
"""Every role, read from `Role` (one list of them)."""

type TaskKind = Literal["build", "human", "review", "merge"]
"""What kind of work a task is (the card's build | human | review)."""

type ManagerVerdict = Literal["approve", "changes"]
"""A manager's verdict on a report's pull (27.8): `approve` is its OK for that head, `changes`
is what the report must do before it may be ready."""

type WaitKind = Literal["ci", "bot", "limit", "tests", "other"]
"""Why a task's agent held no turn (27.10): its PR's checks, the review bot, its harness's
quota (`limit`), a gate job still running (`tests`, 63.1), or another of its own tasks that
the agent is working (63.3)."""


class GatePurpose(StrEnum):
    """What a gate job is for (63.1): a push's gate, a named check, or a test (63.7)."""

    PUSH = "push"
    CHECKS = "checks"
    TEST = "test"


class GateState(StrEnum):
    """Where a gate job is (63.1): waiting for a slot, running, or ended one of these ways."""

    WAITING = "waiting"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    STOPPED = "stopped"
    VOID = "void"


type FeatureStatus = Literal["planned", "active", "done", "parked"]
"""Where a feature is: its own setting, or what its tasks make it (orch.records)."""

type LinkKind = Literal[
    "pull",
    "issue",
    "commit",
    "branch",
    "ci_run",
    "file",
    "url",
    "doc",
    "stitch",
    "task",
    "feature",
    "question",
]
"""What a link points at (26.4's kinds)."""

STATE_MARK: Final[dict[str, str]] = {
    "open": "[ ]",
    "queued": "[ ]",
    "in_progress": "[ ]",
    "blocked": "[!]",
    "ready": "[r]",
    "merged": "[~]",
    "done": "[x]",
    "moved": "[m]",
    "cancelled": "\u2014",
}
"""The mark a state is imported from and printed as (the Concepts table): `[ ]` open, queued or
in progress, `[!]` blocked, `[r]` ready, `[~]` merged, `[x]` done, `[m]` moved, and none for a
cancelled task."""

OPEN: Final = "open"
"""A task nobody has taken: not assigned (the Concepts table's first state)."""

IN_PROGRESS: Final = "in_progress"
"""A task the agent is on."""

QUEUED: Final = "queued"
"""A task in an agent's queue."""

BLOCKED: Final = "blocked"
"""A task only a human or a manager can unblock."""

READY: Final = "ready"
"""A task whose PR is green, waiting to be merged."""

MERGED: Final = "merged"
"""A task merged into its repo's base branch."""

DONE: Final = "done"
"""A task reviewed against its spec (a reviewer's or a human's mark)."""

MOVED: Final = "moved"
"""A task taken from one agent for another."""

CANCELLED: Final = "cancelled"
"""A task that is not going to be done."""

Size = Literal["S", "M", "L", "XL"]
"""How big a task is: small, medium, large or extra large (26.8). A task may be unsized."""

POINTS: Final[dict[Size, int]] = {"S": 1, "M": 3, "L": 5, "XL": 8}
"""What each size is worth, in points: the one place a size becomes points (26.8)."""

NOW: Final = "now"
"""An action that is due now (28.2)."""

AFTER: Final = "after"
"""An action that waits for a task to merge."""

LATER: Final = "later"
"""An action that is due when someone gets to it."""

DROPPED: Final = "dropped"
"""An action that is not going to be done."""


def _an_argv(argv: list[str]) -> list[str]:
    """A gate's argv, as udl runs it: a program and its arguments. Raises ValueError otherwise.

    It is an argv, not a shell line: a shell line is one argument with a space in it, so an
    argument that has one is refused rather than run as one word."""
    if not argv:
        raise ValueError("is an argv: a program and its arguments (it is empty)")
    for part in argv:
        if not part:
            raise ValueError("has an empty argument (an argv's arguments are not empty)")
        if any(char.isspace() for char in part):
            raise ValueError(f"has an argument with a space in it ({part!r}): a gate is an argv")
    return argv


Gate = Annotated[list[GateArg], AfterValidator(_an_argv)]
"""A gate's argv: a program, then its arguments — at least one, none of them empty."""


_SECRET_WORDS: Final = (
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "PASSPHRASE",
    "APIKEY",
    "CREDENTIAL",
)
_SECRET_WORD_PARTS: Final = {"AUTH", "KEY", "PAT", "PWD", "PASS"}
_SAFE_ENV_NAMES: Final = {"POSTGRES_HOST_AUTH_METHOD", "POSTGRES_PASSWORD"}
_LOGIN_IN_URL: Final = re.compile(r"://[^/\s:@]+:[^/\s@]+@")


def _looks_like_secret(name: str) -> bool:
    """Whether an environment name looks like a secret."""
    upper = name.upper()
    if any(word in upper for word in _SECRET_WORDS):
        return True
    words = "".join(char if char.isalnum() else " " for char in name).upper().split()
    return any(word in _SECRET_WORD_PARTS for word in words)


class Service(_Model):
    """One helper service a container guard needs (62.6): a database or the like, on the job's
    own network, ready before the guard starts and gone with it."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", use_attribute_docstrings=True, hide_input_in_errors=True
    )

    image: str
    """Its image, by digest (`name@sha256:...`; a tag is looked up once and kept by digest)."""
    env: dict[str, str] = Field(default_factory=dict)
    """Plain environment values for it; a name or value that looks like a secret is refused."""
    port: PositiveInt
    """The port the service listens on inside the job's network."""
    ready: Gate
    """A command run inside the service until it succeeds."""
    memory: PositiveInt = 1024**3
    """Its memory limit in bytes (1 GiB when nothing is said)."""
    args: list[str] = Field(default_factory=list)
    """More arguments for the server itself, after its image."""
    in_memory: list[str] = Field(default_factory=list)
    """Folders kept in memory (absolute paths, optionally path=size; no ':' or ',',
    at most 2 GiB each)."""

    @model_validator(mode="after")
    def _check(self) -> Service:
        check_image(self.image)
        for entry in self.in_memory:
            if entry.count("=") > 1:
                raise ValueError(f"in_memory entry {entry!r} has more than one '='")
            path, _, size = entry.partition("=")
            if not path.startswith("/") or ":" in path or "," in path or "\n" in path:
                raise ValueError(
                    f"in_memory folder {entry!r} must be an absolute path without ':' or ','"
                )
            if size != "":
                found = re.fullmatch(r"(\d+)([kKmMgG]?)", size)
                if found is None:
                    raise ValueError(f"in_memory size {size!r} is not a size like 64m or 2g")
                amount = (
                    int(found.group(1))
                    * {
                        "": 1,
                        "k": 1024,
                        "m": 1024**2,
                        "g": 1024**3,
                    }[found.group(2).lower()]
                )
                if amount <= 0 or amount > 2 * 1024**3:
                    raise ValueError(f"in_memory size {size!r} is above 2 GiB")
        for name, item in self.env.items():
            if name in {"CI", "HOME", "PATH"}:
                raise ValueError(f"environment name {name!r} is set by udl itself")
            if name not in _SAFE_ENV_NAMES and _looks_like_secret(name):
                raise ValueError(f"environment name {name!r} looks like a secret")
            if mask_secrets(item) != item or _LOGIN_IN_URL.search(item) is not None:
                raise ValueError(f"the value of environment name {name!r} looks like a secret")
        return self


class Guard(_Model):
    """One guard: a command that checks a push or runs on request (62.4)."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", use_attribute_docstrings=True, hide_input_in_errors=True
    )

    command: Gate
    """Its argv, as udl runs it."""
    title: str = ""
    """A short title for the guard."""
    on: Literal["push", "request"] = "push"
    """When it runs: before each push, or only when asked for."""
    required: bool = True
    """Whether a failure stops the push."""
    enabled: bool = True
    """Whether it is switched on."""
    paths: list[str] = Field(default_factory=list)
    """Globs of files it runs for; empty: always."""
    step: PositiveInt = 1
    """Its step: starts when the step before has passed; guards of one step run side by side."""
    within: Annotated[PositiveInt, Field(le=1440)] | None = None
    """Its time limit in minutes, 1 to 1440 (None: the host's gate limit)."""
    memory: PositiveInt | None = None
    """Its memory limit in bytes (None: the host's gate limit)."""
    env: dict[str, str] = Field(default_factory=dict)
    """Plain environment values for it; a name or value that looks like a secret is refused."""
    run_in: Literal["host", "container"] | None = None
    """Where it runs: the host, or a container (None: the project's or repo's default)."""
    image: str | None = None
    """The container image, for a guard that runs in a container."""
    image_tag: str | None = None
    """The tag an image digest came from (for asking whether a newer one is out)."""
    containerfile: str | None = None
    """A Containerfile path in the repo, for a guard that runs in a container."""
    network: Literal["open", "none"] = "open"
    """A container guard's network: open, or none."""
    services: dict[str, Service] = Field(default_factory=dict)
    """Helper services started on the job's own network for this guard (62.6)."""

    @model_validator(mode="after")
    def _container_needs_an_image(self) -> Guard:
        if self.run_in == "container":
            has_image = self.image is not None and self.image.strip() != ""
            has_file = self.containerfile is not None and self.containerfile.strip() != ""
            if has_image == has_file:
                raise ValueError(
                    "a guard that runs in a container needs an image or a containerfile, "
                    "exactly one"
                )
            if (has_file and (self.containerfile or "").startswith("/")) or (
                has_file and ".." in (self.containerfile or "").split("/")
            ):
                raise ValueError("a containerfile path must be inside the repo")
        elif self.image is not None or self.containerfile is not None:
            raise ValueError(
                "an image or containerfile is only for a guard that runs in a container"
            )
        if self.image is not None:
            check_image(self.image)
        if self.services and self.run_in == "host":
            raise ValueError("services are only for a guard that runs in a container")
        seen_env: dict[str, str] = {}
        for name in self.services:
            if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", name):
                raise ValueError(f"service name {name!r} must match [a-z][a-z0-9-]{{0,30}}")
            env_name = "".join(c if c.isalnum() else "_" for c in name).upper()
            if env_name in seen_env:
                raise ValueError(
                    f"services {seen_env[env_name]!r} and {name!r} give the same "
                    f"UDL_SERVICE_{env_name}_ name"
                )
            seen_env[env_name] = name
        return self

    @field_validator("env")
    @classmethod
    def _no_secret_env(cls, value: dict[str, str]) -> dict[str, str]:
        for name, item in value.items():
            if name in {"CI", "HOME", "PATH"}:
                raise ValueError(f"environment name {name!r} is set by udl itself")
            if name not in _SAFE_ENV_NAMES and _looks_like_secret(name):
                raise ValueError(
                    f"environment name {name!r} looks like a secret: guards take plain values, "
                    "not secrets (put a secret in the account's credentials)"
                )
            if mask_secrets(item) != item or _LOGIN_IN_URL.search(item) is not None:
                raise ValueError(
                    f"the value of environment name {name!r} looks like a secret: guards take "
                    "plain values, not secrets (put a secret in the account's credentials)"
                )
        return value


GuardValue = Guard | Literal["off"]
"""A repo guard: a Guard, or `off` to switch a project's guard off there."""

_GATE: TypeAdapter[Gate] = TypeAdapter(Gate)
_CHECKS: TypeAdapter[dict[str, Gate]] = TypeAdapter(dict[str, Gate])


def is_object_dict(value: object) -> TypeGuard[dict[str, object]]:
    """Whether `value` is a string-keyed dict (a record's raw fields)."""
    return isinstance(value, dict)


def guards_from_old(data: dict[str, object]) -> dict[str, object]:
    """Read an old repo's `gate` and `checks` as `guards` (62.4)."""
    if "guards" in data:
        if "gate" in data or "checks" in data:
            copy = dict(data)
            copy.pop("gate", None)
            copy.pop("checks", None)
            return copy
        return data
    if "gate" not in data and "checks" not in data:
        return data
    copy = dict(data)
    gate_raw = copy.pop("gate", None)
    checks_raw = copy.pop("checks", {})
    gate = _GATE.validate_python(gate_raw if gate_raw is not None else list(DEFAULT_GATE))
    checks = _CHECKS.validate_python(checks_raw)
    if "gate" in checks:
        raise ValueError("`gate` is taken: it is the repo's own gate, set in `gate`")
    guards: dict[str, Guard] = {
        "gate": Guard(command=gate, title="gate", on="push", required=True, step=1)
    }
    for name, command in checks.items():
        guards[name] = Guard(command=command, title=name, on="request", required=True, step=1)
    copy["guards"] = guards
    return copy


def default_repo_guards() -> dict[str, GuardValue]:
    return {
        "gate": Guard(command=list(DEFAULT_GATE), title="gate", on="push", required=True, step=1)
    }


def slugify(text: str) -> str:
    """`text` as a branch's tail: lower case, and anything but a letter or digit a dash."""
    slug = "".join(char.lower() if char.isalnum() else "-" for char in text.strip())
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug.strip("-")


def branch_pattern_problem(pattern: str) -> str | None:
    """What is wrong with `pattern` as a repo's branch pattern, or None when it is one.

    Only udl's parts may be named ({type}, {key}, {slug}), each once; the pattern may not
    change how they are named (text before the first part, or after the last, would render
    the branches of two repos apart); and what a branch is made of must read as one git ref: no
    whitespace, no empty part, no trailing dot and nothing git reads specially."""
    # (The pattern's parts, once each, and its fixed text: the text is what a branch is, once
    # its parts are filled in, so it is checked as the text. The parts are read before anything
    # is rendered, so a pattern naming a part udl does not fill in is refused, not a KeyError.)
    try:
        parsed = list(string.Formatter().parse(pattern))
    except ValueError:
        return "is not a pattern (its braces do not match)"
    blocks = [field for _, field, _, _ in parsed if field is not None]
    unknown = [block for block in blocks if block not in BRANCH_PARTS]
    if unknown:
        return f"may only name {', '.join(BRANCH_PARTS)} (not {', '.join(unknown)})"
    fixed = render_branch(pattern, type="x", key="1", slug="x")
    if not blocks:
        return "names none of the parts udl fills in"
    if len(blocks) != len(set(blocks)):
        return "names one of its parts twice"
    first = pattern.split("{", 1)[0]
    if first:
        return "has text before its first part (a pattern begins with one, e.g. {type})"
    if pattern.rfind("}") < pattern.rfind("/"):
        return "has text after its last part (a pattern ends with a part, e.g. {slug})"
    if any(char.isspace() for char in fixed) or "\\" in fixed:
        return "is one branch name, with no spaces"
    if fixed.startswith(("/", ".")) or fixed.endswith(("/", ".")):
        return "does not start or end with / or ."
    if "//" in fixed or "@{" in fixed:
        return "has no empty part or @{"
    # (What git refuses, on the branch as it renders: a component that begins with a dot or at,
    # one that ends in `.lock`, and `..` anywhere. `.locker` and `x.lock-1` are both fine.)
    for part in fixed.split("/"):
        if part.startswith((".", "@")):
            return "has no part starting with . or @"
        if part.endswith(".lock"):
            return "has no part ending in .lock"
    if ".." in fixed:
        return "has no part with .. in it"
    if not render_branch(pattern, type="feat", key="1.1", slug="x"):
        return "renders an empty branch name"
    return None


def render_branch(pattern: str, *, type: str, key: str, slug: str) -> str:  # noqa: A002 - (as a pattern names it)
    """The pattern with udl's parts filled in: the task's kind of change, its key and its slug."""
    return pattern.format(type=type, key=key, slug=slugify(slug))


def _checked_branch_pattern(pattern: str) -> str:
    """A repo's branch pattern, as udl can render it. Raises ValueError otherwise."""
    problem = branch_pattern_problem(pattern)
    if problem is not None:
        raise ValueError(f"a repo's branch pattern {problem}")
    return pattern


def _promotion(branches: list[str]) -> list[str]:
    """The branches after a repo's base, in order: no branch twice."""
    if len(branches) != len(set(branches)):
        raise ValueError("names one of its branches twice")
    return branches


CheckedBranchPattern = Annotated[BranchPattern, AfterValidator(_checked_branch_pattern)]
"""A branch pattern, checked: only udl's parts, once each, and one git ref."""

Promotion = Annotated[list[BranchName], AfterValidator(_promotion)]
"""The branches after the repo's base, in order (e.g. ["rc", "main"]); each once."""


class Project(_Model):
    """A body of work (udl, liively): its repos and its merge policy.

    `promotion` names the branches after the repo's base, in order (e.g. ["rc", "main"]); a
    project whose base is its last branch (udl's `main`) has none, and its reviewer's merge is
    its review. `rules` is the markdown every agent on this project is given: the ground rules."""

    name: Name
    """What the project is called (unique; e.g. udl)."""
    title: Title
    """How it is shown (e.g. udl)."""
    description: Markdown = ""
    """What it is, in a line or two."""
    merge: MergePolicy = MergePolicy.HUMAN
    """Who merges a ready PR (O-D3)."""
    promotion: Promotion = Field(default_factory=list)
    """The branches after the repo's base, in order (e.g. ["rc", "main"]); empty for udl."""
    review_bot: str | None = None
    """The review bot's login, whose verdict a ready PR waits on (e.g. claude[bot])."""
    rules: Markdown = ""
    """The ground rules, as markdown, given to every agent on this project."""
    auto_merge: bool = False
    """Whether a merger merges this project's ready pulls by itself (28.7; set only by
    `orch_set_auto_merge`)."""
    merger: str | None = None
    """The agent that merges them: a reviewer or a manager of this project (28.7)."""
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
    def _container_default(self) -> Project:
        if self.run_in == "container" and not (self.image or self.containerfile):
            raise ValueError(
                "a project whose guards run in a container needs an image or a containerfile"
            )
        if self.run_in != "container" and (
            self.image is not None or self.containerfile is not None
        ):
            raise ValueError("an image is only for guards that run in a container")
        return self


DEFAULT_GUARD_FILES: tuple[str, ...] = (
    "Makefile",
    "package.json",
    "pyproject.toml",
    "Containerfile",
    ".github/workflows/**",
)


class ProjectChanged(BaseModel):
    """What orch publishes when a project's auto merge changes (28.7): on or off, and whose."""

    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)

    project: str
    """The project, by name."""
    auto_merge: bool
    """Whether a merger now merges its ready pulls by itself."""
    merger: str | None = None
    """The agent that merges them."""


PROJECT_CHANGED: Final = EventType(
    name="orch.project.changed",
    data=ProjectChanged,
    summary="A project's auto merge was turned on or off",
    example=ProjectChanged(project="udl", auto_merge=True, merger="claude"),
    subject=lambda event: (
        f"{event.project}: auto merge "
        f"{'on, by ' + (event.merger or '?') if event.auto_merge else 'off'}"
    ),
    source="orch",
)
"""What orch publishes when a project's auto merge changes (28.7)."""


class Repo(_Model):
    """A GitHub repository of a project: where it is, what it is called, its base branch, its
    gate, its main checkout on each host, and how its task branches are named."""

    project: Name
    """The project it belongs to."""
    name: Name
    """What the repo is called within the project (unique with its project)."""
    github: GitHubSlug
    """Its GitHub repository: owner/repo."""
    account: GitHubAccount
    """The github account udl reaches it through (25.4)."""
    base_branch: BranchName = "main"
    """The branch PRs go into."""
    sign_commits: bool | None = None
    """Whether udl signs the commits it pushes (None: as soon as its account has a signing key)."""
    guards: dict[Name, GuardValue] = Field(default_factory=default_repo_guards)
    """Its guards (62.4): name → Guard, or off; the old `gate` and `checks` are read as guards."""
    tests: dict[Name, TestCommand] = Field(default_factory=dict)
    """Named test commands an agent may run (63.7): name → command."""
    gate_cleanup: Gate | None = None
    """An argv run in the worktree after a gate that was stopped (by its memory cap or its time,
    27.12): what such a run leaves behind is cleared before the agent is told. None: nothing."""
    checkouts: dict[HostName, str] = Field(default_factory=dict)
    """Host name → the main checkout's path there (empty: udl does not know where it is yet)."""
    branch_pattern: CheckedBranchPattern = DEFAULT_BRANCH_PATTERN
    """How its task branches are named: {type}/{key}-{slug} (23.1)."""
    run_in: Literal["host", "container"] | None = None
    """Where its guards run by default: the host or a container (None: the project's, else host)."""
    image: str | None = None
    """The container image for its guards that run in a container."""
    containerfile: str | None = None
    """A Containerfile path in the repo, for its guards that run in a container."""

    @model_validator(mode="after")
    def _container_default(self) -> Repo:
        if self.run_in == "container" and not (self.image or self.containerfile):
            raise ValueError(
                "a repo whose guards run in a container needs an image or a containerfile"
            )
        if self.run_in != "container" and (
            self.image is not None or self.containerfile is not None
        ):
            raise ValueError("an image is only for guards that run in a container")
        return self

    def branch(self, *, type: str, key: str, slug: str) -> str:  # noqa: A002 - (as its pattern names it)
        """The branch for a task of this repo: its pattern with `type`, `key` and `slug` in it.

        The slug is slugified (lower case, dashes), so a task's title is a branch's tail."""
        return render_branch(self.branch_pattern, type=type, key=key, slug=slug)

    @model_validator(mode="before")
    @classmethod
    def _read_old_gate_and_checks(cls, value: object) -> object:
        if is_object_dict(value):
            return guards_from_old(value)
        return value


class Principal(_Model):
    """Who is acting: a person, an agent, or udl itself.

    A person is `user:<handle>`; an agent is one of udl's agents (`ernie-c`), or the reviewer
    (`reviewer`), whose merge is a review."""

    kind: Literal["human", "agent", "system"]
    """What kind of caller it is."""
    name: str = ""
    """Who it is: an agent's name, or `user:<handle>`; empty for udl itself."""
    role: Role | None = None
    """What it is doing (the operation it calls: `ready`, `block`, `merge`), or None."""

    @property
    def is_human(self) -> bool:
        """Whether a person is acting (the reviewer's own merge, a human's cancel).

        By its `kind`, not its name: an agent called `user:x` is an agent, and is held to the
        rules the agents are."""
        return self.kind == "human"

    @property
    def is_reviewer(self) -> bool:
        """Whether this is the reviewer agent (only it, or a human, reaches `done`)."""
        return self.kind == "agent" and self.name == "reviewer"

    @property
    def who(self) -> str:
        """How it is written in a note: an agent's name, or `user:<handle>`."""
        return self.name or "udl"


class Feature(_Model):
    """A goal with a spec: the top tier (udl's 26.3, or an imported 22)."""

    project: Name
    """The project it belongs to."""
    key: Key
    """Its key within the project (`F-<n>`, or an imported key like `22`)."""
    title: Title
    """What it is, in a line."""
    spec: MarkdownSpec = ""
    """Its spec, as markdown."""
    status: FeatureStatus = "planned"
    """Where it is: its own setting, or what its tasks make it (orch.records)."""
    order: int = 0
    """Where it sits among its project's features."""


PullStateWord = Literal["open", "closed", "merged"]
"""Where a pull is (GitHub's own word: a merged pull is never closed)."""
PullChecksWord = Literal["pass", "fail", "pending", "none"]
"""How a pull's checks are, in one word."""
PullReviewWord = Literal["approved", "changes", "pending", "none"]
"""How a pull's review is, in one word."""


class PullReader(Protocol):
    """What refreshing a pull needs of a service: udl's own `github_get_pull` operation.

    It is udl's `UDLService.call` (an operation's name and its request, as plain data), so the
    hub's service is a PullReader and so is a test's fake of one."""

    async def call(self, name: str, request: BaseModel | Mapping[str, object]) -> BaseModel:
        """Run the operation called `name` with `request`."""
        ...


class PullState(_Model):
    """What a pull link keeps: where a pull is, its head, its checks and its review.

    `state` is GitHub's own word (open, closed or merged — merged is never closed), `checks` and
    `review` one word each for the pull, so a link says at a glance where its pull is. Each is a
    `Literal`: a word outside them is refused when the link is stored, not kept as a string that
    reads as nothing."""

    state: PullStateWord = "open"
    """Where the pull is: open, closed or merged."""
    head_sha: str = ""
    """The commit at its head."""
    checks: PullChecksWord = "none"
    """How its checks are: pass, fail, pending or none."""
    review: PullReviewWord = "none"
    """How its review is: approved, changes, pending or none."""
    unverified: str = ""
    """Why GitHub does not show its head as verified (empty: verified, not said, or unsigned)."""


class Link(_Model):
    """A typed pointer from a feature or a task to something else (26.4); a question's and an
    action's, with 28.x.

    `url` is the canonical form (a `udl:` URL for an internal kind, so a task's link is
    `udl:task/udl/26.2`), and `state` is what is known about it — for a pull its `state`,
    `head_sha`, `checks` and `review`."""

    owner_kind: OwnerKind
    """What it hangs on."""
    owner: str
    """What it hangs on, by key (the task's key, `Q-7`)."""
    link_kind: LinkKind
    """What it points at (not `kind`: a record's `kind` is the name of its kind)."""
    url: URLText
    """The canonical form of the URL it points at."""
    title: Text = ""
    """What it is called, when it has been seen."""
    state: PullState = Field(default_factory=PullState)
    """What is known about it (for a pull: its state, head sha, checks and review)."""
    added_by: Text = ""
    """Who added it (an agent, `user:<handle>`, or `scan`)."""


class Task(_Model):
    """One piece of a feature that one agent (or one human) does, usually one PR."""

    project: Name
    """The project it belongs to."""
    feature: Key
    """The feature it is part of (its key: a task always links back)."""
    key: Key
    """Its key within the project (`<feature key>.<n>`, or the key it was given)."""
    title: Title
    """What it is, in a line."""
    spec: MarkdownSpec = ""
    """Its spec, as markdown (its card, when it was imported)."""
    task_kind: TaskKind = "build"
    """What kind of work it is: a build, a person's, or a review's. (Not `kind`: a record's
    `kind` is the name of its kind, and a field may not shadow it.)"""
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
    """The branch it is done on (its repo's branch pattern), once it has one."""
    worktree: str | None = None
    """The worktree it is done in, once the dispatcher has made one."""
    stacked_on: str | None = None
    """The task below this one, by key, when its branch is built on that task (63.4)."""
    base_sha: str | None = None
    """The commit this task's branch was made off, when it is stacked on another task (63.4)."""
    updated_by: str = ""
    """Who last moved it (a role, or an agent's name)."""
    size: Size | None = None
    """How big it is (None: not sized yet)."""
    tags: list[Tag] = Field(default_factory=list)
    """What it is, for finding it again (29.15): lowercase slugs, sorted and without repeats, so
    two tasks with the same tags read the same. A set in meaning; a list in storage, as `needs`
    is, because every database plugin keeps a record as JSON."""

    @computed_field
    @property
    def points(self) -> int | None:
        """What its size is worth (None while it has no size)."""
        return POINTS[self.size] if self.size is not None else None


class Sized(Protocol):
    """What a total needs of a task: how big it is, and where it is (a shape's or a record's)."""

    @property
    def size(self) -> Size | None:
        """How big it is (None: not sized yet)."""
        ...

    @property
    def state(self) -> str:
        """Where it is (the Concepts table)."""
        ...


class Totals(_Model):
    """What a feature's or a project's tasks come to, in points (26.8) and in tasks (45.19): the
    tasks nobody is going to do (cancelled) are not counted, and the ones without a size are
    counted instead."""

    points: NonNegativeInt = 0
    """The points of every sized task."""
    points_merged: NonNegativeInt = 0
    """The points of the tasks that are merged or done."""
    points_ready: NonNegativeInt = 0
    """The points of the tasks whose PRs are green, waiting to be merged."""
    unsized: NonNegativeInt = 0
    """How many of its tasks have no size yet."""
    tasks: NonNegativeInt = 0
    """How many tasks it has (cancelled ones not counted)."""
    tasks_merged: NonNegativeInt = 0
    """How many of its tasks are merged or done."""

    @classmethod
    def of(cls, tasks: Iterable[Sized]) -> Self:
        """`tasks` counted: what is done, what is ready, what has no size, and how many there
        are."""
        points = merged = ready = unsized = count = merged_count = 0
        for one in tasks:
            if one.state == CANCELLED:
                continue
            count += 1
            if one.state in (MERGED, DONE):
                merged_count += 1
            if one.size is None:
                unsized += 1
                continue
            points += POINTS[one.size]
            if one.state in (MERGED, DONE):
                merged += POINTS[one.size]
            elif one.state == READY:
                ready += POINTS[one.size]
        return cls(
            points=points,
            points_merged=merged,
            points_ready=ready,
            unsized=unsized,
            tasks=count,
            tasks_merged=merged_count,
        )


# ---------------------------------------------------------------------------------------------
# Human actions (28.2)
# ---------------------------------------------------------------------------------------------


class NoteInfo(_Model):
    """A note as an operation answers it (the record is orch.records.Note)."""

    id: UUID | None = None
    """The note's id (what a reply names)."""
    note_kind: NoteKind
    """What kind of note it is."""
    text: MarkdownSpec
    """What it says, as markdown."""
    author: Text = "udl"
    """Who wrote it: an agent, `user:<handle>`, or `udl`."""
    at: AwareDatetime
    """When it was written."""
    reply_to: UUID | None = None
    """The note this one replies to, when it is a reply (one level deep)."""
    mentions: list[Mention] = Field(default_factory=list[Mention])
    """The models this note asked with `@` (a choice, never searched from the text)."""
    asked_by: str = ""
    """Who asked the mentions, when there are any."""
    runs: list[MentionRunInfo] = Field(default_factory=list[MentionRunInfo])
    """The answer runs for this note's mentions (66.2)."""


class Action(_Model):
    """Something only a person can do, with a result line (human-comms.md's "To action").

    `when` is `now`, `after` a task (it becomes `now` when that task merges), or `later`; `task`
    is the task it is about, when it is about one, and the result of finishing it is written
    there as a note."""

    key: Key
    """Its key within the project (`A-<n>`)."""
    project: Name
    """The project it belongs to."""
    title: Title
    """What is to be done, in a line."""
    text: Markdown = ""
    """What it says, as markdown (what to do, and why)."""
    when: ActionWhen = ActionWhen.NOW
    """When it is due: now, after a task, or later."""
    after: Key | None = None
    """The task it waits for, while `when` is `after` (it becomes `now` when that one merges)."""
    task: Key | None = None
    """The task it is about, when it is about one (the result is written there)."""
    agent: Name | None = None
    """The agent it is about, when it is about one (44.2's model ask)."""
    assignee: str | None = None
    """Who it is for: a person (`user:<handle>`), an agent's name, a role (`role:<name>`) or a
    group (`group:<name>`), or None for whoever picks it up."""
    made_by: str = ""
    """Who made it: an agent's name, or `user:<handle>` (empty: udl itself)."""
    for_me: bool = False
    """Whether it is for the one who asked for it (directly, by a role, or in a group)."""
    returned: bool = False
    """Whether whoever it was for is not here any more, so that it is everybody's again."""
    state: ActionState = ActionState.OPEN
    """Where it is: open, done or dropped."""
    result: Markdown | None = None
    """What came of it: the result of finishing it, or why it was dropped."""
    notes: list[NoteInfo] = Field(default_factory=list[NoteInfo])
    """What was said on it, oldest first (66.1)."""


class SetActionRequest(_Model):
    """Adding something only a person can do (28.2)."""

    title: Title
    """What is to be done, in a line."""
    text: Markdown = ""
    """What it says, as markdown."""
    when: ActionWhen = ActionWhen.NOW
    """When it is due: now, after a task, or later."""
    after: Key | None = None
    """The task it waits for (only while `when` is `after`)."""
    task: Key | None = None
    """The task it is about, when it is about one."""
    assignee: str | None = None
    """Who it is for: a person (`user:<handle>`), an agent's name, a role (`role:<name>`) or a
    group (`group:<name>`). None: everybody who may write."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class ListActionsRequest(_Model):
    """Asking what is to be done, in the order it is due."""

    state: ActionState | None = None
    """Only the actions in this state (None: the open ones)."""
    when: ActionWhen | None = None
    """Only the actions due at this time (None: now, after and later)."""
    assignee: str | None = None
    """Only the actions for exactly this person, agent, role or group."""
    who: Literal["me", "all"] = "all"
    """`me`: only what is for the one who asks. `all`: what they made too, and for an owner or
    admin of the workspace what is for anybody."""
    project: Name | None = None
    """The project they are of (None: the only one, while udl has one)."""


class FinishActionRequest(_Model):
    """Finishing something only a person could do, with what came of it."""

    key: Key
    """The action to finish (`A-<n>`)."""
    result: Markdown
    """What came of it (written as a note on the task it is about)."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class UndoActionRequest(_Model):
    """Opening a finished action again, because it is not done after all (45.45)."""

    key: Key
    """The action to open again (`A-<n>`)."""
    why: Markdown = ""
    """Why (written behind the correction)."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class DropActionRequest(_Model):
    """Dropping something that is not going to be done, with the reason."""

    key: Key
    """The action to drop (`A-<n>`)."""
    reason: Markdown = ""
    """Why it is dropped."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class Actions(_Model):
    """What is to be done, in the order it is due (28.2)."""

    project: Name
    """The project they are of."""
    actions: list[Action] = Field(default_factory=list[Action])
    """The actions, now first, then after, then later (empty: nothing to do)."""


# ---------------------------------------------------------------------------------------------
# Questions (28.1)
# ---------------------------------------------------------------------------------------------


class QuestionState(StrEnum):
    """Where a question is: waiting for an answer, answered, or closed without one."""

    OPEN = "open"
    ANSWERED = "answered"
    CLOSED = "closed"


class ChatAbout(_Model):
    """What a chat belongs to (66.3): the item, the note in its thread and a quoted line."""

    item: str = ""
    """The item it is about, as `task:<project>:<key>` (empty: no item)."""
    note: UUID | None = None
    """The note in the thread it was opened from, when one was."""
    quote: Markdown = ""
    """The quoted text, when the chat was opened from a selection."""


class ChatPermissionState(StrEnum):
    """Where a chat's permission is: waiting for the person, allowed, or denied."""

    PENDING = "pending"
    ALLOWED = "allowed"
    DENIED = "denied"


class Question(_Model):
    """Something an agent cannot answer itself (28.1): what it asked, of whom, and what came of
    it.

    `to` is who it is asked of (`humans`: everybody who may answer); `blocking`
    says whether the task it was asked in waits for the answer. Its thread is its `Message`s."""

    key: Key
    """Its key within the project (`Q-<n>`)."""
    project: Name
    """The project it belongs to."""
    asked_by: str = ""
    """Who asked it: an agent's name, or `user:<handle>`."""
    to: str = "humans"
    """Who it is asked of: `humans`, a person (`user:<handle>`), an agent's name, a role
    (`role:<name>`) or a group (`group:<name>`)."""
    for_me: bool = False
    """Whether it is asked of the one who reads it (directly, by a role, or in a group)."""
    returned: bool = False
    """Whether whoever it was asked of is not here any more, so that it is everybody's again."""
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


class Message(_Model):
    """One thing said on a question (28.1): the question's own text first, then follow-ups."""

    text: Markdown
    """What it says, as markdown."""
    author: str = ""
    """Who said it: an agent's name, `user:<handle>`, or `udl`."""
    at: datetime
    """When it was said."""


class Questions(_Model):
    """Questions, oldest first (28.1)."""

    project: Name
    """The project they are of."""
    questions: list[Question] = Field(default_factory=list[Question])
    """The questions (empty: none match)."""


class AQuestion(_Model):
    """One question with everything about it: its thread, and what it names (28.1)."""

    question: Question
    """The question itself."""
    thread: list[Message] = Field(default_factory=list[Message])
    """What was said on it, oldest first (its own text first)."""
    tasks: list[Key] = Field(default_factory=list[Key])
    """The tasks it names (each one the answer is written on)."""
    features: list[Key] = Field(default_factory=list[Key])
    """The features it names (each one the answer is written on)."""
    notes: list[NoteInfo] = Field(default_factory=list[NoteInfo])
    """What was said on it, oldest first (66.1)."""


class AskRequest(_Model):
    """Asking something only the manager or a person can answer (28.1)."""

    task: Key
    """The task it is asked in."""
    title: Title
    """What it is, in a line."""
    text: Markdown = ""
    """What it says, as markdown (what it needs to know, and why it cannot go on)."""
    options: list[str] = Field(default_factory=list[str])
    """The answers it offers, when it offers any."""
    blocking: bool = False
    """Whether the task waits for the answer."""
    tasks: list[Key] = Field(default_factory=list[Key])
    """The other tasks it is about (the answer is written on each)."""
    features: list[Key] = Field(default_factory=list[Key])
    """The features it is about (the answer is written on each)."""
    to: str | None = None
    """Who it is asked of: `humans`, a person (`user:<handle>`), an agent's name, a role
    (`role:<name>`) or a group (`group:<name>`); only they see it. None: an agent's question
    goes to its manager when that one may answer, and any other to `humans`."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class BlockRequest(_Model):
    """Saying that only a person can do this (28.1): `orch_ask`, blocking."""

    task: Key
    """The task that cannot go on."""
    reason: Markdown
    """What is needed, and why the agent cannot do it itself."""
    to: str | None = None
    """Who it is asked of, as `orch_ask` takes it."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class AnswerRequest(_Model):
    """Answering a question (28.1): the answer is written on every task and feature it names."""

    key: Key
    """The question to answer (`Q-<n>`)."""
    answer: Markdown
    """The answer."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class UndoAnswerRequest(_Model):
    """Taking an answer back, so the question is open again (45.45)."""

    key: Key
    """The question whose answer was a mistake (`Q-<n>`)."""
    why: Markdown = ""
    """Why (written behind the correction)."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class ReplyRequest(_Model):
    """A follow-up on a question, from either side (28.1)."""

    key: Key
    """The question to reply on (`Q-<n>`)."""
    text: Markdown
    """What it says, as markdown."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class EscalateRequest(_Model):
    """Passing a question up, to the asker's manager's manager or to the humans (28.1)."""

    key: Key
    """The question to pass up (`Q-<n>`)."""
    why: str = ""
    """Why it is passed up (written into its thread)."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class CloseQuestionRequest(_Model):
    """Closing a question nobody answered, with what was done about it (28.1)."""

    key: Key
    """The question to close (`Q-<n>`)."""
    outcome: Markdown
    """What was done about it instead."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class ListQuestionsRequest(_Model):
    """Asking which questions are waiting, and of whom (28.1)."""

    state: QuestionState | None = QuestionState.OPEN
    """Only the questions in this state (None: every state)."""
    to: str | None = None
    """Only the questions asked of exactly this: `humans`, a person, an agent, a role or a
    group."""
    who: Literal["me", "all"] = "all"
    """`me`: only what is asked of the one who reads. `all`: what they asked too, a manager
    what its agents asked, and an owner or admin of the workspace every question."""
    task: Key | None = None
    """Only the questions asked in this task."""
    project: Name | None = None
    """The project they are of (None: the only one, while udl has one)."""


class GetQuestionRequest(_Model):
    """Reading one question with its thread (28.1)."""

    key: Key
    """The question to read (`Q-<n>`)."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


# ---------------------------------------------------------------------------------------------
# The queue's operations (27.3)
# ---------------------------------------------------------------------------------------------


class QueueEntry(_Model):
    """A task on a queue, as the operations answer with it: what a board shows, and nothing that
    is not needed to show it."""

    key: Key
    """Its key within the project (`27.3`)."""
    project: str = ""
    """The project it is in: a key is only unique within one, so a queue of every project's
    tasks says which (empty: the queue of one project, which need not repeat it)."""
    feature: Key
    """The feature it is part of (its key)."""
    title: Title
    """What it is, in a line."""
    state: State
    """Where it is (a queued task is on a queue; the one an agent is on is in progress)."""
    position: int | None = None
    """Its place in its queue (0 is the next one)."""
    assignee: str | None = None
    """An agent's name, or `user:<handle>`; None while it is nobody's."""
    repo: str | None = None
    """The repo it is done in, or None."""


class PushRequest(_Model):
    """Push a task's work (27.5): its branch to origin, then its pull request."""

    key: Key
    """The task whose work it is."""
    title: Title | None = None
    """The pull's title (None: the task's own)."""
    body: Markdown | None = None
    """What the pull says, as markdown (the task's key is added to it)."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""
    wait: bool = False
    """Hold until the gate job has ended (63.1: without it, the call answers at once with the
    queued job; a udl that does not serve runs the job itself)."""


class RunChecksRequest(_Model):
    """Run a repo check (63.2): the repo's gate, or a named check, in the task's worktree."""

    key: Key
    """The task whose worktree it runs in."""
    check: Name = "gate"
    """The check to run: `gate` (the repo's gate), or a name from the repo's `checks`."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""
    wait: bool = False
    """Hold until the check's gate job has ended (else answer at once with the queued job)."""


class RunTestRequest(_Model):
    """Run one of a repo's test commands (63.7): its argv and then `args`, in the worktree."""

    key: Key
    """The task whose worktree it runs in."""
    test: Name
    """The test name from the repo's `tests`."""
    args: list[str] = Field(default_factory=list[str])
    """Arguments appended to the test's argv, each a plain argument."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""
    wait: bool = True
    """Hold until the test job has ended (else answer at once with the queued job)."""


class TestCommand(_Model):
    """A test command a person set on a repo (63.7): an argv, and how long it may run."""

    argv: list[str] = Field(default_factory=list[str])
    """The command, as an argv (never a shell line)."""
    minutes: int = Field(default=10, ge=1, le=1440)
    """How long it may run before the reaper ends it."""


class GateRun(_Model):
    """The gate a push ran: how it ended, and the end of what it printed."""

    image: str | None = None
    """The image the guard ran in, by digest (None: ran on the host)."""
    exit_code: int
    """Its exit code (0: it passed, which is the only way a push goes on)."""
    output: str
    """The last of its output (the end, which is where a failure says why)."""
    seconds: float
    """How long it took, in seconds."""
    ended_at: AwareDatetime | None = None
    """When it ended (None: not recorded); a push reusing a passed gate says from when."""


class GateSummary(_Model):
    """One gate job in a list (63.1): what it is for and where it is."""

    id: UUID
    """The job's id."""
    project: Name
    """The project the task is in."""
    task: Key
    """The task whose gate this is."""
    agent: Name
    """The agent whose push or check it is."""
    host: HostName
    """The host whose lane runs it."""
    purpose: GatePurpose
    """Whether it is a push's gate or a named check."""
    check: str
    """The gate, or the name of a check."""
    sha: str
    """The commit the job runs on."""
    origin_sha: str
    """Origin's tip of the branch when we looked."""
    state: GateState
    """Where it is."""
    queued_at: AwareDatetime
    """When it was queued."""
    started_at: AwareDatetime | None = None
    """When it began running."""
    ended_at: AwareDatetime | None = None
    """When it ended."""
    exit_code: int | None = None
    """The gate's exit code, when it ran to one."""
    why: str = ""
    """Why it ended as it did."""
    pull: str = ""
    """The pull request's URL, when the push opened or updated one."""
    attempts: NonNegativeInt = 0
    """How many times it has started."""


class GateInfo(GateSummary):
    """One gate job, with the end of what it printed."""

    output: str = ""
    """The end of what it printed, through the service's secret masker."""


class GatesRequest(_Model):
    """The gate jobs to list (63.1), newest first."""

    project: Name | None = None
    """The project whose jobs are listed; name one when the caller may read several."""
    task: Key | None = None
    """Only this task's jobs."""
    host: HostName | None = None
    """Only this host's jobs."""
    limit: PositiveInt = 50
    """How many to list at most."""


class Gates(_Model):
    """Gate jobs, newest first (63.1)."""

    items: list[GateSummary] = Field(default_factory=list[GateSummary])
    """The jobs, newest first."""


class GetGateRequest(_Model):
    """One gate job, with its output (63.1)."""

    job: UUID
    """The job's id."""


class StopGateRequest(_Model):
    """Stop a waiting or running gate job (63.1)."""

    job: UUID
    """The job's id."""
    reason: Markdown = ""
    """Why it was stopped (kept in the job's `why`)."""


class FoundTestSummary(_Model):
    """A test an agent of udl started that udl found (63.8)."""

    id: UUID
    """udl's own id for it."""
    host: HostName
    """The host it runs on."""
    agent: Name
    """The agent whose session started it."""
    project: Name
    """The project the task is in."""
    task: Key
    """The task whose worktree it runs in."""
    name: str
    """The repo test's name."""
    command: str
    """The command it runs."""
    first_seen: AwareDatetime
    """When udl first saw it."""
    ended: bool = False
    """Whether stopping it ended the run (False: it was already gone)."""


class FoundTestsRequest(_Model):
    """The found tests to list (63.8)."""

    project: Name | None = None
    """The project whose found tests are listed."""
    task: Key | None = None
    """Only this task's found tests."""
    limit: PositiveInt = 50
    """How many to list at most."""


class FoundTests(_Model):
    """Found tests, newest first (63.8)."""

    items: list[FoundTestSummary] = Field(default_factory=list[FoundTestSummary])
    """The found tests."""


class StopTestRequest(_Model):
    """Stop a found test (63.8)."""

    test: UUID
    """udl's id for it."""
    reason: Markdown = ""
    """Why it was stopped."""


class PushResult(_Model):
    """What a push did: the branch it pushed, the gate it passed, and the pull it opened (or
    updated). Without waiting (63.1), the gate and pull may still be in the queued job."""

    project: Name
    """The project the task is of."""
    key: Key
    """The task whose work it is."""
    branch: BranchName
    """The branch it pushed."""
    gate: GateRun | None = None
    """The gate it passed first (None: a job is still queued or running)."""
    pull: str | None = None
    """The pull request's URL (None: not opened yet)."""
    job: UUID | None = None
    """The gate job's id (63.1)."""
    state: GateState | None = None
    """The job's state when the call answered."""
    ahead: int | None = None
    """How many gate jobs are before it on its host (63.1)."""


class TaskQueue(_Model):
    """One agent's queue: the tasks it is on, in the order it works them."""

    project: Name
    """The project the tasks are of."""
    agent: str
    """Whose queue it is: an agent's name, or `user:<handle>`."""
    tasks: list[QueueEntry] = Field(default_factory=list[QueueEntry])
    """Its tasks, in the order they will be worked (empty: it has nothing to do)."""


class SuggestRequest(_Model):
    """What is suggested next: a project's tasks, for one agent or for whoever is idle (27.4)."""

    project: Name | None = None
    """The project (None: the only one, as every task operation allows)."""
    agent: Name | None = None
    """Whose tasks to suggest (None: each task is paired with the idle agent it suits best)."""
    limit: PositiveInt = 10
    """How many to suggest at most."""


class Suggestion(_Model):
    """A task suggested next, with the agent it suits and why (27.4)."""

    task: Key
    """The task's key."""
    title: Title
    """What it is, in a line."""
    feature: Key
    """The feature it is part of (its key)."""
    agent: Name
    """The agent it suits best."""
    score: int
    """How well it suits it: higher comes first."""
    reasons: list[str] = Field(default_factory=list[str])
    """Why it was suggested, in the order they were counted."""
    stack_on: Key | None = None
    """The task whose branch it stacks on (its need is `ready`, not merged yet)."""


class Suggestions(_Model):
    """What is suggested next, best first (27.4)."""

    project: Name
    """The project they are of."""
    suggestions: list[Suggestion] = Field(default_factory=list[Suggestion])
    """The tasks suggested, best first (empty: nothing is ready to start)."""


class MyTaskNote(_Model):
    """A note on the task an agent is on, as `orch_my_task` answers with it (26.5)."""

    note_kind: NoteKind
    """What kind of note it is; `system` is what udl itself writes."""
    text: Markdown
    """What it says, as markdown."""
    author: str
    """Who wrote it: an agent's name, `user:<handle>`, or `udl`."""
    at: AwareDatetime
    """When it was written."""


class MyTaskResponse(_Model):
    """What an agent is on: the task, what it is for, and what it is told before it starts.

    Everything an agent's session is given at its start (27.7): the task and its place, its
    feature and the feature's spec, the task's own spec, its notes, and the project's rules.
    Its links are 26.4's, and are added when they are built."""

    task: QueueEntry | None = None
    """The task it is in progress on, or the first on its queue; None when there is none."""
    feature_spec: MarkdownSpec = ""
    """The spec of the feature the task is part of (empty when there is no task)."""
    spec: MarkdownSpec = ""
    """The task's own spec."""
    rules: MarkdownSpec = ""
    """The project's rules: the ground rules every agent on it is given."""
    notes: list[MyTaskNote] = Field(default_factory=list[MyTaskNote])
    """The task's notes, oldest first."""


class AssignTaskRequest(_Model):
    """Assigning a task to an agent, at the end of its queue or at a position in it."""

    key: Key
    """The task to assign (`27.3`)."""
    agent: str
    """Who takes it: an agent's name, or `user:<handle>` for a person's task."""
    position: int | None = None
    """Where in the queue it goes (None: its end)."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class ReorderQueueRequest(_Model):
    """Setting an agent's queue to exactly these keys, in this order."""

    agent: str
    """Whose queue it is: an agent's name, or `user:<handle>`."""
    keys: list[Key]
    """Its tasks, in the order they will be worked: every one on the queue, each once."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class UnassignTaskRequest(_Model):
    """Taking a task out of its agent's queue, back to open."""

    key: Key
    """The task to take out (`27.3`)."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class QueueRequest(_Model):
    """Asking what an agent's queue is."""

    agent: str
    """Whose queue it is: an agent's name, or `user:<handle>`."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class MyTaskRequest(QueueRequest):
    """Asking what an agent is to work next."""


# ---------------------------------------------------------------------------------------------
# Readiness (27.6)
# ---------------------------------------------------------------------------------------------


class ReviewStatus(StrEnum):
    """Where one of the review bot's items is: open, fixed, partly fixed, not fixed, or a new
    issue it found this round."""

    OPEN = "open"
    FIXED = "fixed"
    PARTIALLY_FIXED = "partially_fixed"
    NOT_FIXED = "not_fixed"
    NEW_ISSUE = "new_issue"


class ReviewItem(_Model):
    """One item of the review bot's comment: what it says, and where it is."""

    number: str = ""
    """Its number in the comment (`1`, or empty for a row without one)."""
    text: Markdown
    """What the item is, as the bot wrote it (its status word left out)."""
    status: ReviewStatus = ReviewStatus.OPEN
    """Where it is; anything but `fixed` keeps the pull from being ready."""


class Assessment(StrEnum):
    """What the review bot thinks of the pull as a whole."""

    APPROVE = "approve"
    """It says the pull is clear."""
    REQUEST_CHANGES = "request_changes"
    """It asks for changes."""
    UNKNOWN = "unknown"
    """It wrote no verdict, or one udl does not know (which never overrides an open item)."""


class ReviewVerdict(_Model):
    """A review bot's comment, read: its items, its assessment, and the commit it reviewed."""

    items: list[ReviewItem] = Field(default_factory=list[ReviewItem])
    """Its items, in the order it wrote them."""
    assessment: Assessment = Assessment.UNKNOWN
    """What it thinks of the pull as a whole."""
    reviewed_sha: str | None = None
    """The commit it says it reviewed (a follow-up names one; a first review does not)."""


class PullThread(_Model):
    """A review thread of a task's pull (45.61): what somebody said on a line of its diff, and
    what became of it. A repository may want every one closed before the pull merges."""

    id: str
    """Its id, which `orch_close_thread` takes."""
    path: str = ""
    """The file it is on."""
    line: int | None = None
    """The line it is on (None: the whole file)."""
    closed: bool = False
    """Whether it is closed (GitHub says resolved)."""
    outdated: bool = False
    """Whether its lines changed since it was opened."""
    author: str = ""
    """Who opened it."""
    text: Markdown = ""
    """What they said (its beginning, when it is long)."""
    answered_by: str = ""
    """Who answered last (empty: nobody, and then it is closed only with a reply)."""
    answer: Markdown = ""
    """What that answer says (its beginning, when it is long)."""
    url: str = ""
    """Its page on GitHub."""


PendingKind = Literal["checks", "mergeable", "bot"]
"""What a readiness is only waiting on: GitHub's checks, GitHub working out whether the pull
merges, or the review bot (27.10)."""


class Readiness(_Model):
    """Whether a pull may be merged for a task (27.6): ready or not, why not, and what the
    review bot still lists."""

    ready: bool
    """Whether it may be merged now."""
    held: bool = False
    """Whether it is held (`task.hold`) and otherwise ready: built now, merged later."""
    blockers: list[str] = Field(default_factory=list[str])
    """Why it may not be merged, in the order a person would look at them (empty: it may)."""
    open_items: list[ReviewItem] = Field(default_factory=list[ReviewItem])
    """The review bot's items it still lists as open (empty: nothing)."""
    threads: list[PullThread] = Field(default_factory=list[PullThread])
    """The pull's review threads that are open (`orch_close_thread` closes one)."""
    waited: float = 0.0
    """How long the answer waited for GitHub's checks and the review bot, in seconds (0: it did
    not: `orch_pr_status` without `wait`, 27.5)."""
    pending: list[str] = Field(default_factory=list[str])
    """The blockers that are only a matter of time (the checks still running, the review bot not
    done with this head, GitHub not knowing yet): what a wait can change, and the rest of
    `blockers` cannot (27.5)."""
    pending_kinds: list[PendingKind] = Field(default_factory=list[PendingKind])
    """What those are, for a caller that acts on them rather than reads them (27.10's `Wait`:
    `checks` and `mergeable` are GitHub's, `bot` is the review bot's)."""


class ReviewRequest(_Model):
    """A manager's verdict on a report's pull (27.8)."""

    key: Key
    """The task whose pull it is."""
    verdict: ManagerVerdict
    """`approve`, or `changes`."""
    reasons: Markdown = ""
    """Why, as markdown: what it checked, or the changes it wants."""
    head: str | None = None
    """The commit it read (None: the pull's head as udl last read it)."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class Reviewed(_Model):
    """A review, as `orch_review_task` answers with it."""

    project: Name
    """The project it is in."""
    task: Key
    """The task whose pull it is about."""
    head: str
    """The commit it is about."""
    verdict: ManagerVerdict
    """What the manager says."""
    reasons: Markdown = ""
    """Why."""
    state: State | None = None
    """Where the task is after it: `in_progress` when a merger asked changes of a ready pull
    (28.7), otherwise where it was."""
    by: str = ""
    """The manager's name."""
    at: AwareDatetime
    """When it said so."""


class ReadinessRequest(_Model):
    """Asking whether a task's pull may be merged (27.6)."""

    key: Key
    """The task whose pull is asked about (`27.6`)."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class PrStatusRequest(_Model):
    """Asking whether a task's pull is ready, and holding until it is (27.5)."""

    key: Key
    """The task whose pull is asked about."""
    wait: bool = False
    """Whether to hold until GitHub's checks and the review bot have finished with this head
    (an answer that is not ready for another reason comes at once: waiting would not change
    it)."""
    minutes: PositiveInt | None = None
    """How long the wait may take, in minutes (None: orch's `wait_minutes`)."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class CloseThreadRequest(_Model):
    """Closing a finished review thread of a task's pull (45.61)."""

    key: Key
    """The task whose pull it is on."""
    thread: str = Field(min_length=1)
    """The thread, by id (`orch_readiness` and `orch_merge_list` give the open ones)."""
    reply: Markdown = ""
    """What became of it, written in it first (needed when nobody answered it yet)."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class ReadyRequest(_Model):
    """Marking a task's pull ready: the task, and the note to write with it (27.6)."""

    key: Key
    """The task whose pull is ready (`27.6`)."""
    note: MarkdownSpec = ""
    """What to write as the task's `progress` note (empty: a line saying it is ready)."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class MergerState(StrEnum):
    """What a merger is doing with a row (28.7): the one it is reviewing, the ones next in its
    queue, and one it asked changes of."""

    REVIEWING = "reviewing"
    """The first ready pull: the one the merger is on."""
    NEXT = "next"
    """Ready, and next in the merger's queue."""
    CHANGES_ASKED = "changes asked"
    """It reviewed this head and asked for changes: it waits on its agent, not on the merger."""


class MergeRow(_Model):
    """One task in a merge list (28.3): its pull, where it is, and what it waits on."""

    project: Name
    """The project it is in."""
    task: Key
    """The task's key."""
    feature: Key
    """The feature it belongs to."""
    title: Title
    """What it is, in a line."""
    repo: str
    """Its repo, in full (`owner/name`)."""
    number: int
    """Its pull's number."""
    url: str
    """Its pull's page."""
    sha: str
    """The commit at its pull's head."""
    checks: PullChecksWord = "none"
    """How its pull's checks are: pass, fail, pending or none."""
    review: PullReviewWord = "none"
    """What its pull's review says: approve, changes, commented or none."""
    merged_by: str = ""
    """Who merged it (a done row's; empty for one not merged)."""
    state: State
    """Where the task is."""
    merger: MergerState | None = None
    """What the merger is doing with it (28.7; None while auto merge is off)."""
    needs: list[Key] = Field(default_factory=list[Key])
    """The tasks that must be merged first, by key."""
    blockers: list[str] = Field(default_factory=list[str])
    """Why it may not be merged yet (empty: it may)."""
    threads: list[PullThread] = Field(default_factory=list[PullThread])
    """Its pull's review threads that are open."""
    hold: bool = False
    """Whether it is held: built now, merged later."""
    since: AwareDatetime | None = None
    """When it reached where it is: ready, or merged."""
    followed: list[Key] = Field(default_factory=list[Key])
    """The tasks that needed it (what followed a merge: they rebase and push again)."""
    guard_files: list[str] = Field(default_factory=list[str])
    """The guard files this task's push changed (it changes its own checks)."""


class AgentRole(StrEnum):
    """What an agent does: implements tasks, manages agents, or reviews their work."""

    IMPLEMENTER = "implementer"
    MANAGER = "manager"
    REVIEWER = "reviewer"


class AgentStatus(StrEnum):
    """What an agent is doing now (derived from its session: never stored)."""

    IDLE = "idle"  # nothing running
    WORKING = "working"  # its session is starting, or running
    WAITING = "waiting"  # it answered, or its session failed and a person is being asked
    LIMITED = "limited"  # its harness's quota is spent, until its session says when
    OFFLINE = "offline"  # its host did not answer (27.7)
    PAUSED = "paused"  # a person paused it: nothing is dispatched to it


class HealthKind(StrEnum):
    """What is wrong with a host (27.13): one issue per kind, while it lasts."""

    MEMORY = "memory"  # too little memory available
    SWAP = "swap"  # nearly all swap used
    IO = "io"  # disk I/O pressure high (a full suite or five)
    DISK = "disk"  # a disk udl uses is nearly full
    BTRFS_UNALLOCATED = "btrfs_unallocated"  # btrfs cannot allocate: every write fails
    BTRFS_METADATA = "btrfs_metadata"  # btrfs metadata is nearly all used


class DiskHealth(_Model):
    """One disk a host keeps udl's work on (27.13): what it has left, and on btrfs, what it can
    still allocate. A measure the filesystem cannot give is None ("not measured"), never zero."""

    path: str
    """The path udl uses there (a host's work directory, or a repo's checkout)."""
    filesystem: str | None = None
    """Its filesystem (`ext4`, `btrfs`, `apfs`), when the host says."""
    mount: str | None = None
    """The mount point it is on, when the host says: two paths on one mount are one disk, and a
    btrfs balance is run on the mount."""
    free: int | None = None
    """Bytes free to udl (`df`)."""
    size: int | None = None
    """Its size in bytes."""
    unallocated: int | None = None
    """On btrfs: bytes not allocated to any chunk, which is what a write needs
    (`btrfs filesystem usage`); None elsewhere."""
    metadata_used: int | None = None
    """On btrfs: metadata allocated, in bytes."""
    metadata_total: int | None = None
    """On btrfs: metadata allocated and free, in bytes."""


class HarnessHealth(_Model):
    """One harness service's memory, as its unit reports it (27.13)."""

    unit: str
    """The unit's name (`udl-opencode-<agent>.service`)."""
    memory_current: int | None = None
    """What it is using now, in bytes (None: not measured, or the unit is not there)."""
    memory_max: int | None = None
    """Its cap in bytes (None: no cap, or not measured)."""


class HealthIssue(_Model):
    """Something wrong with a host (27.13), with what to do about it."""

    host: Name
    """The host it is on."""
    kind: HealthKind
    """What is wrong."""
    detail: str
    """The numbers, in a line: `1 GiB available, under the 2 GiB it needs`."""
    hint: str
    """What a person can do about it."""


class HostHealth(_Model):
    """What a host's health check found (27.13): its measures, its disks, its harnesses, its
    gates, and the issues they make. A measure the host cannot give is None."""

    host: Name
    """The host."""
    memory_available: int | None = None
    """Bytes available for a program (`/proc/meminfo`'s MemAvailable)."""
    swap_used: int | None = None
    """Bytes of swap in use."""
    swap_total: int | None = None
    """Bytes of swap there are (0: none)."""
    io_pressure: float | None = None
    """`/proc/pressure/io`'s `some avg60`, in percent."""
    disks: list[DiskHealth] = Field(default_factory=list[DiskHealth])
    """Every path udl uses on the host."""
    harnesses: list[HarnessHealth] = Field(default_factory=list[HarnessHealth])
    """Each harness service's memory."""
    gates_running: int = 0
    """Gate runs going on the host now."""
    gates_allowed: int = 1
    """How many it runs at once (`gates_per_host`)."""
    issues: list[HealthIssue] = Field(default_factory=list[HealthIssue])
    """What the thresholds make of these numbers: empty when the host is healthy."""
    at: AwareDatetime
    """When it was read."""


class HostHealthRequest(_Model):
    """Asking how the hosts are (27.13)."""

    host: Name | None = None
    """One host (None: every host udl knows)."""


class HostHealthList(_Model):
    """What the health check found, per host (27.13): what `udl orch hosts health` shows."""

    hosts: list[HostHealth] = Field(default_factory=list[HostHealth])
    """One per host, in the order udl knows them."""


class MergeList(_Model):
    """What there is to merge (28.3), as a person reads it: the ready ones in merge order (grouped
    by repo), the ones still coming (with what they wait on), the held ones, and what merged
    lately."""

    ready: list[MergeRow] = Field(default_factory=list[MergeRow])
    """Ready to merge, grouped by repo, each after what it needs."""
    coming: list[MergeRow] = Field(default_factory=list[MergeRow])
    """With an open pull that is not ready yet, each with its blockers."""
    held: list[MergeRow] = Field(default_factory=list[MergeRow])
    """Held (built now, merged later), each with its hold as its blocker."""
    done: list[MergeRow] = Field(default_factory=list[MergeRow])
    """Merged in the last 14 days, with what followed each."""
    auto_merge: bool = False
    """Whether a merger merges this project's ready pulls by itself (28.7)."""
    merger: str | None = None
    """The agent that merges them (28.7)."""


class ModelOutageShape(_Model):
    """One model an agent cannot use now (44.1): what is out, and when it may be back."""

    model: str
    """The model that is out."""
    until: AwareDatetime
    """When it may be used again."""
    why: str = ""
    """What the harness said was wrong."""
    since: AwareDatetime
    """When the outage began."""


class AgentLine(_Model):
    """What an agent is doing, in a line (28.4's inbox strip): who it is, what it is, and what it
    is on — derived from its session, never stored."""

    name: Name
    """Its name."""
    title: Title
    """How it is shown."""
    role: AgentRole
    """What it does: implements, manages, or reviews."""
    state: AgentStatus
    """What it is doing now, from its session."""
    task: Key | None = None
    """The task it is on, when it is on one (None: it has none, or its manager has no task)."""
    since: AwareDatetime | None = None
    """When its session last changed (when it started, or answered): None when it has none."""
    line: str = ""
    """It, in a line: `deepseek-a — implementing 27.10`, or `claude — idle` (what the inbox
    strip shows; the app writes it, so the API and MCP answer it too)."""
    usage: str = ""
    """What it has left, in a line (27.15: `$3.36 of $8 left`, or `412 of 1,000 requests left,
    resets …`); empty when it has nothing to measure."""
    current_model: str = ""
    """The model it is on now: its session's, or its first choice when it has none (44.2)."""
    switched_from: str = ""
    """The model it switched from, when its session is on another model (44.2)."""
    outages: list[ModelOutageShape] = Field(default_factory=list[ModelOutageShape])
    """The models that are out for it now, earliest back first (44.2)."""
    models_out_until: AwareDatetime | None = None
    """When every model it may use is out, the earliest time one is back (44.2); None when at
    least one is usable."""


def agent_line(name: str, role: AgentRole, state: AgentStatus, task: str | None) -> str:
    """An agent in a line (28.4's inbox strip): `deepseek-a — implementing 27.10`, or
    `claude — idle`."""
    what = {
        AgentRole.IMPLEMENTER: "implementing",
        AgentRole.REVIEWER: "reviewing",
        AgentRole.MANAGER: "managing",
    }
    if task is not None and state is AgentStatus.WORKING:
        return f"{name} — {what[role]} {task}"
    return f"{name} — {state.value}"


class HostLine(_Model):
    """A host that is held, in a line (27.13): what the inbox's strip shows beside the agents."""

    name: Name
    """The host."""
    held: bool = True
    """Whether new turns and gates are held there (False: it is in trouble and udl only tells)."""
    line: str = ""
    """It, in a line: `jeff-wiggle — held: btrfs unallocated, disk`."""


class InboxRequest(_Model):
    """Asking for the inbox: everything that waits on a person (28.4)."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", populate_by_name=True, use_attribute_docstrings=True
    )

    project: Name | None = None
    """The project it is of (None: the only one, while udl has one)."""
    who: Literal["me", "all"] | None = None
    """Whose inbox: `me` for the current person's own, `all` for everything. None is `me` for
    a person and `all` for the server's owner and agents."""
    pulls: bool = True
    """Whether to read the pulls too. Without them (a page that shows none), GitHub is not asked,
    and the merge list is empty."""


class Inbox(_Model):
    """The three lists a person reads today in human-comms.md, in one answer: what is ready to
    merge, what is being asked, and what only a person can do — with what every agent is doing
    beside them (28.4). It reads: nothing changes."""

    project: Name | None = None
    """The project it is of, or None when the caller may read none (an empty inbox)."""
    who: Literal["me", "all"]
    """Whose inbox this is: `me` or `all` (the default the server used)."""
    merge: MergeList
    """Ready to merge (28.3's own list: ready, coming, held, done)."""
    auto_merge: bool = False
    """Whether a merger merges the ready ones by itself (28.7)."""
    merger: str | None = None
    """The agent that merges them (28.7)."""
    questions: list[Question] = Field(default_factory=list[Question])
    """The open questions, the blocking ones first, each newest first."""
    actions: list[Action] = Field(default_factory=list[Action])
    """What only a person can do: now, then after, then later."""
    agents: list[AgentLine] = Field(default_factory=list[AgentLine])
    """What every agent is doing, by name."""
    hosts: list[HostLine] = Field(default_factory=list[HostLine])
    """The hosts that are in trouble (27.13), with what is wrong: empty when they are well."""
    answers: list[MentionAnswer] = Field(default_factory=list[MentionAnswer])
    """Mention answers this person has not seen yet, newest first (66.2)."""
    updated_at: AwareDatetime
    """When this was read (the dispatcher and the watcher's events change it, 28.5)."""


class WaitingRequest(_Model):
    """Asking what waits on the person in this workspace (45.17): no arguments."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", populate_by_name=True, use_attribute_docstrings=True
    )


class WaitingLine(_Model):
    """One thing that waits on the person, in a workspace (45.17): a question asked of people,
    an action due, a pull ready to merge, an unseen answer to a mention (66.2), or a chat of
    theirs that asks whether it may use a tool (45.57)."""

    kind: Literal["question", "action", "merge", "answer", "permission"]
    """Which list it is from: an open question, a To action item, a pull Ready to merge, an
    unseen mention answer, or a chat's permission."""
    key: Key
    """Its key within its project (`Q-<n>`, `A-<n>`, or the task's key for a pull), or the chat's
    id."""
    title: Title
    """What it is, in a line."""
    project: Name | None = None
    """The project it is in (None: a chat that is about none)."""
    blocking: bool = False
    """Whether it blocks an agent (a blocking question) or a chat (a permission)."""
    since: AwareDatetime | None = None
    """When it began to wait: asked, added, or moved to ready."""
    task: Key | None = None
    """The task it is about, when it is about one (an action's or a pull's task)."""
    owner_kind: OwnerKind | None = None
    """What an answered mention's item is (66.2): a task, feature, question or action."""


class Waiting(_Model):
    """What waits on the person in this workspace (45.17), across every project they may see:
    the open questions to people, the actions due, and the pulls ready to merge, by the inbox's
    own rule for `who=me`. It reads: nothing changes."""

    lines: list[WaitingLine] = Field(default_factory=list[WaitingLine])
    """The lines, blocking questions first and then newest first."""
    updated_at: AwareDatetime
    """When this was read."""


class MergeListRequest(_Model):
    """Asking what there is to merge (28.3)."""

    project: Name | None = None
    """The project (None: the only one, while udl has one)."""


class MergeRequest(_Model):
    """Merging a task's pull (28.3): the task, and what it must be confirmed as."""

    key: Key
    """The task whose pull is merged."""
    confirm: str
    """`owner/repo#number`, as `github_merge_pull` asks: the merge says which pull it is."""
    sha: str
    """The head the caller saw (`orch_merge_list`'s row): the pull is merged only at that head,
    and one that moved since is refused rather than merged blind."""
    project: Name | None = None
    """The project it is in (None: the only one, while udl has one)."""


class Merged(_Model):
    """A pull that was merged (28.3): the task, its pull and the commit merged."""

    task: Key
    """The task's key."""
    url: str
    """Its pull's page."""
    sha: str
    """The commit that was merged."""
    state: State
    """Where the task is now: merged, or done at once when nothing follows the base."""


class PromotionList(_Model):
    """What is merged but not done (28.3): the tasks a promotion would mark done, per repo."""

    project: Name
    """The project."""
    promotion: list[str] = Field(default_factory=list[str])
    """Its branches after the base, in order (empty: nothing to promote)."""
    rows: list[MergeRow] = Field(default_factory=list[MergeRow])
    """The tasks that are merged and not done, grouped by repo."""


class PromotionRequest(_Model):
    """Asking what a promotion would mark done (28.3)."""

    project: Name | None = None
    """The project (None: the only one, while udl has one)."""


class PromoteRequest(_Model):
    """Marking tasks done after a promotion's pull merged (28.3)."""

    tasks: list[Key]
    """The tasks the promotion carried."""
    note: MarkdownSpec = ""
    """What to write as each task's note (empty: a line saying it was promoted)."""
    project: Name | None = None
    """The project they are in (None: the only one, while udl has one)."""


class Promoted(_Model):
    """The tasks a promotion marked done (28.3)."""

    tasks: list[Key] = Field(default_factory=list[Key])
    """The tasks that are done now."""


# ---------------------------------------------------------------------------------------------
# The catalogue's operations (26.6)
# ---------------------------------------------------------------------------------------------


def as_shape[S: BaseModel](shape: type[S], record: BaseModel) -> S:
    """`record` (an orch.records one) as `shape`: the fields the shape has, from the record's.

    The records carry the id and the times; a shape is what an operation answers, and it holds
    only what it says."""
    return shape.model_validate(
        {name: getattr(record, name) for name in shape.model_fields if hasattr(record, name)}
    )


class ListProjectsRequest(_Model):
    """Asking for every project (there is nothing to say: the answer is all of them)."""


class Projects(_Model):
    """Every project udl knows."""

    projects: list[Project] = Field(default_factory=list[Project])
    """The projects, by name."""


class GetProjectRequest(_Model):
    """Asking for one project and its repos."""

    name: Name
    """The project's name."""


class ProjectInfo(_Model):
    """A project, with its repos."""

    project: Project
    """The project itself."""
    repos: list[Repo] = Field(default_factory=list[Repo])
    """Its repos, by name."""


class SetProjectRequest(_Model):
    """Creating or editing a project, by its name: what is not given is kept.

    A new project needs a title; the rest it has by default."""

    name: Name = Field(
        json_schema_extra=ui_field(
            label="Project",
            placeholder="udl",
            help="The project's name: what it is found, and set, by.",
        )
    )
    """The project's name (what it is found, and set, by)."""
    title: Title | None = None
    """How it is shown (needed when it is a new project)."""
    description: Markdown | None = None
    """What it is, in a line or two."""
    merge: MergePolicy | None = None
    """Who merges a ready PR (O-D3)."""
    promotion: Promotion | None = None
    """The branches after the repo's base, in order (e.g. ["rc", "main"])."""
    review_bot: str | None = None
    """The review bot's login, whose verdict a ready PR waits on (e.g. claude[bot])."""
    rules: Markdown | None = None
    """The ground rules, as markdown, given to every agent on this project."""
    auto_merge: bool | None = None
    """Whether a merger merges this project's ready pulls (28.7): kept as it is, and a change is
    refused — `orch_set_auto_merge` is its only writer."""
    merger: str | None = None
    """The agent that merges them (28.7): kept as it is, and a change is refused."""
    stack: bool | None = Field(
        default=None,
        json_schema_extra=ui_field(
            label="Stack tasks",
            help=(
                "Start a task on top of one that isn't merged yet. Each task above is rebased "
                "when the one below moves or merges."
            ),
        ),
    )
    """Whether a task may start on top of one that is not merged yet (63.4)."""


class SetAutoMergeRequest(_Model):
    """Turning auto merge on or off, and naming its merger (28.7): the owner's alone."""

    on: bool
    """Whether it is on."""
    merger: str | None = None
    """The agent that merges the project's ready pulls: a reviewer or a manager of this project.
    Needed to turn it on; turning it off keeps the one stored."""
    project: Name | None = None
    """The project (None: the only one, while udl has one)."""


class DeleteProjectRequest(_Model):
    """Deleting a project, its repos, its features and its tasks."""

    name: Name
    """The project's name."""


class SetRepoRequest(_Model):
    """Creating or editing a repo of a project, by its name: what is not given is kept.

    A new repo needs a GitHub repository and the account udl reaches it through."""

    project: Name | None = None
    """Its project's name (None: the only one, while udl has one)."""
    name: Name = Field(
        json_schema_extra=ui_field(
            label="Repo",
            placeholder="udl",
            help="What the repo is called within the project.",
        )
    )
    """What the repo is called within the project."""
    github: GitHubSlug | None = Field(
        default=None,
        json_schema_extra=ui_field(
            label="On GitHub",
            placeholder="yelrom0/udl",
            help="Its GitHub repository, owner/repo (needed when it is a new repo).",
        ),
    )
    """Its GitHub repository: owner/repo (needed when it is a new repo)."""
    account: GitHubAccount | None = None
    """The github account udl reaches it through (needed when it is a new repo)."""
    base_branch: BranchName | None = None
    """The branch PRs go into."""
    gate: Gate | None = None
    """The argv that is its gate (e.g. ["make", "check"]), run before a push."""
    checks: dict[Name, Gate] | None = Field(
        default=None,
        json_schema_extra=ui_field(
            label="Checks",
            widget="json",
            help=(
                'Named checks beside the gate: name → argv (e.g. {"e2e": ["make", "e2e"]}).'
                " `gate` is the repo's own gate."
            ),
        ),
    )
    """Named checks beside the gate (63.2): name → argv; `gate` is refused."""
    tests: dict[Name, TestCommand] | None = Field(
        default=None,
        json_schema_extra=ui_field(
            label="Tests",
            widget="json",
            help=(
                "Named test commands an agent may run: name → {argv, minutes}"
                ' (e.g. {"unit": {"argv": ["make", "test-unit"], "minutes": 10}}).'
            ),
        ),
    )
    """Named test commands an agent may run (63.7): name → command."""
    checkouts: dict[HostName, str] | None = None
    """Host name → the main checkout's path there."""
    branch_pattern: CheckedBranchPattern | None = None
    """How its task branches are named: {type}/{key}-{slug} (23.1)."""

    @field_validator("checks")
    @classmethod
    def _checks_not_named_gate(
        cls, value: dict[str, list[str]] | None
    ) -> dict[str, list[str]] | None:
        if value is not None and "gate" in value:
            raise ValueError("`gate` is taken: it is the repo's own gate, set in `gate`")
        return value


class DeleteRepoRequest(_Model):
    """Deleting a repo of a project."""

    project: Name | None = None
    """Its project's name (None: the only one, while udl has one)."""
    name: Name
    """The repo's name."""


class GuardLast(_Model):
    """The last result of a guard, read once for the list."""

    state: str
    """Its state: passed, failed, stopped, left out or not run."""
    when: AwareDatetime | None = None
    """When it last ran or ended."""
    seconds: float | None = None
    """How long it took."""
    task: Key | None = None
    """The task whose push ran it."""


class Guards(_Model):
    """A project's or a repo's guards (62.4): name -> Guard, or off on a repo."""

    project: Name
    """The project they belong to."""
    repo: Name | None = None
    """The repo, when they are its guards; None for the project's own."""
    guards: dict[Name, GuardValue] = Field(default_factory=dict)
    """The guards by name."""
    defaults: dict[Name, Guard] = Field(default_factory=dict)
    """The default guards that fit the repo's checkout (when `list_guards` was asked for them)."""
    defaults_problem: str | None = None
    """Why the defaults could not be read, in one line; None when they could."""
    last: dict[Name, GuardLast] = Field(default_factory=dict)
    """Each guard's last result, read in one query (no entry: never ran)."""
    may_change: bool = True
    """Whether the caller may change guards (the page hides controls when false)."""


class ListGuardsRequest(_Model):
    """List a project's or a repo's guards (62.4)."""

    project: Name | None = None
    """Its project's name (None: the only one, while udl has one)."""
    repo: Name | None = None
    """The repo whose guards to list (None: the project's own guards)."""
    defaults: bool = False
    """Also answer the default guards that fit the repo's checkout (`Guards.defaults`)."""


class CheckGuardImageRequest(_Model):
    """Ask whether a newer image is out for one container guard (62.6)."""

    project: Name | None = None
    """Its project's name (None: the only one, while udl has one)."""
    repo: Name | None = None
    """The repo whose guard to check (None: the project's own guard)."""
    name: Name
    """The guard's name."""
    host: HostName = "local"
    """The host whose engine looks the image up."""


class GuardImageCheck(_Model):
    """Whether a newer image is out for a guard (62.6): only when somebody asks."""

    name: Name
    """The guard's name."""
    image: str | None = None
    """The image stored on the guard (by digest)."""
    tag: str | None = None
    """The tag it came from, if any."""
    digest: str | None = None
    """The digest the tag points at now, when asked."""
    newer: bool = False
    """Whether the tag points at another digest than the guard's."""
    problem: str | None = None
    """Why the newer image could not be looked up, in one line."""


class SetGuardRequest(_Model):
    """Set one guard of a project or a repo (62.4), leaving the others as they are."""

    project: Name | None = None
    """Its project's name (None: the only one, while udl has one)."""
    repo: Name | None = None
    """The repo whose guard to set (None: the project's own guard)."""
    name: Name
    """The guard's name."""
    guard: GuardValue
    """The guard, or `off` to switch a project's guard off on this repo."""


class RemoveGuardRequest(_Model):
    """Remove one guard of a project or a repo (62.4)."""

    project: Name | None = None
    """Its project's name (None: the only one, while udl has one)."""
    repo: Name | None = None
    """The repo whose guard to remove (None: the project's own guard)."""
    name: Name
    """The guard's name."""


class ListFeaturesRequest(_Model):
    """Asking for a project's features (all of them, when none is named)."""

    project: Name | None = None
    """The project (None: the only one, while udl has one)."""
    brief: bool = False
    """Leave every feature's spec empty (the answer says `brief` too)."""


class Features(_Model):
    """A project's features, in their order."""

    project: str
    """The project they are of."""
    features: list[Feature] = Field(default_factory=list[Feature])
    """The features themselves."""
    totals: Totals = Field(default_factory=Totals)
    """The project's points: what its features' tasks come to (26.8)."""
    brief: bool = False
    """Whether the features were sent without their specs."""


class GetFeatureRequest(_Model):
    """Asking for one feature: its tasks, its links and its notes."""

    key: Key
    """The feature's key."""
    project: Name | None = None
    """The project (None: the only one, while udl has one)."""


class FeatureInfo(_Model):
    """A feature, with what hangs on it."""

    feature: Feature
    """The feature itself."""
    tasks: list[Task] = Field(default_factory=list[Task])
    """Its tasks, by key."""
    links: list[Link] = Field(default_factory=list[Link])
    """What points at it."""
    notes: list[NoteInfo] = Field(default_factory=list[NoteInfo])
    """Its notes, oldest first."""
    totals: Totals = Field(default_factory=Totals)
    """The feature's points: what its tasks come to (26.8)."""


class SetFeatureRequest(_Model):
    """Creating or editing a feature, by its key: what is not given is kept.

    A new feature needs a title."""

    project: Name | None = None
    """The project (None: the only one, while udl has one)."""
    key: Key
    """Its key within the project (`F-<n>`, or an imported key like `22`)."""
    title: Title | None = None
    """What it is, in a line (needed when it is a new feature)."""
    spec: MarkdownSpec | None = None
    """Its spec, as markdown."""
    status: FeatureStatus | None = None
    """Where it is: its own setting, or what its tasks make it."""
    order: int | None = None
    """Where it sits among its project's features."""


class ListTasksRequest(_Model):
    """Asking for a project's tasks, with what to narrow them by."""

    project: Name | None = None
    """The project (None: the only one, while udl has one)."""
    feature: Key | None = None
    """Only the tasks of this feature."""
    state: State | None = None
    """Only the tasks in this state."""
    assignee: str | None = None
    """Only the tasks of this agent (or `user:<handle>`)."""
    text: str | None = None
    """Only the tasks whose title or spec holds this text."""
    tag: Tag | None = None
    """Only the tasks carrying this tag (29.15)."""
    brief: bool = False
    """Leave every task's spec empty (the answer says `brief` too)."""


class Tasks(_Model):
    """A project's tasks, by key."""

    project: str
    """The project they are of."""
    tasks: list[Task] = Field(default_factory=list[Task])
    """The tasks themselves."""
    brief: bool = False
    """Whether the tasks were sent without their specs."""


class SearchRequest(_Model):
    """Finding tasks by a word of their key or title, or by a tag (29.15)."""

    project: Name | None = None
    """The project (None: the only one, while udl has one)."""
    query: Text
    """What to look for: words matched against a task's key and title, and `tag:<name>` terms
    that a task must carry (several all apply; the words beside them still match)."""


class Found(_Model):
    """A task a search found: enough to know it, and to follow it."""

    key: Key
    """Its key."""
    title: Title
    """What it is, in a line."""
    feature: Key
    """The feature it is part of."""
    state: State
    """Where it is."""
    tags: list[Tag] = Field(default_factory=list)
    """What it is tagged with."""


class FoundTasks(_Model):
    """What a search found, newest change first."""

    project: Name
    """The project it searched."""
    query: str
    """What it was asked for, as it was given."""
    tasks: list[Found] = Field(default_factory=list[Found])
    """The tasks it found, the one changed last first."""


class RateInfo(_Model):
    """What a point costs in hours, and which rate said so: the model's own, its project's, or
    an hour a point (nothing has been learned yet)."""

    hours: float
    """The hours a point."""
    source: Literal["model", "project", "default"]
    """Which rate answered."""


class ModelRow(_Model):
    """One model's work, as the progress page shows it."""

    model: str
    """The model (an agent's, as its runner was given it)."""
    runner: str
    """The runner that runs it (an agent's own, the first of them)."""
    tasks: int
    """How many merged, sized tasks it is learned from."""
    hours_per_point: RateInfo
    """What a point costs it."""
    hours_per_size: dict[str, float] = Field(default_factory=dict[str, float])
    """What each size came to, in hours (the median of the tasks of that size)."""


class SeriesPoint(_Model):
    """One day of the burn-up: the scope's points at its end, and the points merged in it."""

    day: date
    """The day."""
    points: int
    """The scope's points (the tasks made by then and not cancelled by then, at their size now)."""
    merged: int
    """The points merged in it."""


class ForecastInfo(_Model):
    """When the work is done: the last agent's own day, and the spread's range around it."""

    likely: AwareDatetime
    """When the last agent finishes, at its own rate."""
    early: AwareDatetime
    """The earliest the work could be done (the spread's 25th percentile)."""
    late: AwareDatetime
    """The latest (its 75th)."""
    unsized: NonNegativeInt = 0
    """The tasks left out of it because nobody sized them."""


class FeatureProgress(_Model):
    """One feature's tasks and points, and when it is forecast to be done."""

    key: Key
    """The feature's key."""
    title: Title
    """What it is called."""
    points: int
    """Its points, merged and not."""
    merged: int
    """The points merged."""
    tasks: NonNegativeInt = 0
    """How many tasks it has (cancelled ones not counted)."""
    tasks_merged: NonNegativeInt = 0
    """How many of its tasks are merged or done."""
    unsized: NonNegativeInt = 0
    """How many of its tasks have no size yet."""
    forecast: ForecastInfo | None = None
    """When what is left of it is done (None: nothing sized is left, or nobody works on it)."""


class RecentTask(_Model):
    """A merged, sized task: what it was estimated at, and what it took."""

    key: Key
    """Its key."""
    title: Title
    """What it is called."""
    size: Size
    """How big it was."""
    estimate: timedelta
    """What its size was expected to take, at the rate it is learned at."""
    actual: timedelta
    """How long it really took (its working time)."""


class DayTask(_Model):
    """One task merged on a day: what the day's list says it was."""

    key: Key
    """Its key."""
    title: Title
    """What it is called."""
    feature: Key
    """The feature it is part of."""
    size: Size | None = None
    """How big it was (None: not sized)."""
    points: NonNegativeInt = 0
    """What its size is worth."""
    merged_at: AwareDatetime
    """When it merged that day."""


class DayProgress(_Model):
    """The tasks merged on the day asked for (45.5): the day's list behind the burn-up's jump."""

    day: date
    """The day."""
    points: NonNegativeInt = 0
    """The points merged that day."""
    tasks: list[DayTask] = Field(default_factory=list[DayTask])
    """The tasks merged that day, by key (unsized ones have size None and 0 points)."""


class TaskCounts(_Model):
    """How many tasks a project has, in all and in each state (45.24)."""

    total: NonNegativeInt = 0
    """Every task the caller may read, cancelled ones too."""
    by_state: dict[State, NonNegativeInt] = Field(default_factory=dict[State, NonNegativeInt])
    """The count of each state, every state present, in the order the states follow each other."""


class Progress(_Model):
    """A project's progress (27.10): its burn-up, its pace, its forecast, its features, its
    models and the tasks merged lately."""

    project: Name
    """The project it is of."""
    series: list[SeriesPoint] = Field(default_factory=list[SeriesPoint])
    """The burn-up, a day at a time (from the day asked for, so the days before it are not here)."""
    points: NonNegativeInt = 0
    """The whole scope: the points of every sized task, merged or not (not only the series')."""
    merged: NonNegativeInt = 0
    """The points merged, all of them (not only those the series' days hold)."""
    pace: float = 0.0
    """The points merged a day over the last seven."""
    forecast: ForecastInfo | None = None
    """When the open, sized work is done (None: nothing is left, or nobody works on it)."""
    tasks: TaskCounts = Field(default_factory=TaskCounts)
    """How many tasks it has, in all and in each state."""
    features: list[FeatureProgress] = Field(default_factory=list[FeatureProgress])
    """Each feature's points and its own forecast."""
    models: list[ModelRow] = Field(default_factory=list[ModelRow])
    """What a point costs each model."""
    recent: list[RecentTask] = Field(default_factory=list[RecentTask])
    """The last 20 merged, sized tasks."""
    estimate_ratio: float = 0.0
    """The median of actual ÷ estimated over them (how far the estimates are off)."""


class ProgressRequest(_Model):
    """Asking for a project's progress."""

    project: Name
    """The project."""
    since: AwareDatetime | None = None
    """The day the series starts (None: thirty days before now; ignored when `all` is true)."""
    all: bool = False
    """Start the series at the earliest task day, not thirty days before now (ignores `since`)."""


class ProgressDayRequest(_Model):
    """Asking for the tasks merged on one day of a project (45.5)."""

    project: Name
    """The project."""
    day: date
    """The day whose merged tasks to list."""


class Estimate(_Model):
    """One task's estimate (27.10): its size, what that is expected to take, and the time worked
    on it so far."""

    task: Task
    """The task."""
    size: Size | None = None
    """How big it is (None: not sized, so not estimated)."""
    estimate: timedelta | None = None
    """What its size is expected to take, at its model's rate (None: unsized)."""
    worked: timedelta
    """The time worked on it so far (its history, less its waits)."""


class EstimateRequest(_Model):
    """Asking for one task's estimate."""

    project: Name
    """The task's project."""
    task: Key
    """The task's key."""


class GetTaskRequest(_Model):
    """Asking for one task: its feature, its links, its notes and its questions."""

    key: Key
    """The task's key."""
    project: Name | None = None
    """The project (None: the only one, while udl has one)."""


class PushGuard(_Model):
    """One guard of a task's last push, as its page shows it."""

    name: Name
    """Its name."""
    title: str = ""
    """What it is called."""
    state: str = ""
    """What became of it: passed, failed, stopped, left_out or not_run."""
    required: bool = True
    """Whether its failure stopped the push."""
    exit_code: int | None = None
    """Its exit code, when it ran to one."""
    seconds: float | None = None
    """How long it took."""
    why: str | None = None
    """Why it ended as it did."""
    used_again: bool = False
    """Whether a result from an earlier push was used again."""
    output: str = ""
    """The end of what it printed, for a guard that failed or was stopped."""


class LastPush(_Model):
    """The task's newest push job and its guards (62.4)."""

    job: UUID
    """The gate job's id."""
    state: GateState
    """How the push ended, or where it is."""
    guard_files: list[str] = Field(default_factory=list[str])
    """Guard files this push changed."""
    guards: list[PushGuard] = Field(default_factory=list[PushGuard])
    """Its guards, in plan order."""


class TaskInfo(_Model):
    """A task, with what hangs on it."""

    task: Task
    """The task itself."""
    feature: Feature | None = None
    """The feature it is part of."""
    links: list[Link] = Field(default_factory=list[Link])
    """What points at it."""
    notes: list[NoteInfo] = Field(default_factory=list[NoteInfo])
    """Its notes, oldest first."""
    questions: list[JsonObject] = Field(default_factory=list[JsonObject])
    """Its open questions (28.1's record: none yet, so this is empty)."""
    last_push: LastPush | None = None
    """Its newest push job and its guards (None: it has not pushed yet)."""


class SetTaskRequest(_Model):
    """Creating or editing a task, by its key: what is not given is kept.

    A new task needs its feature and a title; without a key it is the feature's next one."""

    project: Name | None = None
    """The project (None: the only one, while udl has one)."""
    key: Key | None = None
    """Its key within the project (`<feature key>.<n>`), or none to take the next one."""
    feature: Key | None = None
    """The feature it is part of (needed when it is a new task)."""
    title: Title | None = None
    """What it is, in a line (needed when it is a new task)."""
    spec: MarkdownSpec | None = None
    """Its spec, as markdown."""
    needs: list[Key] | None = None
    """The tasks that must be done first, by key."""
    repo: str | None = None
    """The repo it is done in (a repo of its project)."""
    task_kind: TaskKind | None = None
    """What kind of work it is: a build, a person's, or a review's."""
    hold: str | None = None
    """Why it is held (built now, merged later)."""
    size: Size | None = None
    """How big it is: S, M, L or XL (an agent sets it only with the `plan` power, 26.8)."""
    tags: set[Tag] | None = None
    """What it is, for finding it again (29.15), as a set: what is given replaces what it had,
    and an empty set clears them (none given keeps them)."""


class MoveTaskRequest(_Model):
    """Moving a task to another state (the table is orch.transitions')."""

    key: Key
    """The task's key."""
    to: State
    """The state it is moving to."""
    note: MarkdownText = ""
    """What it waits on, or why it was cancelled or moved."""
    project: Name | None = None
    """The project (None: the only one, while udl has one)."""


class Split(_Model):
    """One of the tasks a split makes."""

    title: Title
    """What it is, in a line."""
    spec: MarkdownSpec = ""
    """Its spec, as markdown."""


class SplitTaskRequest(_Model):
    """Splitting a task into several (the first keeps its key and its history)."""

    key: Key
    """The task's key."""
    into: list[Split] = Field(min_length=2)
    """The tasks it becomes, in order (two at least: one piece is a retitle, not a split)."""
    project: Name | None = None
    """The project (None: the only one, while udl has one)."""


class AddLinkRequest(_Model):
    """Linking something to a feature or a task (a question and an action come with 28.x)."""

    owner_kind: OwnerKind
    """What it hangs on."""
    owner: Key
    """What it hangs on, by key."""
    link_kind: LinkKind
    """What it points at."""
    url: URLText
    """The URL (canonicalised as it is stored)."""
    title: Text = ""
    """What it is called, when it is known."""
    project: Name | None = None
    """The project (None: the only one, while udl has one)."""


class RemoveLinkRequest(_Model):
    """Unlinking something from what it hangs on."""

    owner_kind: OwnerKind
    """What it hangs on."""
    owner: Key
    """What it hangs on, by key."""
    url: URLText
    """The URL, as it was stored (canonicalised again)."""
    project: Name | None = None
    """The project (None: the only one, while udl has one)."""


class FindLinksRequest(_Model):
    """Asking what hangs on a URL (the other way round: the tasks a PR belongs to)."""

    url: str
    """The URL, however it was written."""


class Links(_Model):
    """What hangs on a URL."""

    url: str
    """The canonical URL it was asked for."""
    links: list[Link] = Field(default_factory=list[Link])
    """What points at it, by owner."""


class UnplacedLine(_Model):
    """A line of a plan file the importer could not place (26.7)."""

    source: Text
    """The file it is in."""
    line: PositiveInt
    """Its line number, from 1."""
    text: Text
    """The line itself."""
    why: Text
    """What the importer could not read of it."""


class ImportPlanRequest(_Model):
    """Reading plan files into udl (26.7)."""

    files: list[Text] = Field(
        min_length=1,
        json_schema_extra=ui_field(
            label="Plan files",
            widget="lines",
            placeholder="planning.md",
            help="The plan files, by path: udl reads the tracker and the cards in them.",
        ),
    )
    """The plan files, by path."""
    dry_run: bool = Field(
        default=False,
        json_schema_extra=ui_field(
            label="Only report what it would do",
            help="Write nothing: say what the import would create and change.",
        ),
    )
    """Whether to report what it would do, and write nothing."""
    project: Name | None = None
    """The project (None: the only one, while udl has one)."""


class ImportReport(_Model):
    """What an import did, or would do."""

    created: list[Key] = Field(default_factory=list)
    """The features and tasks it made, by key."""
    updated: list[Key] = Field(default_factory=list)
    """The ones it changed."""
    unchanged: list[Key] = Field(default_factory=list)
    """The ones the plan says what udl already has."""
    kept: list[Text] = Field(default_factory=list)
    """The tasks whose state udl has moved on from what the plan says, kept as udl has them."""
    unplaced: list[UnplacedLine] = Field(default_factory=list[UnplacedLine])
    """Every line it could not place, with its line number."""


class AddNoteRequest(_Model):
    """Writing a note on a feature or a task (appended: a correction is another note)."""

    owner_kind: OwnerKind
    """What it hangs on."""
    owner: Key
    """What it hangs on: a task's or a feature's key."""
    text: MarkdownSpec
    """The note, as markdown."""
    note_kind: NoteKind = NoteKind.PROGRESS
    """What kind of note it is (not `system`: that is udl's own)."""
    reply_to: UUID | None = None
    """The note this one replies to (same task or feature; one level deep)."""
    mentions: list[str] = Field(default_factory=list[str])
    """The model names this note asks with `@` (from list_mentionable)."""
    project: Name | None = None
    """The project (None: the only one, while udl has one)."""


type ActivityKind = Literal["task", "chat", "comment"]
"""What a row of a model's activity is: a task's session, a chat, or a comment's answer."""


class ModelActivityRequest(_Model):
    """One model's activity: what runs on it now, and the recent history that used it."""

    model: str = Field(min_length=1, max_length=300)
    """The model: its id (`openrouter/deepseek/x`) or its name with `provider`."""
    provider: str | None = Field(default=None, max_length=100)
    """Its provider, when the model is given as the provider's own name (`deepseek/x`)."""
    project: Name | None = None
    """Only rows of this project (None: every project the caller may read)."""
    kind: ActivityKind | None = None
    """Only rows of this kind (None: all three)."""
    since: AwareDatetime | None = None
    """Only rows that ended (or started) at or after this time."""
    limit: int = Field(default=50, ge=1, le=200)
    """How many recent rows to answer (default 50)."""
    offset: int = Field(default=0, ge=0)
    """How many recent rows to skip."""


class ModelActivityRow(_Model):
    """One task, chat or comment answer that used a model."""

    kind: ActivityKind
    """What it is."""
    title: str = ""
    """Its title (a task's title, a chat's title, or a comment's item)."""
    project: str = ""
    """The project it belongs to (empty for a chat)."""
    key: str
    """Its key: a task's key, a chat's id, or a comment's item key."""
    agent: str = ""
    """The agent that ran on the model, or the person a chat belongs to."""
    state: str = ""
    """Where it is (a task's open state or a session's, or a chat's state)."""
    start: AwareDatetime | None = None
    """When it started."""
    end: AwareDatetime | None = None
    """When it ended, when it has."""
    turns: NonNegativeInt = 0
    """How many turns it had."""
    tokens: NonNegativeInt = 0
    """Tokens it sent and received together, when known."""
    cost: Decimal | None = None
    """What it cost, when known."""


class ModelActivity(_Model):
    """What is running on a model now, and the recent history that used it."""

    now: list[ModelActivityRow] = Field(default_factory=list[ModelActivityRow])
    """The open tasks of agents whose current model it is."""
    recent: list[ModelActivityRow] = Field(default_factory=list[ModelActivityRow])
    """Recent tasks, chats and comment answers that used it, newest first."""
    total: NonNegativeInt = 0
    """How many recent rows match the filters (before limit and offset)."""
    offset: NonNegativeInt = 0
    """How many recent rows were skipped."""
    limit: PositiveInt = 50
    """How many recent rows one page holds."""


class ModelsInUseRequest(_Model):
    """The models in use: those with a row or an agent on them."""


class ModelInUse(_Model):
    """One model with activity or an agent on it."""

    provider: str
    """Its provider (empty when the model id has no prefix)."""
    name: str
    """Its name within the provider."""
    running: NonNegativeInt = 0
    """How many open tasks are on it now."""
    last_used: AwareDatetime | None = None
    """When it was last used, when there is a row for it."""


class ModelsInUse(_Model):
    """Every model with a row or an agent on it, by provider and name."""

    models: list[ModelInUse] = Field(default_factory=list[ModelInUse])
    """The models, in a stable order."""


ReferenceKind = Literal[
    "task",
    "feature",
    "question",
    "action",
    "agent",
    "pull",
    "issue",
    "commit",
    "branch",
    "file",
]
"""What a reference in a text points at (45.22)."""


ReferenceText = Annotated[str, StringConstraints(max_length=500)]
"""One reference text found in a text: short enough to be a key, address, sha, branch or path."""

REFERENCES_MAX: Final = 200
"""The most references one request may name."""


class ReferencesRequest(_Model):
    """Asking what the references in a text point at."""

    project: Name
    """The project the text is in."""
    repo: str | None = None
    """The repo of the project the text is in (None: its only repo)."""
    refs: list[ReferenceText] = Field(
        default_factory=list[ReferenceText], max_length=REFERENCES_MAX
    )
    """The reference texts found in the text, in order."""


class Reference(_Model):
    """One reference found in a text: what it is, where it is and what is known of it (45.22)."""

    ref: str
    """The text as it was found (a key, `#254`, a commit, a branch, a path)."""
    kind: ReferenceKind
    """What it points at."""
    key: str
    """Its own key or name: a task's key, a branch's name, a commit's sha, a file's path."""
    title: str = ""
    """What it is called, when known."""
    state: str = ""
    """Where it is, when known (a task's state, a pull's state, an agent's status)."""
    url: str
    """Where it is: a `udl:` URL for udl's own, a GitHub URL for GitHub's."""
    project: str = ""
    """The project it belongs to, when it is udl's own."""
    summary: str | None = None
    """The first 200 characters of its spec or text, as plain text."""
    assignee: str | None = None
    """Who it is assigned to, when known."""
    size: Size | None = None
    """How big it is, when sized."""
    updated_at: AwareDatetime | None = None
    """When it last changed, when known."""
    checks: PullChecksWord | None = None
    """How its pull's checks are, when it has one."""
    review: PullReviewWord | None = None
    """How its pull's review is, when known."""


class References(_Model):
    """What the references in a text point at (45.22)."""

    project: Name
    """The project the text is in."""
    refs: list[Reference] = Field(default_factory=list[Reference])
    """The references found, in the order they were asked for (missing ones are left out)."""
    later: list[str] = Field(default_factory=list[str])
    """The references not looked up this time (the budget, the time or a failure): they may be
    asked again."""


class MarkAnswersSeenRequest(_Model):
    """Marking the answers to your mentions on an item seen (66.2)."""

    owner_kind: OwnerKind
    """What the answers hang on."""
    owner: Key
    """What they hang on: a task's, feature's, question's or action's key."""
    project: Name | None = None
    """The project (None: the only one, while udl has one)."""


class AnswersSeen(_Model):
    """How many of your answers were marked seen."""

    marked: int
    """How many runs were marked seen now."""


# ---------------------------------------------------------------------------------------------
# Agent reports (45.33)
# ---------------------------------------------------------------------------------------------

REPORT_MAX_BYTES: Final = 16 * 1024
"""What a supervisor's report may be, in UTF-8 bytes."""


def _report_size(text: str) -> str:
    """Refuse a report over `REPORT_MAX_BYTES` bytes."""
    if len(text.encode("utf-8")) > REPORT_MAX_BYTES:
        raise ValueError(f"is over {REPORT_MAX_BYTES} bytes (16 KiB)")
    return text


ReportText = Annotated[
    str,
    StringConstraints(min_length=1, max_length=REPORT_MAX_BYTES),
    AfterValidator(_report_size),
    Field(json_schema_extra={"format": "markdown"}),
]
"""A report's text: markdown, 1 to 16 KiB."""


def period_ordered(period_from: datetime | None, period_to: datetime | None) -> None:
    """Refuse a period whose end is before its start."""
    if period_from is not None and period_to is not None and period_from > period_to:
        raise ValueError("period_from is after period_to")


class AgentReportInfo(_Model):
    """A supervisor's report as an operation answers it (45.33)."""

    id: UUID
    """Its id."""
    project: Name
    """The project it is about."""
    author: str = ""
    """Who wrote it: an agent's name, or `user:<handle>`."""
    agent: Name | None = None
    """The agent that wrote it, when an agent did."""
    session: UUID | None = None
    """The session the agent wrote it in, when it has one."""
    text: ReportText
    """What it says, as markdown."""
    period_from: AwareDatetime | None = None
    """The start of the period it covers."""
    period_to: AwareDatetime | None = None
    """The end of the period it covers."""
    at: AwareDatetime
    """When it was written."""

    @model_validator(mode="after")
    def _check_period(self) -> Self:
        period_ordered(self.period_from, self.period_to)
        return self


class ReportRequest(_Model):
    """Writing a supervisor's report (45.33)."""

    text: ReportText
    """What it says, as markdown (1 to 16 KiB)."""
    period_from: AwareDatetime | None = None
    """The start of the period it covers."""
    period_to: AwareDatetime | None = None
    """The end of the period it covers."""
    session: UUID | None = None
    """The agent's session, when it writes from one."""
    project: Name | None = None
    """The project (None: the only one, while udl has one)."""

    @model_validator(mode="after")
    def _check_period(self) -> Self:
        period_ordered(self.period_from, self.period_to)
        return self


class ReportsRequest(_Model):
    """Asking for supervisor reports, newest first, in pages (45.33)."""

    project: Name | None = None
    """The project they are of (None: every project the caller may read)."""
    limit: Annotated[PositiveInt, Field(le=100)] = 50
    """How many to list at most (at most 100)."""
    offset: NonNegativeInt = 0
    """How many to skip first."""
    until: AwareDatetime | None = None
    """Only reports whose `at` is before this time (the end of a local day)."""


class Reports(_Model):
    """Supervisor reports, newest first (45.33)."""

    project: Name | None = None
    """The project asked for, or None for every project."""
    reports: list[AgentReportInfo] = Field(default_factory=list[AgentReportInfo])
    """The page of reports, newest first."""
    total: NonNegativeInt = 0
    """How many reports there are in all, before the page."""
    newer: NonNegativeInt = 0
    """How many reports are newer than `until` (0 without `until`)."""
    oldest_at: AwareDatetime | None = None
    """The oldest report's time, for a date field's first day."""


class DeleteReportRequest(_Model):
    """Deleting a supervisor's report (45.33)."""

    id: UUID
    """The report's id."""
