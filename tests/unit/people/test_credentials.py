"""
-----------------------
- test_credentials.py -
-----------------------

The credential records (32.2): a password is only its argon2id hash; a TOTP credential keeps a
reference to the hub's secret store, and is unconfirmed until its first good code.
"""

# System Imports
import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from support.engine import databases, registry
from support.engine import settings as make_settings
from udl.auth.recovery import CODE_COUNT, generate_recovery_codes, hash_recovery_code
from udl.auth.totp import generate_secret, step_at, totp
from udl.db.manager import DBManager
from udl.people.credentials import check_totp, consume_recovery_code, consume_totp
from udl.people.records import PasswordCredential, TotpCredential
from udl.plugins.secrets.base import SecretRef

ALICE_ID = UUID("00000000-0000-0000-0000-000000000001")


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[DBManager]:
    found = databases(make_settings(tmp_path), registry(), clock=FakeClock())
    async with found:
        yield found


def test_a_password_credential_keeps_only_a_hash() -> None:
    credential = PasswordCredential.example()

    assert credential.user == "alice"
    assert credential.hash.startswith("$argon2id$")
    assert "example password" not in credential.hash


def test_a_totp_credential_refers_to_the_hub_secret_store() -> None:
    credential = TotpCredential(
        user="alice",
        user_id=ALICE_ID,
        secret=SecretRef.of("hub", "auth", "alice", "totp"),
    )

    assert credential.secret == SecretRef.of("hub", "auth", "alice", "totp")
    assert credential.confirmed is False
    assert credential.last_step is None


def test_a_totp_credential_can_record_its_first_good_code() -> None:
    credential = TotpCredential.example()

    assert credential.confirmed is True
    assert credential.last_step is not None


def test_a_totp_credential_is_confirmed_by_its_first_good_code() -> None:
    secret = generate_secret()
    at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    credential = TotpCredential(
        user="alice",
        user_id=ALICE_ID,
        secret=SecretRef.of("hub", "auth", "alice", "totp"),
    )

    assert check_totp(credential, secret, "000000", at=at) is None

    confirmed = check_totp(credential, secret, totp(secret, at=at), at=at)
    assert confirmed is not None
    assert confirmed.confirmed is True
    assert confirmed.last_step == step_at(at)


def test_a_confirmed_totp_code_cannot_be_replayed_and_the_next_step_works() -> None:
    secret = generate_secret()
    at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    credential = TotpCredential.example().model_copy(update={"last_step": step_at(at) - 1})

    used = check_totp(credential, secret, totp(secret, at=at), at=at)
    assert used is not None
    assert used.last_step == step_at(at)

    assert check_totp(used, secret, totp(secret, at=at), at=at) is None

    later = at + timedelta(seconds=30)
    next_used = check_totp(used, secret, totp(secret, at=later), at=later)
    assert next_used is not None
    assert next_used.last_step == step_at(later)


def test_a_totp_credential_stores_the_ten_recovery_code_hashes() -> None:
    credential = TotpCredential.example()

    assert len(credential.recovery_hashes) == CODE_COUNT == 10
    assert len(set(credential.recovery_hashes)) == 10
    assert all(len(hashed) == 64 for hashed in credential.recovery_hashes)


async def test_consuming_a_totp_code_writes_its_step_only_once(db: DBManager) -> None:
    secret = generate_secret()
    at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    credential = await db.upsert_record(
        TotpCredential(
            user="alice",
            user_id=ALICE_ID,
            secret=SecretRef.of("hub", "auth", "alice", "totp"),
        )
    )
    code = totp(secret, at=at)

    results = await asyncio.gather(
        consume_totp(db, credential, secret, code, at=at),
        consume_totp(db, credential, secret, code, at=at),
    )

    assert sum(result is not None for result in results) == 1
    stored = await db.get_record(TotpCredential, credential.id)
    assert stored is not None
    assert stored.confirmed is True
    assert stored.last_step == step_at(at)
    assert await consume_totp(db, stored, secret, code, at=at) is None


async def test_consuming_a_recovery_code_writes_only_once(db: DBManager) -> None:
    codes = generate_recovery_codes()
    credential = await db.upsert_record(
        TotpCredential(
            user="alice",
            user_id=ALICE_ID,
            secret=SecretRef.of("hub", "auth", "alice", "totp"),
            recovery_hashes=[hash_recovery_code(code) for code in codes],
        )
    )

    results = await asyncio.gather(
        consume_recovery_code(db, credential, codes[0]),
        consume_recovery_code(db, credential, codes[0]),
    )

    assert sum(result is not None for result in results) == 1
    stored = await db.get_record(TotpCredential, credential.id)
    assert stored is not None
    assert len(stored.recovery_hashes) == CODE_COUNT - 1
    assert hash_recovery_code(codes[0]) not in stored.recovery_hashes
    assert await consume_recovery_code(db, stored, codes[0]) is None
    assert await consume_recovery_code(db, stored, codes[1]) is not None


async def test_an_unknown_recovery_code_leaves_the_credential_unchanged(db: DBManager) -> None:
    codes = generate_recovery_codes()
    credential = await db.upsert_record(
        TotpCredential(
            user="alice",
            user_id=ALICE_ID,
            secret=SecretRef.of("hub", "auth", "alice", "totp"),
            recovery_hashes=[hash_recovery_code(code) for code in codes],
        )
    )

    assert await consume_recovery_code(db, credential, "NOT-A-CODE") is None
    assert await db.get_record(TotpCredential, credential.id) == credential
