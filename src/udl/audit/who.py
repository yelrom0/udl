"""Who decided an audited change: filled in one place."""

# Local Imports
from udl.audit.models import AuditVia, DecidedBy
from udl.core.operations import Caller
from udl.people.principals import Principal, PrincipalKind

_AI_VIA = {Caller.MCP, AuditVia.MCP}
_RULE_VIA = {Caller.AUTOMATION, AuditVia.AUTOMATION, AuditVia.SYSTEM}


def _via(via: Caller | AuditVia | str | None) -> str | None:
    if via is None:
        return None
    return str(via)


def decided_by(
    principal: Principal | None, via: Caller | AuditVia | str | None = None
) -> DecidedBy:
    """Whether a change was decided by a person, an AI, or udl's own rule.

    An agent, a chat, an OAuth or MCP client, and a session udl knows as an AI's are AI. udl's
    own calls, automations, devices and the public unauthenticated path are rules; the rest are
    people."""
    if principal is None:
        return DecidedBy.RULE
    chosen = _via(via if via is not None else principal.via)
    if principal.kind in (PrincipalKind.SYSTEM, PrincipalKind.DEVICE):
        return DecidedBy.RULE
    if principal.kind in (PrincipalKind.AGENT, PrincipalKind.CHAT):
        return DecidedBy.AI
    if chosen in _RULE_VIA:
        return DecidedBy.RULE
    if chosen in _AI_VIA:
        return DecidedBy.AI
    if principal.kind is PrincipalKind.PUBLIC:
        return DecidedBy.RULE
    return DecidedBy.HUMAN
