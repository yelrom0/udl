"""The audit log's two operations, shared by a hub and a single udl."""

from pydantic import BaseModel

from udl.audit.models import (
    AuditEntryView,
    GetAuditEntryRequest,
)
from udl.core.operations import APISpec, Operation, OperationHints, OperationMethod
from udl.people.operations import (
    AuditChoicesChanged,
    AuditEnabledChanged,
    AuditStatus,
    GetAuditStatusRequest,
    SetAuditChoicesRequest,
    SetAuditEnabledRequest,
)


def audit_operations(
    status_method: OperationMethod,
    set_method: OperationMethod,
    entry_method: OperationMethod,
    set_choices_method: OperationMethod,
) -> tuple[Operation, Operation, Operation, Operation]:
    """The operations that show and change the audit log's switch and choices."""
    return (
        Operation(
            name="get_audit_status",
            title="Show the audit log's state",
            request=GetAuditStatusRequest,
            response=AuditStatus,
            summary="Show the audit log's state",
            description="Whether the audit log is on, and whether the config file decides it.",
            method=status_method,
            api=APISpec("GET", "/hub/audit", status=200),
            hub_rule="hub",
            hints=OperationHints(read_only=True, idempotent=True, admin=True),
        ),
        Operation(
            name="set_audit_enabled",
            title="Turn the audit log on or off",
            request=SetAuditEnabledRequest,
            response=AuditEnabledChanged,
            summary="Turn the audit log on or off",
            description="Turn the audit log on or off, recording the change in the log.",
            method=set_method,
            api=APISpec("POST", "/hub/audit", status=200),
            hub_rule="hub",
            hints=OperationHints(idempotent=True, admin=True, mcp=False),
        ),
        Operation(
            name="get_audit_entry",
            title="Show one audit entry",
            request=GetAuditEntryRequest,
            response=AuditEntryView,
            summary="Show one audit entry",
            description=(
                "Show who asked, through which client and for whom, what was asked and what "
                "came back, for one entry of the audit log."
            ),
            method=entry_method,
            api=APISpec("GET", "/hub/audit/entries/{seq}", status=200),
            hub_rule="hub",
            hints=OperationHints(
                read_only=True,
                idempotent=True,
                admin=True,
                sensitive=True,
                permission="audit.read",
            ),
        ),
        Operation(
            name="set_audit_choices",
            title="Choose what the audit log records",
            request=SetAuditChoicesRequest,
            response=AuditChoicesChanged,
            summary="Choose what the audit log records",
            description=(
                "Choose which kinds of calls get an entry and what an entry holds, recording "
                "the change in the log."
            ),
            method=set_choices_method,
            api=APISpec("POST", "/hub/audit/choices", status=200),
            hub_rule="hub",
            hints=OperationHints(idempotent=True, admin=True, mcp=False),
        ),
    )


class StreamAuditRequest(BaseModel):
    """A stream's own entry: what opened or closed, and what went out."""

    stream: str
    permission: str
    items: int = 0
    digest: str = ""


class StreamAuditResponse(BaseModel):
    """The stream entry was written."""

    ok: bool = True


async def _record_stream(_service: object, _request: StreamAuditRequest) -> StreamAuditResponse:
    """A stream's own audit entry."""
    return StreamAuditResponse()


STREAM_OPENED = Operation(
    name="stream.opened",
    title="A stream opened",
    request=StreamAuditRequest,
    response=StreamAuditResponse,
    summary="A stream opened",
    description="A server-sent-events stream opened.",
    method=_record_stream,
    hints=OperationHints(read_only=True, sensitive=True, mcp=False),
)

STREAM_CLOSED = Operation(
    name="stream.closed",
    title="A stream closed",
    request=StreamAuditRequest,
    response=StreamAuditResponse,
    summary="A stream closed",
    description=(
        "A server-sent-events stream closed, with how many items went out and their digest."
    ),
    method=_record_stream,
    hints=OperationHints(read_only=True, sensitive=True, mcp=False),
)
