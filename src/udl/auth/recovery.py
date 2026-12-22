"""
------------
- recovery -
------------

Recovery codes (32.2): ten high-entropy codes, stored only as hashes, each usable once.
"""

# System Imports
import hashlib
import hmac
import secrets
from collections.abc import Sequence
from typing import Final

CODE_COUNT: Final = 10
CODE_GROUPS: Final = 4
GROUP_LENGTH: Final = 5
ALPHABET: Final = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def normalize_recovery_code(code: str) -> str:
    """A recovery code as typed: case and spaces/hyphens ignored."""
    return code.strip().upper().replace("-", "").replace(" ", "")


def generate_recovery_codes(count: int = CODE_COUNT) -> list[str]:
    """`count` new recovery codes, grouped with hyphens for reading aloud."""
    codes: list[str] = []
    while len(codes) < count:
        raw = "".join(secrets.choice(ALPHABET) for _ in range(CODE_GROUPS * GROUP_LENGTH))
        code = "-".join(
            raw[index : index + GROUP_LENGTH] for index in range(0, len(raw), GROUP_LENGTH)
        )
        if code not in codes:
            codes.append(code)
    return codes


def hash_recovery_code(code: str) -> str:
    """The hash stored for a recovery code (SHA-256 is enough: the code has 100+ bits)."""
    return hashlib.sha256(normalize_recovery_code(code).encode("utf-8")).hexdigest()


def use_recovery_code(code: str, hashes: Sequence[str]) -> tuple[list[str], bool]:
    """Remove and return the hash `code` matches, and whether it matched. Store the remaining
    hashes: the code cannot be used again."""
    wanted = hash_recovery_code(code)
    remaining = list(hashes)
    for index, stored in enumerate(remaining):
        if hmac.compare_digest(stored, wanted):
            del remaining[index]
            return remaining, True
    return remaining, False
