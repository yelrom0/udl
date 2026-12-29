"""
--------------
- agents.py -
--------------

What an agent is (Phase 27): the harness it runs, the model it runs on it, the host it runs on,
its role in the hierarchy, the powers its manager has, the projects it works and the brief it is
given — and the session it is in, with its turns, its nudges, what it cost and what it last said.

An agent's `status` is derived from its session and never stored: paused (its own), offline (its
host did not answer, 27.7's check), limited (its harness's quota is spent until `limited_until`),
working (a session is starting or running), waiting (it answered, or its session failed and a
person is being asked), or idle (it has nothing running).

The hierarchy is a forest: a manager is another agent whose role is manager, and no chain of
managers may reach itself. That is checked where agents are stored (orch.records.AgentRecords),
because it is a fact about the others, not about this one.

These are not records: they are the shapes the orch operations take and answer. orch.records
holds them as records, with the same fields, so a stored agent is the same shape.
"""

# System Imports
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Final, Literal, Protocol
from uuid import UUID

if TYPE_CHECKING:
    from udl.core.service import UDLService

# Package Imports
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveInt,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)

# Local Imports
from udl.config import Duration
from udl.db.models import JsonObject, utcnow
from udl.db.records import Name, SignInName
from udl.plugins.apps.orch import names
from udl.plugins.apps.orch.models import (
    AgentRole,
    AgentStatus,
    HostName,
    Key,
    Markdown,
    ModelOutageShape,
    QueueEntry,
    Title,
)
from udl.plugins.runners.base import (
    AgentEvent,
    RunnerFailed,
    RunnerLimited,
    SessionRef,
    TextDelta,
    ToolFinished,
    ToolStarted,
    TurnEnded,
    Usage,
)


class AgentAccess(Protocol):
    """What an agent's powers are read from (its stored record or its shape)."""

    @property
    def name(self) -> str: ...

    @property
    def role(self) -> object: ...

    def access_roles(self) -> tuple[str, ...]: ...


__all__ = [
    "Agent",
    "AgentInfo",
    "AgentRole",
    "AgentSession",
    "AgentStatus",
    "Agents",
    "AnAgentEvent",
    "ClearOutageRequest",
    "DeleteAgentRequest",
    "GetAgentRequest",
    "GetSessionRequest",
    "ListAgentsRequest",
    "ManagerPowers",
    "OpenTask",
    "PauseAgentRequest",
    "ResumeAgentRequest",
    "Said",
    "SendRequest",
    "Sent",
    "SessionEventShape",
    "SessionInfo",
    "SessionState",
    "SetAgentRequest",
    "StopSessionRequest",
    "fallback_problem",
]


class Said(AgentEvent):
    """What the person said to a chat (29.12): their own words, the first line of its turn's
    transcript, so a page that draws a chat draws both sides of it."""

    kind: Literal["said"] = "said"
    text: Markdown
    """What they said."""


AnAgentEvent = Annotated[
    TextDelta
    | ToolStarted
    | ToolFinished
    | Usage
    | TurnEnded
    | RunnerLimited
    | RunnerFailed
    | Said,
    Field(discriminator="kind"),
]
"""One thing that happened in a session, as its runner said it — and, in a chat, what the
person said too (the `kind` says which)."""

_AN_EVENT: Final = TypeAdapter(AnAgentEvent)


def an_event(event: AgentEvent) -> AnAgentEvent:
    """`event` as the transcript holds it: the kinds are the same, so this reads it as one of
    them (`kind` says which)."""
    return _AN_EVENT.validate_python(event)


class SessionState(StrEnum):
    """Where a session is: what its dispatcher last saw of it."""

    STARTING = "starting"
    RUNNING = "running"
    IDLE = "idle"  # it answered a turn and waits for the next
    WAITING = "waiting"  # set aside: the agent works another task, or it waits on time (63.3)
    LIMITED = "limited"  # its harness is out of quota (see limited_until)
    FAILED = "failed"  # its harness failed (a question is raised, 27.7)
    ENDED = "ended"  # it is over


class ManagerPowers(BaseModel):
    """What a manager may do for its reports (O-D10): each power is off until it is given, and
    each switches on operations in its role's list, always within its own subtree (27.8)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    assign: bool = False
    """Queue suggested tasks to its reports, and reorder their queues."""
    answer: bool = False
    """Answer its reports' questions (else they go up, to the humans)."""
    review: bool = False
    """Its OK is needed before a report's task is ready."""
    plan: bool = False
    """Create and split tasks within the features its reports work on."""
    agents: bool = False
    """Make and change agents below it."""


def powers_for_statements(statements: Iterable[object]) -> ManagerPowers:
    """The manager powers `statements` give, read by the one permission engine (57.4)."""
    from udl.people.permissions import evaluate_for
    from udl.people.policy import WORKSPACE, Statement

    given = [statement for statement in statements if isinstance(statement, Statement)]
    return ManagerPowers(
        assign=evaluate_for(given, "orch.assigns", None, WORKSPACE).allowed,
        answer=evaluate_for(given, "orch.answers", None, WORKSPACE).allowed,
        review=evaluate_for(given, "orch.review", None, WORKSPACE).allowed,
        plan=evaluate_for(given, "orch.plan", None, WORKSPACE).allowed,
        agents=evaluate_for(given, "orch.agents", None, WORKSPACE).allowed,
    )


def powers_for_access(roles: Iterable[str]) -> ManagerPowers:
    """The manager powers the built-in names in `roles` give; what custom roles and bindings
    give is read live by `powers_of`, never stored in `manages`."""
    from udl.people.permissions import workspace_statements

    return powers_for_statements(
        [statement for name in roles for statement in workspace_statements(name)]
    )


async def powers_of(service: UDLService, agent: AgentAccess) -> ManagerPowers:
    """An agent's manager powers, read from the same statements its calls are checked with:
    the built-in access roles and the workspace's own roles, bindings and rules."""
    from udl.core.service import operation_workspace
    from udl.people.grants import statements_for
    from udl.people.principals import Principal, PrincipalKind

    who = Principal(
        kind=PrincipalKind.AGENT,
        name=agent.name,
        role=str(agent.role),
        roles=agent.access_roles(),
    )
    statements = await statements_for(
        who,
        operation_workspace(service),
        hub=service.hub_db,
        db=service.db,
        registry=service.registry,
    )
    return powers_for_statements(statements)


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)


def fallback_problem(model: str, fallbacks: list[str]) -> str | None:
    """What is wrong with a model's fallback list, or None when it is fine."""
    if any(not one.strip() for one in fallbacks):
        return "a fallback model must not be empty"
    if len(set(fallbacks)) != len(fallbacks):
        return "fallback models must not repeat"
    if model and model in fallbacks:
        return "the model cannot also be one of its fallbacks"
    return None


class Agent(_Model):
    """An agent: the harness it runs, where and how, its role and its place in the hierarchy.

    It reports to the humans unless its `manager` is another agent, and its `projects` are the
    ones it works (empty: all of them)."""

    name: Name
    """What it is called (unique; e.g. deepseek-b)."""
    made_by: Name | None = None
    """The agent or person that made it (None: made before 62.14, or by udl itself)."""
    owner: Name | None = None
    """The handle of the user who owns it (None: the server's owner)."""

    @field_validator("owner", mode="before")
    @classmethod
    def _owner_or_none(cls, value: object) -> object:
        return None if value == "" else value

    title: Title
    """How it is shown (e.g. deepseek-b)."""
    runner: Name
    """The runner plugin that starts its sessions (e.g. claude-code)."""
    sign_ins: list[SignInName] = Field(default_factory=list[SignInName])
    """The named sign-ins its sessions may use (62.12); empty: only the Default one."""
    runner_options: JsonObject = Field(default_factory=dict)
    """What its runner is given (its own options' fields; a secret is a reference)."""
    model: str = ""
    """The model it runs (empty: its runner's default)."""
    fallbacks: list[str] = Field(default_factory=list[str])
    """Other models to try, in order, when this one is out of quota or gone (44.1)."""
    fallback_after: Duration = timedelta(minutes=10)
    """How long a limit may be before another model is tried (44.1): a shorter one waits."""
    fallback_retry: Duration = timedelta(hours=1)
    """How long an outage lasts when the harness gave no time (44.1)."""
    host: HostName = "local"
    """The host it runs on (udl.hosts; local is where udl runs)."""
    role: AgentRole = AgentRole.IMPLEMENTER
    """What it does: implements, manages, or reviews."""
    access: list[str] | None = None
    """The built-in or custom access roles it holds (57.4). None: the old shape, read from
    `role` and `manages`; an empty list gives nothing."""
    manager: Name | None = None
    """The agent it reports to (None: the humans), whose role must be manager."""
    manages: ManagerPowers = Field(default_factory=ManagerPowers)
    """What it may do for its reports, when it is a manager (O-D10)."""
    projects: list[Name] = Field(default_factory=list)
    """The projects it works (empty: all of them)."""
    brief: Markdown = ""
    """What it is told of itself, as markdown, added to its instructions."""
    max_nudges: PositiveInt = 3
    """How many times it may be nudged towards finishing a task before a person is asked."""
    max_open_tasks: int = Field(default=3, ge=1, le=10)
    """How many tasks it may have in progress at once (63.3): more wait on its queue."""
    enabled: bool = True
    """Whether udl starts sessions for it at all."""
    paused: bool = False
    """Whether a person paused it: nothing is dispatched to it until it is resumed."""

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

        return powers_for_statements(
            [statement for name in self.access_roles() for statement in workspace_statements(name)]
        )

    def status(
        self,
        session: AgentSession | None,
        *,
        offline: bool = False,
        now: datetime | None = None,
    ) -> AgentStatus:
        """What it is doing, from its session (`offline` is its host's check, 27.7): paused wins
        over everything, then a host that did not answer, then its session's state."""
        if self.paused:
            return AgentStatus.PAUSED
        if offline:
            return AgentStatus.OFFLINE
        if session is None:
            return AgentStatus.IDLE
        if session.state is SessionState.LIMITED:
            # (Until its quota is back it is limited; once it is, nothing runs until the
            # dispatcher starts it again.)
            until = session.limited_until
            return (
                AgentStatus.LIMITED
                if until is None or until > (now or utcnow())
                else AgentStatus.IDLE
            )
        if session.state in (SessionState.STARTING, SessionState.RUNNING):
            return AgentStatus.WORKING
        if session.state in (SessionState.IDLE, SessionState.FAILED, SessionState.WAITING):
            return AgentStatus.WAITING
        return AgentStatus.IDLE  # (ended: it has nothing running)


class AgentSession(_Model):
    """A session an agent is in: the harness's own session (its ref), where it got to, what it
    has used, and what it last said."""

    id: UUID
    """Its id (what `orch_get_session` and `orch_stop_session` take)."""
    agent: Name
    """The agent whose session it is."""
    task: str = ""
    """The task it works (a task's key; empty: its manager's standing session)."""
    ref: SessionRef
    """The harness's session: the runner, its id, the folder and the host."""
    state: SessionState = SessionState.STARTING
    """Where it is."""
    turns: NonNegativeInt = 0
    """How many turns it has taken."""
    nudges: NonNegativeInt = 0
    """How many times it has been nudged towards finishing."""
    limited_until: AwareDatetime | None = None
    """When its harness's quota is back, when it said (None: it did not say)."""
    model: str = ""
    """What model this session was started with (44.1)."""
    switched_from: str = ""
    """The model this session took over from, when it switched (44.1)."""
    switched_at: AwareDatetime | None = None
    """When it switched (the clock's time, 44.1)."""
    tokens_in: NonNegativeInt = 0
    """The tokens it was given, over its turns."""
    tokens_out: NonNegativeInt = 0
    """The tokens it wrote, over its turns."""
    cost: Decimal | None = None
    """What it has cost, in USD, when its harness says (None: it does not charge per turn)."""
    last_text: str = ""
    """What it last said (the end of its last turn's answer)."""


# ---------------------------------------------------------------------------------------------
# Agents and their sessions (27.9)
# ---------------------------------------------------------------------------------------------


class SessionEventShape(_Model):
    """One thing that happened in a session, as an operation answers it."""

    turn: NonNegativeInt = 0
    """The turn it happened in (0: before the first one)."""
    at: AwareDatetime
    """When it was stored."""
    event: AnAgentEvent
    """What happened (its `kind` says which of the runner's events it is)."""


class SessionInfo(_Model):
    """A session as an operation answers it: where it is, what it has used, and its transcript
    (paged: `events` is the page, `total` is how many there are)."""

    id: UUID
    """Its id (what `orch_get_session` and `orch_stop_session` take)."""
    agent: Name
    """The agent whose session it is."""
    project: str = ""
    """The project its task is in (empty: its manager's standing session)."""
    task: str = ""
    """The task it works (empty: its manager's standing session)."""
    ref: SessionRef
    """The harness's session: the runner, its id, the folder and the host."""
    state: SessionState
    """Where it is."""
    turns: NonNegativeInt = 0
    """How many turns it has taken."""
    nudges: NonNegativeInt = 0
    """How many times it has been nudged."""
    limited_until: AwareDatetime | None = None
    """When its harness's quota is back, when it said."""
    model: str = ""
    """What model this session was started with (44.1)."""
    switched_from: str = ""
    """The model this session took over from, when it switched (44.1)."""
    switched_at: AwareDatetime | None = None
    """When it switched (the clock's time, 44.1)."""
    sign_in: str = "Default"
    """The sign-in this session belongs to (62.12)."""
    switched_from_sign_in: str = ""
    """The sign-in this session took over from, when it switched (62.12)."""
    switched_sign_in_at: AwareDatetime | None = None
    """When it switched sign-in (the clock's time, 62.12)."""
    tokens_in: NonNegativeInt = 0
    """The tokens it was given, over its turns."""
    tokens_out: NonNegativeInt = 0
    """The tokens it wrote, over its turns."""
    cost: Decimal | None = None
    """What it has cost, in USD, when its harness says."""
    last_text: str = ""
    """What it last said."""
    created_at: AwareDatetime
    """When it started."""
    events: list[SessionEventShape] = Field(default_factory=list[SessionEventShape])
    """The transcript's page (oldest first)."""
    total: NonNegativeInt = 0
    """How many events its transcript has."""


class OpenTask(_Model):
    """One task an agent has open (63.5): what it is doing, or what it waits for and since when."""

    project: str = ""
    """The project it is in."""
    key: Key
    """Its key within the project."""
    title: Title
    """What it is, in a line."""
    state: Literal["working", "waiting", "set_aside", "idle"]
    """What the agent is doing with it: working on it, waiting for something, set aside, or idle
    (in progress with no running session)."""
    waits_for: Literal["tests", "ci", "bot", "manager", "answer", "limit"] | None = None
    """What it waits for, when it waits."""
    since: AwareDatetime | None = None
    """When that began."""
    job: UUID | None = None
    """The gate or test job it waits for, when it waits on one."""
    pull: str | None = None
    """The pull request it is on, when it has one."""
    stacked_on: Key | None = None
    """The task its branch is built on, when it is stacked (63.4)."""


class AgentInfo(_Model):
    """An agent as an operation answers it: what it is, what it is doing, its session, its queue
    and the agents that report to it."""

    agent: Agent
    """The agent."""
    status: AgentStatus
    """What it is doing now (derived: never stored)."""
    session: AgentSession | None = None
    """Its current session, when it has one (the record: where it got to and what it cost, not
    its transcript — `orch_get_session` reads that)."""
    queue: list[QueueEntry] = Field(default_factory=list[QueueEntry])
    """Its tasks, in the order it will work them."""
    open: list[OpenTask] = Field(default_factory=list[OpenTask])
    """Its open (`in_progress`) tasks, in queue order (63.5)."""
    limit: int = 3
    """How many tasks it may have open at once (`max_open_tasks`)."""
    reports: list[Name] = Field(default_factory=list[Name])
    """The agents that report to it."""
    usage: str = ""
    """What it has left, in one line (27.14: `$3.36 of $8 left`, or `412 of 1,000 requests
    left, resets 11:00`); empty for an agent with nothing to measure."""
    current_model: str = ""
    """The model it is on now: its session's, or its first choice when it has none (44.2)."""
    switched_from: str = ""
    """The model it switched from, when its session is on another model (44.2)."""
    outages: list[ModelOutageShape] = Field(default_factory=list[ModelOutageShape])
    """The models that are out for it now, earliest back first (44.2)."""
    sign_in: str = "Default"
    """The sign-in its current session uses (62.12)."""
    sign_ins: list[str] = Field(default_factory=list[str])
    """The sign-ins it may use, in order (62.12)."""
    can_like: bool = False
    """Whether the caller may use this agent as `like` (62.14)."""
    can_control: bool = False
    """Whether the caller may pause, edit, delete or issue a token for this agent."""


class ClearOutageRequest(_Model):
    """Trying a model again after an outage (44.2): the first choice unless `model` names one."""

    name: Name
    """The agent whose outage is cleared."""
    model: str = ""
    """The model to try again (empty: its first choice)."""


class ListAgentsRequest(_Model):
    """Listing the agents."""

    project: Name | None = None
    """Only the agents that work this project (None: all of them)."""


class Agents(_Model):
    """Every agent, each as `AgentInfo` answers one."""

    items: list[AgentInfo] = Field(default_factory=list[AgentInfo])
    """The agents, by name."""
    note: str = Field(default="", exclude=True)
    """A hint for the CLI, never part of the API's answer: when more than two gate jobs wait,
    it says so and points at `gates_per_host` (63.6)."""
    can_make: bool = False
    """Whether the caller may make or change agents (`orch.agents` on the workspace)."""
    can_admin: bool = False
    """Whether the caller may set the bound fields of an agent (`orch.admin`, unlimited)."""


class GetAgentRequest(_Model):
    """One agent, with its queue, its session and its reports."""

    name: Name
    """The agent's name."""


class SetAgentRequest(_Model):
    """Creating or editing an agent: what is not given is kept, and a new one needs a title and
    a runner. `manager` set to `""` clears it (the agent reports to the humans)."""

    @field_validator("name")
    @classmethod
    def _not_a_person(cls, value: str) -> str:
        return names.agent_name(value)

    name: Name
    """The agent's name (unique)."""
    like: Name | None = None
    """Take how it runs (machine, harness, options, model, fallbacks and limits) from this
    agent; a new agent also takes its brief and projects unless given. A maker without
    `orch.admin` may only use itself, one below it, or one of its own."""
    owner: Name | Literal[""] | None = None
    """The handle of the user who owns it. Left out: kept, or for a new agent whoever makes it;
    `""`: the server's owner (on a hub with an active admin, orch gives such an agent to the
    first admin at its next start)."""
    title: Title | None = None
    """How it is shown."""
    runner: Name | None = None
    """The runner plugin that starts its sessions (e.g. claude-code)."""
    sign_ins: list[SignInName] | None = None
    """The named sign-ins its sessions may use (62.12); empty: only the Default one."""
    runner_options: JsonObject | None = None
    """What its runner is given (its own options' fields; a secret is a reference)."""
    model: str | None = None
    """The model it runs (empty: its runner's default)."""
    fallbacks: list[str] | None = None
    """Other models to try, in order, when its own is out of quota or gone (44.1). To clear the
    list from the CLI, pass an empty list with `--input '{"fallbacks": []}'`."""
    fallback_after: Duration | None = None
    """How long a limit may be before another model is tried (44.1)."""
    fallback_retry: Duration | None = None
    """How long an outage lasts when the harness gave no time (44.1)."""
    host: HostName | None = None
    """The host it runs on."""
    role: AgentRole | None = None
    """What it does: implements, manages, or reviews."""
    access: list[str] | None = None
    """The built-in or custom access roles it holds (57.4). Left out: kept (for a new agent,
    the roles its `role` and `manages` give it); an empty list gives nothing."""
    manager: str | None = None
    """The agent it reports to, or `""` for the humans."""
    manages: ManagerPowers | None = None
    """What it may do for its reports, when it is a manager."""
    projects: list[Name] | None = None
    """The projects it works (empty: all of them)."""
    brief: Markdown | None = None
    """What it is told of itself, as markdown."""
    max_nudges: PositiveInt | None = None
    """How many times it may be nudged before a person is asked."""
    max_open_tasks: Annotated[PositiveInt, Field(le=10)] | None = None
    """How many tasks it may have in progress at once (63.3), 1 to 10."""
    enabled: bool | None = None
    """Whether udl starts sessions for it at all."""
    paused: bool | None = None
    """Whether a person paused it."""

    @field_validator("fallbacks")
    @classmethod
    def _no_repeats(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if any(not one.strip() for one in value):
            raise ValueError("a fallback model must not be empty")
        if len(set(value)) != len(value):
            raise ValueError("fallback models must not repeat")
        return value

    @field_validator("fallback_after", "fallback_retry")
    @classmethod
    def _positive_fallback_duration(
        cls, value: timedelta | None, info: ValidationInfo
    ) -> timedelta | None:
        if value is not None and value <= timedelta(0):
            raise ValueError(f"{info.field_name} must be greater than zero")
        return value


class DeleteAgentRequest(_Model):
    """Deleting an agent: refused while it has reports or an unfinished task."""

    name: Name
    """The agent's name."""


class PauseAgentRequest(_Model):
    """Pausing an agent: nothing is dispatched to it until it is resumed."""

    name: Name
    """The agent's name."""


class ResumeAgentRequest(_Model):
    """Resuming an agent: what it has queued is dispatched again."""

    name: Name
    """The agent's name."""


class GetSessionRequest(_Model):
    """A session and a page of its transcript."""

    session: UUID
    """The session's id."""
    offset: NonNegativeInt = 0
    """How many of its events to skip (the transcript's order)."""
    limit: PositiveInt = 50
    """How many to return."""


class StopSessionRequest(_Model):
    """Stopping a session: it ends, and nothing it was doing goes on."""

    session: UUID
    """The session's id."""


class SendRequest(_Model):
    """A message typed into an agent's session (the owner's only).

    `delivery: "turn"` (the only one there is for now) sends it as a turn of its own through the
    agent's runner: the session must be between turns, and the message reaches the agent when it
    is. `"steer"` is refused with a reason — none of udl's harnesses takes input mid-turn, and a
    message kept for the next turn would not be what a person said mid-turn, only a queued one
    (27.11's chats need the same answer for permission prompts)."""

    agent: Name
    """The agent whose session it is."""
    text: Markdown
    """What is said (markdown)."""
    delivery: Literal["turn", "steer"] = "turn"
    """How it is given: as a turn of its own, or steered into the running one."""


class Sent(_Model):
    """What `orch_send` did: the session it went to, and the turn it was."""

    session: UUID
    """The session it went to."""
    turn: int
    """The turn it was (the session's count of turns before it: 0 is its first)."""
