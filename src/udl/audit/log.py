"""The audit log: one append-only hash chain per log name."""

# System Imports
import hashlib
import json
from typing import TYPE_CHECKING

# Local Imports
from udl.audit.chain import AuditGenesis, verify_entries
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


async def move_log(source: DBManager, target: DBManager, log: str) -> int:
    """Move one log whole and verified from `source` to `target`; returns how many entries."""
    source_log = AuditLog(source, log)
    entries = await source_log.entries()
    if not entries:
        return 0
    genesis = (await source_log.genesis()).digest()
    verify_entries(entries, log, genesis)
    existing = sorted(
        await target.list_records(AuditEntry, RecordQuery(where={"log": log})),
        key=lambda entry: entry.seq,
    )
    source_genesis = await source_log.genesis()
    target_genesis = await target.list_records(
        AuditGenesis, RecordQuery(where={"log": log}, limit=1)
    )
    if target_genesis and target_genesis[0].digest() != source_genesis.digest():
        raise Conflict(
            f"Audit log {log!r} already exists in the target database with another start",
            hint="Keep one copy of the log.",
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
        if not target_genesis:
            await target.upsert_record(source_genesis)
        return len(entries)
    await target.upsert_records(entries)
    if not target_genesis:
        await target.upsert_record(source_genesis)
    return len(entries)


class AuditLog:
    """The entries of one log name, appended in order and chained by hash."""

    def __init__(self, db: DBManager, log: str, *, hub_key: str = "") -> None:
        if not log:
            raise ValueError("An audit log needs a name")
        self.db = db
        self.log = log
        self.hub_key = hub_key

    async def genesis(self) -> AuditGenesis:
        """This log's genesis, made on first use."""
        found = await self.db.list_records(AuditGenesis, RecordQuery(where={"log": self.log}))
        if found:
            return found[0]

        made = AuditGenesis(log=self.log, hub_key=self.hub_key)
        try:
            return await self.db.upsert_record(made)
        except Conflict, DuplicateKey:
            found = await self.db.list_records(AuditGenesis, RecordQuery(where={"log": self.log}))
            return found[0]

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
            genesis = await self.genesis() if head is None else None
            prev_hash = head.hash if head is not None else (genesis.digest() if genesis else "")
            candidate = entry.model_copy(
                update={
                    "log": self.log,
                    "seq": (head.seq if head is not None else 0) + 1,
                    "prev_hash": prev_hash,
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
