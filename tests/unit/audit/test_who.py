"""Who decided: the rule that fills `by` from the principal and the interface."""

# Package Imports
import pytest

# Local Imports
from udl.audit.models import AuditVia, DecidedBy
from udl.audit.who import decided_by
from udl.core.operations import Caller
from udl.people.principals import Principal, PrincipalKind


def a(kind: PrincipalKind, via: Caller | None = None) -> Principal:
    return Principal(kind=kind, name=kind.value, via=via)


@pytest.mark.parametrize(
    ("principal", "via", "expected"),
    [
        (a(PrincipalKind.OWNER), AuditVia.WEB, DecidedBy.HUMAN),
        (a(PrincipalKind.OWNER), None, DecidedBy.HUMAN),
        (a(PrincipalKind.USER), AuditVia.WEB, DecidedBy.HUMAN),
        (a(PrincipalKind.USER), AuditVia.CLI, DecidedBy.HUMAN),
        (a(PrincipalKind.USER), AuditVia.API, DecidedBy.HUMAN),
        (a(PrincipalKind.USER), AuditVia.MCP, DecidedBy.AI),
        (a(PrincipalKind.USER), AuditVia.AUTOMATION, DecidedBy.RULE),
        (a(PrincipalKind.USER), AuditVia.DEVICE, DecidedBy.HUMAN),
        (a(PrincipalKind.USER), AuditVia.SYSTEM, DecidedBy.RULE),
        (a(PrincipalKind.USER), Caller.API, DecidedBy.HUMAN),
        (a(PrincipalKind.USER), Caller.CLI, DecidedBy.HUMAN),
        (a(PrincipalKind.AGENT), Caller.API, DecidedBy.AI),
        (a(PrincipalKind.AGENT), Caller.AUTOMATION, DecidedBy.AI),
        (a(PrincipalKind.CHAT), Caller.API, DecidedBy.AI),
        (a(PrincipalKind.CHAT), Caller.MCP, DecidedBy.AI),
        (a(PrincipalKind.USER), Caller.MCP, DecidedBy.AI),
        (a(PrincipalKind.DEVICE), Caller.API, DecidedBy.RULE),
        (a(PrincipalKind.PUBLIC), AuditVia.WEB, DecidedBy.RULE),
        (a(PrincipalKind.SYSTEM), None, DecidedBy.RULE),
        (a(PrincipalKind.SYSTEM), Caller.API, DecidedBy.RULE),
        (a(PrincipalKind.USER), Caller.AUTOMATION, DecidedBy.RULE),
        (None, None, DecidedBy.RULE),
    ],
)
def test_decided_by_follows_the_principal_and_the_interface(
    principal: Principal | None, via: Caller | None, expected: DecidedBy
) -> None:
    assert decided_by(principal, via) is expected


def test_decided_by_reads_the_principal_s_interface_when_none_is_given() -> None:
    assert decided_by(a(PrincipalKind.USER, via=Caller.MCP)) is DecidedBy.AI
    assert decided_by(a(PrincipalKind.USER, via=Caller.API)) is DecidedBy.HUMAN
    assert decided_by(a(PrincipalKind.OWNER, via=Caller.AUTOMATION)) is DecidedBy.RULE
