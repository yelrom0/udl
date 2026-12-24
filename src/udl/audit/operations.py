"""The audit log's two operations, shared by a hub and a single udl."""

from udl.audit.models import (
    AuditEntryView,
    GetAuditEntryRequest,
)
from udl.core.operations import APISpec, Operation, OperationHints, OperationMethod
from udl.people.operations import (
    AuditEnabledChanged,
    AuditStatus,
    GetAuditStatusRequest,
    SetAuditEnabledRequest,
)


def audit_operations(
    status_method: OperationMethod,
    set_method: OperationMethod,
    entry_method: OperationMethod,
) -> tuple[Operation, Operation, Operation]:
    """The operations that show and change the audit log's switch."""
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
    )
