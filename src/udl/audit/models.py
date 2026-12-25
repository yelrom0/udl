"""The audit entry record and its shapes."""

# System Imports
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

# Package Imports
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    NonNegativeInt,
    StringConstraints,
    computed_field,
    field_validator,
)

# Local Imports
from udl.audit_choices import AuditChoices
from udl.db.models import JsonObject, utcnow
from udl.db.records import Record, RecordScope, SyncRule
from udl.errors import ErrorCode

Hash = Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{64})?$")]
"""A SHA-256 digest in lowercase hex, or empty before it is computed."""


class AuditVia(StrEnum):
    """How a change reached udl."""

    CLI = "cli"
    API = "api"
    MCP = "mcp"
    WEB = "web"
    AUTOMATION = "automation"
    DEVICE = "device"
    SYSTEM = "system"


class AuditOutcome(StrEnum):
    """What came of the call."""

    OK = "ok"
    REFUSED = "refused"
    FAILED = "failed"


class DecidedBy(StrEnum):
    """Who made the decision: a person, an AI, or udl's own rule."""

    HUMAN = "human"
    AI = "ai"
    RULE = "rule"


class AuditOrigin(BaseModel):
    """Where the call came from: the client address, user agent and device (when known)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    address: str | None = None
    user_agent: str | None = None
    device: str | None = None
    interface: AuditVia | None = None
    request_id: str | None = None
    node: str | None = None


class AuditTarget(BaseModel):
    """What the call acted on: a kind and key, e.g. `task:udl/22.4`, and a URL when there is one."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    key: str
    url: str | None = None

    @field_validator("kind", "key", mode="before")
    @classmethod
    def _text(cls, value: object) -> object:
        return str(value) if value is not None else value


class AuditSwitch(Record):
    """The stored audit log switch, one for the whole udl."""

    kind = "audit_switch"
    scope = RecordScope.HUB
    sync = SyncRule.NEVER
    indexed = ("key",)
    unique = (("key",),)

    key: str = "global"
    enabled: bool = False
    choices: AuditChoices = Field(default_factory=AuditChoices.standard)

    @classmethod
    def example(cls) -> Self:
        return cls(key="global", enabled=True)


class AuditContent(Record):
    """What was asked or answered, whole and compressed, append-only like the entries."""

    kind = "audit_content"
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER
    append_only = True
    indexed = ("log", "digest")
    unique = (("log", "digest"),)

    log: str = Field(min_length=1)
    digest: Hash
    size: NonNegativeInt = 0
    body: str = ""

    @classmethod
    def example(cls) -> Self:
        return cls(log="hub", digest="a" * 64, size=2, body="")


class AuditEntry(Record):
    """One audit entry: append-only, kept until its time, and chained to the one before it."""

    kind = "audit_entry"
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER
    append_only = True
    indexed = (
        "log",
        "seq",
        "at",
        "actor",
        "action",
        "outcome",
        "correlation",
        "keep_until",
    )
    unique = (("log", "seq"),)

    log: str = Field(min_length=1)
    seq: NonNegativeInt = 0
    at: AwareDatetime = Field(default_factory=utcnow)
    actor: str = Field(min_length=1)
    on_behalf_of: list[str] = Field(default_factory=list)
    via: AuditVia
    credential: str | None = None
    origin: AuditOrigin = Field(default_factory=AuditOrigin)
    action: str = Field(min_length=1)
    target: AuditTarget | None = None
    outcome: AuditOutcome
    error: ErrorCode | None = None
    request: JsonObject = Field(default_factory=dict)
    by: DecidedBy
    proof: Literal["signed"] | None = None
    keep_until: AwareDatetime | None = None
    asked: Hash = ""
    answered: Hash = ""
    changed: list[str] = Field(default_factory=list)
    left_out: list[str] = Field(default_factory=list)
    correlation: str | None = None
    prev_hash: Hash = ""
    hash: Hash = ""

    @field_validator("target", mode="before")
    @classmethod
    def _target(cls, value: object) -> object:
        if isinstance(value, str):
            kind, separator, key = value.partition(":")
            if not separator:
                raise ValueError("An audit target is 'kind:key' or an AuditTarget")
            return {"kind": kind, "key": key}
        return value

    @classmethod
    def example(cls) -> AuditEntry:
        return cls(
            log="hub",
            seq=1,
            at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
            actor="user:alice",
            on_behalf_of=["user:bob"],
            via=AuditVia.WEB,
            credential="session:example",
            origin=AuditOrigin(address="127.0.0.1", user_agent="example", interface=AuditVia.WEB),
            action="orch_set_task",
            target=AuditTarget(kind="task", key="udl/22.4"),
            outcome=AuditOutcome.OK,
            error=None,
            request={"project": "udl", "key": "22.4"},
            by=DecidedBy.HUMAN,
            proof=None,
            keep_until=None,
            asked="",
            answered="",
            changed=["state"],
            correlation="correlation-1",
            prev_hash="",
            hash="",
        )


class GetAuditEntryRequest(BaseModel):
    """Which audit entry to show."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    seq: NonNegativeInt


class AuditEntryView(BaseModel):
    """One audit entry as `show` gives it: who, through what, for whom, what was asked and
    what came back."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    log: str
    seq: NonNegativeInt
    at: AwareDatetime
    actor: str
    on_behalf_of: list[str] = Field(default_factory=list[str])
    via: AuditVia
    credential: str | None = None
    origin: AuditOrigin
    action: str
    target: AuditTarget | None = None
    outcome: AuditOutcome
    error: ErrorCode | None = None
    request: JsonObject = Field(default_factory=dict[str, JsonValue])
    by: DecidedBy
    left_out: list[str] = Field(default_factory=list[str])
    correlation: str | None = None
    asked: str | None = None
    answered: str | None = None
    asked_size: NonNegativeInt | None = None
    answered_size: NonNegativeInt | None = None
    asked_content: JsonValue | None = None
    answered_content: JsonValue | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def left_out_text(self) -> str:
        """What was left out by choice, in words."""
        if not self.left_out:
            return ""
        return "not recorded (turned off): " + ", ".join(self.left_out)
