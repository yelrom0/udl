"""The hub's audit signing key: made once, kept in the secret store, published with its history."""

# System Imports
import base64
from typing import Self
from uuid import UUID

# Package Imports
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import Field, SecretStr

# Local Imports
from udl.audit.chain import AuditKeys, AuditPublicKey
from udl.clock import Clock
from udl.db.manager import DBManager
from udl.db.records import Record, RecordQuery, RecordScope, SyncRule
from udl.errors import SecretStoreError
from udl.plugins.secrets.base import SecretRef, SecretStore

SIGNING_KEY_REF = SecretRef("hub/audit/signing-key")


class AuditSigningKeys(Record):
    """The hub's audit keys: the public key it uses now and every earlier one."""

    kind = "audit_signing_keys"
    scope = RecordScope.HUB
    sync = SyncRule.NEVER

    current: str = Field(min_length=1)
    keys: list[AuditPublicKey] = Field(default_factory=list[AuditPublicKey])

    @classmethod
    def example(cls) -> Self:
        return cls(current="example", keys=[])


def public_key_text(key: Ed25519PublicKey) -> str:
    """The base64 raw public key, as published."""
    raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def public_key_from_text(text: str) -> Ed25519PublicKey:
    """The public key whose base64 raw form is `text`."""
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(text))


def _usable(store: SecretStore) -> None:
    """Raise SecretStoreError when `store` says it cannot keep secrets here (without reading
    it: a keyring that is not running must not be asked)."""
    reason = store.unavailable()
    if reason is not None:
        raise SecretStoreError(
            f"The audit signing key cannot be kept: the secret store cannot be used: {reason}",
            hint="Fix [secrets] store so the audit checkpoints can be signed.",
        )


async def load_signing_key(store: SecretStore) -> Ed25519PrivateKey:
    """The hub's audit signing key from `store`, made and stored on first use."""
    _usable(store)
    stored = await store.get(SIGNING_KEY_REF)
    if stored is not None:
        raw = base64.b64decode(stored.get_secret_value())
        return Ed25519PrivateKey.from_private_bytes(raw)
    key = Ed25519PrivateKey.generate()
    raw = key.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    await store.set(SIGNING_KEY_REF, SecretStr(base64.b64encode(raw).decode()))
    return key


async def ensure_keys(db: DBManager, store: SecretStore, clock: Clock) -> AuditSigningKeys:
    """The hub's audit keys record, made with a new signing key on first use."""
    found = await db.list_records(AuditSigningKeys, RecordQuery(limit=1))
    if found:
        return found[0]
    key = await load_signing_key(store)
    text = public_key_text(key.public_key())
    now = clock.now()
    keys = AuditKeys(
        current=text,
        keys=[AuditPublicKey(key=text, since=now)],
    )
    record = AuditSigningKeys(id=UUID(int=0), current=keys.current, keys=keys.keys)
    return await db.upsert_record(record)
