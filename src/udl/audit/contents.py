"""Audit contents: what an AI asked and what it was answered, kept whole and compressed."""

# System Imports
import base64
import contextlib
import hashlib
import json
import zlib
from collections.abc import Awaitable, Callable
from typing import Final, TypeIs

# Package Imports
from pydantic import BaseModel, ConfigDict, JsonValue, NonNegativeInt

# Local Imports
from udl.audit.jcs import jcs
from udl.audit.models import AuditContent, AuditEntry, AuditEntryView, Hash
from udl.core.contracts import PermissionService
from udl.core.operations import Operation, Touches
from udl.db.manager import DBManager
from udl.db.models import JsonObject
from udl.db.records import RecordQuery
from udl.errors import Conflict, DatabaseError, DoesNotExist
from udl.plugins.databases.base import DatabasePlugin


class ContentStored(BaseModel):
    """Where a piece of content was stored: its digest and its size in bytes."""

    model_config = ConfigDict(frozen=True)

    digest: Hash
    size: NonNegativeInt


def content_digest(content: JsonValue) -> str:
    """The SHA-256 of `content`'s canonical JSON (RFC 8785)."""
    return hashlib.sha256(jcs(content)).hexdigest()


def _pack(content: JsonValue) -> tuple[str, int]:
    raw = jcs(content)
    return base64.b64encode(zlib.compress(raw)).decode(), len(raw)


async def store_content(
    db: DBManager | DatabasePlugin, log: str, content: JsonValue
) -> ContentStored:
    """Keep `content` for `log`, once per log however often it is stored, and give its digest
    and size."""
    digest = content_digest(content)
    body, size = _pack(content)
    found = await db.list_records(
        AuditContent, RecordQuery(where={"log": log, "digest": digest}, limit=1)
    )
    if found:
        return ContentStored(digest=digest, size=found[0].size)
    with contextlib.suppress(Conflict):
        # (Stored a moment ago by another call; equal contents are stored once.)
        await db.upsert_record(AuditContent(log=log, digest=digest, size=size, body=body))
    return ContentStored(digest=digest, size=size)


async def load_content(db: DBManager | DatabasePlugin, log: str, digest: str) -> JsonValue | None:
    """The content whose digest is `digest` in `log`, or None when it isn't there."""
    if not digest:
        return None
    found = await db.list_records(
        AuditContent, RecordQuery(where={"log": log, "digest": digest}, limit=1)
    )
    if not found:
        return None
    try:
        raw = zlib.decompress(base64.b64decode(found[0].body))
    except ValueError, zlib.error:
        raw = b""
    if hashlib.sha256(raw).hexdigest() != digest:
        raise DatabaseError(
            f"Audit content {digest} in log {log!r} has been changed",
            hint="The stored content no longer matches its digest.",
        )
    value: JsonValue = json.loads(raw)
    return value


async def check_contents(
    db: DBManager | DatabasePlugin, log: str, entries: list[AuditEntry]
) -> None:
    """Refuse the first entry whose asked or answered content is missing, changed, or another
    entry's."""
    for entry in entries:
        for label, digest in (("asked", entry.asked), ("answered", entry.answered)):
            if not digest:
                continue
            try:
                content = await load_content(db, log, digest)
            except DatabaseError as error:
                raise DatabaseError(
                    f"Audit entry {entry.seq}'s {label} content is bad: {error.message}",
                    hint=error.hint,
                ) from None
            if content is None:
                raise DatabaseError(
                    f"Audit entry {entry.seq}'s {label} content is missing",
                    hint="The content the entry names is not in the log.",
                )


async def _content_size(
    db: DBManager | DatabasePlugin, log: str, digest: str
) -> NonNegativeInt | None:
    if not digest:
        return None
    found = await db.list_records(
        AuditContent, RecordQuery(where={"log": log, "digest": digest}, limit=1)
    )
    return found[0].size if found else None


async def entry_view(
    db: DBManager | DatabasePlugin,
    log: str,
    seq: int,
    *,
    may_see: Callable[[AuditEntry], Awaitable[bool]] | None = None,
) -> AuditEntryView | None:
    """One entry of `log` with what was asked and answered, or None when there is no such
    entry. Without permission to see the contents its digests and contents are left out, with
    only their sizes."""
    matches = await db.list_records(
        AuditEntry, RecordQuery(where={"log": log, "seq": seq}, limit=1)
    )
    if not matches:
        return None
    found = matches[0]
    see = True if may_see is None else await may_see(found)
    asked_size = await _content_size(db, log, found.asked)
    answered_size = await _content_size(db, log, found.answered)
    asked_content: JsonValue | None = None
    answered_content: JsonValue | None = None
    request: JsonObject = found.request
    if see:
        if found.asked:
            asked_content = await load_content(db, log, found.asked)
        if found.answered:
            answered_content = await load_content(db, log, found.answered)
    else:
        fields: list[JsonValue] = [str(name) for name in found.request]
        request = {"fields": fields}
    return AuditEntryView(
        log=found.log,
        seq=found.seq,
        at=found.at,
        actor=found.actor,
        on_behalf_of=found.on_behalf_of,
        via=found.via,
        credential=found.credential,
        origin=found.origin,
        action=found.action,
        target=found.target,
        outcome=found.outcome,
        error=found.error,
        request=request,
        by=found.by,
        left_out=found.left_out,
        correlation=found.correlation,
        asked=(found.asked or None) if see else None,
        answered=(found.answered or None) if see else None,
        asked_size=asked_size,
        answered_size=answered_size,
        asked_content=asked_content,
        answered_content=answered_content,
    )


_OWN_ACTIONS: Final = frozenset(
    {"mcp.connected", "audit.turned_on", "audit.turned_off", "audit.choices_changed"}
)


def _is_operations(value: object) -> TypeIs[dict[object, object]]:
    return isinstance(value, dict)


def _operation_for(service: object, name: str) -> Operation | None:
    from udl.audit.operations import STREAM_CLOSED, STREAM_OPENED
    from udl.core.operations import OperationRegistry
    from udl.hub.operations import hub_operations

    if name == STREAM_OPENED.name:
        return STREAM_OPENED
    if name == STREAM_CLOSED.name:
        return STREAM_CLOSED
    found = getattr(service, "operations", None)
    if isinstance(found, OperationRegistry):
        try:
            return found.get(name)
        except DoesNotExist:
            return None
    if _is_operations(found):
        op = found.get(name)
        if isinstance(op, Operation):
            return op
    if service is None:
        try:
            return hub_operations().get(name)
        except DoesNotExist:
            return None
    return None


def _request_for(op: Operation, entry: AuditEntry) -> BaseModel | None:
    try:
        return op.request.model_validate(entry.request)
    except Exception:  # noqa: BLE001 - the redacted request may not validate
        return None


async def may_see_entry_contents(
    service: PermissionService | None,
    entry: AuditEntry,
    *,
    workspace: str | None,
    hub: DBManager | None,
    db: DBManager | None,
    registry: object | None,
) -> bool:
    """Whether the current caller may see the entry's digests and contents: they need the
    permission the recorded call itself needed, on the resource it needed it for."""
    from udl.people.grants import allowed_anywhere, needs_permission_check, statements_for
    from udl.people.permissions import required_permission
    from udl.people.policy import ANYWHERE, WORKSPACE, evaluate
    from udl.people.principals import current_principal
    from udl.plugins.registry import PluginRegistry

    who = current_principal.get()
    if who is None or not needs_permission_check(who):
        return True
    statements = await statements_for(
        who,
        workspace,
        hub=hub,
        db=db,
        registry=registry if isinstance(registry, PluginRegistry) else None,
    )
    if entry.action in _OWN_ACTIONS:
        return True
    if entry.action.startswith("stream."):
        permission = entry.request.get("permission")
        if not isinstance(permission, str) or not permission:
            return True
        return evaluate(statements, permission, WORKSPACE).allowed
    op = _operation_for(service, entry.action)
    if op is None:
        return False
    permission = required_permission(op)
    request = _request_for(op, entry)
    if request is None:
        return allowed_anywhere(statements, permission)
    if op.hints.resource_async is not None and service is not None:
        try:
            resource = await op.hints.resource_async(service, request)
        except Exception:  # noqa: BLE001 - an unresolvable resource is the workspace
            resource = WORKSPACE
    elif op.hints.resource_async is not None:
        resource = WORKSPACE
    elif op.hints.resource is not None:
        resource = op.hints.resource(request)
    elif op.hub_rule == "hub":
        resource = "hub"
    else:
        resource = WORKSPACE
    from udl.people.grants import permitted

    if isinstance(resource, Touches):
        return permitted(statements, permission, resource)
    if isinstance(resource, str):
        if resource == ANYWHERE:
            return allowed_anywhere(statements, permission)
        return evaluate(statements, permission, resource).allowed
    values = tuple(resource)
    return bool(values) and permitted(statements, permission, Touches(on=values))
