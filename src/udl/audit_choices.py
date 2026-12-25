"""What the audit log records: the choices, their defaults and the sets to start from."""

# System Imports
from typing import Final, Self

# Package Imports
from pydantic import BaseModel, ConfigDict

RECORD_KINDS: Final = (
    "changes",
    "automations",
    "ai_changes",
    "ai_reads",
    "reads",
    "sensitive_reads",
    "refused",
    "streams",
    "sign_ins",
)
DETAILS: Final = (
    "request",
    "ai_contents",
    "address",
    "program",
    "credential",
    "links",
)


class AuditChoices(BaseModel):
    """One bool for every kind and every detail the audit log can record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    changes: bool = True
    automations: bool = True
    ai_changes: bool = True
    ai_reads: bool = True
    reads: bool = False
    sensitive_reads: bool = True
    refused: bool = True
    streams: bool = True
    sign_ins: bool = True

    request: bool = True
    ai_contents: bool = True
    address: bool = True
    program: bool = True
    credential: bool = True
    links: bool = True

    def needs_secrets(self) -> bool:
        """Whether any detail written as text is on, so the secret-store values are needed."""
        return (
            self.request
            or self.ai_contents
            or self.address
            or self.program
            or self.credential
            or self.links
        )

    @classmethod
    def standard(cls) -> Self:
        """The table's defaults: everything on except a person's ordinary reads."""
        return cls()

    @classmethod
    def least(cls) -> Self:
        """Changes, automations, AI changes, refused and sign-ins; no details."""
        return cls(
            changes=True,
            automations=True,
            ai_changes=True,
            ai_reads=False,
            reads=False,
            sensitive_reads=False,
            refused=True,
            streams=False,
            sign_ins=True,
            request=False,
            ai_contents=False,
            address=False,
            program=False,
            credential=False,
            links=False,
        )

    @classmethod
    def everything(cls) -> Self:
        """Every kind and every detail."""
        return cls(reads=True)

    def left_out_details(self) -> list[str]:
        """Names of details that are off."""
        return [name for name in DETAILS if not getattr(self, name)]


class AuditRecordSettings(BaseModel):
    """The [audit.record] table: choices set in the config file, beating the stored ones."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    changes: bool | None = None
    automations: bool | None = None
    ai_changes: bool | None = None
    ai_reads: bool | None = None
    reads: bool | None = None
    sensitive_reads: bool | None = None
    refused: bool | None = None
    streams: bool | None = None
    sign_ins: bool | None = None


class AuditDetailSettings(BaseModel):
    """The [audit.details] table: detail choices set in the config file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request: bool | None = None
    ai_contents: bool | None = None
    address: bool | None = None
    program: bool | None = None
    credential: bool | None = None
    links: bool | None = None


def effective_choices(
    stored: AuditChoices,
    record: AuditRecordSettings,
    details: AuditDetailSettings,
    reads: bool = False,
) -> AuditChoices:
    """The choices in force: the stored ones, overridden by what the config file sets."""
    updates: dict[str, bool] = {}
    for name in RECORD_KINDS:
        value = getattr(record, name)
        if value is not None:
            updates[name] = value
    for name in DETAILS:
        value = getattr(details, name)
        if value is not None:
            updates[name] = value
    if reads and record.reads is None:
        updates["reads"] = True
    return stored.model_copy(update=updates)


def configured_choice_names(
    record: AuditRecordSettings, details: AuditDetailSettings, reads: bool = False
) -> list[str]:
    """The choice names the config file sets (they cannot be changed from the page)."""
    names: list[str] = []
    for name in RECORD_KINDS:
        if getattr(record, name) is not None:
            names.append(name)
    for name in DETAILS:
        if getattr(details, name) is not None:
            names.append(name)
    if reads and record.reads is None:
        names.append("reads")
    return names
