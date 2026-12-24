"""The audit log: one append-only hash chain per log name."""

# System Imports
import hashlib
import json
from typing import TYPE_CHECKING

# Local Imports
from udl.audit.models import AuditEntry
from udl.db.records import RecordQuery
from udl.errors import Conflict, DatabaseError, DuplicateKey

if TYPE_CHECKING:
    from udl.db.manager import DBManager

_MAX_APPEND_ATTEMPTS = 64


def canonical(entry: AuditEntry) -> bytes:
    """The bytes an entry's hash covers: every field of its own except the hash itself."""
    fields = set(AuditEntry.own_fields()) - {"hash"}
    data = entry.model_dump(mode="json", include=fields)
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def entry_hash(entry: AuditEntry) -> str:
    """The SHA-256 digest of an entry's fields, with its `asked` and `answered` digests."""
    return hashlib.sha256(canonical(entry)).hexdigest()


def verify_entries(entries: list[AuditEntry], log: str | None = None) -> None:
    """Refuse a log whose entries do not form one whole chain, naming the first bad entry."""
    previous = ""
    for number, entry in enumerate(entries, start=1):
        if log is not None and entry.log != log:
            raise DatabaseError(f"Audit entry {number} belongs to log {entry.log!r}, not {log!r}")
        if entry.seq != number:
            raise DatabaseError(f"Audit entry {number} has sequence number {entry.seq}")
        if entry.prev_hash != previous:
            raise DatabaseError(f"Audit entry {number} does not follow the previous entry")
        if entry.hash != entry_hash(entry):
            raise DatabaseError(f"Audit entry {number} has been changed")
        previous = entry.hash


async def move_log(source: DBManager, target: DBManager, log: str) -> int:
    """Move one log whole and verified from `source` to `target`; returns how many entries."""
    entries = await AuditLog(source, log).entries()
    if not entries:
        return 0
    verify_entries(entries, log)
    existing = sorted(
        await target.list_records(AuditEntry, RecordQuery(where={"log": log})),
        key=lambda entry: entry.seq,
    )
    if existing:
        if existing != entries[: len(existing)]:
            raise Conflict(
                f"Audit log {log!r} already exists in the target database with other entries",
                hint="Keep one copy of the log.",
            )
        rest = entries[len(existing) :]
        if rest:
            await target.upsert_records(rest)
        return len(entries)
    await target.upsert_records(entries)
    return len(entries)


class AuditLog:
    """The entries of one log name, appended in order and chained by hash."""

    def __init__(self, db: DBManager, log: str) -> None:
        if not log:
            raise ValueError("An audit log needs a name")
        self.db = db
        self.log = log

    async def entries(self) -> list[AuditEntry]:
        """Every entry of this log, oldest first."""
        found = await self.db.list_records(AuditEntry, RecordQuery(where={"log": self.log}))
        return sorted(found, key=lambda entry: entry.seq)

    async def head(self) -> AuditEntry | None:
        """The newest entry of this log, or None before the first."""
        found = await self.db.list_records(
            AuditEntry, RecordQuery(where={"log": self.log}, order_by="seq", limit=1)
        )
        return found[0] if found else None

    async def append(self, entry: AuditEntry) -> AuditEntry:
        """Store `entry` at the head of this log, with its sequence number, previous hash and
        hash filled. A concurrent append is retried until it takes the next place."""
        if entry.log and entry.log != self.log:
            raise ValueError(f"The entry belongs to log {entry.log!r}, not {self.log!r}")
        for _ in range(_MAX_APPEND_ATTEMPTS):
            head = await self.head()
            candidate = entry.model_copy(
                update={
                    "log": self.log,
                    "seq": (head.seq if head is not None else 0) + 1,
                    "prev_hash": head.hash if head is not None else "",
                }
            )
            candidate = candidate.model_copy(update={"hash": entry_hash(candidate)})
            try:
                stored = await self.db.upsert_record(candidate)
            except Conflict, DuplicateKey:
                existing = await self.db.get_record(AuditEntry, candidate.id)
                if existing is not None:
                    ignored = {"seq", "prev_hash", "hash", "created_at", "updated_at"}
                    if existing.model_dump(exclude=ignored) == candidate.model_dump(
                        exclude=ignored
                    ):
                        return existing
                    raise Conflict(
                        f"Audit entry {candidate.id} is already stored; audit entries are "
                        "append-only",
                        hint="Write a new entry instead of storing an existing one again.",
                    ) from None
                continue
            return stored
        raise Conflict(
            f"Could not append to audit log {self.log!r} after {_MAX_APPEND_ATTEMPTS} attempts",
            hint="Try again.",
        )
