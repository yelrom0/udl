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
