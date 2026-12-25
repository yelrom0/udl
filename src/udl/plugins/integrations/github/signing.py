"""A GitHub account's commit-signing key, kept in udl's secret store."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, TypeVar

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import AwareDatetime, BaseModel, ValidationError

if TYPE_CHECKING:
    from udl.clock import Clock
    from udl.plugins.integrations.base import AccountHandle, AccountOptions

A = TypeVar("A", bound="AccountOptions")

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


def _load(text: str) -> _StoredKey:
    try:
        return _StoredKey.model_validate(json.loads(text))
    except ValueError, ValidationError:
        from udl.errors import PluginFailed

        raise PluginFailed("The signing key kept for this account cannot be read") from None


async def read[A: AccountOptions](account: AccountHandle[A]) -> SigningKey:
    kept = await account.secret_get("signing-key")
    if kept is None:
        return SigningKey(steps=STEPS)
    stored = _load(kept)
    return SigningKey(public_key=stored.public_key, made_at=stored.made_at, steps=STEPS)


async def make[A: AccountOptions](
    account: AccountHandle[A], clock: Clock, *, replace: bool
) -> SigningKey:
    from udl.errors import NotAllowed

    kept = await account.secret_get("signing-key")
    if kept is not None and not replace:
        raise NotAllowed(
            "This account already has a signing key",
            hint="Ask to replace it to make a new one.",
        )
    private, public = generate_key()
    made = clock.now()
    stored = _StoredKey(private_key=private.decode("ascii"), public_key=public, made_at=made)
    await account.secret_set("signing-key", stored.model_dump_json())
    return SigningKey(public_key=public, made_at=made, steps=STEPS)


async def remove[A: AccountOptions](account: AccountHandle[A]) -> SigningKey:
    await account.secret_delete("signing-key")
    return SigningKey(steps=STEPS)


async def private_half[A: AccountOptions](account: AccountHandle[A]) -> bytes | None:
    """The account's private signing key, or None when it has none."""
    kept = await account.secret_get("signing-key")
    if kept is None:
        return None
    return _load(kept).private_key.encode("ascii")
