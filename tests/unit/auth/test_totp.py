"""
----------------
- test_totp.py -
----------------

TOTP follows RFC 6238 (SHA-1, 6 digits, 30 s, one step either side), refuses a step already
used, and takes its secret as base32 (32.2; web accounts in 13.8 use it too).
"""

# System Imports
from datetime import UTC, datetime, timedelta

# Package Imports
import pytest

# Local Imports
from udl.auth.totp import generate_secret, step_at, totp, verify_totp

# RFC 6238's SHA-1 test vectors: (time in seconds since the epoch, 8-digit code).
RFC_VECTORS = [
    (59, "94287082"),
    (1111111109, "07081804"),
    (1111111111, "14050471"),
    (1234567890, "89005924"),
    (2000000000, "69279037"),
    (20000000000, "65353130"),
]
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # noqa: S105 - (RFC test vector, not a secret)


@pytest.mark.parametrize(("seconds", "expected"), RFC_VECTORS)
def test_rfc6238_sha1_vectors(seconds: int, expected: str) -> None:
    at = datetime.fromtimestamp(seconds, UTC)

    assert totp(RFC_SECRET, at=at, digits=8) == expected


def test_the_default_is_six_digits_and_thirty_seconds() -> None:
    at = datetime(2026, 1, 2, 3, 4, 0, tzinfo=UTC)
    code = totp(RFC_SECRET, at=at)

    assert len(code) == 6
    assert code.isdigit()
    assert totp(RFC_SECRET, at=at + timedelta(seconds=29)) == code
    assert totp(RFC_SECRET, at=at + timedelta(seconds=30)) != code


def test_a_generated_secret_is_base32_and_verifies() -> None:
    secret = generate_secret()
    at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    assert secret == secret.upper()
    assert verify_totp(secret, totp(secret, at=at), at=at) == step_at(at)


def test_one_step_either_side_is_accepted_and_two_are_not() -> None:
    secret = generate_secret()
    at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    current = step_at(at)

    for delta, expected in [(-30, current - 1), (0, current), (30, current + 1)]:
        code = totp(secret, at=at + timedelta(seconds=delta))
        assert verify_totp(secret, code, at=at) == expected

    for delta in (-60, 60):
        code = totp(secret, at=at + timedelta(seconds=delta))
        assert verify_totp(secret, code, at=at) is None


def test_a_used_step_is_refused_and_an_earlier_one_never_works_again() -> None:
    secret = generate_secret()
    at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    current = step_at(at)
    code = totp(secret, at=at)

    assert verify_totp(secret, code, at=at, last_step=current) is None
    assert verify_totp(secret, code, at=at, last_step=current - 1) == current

    earlier = totp(secret, at=at - timedelta(seconds=30))
    assert verify_totp(secret, earlier, at=at, last_step=current) is None


@pytest.mark.parametrize("code", ["", "12345", "1234567", "abcdef", "12 3456"])
def test_a_malformed_code_is_refused(code: str) -> None:
    secret = generate_secret()

    assert verify_totp(secret, code) is None


def test_an_invalid_secret_is_refused() -> None:
    with pytest.raises(ValueError, match="base32"):
        totp("not base32!", at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC))
