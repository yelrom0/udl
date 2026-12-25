"""The audit log: one append-only hash chain per log name."""

# System Imports
import asyncio
import hashlib
from weakref import WeakKeyDictionary

# Local Imports
from udl.audit.chain import (
    AuditCheckpoint,
    AuditGenesis,
    AuditLogKeys,
    verify_chain,
    verify_entries,
)
from udl.audit.jcs import jcs
from udl.audit.models import AuditContent, AuditEntry
from udl.db.manager import DBManager
from udl.db.records import Record, RecordQuery
from udl.errors import Conflict, DuplicateKey
from udl.plugins.databases.base import DatabasePlugin

type Store = DBManager | DatabasePlugin

_MAX_APPEND_ATTEMPTS = 64

# (One lock for each database object and log name: every request makes an AuditLog of its own.
# Writers in one process take turns here; the retry loop below stays for another process writing
# to the same log.)
_TURNS: WeakKeyDictionary[Store, dict[str, asyncio.Lock]] = WeakKeyDictionary()


def _turn(db: Store, log: str) -> asyncio.Lock:
    by_log = _TURNS.setdefault(db, {})
    lock = by_log.get(log)
    if lock is None:
        lock = asyncio.Lock()
        by_log[log] = lock
    return lock


def canonical(entry: AuditEntry) -> bytes:
    """The bytes an entry's hash covers: every field of its own except the hash itself."""
    fields = set(AuditEntry.own_fields()) - {"hash"}
    data = entry.model_dump(mode="json", include=fields)
    return jcs(data)


def entry_hash(entry: AuditEntry) -> str:
    """The SHA-256 digest of an entry's fields, with its `asked` and `answered` digests."""
    return hashlib.sha256(canonical(entry)).hexdigest()


_TIMES = {"created_at", "updated_at"}


def _same_record(one: Record, two: Record) -> bool:
    """Whether two records hold the same fields, ignoring when they were stored."""
    return one.model_dump(exclude=_TIMES) == two.model_dump(exclude=_TIMES)


async def move_log(source: Store, target: Store, log: str) -> int:
    """Move one log whole and verified from `source` to `target`: its entries, its genesis, its
    checkpoints and its contents; returns how many entries."""
    from udl.audit.contents import check_contents

    source_log = AuditLog(source, log)
    entries = await source_log.entries()
    if not entries:
        return 0
    source_genesis = await source_log.genesis()
    genesis = source_genesis.digest()
    verify_entries(entries, log, genesis)
    await check_contents(source, log, entries)
    checkpoints = await source.list_records(AuditCheckpoint, RecordQuery(where={"log": log}))
    verify_chain(entries, checkpoints, log=log, genesis=genesis)
    contents = await source.list_records(AuditContent, RecordQuery(where={"log": log}))
    existing = sorted(
        await target.list_records(AuditEntry, RecordQuery(where={"log": log})),
        key=lambda entry: entry.seq,
    )
    target_genesis = await target.list_records(
        AuditGenesis, RecordQuery(where={"log": log}, limit=1)
    )
    if target_genesis and not _same_record(target_genesis[0], source_genesis):
        raise Conflict(
            f"Audit log {log!r} already exists in the target database with another start",
            hint="Keep one copy of the log.",
        )
    if existing:
        if len(existing) > len(entries) or any(
            not _same_record(one, two) for one, two in zip(existing, entries, strict=False)
        ):
            raise Conflict(
                f"Audit log {log!r} already exists in the target database with other entries",
                hint="Keep one copy of the log.",
            )
        rest = entries[len(existing) :]
        if rest:
            await target.upsert_records(rest)
    else:
        await target.upsert_records(entries)
    if not target_genesis:
        await target.upsert_record(source_genesis)
    target_contents = {
        one.digest: one
        for one in await target.list_records(AuditContent, RecordQuery(where={"log": log}))
    }
    for content in contents:
        found = target_contents.get(content.digest)
        if found is not None:
            if found.body != content.body:
                raise Conflict(
                    f"Audit content {content.digest} of log {log!r} exists in the target with "
                    "other bytes",
                    hint="Keep one copy of the log.",
                )
            continue
        await target.upsert_record(content)
    target_checkpoints = {
        one.seq: one
        for one in await target.list_records(AuditCheckpoint, RecordQuery(where={"log": log}))
    }
    for checkpoint in checkpoints:
        found = target_checkpoints.get(checkpoint.seq)
        if found is not None:
            if found.hash != checkpoint.hash or found.signature != checkpoint.signature:
                raise Conflict(
                    f"Audit checkpoint {checkpoint.seq} of log {log!r} exists in the target "
                    "with another signature",
                    hint="Keep one copy of the log.",
                )
            continue
        await target.upsert_record(checkpoint)
    source_keys = await source.list_records(AuditLogKeys, RecordQuery(where={"log": log}, limit=1))
    if source_keys:
        target_keys = await target.list_records(
            AuditLogKeys, RecordQuery(where={"log": log}, limit=1)
        )
        if target_keys:
            if not _same_record(target_keys[0], source_keys[0]):
                raise Conflict(
                    f"Audit log {log!r} has another published key list in the target database",
                    hint="Keep one copy of the log.",
                )
        else:
            await target.upsert_record(source_keys[0])
    return len(entries)


class AuditLog:
    """The entries of one log name, appended in order and chained by hash."""

    def __init__(self, db: Store, log: str, *, hub_key: str = "") -> None:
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

        hub_key = self.hub_key
        if not hub_key:
            from udl.audit.keys import AuditSigningKeys

            keys = await self.db.list_records(AuditSigningKeys, RecordQuery(limit=1))
            if keys:
                hub_key = keys[0].current
        made = AuditGenesis(log=self.log, hub_key=hub_key)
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
        async with _turn(self.db, self.log):
            return await self._append_now(entry)

    async def _append_now(self, entry: AuditEntry) -> AuditEntry:
        """Append with this process's turn for the log held: the retry loop is for another
        process writing to it at the same time."""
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
