"""One writer for audit entries: called by `UDLService.call` and `HubOperations.call`."""

# System Imports
import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import anyio

# Package Imports
from pydantic import BaseModel, ValidationError

# Local Imports
from udl.audit.log import AuditLog
from udl.audit.models import AuditEntry, AuditOrigin, AuditOutcome, AuditTarget, AuditVia
from udl.audit.who import decided_by
from udl.clock import Clock
from udl.config import AuditSettings
from udl.core.operations import Caller, Operation, current_caller
from udl.errors import DatabaseError, ErrorCode, UDLError
from udl.people.principals import Principal

if TYPE_CHECKING:
    from udl.db.manager import DBManager

log = logging.getLogger(__name__)

AUDIT_WRITE_SECONDS = 30.0


@dataclass
class AuditState:
    """What a service or the hub remembers when its audit log cannot be written."""

    blocked: str | None = None
    pending: list[AuditEntry] = field(default_factory=list[AuditEntry])
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)


def _principal_label(who: Principal | None) -> str:
    if who is None:
        return "system:udl"
    return f"{who.kind}:{who.name}"


def _on_behalf_of(who: Principal | None) -> list[str]:
    found: list[str] = []
    seen: Principal | None = who.on_behalf_of if who is not None else None
    while seen is not None:
        found.append(f"{seen.kind}:{seen.name}")
        seen = seen.on_behalf_of
    return found


def _audit_via(who: Principal | None, caller: Caller | None) -> AuditVia:
    chosen = who.via if who is not None and who.via is not None else caller
    if chosen is None:
        return AuditVia.SYSTEM
    try:
        return AuditVia(chosen.value)
    except ValueError:
        return AuditVia.SYSTEM


async def _append_shielded(db: DBManager, log_name: str, entry: AuditEntry) -> None:
    """Write one entry without letting a cancelled caller stop it, within a time limit."""
    with anyio.CancelScope(shield=True):
        with anyio.move_on_after(AUDIT_WRITE_SECONDS) as limit:
            await AuditLog(db, log_name).append(entry)
        if limit.cancelled_caught:
            raise TimeoutError("the audit log write took too long")


async def check_audit(
    state: AuditState,
    db: DBManager,
    log_name: str,
    *,
    read_only: bool,
    label: str = "This workspace's",
) -> None:
    """Refuse a change while the log cannot be written; retry the pending entry first."""
    if state.blocked is None or read_only:
        return
    async with state.lock:
        if not state.pending:
            state.blocked = None
            return
        try:
            while state.pending:
                await _append_shielded(db, log_name, state.pending[0])
                state.pending.pop(0)
            state.blocked = None
        except Exception as audit_error:
            raise DatabaseError(
                f"{label} audit log cannot be written, so changes are refused: {audit_error}",
                hint="Fix the audit log's database and try again.",
            ) from audit_error


async def audit_call(
    *,
    state: AuditState,
    db: DBManager,
    log_name: str,
    audit: AuditSettings,
    clock: Clock,
    op: Operation,
    who: Principal | None,
    request: BaseModel | Mapping[str, object] | None,
    result: BaseModel | None,
    error: BaseException | None,
) -> None:
    """Write one entry for a call after it happened; keep its result if the write still fails."""
    if op.hints.read_only and not audit.reads and not op.hints.sensitive:
        return
    _ = (request, result)  # (kept for 33.10, which hashes what was asked and answered)
    via = _audit_via(who, current_caller.get())
    at = clock.now()
    retention = audit.retention
    if error is None:
        outcome = AuditOutcome.OK
        code = None
    elif isinstance(error, UDLError):
        outcome = (
            AuditOutcome.REFUSED
            if error.code
            in {
                ErrorCode.NOT_ALLOWED,
                ErrorCode.UNAUTHORIZED,
                ErrorCode.DOES_NOT_EXIST,
                ErrorCode.CONFLICT,
                ErrorCode.NOT_FOUND,
                ErrorCode.ALREADY_EXISTS,
                ErrorCode.IN_USE,
                ErrorCode.INVALID_FILTER,
            }
            else AuditOutcome.FAILED
        )
        code = error.code
    elif isinstance(error, ValidationError):
        outcome = AuditOutcome.REFUSED
        code = ErrorCode.UDL_ERROR
    else:
        outcome = AuditOutcome.FAILED
        code = ErrorCode.UDL_ERROR
    entry = AuditEntry(
        log=log_name,
        at=at,
        actor=_principal_label(who),
        on_behalf_of=_on_behalf_of(who),
        via=via,
        credential=who.credential if who is not None else None,
        origin=AuditOrigin(interface=via),
        action=op.name,
        target=AuditTarget(kind="operation", key=op.name),
        outcome=outcome,
        error=code,
        by=decided_by(who, via),
        keep_until=None if retention is None else at + retention,
    )
    for attempt in range(2):
        try:
            await _append_shielded(db, log_name, entry)
            if not state.pending:
                state.blocked = None
            return
        except Exception as audit_error:  # noqa: BLE001 - (the call result stands)
            if attempt == 0:
                continue
            log.error(
                "Could not write the audit entry for %s by %s at %s (%s): %s",
                op.name,
                entry.actor,
                entry.at.isoformat(),
                entry.outcome.value,
                audit_error,
            )
            state.blocked = str(audit_error)
            state.pending.append(entry)
