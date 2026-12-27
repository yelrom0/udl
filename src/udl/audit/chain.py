"""The audit chain's genesis, checkpoints and their Ed25519 signatures."""

# System Imports
import base64
import hashlib
from datetime import datetime, timedelta
from typing import Self

# Package Imports
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

# Local Imports
from udl.audit.jcs import jcs
from udl.audit.models import AuditEntry
from udl.clock import Clock
from udl.db.manager import DBManager
from udl.db.models import utcnow
from udl.db.records import Record, RecordQuery, RecordScope, SyncRule
from udl.errors import Conflict, DatabaseError
from udl.plugins.databases.base import DatabasePlugin


def entry_hash(entry: AuditEntry) -> str:
    from udl.audit.log import entry_hash as compute

    return compute(entry)


CHECKPOINT_PREFIX = "udl-audit-checkpoint"


class AuditCheckpoint(Record):
    """A signed point in one log: its seq, the entry's hash and when it was taken."""

    kind = "audit_checkpoint"
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER
    append_only = True
    indexed = ("log", "seq")
    unique = (("log", "seq"),)

    log: str = Field(min_length=1)
    seq: int
    hash: str
    at: AwareDatetime
    signature: str

    @classmethod
    def example(cls) -> Self:
        from datetime import UTC

        return cls(
            log="hub",
            seq=1,
            hash="0" * 64,
            at=datetime(2026, 1, 1, tzinfo=UTC),
            signature="",
        )


class AuditGenesis(Record):
    """The start of one log: its name, when it began and the hub key it began under."""

    kind = "audit_genesis"
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER
    append_only = True
    indexed = ("log",)
    unique = (("log",),)

    log: str = Field(min_length=1)
    hub_key: str = ""
    started_at: AwareDatetime = Field(default_factory=utcnow)

    @classmethod
    def example(cls) -> Self:
        return cls(log="hub", hub_key="")

    def digest(self) -> str:
        """The hash of this genesis: its name, its start and the key it began under. The
        record's own `created_at` is stamped anew when a log is moved, so it is not hashed."""
        return genesis_hash(self.log, self.started_at, self.hub_key)


class AuditPublicKey(BaseModel):
    """One of the hub's audit signing keys, with when it was used."""

    model_config = ConfigDict(frozen=True)

    key: str
    since: AwareDatetime
    until: AwareDatetime | None = None


class AuditKeys(BaseModel):
    """A hub's audit signing keys: the public key it uses now and every earlier one."""

    model_config = ConfigDict(frozen=True)

    current: str
    keys: list[AuditPublicKey] = Field(default_factory=list[AuditPublicKey])


class AuditLogKeys(Record):
    """The public signing keys of one log, with their times, carried beside the log when it
    is exported or imported. Append-only like the log's entries and checkpoints."""

    kind = "audit_log_keys"
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER
    append_only = True
    indexed = ("log",)
    unique = (("log",),)

    log: str = Field(min_length=1)
    keys: list[AuditPublicKey] = Field(default_factory=list[AuditPublicKey])

    @classmethod
    def example(cls) -> Self:
        return cls(log="hub", keys=[])


def genesis_hash(log: str, started_at: datetime, hub_key: str) -> str:
    """The hash of a log's genesis: `{log, started_at, hub_key}` in canonical JSON."""
    data = {"log": log, "started_at": started_at.isoformat(), "hub_key": hub_key}
    return hashlib.sha256(jcs(data)).hexdigest()


def verify_entries(
    entries: list[AuditEntry], log: str | None = None, genesis: str | None = None
) -> None:
    """Refuse a log whose entries do not form one whole chain, naming the first bad entry."""
    previous = genesis if genesis is not None else ""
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


def checkpoint_message(log: str, seq: int, hash_: str) -> bytes:
    """The bytes a checkpoint's signature covers."""
    return f"{CHECKPOINT_PREFIX}\n{log}\n{seq}\n{hash_}".encode()


def sign_checkpoint(private_key: Ed25519PrivateKey, log: str, seq: int, hash_: str) -> str:
    """The base64 Ed25519 signature over a checkpoint's message."""
    signature = private_key.sign(checkpoint_message(log, seq, hash_))
    return base64.b64encode(signature).decode()


def verify_checkpoint(public_key: Ed25519PublicKey, checkpoint: AuditCheckpoint) -> bool:
    """Whether `checkpoint` carries a valid signature from `public_key`."""
    try:
        public_key.verify(
            base64.b64decode(checkpoint.signature),
            checkpoint_message(checkpoint.log, checkpoint.seq, checkpoint.hash),
        )
    except InvalidSignature, ValueError:
        return False
    return True


def verify_chain(
    entries: list[AuditEntry],
    checkpoints: list[AuditCheckpoint],
    public_key: Ed25519PublicKey | None = None,
    log: str | None = None,
    genesis: str | None = None,
) -> None:
    """Verify the entry chain and every checkpoint: its seq and hash exist in the log, and its
    signature holds when a public key is given."""
    verify_entries(entries, log, genesis)
    by_seq = {entry.seq: entry for entry in entries}
    for checkpoint in checkpoints:
        entry = by_seq.get(checkpoint.seq)
        if entry is None:
            raise DatabaseError(f"Audit checkpoint {checkpoint.seq} names a missing entry")
        if entry.hash != checkpoint.hash:
            raise DatabaseError(f"Audit checkpoint {checkpoint.seq} has a different hash")
        if public_key is not None and not verify_checkpoint(public_key, checkpoint):
            raise DatabaseError(f"Audit checkpoint {checkpoint.seq} has a bad signature")


async def write_checkpoint(
    db: DBManager,
    log: str,
    private_key: Ed25519PrivateKey,
    clock: Clock,
) -> AuditCheckpoint | None:
    """Sign and store a checkpoint at the log's head, unless one is already stored for it."""
    from udl.audit.log import AuditLog

    head = await AuditLog(db, log).head()
    if head is None:
        return None
    existing = await db.list_records(
        AuditCheckpoint,
        RecordQuery(where={"log": log, "seq": head.seq}, limit=1),
    )
    if existing:
        return existing[0]
    signature = sign_checkpoint(private_key, log, head.seq, head.hash)
    checkpoint = AuditCheckpoint(
        log=log,
        seq=head.seq,
        hash=head.hash,
        at=clock.now(),
        signature=signature,
    )
    try:
        return await db.upsert_record(checkpoint)
    except Conflict:
        found = await db.list_records(
            AuditCheckpoint,
            RecordQuery(where={"log": log, "seq": head.seq}, limit=1),
        )
        if found and found[0].hash == head.hash and found[0].signature == signature:
            return found[0]
        raise


async def checkpoint_due(
    db: DBManager, log: str, clock: Clock, *, interval: timedelta = timedelta(hours=1)
) -> bool:
    """Whether the log's head needs a checkpoint now: every 1,000 entries, or an hour since the
    last one."""
    from udl.audit.log import AuditLog

    head = await AuditLog(db, log).head()
    if head is None:
        return False
    found = await db.list_records(
        AuditCheckpoint,
        RecordQuery(where={"log": log}, order_by="seq", limit=1),
    )
    if not found:
        return head.seq >= 1
    last = found[0]
    if head.seq <= last.seq:
        return False
    if head.seq - last.seq >= 1_000:
        return True
    return (clock.now() - last.at) >= interval


class AuditVerification(BaseModel):
    """What `verify` found in one log."""

    model_config = ConfigDict(frozen=True)

    log: str
    entries: int
    checkpoints: int
    ok: bool = True
    signed_up_to: int = 0
    """The last entry a checkpoint signs, 0 when none does."""
    unsigned_from: int | None = None
    unsigned_to: int | None = None
    findings: list[str] = Field(default_factory=list[str])
    foreign_key: str | None = None
    """The genesis key when it is not one of this hub's keys."""


def _checkpoint_verifies(
    candidates: list[AuditPublicKey], checkpoint: AuditCheckpoint
) -> AuditPublicKey | None:
    """The candidate key that verifies `checkpoint`, or None; an unreadable key is not valid."""
    from udl.audit.keys import public_key_from_text

    for key in candidates:
        public = None
        try:
            public = public_key_from_text(key.key)
        except Exception:  # noqa: BLE001 - a key that cannot be read is not valid
            public = None
        if public is not None and verify_checkpoint(public, checkpoint):
            return key
    return None


def _key_is_valid_at(key: AuditPublicKey, at: datetime) -> bool:
    """Whether `key` was in use at `at`."""
    return key.since <= at and (key.until is None or at <= key.until)


async def verify_database(
    db: DBManager | DatabasePlugin,
    log: str,
    *,
    keys_db: DBManager | DatabasePlugin | None = None,
    own_keys: bool = False,
) -> AuditVerification:
    """Verify a log's chain and every checkpoint's signature in `db`, naming the first bad
    entry. Raises DatabaseError when the chain, contents or checkpoint hashes do not hold.

    By itself the check trusts this hub's own keys and the keys it has accepted for this log.
    `own_keys=True` is for checking an export file before it is imported: the file's own key
    list (and its genesis key) are trusted for that one check."""
    from udl.audit.keys import AuditAcceptedKey, AuditSigningKeys
    from udl.audit.log import AuditLog

    log_object = AuditLog(db, log)
    entries = await log_object.entries()
    genesis_found = await db.list_records(AuditGenesis, RecordQuery(where={"log": log}, limit=1))
    genesis = genesis_found[0].digest() if genesis_found else None
    verify_entries(entries, log, genesis)
    from udl.audit.contents import check_contents

    await check_contents(db, log, entries)
    checkpoints = sorted(
        await db.list_records(AuditCheckpoint, RecordQuery(where={"log": log})),
        key=lambda one: one.seq,
    )
    keys_found = await (keys_db or db).list_records(AuditSigningKeys, RecordQuery(limit=1))
    own_keys_list = keys_found[0].keys if keys_found else []
    accepted = await (keys_db or db).list_records(AuditAcceptedKey, RecordQuery(where={"log": log}))
    log_keys_found = await db.list_records(AuditLogKeys, RecordQuery(where={"log": log}, limit=1))
    log_keys = log_keys_found[0].keys if log_keys_found else []
    genesis_key = genesis_found[0].hub_key if genesis_found else ""
    genesis_started = genesis_found[0].started_at if genesis_found else None
    if own_keys:
        candidates = list(log_keys)
        if not candidates and genesis_key:
            since = checkpoints[0].at if checkpoints else genesis_started
            candidates.append(AuditPublicKey(key=genesis_key, since=since or utcnow()))
    else:
        candidates = list(own_keys_list)
        candidates.extend(
            AuditPublicKey(key=one.key, since=one.since, until=one.until) for one in accepted
        )
    own_texts = {one.key for one in own_keys_list}
    foreign: str | None = None
    if genesis_key and genesis_key not in own_texts:
        foreign = genesis_key
    findings: list[str] = []
    for checkpoint in checkpoints:
        if checkpoint.seq < 1 or checkpoint.seq > len(entries):
            raise DatabaseError(f"Audit checkpoint at entry {checkpoint.seq} is outside the log")
        if entries[checkpoint.seq - 1].hash != checkpoint.hash:
            raise DatabaseError(
                f"Audit checkpoint at entry {checkpoint.seq} does not match the log"
            )
        valid = [key for key in candidates if _key_is_valid_at(key, checkpoint.at)]
        fitted = _checkpoint_verifies(valid, checkpoint)
        if fitted is not None:
            if fitted.key not in own_texts:
                foreign = foreign or fitted.key
            continue
        findings.append(
            f"the checkpoint at entry {checkpoint.seq} is signed with a key this hub does not know"
        )
        if foreign is None:
            foreign = genesis_key or (log_keys[0].key if log_keys else None)
    last = checkpoints[-1].seq if checkpoints else 0
    gaps: list[tuple[int, int]] = []
    previous = 0
    for checkpoint in checkpoints:
        if checkpoint.seq - previous - 1 > 2000:
            gaps.append((previous + 1, checkpoint.seq - 1))
        previous = checkpoint.seq
    if len(entries) - last > 2000:
        gaps.append((last + 1, len(entries)))
    for start, end in gaps:
        findings.append(f"no signature for entries {start} to {end}, though one was due")
    unsigned_from = last + 1 if len(entries) > last else None
    unsigned_to = len(entries) if len(entries) > last else None
    return AuditVerification(
        log=log,
        entries=len(entries),
        checkpoints=len(checkpoints),
        ok=not findings,
        signed_up_to=last,
        unsigned_from=unsigned_from,
        unsigned_to=unsigned_to,
        findings=findings,
        foreign_key=foreign,
    )
