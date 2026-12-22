"""
--------------------
- test_passwords.py -
--------------------

Passwords are stored only as argon2id, verify against a wrong password or an invalid hash
without raising, and are rehashed on sign-in when the hasher's parameters change (32.2).
"""

# Package Imports
from argon2 import PasswordHasher

# Local Imports
from udl.auth.passwords import hash_password, verify_password


def weak_hasher() -> PasswordHasher:
    return PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1)


def strong_hasher() -> PasswordHasher:
    return PasswordHasher(time_cost=2, memory_cost=16 * 1024, parallelism=1)


def test_a_password_is_hashed_with_argon2id_and_verifies() -> None:
    hashed = hash_password("correct horse battery staple")

    assert hashed.startswith("$argon2id$")
    check = verify_password("correct horse battery staple", hashed)
    assert check.matches is True
    assert check.rehashed is None


def test_a_wrong_password_does_not_match() -> None:
    hashed = hash_password("right")

    check = verify_password("wrong", hashed)

    assert check.matches is False
    assert check.rehashed is None


def test_an_invalid_hash_does_not_match_or_raise() -> None:
    check = verify_password("right", "not a hash")

    assert check.matches is False
    assert check.rehashed is None


def test_a_password_is_rehashed_when_the_parameters_change() -> None:
    old = hash_password("right", hasher=weak_hasher())

    check = verify_password("right", old, hasher=strong_hasher())

    assert check.matches is True
    assert check.rehashed is not None
    assert check.rehashed.startswith("$argon2id$")
    assert check.rehashed != old
    assert verify_password("right", check.rehashed, hasher=strong_hasher()).rehashed is None


def test_a_wrong_password_is_never_rehashed() -> None:
    old = hash_password("right", hasher=weak_hasher())

    check = verify_password("wrong", old, hasher=strong_hasher())

    assert check.matches is False
    assert check.rehashed is None
