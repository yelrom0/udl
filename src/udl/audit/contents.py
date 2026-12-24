"""Audit contents: what an AI asked and what it was answered, kept whole and compressed."""

# System Imports
import base64
import contextlib
import hashlib
import json
import zlib

# Package Imports
from pydantic import BaseModel, ConfigDict, JsonValue, NonNegativeInt

# Local Imports
from udl.audit.jcs import jcs
from udl.audit.models import AuditContent, AuditEntry, AuditEntryView, Hash
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import Conflict, DatabaseError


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


async def store_content(db: DBManager, log: str, content: JsonValue) -> ContentStored:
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


async def load_content(db: DBManager, log: str, digest: str) -> JsonValue | None:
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


async def check_contents(db: DBManager, log: str, entries: list[AuditEntry]) -> None:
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


async def entry_view(db: DBManager, log: str, seq: int) -> AuditEntryView | None:
    """One entry of `log` with what was asked and answered, or None when there is no such
    entry."""
    from udl.audit.log import AuditLog

    entries = await AuditLog(db, log).entries()
    found = next((one for one in entries if one.seq == seq), None)
    if found is None:
        return None
    asked_content = await load_content(db, log, found.asked) if found.asked else None
    answered_content = await load_content(db, log, found.answered) if found.answered else None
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
        request=found.request,
        by=found.by,
        correlation=found.correlation,
        asked=found.asked or None,
        answered=found.answered or None,
        asked_content=asked_content,
        answered_content=answered_content,
    )
