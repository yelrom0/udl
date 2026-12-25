"""The hub's audit signing key: made once, kept in the secret store, published with its history."""

# System Imports
import asyncio
import base64
import logging
from typing import Self
from uuid import UUID

# Package Imports
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import AwareDatetime, Field, SecretStr

# Local Imports
from udl.audit.chain import AuditPublicKey
from udl.clock import Clock
from udl.db.manager import DBManager
from udl.db.records import Record, RecordQuery, RecordScope, SyncRule
from udl.errors import SecretStoreError
from udl.plugins.secrets.base import SecretRef, SecretStore

SIGNING_KEY_REF = SecretRef("hub/audit/signing-key")


class AuditAcceptedKey(Record):
    """A public key this hub accepted for one imported log, with when it signed and who
    accepted it."""

    kind = "audit_accepted_key"
    scope = RecordScope.HUB
    sync = SyncRule.NEVER
    indexed = ("log", "key")
    unique = (("log", "key"),)

    log: str = Field(min_length=1)
    key: str = Field(min_length=1)
    since: AwareDatetime
    until: AwareDatetime | None = None
    at: AwareDatetime
    by: str

    @classmethod
    def example(cls) -> Self:
        from datetime import UTC, datetime

        return cls(
            log="hub",
            key="example",
            since=datetime(2026, 1, 1, tzinfo=UTC),
            at=datetime(2026, 1, 1, tzinfo=UTC),
            by="owner",
        )


class AuditSigningKeys(Record):
    """The hub's audit keys: the public key it uses now and every earlier one."""

    kind = "audit_signing_keys"
    scope = RecordScope.HUB
    sync = SyncRule.NEVER

    current: str = Field(min_length=1)
    keys: list[AuditPublicKey] = Field(default_factory=list[AuditPublicKey])
    warning: str = ""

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


async def get_signing_key(store: SecretStore) -> Ed25519PrivateKey | None:
    """The hub's audit signing key from `store`, or None when it has none."""
    _usable(store)
    stored = await store.get(SIGNING_KEY_REF)
    if stored is None:
        return None
    raw = base64.b64decode(stored.get_secret_value())
    return Ed25519PrivateKey.from_private_bytes(raw)


async def load_signing_key(store: SecretStore) -> Ed25519PrivateKey:
    """The hub's audit signing key from `store`, made and stored on first use."""
    key = await get_signing_key(store)
    if key is not None:
        return key
    key = Ed25519PrivateKey.generate()
    raw = key.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    await store.set(SIGNING_KEY_REF, SecretStr(base64.b64encode(raw).decode()))
    return key


_KEYS_LOCK = asyncio.Lock()


async def ensure_keys(db: DBManager, store: SecretStore, clock: Clock) -> AuditSigningKeys:
    """The hub's audit keys record, made with a new signing key on first use. When the store's
    key differs from the published one, the old one gets its `until`, the new one becomes
    `current`, and a warning is logged and kept on the record."""
    async with _KEYS_LOCK:
        key = await load_signing_key(store)
        # (Read it again: what is in the store now is the key this hub publishes.)
        stored_key = await get_signing_key(store)
        if stored_key is not None:
            key = stored_key
        text = public_key_text(key.public_key())
        found = await db.list_records(AuditSigningKeys, RecordQuery(limit=1))
        now = clock.now()
        if not found:
            record = AuditSigningKeys(
                id=UUID(int=0),
                current=text,
                keys=[AuditPublicKey(key=text, since=now)],
            )
            try:
                return await db.upsert_record(record)
            except Exception:
                found = await db.list_records(AuditSigningKeys, RecordQuery(limit=1))
                if not found:
                    raise
        current = found[0]
        if current.current == text:
            return current
        keys = [
            one.model_copy(update={"until": now})
            if current.current and one.key == current.current and one.until is None
            else one
            for one in current.keys
        ]
        if not any(one.key == text for one in keys):
            keys.append(AuditPublicKey(key=text, since=now))
        if current.current:
            warning = (
                f"The audit signing key in the secret store is not the published one "
                f"({current.current[:8]}… is published, {text[:8]}… is in the store); "
                f"the store's key is now used"
            )
            logging.getLogger(__name__).warning("%s", warning)
        else:
            warning = ""
        updated = current.model_copy(update={"current": text, "keys": keys, "warning": warning})
        return await db.upsert_record(updated)
