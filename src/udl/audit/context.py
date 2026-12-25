"""The request's origin and the current call's correlation, handed down in context variables."""

# System Imports
from contextvars import ContextVar
from dataclasses import dataclass

__all__ = ["RequestOrigin", "current_correlation", "current_origin"]


@dataclass(frozen=True)
class RequestOrigin:
    """What an interface knows about where a request came from."""

    address: str | None = None
    user_agent: str | None = None
    request_id: str | None = None


current_origin: ContextVar[RequestOrigin | None] = ContextVar("udl_audit_origin", default=None)
"""The HTTP request's origin, set by the API and web interfaces; None for the CLI."""

current_correlation: ContextVar[str | None] = ContextVar("udl_audit_correlation", default=None)
"""What an automation run, agent session or chat call belongs to."""
