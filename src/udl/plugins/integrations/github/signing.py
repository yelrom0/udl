"""A GitHub account's commit-signing key, kept in udl's secret store."""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import AwareDatetime, BaseModel, SecretStr

from udl.plugins.secrets.base import SecretRef, SecretStore

if TYPE_CHECKING:
    from uuid import UUID

STEPS = [
    "Open GitHub → Settings → SSH and GPG keys",
    "Choose New SSH key",
    'Choose "Signing Key" as the key type',
    "Paste the public key and save",
]


def generate_key() -> tuple[bytes, str]:
    """A new Ed25519 key: its OpenSSH private key bytes and its public key line."""
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
    )
    return private, public.decode("ascii")


class SigningKey(BaseModel):
    """The public half of an account's signing key, and the steps to put it on GitHub."""

    public_key: str | None = None
    made_at: AwareDatetime | None = None
    steps: list[str]


class _StoredKey(BaseModel):
    private_key: str
    public_key: str
    made_at: AwareDatetime


def key_ref(account_id: UUID) -> SecretRef:
    return SecretRef.of("accounts", account_id, "signing-key")


async def read(store: SecretStore, account_id: UUID) -> SigningKey:
    value = await store.get(key_ref(account_id))
    if value is None:
        return SigningKey(steps=STEPS)
    kept = _StoredKey.model_validate_json(value.get_secret_value())
    return SigningKey(public_key=kept.public_key, made_at=kept.made_at, steps=STEPS)


async def make(
    store: SecretStore, account_id: UUID, *, replace: bool, now: datetime
) -> tuple[SigningKey, bytes]:
    existing = await store.get(key_ref(account_id))
    if existing is not None and not replace:
        from udl.errors import NotAllowed

        raise NotAllowed(
            "This account already has a signing key",
            hint="Ask to replace it to make a new one.",
        )
    private, public = generate_key()
    kept = _StoredKey(private_key=private.decode("ascii"), public_key=public, made_at=now)
    await store.set(key_ref(account_id), SecretStr(kept.model_dump_json()))
    return SigningKey(public_key=public, made_at=now, steps=STEPS), private


async def remove(store: SecretStore, account_id: UUID) -> None:
    await store.delete(key_ref(account_id))
