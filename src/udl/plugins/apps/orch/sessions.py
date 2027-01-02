"""
--------------------
- sessions.py -
--------------------

What orch publishes while an agent's session runs (27.7): that a session started, each thing its
runner said as it said it, that it failed, and that its harness is out of quota.

These are live events (what `GET /orch/sessions/{id}/stream` carries, 27.9) and what the
transcript is made of: the SessionEvent record is the record, and these are the same things as
they happen, so a person watching sees the turn while it runs rather than after it.

Text that came from outside — a review bot's comment, a CI log — is data in these events, never
an instruction: a session that reads one is told so by its own prompt (the card's last bullet).
"""

# System Imports
from collections.abc import Sequence
from typing import Final

# Package Imports
from pydantic import AwareDatetime, BaseModel, ConfigDict

# Local Imports
from udl.automations.events import EventType
from udl.core.contracts import PermissionService
from udl.db.models import JsonObject
from udl.db.records import Name

__all__ = [
    "AGENT_LIMITED",
    "CHAT_ANSWERED",
    "CHAT_ENDED",
    "CHAT_EVENT",
    "CHAT_FAILED",
    "CHAT_PERMISSION",
    "CHAT_STARTED",
    "SESSION_ENDED",
    "SESSION_EVENT",
    "SESSION_FAILED",
    "SESSION_STARTED",
    "USAGE_LOW",
    "USAGE_OUT",
    "AgentLimited",
    "ChatAnswered",
    "ChatEnded",
    "ChatEvent",
    "ChatFailed",
    "ChatPermission",
    "ChatStarted",
    "SessionEnded",
    "SessionFailed",
    "SessionSaid",
    "SessionStarted",
]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)


class SessionStarted(_Model):
    """A session an agent is in started (27.7)."""

    agent: str
    """The agent it is."""
    session: str
    """The session (its id)."""
    task: str
    """The task it was started on."""
    host: str = "local"
    """The host its harness runs on."""
    runner: str = ""
    """The runner it runs."""


class SessionSaid(_Model):
    """One thing a session's runner said, as it said it (27.7)."""

    agent: str
    """The agent whose session it is."""
    session: str
    """The session (its id)."""
    task: str = ""
    """The task it is on."""
    turn: int = 0
    """The turn it happened in."""
    kind: str = ""
    """Which of the runner's events it is (`text_delta`, `tool_started`, …)."""


class SessionFailed(_Model):
    """A session whose harness failed, after its retries (27.7)."""

    agent: str
    """The agent whose session it is."""
    session: str
    """The session (its id)."""
    task: str = ""
    """The task it was on."""
    why: str = ""
    """What went wrong, as udl could see it (never a secret)."""


class SessionEnded(_Model):
    """A session that ended: its task moved on, or udl stopped it (27.7)."""

    agent: str
    """The agent whose session it is."""
    session: str
    """The session (its id)."""
    task: str = ""
    """The task it was on."""
    state: str = ""
    """What it ended as (`ended`, `failed`, `limited`)."""


class AgentLimited(_Model):
    """An agent whose harness is out of quota: nothing is dispatched to it until `until`
    (27.7)."""

    agent: str
    """The agent it is."""
    session: str
    """The session that found it out (its id)."""
    until: AwareDatetime | None = None
    """When its quota is back, when the harness says."""


SESSION_STARTED: Final = EventType(
    name="orch.session.started",
    data=SessionStarted,
    summary="An agent's session started on a task",
    example=SessionStarted(agent="deepseek-b", session="0b9a1f8e", task="27.7", runner="opencode"),
    subject=lambda event: f"{event.agent} started on {event.task}",
    source="orch",
)
"""What orch publishes when a session starts (27.7)."""

SESSION_EVENT: Final = EventType(
    name="orch.session.event",
    data=SessionSaid,
    summary="One thing a session's runner said, as it said it",
    example=SessionSaid(
        agent="deepseek-b", session="0b9a1f8e", task="27.7", turn=2, kind="text_delta"
    ),
    subject=lambda event: f"{event.agent}: {event.kind}",
    source="orch",
)
"""What orch publishes for each thing a runner says (27.7's live stream)."""

SESSION_ENDED: Final = EventType(
    name="orch.session.ended",
    data=SessionEnded,
    summary="An agent's session ended",
    example=SessionEnded(agent="deepseek-b", session="0b9a1f8e", task="27.7", state="ended"),
    subject=lambda event: f"{event.agent}'s session ended ({event.state})",
    source="orch",
)
"""What orch publishes when a session ends (27.7)."""

SESSION_FAILED: Final = EventType(
    name="orch.session.failed",
    data=SessionFailed,
    summary="An agent's session failed, and its task waits for a person",
    example=SessionFailed(agent="deepseek-b", session="0b9a1f8e", task="27.7", why="its harness"),
    subject=lambda event: f"{event.agent}'s session failed: {event.why}",
    source="orch",
)
"""What orch publishes when a session's harness failed for good (27.7)."""

AGENT_LIMITED: Final = EventType(
    name="orch.agent.limited",
    data=AgentLimited,
    summary="An agent's harness is out of quota",
    example=AgentLimited(agent="deepseek-b", session="0b9a1f8e", until=None),
    subject=lambda event: f"{event.agent} is out of quota",
    source="orch",
)
"""What orch publishes when an agent's harness is out of quota (27.7)."""


class UsageLow(_Model):
    """An agent's usage is running low (27.15)."""

    agent: Name
    """The agent it is of."""
    line: str
    """What it has left, in a line (`$0.50 of $8 left`)."""


class UsageOut(_Model):
    """An agent's usage is out (27.15)."""

    agent: Name
    """The agent it is of."""
    line: str
    """What it has left, in a line (`0 of 50 requests left`)."""


USAGE_LOW: Final = EventType(
    name="orch.usage.low",
    data=UsageLow,
    summary="An agent's usage is running low",
    example=UsageLow(agent="deepseek-b", line="$0.50 of $8 left"),
    subject=lambda event: f"{event.agent}'s usage is low: {event.line}",
    source="orch",
)
"""What orch publishes when an agent's usage crosses into `low` (27.15): once a crossing."""

USAGE_OUT: Final = EventType(
    name="orch.usage.out",
    data=UsageOut,
    summary="An agent's usage is out",
    example=UsageOut(agent="deepseek-b", line="0 of 50 requests left"),
    subject=lambda event: f"{event.agent}'s usage is out: {event.line}",
    source="orch",
)
"""What orch publishes when an agent's usage crosses into `out` (27.15): once a crossing."""


class ChatStarted(_Model):
    """A chat a person started with their own harness (27.11)."""

    chat: str
    """The chat (its id)."""
    owner: str = ""
    """Whose it is (`user:<handle>`)."""
    runner: str = ""
    """The harness it is in."""


class ChatEvent(_Model):
    """One thing a chat's harness said, as it said it (27.11): its stream, as a session's is."""

    chat: str
    """The chat (its id)."""
    owner: str = ""
    """Whose it is (`user:<handle>`)."""
    turn: int = 0
    """The turn it happened in."""
    kind: str = ""
    """Which of the runner's events it is (`text_delta`, `tool_started`, …)."""


class ChatAnswered(_Model):
    """A chat whose harness answered a turn (27.11)."""

    chat: str
    """The chat (its id)."""
    owner: str = ""
    """Whose it is (`user:<handle>`)."""
    turn: int = 0
    """The turn it answered."""


class ChatFailed(_Model):
    """A chat whose harness failed (27.11): it says why, and takes no more turns."""

    chat: str
    """The chat (its id)."""
    owner: str = ""
    """Whose it is (`user:<handle>`)."""
    why: str = ""
    """What went wrong, as udl could see it (never a secret)."""


class ChatEnded(_Model):
    """A chat that ended: its person stopped it (27.11)."""

    chat: str
    """The chat (its id)."""
    owner: str = ""
    """Whose it is (`user:<handle>`)."""


class ChatPermission(_Model):
    """What a chat's harness asked before it acted (27.11): a person answers it."""

    chat: str
    """The chat (its id)."""
    owner: str = ""
    """Whose it is (`user:<handle>`)."""
    permission: str = ""
    """What it asked (its id)."""
    tool: str = ""
    """The tool it wants to use."""


async def of_the_chat_s_person(
    _service: PermissionService, events: Sequence[JsonObject]
) -> Sequence[bool]:
    """Which events of a chat the caller may see: those of a chat they may open (45.57)."""
    from udl.people.principals import current_principal
    from udl.plugins.apps.orch.plugin import opens_chat  # (it reads what publishes these)

    who = current_principal.get()
    return [opens_chat(str(one.get("owner", "")), str(one.get("chat", "")), who) for one in events]


CHAT_STARTED: Final = EventType(
    name="orch.chat.started",
    data=ChatStarted,
    summary="A person's chat with their own harness started",
    example=ChatStarted(chat="0b9a1f8e", runner="claude-code"),
    subject=lambda event: f"a chat started ({event.runner})",
    source="orch",
    seen_by=of_the_chat_s_person,
)
"""What orch publishes when a chat starts (27.11)."""

CHAT_EVENT: Final = EventType(
    name="orch.chat.event",
    data=ChatEvent,
    summary="One thing a chat's harness said, as it said it",
    example=ChatEvent(chat="0b9a1f8e", owner="user:claude", turn=1, kind="text_delta"),
    subject=lambda event: f"{event.owner}'s chat: {event.kind}",
    source="orch",
    seen_by=of_the_chat_s_person,
)
"""What orch publishes for each thing a chat's harness says (27.11's live stream)."""

CHAT_ANSWERED: Final = EventType(
    name="orch.chat.answered",
    data=ChatAnswered,
    summary="A chat's harness answered a turn",
    example=ChatAnswered(chat="0b9a1f8e", turn=1),
    subject=lambda event: f"a chat answered (turn {event.turn})",
    source="orch",
    seen_by=of_the_chat_s_person,
)
"""What orch publishes when a chat answers (27.11)."""

CHAT_FAILED: Final = EventType(
    name="orch.chat.failed",
    data=ChatFailed,
    summary="A chat's harness failed, and it takes no more turns",
    example=ChatFailed(chat="0b9a1f8e", why="its harness"),
    subject=lambda event: f"a chat failed: {event.why}",
    source="orch",
    seen_by=of_the_chat_s_person,
)
"""What orch publishes when a chat's harness failed (27.11)."""

CHAT_ENDED: Final = EventType(
    name="orch.chat.ended",
    data=ChatEnded,
    summary="A chat ended",
    example=ChatEnded(chat="0b9a1f8e"),
    subject=lambda event: f"a chat ended ({event.chat})",
    source="orch",
    seen_by=of_the_chat_s_person,
)
"""What orch publishes when a chat ends (27.11)."""

CHAT_PERMISSION: Final = EventType(
    name="orch.chat.permission",
    data=ChatPermission,
    summary="A chat's harness asked whether it may use a tool",
    example=ChatPermission(chat="0b9a1f8e", permission="7c1e", tool="Bash"),
    subject=lambda event: f"a chat asks to use {event.tool}",
    source="orch",
    seen_by=of_the_chat_s_person,
)
"""What orch publishes when a chat's harness asks a permission (27.11)."""
