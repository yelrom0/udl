"""
-------------------
- test_passkeys.py -
-------------------

The passkey routes (32.3): a signed-in caller registers a passkey for a user, and a browser
signs in with one — the sign-in verify answers with the session cookie the shell already
knows. Challenges are one-use, another origin is refused, and a standalone node has no hub
passkey routes.
"""

# System Imports
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

# Package Imports
import httpx
import pytest
from pydantic import SecretStr

# Local Imports
from support.api import BASE_URL
from support.clock import FakeClock
from support.interfaces import Harness
from support.webauthn import SoftAuthenticator
from udl.config import APISettings, SecretsSettings, WebSettings
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import ConfigError, SecretStoreError
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.interfaces.web.sessions import SESSION_COOKIE
from udl.people.records import PasskeyCredential, User, UserStatus
from udl.plugins.secrets.base import SecretRef, SecretStore
from udl.plugins.secrets.memory import MemorySecretStore

KEY = "s3cret"
HEADERS = {"X-API-Key": KEY}
ORIGIN = "http://localhost:8765"


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "public_url": ORIGIN,
        }
    )


def authenticator() -> SoftAuthenticator:
    return SoftAuthenticator(origin=ORIGIN, rp_id="localhost")


@asynccontextmanager
async def hub_client(
    tmp_path: Path,
    *,
    secrets: SecretStore | None = None,
    clock: FakeClock | None = None,
) -> AsyncGenerator[tuple[httpx.AsyncClient, DBManager]]:
    harness = Harness(
        tmp_path,
        clock=clock,
        api=APISettings(api_key=SecretStr(KEY)),
        hub=hub_settings(),
        web=WebSettings(enabled=True),
    )
    if secrets is not None:
        harness.secrets = secrets
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        hub = app.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="default"))
        await hub.upsert_record(User(handle="alice", status=UserStatus.ACTIVE, hub_admin=True))
        yield client, hub


async def register(
    client: httpx.AsyncClient,
    authenticator: SoftAuthenticator,
    *,
    user: str = "alice",
    name: str = "Laptop",
) -> httpx.Response:
    options = await client.post(
        "/auth/passkeys/register/options", json={"user": user}, headers=HEADERS
    )
    assert options.status_code == 200, options.text
    credential = authenticator.register(options.json())
    return await client.post(
        "/auth/passkeys/register/verify",
        json={"user": user, "credential": credential, "name": name},
        headers=HEADERS,
    )


def session_cookie(answer: httpx.Response) -> str:
    for header in answer.headers.get_list("set-cookie"):
        if header.startswith(f"{SESSION_COOKIE}="):
            return header.split(";", 1)[0].split("=", 1)[1]
    raise AssertionError(f"no {SESSION_COOKIE} cookie in {answer.headers.get_list('set-cookie')}")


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


async def test_registration_needs_a_signed_in_caller(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _):
        anonymous = await client.post("/auth/passkeys/register/options", json={"user": "alice"})
        wrong = await client.post(
            "/auth/passkeys/register/options",
            json={"user": "alice"},
            headers={"X-API-Key": "wrong"},
        )
        signed_in = await client.post(
            "/auth/passkeys/register/options", json={"user": "alice"}, headers=HEADERS
        )

    assert anonymous.status_code == 401
    assert wrong.status_code == 401
    assert signed_in.status_code == 200
    assert signed_in.json()["rp"]["id"] == "localhost"


async def test_registration_verifies_and_stores_a_passkey(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub):
        answer = await register(client, authenticator())
        stored = await hub.list_records(PasskeyCredential, RecordQuery(where={"user": "alice"}))

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["user"] == "alice"
    assert body["name"] == "Laptop"
    assert body["rp_id"] == "localhost"
    assert body["sign_count"] == 0
    assert [record.credential_id for record in stored] == [body["credential_id"]]


async def test_registration_rejects_a_bad_body_and_an_unknown_user(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _):
        missing_user = await client.post(
            "/auth/passkeys/register/options", json={}, headers=HEADERS
        )
        unknown = await client.post(
            "/auth/passkeys/register/options", json={"user": "nobody"}, headers=HEADERS
        )

    assert missing_user.status_code == 400
    assert unknown.status_code == 401


async def test_sign_in_options_and_verify_sign_in_with_a_passkey(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, _):
        registered = await register(client, auth)
        assert registered.status_code == 200, registered.text
        record = registered.json()

        options = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})
        assert options.status_code == 200, options.text
        assert [item["id"] for item in options.json()["allowCredentials"]] == [
            record["credential_id"]
        ]

        answer = await client.post(
            "/auth/passkeys/sign-in/verify",
            json={"credential": auth.authenticate(options.json())},
        )
        assert answer.status_code == 200, answer.text
        token = session_cookie(answer)
        client.cookies.set(SESSION_COOKIE, token)
        sites = await client.get("/sites")

    assert answer.json()["sign_count"] == 1
    assert sites.status_code == 200


async def test_passkey_sign_in_without_people_sessions_refuses_before_spending_the_challenge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = authenticator()

    def no_person_sessions(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("udl.interfaces.api.app.PersonSessions", no_person_sessions)
    harness = Harness(
        tmp_path,
        api=APISettings(api_key=SecretStr(KEY)),
        hub=hub_settings(),
        web=WebSettings(enabled=True),
    )
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        hub = app.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="default"))
        await hub.upsert_record(User(handle="alice", status=UserStatus.ACTIVE, hub_admin=True))
        registered = await register(client, auth)
        assert registered.status_code == 200, registered.text
        options = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})
        assert options.status_code == 200, options.text
        passkeys = app.state.passkeys
        challenges_before = len(passkeys._sign_in)
        credential = auth.authenticate(options.json())
        before = (await hub.list_records(PasskeyCredential, RecordQuery(where={"user": "alice"})))[
            0
        ]
        refused = await client.post(
            "/auth/passkeys/sign-in/verify",
            json={"credential": credential},
        )
        after = (await hub.list_records(PasskeyCredential, RecordQuery(where={"user": "alice"})))[0]
        challenges_after = len(passkeys._sign_in)

    assert refused.status_code == 403, refused.text
    assert "no people sessions" in refused.text.lower()
    assert challenges_before == 1
    assert challenges_after == 1
    assert after.sign_count == before.sign_count


async def test_sign_in_without_a_user_offers_any_passkey(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, _):
        await register(client, auth)
        options = await client.post("/auth/passkeys/sign-in/options", json={})

        assert options.status_code == 200
        assert options.json()["allowCredentials"] == []

        answer = await client.post(
            "/auth/passkeys/sign-in/verify",
            json={"credential": auth.authenticate(options.json())},
        )

    assert answer.status_code == 200, answer.text


async def test_sign_in_refuses_another_origin(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, _):
        await register(client, auth)
        options = await client.post(
            "/auth/passkeys/sign-in/options",
            json={"user": "alice"},
            headers={"Origin": "https://evil.example"},
        )
        good = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})
        answer = await client.post(
            "/auth/passkeys/sign-in/verify",
            json={"credential": auth.authenticate(good.json())},
            headers={"Origin": "https://evil.example"},
        )

    assert options.status_code == 403
    assert answer.status_code == 403
    assert "set-cookie" not in answer.headers


async def test_a_wrong_passkey_sets_no_session(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, _):
        await register(client, auth)
        options = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})
        stranger = SoftAuthenticator(origin=ORIGIN, rp_id="localhost")
        answer = await client.post(
            "/auth/passkeys/sign-in/verify",
            json={"credential": stranger.authenticate(options.json())},
        )

    assert answer.status_code == 401
    assert "set-cookie" not in answer.headers


async def test_a_standalone_node_has_no_passkey_routes(tmp_path: Path) -> None:
    harness = Harness(
        tmp_path,
        api=APISettings(api_key=SecretStr(KEY)),
        web=WebSettings(enabled=True),
    )
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        answer = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})

    assert answer.status_code == 404


async def test_a_plain_member_signs_in_with_a_passkey_but_is_closed_by_default(
    tmp_path: Path,
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub):
        await hub.upsert_record(User(handle="bob", status=UserStatus.ACTIVE, hub_admin=False))
        registered = await register(client, auth, user="bob")
        assert registered.status_code == 200, registered.text

        options = await client.post("/auth/passkeys/sign-in/options", json={"user": "bob"})
        answer = await client.post(
            "/auth/passkeys/sign-in/verify",
            json={"credential": auth.authenticate(options.json())},
        )
        assert answer.status_code == 200, answer.text
        client.cookies.set(SESSION_COOKIE, session_cookie(answer))
        account = await client.get("/auth/account")
        sites = await client.get("/sites")

    assert account.status_code == 200, account.text
    assert account.json()["user"]["handle"] == "bob"
    assert sites.status_code == 403


async def test_a_disabled_user_gets_no_session_from_a_passkey(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub):
        registered = await register(client, auth)
        assert registered.status_code == 200, registered.text
        alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        await hub.upsert_record(alice.model_copy(update={"status": UserStatus.DISABLED}))

        options = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})
        answer = await client.post(
            "/auth/passkeys/sign-in/verify",
            json={"credential": auth.authenticate(options.json())},
        )

    assert answer.status_code == 403
    assert "active user" in answer.text
    assert "set-cookie" not in answer.headers


async def test_an_inactive_user_cannot_register_a_passkey(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub):
        await hub.upsert_record(User(handle="bob", status=UserStatus.DISABLED, hub_admin=True))
        answer = await client.post(
            "/auth/passkeys/register/options", json={"user": "bob"}, headers=HEADERS
        )

    assert answer.status_code == 403
    assert "active user" in answer.text


@pytest.mark.parametrize("error", [SecretStoreError, ConfigError])
@pytest.mark.parametrize("fail", ["get", "set"])
async def test_secret_store_failure_answers_real_and_unknown_names_alike(
    tmp_path: Path,
    fail: str,
    error: type[Exception],
) -> None:
    store = BrokenStore(SecretsSettings(), fail=fail, error=error)
    auth = authenticator()
    async with hub_client(tmp_path, secrets=store) as (client, _):
        registered = await register(client, auth)
        assert registered.status_code == 200, registered.text
        real = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})
        fake = await client.post("/auth/passkeys/sign-in/options", json={"user": "ghost"})

    assert real.status_code == fake.status_code == 200
    assert set(real.json()) == set(fake.json())
    real_entry = real.json()["allowCredentials"][0]
    fake_entry = fake.json()["allowCredentials"][0]
    assert set(real_entry) == set(fake_entry)
    assert real_entry["transports"] == fake_entry["transports"] == ["internal"]


async def test_a_too_long_or_empty_passkey_name_is_a_400(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, _):
        too_long = await register(client, auth, name="x" * 101)
        empty = await register(client, auth, name="")

    assert too_long.status_code == 400
    assert empty.status_code == 400


async def test_a_too_long_credential_id_is_a_400(tmp_path: Path) -> None:
    auth = SoftAuthenticator(origin=ORIGIN, rp_id="localhost", credential_id=b"x" * 1024)
    async with hub_client(tmp_path) as (client, _):
        answer = await register(client, auth)

    assert answer.status_code == 400


async def test_a_full_sign_in_challenge_pool_answers_429_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("udl.auth.passkeys.MAX_CHALLENGES", 2)
    monkeypatch.setattr("udl.auth.passkeys.MAX_CLIENT_CHALLENGES", 2)
    clock = FakeClock()
    async with hub_client(tmp_path, clock=clock) as (client, _):
        await register(client, authenticator())
        first = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})
        second = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})
        refused = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})
        await clock.advance(timedelta(minutes=5))
        recovered = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})

    assert first.status_code == second.status_code == 200
    assert refused.status_code == 429
    assert recovered.status_code == 200
