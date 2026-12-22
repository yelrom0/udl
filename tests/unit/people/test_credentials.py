"""
-----------------------
- test_credentials.py -
-----------------------

The credential records (32.2): a password is only its argon2id hash; a TOTP credential keeps a
reference to the hub's secret store, and is unconfirmed until its first good code.
"""

# System Imports
from datetime import UTC, datetime, timedelta

# Local Imports
from udl.auth.totp import generate_secret, step_at, totp
from udl.people.credentials import check_totp
from udl.people.records import PasswordCredential, TotpCredential
from udl.plugins.secrets.base import SecretRef


def test_a_password_credential_keeps_only_a_hash() -> None:
    credential = PasswordCredential.example()

    assert credential.user == "alice"
    assert credential.hash.startswith("$argon2id$")
    assert "example password" not in credential.hash


def test_a_totp_credential_refers_to_the_hub_secret_store() -> None:
    credential = TotpCredential(user="alice", secret=SecretRef.of("hub", "auth", "alice", "totp"))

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
    credential = TotpCredential(user="alice", secret=SecretRef.of("hub", "auth", "alice", "totp"))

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
