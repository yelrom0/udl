"""The audit log: one append-only hash chain per log name."""

# System Imports
import hashlib
import json
from typing import TYPE_CHECKING

# Local Imports
from udl.audit.models import AuditEntry
from udl.db.records import RecordQuery
from udl.errors import Conflict, DuplicateKey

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
        entries = await self.entries()
        return entries[-1] if entries else None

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
                if await self.db.get_record(AuditEntry, candidate.id) is not None:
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
