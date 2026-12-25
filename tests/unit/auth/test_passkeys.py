"""
-------------------
- test_passkeys.py -
-------------------

Passkeys (32.3): registration and sign-in against a software authenticator (ES256 and Ed25519),
with wrong origins, wrong RP IDs, replayed challenges and a signature counter that goes
backwards each refused. A user keeps several passkeys; removing their last way to sign in is
refused, and sign-in offers only credentials of the current host.
"""

# System Imports
import asyncio
import logging
from pathlib import Path
from uuid import UUID

# Package Imports
import pytest
from pydantic import JsonValue, SecretStr, TypeAdapter, ValidationError

# Local Imports
from support.clock import FakeClock
from support.engine import registry
from support.webauthn import Algorithm, SoftAuthenticator, b64url
from udl.auth.passkeys import CHALLENGE_LIFETIME, Passkeys, origin, rp_id
from udl.config import SecretsSettings, Settings
from udl.db.manager import DBManager
from udl.db.models import JsonObject
from udl.db.records import Record, RecordQuery
from udl.errors import (
    ConfigError,
    NotAllowed,
    SecretStoreError,
    Unauthorized,
)
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import (
    AccessNotice,
    AccessNoticeKind,
    PasskeyCredential,
    PasswordCredential,
    User,
    UserStatus,
)
from udl.plugins.secrets.base import SecretRef, SecretStore
from udl.plugins.secrets.memory import MemorySecretStore


def hub_settings(public_url: str | None = "https://hub.example.com") -> HubSettings:
    fields: dict[str, object] = {
        "enabled": True,
        "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
    }
    if public_url is not None:
        fields["public_url"] = public_url
    return HubSettings.model_validate(fields)


def settings_for(public_url: str | None = "https://hub.example.com") -> Settings:
    return Settings(hub=hub_settings(public_url))


async def make_passkeys(
    tmp_path: Path,
    *,
    public_url: str | None = "https://hub.example.com",
    clock: FakeClock | None = None,
    secrets: SecretStore | None = None,
) -> tuple[Passkeys, DBManager, FakeClock]:
    clock = clock or FakeClock()
    config = settings_for(public_url)
    hub = hub_manager(config.hub, registry(), clock=clock)
    await hub.connect()
    store = secrets or MemorySecretStore(config.secrets)
    passkeys = Passkeys(hub, config, clock=clock, secrets=lambda: store)
    return passkeys, hub, clock


async def add_user(
    hub: DBManager,
    handle: str = "alice",
    email: str | None = None,
    *,
    status: UserStatus = UserStatus.ACTIVE,
    hub_admin: bool = True,
) -> User:
    return await hub.upsert_record(
        User(handle=handle, email=email, status=status, hub_admin=hub_admin)
    )


class BrokenStore(MemorySecretStore):
    def __init__(self, settings: SecretsSettings, *, fail: str, error: type[Exception]) -> None:
        super().__init__(settings)
        self.fail = fail
        self.error = error

    async def get(self, ref: SecretRef) -> SecretStr | None:
        if self.fail == "get":
            raise self.error("store unavailable")
        return await super().get(ref)

    async def set(self, ref: SecretRef, value: SecretStr) -> None:
        if self.fail == "set":
            raise self.error("store unavailable")
        await super().set(ref, value)


async def register(
    passkeys: Passkeys,
    authenticator: SoftAuthenticator,
    user: str = "alice",
    name: str = "Laptop",
) -> PasskeyCredential:
    options = await passkeys.registration_options(user)
    credential = authenticator.register(options)
    return await passkeys.verify_registration(user, credential, name=name)


_OBJECT = TypeAdapter(JsonObject)
_LIST = TypeAdapter(list[JsonValue])
_TEXT = TypeAdapter(str)


def _object(value: JsonValue | None) -> JsonObject:
    return _OBJECT.validate_python(value)


def _allow_ids(options: JsonObject) -> list[str]:
    raw = options.get("allowCredentials", [])
    return [_TEXT.validate_python(_object(item).get("id")) for item in _LIST.validate_python(raw)]


def _allow_entries(options: JsonObject) -> list[JsonObject]:
    raw = options.get("allowCredentials", [])
    return [_object(item) for item in _LIST.validate_python(raw)]


def test_the_rp_id_is_public_urls_host_or_localhost() -> None:
    assert rp_id(settings_for("https://hub.example.com")) == "hub.example.com"
    assert rp_id(settings_for("https://hub.example.com:8443")) == "hub.example.com"
    assert rp_id(settings_for(None)) == "localhost"
    assert origin(settings_for("https://hub.example.com/")) == "https://hub.example.com"
    assert origin(settings_for(None)) == "http://localhost:8765"


@pytest.mark.parametrize("algorithm", ["ES256", "Ed25519"])
async def test_a_passkey_registers_and_signs_in(tmp_path: Path, algorithm: Algorithm) -> None:
    passkeys, hub, clock = await make_passkeys(tmp_path)
    user = await add_user(hub)
    authenticator = SoftAuthenticator(
        algorithm=algorithm,
        origin="https://hub.example.com",
        rp_id="hub.example.com",
    )

    options = await passkeys.registration_options("alice")
    assert _TEXT.validate_python(_object(options["rp"])["id"]) == "hub.example.com"
    assert _TEXT.validate_python(_object(options["user"])["id"]) == b64url(user.id.bytes)
    assert (
        _TEXT.validate_python(_object(options["authenticatorSelection"])["userVerification"])
        == "required"
    )
    assert options["attestation"] == "none"
    record = await passkeys.verify_registration(
        "alice", authenticator.register(options), name="Laptop"
    )

    assert record.user == "alice"
    assert record.name == "Laptop"
    assert record.rp_id == "hub.example.com"
    assert record.credential_id == b64url(authenticator.credential_id)
    assert record.sign_count == 0
    assert record.last_used_at is None
    assert await passkeys.for_user("alice") == [record]

    sign_in = await passkeys.authentication_options("alice")
    assert _TEXT.validate_python(sign_in["rpId"]) == "hub.example.com"
    assert _allow_ids(sign_in) == [record.credential_id]

    updated = await passkeys.verify_authentication(authenticator.authenticate(sign_in))

    assert updated.id == record.id
    assert updated.sign_count == 1
    assert updated.last_used_at == clock.now()
    assert (await passkeys.get(record.credential_id)) == updated


def _pause_first_get(
    passkeys: Passkeys, monkeypatch: pytest.MonkeyPatch
) -> tuple[asyncio.Event, asyncio.Event]:
    original = passkeys.get
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def paused(credential_id: str) -> PasskeyCredential | None:
        nonlocal calls
        calls += 1
        record = await original(credential_id)
        if calls == 1:
            entered.set()
            await release.wait()
        return record

    monkeypatch.setattr(passkeys, "get", paused)
    return entered, release


async def test_a_rename_during_a_sign_in_keeps_the_new_name_and_counter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    passkeys, hub, clock = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    record = await register(passkeys, authenticator, name="Laptop")
    sign_in = await passkeys.authentication_options("alice")
    credential = authenticator.authenticate(sign_in)
    entered, release = _pause_first_get(passkeys, monkeypatch)

    signing = asyncio.create_task(passkeys.verify_authentication(credential))
    await entered.wait()
    assert await passkeys.rename("alice", record.credential_id, "Phone") is True
    release.set()
    updated = await signing

    stored = await passkeys.get(record.credential_id)
    assert stored is not None
    assert stored.name == "Phone"
    assert stored.sign_count == 1
    assert stored.last_used_at == clock.now()
    assert updated.name == "Phone"


async def test_rename_refuses_a_name_that_is_too_long_or_empty(tmp_path: Path) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    record = await register(passkeys, authenticator, name="Laptop")

    with pytest.raises(ValueError, match="1 to 100"):
        await passkeys.rename("alice", record.credential_id, "")
    with pytest.raises(ValueError, match="1 to 100"):
        await passkeys.rename("alice", record.credential_id, "x" * 101)
    stored = await passkeys.get(record.credential_id)
    assert stored is not None
    assert stored.name == "Laptop"


async def test_rename_refuses_a_passkey_of_a_removed_person_whose_handle_was_taken_again(
    tmp_path: Path,
) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    alice = await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    record = await register(passkeys, authenticator, name="Laptop")
    await hub.delete_record(User, alice.id)
    await add_user(hub, "alice")

    assert await passkeys.rename("alice", record.credential_id, "Phone") is False
    stored = await passkeys.get(record.credential_id)
    assert stored is not None
    assert stored.name == "Laptop"


async def test_rename_refuses_a_passkey_of_a_removed_person_whose_account_is_gone(
    tmp_path: Path,
) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    alice = await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    record = await register(passkeys, authenticator, name="Laptop")
    await hub.delete_record(User, alice.id)

    assert await passkeys.rename("alice", record.credential_id, "Phone") is False
    stored = await passkeys.get(record.credential_id)
    assert stored is not None
    assert stored.name == "Laptop"


async def test_a_sign_in_of_a_removed_passkey_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    record = await register(passkeys, authenticator, name="Laptop")
    alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
    await hub.upsert_record(
        PasswordCredential(user="alice", user_id=alice.id, hash="$argon2id$example")
    )
    sign_in = await passkeys.authentication_options("alice")
    credential = authenticator.authenticate(sign_in)
    entered, release = _pause_first_get(passkeys, monkeypatch)

    signing = asyncio.create_task(passkeys.verify_authentication(credential))
    await entered.wait()
    assert await passkeys.remove("alice", record.credential_id) is True
    release.set()

    with pytest.raises(Unauthorized):
        await signing
    assert await passkeys.get(record.credential_id) is None


async def test_a_sign_in_checked_after_another_refuses_an_older_counter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    record = await register(passkeys, authenticator, name="Laptop")
    first = await passkeys.authentication_options("alice")
    older = authenticator.authenticate(first)
    second = await passkeys.authentication_options("alice")
    newer = authenticator.authenticate(second)
    entered, release = _pause_first_get(passkeys, monkeypatch)

    signing = asyncio.create_task(passkeys.verify_authentication(older))
    await entered.wait()
    updated = await passkeys.verify_authentication(newer)
    assert updated.sign_count == 2
    release.set()

    with pytest.raises(Unauthorized, match="sign count"):
        await signing
    stored = await passkeys.get(record.credential_id)
    assert stored is not None
    assert stored.sign_count == 2


@pytest.mark.parametrize("algorithm", ["ES256", "Ed25519"])
async def test_a_wrong_origin_is_refused_on_registration_and_sign_in(
    tmp_path: Path, algorithm: Algorithm
) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(
        algorithm=algorithm,
        origin="https://hub.example.com",
        rp_id="hub.example.com",
    )
    options = await passkeys.registration_options("alice")

    with pytest.raises(Unauthorized, match="origin"):
        await passkeys.verify_registration(
            "alice", authenticator.register(options, origin="https://evil.example")
        )

    record = await register(passkeys, authenticator)
    sign_in = await passkeys.authentication_options("alice")
    with pytest.raises(Unauthorized, match="origin"):
        await passkeys.verify_authentication(
            authenticator.authenticate(sign_in, origin="https://evil.example")
        )
    assert await passkeys.get(record.credential_id) == record


async def test_a_wrong_rp_id_is_refused(tmp_path: Path) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    options = await passkeys.registration_options("alice")

    with pytest.raises(Unauthorized, match="RP"):
        await passkeys.verify_registration(
            "alice", authenticator.register(options, rp_id="evil.example")
        )

    await register(passkeys, authenticator)
    sign_in = await passkeys.authentication_options("alice")
    with pytest.raises(Unauthorized, match="RP"):
        await passkeys.verify_authentication(
            authenticator.authenticate(sign_in, rp_id="evil.example")
        )


async def test_a_signature_counter_going_backwards_is_refused(tmp_path: Path) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    record = await register(passkeys, authenticator)
    first = await passkeys.authentication_options("alice")
    updated = await passkeys.verify_authentication(authenticator.authenticate(first))
    assert updated.sign_count == 1

    second = await passkeys.authentication_options("alice")
    with pytest.raises(Unauthorized, match="sign count"):
        await passkeys.verify_authentication(authenticator.authenticate(second, sign_count=0))
    assert await passkeys.get(record.credential_id) == updated


async def test_a_challenge_works_only_once(tmp_path: Path) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    options = await passkeys.registration_options("alice")
    credential = authenticator.register(options)
    await passkeys.verify_registration("alice", credential)

    with pytest.raises(Unauthorized, match="challenge"):
        await passkeys.verify_registration("alice", credential)


async def test_sign_in_only_offers_passkeys_of_the_current_host(tmp_path: Path) -> None:
    _, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    old = SoftAuthenticator(origin="https://old.example.com", rp_id="old.example.com")
    store = MemorySecretStore(settings_for().secrets)
    old_passkeys = Passkeys(hub, settings_for("https://old.example.com"), secrets=lambda: store)
    old_record = await register(old_passkeys, old)

    moved = Passkeys(hub, settings_for("https://new.example.com"), secrets=lambda: store)
    sign_in = await moved.authentication_options("alice")
    assert len(_allow_ids(sign_in)) == 1
    fake = _allow_ids(sign_in)[0]
    assert fake != old_record.credential_id
    assert _allow_ids(await moved.authentication_options("alice")) == [fake]

    new = SoftAuthenticator(origin="https://new.example.com", rp_id="new.example.com")
    new_record = await register(moved, new)
    sign_in = await moved.authentication_options("alice")
    assert _allow_ids(sign_in) == [new_record.credential_id]
    assert old_record.rp_id == "old.example.com"
    assert new_record.rp_id == "new.example.com"


async def test_removing_the_last_way_to_sign_in_is_refused(tmp_path: Path) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    first = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    second = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    one = await register(passkeys, first, name="Laptop")
    two = await register(passkeys, second, name="Phone")

    assert await passkeys.remove("alice", one.credential_id) is True
    with pytest.raises(NotAllowed, match="way to sign in"):
        await passkeys.remove("alice", two.credential_id)
    assert await passkeys.for_user("alice") == [two]

    alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
    await hub.upsert_record(
        PasswordCredential(user="alice", user_id=alice.id, hash="$argon2id$example")
    )
    assert await passkeys.remove("alice", two.credential_id) is True
    assert await passkeys.for_user("alice") == []


async def test_a_removed_users_passkey_does_not_work_for_a_new_user_with_their_handle(
    tmp_path: Path,
) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    old = await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    record = await register(passkeys, authenticator)
    await hub.delete_record(User, old.id)
    await add_user(hub)

    options = await passkeys.authentication_options("alice")
    assert _allow_ids(options) != [record.credential_id]
    credential = authenticator.authenticate(options)
    with pytest.raises(Unauthorized, match="Unknown passkey"):
        await passkeys.verify_authentication(credential)


async def test_a_removed_users_passkey_does_not_count_for_a_new_user_with_their_handle(
    tmp_path: Path,
) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    old = await add_user(hub)
    first = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    old_record = await register(passkeys, first, name="Old")
    await hub.delete_record(User, old.id)
    await add_user(hub)
    second = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    new_record = await register(passkeys, second, name="New")

    assert await passkeys.for_user("alice") == [new_record]
    assert await passkeys.remove("alice", old_record.credential_id) is False
    with pytest.raises(NotAllowed, match="way to sign in"):
        await passkeys.remove("alice", new_record.credential_id)


async def test_unknown_or_wrong_user_credentials_are_refused(tmp_path: Path) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    await add_user(hub, "bob")
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    options = await passkeys.registration_options("alice")
    credential = authenticator.register(options)

    with pytest.raises(Unauthorized, match="challenge"):
        await passkeys.verify_registration("bob", credential)

    record = await register(passkeys, authenticator)
    sign_in = await passkeys.authentication_options("bob")
    with pytest.raises(Unauthorized):
        await passkeys.verify_authentication(authenticator.authenticate(sign_in))
    assert record.user == "alice"


async def test_two_concurrent_removals_cannot_remove_the_last_passkeys(tmp_path: Path) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    first = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    second = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    one = await register(passkeys, first, name="Laptop")
    two = await register(passkeys, second, name="Phone")
    other = Passkeys(
        hub,
        settings_for(),
        secrets=lambda: MemorySecretStore(settings_for().secrets),
    )

    outcomes = await asyncio.gather(
        passkeys.remove("alice", one.credential_id),
        other.remove("alice", two.credential_id),
        return_exceptions=True,
    )

    assert sum(outcome is True for outcome in outcomes) == 1
    assert any(isinstance(outcome, NotAllowed) for outcome in outcomes)
    assert len(await passkeys.for_user("alice")) == 1


async def test_an_unknown_handle_s_credential_has_the_same_transports_as_a_real_one(
    tmp_path: Path,
) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    await register(passkeys, authenticator)

    real = _allow_entries(await passkeys.authentication_options("alice"))
    fake = _allow_entries(await passkeys.authentication_options("ghost"))

    assert real[0].get("transports") == ["internal"]
    assert fake[0].get("transports") == real[0].get("transports")


async def test_made_up_credential_is_stable_across_restarts(tmp_path: Path) -> None:
    store = MemorySecretStore(settings_for().secrets)
    passkeys, hub, _ = await make_passkeys(tmp_path, secrets=store)
    before = _allow_ids(await passkeys.authentication_options("alice"))

    restarted = Passkeys(hub, settings_for(), clock=FakeClock(), secrets=lambda: store)
    after = _allow_ids(await restarted.authentication_options("alice"))

    assert after == before


@pytest.mark.parametrize("error", [SecretStoreError, ConfigError])
@pytest.mark.parametrize("fail", ["get", "set"])
async def test_secret_store_failure_does_not_distinguish_real_and_unknown_names(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    fail: str,
    error: type[Exception],
) -> None:
    store = BrokenStore(settings_for().secrets, fail=fail, error=error)
    passkeys, hub, _ = await make_passkeys(tmp_path, secrets=store)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    await register(passkeys, authenticator)

    with caplog.at_level(logging.WARNING, logger="udl.auth.passkeys"):
        real = await passkeys.authentication_options("alice")
        fake = await passkeys.authentication_options("ghost")

    assert set(real) == set(fake)
    real_entry = _allow_entries(real)[0]
    fake_entry = _allow_entries(fake)[0]
    assert set(real_entry) == set(fake_entry) == {"id", "type", "transports"}
    assert real_entry["transports"] == fake_entry["transports"] == ["internal"]
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "store unavailable" in caplog.text

    store.fail = ""
    await passkeys.authentication_options("ghost")
    assert len(await store.list()) == 1


async def test_unknown_or_passkeyless_handles_get_a_stable_made_up_credential(
    tmp_path: Path,
) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)

    unknown_alice = await passkeys.authentication_options("alice")
    unknown_bob = await passkeys.authentication_options("bob")
    await add_user(hub, "alice")
    no_keys_alice = await passkeys.authentication_options("alice")

    assert len(_allow_ids(unknown_alice)) == 1
    assert _allow_ids(unknown_alice) == _allow_ids(no_keys_alice)
    assert _allow_ids(unknown_alice) != _allow_ids(unknown_bob)


@pytest.mark.parametrize("status", [UserStatus.DISABLED, UserStatus.LOCKED, UserStatus.INVITED])
async def test_only_an_active_user_may_register(tmp_path: Path, status: UserStatus) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    user = await add_user(hub)

    await hub.upsert_record(user.model_copy(update={"status": status}))

    with pytest.raises(NotAllowed, match="active user"):
        await passkeys.registration_options("alice")


async def test_registration_refuses_a_user_who_became_inactive(tmp_path: Path) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    user = await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    options = await passkeys.registration_options("alice")
    credential = authenticator.register(options)

    await hub.upsert_record(user.model_copy(update={"status": UserStatus.DISABLED}))

    with pytest.raises(NotAllowed, match="active user"):
        await passkeys.verify_registration("alice", credential)


@pytest.mark.parametrize("status", [UserStatus.DISABLED, UserStatus.LOCKED, UserStatus.INVITED])
async def test_only_an_active_user_may_sign_in(tmp_path: Path, status: UserStatus) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    user = await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    record = await register(passkeys, authenticator)

    await hub.upsert_record(user.model_copy(update={"status": status}))
    options = await passkeys.authentication_options("alice")

    with pytest.raises(NotAllowed, match="active user"):
        await passkeys.verify_authentication(authenticator.authenticate(options))
    assert await passkeys.get(record.credential_id) == record


async def test_a_disabled_users_passkey_is_refused_before_verifying(tmp_path: Path) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    user = await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    record = await register(passkeys, authenticator)

    await hub.upsert_record(user.model_copy(update={"status": UserStatus.DISABLED}))

    with pytest.raises(NotAllowed, match="active user"):
        await passkeys.verify_authentication({"id": record.credential_id})


async def test_a_plain_member_may_sign_in_with_a_passkey(tmp_path: Path) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub, hub_admin=False)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    record = await register(passkeys, authenticator)
    options = await passkeys.authentication_options("alice")

    updated = await passkeys.verify_authentication(authenticator.authenticate(options))
    assert updated.sign_count >= 1
    assert updated.id == record.id


async def test_a_client_s_oldest_sign_in_challenge_is_evicted_past_the_client_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("udl.auth.passkeys.MAX_CLIENT_CHALLENGES", 2)
    monkeypatch.setattr("udl.auth.passkeys.MAX_CHALLENGES", 10)
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    await register(passkeys, authenticator)

    oldest = await passkeys.authentication_options("alice", client="203.0.113.1")
    middle = await passkeys.authentication_options("alice", client="203.0.113.1")
    newest = await passkeys.authentication_options("alice", client="203.0.113.1")

    with pytest.raises(Unauthorized, match="challenge"):
        await passkeys.verify_authentication(authenticator.authenticate(oldest))
    await passkeys.verify_authentication(authenticator.authenticate(middle))
    updated = await passkeys.verify_authentication(authenticator.authenticate(newest))
    assert updated.sign_count >= 1


async def test_a_flood_from_one_address_leaves_another_client_s_and_registration_working(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("udl.auth.passkeys.MAX_CLIENT_CHALLENGES", 2)
    monkeypatch.setattr("udl.auth.passkeys.MAX_CHALLENGES", 100)
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    await register(passkeys, authenticator)
    registration = await passkeys.registration_options("alice")
    other = await passkeys.authentication_options("alice", client="198.51.100.1")
    for _ in range(10):
        await passkeys.authentication_options("alice", client="203.0.113.1")

    await passkeys.verify_authentication(authenticator.authenticate(other))
    fresh = SoftAuthenticator(
        origin="https://hub.example.com",
        rp_id="hub.example.com",
        credential_id=b"a different credential",
    )
    record = await passkeys.verify_registration(
        "alice", fresh.register(registration), name="Second"
    )
    assert record.name == "Second"


async def test_registration_has_one_pending_challenge_per_user(tmp_path: Path) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    first = await passkeys.registration_options("alice")
    second = await passkeys.registration_options("alice")

    with pytest.raises(Unauthorized, match="challenge"):
        await passkeys.verify_registration("alice", authenticator.register(first))
    record = await passkeys.verify_registration(
        "alice", authenticator.register(second), name="Laptop"
    )
    assert record.name == "Laptop"


async def test_a_full_sign_in_pool_evicts_and_recovers_after_five_minutes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("udl.auth.passkeys.MAX_CHALLENGES", 2)
    monkeypatch.setattr("udl.auth.passkeys.MAX_CLIENT_CHALLENGES", 2)
    passkeys, hub, clock = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    await register(passkeys, authenticator)

    first = await passkeys.authentication_options("alice", client="203.0.113.1")
    await passkeys.authentication_options("alice", client="198.51.100.1")
    third = await passkeys.authentication_options("alice", client="192.0.2.1")
    with pytest.raises(Unauthorized, match="challenge"):
        await passkeys.verify_authentication(authenticator.authenticate(first))
    await passkeys.verify_authentication(authenticator.authenticate(third))
    await clock.advance(CHALLENGE_LIFETIME)
    recovered = await passkeys.authentication_options("alice", client="192.0.2.1")
    assert _allow_ids(recovered)


async def test_a_tie_for_the_busiest_address_evicts_the_oldest_challenge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("udl.auth.passkeys.MAX_CHALLENGES", 2)
    monkeypatch.setattr("udl.auth.passkeys.MAX_CLIENT_CHALLENGES", 2)
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    await register(passkeys, authenticator)

    oldest = await passkeys.authentication_options("alice", client="203.0.113.1")
    other = await passkeys.authentication_options("alice", client="198.51.100.1")
    newest = await passkeys.authentication_options("alice", client="192.0.2.1")
    with pytest.raises(Unauthorized, match="challenge"):
        await passkeys.verify_authentication(authenticator.authenticate(oldest))
    await passkeys.verify_authentication(authenticator.authenticate(other))
    await passkeys.verify_authentication(authenticator.authenticate(newest))


async def test_ipv6_clients_in_the_same_64_share_a_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("udl.auth.passkeys.MAX_CLIENT_CHALLENGES", 1)
    monkeypatch.setattr("udl.auth.passkeys.MAX_CHALLENGES", 10)
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    await register(passkeys, authenticator)

    first = await passkeys.authentication_options("alice", client="2001:db8:0:1::1")
    same_64 = await passkeys.authentication_options("alice", client="2001:db8:0:1::2")
    other_64 = await passkeys.authentication_options("alice", client="2001:db8:0:2::1")
    with pytest.raises(Unauthorized, match="challenge"):
        await passkeys.verify_authentication(authenticator.authenticate(first))
    await passkeys.verify_authentication(authenticator.authenticate(same_64))
    await passkeys.verify_authentication(authenticator.authenticate(other_64))


async def test_a_stale_passkey_from_another_rp_does_not_count_as_a_way_to_sign_in(
    tmp_path: Path,
) -> None:
    _, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    store = MemorySecretStore(settings_for().secrets)
    old = SoftAuthenticator(origin="https://old.example.com", rp_id="old.example.com")
    old_passkeys = Passkeys(hub, settings_for("https://old.example.com"), secrets=lambda: store)
    await register(old_passkeys, old)
    new = SoftAuthenticator(origin="https://new.example.com", rp_id="new.example.com")
    new_passkeys = Passkeys(hub, settings_for("https://new.example.com"), secrets=lambda: store)
    current = await register(new_passkeys, new)

    with pytest.raises(NotAllowed, match="way to sign in"):
        await new_passkeys.remove("alice", current.credential_id)
    assert await new_passkeys.get(current.credential_id) == current


async def test_a_passkey_name_and_sizes_are_bounded(tmp_path: Path) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub)
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    options = await passkeys.registration_options("alice")
    with pytest.raises(ValueError, match="name"):
        await passkeys.verify_registration("alice", authenticator.register(options), name="x" * 101)
    options = await passkeys.registration_options("alice")
    with pytest.raises(ValueError, match="name"):
        await passkeys.verify_registration("alice", authenticator.register(options), name="")

    big = SoftAuthenticator(
        origin="https://hub.example.com",
        rp_id="hub.example.com",
        credential_id=b"x" * 1024,
    )
    options = await passkeys.registration_options("alice")
    with pytest.raises(ValueError, match="credential ID"):
        await passkeys.verify_registration("alice", big.register(options), name="Laptop")

    with pytest.raises(ValidationError):
        PasskeyCredential(
            user="alice",
            user_id=UUID("00000000-0000-0000-0000-000000000001"),
            credential_id="AQIDBA",
            public_key="x" * 4097,
            rp_id="hub.example.com",
        )
    with pytest.raises(ValidationError):
        PasskeyCredential(
            user="alice",
            user_id=UUID("00000000-0000-0000-0000-000000000001"),
            credential_id="AQIDBA",
            public_key="oWJhZ2Vjb2Rl",
            transports=[f"t{i}" for i in range(17)],
            rp_id="hub.example.com",
        )


async def test_a_passkey_added_by_an_admin_is_written_with_its_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    bob = await add_user(hub, "bob")
    authenticator = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    batches: list[list[Record]] = []
    original = hub.upsert_records

    async def spy(records: list[Record]) -> list[Record]:
        batches.append(list(records))
        return await original(records)

    monkeypatch.setattr(hub, "upsert_records", spy)
    admin = Principal(kind=PrincipalKind.USER, name="admin", user_id=UUID(int=99))
    token = current_principal.set(admin)
    try:
        options = await passkeys.registration_options("bob")
        await passkeys.verify_registration("bob", authenticator.register(options), name="Laptop")
    finally:
        current_principal.reset(token)

    assert len(batches) == 1
    assert any(isinstance(record, PasskeyCredential) for record in batches[0])
    notices = [record for record in batches[0] if isinstance(record, AccessNotice)]
    assert len(notices) == 1
    assert notices[0].user_id == bob.id
    assert notices[0].what is AccessNoticeKind.PASSKEY_ADDED
    assert notices[0].by == "admin"


async def test_a_passkey_removed_by_an_admin_writes_its_notice(tmp_path: Path) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    bob = await add_user(hub, "bob")
    first = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    second = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    stored = await register(passkeys, first, user="bob")
    await register(passkeys, second, user="bob")
    admin = Principal(kind=PrincipalKind.USER, name="admin", user_id=UUID(int=99))
    token = current_principal.set(admin)
    try:
        assert await passkeys.remove("bob", stored.credential_id) is True
    finally:
        current_principal.reset(token)
    notices = await hub.list_records(AccessNotice, RecordQuery(where={"user_id": bob.id}))
    removed = [notice for notice in notices if notice.what is AccessNoticeKind.PASSKEY_REMOVED]
    assert len(removed) == 1
    assert removed[0].by == "admin"


async def test_a_notice_that_cannot_be_written_does_not_undo_a_passkey_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    passkeys, hub, _ = await make_passkeys(tmp_path)
    await add_user(hub, "bob")
    first = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    second = SoftAuthenticator(origin="https://hub.example.com", rp_id="hub.example.com")
    stored = await register(passkeys, first, user="bob")
    await register(passkeys, second, user="bob")
    original = hub.upsert_record

    async def fail_notice(record: Record) -> Record:
        if isinstance(record, AccessNotice):
            raise RuntimeError("disk full")
        return await original(record)

    monkeypatch.setattr(hub, "upsert_record", fail_notice)
    admin = Principal(kind=PrincipalKind.USER, name="admin", user_id=UUID(int=99))
    token = current_principal.set(admin)
    try:
        with caplog.at_level(logging.ERROR):
            removed = await passkeys.remove("bob", stored.credential_id)
    finally:
        current_principal.reset(token)
    assert removed is True
    assert await passkeys.get(stored.credential_id) is None
    assert "notice" in caplog.text.lower()
