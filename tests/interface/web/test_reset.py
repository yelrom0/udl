"""
-----------------
- test_reset.py -
-----------------

A hub admin gives a person a new way in (32.16): a one-use link that replaces their
password, second factor and passkeys and ends every old session, token and grant. The
link follows its sender's rights, lasts 24 hours, and every dead link gives the same answer.
"""

# System Imports
import asyncio
import base64
import hashlib
import secrets
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from uuid import UUID

# Package Imports
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

# Local Imports
from support.api import BASE_URL
from support.clock import FakeClock
from support.interfaces import Harness
from support.webauthn import SoftAuthenticator
from udl.auth.passwords import hash_password
from udl.auth.recovery import hash_recovery_code
from udl.auth.totp import totp
from udl.config import APISettings, WebSettings
from udl.db.manager import DBManager
from udl.db.records import Record, RecordQuery
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.interfaces.web.sessions import CSRF_HEADER, CSRF_VALUE, SESSION_COOKIE
from udl.people.records import (
    AccessToken,
    Membership,
    OAuthGrant,
    PasskeyCredential,
    PasswordCredential,
    PersonSession,
    Role,
    SignInReset,
    TotpCredential,
    User,
    UserStatus,
)
from udl.plugins.secrets.base import SecretRef

KEY = "s3cret"
HEADERS = {"X-API-Key": KEY}
ORIGIN = "http://localhost:8765"
PASSWORD = "correct horse battery staple"  # noqa: S105
NEW_PASSWORD = "a brand new password"  # noqa: S105
SECRET = "JBSWY3DPEHPK3PXP"  # noqa: S105
RECOVERY = "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE"
TOTP_REF = SecretRef.of("hub", "auth", "alice", "totp")


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "public_url": ORIGIN,
            "auth": {"max_failures": 10, "lockout": "15m"},
        }
    )


def authenticator() -> SoftAuthenticator:
    return SoftAuthenticator(origin=ORIGIN, rp_id="localhost")


async def add_user(
    hub: DBManager,
    harness: Harness,
    *,
    handle: str = "alice",
    hub_admin: bool = True,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    user = await hub.upsert_record(
        User(
            handle=handle,
            display_name=handle.title(),
            email=f"{handle}@example.com",
            status=status,
            hub_admin=hub_admin,
        )
    )
    await hub.upsert_record(
        PasswordCredential(user=handle, user_id=user.id, hash=hash_password(PASSWORD))
    )
    ref = SecretRef.of("hub", "auth", handle, "totp")
    await harness.secrets.set(ref, SecretStr(SECRET))
    await hub.upsert_record(
        TotpCredential(
            user=handle,
            user_id=user.id,
            secret=ref,
            confirmed=True,
            recovery_hashes=[hash_recovery_code(RECOVERY)],
        )
    )
    return user


@asynccontextmanager
async def hub_client(
    tmp_path: Path,
) -> AsyncGenerator[tuple[httpx.AsyncClient, DBManager, Harness, FakeClock, FastAPI]]:
    clock = FakeClock()
    harness = Harness(
        tmp_path,
        clock=clock,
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
        await add_user(hub, harness)
        await hub.upsert_record(Membership(user="alice", workspace="default", role=Role.OWNER))
        yield client, hub, harness, clock, app


def session_cookie(answer: httpx.Response) -> str:
    for header in answer.headers.get_list("set-cookie"):
        if header.startswith(f"{SESSION_COOKIE}="):
            return header.split(";", 1)[0].split("=", 1)[1]
    raise AssertionError(f"no {SESSION_COOKIE} cookie in {answer.headers.get_list('set-cookie')}")


async def sign_in(
    client: httpx.AsyncClient,
    clock: FakeClock,
    *,
    user: str = "alice",
    password: str = PASSWORD,
    secret: str = SECRET,
    code: str | None = None,
) -> httpx.Response:
    await clock.advance(timedelta(seconds=30))
    given_code = code if code is not None else totp(secret, at=clock.now())
    return await client.post(
        "/auth/sign-in",
        json={"user": user, "password": password, "code": given_code},
    )


def write_headers(cookie: str) -> dict[str, str]:
    return {
        "Cookie": f"{SESSION_COOKIE}={cookie}",
        CSRF_HEADER: CSRF_VALUE,
        "Origin": ORIGIN,
    }


def token_of(link: str) -> str:
    assert "#" in link
    return link.split("#", 1)[1]


async def make_reset(client: httpx.AsyncClient, user: str = "alice") -> str:
    client.cookies.clear()
    answer = await client.post(f"/hub/users/{user}/reset-sign-in", headers=HEADERS)
    assert answer.status_code == 201, answer.text
    body = answer.json()
    assert body["user"] == user
    assert "token" not in answer.text
    return token_of(body["link"])


async def test_a_reset_link_changes_password_and_second_factor_and_ends_old_ways(
    tmp_path: Path,
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        registered = await client.post(
            "/auth/passkeys/register/options", json={"user": "alice"}, headers=HEADERS
        )
        assert registered.status_code == 200, registered.text
        credential = auth.register(registered.json())
        verified = await client.post(
            "/auth/passkeys/register/verify",
            json={"user": "alice", "credential": credential, "name": "Laptop"},
            headers=HEADERS,
        )
        assert verified.status_code == 200, verified.text
        old_passkey_id = verified.json()["credential_id"]

        old_answer = await sign_in(client, clock)
        assert old_answer.status_code == 200, old_answer.text
        old_cookie = session_cookie(old_answer)
        created_token = await client.post(
            "/auth/account/tokens",
            json={"name": "laptop", "scopes": ["read"], "workspaces": ["default"]},
            headers=write_headers(old_cookie),
        )
        assert created_token.status_code == 201, created_token.text
        old_token = created_token.json()["token"]
        alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        now = clock.now()
        await hub.upsert_record(
            OAuthGrant(
                user_id=alice.id,
                client_id="https://client.example/oauth/client.json",
                workspace="default",
                scopes=["read"],
                resource=f"{ORIGIN}/w/default/mcp",
                access_hash=hashlib.sha256(b"old-access").hexdigest(),
                access_expires_at=now + timedelta(hours=1),
                refresh_hash=hashlib.sha256(b"old-refresh").hexdigest(),
                refresh_expires_at=now + timedelta(days=30),
                family_hash=hashlib.sha256(b"old-family").hexdigest(),
            )
        )

        token = await make_reset(client)
        # (Making a link does not lock the person out.)
        still_in = await sign_in(client, clock)
        assert still_in.status_code == 200, still_in.text

        lookup = await client.post("/auth/reset/lookup", json={"token": token})
        assert lookup.status_code == 200, lookup.text
        assert lookup.json()["user"] == "alice"
        assert lookup.json()["display_name"] == "Alice"
        assert token not in lookup.text

        options = await client.post("/auth/reset/password/options", json={"token": token})
        assert options.status_code == 200, options.text
        new_secret = options.json()["secret"]
        assert len(new_secret) >= 16

        await clock.advance(timedelta(seconds=30))
        wrong = await client.post(
            "/auth/reset/password/accept",
            json={
                "token": token,
                "password": "a brand new password",
                "code": "000000",
            },
        )
        assert wrong.status_code == 401
        # (A failed acceptance leaves the old ways in place and the link alive.)
        old_still = await sign_in(client, clock)
        assert old_still.status_code == 200, old_still.text

        old_session_ids = {
            one.id
            for one in await hub.list_records(PersonSession, RecordQuery(where={"user": "alice"}))
        }
        await clock.advance(timedelta(seconds=30))
        accepted = await client.post(
            "/auth/reset/password/accept",
            json={
                "token": token,
                "password": "a brand new password",
                "code": totp(new_secret, at=clock.now()),
            },
        )
        assert accepted.status_code == 200, accepted.text
        body = accepted.json()
        assert body["user"] == "alice"
        assert len(body["recovery_codes"]) == 10
        assert "token" not in accepted.text
        new_cookie = session_cookie(accepted)
        account = await client.get("/auth/account", headers=write_headers(new_cookie))
        assert account.status_code == 200, account.text
        assert account.json()["passkeys"] == []

        old_cookie_after = await client.get("/auth/account", headers=write_headers(old_cookie))
        assert old_cookie_after.status_code == 401
        old_token_after = await client.get(
            "/status", headers={"Authorization": f"Bearer {old_token}"}
        )
        assert old_token_after.status_code == 401
        old_password = await sign_in(client, clock, password=PASSWORD)
        assert old_password.status_code == 401
        old_totp = await sign_in(client, clock, password=NEW_PASSWORD, secret=SECRET)
        assert old_totp.status_code == 401
        old_recovery = await sign_in(
            client,
            clock,
            password=NEW_PASSWORD,
            code=RECOVERY,
        )
        assert old_recovery.status_code == 401

        new_way = await sign_in(client, clock, password=NEW_PASSWORD, secret=new_secret)
        assert new_way.status_code == 200, new_way.text
        new_recovery = await sign_in(
            client,
            clock,
            password=NEW_PASSWORD,
            code=body["recovery_codes"][0],
        )
        assert new_recovery.status_code == 200, new_recovery.text

        reused = await client.post("/auth/reset/lookup", json={"token": token})
        assert reused.status_code == 404
        reused_options = await client.post("/auth/reset/password/options", json={"token": token})
        assert reused_options.status_code == 404

        assert await hub.list_records(PasskeyCredential, RecordQuery()) == []
        remaining_sessions = await hub.list_records(
            PersonSession, RecordQuery(where={"user": "alice"})
        )
        assert remaining_sessions != []
        assert not (old_session_ids & {one.id for one in remaining_sessions})
        tokens = await hub.list_records(AccessToken, RecordQuery(where={"user_id": alice.id}))
        assert tokens == []
        assert await hub.list_records(OAuthGrant, RecordQuery(where={"user_id": alice.id})) == []
        passwords = await hub.list_records(
            PasswordCredential, RecordQuery(where={"user_id": alice.id})
        )
        assert len(passwords) == 1
        totps = await hub.list_records(TotpCredential, RecordQuery(where={"user_id": alice.id}))
        assert len(totps) == 1
        assert totps[0].secret != TOTP_REF
        assert await harness.secrets.get(TOTP_REF) is None
        resets = await hub.list_records(SignInReset, RecordQuery(where={"user": "alice"}))
        assert resets == []
        assert old_passkey_id not in {
            one.credential_id for one in await hub.list_records(PasskeyCredential, RecordQuery())
        }


async def test_a_reset_link_sets_a_passkey_and_removes_the_old_ways(tmp_path: Path) -> None:
    old_auth = authenticator()
    new_auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        registered = await client.post(
            "/auth/passkeys/register/options", json={"user": "alice"}, headers=HEADERS
        )
        old_credential = old_auth.register(registered.json())
        verified = await client.post(
            "/auth/passkeys/register/verify",
            json={"user": "alice", "credential": old_credential, "name": "Old laptop"},
            headers=HEADERS,
        )
        assert verified.status_code == 200, verified.text
        old_answer = await sign_in(client, clock)
        old_cookie = session_cookie(old_answer)
        token = await make_reset(client)

        options = await client.post("/auth/reset/passkey/options", json={"token": token})
        assert options.status_code == 200, options.text
        assert options.json()["user"] == "alice"
        credential = new_auth.register(options.json()["options"])
        accepted = await client.post(
            "/auth/reset/passkey/verify",
            json={"token": token, "credential": credential, "name": "New laptop"},
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json() == {"user": "alice"}
        new_cookie = session_cookie(accepted)
        account = await client.get("/auth/account", headers=write_headers(new_cookie))
        assert account.status_code == 200, account.text
        assert [one["name"] for one in account.json()["passkeys"]] == ["New laptop"]
        assert account.json()["has_password"] is False

        old_after = await client.get("/auth/account", headers=write_headers(old_cookie))
        assert old_after.status_code == 401
        assert (await sign_in(client, clock)).status_code == 401
        assert await hub.list_records(PasswordCredential, RecordQuery()) == []
        assert await hub.list_records(TotpCredential, RecordQuery()) == []
        assert await harness.secrets.get(TOTP_REF) is None
        passkeys = await hub.list_records(PasskeyCredential, RecordQuery())
        assert [one.name for one in passkeys] == ["New laptop"]
        reused = await client.post("/auth/reset/passkey/options", json={"token": token})
        assert reused.status_code == 404


async def test_a_reset_password_setup_expires_after_fifteen_minutes(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        token = await make_reset(client)
        options = await client.post("/auth/reset/password/options", json={"token": token})
        assert options.status_code == 200, options.text
        new_secret = options.json()["secret"]
        await clock.advance(timedelta(minutes=16))
        code = totp(new_secret, at=clock.now())
        expired = await client.post(
            "/auth/reset/password/accept",
            json={"token": token, "password": "a brand new password", "code": code},
        )
        assert expired.status_code == 404
        again = await client.post("/auth/reset/password/options", json={"token": token})
        assert again.status_code == 200, again.text


async def test_every_dead_reset_link_gives_the_same_answer(tmp_path: Path) -> None:
    answers: list[tuple[int, str]] = []
    for case in ("unknown", "used", "expired", "demoted", "disabled sender", "disabled account"):
        async with hub_client(tmp_path / case.replace(" ", "-")) as (
            client,
            hub,
            harness,
            clock,
            _app,
        ):
            alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
            if case == "unknown":
                token = "no-such-reset-token"  # noqa: S105
            elif case in ("used", "expired"):
                token = await make_reset(client)
                reset = (await hub.list_records(SignInReset, RecordQuery()))[0]
                fields = (
                    {"used": True}
                    if case == "used"
                    else {"expires_at": clock.now() - timedelta(seconds=1)}
                )
                await hub.upsert_record(reset.model_copy(update=fields))
            elif case in ("demoted", "disabled sender"):
                admin = await add_user(hub, harness, handle="admin", hub_admin=True)
                token = "admin-reset-token"  # noqa: S105
                await hub.upsert_record(
                    SignInReset(
                        user="alice",
                        user_id=alice.id,
                        token_hash=hashlib.sha256(token.encode()).hexdigest(),
                        expires_at=clock.now() + timedelta(hours=24),
                        created_by="admin",
                    )
                )
                if case == "demoted":
                    await hub.upsert_record(admin.model_copy(update={"hub_admin": False}))
                else:
                    await hub.upsert_record(
                        admin.model_copy(update={"status": UserStatus.DISABLED})
                    )
            else:
                token = await make_reset(client)
                await hub.upsert_record(alice.model_copy(update={"status": UserStatus.DISABLED}))

            lookup = await client.post("/auth/reset/lookup", json={"token": token})
            options = await client.post("/auth/reset/password/options", json={"token": token})
            passkey = await client.post("/auth/reset/passkey/options", json={"token": token})
            assert lookup.status_code == options.status_code == passkey.status_code == 404
            answers.append((lookup.status_code, lookup.text))

    assert len({text for _status, text in answers}) == 1


async def test_a_reset_link_follows_its_sender_s_rights(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        admin = await add_user(hub, harness, handle="admin", hub_admin=True)
        token = "admin-reset-token"  # noqa: S105
        await hub.upsert_record(
            SignInReset(
                user="alice",
                user_id=alice.id,
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
                expires_at=clock.now() + timedelta(hours=24),
                created_by="admin",
            )
        )
        assert (await client.post("/auth/reset/lookup", json={"token": token})).status_code == 200
        await hub.upsert_record(admin.model_copy(update={"hub_admin": False}))
        assert (await client.post("/auth/reset/lookup", json={"token": token})).status_code == 404
        await hub.upsert_record(admin.model_copy(update={"hub_admin": True}))
        assert (await client.post("/auth/reset/lookup", json={"token": token})).status_code == 200
        await hub.upsert_record(admin.model_copy(update={"status": UserStatus.DISABLED}))
        assert (await client.post("/auth/reset/lookup", json={"token": token})).status_code == 404

        # (A link the server's owner made works even when its person is the only hub admin.)
        owner_token = await make_reset(client)
        await hub.upsert_record(alice.model_copy(update={"hub_admin": True}))
        assert (
            await client.post("/auth/reset/lookup", json={"token": owner_token})
        ).status_code == 200


async def test_a_new_reset_link_replaces_the_previous_one(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, _clock, _app):
        first = await make_reset(client)
        second = await make_reset(client)
        assert (await client.post("/auth/reset/lookup", json={"token": first})).status_code == 404
        assert (await client.post("/auth/reset/lookup", json={"token": second})).status_code == 200


async def test_two_reset_accepts_at_once_use_the_link_once(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        token = await make_reset(client)
        options = await client.post("/auth/reset/password/options", json={"token": token})
        assert options.status_code == 200, options.text
        new_secret = options.json()["secret"]
        await clock.advance(timedelta(seconds=30))
        code = totp(new_secret, at=clock.now())
        first, second = await asyncio.gather(
            client.post(
                "/auth/reset/password/accept",
                json={"token": token, "password": "one new password", "code": code},
            ),
            client.post(
                "/auth/reset/password/accept",
                json={"token": token, "password": "two new password", "code": code},
            ),
        )
        assert sorted([first.status_code, second.status_code]) == [200, 404]
        alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        passwords = await hub.list_records(
            PasswordCredential, RecordQuery(where={"user_id": alice.id})
        )
        assert len(passwords) == 1


async def test_a_disabled_account_cannot_be_given_a_reset_link(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        await hub.upsert_record(alice.model_copy(update={"status": UserStatus.DISABLED}))
        refused = await client.post("/hub/users/alice/reset-sign-in", headers=HEADERS)
        assert refused.status_code == 403
        missing = await client.post("/hub/users/nobody/reset-sign-in", headers=HEADERS)
        assert missing.status_code == 404


async def test_an_oauth_code_and_device_approved_before_a_reset_do_not_work_after(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        signed = await sign_in(client, clock)
        assert signed.status_code == 200, signed.text
        cookie = session_cookie(signed)

        registered = await client.post(
            "/oauth/register",
            json={
                "client_name": "reset test app",
                "redirect_uris": [f"{ORIGIN}/ui/account"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert registered.status_code == 201, registered.text
        client_id = registered.json()["client_id"]
        verifier = secrets.token_urlsafe(48)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        start = await client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": f"{ORIGIN}/ui/account",
                "state": "reset-test",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": f"{ORIGIN}/w/default/mcp",
                "scope": "read write",
            },
        )
        assert start.status_code == 302, start.text
        request_id = start.headers["location"].split("#", 1)[1]
        answered = await client.post(
            f"/auth/oauth/requests/{request_id}",
            json={"allow": True, "workspace": "default", "scopes": ["read", "write"]},
            headers=write_headers(cookie),
        )
        assert answered.status_code == 200, answered.text
        redirect_to = str(answered.json()["redirect_to"])
        oauth_code = redirect_to.split("code=", 1)[1].split("&", 1)[0]

        device_started = await client.post(
            "/oauth/device_authorization",
            data={"client_id": "udl-cli", "scope": "read write", "name": "reset-laptop"},
        )
        assert device_started.status_code == 200, device_started.text
        device_body = device_started.json()
        device_code = device_body["device_code"]
        approved = await client.post(
            "/auth/oauth/device",
            params={"user_code": device_body["user_code"]},
            json={"allow": True, "workspace": "default", "scopes": ["read", "write"]},
            headers=write_headers(cookie),
        )
        assert approved.status_code == 200, approved.text

        token = await make_reset(client)
        options = await client.post("/auth/reset/password/options", json={"token": token})
        assert options.status_code == 200, options.text
        new_secret = options.json()["secret"]
        await clock.advance(timedelta(seconds=30))
        accepted = await client.post(
            "/auth/reset/password/accept",
            json={
                "token": token,
                "password": NEW_PASSWORD,
                "code": totp(new_secret, at=clock.now()),
            },
        )
        assert accepted.status_code == 200, accepted.text

        exchanged = await client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": oauth_code,
                "client_id": client_id,
                "redirect_uri": f"{ORIGIN}/ui/account",
                "code_verifier": verifier,
                "resource": f"{ORIGIN}/w/default/mcp",
            },
        )
        assert exchanged.status_code == 400, exchanged.text
        polled = await client.post(
            "/oauth/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": device_code,
                "client_id": "udl-cli",
            },
        )
        assert polled.status_code == 400, polled.text
        alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        assert await hub.list_records(OAuthGrant, RecordQuery(where={"user_id": alice.id})) == []


async def test_a_failed_reset_write_gives_the_link_back_and_deletes_the_new_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        token = await make_reset(client)
        options = await client.post("/auth/reset/password/options", json={"token": token})
        assert options.status_code == 200, options.text
        new_secret = options.json()["secret"]
        await clock.advance(timedelta(seconds=30))
        code = totp(new_secret, at=clock.now())
        before = set(await harness.secrets.list())

        original = hub.upsert_records
        failed = False

        async def fail_once[R: Record](records: Sequence[R]) -> list[R]:
            nonlocal failed
            if not failed:
                failed = True
                raise RuntimeError("the write failed")
            return await original(records)

        monkeypatch.setattr(hub, "upsert_records", fail_once)
        with pytest.raises(RuntimeError, match="write failed"):
            await client.post(
                "/auth/reset/password/accept",
                json={"token": token, "password": NEW_PASSWORD, "code": code},
            )
        monkeypatch.setattr(hub, "upsert_records", original)
        resets = await hub.list_records(SignInReset, RecordQuery())
        assert len(resets) == 1
        assert resets[0].used is False
        assert set(await harness.secrets.list()) == before

        accepted = await client.post(
            "/auth/reset/password/accept",
            json={"token": token, "password": NEW_PASSWORD, "code": code},
        )
        assert accepted.status_code == 200, accepted.text


async def test_a_failed_reset_cleanup_gives_the_link_back_and_keeps_the_new_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        registered = await client.post(
            "/auth/passkeys/register/options", json={"user": "alice"}, headers=HEADERS
        )
        assert registered.status_code == 200, registered.text
        verified = await client.post(
            "/auth/passkeys/register/verify",
            json={
                "user": "alice",
                "credential": auth.register(registered.json()),
                "name": "Laptop",
            },
            headers=HEADERS,
        )
        assert verified.status_code == 200, verified.text
        token = await make_reset(client)
        options = await client.post("/auth/reset/password/options", json={"token": token})
        assert options.status_code == 200, options.text
        new_secret = options.json()["secret"]
        await clock.advance(timedelta(seconds=30))
        code = totp(new_secret, at=clock.now())
        original = hub.delete_record
        failed = False

        async def fail_passkey_delete[R: Record](kind: type[R], record_id: UUID) -> bool:
            nonlocal failed
            if kind is PasskeyCredential and not failed:
                failed = True
                raise RuntimeError("passkey delete failed")
            return await original(kind, record_id)

        monkeypatch.setattr(hub, "delete_record", fail_passkey_delete)
        with pytest.raises(RuntimeError, match="passkey delete failed"):
            await client.post(
                "/auth/reset/password/accept",
                json={"token": token, "password": NEW_PASSWORD, "code": code},
            )
        monkeypatch.setattr(hub, "delete_record", original)
        resets = await hub.list_records(SignInReset, RecordQuery())
        assert len(resets) == 1
        assert resets[0].used is False
        assert (await client.post("/auth/reset/lookup", json={"token": token})).status_code == 200
        assert await harness.secrets.get(TOTP_REF) is None
        new_ref = (await hub.list_records(TotpCredential, RecordQuery()))[0].secret
        assert await harness.secrets.get(new_ref) is not None

        # (The new password works meanwhile, and the link finishes the cleanup.)
        await clock.advance(timedelta(seconds=30))
        signed_in = await sign_in(client, clock, password=NEW_PASSWORD, secret=new_secret)
        assert signed_in.status_code == 200, signed_in.text
        await clock.advance(timedelta(seconds=30))
        accepted = await client.post(
            "/auth/reset/password/accept",
            json={
                "token": token,
                "password": NEW_PASSWORD,
                "code": totp(new_secret, at=clock.now()),
            },
        )
        assert accepted.status_code == 200, accepted.text
        assert await hub.list_records(PasskeyCredential, RecordQuery()) == []
        assert await hub.list_records(SignInReset, RecordQuery()) == []
        assert await harness.secrets.get(new_ref) is not None


async def test_a_lost_reset_claim_stores_no_new_totp_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        token = await make_reset(client)
        options = await client.post("/auth/reset/password/options", json={"token": token})
        assert options.status_code == 200, options.text
        new_secret = options.json()["secret"]
        await clock.advance(timedelta(seconds=30))
        code = totp(new_secret, at=clock.now())
        before = set(await harness.secrets.list())
        original = hub.swap_record

        async def lose_claim[R: Record](old: R, new: R) -> bool:
            if isinstance(old, SignInReset):
                return False
            return await original(old, new)

        monkeypatch.setattr(hub, "swap_record", lose_claim)
        refused = await client.post(
            "/auth/reset/password/accept",
            json={"token": token, "password": NEW_PASSWORD, "code": code},
        )
        assert refused.status_code == 404, refused.text
        assert set(await harness.secrets.list()) == before
        resets = await hub.list_records(SignInReset, RecordQuery())
        assert len(resets) == 1
        assert resets[0].used is False


async def test_pruning_an_expired_password_reset_deletes_no_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, _hub, harness, clock, _app):
        token = await make_reset(client)
        options = await client.post("/auth/reset/password/options", json={"token": token})
        assert options.status_code == 200, options.text
        deleted: list[SecretRef] = []
        original = harness.secrets.delete

        async def record_delete(ref: SecretRef) -> None:
            deleted.append(ref)
            await original(ref)

        monkeypatch.setattr(harness.secrets, "delete", record_delete)
        await clock.advance(timedelta(minutes=16))
        again = await client.post("/auth/reset/password/options", json={"token": token})
        assert again.status_code == 200, again.text
        assert deleted == []
