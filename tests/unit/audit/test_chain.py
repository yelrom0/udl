"""The audit chain: verify names the first bad entry for every kind of tampering."""

import pytest

from udl.audit.chain import verify_entries
from udl.audit.models import AuditEntry, AuditOutcome, AuditVia, DecidedBy
from udl.errors import DatabaseError


def _entry(seq: int, prev: str = "") -> AuditEntry:
    from udl.audit.log import entry_hash

    entry = AuditEntry(
        log="hub",
        seq=seq,
        actor="user:alice",
        via=AuditVia.API,
        action=f"act-{seq}",
        outcome=AuditOutcome.OK,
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
