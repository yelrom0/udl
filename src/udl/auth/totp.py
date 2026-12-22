"""
--------
- totp -
--------

Time-based one-time passwords, RFC 6238 (32.2): SHA-1, 6 digits, a 30 s step, one step either
side accepted, and a step that has been used refused. Web accounts (13.8) import this too.
"""

# System Imports
import base64
import binascii
import hashlib
import hmac
import secrets
import struct
from datetime import UTC, datetime
from typing import Final

STEP_SECONDS: Final = 30
DIGITS: Final = 6
WINDOW: Final = 1


def generate_secret() -> str:
    """A new random TOTP secret as unpadded base32 (160 bits)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def step_at(at: datetime) -> int:
    """The TOTP step number at `at` (a naive time is read as UTC)."""
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return int(at.timestamp()) // STEP_SECONDS


def _key(secret: str) -> bytes:
    text = "".join(secret.split()).upper()
    text += "=" * (-len(text) % 8)
    try:
        return base64.b32decode(text, casefold=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("A TOTP secret must be base32") from error


def _code(key: bytes, counter: int, digits: int) -> str:
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{value % (10**digits):0{digits}d}"


def totp(
    secret: str,
    *,
    at: datetime | None = None,
    digits: int = DIGITS,
) -> str:
    """The code for `secret` at `at` (now by default)."""
    when = at if at is not None else datetime.now(UTC)
    return _code(_key(secret), step_at(when), digits)


def verify_totp(
    secret: str,
    code: str,
    *,
    at: datetime | None = None,
    window: int = WINDOW,
    last_step: int | None = None,
    digits: int = DIGITS,
) -> int | None:
    """The step `code` matched within `window` steps of `at`, or None. A step at or before
    `last_step` is refused, so a code cannot be replayed."""
    given = code.strip()
    if len(given) != digits or not given.isascii() or not given.isdigit():
        return None
    when = at if at is not None else datetime.now(UTC)
    key = _key(secret)
    current = step_at(when)
    offsets = [0]
    for distance in range(1, window + 1):
        offsets.extend((-distance, distance))
    for offset in offsets:
        step = current + offset
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(_code(key, step, digits), given):
            return step
    return None
