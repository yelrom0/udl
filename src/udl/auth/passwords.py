"""
-------------
- passwords -
-------------

Password hashing with argon2id (32.2): the defaults of argon2-cffi's PasswordHasher, and a
rehash on a successful sign-in when the hasher's parameters have changed.
"""

# System Imports
from typing import Final

# Package Imports
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from pydantic import BaseModel, ConfigDict

DEFAULT_HASHER: Final = PasswordHasher()


class PasswordCheck(BaseModel):
    """The result of checking a password: whether it matched, and the new hash when the stored
    one used old parameters (store it on the credential)."""

    model_config = ConfigDict(frozen=True)

    matches: bool
    rehashed: str | None = None


def hash_password(password: str, *, hasher: PasswordHasher = DEFAULT_HASHER) -> str:
    """`password` as an argon2id hash."""
    return hasher.hash(password)


def verify_password(
    password: str,
    hashed: str,
    *,
    hasher: PasswordHasher = DEFAULT_HASHER,
) -> PasswordCheck:
    """Check `password` against `hashed`. A wrong password or an invalid hash is a mismatch, not
    an exception; a match whose hash is out of date carries its replacement in `rehashed`."""
    try:
        hasher.verify(hashed, password)
    except InvalidHashError, VerificationError:
        return PasswordCheck(matches=False)
    if hasher.check_needs_rehash(hashed):
        return PasswordCheck(matches=True, rehashed=hasher.hash(password))
    return PasswordCheck(matches=True)
