"""The hub's audit signing key: made once, kept in the secret store, published with history."""

# System Imports
from pathlib import Path
from uuid import UUID

# Package Imports
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

# Local Imports
from support.clock import FakeClock
from support.engine import registry, settings
from udl.audit.keys import (
    AuditSigningKeys,
    ensure_keys,
    load_signing_key,
    public_key_from_text,
    public_key_text,
)
from udl.config import DBConnectionConfig, SecretsSettings
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.plugins.secrets.memory import MemorySecretStore


async def _a_manager(tmp_path: Path) -> DBManager:
    config = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
    return DBManager(settings(tmp_path, connections=[config]).db, registry(), clock=FakeClock())


async def test_signing_key_is_made_once_and_reused() -> None:
    store = MemorySecretStore(SecretsSettings())
    first = await load_signing_key(store)
    second = await load_signing_key(store)
    assert isinstance(first, Ed25519PrivateKey)
    assert public_key_text(first.public_key()) == public_key_text(second.public_key())
    assert public_key_from_text(public_key_text(first.public_key())) is not None


async def test_ensure_keys_records_the_current_key(tmp_path: Path) -> None:
    async with await _a_manager(tmp_path) as db:
        store = MemorySecretStore(SecretsSettings())
        keys = await ensure_keys(db, store, FakeClock())
        again = await ensure_keys(db, store, FakeClock())
        assert keys.current == again.current
        assert len(keys.keys) == 1
        stored = await db.list_records(AuditSigningKeys, RecordQuery())
        assert len(stored) == 1
        assert stored[0].id == UUID(int=0)


def test_signing_keys_example_is_a_valid_record() -> None:
    example = AuditSigningKeys.example()
    assert example.current
    assert example.keys == []


async def test_a_lost_or_changed_store_key_rotates_the_published_key(tmp_path: Path) -> None:
    from datetime import timedelta

    from udl.audit.chain import verify_database, write_checkpoint
    from udl.audit.log import AuditLog
    from udl.audit.models import AuditEntry, AuditOutcome, AuditVia, DecidedBy

    async with await _a_manager(tmp_path) as db:
        clock = FakeClock()
        store = MemorySecretStore(SecretsSettings())
        first = await ensure_keys(db, store, clock)
        key = await load_signing_key(store)
        log = AuditLog(db, "hub")
        await log.append(
            AuditEntry(
                log="hub",
                actor="user:owner",
                via=AuditVia.API,
                action="get_config",
                outcome=AuditOutcome.OK,
                by=DecidedBy.RULE,
            )
        )
        await write_checkpoint(db, "hub", key, clock)
        assert (await verify_database(db, "hub")).ok

        await clock.advance(timedelta(seconds=10))
        empty = MemorySecretStore(SecretsSettings())
        rotated = await ensure_keys(db, empty, clock)
        assert rotated.current != first.current
        old = next(one for one in rotated.keys if one.key == first.current)
        assert old.until == clock.now()
        assert rotated.warning
        assert any(one.key == rotated.current for one in rotated.keys)
        assert (await verify_database(db, "hub")).ok

        # Another change to a different store key rotates again and keeps history.
        third_store = MemorySecretStore(SecretsSettings())
        third = await ensure_keys(db, third_store, clock)
        assert third.current not in {first.current, rotated.current}
        assert len(third.keys) == 3


async def test_a_lost_key_while_running_rotates_and_the_old_checkpoint_verifies(
    tmp_path: Path,
) -> None:
    from datetime import timedelta

    from udl.audit import writer
    from udl.audit.chain import verify_database
    from udl.audit.keys import SIGNING_KEY_REF
    from udl.audit.log import AuditLog
    from udl.audit.models import AuditEntry, AuditOutcome, AuditVia, DecidedBy

    async with await _a_manager(tmp_path) as db:
        clock = FakeClock()
        store = MemorySecretStore(SecretsSettings())
        first = await ensure_keys(db, store, clock)
        log = AuditLog(db, "hub")
        await log.append(
            AuditEntry(
                log="hub",
                actor="user:owner",
                via=AuditVia.API,
                action="get_config",
                outcome=AuditOutcome.OK,
                by=DecidedBy.RULE,
            )
        )
        await writer.checkpoint(db, "hub", store, clock)
        assert (await verify_database(db, "hub")).ok
        await store.delete(SIGNING_KEY_REF)
        await clock.advance(timedelta(hours=2))
        await log.append(
            AuditEntry(
                log="hub",
                actor="user:owner",
                via=AuditVia.API,
                action="get_config",
                outcome=AuditOutcome.OK,
                by=DecidedBy.RULE,
            )
        )
        await writer.checkpoint(db, "hub", store, clock)
        report = await verify_database(db, "hub")
        assert report.ok
        published = (await db.list_records(AuditSigningKeys, RecordQuery()))[0]
        old = next(one for one in published.keys if one.key == first.current)
        assert old.until == clock.now()
        assert published.current != first.current


async def test_two_first_starts_publish_one_key_the_store_one(tmp_path: Path) -> None:
    import asyncio

    async with await _a_manager(tmp_path) as db:
        store = MemorySecretStore(SecretsSettings())
        clock = FakeClock()
        one, two = await asyncio.gather(
            ensure_keys(db, store, clock), ensure_keys(db, store, clock)
        )
        stored = await db.list_records(AuditSigningKeys, RecordQuery())
        key = await load_signing_key(store)
        assert len(stored) == 1
        assert one.current == two.current == public_key_text(key.public_key())
        assert len(stored[0].keys) == 1
