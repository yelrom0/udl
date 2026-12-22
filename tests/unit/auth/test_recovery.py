"""
--------------------
- test_recovery.py -
--------------------

Recovery codes: ten random codes, stored hashed, and each works once (32.2).
"""

# Local Imports
from udl.auth.recovery import (
    CODE_COUNT,
    generate_recovery_codes,
    hash_recovery_code,
    normalize_recovery_code,
    use_recovery_code,
)


def test_ten_distinct_recovery_codes_are_generated() -> None:
    codes = generate_recovery_codes()

    assert len(codes) == CODE_COUNT == 10
    assert len(set(codes)) == 10
    assert all(normalize_recovery_code(code) == code.replace("-", "") for code in codes)
    assert all(len(normalize_recovery_code(code)) >= 16 for code in codes)


def test_a_recovery_code_is_stored_hashed_and_ignores_case_and_separators() -> None:
    code = generate_recovery_codes()[0]
    hashed = hash_recovery_code(code)

    assert hashed != code
    assert code not in hashed
    assert hash_recovery_code(code.lower()) == hashed
    assert hash_recovery_code(code.replace("-", " ").lower()) == hashed


def test_each_recovery_code_works_once() -> None:
    codes = generate_recovery_codes()
    hashes = [hash_recovery_code(code) for code in codes]

    remaining, used = use_recovery_code(codes[0], hashes)
    assert used is True
    assert len(remaining) == len(hashes) - 1
    assert hashes[0] not in remaining

    remaining, used = use_recovery_code(codes[0], remaining)
    assert used is False
    assert len(remaining) == len(hashes) - 1

    remaining, used = use_recovery_code(codes[1].lower(), remaining)
    assert used is True
    assert len(remaining) == len(hashes) - 2


def test_an_unknown_code_matches_nothing() -> None:
    hashes = [hash_recovery_code(code) for code in generate_recovery_codes()]

    remaining, used = use_recovery_code("NOT-A-CODE", hashes)

    assert used is False
    assert remaining == hashes
