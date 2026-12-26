"""The audit chain: verify names the first bad entry for every kind of tampering."""

from pathlib import Path

import pytest

from udl.audit.chain import verify_entries
from udl.audit.models import AuditEntry, AuditOutcome, AuditVia, DecidedBy
from udl.errors import DatabaseError


def _entry(seq: int, prev: str = "", outcome: AuditOutcome = AuditOutcome.OK) -> AuditEntry:
    from udl.audit.log import entry_hash

    entry = AuditEntry(
        log="hub",
        seq=seq,
        actor="user:alice",
        via=AuditVia.API,
        action=f"act-{seq}",
        outcome=outcome,
        by=DecidedBy.HUMAN,
        prev_hash=prev,
    )
    return entry.model_copy(update={"hash": entry_hash(entry)})


def _chain() -> list[AuditEntry]:
    first = _entry(1)
    second = _entry(2, first.hash)
    third = _entry(3, second.hash)
    return [first, second, third]


def test_verify_accepts_an_intact_chain() -> None:
    verify_entries(_chain(), "hub")


def test_a_changed_entry_is_named() -> None:
    entries = _chain()
    entries[1] = entries[1].model_copy(update={"action": "changed"})
    with pytest.raises(DatabaseError, match="entry 2"):
        verify_entries(entries, "hub")


def test_a_removed_entry_is_named() -> None:
    entries = _chain()
    del entries[1]
    with pytest.raises(DatabaseError, match="entry 2"):
        verify_entries(entries, "hub")


def test_an_inserted_entry_is_named() -> None:
    entries = _chain()
    entries.insert(1, _entry(2, entries[0].hash))
    with pytest.raises(DatabaseError, match="entry 3"):
        verify_entries(entries, "hub")


def test_two_swapped_entries_name_the_first_bad_one() -> None:
    entries = _chain()
    entries[1], entries[2] = entries[2], entries[1]
    with pytest.raises(DatabaseError, match="entry 2"):
        verify_entries(entries, "hub")


def test_a_chain_with_old_refused_entries_and_new_not_found_ones_verifies() -> None:
    first = _entry(1, outcome=AuditOutcome.REFUSED)
    second = _entry(2, first.hash, outcome=AuditOutcome.REFUSED)
    third = _entry(3, second.hash, outcome=AuditOutcome.NOT_FOUND)
    fourth = _entry(4, third.hash, outcome=AuditOutcome.NOT_FOUND)
    verify_entries([first, second, third, fourth], "hub")


def test_genesis_hash_is_canonical_json_over_log_created_and_key() -> None:
    from datetime import UTC, datetime

    from udl.audit.chain import genesis_hash

    at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    one = genesis_hash("hub", at, "key-1")
    two = genesis_hash("hub", at, "key-1")
    other = genesis_hash("hub", at, "key-2")
    assert one == two
    assert one != other
    assert len(one) == 64


def test_a_checkpoint_signature_holds_only_for_its_message() -> None:
    from datetime import UTC, datetime

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from udl.audit.chain import AuditCheckpoint, sign_checkpoint, verify_checkpoint

    private = Ed25519PrivateKey.generate()
    public = private.public_key()
    checkpoint = AuditCheckpoint(
        log="hub",
        seq=5,
        hash="a" * 64,
        at=datetime(2026, 1, 2, tzinfo=UTC),
        signature=sign_checkpoint(private, "hub", 5, "a" * 64),
    )
    assert verify_checkpoint(public, checkpoint)
    other = checkpoint.model_copy(update={"seq": 6})
    assert not verify_checkpoint(public, other)
    changed = checkpoint.model_copy(update={"hash": "b" * 64})
    assert not verify_checkpoint(public, changed)


def test_verify_chain_checks_the_chain_and_every_checkpoint() -> None:
    from datetime import UTC, datetime

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from udl.audit.chain import AuditCheckpoint, sign_checkpoint, verify_chain

    private = Ed25519PrivateKey.generate()
    public = private.public_key()
    entries = _chain()
    checkpoint = AuditCheckpoint(
        log="hub",
        seq=2,
        hash=entries[1].hash,
        at=datetime(2026, 1, 2, tzinfo=UTC),
        signature=sign_checkpoint(private, "hub", 2, entries[1].hash),
    )
    verify_chain(entries, [checkpoint], public, "hub")
    with pytest.raises(DatabaseError, match="checkpoint 2"):
        verify_chain(entries, [checkpoint.model_copy(update={"hash": "c" * 64})], public, "hub")
    with pytest.raises(DatabaseError, match="checkpoint 9"):
        verify_chain(entries, [checkpoint.model_copy(update={"seq": 9})], None, "hub")


async def test_write_checkpoint_signs_the_head_once() -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from support.clock import FakeClock
    from support.engine import registry, settings
    from udl.audit.chain import verify_checkpoint, write_checkpoint
    from udl.audit.log import AuditLog
    from udl.config import DBConnectionConfig
    from udl.db.manager import DBManager

    connection = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
    from pathlib import Path

    db = DBManager(settings(Path(), connections=[connection]).db, registry(), clock=FakeClock())
    private = Ed25519PrivateKey.generate()
    async with db:
        log = AuditLog(db, "hub")
        assert await write_checkpoint(db, "hub", private, FakeClock()) is None
        for _ in range(3):
            await log.append(_entry(0))
        first = await write_checkpoint(db, "hub", private, FakeClock())
        assert first is not None
        assert first.seq == 3
        assert verify_checkpoint(private.public_key(), first)
        again = await write_checkpoint(db, "hub", private, FakeClock())
        assert again is not None
        assert again.id == first.id


async def test_write_checkpoint_accepts_the_same_head_already_signed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from support.clock import FakeClock
    from support.engine import registry, settings
    from udl.audit.chain import AuditCheckpoint, write_checkpoint
    from udl.audit.log import AuditLog
    from udl.config import DBConnectionConfig
    from udl.db.manager import DBManager
    from udl.db.records import Record, RecordQuery

    connection = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
    from pathlib import Path

    clock = FakeClock()
    db = DBManager(settings(Path(), connections=[connection]).db, registry(), clock=clock)
    private = Ed25519PrivateKey.generate()
    async with db:
        log = AuditLog(db, "hub")
        await log.append(_entry(1))
        first = await write_checkpoint(db, "hub", private, clock)
        assert first is not None
        real_list = db.list_records
        skipped = False

        async def racing_list[R: Record](kind: type[R], query: RecordQuery) -> list[R]:
            nonlocal skipped
            if kind is AuditCheckpoint and not skipped:
                skipped = True
                return []
            return await real_list(kind, query)

        monkeypatch.setattr(db, "list_records", racing_list)
        again = await write_checkpoint(db, "hub", private, clock)
        assert again is not None
        assert again.id == first.id
        assert await db.list_records(AuditCheckpoint, RecordQuery()) == [first]


async def test_write_checkpoint_refuses_a_different_checkpoint_for_the_same_seq(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from support.clock import FakeClock
    from support.engine import registry, settings
    from udl.audit.chain import AuditCheckpoint, write_checkpoint
    from udl.audit.log import AuditLog
    from udl.config import DBConnectionConfig
    from udl.db.manager import DBManager
    from udl.db.records import Record, RecordQuery
    from udl.errors import Conflict

    connection = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
    from pathlib import Path

    clock = FakeClock()
    db = DBManager(settings(Path(), connections=[connection]).db, registry(), clock=clock)
    private = Ed25519PrivateKey.generate()
    async with db:
        log = AuditLog(db, "hub")
        await log.append(_entry(1))
        await db.upsert_record(
            AuditCheckpoint(
                log="hub",
                seq=1,
                hash="f" * 64,
                at=datetime(2026, 1, 2, tzinfo=UTC),
                signature="other",
            )
        )
        real_list = db.list_records
        skipped = False

        async def racing_list[R: Record](kind: type[R], query: RecordQuery) -> list[R]:
            nonlocal skipped
            if kind is AuditCheckpoint and not skipped:
                skipped = True
                return []
            return await real_list(kind, query)

        monkeypatch.setattr(db, "list_records", racing_list)
        with pytest.raises(Conflict):
            await write_checkpoint(db, "hub", private, clock)


async def test_write_checkpoint_refuses_the_same_head_signed_differently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from support.clock import FakeClock
    from support.engine import registry, settings
    from udl.audit.chain import AuditCheckpoint, write_checkpoint
    from udl.audit.log import AuditLog
    from udl.config import DBConnectionConfig
    from udl.db.manager import DBManager
    from udl.db.records import Record, RecordQuery
    from udl.errors import Conflict

    connection = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
    from pathlib import Path

    clock = FakeClock()
    db = DBManager(settings(Path(), connections=[connection]).db, registry(), clock=clock)
    private = Ed25519PrivateKey.generate()
    async with db:
        log = AuditLog(db, "hub")
        await log.append(_entry(1))
        head = await log.head()
        assert head is not None
        await db.upsert_record(
            AuditCheckpoint(
                log="hub",
                seq=head.seq,
                hash=head.hash,
                at=datetime(2026, 1, 2, tzinfo=UTC),
                signature="another-key",
            )
        )
        real_list = db.list_records
        skipped = False

        async def racing_list[R: Record](kind: type[R], query: RecordQuery) -> list[R]:
            nonlocal skipped
            if kind is AuditCheckpoint and not skipped:
                skipped = True
                return []
            return await real_list(kind, query)

        monkeypatch.setattr(db, "list_records", racing_list)
        with pytest.raises(Conflict):
            await write_checkpoint(db, "hub", private, clock)


def test_the_hash_covers_by_proof_and_keep_until() -> None:
    from datetime import UTC, datetime

    from udl.audit.log import entry_hash
    from udl.audit.models import DecidedBy

    base = _entry(1)
    base = base.model_copy(update={"hash": entry_hash(base)})
    for change in (
        {"by": DecidedBy.AI},
        {"proof": {"signature": "abc"}},
        {"keep_until": datetime(2030, 1, 1, tzinfo=UTC)},
        {"by": DecidedBy.RULE},
    ):
        changed = base.model_copy(update=change)
        assert entry_hash(changed) != base.hash, change


async def test_an_entry_changed_by_hand_in_sqlite_is_found_at_its_seq(tmp_path: Path) -> None:
    import json

    import sqlalchemy as sa

    from support.clock import FakeClock
    from support.engine import registry, settings
    from udl.audit.log import AuditLog
    from udl.config import DBConnectionConfig
    from udl.db.manager import DBManager
    from udl.plugins.databases.sqlalchemy import SQLAlchemyDatabase
    from udl.plugins.databases.sqlite import SQLitePlugin

    url = f"sqlite:///{tmp_path}/audit.db"
    connection = DBConnectionConfig(name="local", plugin="sqlite", url=url, primary=True)
    db = DBManager(
        settings(tmp_path, connections=[connection]).db,
        registry(databases=(SQLitePlugin,)),
        clock=FakeClock(),
    )
    async with db:
        log = AuditLog(db, "hub")
        for _ in range(3):
            await log.append(_entry(0))
        genesis = (await log.genesis()).digest()
        database = db.database(db.primary)
        assert isinstance(database, SQLAlchemyDatabase)
        async with database.engine.begin() as conn:
            triggers = (
                (
                    await conn.execute(
                        sa.text("SELECT name FROM sqlite_master WHERE type = 'trigger'")
                    )
                )
                .scalars()
                .all()
            )
            for name in triggers:
                await conn.execute(sa.text(f'DROP TRIGGER "{name}"'))
            row = (
                await conn.execute(sa.text("SELECT data FROM record_audit_entry WHERE seq = 2"))
            ).one()
            data = json.loads(row[0])
            data["actor"] = "user:mallory"
            await conn.execute(
                sa.text("UPDATE record_audit_entry SET data = :data WHERE seq = 2"),
                {"data": json.dumps(data)},
            )
        entries = await log.entries()
    with pytest.raises(DatabaseError, match="entry 2"):
        verify_entries(entries, "hub", genesis)


async def test_verify_database_checks_the_chain_and_checkpoints(tmp_path: Path) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from support.clock import FakeClock
    from support.engine import registry, settings
    from udl.audit.chain import AuditCheckpoint, sign_checkpoint, verify_database, write_checkpoint
    from udl.audit.keys import ensure_keys, load_signing_key
    from udl.audit.log import AuditLog
    from udl.config import DBConnectionConfig, SecretsSettings
    from udl.db.manager import DBManager
    from udl.plugins.secrets.memory import MemorySecretStore

    connection = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
    db = DBManager(settings(tmp_path, connections=[connection]).db, registry(), clock=FakeClock())
    store = MemorySecretStore(SecretsSettings())
    async with db:
        key = await load_signing_key(store)
        await ensure_keys(db, store, FakeClock())
        log = AuditLog(db, "hub")
        for _ in range(3):
            await log.append(_entry(0))
        checkpoint = await write_checkpoint(db, "hub", key, FakeClock())
        assert checkpoint is not None
        report = await verify_database(db, "hub")
        assert report.entries == 3
        assert report.checkpoints == 1
        assert report.ok

        other = Ed25519PrivateKey.generate()
        bogus_hash = "0" * 64
        await db.upsert_record(
            AuditCheckpoint(
                log="hub",
                seq=2,
                hash=bogus_hash,
                at=checkpoint.at,
                signature=sign_checkpoint(other, "hub", 2, bogus_hash),
            )
        )
        with pytest.raises(DatabaseError, match="entry 2"):
            await verify_database(db, "hub")


async def test_verify_names_the_signed_part_and_unsigned_tail_and_gaps(tmp_path: Path) -> None:
    from support.clock import FakeClock
    from support.engine import registry, settings
    from udl.audit.chain import verify_database, write_checkpoint
    from udl.audit.keys import ensure_keys, load_signing_key
    from udl.audit.log import AuditLog
    from udl.config import DBConnectionConfig, SecretsSettings
    from udl.db.manager import DBManager
    from udl.plugins.secrets.memory import MemorySecretStore

    connection = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
    db = DBManager(settings(tmp_path, connections=[connection]).db, registry(), clock=FakeClock())
    store = MemorySecretStore(SecretsSettings())
    async with db:
        key = await load_signing_key(store)
        await ensure_keys(db, store, FakeClock())
        short = AuditLog(db, "short")
        for _ in range(3):
            await short.append(_entry(0).model_copy(update={"log": "short"}))
        report = await verify_database(db, "short")
        assert report.ok
        assert report.signed_up_to == 0
        assert report.unsigned_from == 1
        assert report.unsigned_to == 3

        long = AuditLog(db, "long")
        for _ in range(2001):
            await long.append(_entry(0).model_copy(update={"log": "long"}))
        report = await verify_database(db, "long")
        assert not report.ok
        assert report.findings == ["no signature for entries 1 to 2001, though one was due"]

        gap = AuditLog(db, "gap")
        await gap.append(_entry(0).model_copy(update={"log": "gap"}))
        await write_checkpoint(db, "gap", key, FakeClock())
        for _ in range(2002):
            await gap.append(_entry(0).model_copy(update={"log": "gap"}))
        await write_checkpoint(db, "gap", key, FakeClock())
        report = await verify_database(db, "gap")
        assert not report.ok
        assert report.findings == ["no signature for entries 2 to 2002, though one was due"]
        assert report.signed_up_to == 2003


async def test_verify_checks_a_foreign_genesis_key_and_says_so(tmp_path: Path) -> None:
    from support.clock import FakeClock
    from support.engine import registry, settings
    from udl.audit.chain import verify_database, write_checkpoint
    from udl.audit.keys import ensure_keys, load_signing_key
    from udl.audit.log import AuditLog, move_log
    from udl.config import DBConnectionConfig, SecretsSettings
    from udl.db.manager import DBManager
    from udl.plugins.secrets.memory import MemorySecretStore

    connection = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
    clock = FakeClock()
    source = DBManager(
        settings(tmp_path / "one", connections=[connection]).db, registry(), clock=clock
    )
    target = DBManager(
        settings(tmp_path / "two", connections=[connection]).db, registry(), clock=clock
    )
    store = MemorySecretStore(SecretsSettings())
    async with source, target:
        key = await load_signing_key(store)
        await ensure_keys(source, store, clock)
        log = AuditLog(source, "hub")
        for _ in range(3):
            await log.append(_entry(0))
        await write_checkpoint(source, "hub", key, clock)
        await move_log(source, target, "hub")
        report = await verify_database(target, "hub")
        assert not report.ok
        assert report.findings == [
            "the checkpoint at entry 3 is signed with a key this hub does not know"
        ]
        assert report.foreign_key is not None
        # Only an import may trust the keys that came with the log file.
        trusted = await verify_database(target, "hub", own_keys=True)
        assert trusted.ok
        assert trusted.foreign_key is not None


async def test_verify_uses_the_logs_own_keys_when_the_genesis_names_none(tmp_path: Path) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from support.clock import FakeClock
    from support.engine import registry, settings
    from udl.audit.chain import (
        AuditLogKeys,
        AuditPublicKey,
        verify_database,
        write_checkpoint,
    )
    from udl.audit.keys import public_key_text
    from udl.audit.log import AuditLog
    from udl.config import DBConnectionConfig
    from udl.db.manager import DBManager

    connection = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
    clock = FakeClock()
    db = DBManager(settings(tmp_path / "one", connections=[connection]).db, registry(), clock=clock)
    key = Ed25519PrivateKey.generate()
    async with db:
        await AuditLog(db, "hub").append(_entry(0))
        await write_checkpoint(db, "hub", key, clock)
        await db.upsert_record(
            AuditLogKeys(
                log="hub",
                keys=[AuditPublicKey(key=public_key_text(key.public_key()), since=clock.now())],
            )
        )
        report = await verify_database(db, "hub")
        assert not report.ok
        assert report.findings == [
            "the checkpoint at entry 1 is signed with a key this hub does not know"
        ]
        trusted = await verify_database(db, "hub", own_keys=True)
        assert trusted.ok
        assert trusted.foreign_key is not None


async def test_verify_refuses_a_log_signed_with_a_key_written_into_it(
    tmp_path: Path,
) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from support.clock import FakeClock
    from support.engine import registry, settings
    from udl.audit.chain import (
        AuditLogKeys,
        AuditPublicKey,
        verify_database,
        write_checkpoint,
    )
    from udl.audit.keys import ensure_keys, load_signing_key, public_key_text
    from udl.audit.log import AuditLog
    from udl.config import DBConnectionConfig, SecretsSettings
    from udl.db.manager import DBManager
    from udl.plugins.secrets.memory import MemorySecretStore

    connection = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
    clock = FakeClock()
    db = DBManager(settings(tmp_path, connections=[connection]).db, registry(), clock=clock)
    store = MemorySecretStore(SecretsSettings())
    other = Ed25519PrivateKey.generate()
    async with db:
        await load_signing_key(store)
        await ensure_keys(db, store, clock)
        await AuditLog(db, "hub", hub_key=public_key_text(other.public_key())).append(_entry(0))
        await write_checkpoint(db, "hub", other, clock)
        report = await verify_database(db, "hub")
        assert not report.ok
        assert "signed with a key this hub does not know" in report.findings[0]
        await db.upsert_record(
            AuditLogKeys(
                log="hub",
                keys=[AuditPublicKey(key=public_key_text(other.public_key()), since=clock.now())],
            )
        )
        report = await verify_database(db, "hub")
        assert not report.ok
        assert report.foreign_key is not None
        assert (await verify_database(db, "hub", own_keys=True)).ok


async def test_foreign_key_names_the_accepted_key_when_our_own_key_was_valid_too(
    tmp_path: Path,
) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from support.clock import FakeClock
    from support.engine import registry, settings
    from udl.audit.chain import verify_database, write_checkpoint
    from udl.audit.keys import (
        AuditAcceptedKey,
        AuditSigningKeys,
        ensure_keys,
        load_signing_key,
        public_key_text,
    )
    from udl.audit.log import AuditLog
    from udl.config import DBConnectionConfig, SecretsSettings
    from udl.db.manager import DBManager
    from udl.db.records import RecordQuery
    from udl.plugins.secrets.memory import MemorySecretStore

    connection = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
    clock = FakeClock()
    db = DBManager(
        settings(tmp_path / "keys", connections=[connection]).db, registry(), clock=clock
    )
    log_db = DBManager(
        settings(tmp_path / "log", connections=[connection]).db, registry(), clock=clock
    )
    store = MemorySecretStore(SecretsSettings())
    other = Ed25519PrivateKey.generate()
    other_text = public_key_text(other.public_key())
    async with db, log_db:
        await load_signing_key(store)
        await ensure_keys(db, store, clock)
        await AuditLog(log_db, "hub", hub_key="").append(_entry(0))
        await write_checkpoint(log_db, "hub", other, clock)
        await db.upsert_record(
            AuditAcceptedKey(
                log="hub",
                key=other_text,
                since=clock.now(),
                at=clock.now(),
                by="owner",
            )
        )
        own_text = public_key_text((await load_signing_key(store)).public_key())
        assert own_text != other_text
        own_key = next(
            key
            for record in await db.list_records(AuditSigningKeys, RecordQuery())
            for key in record.keys
            if key.key == own_text
        )
        assert own_key.since <= clock.now()
        assert own_key.until is None
        report = await verify_database(log_db, "hub", keys_db=db)
        assert report.ok
        assert report.foreign_key == other_text
