"""
-------------------------
- test_people_sessions.py -
-------------------------

People's web sessions (32.4): password + TOTP (or recovery code) sign-in, invitations, account
password/second-factor/session/token/passkey management, disabled or demoted users, and the
closed-by-default rule for a plain person's session.
"""

# System Imports
import asyncio
import hashlib
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

# Package Imports
import httpx
import httpx2
import pytest
from fastapi import FastAPI
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr
from starlette.requests import Request

# Local Imports
from support.api import BASE_URL
from support.clock import FakeClock
from support.interfaces import Harness
from support.webauthn import SoftAuthenticator
from udl.auth.passwords import PasswordCheck, hash_password, verify_password
from udl.auth.recovery import hash_recovery_code
from udl.auth.totp import totp
from udl.config import APISettings, Settings, WebSettings
from udl.db.manager import DBManager
from udl.db.records import Record, RecordQuery
from udl.errors import DoesNotExist, DuplicateKey, NotAllowed, Unauthorized
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.interfaces.web.sessions import (
    CSRF_HEADER,
    CSRF_VALUE,
    DEVICE_WAITING_COOKIE,
    SESSION_COOKIE,
    require_confirmed,
)
from udl.people.ai_setup import NO_PUBLIC_ADDRESS
from udl.people.credentials import consume_totp as real_consume_totp
from udl.people.principals import Principal, PrincipalKind
from udl.people.records import (
    AccessNotice,
    AccessNoticeKind,
    Invite,
    Membership,
    PasskeyCredential,
    PasswordCredential,
    PersonSession,
    Role,
    TotpCredential,
    User,
    UserStatus,
)
from udl.people.sessions import hash_session_token
from udl.people.tokens import AccessTokens
from udl.plugins.secrets.base import SecretRef

KEY = "s3cret"
HEADERS = {"X-API-Key": KEY}
ORIGIN = "http://localhost:8765"
PASSWORD = "correct horse battery staple"  # noqa: S105
SECRET = "JBSWY3DPEHPK3PXP"  # noqa: S105
RECOVERY = "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE"
TOTP_REF = SecretRef.of("hub", "auth", "alice", "totp")


def hub_settings(
    *,
    max_failures: int = 10,
    max_address_failures: int = 100,
    public_url: str | None = ORIGIN,
) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "public_url": public_url,
            "auth": {
                "max_failures": max_failures,
                "max_address_failures": max_address_failures,
                "lockout": "15m",
            },
        }
    )


def authenticator() -> SoftAuthenticator:
    return SoftAuthenticator(origin=ORIGIN, rp_id="localhost")


async def add_user(
    hub: DBManager,
    harness: Harness,
    *,
    handle: str = "alice",
    email: str | None = None,
    hub_admin: bool = True,
    status: UserStatus = UserStatus.ACTIVE,
    password: str = PASSWORD,
    secret: str = SECRET,
    recovery: str = RECOVERY,
) -> User:
    user = await hub.upsert_record(
        User(
            handle=handle,
            display_name=handle.title(),
            email=email or f"{handle}@example.com",
            status=status,
            hub_admin=hub_admin,
        )
    )
    await hub.upsert_record(
        PasswordCredential(user=handle, user_id=user.id, hash=hash_password(password))
    )
    ref = SecretRef.of("hub", "auth", handle, "totp")
    await harness.secrets.set(ref, SecretStr(secret))
    await hub.upsert_record(
        TotpCredential(
            user=handle,
            user_id=user.id,
            secret=ref,
            confirmed=True,
            recovery_hashes=[hash_recovery_code(recovery)],
        )
    )
    return user


@asynccontextmanager
async def hub_client(
    tmp_path: Path,
    *,
    max_failures: int = 10,
    max_address_failures: int = 100,
    admin: bool = True,
    public_url: str | None = ORIGIN,
) -> AsyncGenerator[tuple[httpx.AsyncClient, DBManager, Harness, FakeClock, FastAPI]]:
    clock = FakeClock()
    harness = Harness(
        tmp_path,
        clock=clock,
        api=APISettings(api_key=SecretStr(KEY)),
        hub=hub_settings(
            max_failures=max_failures,
            max_address_failures=max_address_failures,
            public_url=public_url,
        ),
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
        await add_user(hub, harness, hub_admin=admin)
        await hub.upsert_record(Membership(user="alice", workspace="default", role=Role.OWNER))
        yield client, hub, harness, clock, app


def session_cookie(answer: httpx.Response) -> str:
    for header in answer.headers.get_list("set-cookie"):
        if header.startswith(f"{SESSION_COOKIE}="):
            return header.split(";", 1)[0].split("=", 1)[1]
    raise AssertionError(f"no {SESSION_COOKIE} cookie in {answer.headers.get_list('set-cookie')}")


def named_session_cookie(answer: httpx.Response) -> tuple[str, str]:
    """The session cookie's name and value: `__Host-` prefixed when the hub is on HTTPS."""
    for header in answer.headers.get_list("set-cookie"):
        name, _, rest = header.partition("=")
        if name in (SESSION_COOKIE, f"__Host-{SESSION_COOKIE}"):
            return name, rest.split(";", 1)[0]
    raise AssertionError(f"no session cookie in {answer.headers.get_list('set-cookie')}")


async def sign_in(
    client: httpx.AsyncClient,
    clock: FakeClock,
    *,
    user: str = "alice",
    password: str = PASSWORD,
    code: str | None = None,
    secret: str = SECRET,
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


async def test_password_and_totp_sign_in_gives_a_person_session(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        assert answer.status_code == 200, answer.text
        assert answer.json() == {"user": "alice"}
        cookie = session_cookie(answer)
        client.cookies.set(SESSION_COOKIE, cookie)
        account = await client.get("/auth/account")
        sites = await client.get("/sites")
        stored = await hub.list_records(PersonSession, RecordQuery())

    assert account.status_code == 200, account.text
    assert account.json()["user"]["handle"] == "alice"
    assert account.json()["user"]["hub_admin"] is True
    assert sites.status_code == 200
    assert len(stored) == 1
    assert stored[0].user_id is not None


async def test_the_ai_setup_check_operation_is_a_tool_at_the_workspace_mcp_address(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, app):
        signed_in = await sign_in(client, clock)
        assert signed_in.status_code == 200, signed_in.text
        client.cookies.set(SESSION_COOKIE, session_cookie(signed_in))
        account = await client.get("/auth/account")
        assert account.status_code == 200, account.text
        check = account.json()["ai_setup"]["check_operation"]
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport, base_url=ORIGIN, headers={"X-API-Key": KEY}
        ) as http:
            mcp_transport = streamable_http_client(f"{ORIGIN}/w/default/mcp", http_client=http)
            async with Client(mcp_transport) as mcp:
                tools = {tool.name for tool in (await mcp.list_tools()).tools}
    assert check in tools
    assert check == "get_me"


async def test_the_account_carries_the_ai_setup_without_the_person_s_details(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        await clock.advance(timedelta(seconds=30))
        signed_in = await sign_in(client, clock)
        assert signed_in.status_code == 200, signed_in.text
        client.cookies.set(SESSION_COOKIE, session_cookie(signed_in))
        made = await client.post(
            "/auth/account/tokens",
            json={"name": "laptop", "scopes": ["read"], "workspaces": None},
            headers=write_headers(session_cookie(signed_in)),
        )
        assert made.status_code == 201, made.text
        issued_token = made.json()["token"]
        account = await client.get("/auth/account")

    assert account.status_code == 200, account.text
    setup = account.json()["ai_setup"]
    assert setup["available"] is True
    assert setup["address"] == f"{ORIGIN}/w/default/mcp"
    assert setup["workspace"] == "default"
    assert setup["hub"] is True
    assert setup["check_operation"] == "get_me"
    assert "`get_me`" in setup["text"]
    assert setup["address"] in setup["text"]
    assert "claude mcp add --transport http udl" in setup["text"]
    assert [program["key"] for program in setup["programs"]] == [
        "claude-code",
        "claude-ai",
        "claude-code-app",
        "codex",
        "opencode",
        "gemini",
        "other",
        "no-mcp",
        "another-computer",
    ]
    for program in setup["programs"]:
        for step in program["steps"]:
            assert step["command"] is not None or step["text"] is not None
            if step["command"] is not None:
                assert step["command"] in setup["text"]
            if step["text"] is not None:
                assert step["text"] in setup["text"]
    text = setup["text"]
    for secret in (
        "alice",
        "Alice",
        "alice@example.com",
        PASSWORD,
        SECRET,
        RECOVERY,
        issued_token,
        "udl_pat_",
        "Authorization",
        "Bearer",
    ):
        assert secret not in text


async def test_the_account_shows_no_ai_setup_steps_without_a_public_address(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path, public_url=None) as (client, _hub, _harness, clock, _app):
        signed_in = await sign_in(client, clock)
        assert signed_in.status_code == 200, signed_in.text
        client.cookies.set(SESSION_COOKIE, session_cookie(signed_in))
        account = await client.get("/auth/account")
    assert account.status_code == 200, account.text
    setup = account.json()["ai_setup"]
    assert setup["available"] is False
    assert setup["text"] == NO_PUBLIC_ADDRESS
    assert setup["address"] == ""
    assert setup["programs"] == []


async def test_the_account_refuses_ai_setup_steps_to_a_guest(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        await add_user(hub, harness, handle="bob", hub_admin=False)
        await hub.upsert_record(Membership(user="bob", workspace="default", role=Role.GUEST))
        signed_in = await sign_in(client, clock, user="bob")
        assert signed_in.status_code == 200, signed_in.text
        client.cookies.set(SESSION_COOKIE, session_cookie(signed_in))
        account = await client.get("/auth/account")
    assert account.status_code == 200, account.text
    setup = account.json()["ai_setup"]
    assert setup["available"] is False
    assert "mcp.connect" in setup["text"]
    assert setup["programs"] == []


async def test_unknown_wrong_password_wrong_code_and_wrong_recovery_answer_alike(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def counting(password: str, hashed: str):
        calls.append(hashed)
        return verify_password(password, hashed)

    monkeypatch.setattr("udl.interfaces.web.people.verify_password", counting)
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        await clock.advance(timedelta(seconds=30))
        answers = [
            await client.post(
                "/auth/sign-in",
                json={"user": "nobody", "password": PASSWORD, "code": "000000"},
            ),
            await client.post(
                "/auth/sign-in",
                json={"user": "alice", "password": "wrong password", "code": "000000"},
            ),
            await client.post(
                "/auth/sign-in",
                json={
                    "user": "alice",
                    "password": PASSWORD,
                    "code": "000000",
                },
            ),
            await client.post(
                "/auth/sign-in",
                json={"user": "alice", "password": PASSWORD, "code": "WRONG-RECOVERY"},
            ),
        ]
        stored = await hub.list_records(PersonSession, RecordQuery())

    assert [answer.status_code for answer in answers] == [401, 401, 401, 401]
    assert len({answer.text for answer in answers}) == 1
    assert "set-cookie" not in "".join(
        header for answer in answers for header in answer.headers.get_list("set-cookie")
    )
    assert len(calls) == 4
    assert all(hashed.startswith("$argon2") for hashed in calls)
    assert stored == []


async def test_a_disabled_locked_or_invited_user_cannot_sign_in(tmp_path: Path) -> None:
    for status in (UserStatus.DISABLED, UserStatus.LOCKED, UserStatus.INVITED):
        async with hub_client(tmp_path / status.value) as (client, hub, _harness, clock, _app):
            alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
            await hub.upsert_record(alice.model_copy(update={"status": status}))
            answer = await sign_in(client, clock)

        assert answer.status_code == 401
        assert "set-cookie" not in answer.headers


async def test_lockout_is_checked_before_the_password_and_expires(tmp_path: Path) -> None:
    async with hub_client(tmp_path, max_failures=2) as (client, _hub, _harness, clock, _app):
        for _ in range(2):
            failed = await client.post(
                "/auth/sign-in",
                json={"user": "alice", "password": "wrong", "code": "000000"},
            )
            assert failed.status_code == 401
        locked = await sign_in(client, clock)
        assert locked.status_code == 429
        await clock.advance(timedelta(minutes=15))
        allowed = await sign_in(client, clock)

    assert allowed.status_code == 200, allowed.text


async def test_lockout_follows_the_account_when_sign_in_uses_the_email(tmp_path: Path) -> None:
    async with hub_client(tmp_path, max_failures=2) as (client, _hub, _harness, clock, _app):
        for _ in range(2):
            failed = await client.post(
                "/auth/sign-in",
                json={"user": "alice@example.com", "password": "wrong", "code": "000000"},
            )
            assert failed.status_code == 401
        by_handle = await sign_in(client, clock)
        by_email = await sign_in(client, clock, user="alice@example.com")

    assert by_handle.status_code == 429
    assert by_email.status_code == 429


async def test_a_recovery_code_works_once_and_ends_nothing(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        await clock.advance(timedelta(seconds=30))
        first = await client.post(
            "/auth/sign-in",
            json={"user": "alice@example.com", "password": PASSWORD, "code": RECOVERY},
        )
        second = await client.post(
            "/auth/sign-in",
            json={"user": "alice@example.com", "password": PASSWORD, "code": RECOVERY},
        )

    assert first.status_code == 200, first.text
    assert second.status_code == 401


async def test_invitation_lookup_and_password_acceptance(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        token = "invite-secret-token"  # noqa: S105
        invite = await hub.upsert_record(
            Invite(
                workspace="default",
                role=Role.MEMBER,
                email="bob@example.com",
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
                created_by="alice",
            )
        )
        lookup = await client.post("/auth/invite/lookup", json={"token": token})
        assert lookup.status_code == 200, lookup.text
        assert lookup.json()["workspace"] == "default"
        assert lookup.json()["email"] == "bob@example.com"
        assert "token" not in lookup.text

        options = await client.post("/auth/invite/password/options", json={"token": token})
        assert options.status_code == 200, options.text
        secret = options.json()["secret"]
        assert len(secret) >= 16
        await clock.advance(timedelta(seconds=30))
        wrong = await client.post(
            "/auth/invite/accept",
            json={
                "token": token,
                "handle": "bob",
                "display_name": "Bob",
                "password": "bobs password",
                "code": "000000",
            },
        )
        assert wrong.status_code == 401
        assert await hub.list_records(User, RecordQuery(where={"handle": "bob"})) == []
        accepted = await client.post(
            "/auth/invite/accept",
            json={
                "token": token,
                "handle": "bob",
                "display_name": "Bob",
                "password": "bobs password",
                "code": totp(secret, at=clock.now()),
            },
        )
        assert accepted.status_code == 200, accepted.text
        body = accepted.json()
        assert body["user"] == "bob"
        assert len(body["recovery_codes"]) == 10
        client.cookies.set(SESSION_COOKIE, session_cookie(accepted))
        bob = (await hub.list_records(User, RecordQuery(where={"handle": "bob"})))[0]
        membership = await hub.list_records(
            Membership, RecordQuery(where={"user": "bob", "workspace": "default"})
        )
        used = await hub.get_record(Invite, invite.id)
        assert bob.status == UserStatus.ACTIVE
        assert bob.email == "bob@example.com"
        assert membership[0].role is Role.MEMBER
        assert used is not None
        assert used.used_by == "bob"

        again = await client.post(
            "/auth/invite/accept",
            json={
                "token": token,
                "handle": "carol",
                "password": "carols password",
                "code": "000000",
            },
        )
        assert again.status_code == 404
        account = await client.get("/auth/account")
        sites = await client.get("/sites")

    assert account.status_code == 200
    assert sites.status_code == 200


async def test_two_invitation_accepts_at_once_make_one_user(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        token = "concurrent-token"  # noqa: S105
        await hub.upsert_record(
            Invite(
                workspace="default",
                role=Role.MEMBER,
                email="race@example.com",
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
                created_by="alice",
            )
        )
        options = await client.post("/auth/invite/password/options", json={"token": token})
        assert options.status_code == 200, options.text
        secret = options.json()["secret"]
        await clock.advance(timedelta(seconds=30))
        code = totp(secret, at=clock.now())
        first, second = await asyncio.gather(
            client.post(
                "/auth/invite/accept",
                json={
                    "token": token,
                    "handle": "one",
                    "password": "one password",
                    "code": code,
                },
            ),
            client.post(
                "/auth/invite/accept",
                json={
                    "token": token,
                    "handle": "two",
                    "password": "two password",
                    "code": code,
                },
            ),
        )
        users = await hub.list_records(User, RecordQuery(where={"email": "race@example.com"}))

    assert sorted([first.status_code, second.status_code])[0] == 200
    assert sorted([first.status_code, second.status_code])[1] in (403, 404)
    assert len(users) == 1


async def test_passkey_invitation_acceptance_and_sign_in(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        token = "passkey-invite-token"  # noqa: S105
        await hub.upsert_record(
            Invite(
                workspace="default",
                role=Role.MEMBER,
                email="carol@example.com",
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
                created_by="alice",
            )
        )
        options = await client.post(
            "/auth/invite/passkey/options",
            json={"token": token, "handle": "carol"},
        )
        assert options.status_code == 200, options.text
        body = options.json()
        credential = auth.register(body["options"])
        verified = await client.post(
            "/auth/invite/passkey/verify",
            json={"token": token, "credential": credential, "name": "Laptop"},
        )
        assert verified.status_code == 200, verified.text
        client.cookies.set(SESSION_COOKIE, session_cookie(verified))
        account = await client.get("/auth/account")
        sites = await client.get("/sites")

    assert account.status_code == 200, account.text
    assert account.json()["user"]["handle"] == "carol"
    assert account.json()["passkeys"][0]["name"] == "Laptop"
    assert sites.status_code == 200


async def test_a_changed_password_ends_other_sessions(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        first = await sign_in(client, clock)
        second = await sign_in(client, clock)
        assert first.status_code == second.status_code == 200
        first_cookie = session_cookie(first)
        second_cookie = session_cookie(second)
        changed = await client.post(
            "/auth/account/password",
            json={"new_password": "a brand new password"},
            headers=write_headers(first_cookie),
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["ended_sessions"] == 1
        second_after = await client.get("/auth/account", headers=write_headers(second_cookie))
        first_after = await client.get("/auth/account", headers=write_headers(first_cookie))
        assert second_after.status_code == 401
        assert first_after.status_code == 200

        third = await sign_in(
            client,
            clock,
            password="a brand new password",  # noqa: S106
        )
        assert third.status_code == 200, third.text

    assert third.status_code == 200


async def test_removing_the_second_factor_route_is_gone(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        removed = await client.request(
            "DELETE",
            "/auth/account/totp",
            json={"password": PASSWORD},
            headers=write_headers(cookie),
        )

    assert removed.status_code in (404, 405)


async def test_password_and_totp_credentials_are_unique_by_user_id(tmp_path: Path) -> None:
    assert PasswordCredential.unique == (("user_id",),)
    assert TotpCredential.unique == (("user_id",),)


async def test_a_passkey_only_person_is_told_the_account_has_no_password(
    tmp_path: Path,
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path, admin=False) as (client, hub, _harness, _clock, _app):
        bob = await hub.upsert_record(
            User(handle="bob", display_name="Bob", status=UserStatus.ACTIVE, hub_admin=False)
        )
        options = await client.post(
            "/auth/passkeys/register/options", json={"user": "bob"}, headers=HEADERS
        )
        assert options.status_code == 200, options.text
        verified = await client.post(
            "/auth/passkeys/register/verify",
            json={"user": "bob", "credential": auth.register(options.json()), "name": "Laptop"},
            headers=HEADERS,
        )
        assert verified.status_code == 200, verified.text
        sign_in_options = await client.post("/auth/passkeys/sign-in/options", json={"user": "bob"})
        signed = await client.post(
            "/auth/passkeys/sign-in/verify",
            json={"credential": auth.authenticate(sign_in_options.json())},
        )
        assert signed.status_code == 200, signed.text
        cookie = session_cookie(signed)
        changed = await client.post(
            "/auth/account/password",
            json={"new_password": "a new password"},
            headers=write_headers(cookie),
        )
        totp_setup = await client.post(
            "/auth/account/totp/setup", json={}, headers=write_headers(cookie)
        )
        totp_records = await hub.list_records(
            TotpCredential, RecordQuery(where={"user_id": bob.id})
        )
    assert bob.handle == "bob"
    assert changed.status_code == 404, changed.text
    assert "no password" in changed.text.lower()
    assert totp_setup.status_code == 404, totp_setup.text
    assert "no password" in totp_setup.text.lower()
    assert totp_records == []


async def test_changing_password_retries_once_when_the_swap_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        original = hub.swap_record
        calls = 0

        async def losing_once[R: Record](old: R, new: R) -> bool:
            nonlocal calls
            if isinstance(old, PasswordCredential):
                calls += 1
                if calls == 1:
                    return False
            return await original(old, new)

        monkeypatch.setattr(hub, "swap_record", losing_once)
        changed = await client.post(
            "/auth/account/password",
            json={"new_password": "a brand new password"},
            headers=write_headers(cookie),
        )
    assert changed.status_code == 200, changed.text
    assert changed.json()["changed"] is True
    assert calls == 2


async def test_changing_password_fails_when_both_swaps_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        original = hub.swap_record
        calls = 0

        async def always_lose[R: Record](old: R, new: R) -> bool:
            nonlocal calls
            if isinstance(old, PasswordCredential):
                calls += 1
                return False
            return await original(old, new)

        monkeypatch.setattr(hub, "swap_record", always_lose)
        changed = await client.post(
            "/auth/account/password",
            json={"new_password": "a brand new password"},
            headers=write_headers(cookie),
        )
    assert changed.status_code == 403, changed.text
    assert calls == 2


async def test_create_token_refuses_a_workspace_the_person_is_not_a_member_of(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        refused = await client.post(
            "/auth/account/tokens",
            json={"name": "laptop", "scopes": ["read"], "workspaces": ["other"]},
            headers=write_headers(cookie),
        )
        allowed = await client.post(
            "/auth/account/tokens",
            json={"name": "laptop", "scopes": ["read"], "workspaces": ["default"]},
            headers=write_headers(cookie),
        )
    assert refused.status_code == 403, refused.text
    assert allowed.status_code == 201, allowed.text


async def test_setting_up_a_second_factor_twice_before_confirming_replaces_the_first(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        headers = write_headers(cookie)
        alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        existing = await hub.list_records(TotpCredential, RecordQuery(where={"user_id": alice.id}))
        assert len(existing) == 1
        await hub.delete_record(TotpCredential, existing[0].id)

        first = await client.post("/auth/account/totp/setup", json={}, headers=headers)
        assert first.status_code == 200, first.text
        first_secret = first.json()["secret"]
        first_ref = (
            await hub.list_records(TotpCredential, RecordQuery(where={"user_id": alice.id}))
        )[0].secret
        second = await client.post("/auth/account/totp/setup", json={}, headers=headers)
        assert second.status_code == 200, second.text
        second_secret = second.json()["secret"]
        records = await hub.list_records(TotpCredential, RecordQuery(where={"user_id": alice.id}))

    assert len(records) == 1
    assert records[0].secret != first_ref
    assert records[0].confirmed is False
    assert await harness.secrets.get(first_ref) is None
    assert await harness.secrets.get(records[0].secret) is not None
    assert first_secret != second_secret


async def test_a_failed_first_second_factor_write_leaves_no_new_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        headers = write_headers(cookie)
        alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        existing = await hub.list_records(TotpCredential, RecordQuery(where={"user_id": alice.id}))
        await hub.delete_record(TotpCredential, existing[0].id)
        before = set(await harness.secrets.list())
        original = hub.upsert_record

        async def failing_upsert(record: Record) -> Record:
            if isinstance(record, TotpCredential):
                raise DuplicateKey("already set up")
            return await original(record)

        monkeypatch.setattr(hub, "upsert_record", failing_upsert)
        setup = await client.post("/auth/account/totp/setup", json={}, headers=headers)
        after = set(await harness.secrets.list())

    assert setup.status_code == 409, setup.text
    assert after == before


async def test_people_routes_refuse_a_hub_without_people_sessions(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, app):
        app.state.person_sessions = None
        answer = await sign_in(client, clock)
        stored = await hub.list_records(PersonSession, RecordQuery())

    assert answer.status_code == 403, answer.text
    assert "no people sessions" in answer.text.lower()
    assert stored == []


async def test_a_second_factor_can_be_set_up_confirmed_and_replaced(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        headers = write_headers(cookie)
        setup = await client.post("/auth/account/totp/setup", headers=headers)
        assert setup.status_code == 200, setup.text
        new_secret = setup.json()["secret"]
        assert len(setup.json()["recovery_codes"]) == 10
        await clock.advance(timedelta(seconds=30))
        wrong = await client.post(
            "/auth/account/totp/confirm",
            json={"code": "000000"},
            headers=headers,
        )
        assert wrong.status_code == 401
        await clock.advance(timedelta(seconds=30))
        confirmed = await client.post(
            "/auth/account/totp/confirm",
            json={"code": totp(new_secret, at=clock.now())},
            headers=headers,
        )
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json() == {"confirmed": True}
        await clock.advance(timedelta(seconds=30))
        old = await client.post(
            "/auth/sign-in",
            json={"user": "alice", "password": PASSWORD, "code": totp(SECRET, at=clock.now())},
        )
        fresh = await sign_in(client, clock, secret=new_secret)

    assert old.status_code == 401
    assert fresh.status_code == 200, fresh.text


async def test_sessions_can_be_listed_signed_out_others_and_revoked(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        first = await sign_in(client, clock)
        second = await sign_in(client, clock)
        first_cookie = session_cookie(first)
        second_cookie = session_cookie(second)
        listed = await client.get("/auth/account/sessions", headers=write_headers(first_cookie))
        assert listed.status_code == 200, listed.text
        sessions = listed.json()["sessions"]
        assert len(sessions) == 2
        assert sum(1 for item in sessions if item["current"]) == 1
        assert all("token_hash" not in item for item in sessions)

        ended = await client.post(
            "/auth/account/sessions/sign-out-others",
            headers=write_headers(first_cookie),
        )
        assert ended.status_code == 200, ended.text
        assert ended.json()["ended_sessions"] == 1
        second_after = await client.get("/auth/account", headers=write_headers(second_cookie))
        assert second_after.status_code == 401

        third = await sign_in(client, clock)
        third_cookie = session_cookie(third)
        listed_again = await client.get(
            "/auth/account/sessions", headers=write_headers(first_cookie)
        )
        third_id = next(
            item["id"] for item in listed_again.json()["sessions"] if not item["current"]
        )
        revoked = await client.request(
            "DELETE",
            f"/auth/account/sessions/{third_id}",
            headers=write_headers(first_cookie),
        )
        assert revoked.status_code == 200, revoked.text
        third_after = await client.get("/auth/account", headers=write_headers(third_cookie))
        first_after = await client.get("/auth/account", headers=write_headers(first_cookie))

    assert third_after.status_code == 401
    assert first_after.status_code == 200


async def test_personal_tokens_can_be_created_listed_and_revoked(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        created = await client.post(
            "/auth/account/tokens",
            json={"name": "laptop", "scopes": ["read"], "workspaces": ["default"]},
            headers=write_headers(cookie),
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["token"].startswith("udl_pat_")
        token_id = body["access_token"]["id"]
        listed = await client.get("/auth/account/tokens", headers=write_headers(cookie))
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()["tokens"]] == [token_id]
        assert "hash" not in listed.json()["tokens"][0]
        revoked = await client.request(
            "DELETE",
            f"/auth/account/tokens/{token_id}",
            headers=write_headers(cookie),
        )
        after = await client.get("/auth/account/tokens", headers=write_headers(cookie))

    assert revoked.status_code == 200
    assert after.json()["tokens"] == []


async def test_account_passkeys_can_be_listed_and_removed(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        registered = await client.post(
            "/auth/passkeys/register/options", json={"user": "alice"}, headers=HEADERS
        )
        credential = auth.register(registered.json())
        verified = await client.post(
            "/auth/passkeys/register/verify",
            json={"user": "alice", "credential": credential, "name": "Laptop"},
            headers=HEADERS,
        )
        assert verified.status_code == 200, verified.text
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        listed = await client.get("/auth/account/passkeys", headers=write_headers(cookie))
        assert listed.status_code == 200, listed.text
        assert [item["name"] for item in listed.json()["passkeys"]] == ["Laptop"]
        credential_id = verified.json()["credential_id"]
        removed = await client.request(
            "DELETE",
            f"/auth/account/passkeys/{credential_id}",
            headers=write_headers(cookie),
        )
        after = await client.get("/auth/account/passkeys", headers=write_headers(cookie))

    assert removed.status_code == 200, removed.text
    assert after.json()["passkeys"] == []


async def test_a_passkey_can_be_renamed_and_keeps_its_name_and_sign_in(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        registered = await client.post(
            "/auth/passkeys/register/options", json={"user": "alice"}, headers=HEADERS
        )
        credential = auth.register(registered.json())
        verified = await client.post(
            "/auth/passkeys/register/verify",
            json={"user": "alice", "credential": credential, "name": "Passkey"},
            headers=HEADERS,
        )
        assert verified.status_code == 200, verified.text
        credential_id = verified.json()["credential_id"]
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        renamed = await client.patch(
            f"/auth/account/passkeys/{credential_id}",
            json={"name": "1Password"},
            headers=write_headers(cookie),
        )
        assert renamed.status_code == 200, renamed.text
        listed = await client.get("/auth/account/passkeys", headers=write_headers(cookie))
        assert [item["name"] for item in listed.json()["passkeys"]] == ["1Password"]
        account = await client.get("/auth/account", headers=write_headers(cookie))
        assert [item["name"] for item in account.json()["passkeys"]] == ["1Password"]
        unchanged = await client.patch(
            f"/auth/account/passkeys/{credential_id}",
            json={"name": "1Password"},
            headers=write_headers(cookie),
        )
        assert unchanged.status_code == 200, unchanged.text
        for bad in ("", "x" * 101):
            refused = await client.patch(
                f"/auth/account/passkeys/{credential_id}",
                json={"name": bad},
                headers=write_headers(cookie),
            )
            assert refused.status_code == 400, (bad, refused.text)
        other_site = await client.patch(
            f"/auth/account/passkeys/{credential_id}",
            json={"name": "Elsewhere"},
            headers={
                "Cookie": f"{SESSION_COOKIE}={cookie}",
                CSRF_HEADER: CSRF_VALUE,
                "Origin": "https://elsewhere.example",
            },
        )
        assert other_site.status_code == 403
        with_token = await client.patch(
            f"/auth/account/passkeys/{credential_id}",
            json={"name": "With a token"},
            headers={"X-API-Key": "udl_pat_not-a-session"},
        )
        assert with_token.status_code == 403
        sign_in_options = await client.post(
            "/auth/passkeys/sign-in/options", json={"user": "alice"}
        )
        signed = await client.post(
            "/auth/passkeys/sign-in/verify",
            json={"credential": auth.authenticate(sign_in_options.json())},
        )
        assert signed.status_code == 200, signed.text
        again = await client.get("/auth/account/passkeys", headers=write_headers(cookie))
        assert [item["name"] for item in again.json()["passkeys"]] == ["1Password"]
        after_sign_in = await client.get(
            "/auth/account/passkeys", headers=write_headers(session_cookie(signed))
        )
        assert [item["name"] for item in after_sign_in.json()["passkeys"]] == ["1Password"]


async def test_renaming_another_persons_or_missing_passkey_is_the_same_answer(
    tmp_path: Path,
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        await hub.upsert_record(
            User(handle="bob", display_name="Bob", status=UserStatus.ACTIVE, hub_admin=False)
        )
        registered = await client.post(
            "/auth/passkeys/register/options", json={"user": "bob"}, headers=HEADERS
        )
        credential = auth.register(registered.json())
        verified = await client.post(
            "/auth/passkeys/register/verify",
            json={"user": "bob", "credential": credential, "name": "Bob's"},
            headers=HEADERS,
        )
        assert verified.status_code == 200, verified.text
        bob_key = verified.json()["credential_id"]
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        other = await client.patch(
            f"/auth/account/passkeys/{bob_key}",
            json={"name": "Mine now"},
            headers=write_headers(cookie),
        )
        missing = await client.patch(
            "/auth/account/passkeys/no-such-credential",
            json={"name": "Mine now"},
            headers=write_headers(cookie),
        )
        bob_options = await client.post("/auth/passkeys/sign-in/options", json={"user": "bob"})
        bob_signed = await client.post(
            "/auth/passkeys/sign-in/verify",
            json={"credential": auth.authenticate(bob_options.json())},
        )
        assert bob_signed.status_code == 200, bob_signed.text
        bob_listed = await client.get(
            "/auth/account/passkeys", headers=write_headers(session_cookie(bob_signed))
        )
    assert other.status_code == missing.status_code == 404
    assert other.json() == missing.json()
    assert [item["name"] for item in bob_listed.json()["passkeys"]] == ["Bob's"]


async def test_a_disabled_user_loses_their_session_and_a_demoted_admin_loses_admin(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        assert (await client.get("/sites", headers=write_headers(cookie))).status_code == 200
        alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        await hub.upsert_record(alice.model_copy(update={"hub_admin": False}))
        sites = await client.get("/sites", headers=write_headers(cookie))
        hub_ops = await client.get("/hub/workspaces", headers=write_headers(cookie))
        account = await client.get("/auth/account", headers=write_headers(cookie))
        assert sites.status_code == 200
        assert hub_ops.status_code == 403
        assert account.status_code == 200
        assert account.json()["user"]["hub_admin"] is False

        await hub.upsert_record(alice.model_copy(update={"status": UserStatus.DISABLED}))
        after = await client.get("/auth/account", headers=write_headers(cookie))
        remaining = await hub.list_records(PersonSession, RecordQuery())

    assert after.status_code == 401
    assert remaining == []


async def test_a_removed_users_password_and_totp_do_not_work_for_a_new_user_with_their_handle(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        old = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        await hub.delete_record(User, old.id)
        new = await hub.upsert_record(
            User(handle="alice", display_name="New Alice", status=UserStatus.ACTIVE, hub_admin=True)
        )
        old_answer = await sign_in(client, clock)
        assert old_answer.status_code == 401

        # (A new credential for the new user works; the old user's recovery code still does not.)
        await hub.upsert_record(
            PasswordCredential(user="alice", user_id=new.id, hash=hash_password("new password"))
        )
        ref = SecretRef.of("hub", "auth", "alice", "new-totp")
        new_secret = "KRSXG5CTMVRXEZLU"  # noqa: S105
        await harness.secrets.set(ref, SecretStr(new_secret))
        await hub.upsert_record(
            TotpCredential(
                user="alice",
                user_id=new.id,
                secret=ref,
                confirmed=True,
                recovery_hashes=[hash_recovery_code("NEW-RECOVERY")],
            )
        )
        old_recovery = await client.post(
            "/auth/sign-in",
            json={"user": "alice", "password": "new password", "code": RECOVERY},
        )
        fresh = await sign_in(
            client,
            clock,
            password="new password",  # noqa: S106
            secret=new_secret,
        )

    assert old_recovery.status_code == 401
    assert fresh.status_code == 200, fresh.text


async def test_a_signed_in_person_may_register_passkeys_only_for_themselves(
    tmp_path: Path,
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path, admin=False) as (client, hub, harness, clock, _app):
        await add_user(hub, harness, handle="bob", hub_admin=False)
        answer = await sign_in(client, clock, user="bob")
        assert answer.status_code == 200, answer.text
        cookie = session_cookie(answer)
        other = await client.post(
            "/auth/passkeys/register/options",
            json={"user": "alice"},
            headers=write_headers(cookie),
        )
        own = await client.post(
            "/auth/passkeys/register/options",
            json={"user": "bob"},
            headers=write_headers(cookie),
        )
        assert other.status_code == 403
        assert own.status_code == 200, own.text
        credential = auth.register(own.json())
        verified = await client.post(
            "/auth/passkeys/register/verify",
            json={"user": "bob", "credential": credential, "name": "Laptop"},
            headers=write_headers(cookie),
        )
        assert verified.status_code == 200, verified.text


async def test_passkey_registration_checks_the_session_once_per_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path, admin=False) as (client, hub, harness, clock, _app):
        await add_user(hub, harness, handle="bob", hub_admin=False)
        answer = await sign_in(client, clock, user="bob")
        assert answer.status_code == 200, answer.text
        cookie = session_cookie(answer)
        original = require_confirmed
        calls = 0

        async def counting(
            settings: Settings, request: Request, *, allow_key: bool = False
        ) -> tuple[User | None, PersonSession | None]:
            nonlocal calls
            calls += 1
            return await original(settings, request, allow_key=allow_key)

        monkeypatch.setattr("udl.interfaces.web.passkeys.require_confirmed", counting)
        options = await client.post(
            "/auth/passkeys/register/options",
            json={"user": "bob"},
            headers=write_headers(cookie),
        )
        assert options.status_code == 200, options.text
        assert calls == 1
        credential = auth.register(options.json())
        verified = await client.post(
            "/auth/passkeys/register/verify",
            json={"user": "bob", "credential": credential, "name": "Laptop"},
            headers=write_headers(cookie),
        )
        assert verified.status_code == 200, verified.text
        assert calls == 2


async def test_a_plain_person_reaches_workspace_routes_but_not_the_hub(tmp_path: Path) -> None:
    async with hub_client(tmp_path, admin=False) as (client, _hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        assert answer.status_code == 200, answer.text
        cookie = session_cookie(answer)
        assert (await client.get("/auth/account", headers=write_headers(cookie))).status_code == 200
        assert (await client.get("/sites", headers=write_headers(cookie))).status_code == 200
        hub_ops = await client.get("/hub/workspaces", headers=write_headers(cookie))
        assert hub_ops.status_code == 403, hub_ops.text


async def test_a_cancelled_passkey_prompt_leaves_the_invitation_unused(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        token = "cancelled-passkey-token"  # noqa: S105
        invite = await hub.upsert_record(
            Invite(
                workspace="default",
                role=Role.MEMBER,
                email="dana@example.com",
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
                created_by="alice",
            )
        )
        first = await client.post(
            "/auth/invite/passkey/options", json={"token": token, "handle": "dana"}
        )
        assert first.status_code == 200, first.text
        assert await hub.list_records(User, RecordQuery(where={"handle": "dana"})) == []
        unchanged = await hub.get_record(Invite, invite.id)
        assert unchanged is not None
        assert unchanged.used_by is None

        second = await client.post(
            "/auth/invite/passkey/options", json={"token": token, "handle": "dana"}
        )
        credential = auth.register(second.json()["options"])
        verified = await client.post(
            "/auth/invite/passkey/verify",
            json={"token": token, "credential": credential, "name": "Laptop"},
        )
        assert verified.status_code == 200, verified.text
        users = await hub.list_records(User, RecordQuery(where={"handle": "dana"}))
        assert len(users) == 1
        assert users[0].email == "dana@example.com"


async def test_password_invitation_options_store_no_secret_and_accept_stores_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        token = "secret-timing-token"  # noqa: S105
        invite = await hub.upsert_record(
            Invite(
                workspace="default",
                role=Role.MEMBER,
                email="frank@example.com",
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
                created_by="alice",
            )
        )
        before = set(await harness.secrets.list())
        options = await client.post("/auth/invite/password/options", json={"token": token})
        assert options.status_code == 200, options.text
        secret = options.json()["secret"]
        assert set(await harness.secrets.list()) == before

        await clock.advance(timedelta(seconds=30))
        code = totp(secret, at=clock.now())
        original_batch = hub.upsert_records

        async def failing_batch(records: list[Record]) -> list[Record]:
            if any(isinstance(record, Membership) for record in records):
                raise RuntimeError("disk full")
            return await original_batch(records)

        monkeypatch.setattr(hub, "upsert_records", failing_batch)
        with pytest.raises(RuntimeError, match="disk full"):
            await client.post(
                "/auth/invite/accept",
                json={
                    "token": token,
                    "handle": "frank",
                    "password": "franks password",
                    "code": code,
                },
            )
        assert set(await harness.secrets.list()) == before
        assert await hub.list_records(User, RecordQuery(where={"handle": "frank"})) == []
        unchanged = await hub.get_record(Invite, invite.id)
        assert unchanged is not None
        assert unchanged.used_by is None

        monkeypatch.setattr(hub, "upsert_records", original_batch)
        accepted = await client.post(
            "/auth/invite/accept",
            json={
                "token": token,
                "handle": "frank",
                "password": "franks password",
                "code": code,
            },
        )
        assert accepted.status_code == 200, accepted.text
        assert len(set(await harness.secrets.list()) - before) == 1


async def test_an_expired_password_setup_creates_nothing(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        token = "expired-password-token"  # noqa: S105
        invite = await hub.upsert_record(
            Invite(
                workspace="default",
                role=Role.MEMBER,
                email="erin@example.com",
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
                created_by="alice",
            )
        )
        options = await client.post("/auth/invite/password/options", json={"token": token})
        secret = options.json()["secret"]
        await clock.advance(timedelta(minutes=16))
        accepted = await client.post(
            "/auth/invite/accept",
            json={
                "token": token,
                "handle": "erin",
                "password": "erins password",
                "code": totp(secret, at=clock.now()),
            },
        )
        assert accepted.status_code == 404
        assert await hub.list_records(User, RecordQuery(where={"handle": "erin"})) == []
        unchanged = await hub.get_record(Invite, invite.id)
        assert unchanged is not None
        assert unchanged.used_by is None


async def test_a_pending_second_factor_leaves_the_old_one_working_until_confirmed(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        headers = write_headers(cookie)
        await clock.advance(timedelta(seconds=30))
        setup = await client.post(
            "/auth/account/totp/setup",
            json={"code": totp(SECRET, at=clock.now())},
            headers=headers,
        )
        assert setup.status_code == 200, setup.text
        new_secret = setup.json()["secret"]
        alice = (await hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        before = await hub.list_records(TotpCredential, RecordQuery(where={"user_id": alice.id}))
        assert len(before) == 1
        assert before[0].secret == TOTP_REF
        assert await harness.secrets.get(TOTP_REF) is not None

        old_still = await sign_in(client, clock)
        assert old_still.status_code == 200, old_still.text
        await clock.advance(timedelta(seconds=30))
        confirmed = await client.post(
            "/auth/account/totp/confirm",
            json={"code": totp(new_secret, at=clock.now())},
            headers=headers,
        )
        assert confirmed.status_code == 200, confirmed.text
        old_after = await sign_in(client, clock)
        fresh = await sign_in(client, clock, secret=new_secret)
        stored = await harness.secrets.get(TOTP_REF)
        after = await hub.list_records(TotpCredential, RecordQuery(where={"user_id": alice.id}))

    assert old_after.status_code == 401
    assert fresh.status_code == 200, fresh.text
    assert stored is None
    assert after[0].secret != before[0].secret
    assert str(alice.id) in str(after[0].secret)


async def test_auth_methods_says_people_only_on_a_hub(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, _clock, _app):
        hub_answer = await client.get("/auth/methods")
    harness = Harness(
        tmp_path / "standalone",
        api=APISettings(api_key=SecretStr(KEY)),
        web=WebSettings(enabled=True),
    )
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        standalone = await client.get("/auth/methods")
    assert hub_answer.status_code == 200
    assert hub_answer.json() == {"people": True, "oauth": True}
    assert standalone.status_code == 200
    assert standalone.json() == {"people": False, "oauth": False}


async def test_account_says_whether_there_is_a_password_and_codes_left(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        account = await client.get("/auth/account", headers=write_headers(cookie))
    assert account.status_code == 200, account.text
    assert account.json()["has_password"] is True
    assert account.json()["recovery_codes_left"] == 1


async def test_a_standalone_node_has_no_people_routes(tmp_path: Path) -> None:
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
        answer = await client.post(
            "/auth/sign-in", json={"user": "alice", "password": "x", "code": "000000"}
        )
    assert answer.status_code == 404


async def test_change_password_uses_the_sign_in_lockout(tmp_path: Path) -> None:
    async with hub_client(tmp_path, max_failures=2) as (client, _hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        headers = write_headers(cookie)
        for _ in range(2):
            failed = await client.post(
                "/auth/account/confirm",
                json={"password": "wrong"},
                headers=headers,
            )
            assert failed.status_code == 401
        locked = await client.post(
            "/auth/account/confirm",
            json={"password": PASSWORD, "code": totp(SECRET, at=clock.now())},
            headers=headers,
        )
    assert locked.status_code == 429


async def test_replacing_the_second_factor_needs_only_confirmation(tmp_path: Path) -> None:
    async with hub_client(tmp_path, max_failures=2) as (client, _hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        headers = write_headers(cookie)
        first = await client.post("/auth/account/totp/setup", json={}, headers=headers)
        second = await client.post("/auth/account/totp/setup", json={}, headers=headers)
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text


async def test_totp_confirm_uses_the_sign_in_lockout(tmp_path: Path) -> None:
    async with hub_client(tmp_path, max_failures=2) as (client, _hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        headers = write_headers(cookie)
        await clock.advance(timedelta(seconds=30))
        setup = await client.post(
            "/auth/account/totp/setup",
            json={"code": totp(SECRET, at=clock.now())},
            headers=headers,
        )
        assert setup.status_code == 200, setup.text
        for _ in range(2):
            failed = await client.post(
                "/auth/account/totp/confirm", json={"code": "000000"}, headers=headers
            )
            assert failed.status_code == 401
        locked = await client.post(
            "/auth/account/totp/confirm", json={"code": "000000"}, headers=headers
        )
    assert locked.status_code == 429


async def test_argon2_checking_does_not_block_another_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    release = threading.Event()
    lock = threading.Lock()
    active = 0
    max_active = 0
    original = verify_password

    def blocking(password: str, hashed: str) -> PasswordCheck:
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
            if active >= 4:
                entered.set()
        try:
            release.wait(timeout=3)
            return original(password, hashed)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr("udl.interfaces.web.people.verify_password", blocking)
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        await clock.advance(timedelta(seconds=30))
        tasks = [
            asyncio.create_task(
                client.post(
                    "/auth/sign-in",
                    json={"user": "alice", "password": "wrong", "code": "000000"},
                )
            )
            for _ in range(5)
        ]
        for _ in range(100):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert entered.is_set()
        health = await asyncio.wait_for(client.get("/healthz"), timeout=1.0)
        assert health.status_code == 200
        release.set()
        answers = await asyncio.gather(*tasks)

    assert max_active <= 4
    assert [answer.status_code for answer in answers] == [401] * 5


async def test_an_invited_person_cannot_take_the_handle_owner(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        token = "invite-owner-token"  # noqa: S105
        await hub.upsert_record(
            Invite(
                workspace="default",
                role=Role.MEMBER,
                email="owner@example.com",
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
                created_by="alice",
            )
        )
        options = await client.post("/auth/invite/password/options", json={"token": token})
        assert options.status_code == 200, options.text
        secret = options.json()["secret"]
        await clock.advance(timedelta(seconds=30))
        accepted = await client.post(
            "/auth/invite/accept",
            json={
                "token": token,
                "handle": "owner",
                "display_name": "Owner",
                "password": "owners password",
                "code": totp(secret, at=clock.now()),
            },
        )
        assert accepted.status_code == 403, accepted.text
        assert await hub.list_records(User, RecordQuery(where={"handle": "owner"})) == []


INVITE_ROUTES: tuple[tuple[str, str, dict[str, object]], ...] = (
    ("lookup", "/auth/invite/lookup", {}),
    ("password options", "/auth/invite/password/options", {}),
    (
        "password accept",
        "/auth/invite/accept",
        {
            "handle": "newperson",
            "display_name": "New Person",
            "password": "new persons password",
            "code": "000000",
        },
    ),
    (
        "passkey options",
        "/auth/invite/passkey/options",
        {"handle": "newperson", "display_name": "New Person"},
    ),
    (
        "passkey verify",
        "/auth/invite/passkey/verify",
        {"credential": {}, "name": "Laptop"},
    ),
)


def invite_with(
    token: str, created_by: str, *, role: Role = Role.MEMBER, hub_admin: bool = False
) -> Invite:
    return Invite(
        workspace="default",
        role=role,
        email="new@example.com",
        token_hash=hashlib.sha256(token.encode()).hexdigest(),
        created_by=created_by,
        hub_admin=hub_admin,
    )


async def route_answer(
    client: httpx.AsyncClient, route: tuple[str, str, dict[str, object]], token: str
) -> httpx.Response:
    _name, path, extra = route
    return await client.post(path, json={"token": token, **extra})


async def unknown_invite_answers(
    client: httpx.AsyncClient,
) -> list[tuple[int, str]]:
    return [
        (answer.status_code, answer.text)
        for answer in [
            await route_answer(client, route, "no-such-invite-token") for route in INVITE_ROUTES
        ]
    ]


async def test_an_invitation_stands_only_while_its_sender_may_still_make_it(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, _clock, _app):
        await add_user(hub, harness, handle="bob", hub_admin=False)
        await hub.upsert_record(Membership(user="bob", workspace="default", role=Role.ADMIN))
        await add_user(hub, harness, handle="dave", hub_admin=False, status=UserStatus.DISABLED)
        await hub.upsert_record(Membership(user="dave", workspace="default", role=Role.ADMIN))
        await add_user(hub, harness, handle="erin", hub_admin=False)
        await hub.upsert_record(Membership(user="erin", workspace="default", role=Role.ADMIN))
        await add_user(hub, harness, handle="frank", hub_admin=False)
        await hub.upsert_record(Membership(user="frank", workspace="default", role=Role.ADMIN))
        await add_user(hub, harness, handle="grace", hub_admin=False)
        await hub.upsert_record(Membership(user="grace", workspace="default", role=Role.OWNER))
        await add_user(hub, harness, handle="heidi", hub_admin=True)
        await hub.upsert_record(Membership(user="heidi", workspace="default", role=Role.ADMIN))

        # (The active admin is bob; alice is the hub_client's owner and hub admin.)
        membership = (
            await hub.list_records(
                Membership, RecordQuery(where={"user": "erin", "workspace": "default"}, limit=1)
            )
        )[0]
        await hub.delete_record(Membership, membership.id)
        membership = (
            await hub.list_records(
                Membership, RecordQuery(where={"user": "frank", "workspace": "default"}, limit=1)
            )
        )[0]
        await hub.upsert_record(membership.model_copy(update={"role": Role.MEMBER}))
        membership = (
            await hub.list_records(
                Membership, RecordQuery(where={"user": "grace", "workspace": "default"}, limit=1)
            )
        )[0]
        await hub.upsert_record(membership.model_copy(update={"role": Role.ADMIN}))
        heidi = (await hub.list_records(User, RecordQuery(where={"handle": "heidi"}, limit=1)))[0]
        await hub.upsert_record(heidi.model_copy(update={"hub_admin": False}))

        baseline = await unknown_invite_answers(client)
        cases = [
            ("owner", "owner-token", invite_with("owner-token", "owner")),
            ("active admin", "admin-token", invite_with("admin-token", "bob")),
            ("disabled", "disabled-token", invite_with("disabled-token", "dave")),
            ("removed", "removed-token", invite_with("removed-token", "erin")),
            ("admin made member", "member-token", invite_with("member-token", "frank")),
            (
                "owner made admin for an owner's invitation",
                "owner-role-token",
                invite_with("owner-role-token", "grace", role=Role.OWNER),
            ),
            (
                "hub admin no longer for a hub_admin invitation",
                "hub-admin-token",
                invite_with("hub-admin-token", "heidi", hub_admin=True),
            ),
            (
                "admin for an owner's invitation",
                "admin-owner-token",
                invite_with("admin-owner-token", "bob", role=Role.OWNER),
            ),
        ]
        for name, token, invite in cases:
            await hub.upsert_record(invite)
            if name in ("owner", "active admin"):
                lookup = await route_answer(client, INVITE_ROUTES[0], token)
                assert lookup.status_code == 200, (name, lookup.text)
                options = await route_answer(client, INVITE_ROUTES[1], token)
                assert options.status_code == 200, (name, options.text)
            else:
                answers = [await route_answer(client, route, token) for route in INVITE_ROUTES]
                assert [(answer.status_code, answer.text) for answer in answers] == baseline, name


async def test_an_invitation_refused_when_the_sender_loses_the_right_between_steps(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        bob = await add_user(hub, harness, handle="bob", hub_admin=False)
        await hub.upsert_record(Membership(user="bob", workspace="default", role=Role.ADMIN))
        token = "between-steps-token"  # noqa: S105
        invite = await hub.upsert_record(invite_with(token, "bob"))
        baseline = await unknown_invite_answers(client)
        options = await client.post("/auth/invite/password/options", json={"token": token})
        assert options.status_code == 200, options.text
        secret = options.json()["secret"]
        await clock.advance(timedelta(seconds=30))

        await hub.upsert_record(bob.model_copy(update={"status": UserStatus.DISABLED}))
        refused = await client.post(
            "/auth/invite/accept",
            json={
                "token": token,
                "handle": "newperson",
                "display_name": "New Person",
                "password": "new persons password",
                "code": totp(secret, at=clock.now()),
            },
        )
        assert (refused.status_code, refused.text) == baseline[2]
        assert await hub.list_records(User, RecordQuery(where={"handle": "newperson"})) == []

        # (Nothing was deleted: giving the sender the right back lets the same pending step go on.)
        await hub.upsert_record(bob.model_copy(update={"status": UserStatus.ACTIVE}))
        accepted = await client.post(
            "/auth/invite/accept",
            json={
                "token": token,
                "handle": "newperson",
                "display_name": "New Person",
                "password": "new persons password",
                "code": totp(secret, at=clock.now()),
            },
        )
        assert accepted.status_code == 200, accepted.text
        used = await hub.get_record(Invite, invite.id)
        assert used is not None
        assert used.used_by == "newperson"


def _client_at(app: FastAPI, host: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(host, 12345)),
        base_url=BASE_URL,
    )


async def test_at_most_the_limit_of_password_checks_run_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    release = threading.Event()
    lock = threading.Lock()
    reached = 0
    original = verify_password

    def blocking(password: str, hashed: str) -> PasswordCheck:
        nonlocal reached
        with lock:
            reached += 1
            if reached >= 2:
                entered.set()
        release.wait(timeout=3)
        return original(password, hashed)

    monkeypatch.setattr("udl.interfaces.web.people.verify_password", blocking)
    async with hub_client(tmp_path, max_failures=2) as (client, _hub, _harness, _clock, _app):
        tasks = [
            asyncio.create_task(
                client.post(
                    "/auth/sign-in",
                    json={"user": "alice", "password": "wrong", "code": "000000"},
                )
            )
            for _ in range(4)
        ]
        for _ in range(100):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert entered.is_set()
        release.set()
        answers = await asyncio.gather(*tasks)

    assert reached == 2
    assert sorted(answer.status_code for answer in answers) == [401, 401, 429, 429]
    refused = [answer for answer in answers if answer.status_code == 429]
    assert all(answer.headers.get("retry-after") == "1" for answer in refused)


async def test_at_most_the_limit_of_code_checks_run_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    release = threading.Event()
    lock = threading.Lock()
    reached = 0

    async def blocking(
        db: DBManager,
        credential: TotpCredential,
        secret: str,
        code: str,
        *,
        at: datetime | None = None,
    ) -> TotpCredential | None:
        nonlocal reached
        with lock:
            reached += 1
            if reached >= 2:
                entered.set()
        await asyncio.to_thread(release.wait, 3)
        return await real_consume_totp(db, credential, secret, code, at=at)

    monkeypatch.setattr("udl.interfaces.web.people.consume_totp", blocking)
    async with hub_client(tmp_path, max_failures=2) as (client, _hub, _harness, _clock, _app):
        tasks = [
            asyncio.create_task(
                client.post(
                    "/auth/sign-in",
                    json={"user": "alice", "password": PASSWORD, "code": "000000"},
                )
            )
            for _ in range(4)
        ]
        for _ in range(100):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert entered.is_set()
        release.set()
        answers = await asyncio.gather(*tasks)

    assert reached == 2
    assert sorted(answer.status_code for answer in answers) == [401, 401, 429, 429]
    refused = [answer for answer in answers if answer.status_code == 429]
    assert all(answer.headers.get("retry-after") == "1" for answer in refused)


async def test_known_and_unknown_names_answer_alike_before_and_after_a_lock(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path, max_failures=2) as (client, _hub, _harness, _clock, app):
        before_known = await client.post(
            "/auth/sign-in", json={"user": "alice", "password": "wrong", "code": "000000"}
        )
        before_unknown = await client.post(
            "/auth/sign-in", json={"user": "ghost", "password": "wrong", "code": "000000"}
        )
        assert before_known.status_code == before_unknown.status_code == 401
        assert before_known.json() == before_unknown.json()

        async with _client_at(app, "203.0.113.1") as known_client:
            for _ in range(2):
                await known_client.post(
                    "/auth/sign-in",
                    json={"user": "alice", "password": "wrong", "code": "000000"},
                )
        async with _client_at(app, "203.0.113.2") as unknown_client:
            for _ in range(2):
                await unknown_client.post(
                    "/auth/sign-in",
                    json={"user": "ghost", "password": "wrong", "code": "000000"},
                )

        async with (
            _client_at(app, "203.0.113.3") as known_after,
            _client_at(app, "203.0.113.4") as unknown_after,
        ):
            after_known = await known_after.post(
                "/auth/sign-in", json={"user": "alice", "password": "wrong", "code": "000000"}
            )
            after_unknown = await unknown_after.post(
                "/auth/sign-in", json={"user": "ghost", "password": "wrong", "code": "000000"}
            )
        assert after_known.status_code == after_unknown.status_code == 429
        assert after_known.json() == after_unknown.json()


async def test_at_most_the_limit_of_account_page_checks_run_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run_place(
        index: int,
        place: str,
        path: str,
        payload: dict[str, str],
    ) -> None:
        entered = threading.Event()
        release = threading.Event()
        lock = threading.Lock()
        reached = 0
        with monkeypatch.context() as patch:
            async with hub_client(tmp_path / str(index), max_failures=2) as (
                client,
                _hub,
                _harness,
                clock,
                _app,
            ):
                answer = await sign_in(client, clock)
                assert answer.status_code == 200, answer.text
                headers = write_headers(session_cookie(answer))
                if index == 0:
                    original = verify_password

                    def blocking_password(password: str, hashed: str) -> PasswordCheck:
                        nonlocal reached
                        with lock:
                            reached += 1
                            if reached >= 2:
                                entered.set()
                        release.wait(timeout=3)
                        return original(password, hashed)

                    patch.setattr("udl.interfaces.web.people.verify_password", blocking_password)
                else:

                    async def blocking_code(
                        db: DBManager,
                        credential: TotpCredential,
                        secret: str,
                        code: str,
                        *,
                        at: datetime | None = None,
                    ) -> TotpCredential | None:
                        nonlocal reached
                        with lock:
                            reached += 1
                            if reached >= 2:
                                entered.set()
                        await asyncio.to_thread(release.wait, 3)
                        return await real_consume_totp(db, credential, secret, code, at=at)

                    patch.setattr("udl.interfaces.web.people.consume_totp", blocking_code)
                tasks = [
                    asyncio.create_task(client.post(path, json=payload, headers=headers))
                    for _ in range(4)
                ]
                for _ in range(100):
                    if entered.is_set():
                        break
                    await asyncio.sleep(0.01)
                assert entered.is_set(), place
                release.set()
                answers = await asyncio.gather(*tasks)

        assert reached == 2, place
        assert sorted(answer.status_code for answer in answers) == [401, 401, 429, 429], place
        refused = [answer for answer in answers if answer.status_code == 429]
        assert all(answer.headers.get("retry-after") == "1" for answer in refused), place

    await run_place(
        0,
        "confirmation",
        "/auth/account/confirm",
        {"password": "wrong password"},
    )
    await run_place(
        2, "second-factor confirmation", "/auth/account/totp/confirm", {"code": "000000"}
    )


async def test_a_guarded_change_needs_a_recent_confirmation(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        answer = await sign_in(client, clock)
        cookie = session_cookie(answer)
        headers = write_headers(cookie)
        assert (
            await client.post(
                "/auth/account/tokens",
                json={"name": "mine", "scopes": ["read"]},
                headers=headers,
            )
        ).status_code == 201
        await clock.advance(timedelta(minutes=11))
        refused = await client.post(
            "/auth/account/tokens",
            json={"name": "again", "scopes": ["read"]},
            headers=headers,
        )
        assert refused.status_code == 403
        assert refused.json()["code"] == "confirmation_required"
        options = await client.post("/auth/account/confirm/options", headers=headers)
        assert options.status_code == 200
        assert options.json()["password"] is True
        confirmed = await client.post(
            "/auth/account/confirm",
            json={"password": PASSWORD, "code": totp(SECRET, at=clock.now())},
            headers=headers,
        )
        assert confirmed.status_code == 200, confirmed.text
        assert (
            await client.post(
                "/auth/account/tokens",
                json={"name": "again", "scopes": ["read"]},
                headers=headers,
            )
        ).status_code == 201


async def test_a_wrong_confirmation_says_what_was_checked(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        cookie = session_cookie(await sign_in(client, clock))
        headers = write_headers(cookie)
        wrong_password = await client.post(
            "/auth/account/confirm",
            json={"password": "not the password", "code": totp(SECRET, at=clock.now())},
            headers=headers,
        )
        assert wrong_password.status_code == 401
        assert (
            wrong_password.json()["message"] == "That password or second-factor code is not right"
        )
        wrong_code = await client.post(
            "/auth/account/confirm",
            json={"password": PASSWORD, "code": "000000"},
            headers=headers,
        )
        assert wrong_code.status_code == 401
        assert wrong_code.json()["message"] == "That password or second-factor code is not right"


async def test_a_session_from_before_has_no_way_or_confirmation_and_still_works(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        user = await hub.list_records(User, RecordQuery(where={"handle": "alice"}, limit=1))
        assert user
        token = "older-session-token"  # noqa: S105
        await hub.upsert_record(
            PersonSession(
                user="alice",
                user_id=user[0].id,
                token_hash=hash_session_token(token),
                expires_at=clock.now() + timedelta(hours=12),
                last_seen_at=clock.now(),
            )
        )
        headers = write_headers(token)
        refused = await client.post(
            "/auth/account/tokens",
            json={"name": "mine", "scopes": ["read"]},
            headers=headers,
        )
        assert refused.status_code == 403
        assert refused.json()["code"] == "confirmation_required"
        confirmed = await client.post(
            "/auth/account/confirm",
            json={"password": PASSWORD, "code": totp(SECRET, at=clock.now())},
            headers=headers,
        )
        assert confirmed.status_code == 200, confirmed.text
        sessions = await hub.list_records(PersonSession, RecordQuery())
        assert sessions[0].signed_in_with == "password"
        assert sessions[0].confirmed_at is not None


async def test_one_sessions_confirmation_does_not_count_for_another(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        first = session_cookie(await sign_in(client, clock))
        second = session_cookie(await sign_in(client, clock))
        await clock.advance(timedelta(minutes=11))
        confirmed = await client.post(
            "/auth/account/confirm",
            json={"password": PASSWORD, "code": totp(SECRET, at=clock.now())},
            headers=write_headers(first),
        )
        assert confirmed.status_code == 200
        refused = await client.post(
            "/auth/account/tokens",
            json={"name": "mine", "scopes": ["read"]},
            headers=write_headers(second),
        )
        assert refused.status_code == 403


async def test_every_changing_account_route_is_guarded_or_exempt(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (_client, _hub, _harness, _clock, app):
        guarded = {
            "/auth/account/password",
            "/auth/account/password/setup",
            "/auth/account/password/confirm",
            "/auth/account/totp/setup",
            "/auth/account/totp/confirm",
            "/auth/account/tokens",
            "/auth/account/tokens/{token_id}",
            "/auth/account/oauth/grants/{grant_id}",
            "/auth/account/passkeys/{credential_id}",
            "/auth/passkeys/register/options",
            "/auth/passkeys/register/verify",
            "/auth/device/approve",
        }
        exempt = {
            "/auth/account/confirm/options",
            "/auth/account/confirm",
            "/auth/account/sessions/sign-out-others",
            "/auth/account/sessions/{session_id}",
            "/auth/passkeys/sign-in/options",
            "/auth/passkeys/sign-in/verify",
            "/auth/device/start",
            "/auth/device/status",
            "/auth/device/inspect",
        }
        seen: set[str] = set()
        for route in app.router.routes:
            path = getattr(route, "path", "")
            if not (
                path.startswith("/auth/account")
                or path.startswith("/auth/passkeys")
                or path.startswith("/auth/device")
            ):
                continue
            if not any(
                str(one) in {"POST", "PUT", "PATCH", "DELETE"}
                for one in (getattr(route, "methods", None) or ())
            ):
                continue
            seen.add(path)
            assert path in guarded or path in exempt, path
        assert guarded <= seen


async def test_a_passkey_challenge_counts_only_for_its_own_session(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        first = session_cookie(await sign_in(client, clock))
        second = session_cookie(await sign_in(client, clock))
        client.cookies.clear()
        options = await client.post(
            "/auth/passkeys/register/options", json={"user": "alice"}, headers=HEADERS
        )
        assert options.status_code == 200, options.text
        credential = auth.register(options.json())
        registered = await client.post(
            "/auth/passkeys/register/verify",
            json={"user": "alice", "credential": credential, "name": "Laptop"},
            headers=HEADERS,
        )
        assert registered.status_code == 200, registered.text
        confirm_options = await client.post(
            "/auth/account/confirm/options", headers=write_headers(first)
        )
        assert confirm_options.status_code == 200, confirm_options.text
        assertion = auth.authenticate(confirm_options.json()["passkey"])
        at_sign_in = await client.post(
            "/auth/passkeys/sign-in/verify", json={"credential": assertion}
        )
        assert at_sign_in.status_code == 401
        sign_options = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})
        sign_assertion = auth.authenticate(sign_options.json())
        at_confirm = await client.post(
            "/auth/account/confirm",
            json={"credential": sign_assertion},
            headers=write_headers(first),
        )
        assert at_confirm.status_code == 401
        assert at_confirm.json()["message"] == "That passkey could not be checked"
        other_options = await client.post(
            "/auth/account/confirm/options", headers=write_headers(second)
        )
        other_assertion = auth.authenticate(other_options.json()["passkey"])
        other_session = await client.post(
            "/auth/account/confirm",
            json={"credential": other_assertion},
            headers=write_headers(first),
        )
        assert other_session.status_code == 401
        fresh_options = await client.post(
            "/auth/account/confirm/options", headers=write_headers(first)
        )
        fresh = auth.authenticate(fresh_options.json()["passkey"])
        confirmed = await client.post(
            "/auth/account/confirm",
            json={"credential": fresh},
            headers=write_headers(first),
        )
        assert confirmed.status_code == 200, confirmed.text


async def test_a_not_allowed_passkey_error_in_confirmation_counts_as_a_failed_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path, max_failures=2) as (client, _hub, _harness, clock, app):
        cookie = session_cookie(await sign_in(client, clock))
        headers = write_headers(cookie)

        async def refuse(*_args: object, **_kwargs: object) -> PasskeyCredential:
            raise NotAllowed("Only an active user can sign in with a passkey")

        monkeypatch.setattr(app.state.passkeys, "verify_authentication", refuse)
        for _ in range(2):
            refused = await client.post(
                "/auth/account/confirm",
                json={"credential": {"id": "x"}},
                headers=headers,
            )
            assert refused.status_code == 401
            assert refused.json()["message"] == "That passkey could not be checked"
        locked = await client.post(
            "/auth/account/confirm",
            json={"credential": {"id": "x"}},
            headers=headers,
        )
    assert locked.status_code == 429


async def test_a_missing_passkey_error_in_confirmation_counts_as_a_failed_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path, max_failures=2) as (client, _hub, _harness, clock, app):
        cookie = session_cookie(await sign_in(client, clock))
        headers = write_headers(cookie)

        async def missing(*_args: object, **_kwargs: object) -> PasskeyCredential:
            raise DoesNotExist("No such user")

        monkeypatch.setattr(app.state.passkeys, "verify_authentication", missing)
        for _ in range(2):
            refused = await client.post(
                "/auth/account/confirm",
                json={"credential": {"id": "x"}},
                headers=headers,
            )
            assert refused.status_code == 401
            assert refused.json()["message"] == "That passkey could not be checked"
        locked = await client.post(
            "/auth/account/confirm",
            json={"credential": {"id": "x"}},
            headers=headers,
        )
    assert locked.status_code == 429


async def test_a_confirmation_body_that_is_no_try_is_not_counted(tmp_path: Path) -> None:
    async with hub_client(tmp_path, max_failures=2) as (client, _hub, _harness, clock, _app):
        cookie = session_cookie(await sign_in(client, clock))
        headers = write_headers(cookie)
        for _ in range(3):
            assert (
                await client.post("/auth/account/confirm", json={}, headers=headers)
            ).status_code == 400
            assert (
                await client.post(
                    "/auth/account/confirm",
                    json={"password": PASSWORD, "credential": {}},
                    headers=headers,
                )
            ).status_code == 400
        await clock.advance(timedelta(seconds=30))
        confirmed = await client.post(
            "/auth/account/confirm",
            json={"password": PASSWORD, "code": totp(SECRET, at=clock.now())},
            headers=headers,
        )
        assert confirmed.status_code == 200, confirmed.text


async def test_a_confirmation_that_cannot_be_stored_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        cookie = session_cookie(await sign_in(client, clock))
        headers = write_headers(cookie)
        original = hub.swap_record
        calls = 0

        async def losing_session[R: Record](old: R, new: R) -> bool:
            nonlocal calls
            if isinstance(old, PersonSession):
                calls += 1
                return False
            return await original(old, new)

        monkeypatch.setattr(hub, "swap_record", losing_session)
        await clock.advance(timedelta(seconds=30))
        refused = await client.post(
            "/auth/account/confirm",
            json={"password": PASSWORD, "code": totp(SECRET, at=clock.now())},
            headers=headers,
        )
    assert refused.status_code == 403, refused.text
    assert calls == 3


async def test_every_guarded_route_checks_confirmation_before_the_body(tmp_path: Path) -> None:
    guarded = [
        ("POST", "/auth/account/password"),
        ("POST", "/auth/account/password/setup"),
        ("POST", "/auth/account/password/confirm"),
        ("POST", "/auth/account/totp/setup"),
        ("POST", "/auth/account/totp/confirm"),
        ("POST", "/auth/account/tokens"),
        ("DELETE", "/auth/account/tokens/00000000-0000-0000-0000-000000000000"),
        ("DELETE", "/auth/account/oauth/grants/00000000-0000-0000-0000-000000000000"),
        ("DELETE", "/auth/account/passkeys/missing"),
        ("POST", "/auth/passkeys/register/options"),
        ("POST", "/auth/passkeys/register/verify"),
    ]
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        cookie = session_cookie(await sign_in(client, clock))
        headers = write_headers(cookie)
        await clock.advance(timedelta(minutes=10, seconds=1))
        for method, path in guarded:
            refused = await client.request(method, path, content=b"{", headers=headers)
            assert refused.status_code == 403, path
            assert refused.json()["code"] == "confirmation_required", path
        fresh = session_cookie(await sign_in(client, clock))
        fresh_headers = write_headers(fresh)
        await clock.advance(timedelta(minutes=10))
        still = await client.post(
            "/auth/account/tokens", json={"name": "x", "scopes": ["read"]}, headers=fresh_headers
        )
        assert still.status_code == 201, still.text
        await clock.advance(timedelta(seconds=1))
        late = await client.post(
            "/auth/account/tokens", json={"name": "y", "scopes": ["read"]}, headers=fresh_headers
        )
        assert late.status_code == 403
        assert late.json()["code"] == "confirmation_required"


async def test_removing_the_passkey_one_signed_in_with_ends_that_session(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, _hub, _harness, _clock, _app):
        registered = await client.post(
            "/auth/passkeys/register/options", json={"user": "alice"}, headers=HEADERS
        )
        credential = auth.register(registered.json())
        verified = await client.post(
            "/auth/passkeys/register/verify",
            json={"user": "alice", "credential": credential, "name": "Laptop"},
            headers=HEADERS,
        )
        assert verified.status_code == 200, verified.text
        credential_id = verified.json()["credential_id"]
        options = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})
        signed = await client.post(
            "/auth/passkeys/sign-in/verify",
            json={"credential": auth.authenticate(options.json())},
        )
        assert signed.status_code == 200, signed.text
        cookie = session_cookie(signed)
        removed = await client.request(
            "DELETE",
            f"/auth/account/passkeys/{credential_id}",
            headers=write_headers(cookie),
        )
        assert removed.status_code == 200, removed.text
        assert removed.json() == {"removed": True, "signed_out": True}
        after = await client.get("/auth/account", headers=write_headers(cookie))
        assert after.status_code == 401


async def test_only_the_owner_key_passes_require_confirmed_without_a_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from starlette.requests import Request

    import udl.interfaces.web.sessions as sessions_module

    for kind in PrincipalKind:
        principal = Principal(kind=kind, name="x", via=None, workspace=None)

        async def authenticated(
            *_args: object, _principal: Principal = principal, **_kwargs: object
        ) -> Principal:
            return _principal

        monkeypatch.setattr(sessions_module, "authenticate", authenticated)
        app = SimpleNamespace(state=SimpleNamespace(workspace_services=None))
        request = Request(
            {"type": "http", "method": "POST", "path": "/", "headers": [], "app": app}
        )
        if kind is PrincipalKind.OWNER:
            assert await require_confirmed(Settings(), request, allow_key=True) == (None, None)
        else:
            with pytest.raises((NotAllowed, Unauthorized)):
                await require_confirmed(Settings(), request, allow_key=True)


async def test_removing_another_passkey_keeps_the_session_and_other_ways_continue(
    tmp_path: Path,
) -> None:
    first_auth = authenticator()
    second_auth = authenticator()
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        client.cookies.clear()
        await _register(client, first_auth, "First")
        second = await _register(client, second_auth, "Second")
        passkey_session = session_cookie(await _passkey_sign_in(client, first_auth))
        password_session = session_cookie(await sign_in(client, clock))
        removed = await client.request(
            "DELETE",
            f"/auth/account/passkeys/{second}",
            headers=write_headers(passkey_session),
        )
        assert removed.status_code == 200, removed.text
        assert removed.json() == {"removed": True, "signed_out": False}
        assert (
            await client.get("/auth/account", headers=write_headers(passkey_session))
        ).status_code == 200
        assert (
            await client.get("/auth/account", headers=write_headers(password_session))
        ).status_code == 200


async def test_removing_the_last_passkey_without_a_password_is_refused(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        client.cookies.clear()
        stored = await hub.list_records(PasswordCredential, RecordQuery())
        for credential in stored:
            await hub.delete_record(PasswordCredential, credential.id)
        passkey = await _register(client, auth, "Only")
        passkey_session = session_cookie(await _passkey_sign_in(client, auth))
        refused = await client.request(
            "DELETE",
            f"/auth/account/passkeys/{passkey}",
            headers=write_headers(passkey_session),
        )
        assert refused.status_code == 403, refused.text
        assert await hub.list_records(PasskeyCredential, RecordQuery())


async def test_two_passkey_removals_at_once_leave_one(tmp_path: Path) -> None:
    first_auth = authenticator()
    second_auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        client.cookies.clear()
        stored = await hub.list_records(PasswordCredential, RecordQuery())
        for credential in stored:
            await hub.delete_record(PasswordCredential, credential.id)
        first = await _register(client, first_auth, "First")
        second = await _register(client, second_auth, "Second")
        first_session = session_cookie(await _passkey_sign_in(client, first_auth))
        second_session = session_cookie(await _passkey_sign_in(client, second_auth))
        first_answer, second_answer = await asyncio.gather(
            client.request(
                "DELETE",
                f"/auth/account/passkeys/{first}",
                headers=write_headers(first_session),
            ),
            client.request(
                "DELETE",
                f"/auth/account/passkeys/{second}",
                headers=write_headers(second_session),
            ),
        )
        assert sorted([first_answer.status_code, second_answer.status_code]) == [200, 403]
        assert len(await hub.list_records(PasskeyCredential, RecordQuery())) == 1


async def _register(client: httpx.AsyncClient, auth: SoftAuthenticator, name: str) -> str:
    options = await client.post(
        "/auth/passkeys/register/options", json={"user": "alice"}, headers=HEADERS
    )
    assert options.status_code == 200, options.text
    verified = await client.post(
        "/auth/passkeys/register/verify",
        json={"user": "alice", "credential": auth.register(options.json()), "name": name},
        headers=HEADERS,
    )
    assert verified.status_code == 200, verified.text
    return str(verified.json()["credential_id"])


async def _passkey_sign_in(client: httpx.AsyncClient, auth: SoftAuthenticator) -> httpx.Response:
    options = await client.post("/auth/passkeys/sign-in/options", json={"user": "alice"})
    assert options.status_code == 200, options.text
    return await client.post(
        "/auth/passkeys/sign-in/verify",
        json={"credential": auth.authenticate(options.json())},
    )


async def test_a_hub_admin_sets_up_a_security_key_for_somebody(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        bob = await add_user(hub, harness, handle="bob", hub_admin=False)
        answer = await sign_in(client, clock, user="alice")
        headers = write_headers(session_cookie(answer))
        await clock.advance(timedelta(seconds=30))
        confirmed = await client.post(
            "/auth/account/confirm",
            json={"password": PASSWORD, "code": totp(SECRET, at=clock.now())},
            headers=headers,
        )
        assert confirmed.status_code == 200, confirmed.text
        options = await client.post(
            "/auth/passkeys/register/options", json={"user": "bob"}, headers=headers
        )
        assert options.status_code == 200, options.text
        verified = await client.post(
            "/auth/passkeys/register/verify",
            json={
                "user": "bob",
                "credential": authenticator().register(options.json()),
                "name": "Bob's YubiKey",
            },
            headers=headers,
        )
        assert verified.status_code == 200, verified.text
        notices = await hub.list_records(AccessNotice, RecordQuery(where={"user_id": bob.id}))
        stored = await hub.list_records(PasskeyCredential, RecordQuery(where={"user": "bob"}))
    assert len(stored) == 1
    assert stored[0].name == "Bob's YubiKey"
    assert any(
        notice.what is AccessNoticeKind.PASSKEY_ADDED and notice.by == "alice" for notice in notices
    )


async def test_a_member_and_a_guest_cannot_set_up_a_key_for_somebody_else(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        await add_user(hub, harness, handle="bob", hub_admin=False)
        await hub.upsert_record(Membership(user="bob", workspace="default", role=Role.MEMBER))
        await add_user(hub, harness, handle="carol", hub_admin=False)
        await hub.upsert_record(Membership(user="carol", workspace="default", role=Role.GUEST))
        for who, secret in (("bob", SECRET), ("carol", SECRET)):
            await harness.secrets.set(SecretRef.of("hub", "auth", who, "totp"), SecretStr(secret))
        for who in ("bob", "carol"):
            answer = await sign_in(client, clock, user=who)
            headers = write_headers(session_cookie(answer))
            await clock.advance(timedelta(seconds=30))
            confirmed = await client.post(
                "/auth/account/confirm",
                json={"password": PASSWORD, "code": totp(SECRET, at=clock.now())},
                headers=headers,
            )
            assert confirmed.status_code == 200, confirmed.text
            refused = await client.post(
                "/auth/passkeys/register/options", json={"user": "alice"}, headers=headers
            )
            assert refused.status_code == 403, refused.text


async def test_the_server_owner_sets_up_a_key_and_the_notice_names_the_owner(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, _clock, _app):
        bob = await add_user(hub, harness, handle="bob", hub_admin=False)
        options = await client.post(
            "/auth/passkeys/register/options", json={"user": "bob"}, headers=HEADERS
        )
        assert options.status_code == 200, options.text
        verified = await client.post(
            "/auth/passkeys/register/verify",
            json={
                "user": "bob",
                "credential": authenticator().register(options.json()),
                "name": "Bob's YubiKey",
            },
            headers=HEADERS,
        )
        assert verified.status_code == 200, verified.text
        notices = await hub.list_records(AccessNotice, RecordQuery(where={"user_id": bob.id}))
    assert any(
        notice.what is AccessNoticeKind.PASSKEY_ADDED and notice.by == "the server's owner"
        for notice in notices
    )


async def test_a_disabled_or_removed_person_cannot_get_a_security_key(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, _clock, _app):
        disabled = await add_user(hub, harness, handle="bob", hub_admin=False)
        await hub.upsert_record(disabled.model_copy(update={"status": UserStatus.DISABLED}))
        removed = await add_user(hub, harness, handle="carol", hub_admin=False)
        await hub.delete_record(User, removed.id)
        for who, expected in (("bob", 403), ("carol", 404)):
            options = await client.post(
                "/auth/passkeys/register/options", json={"user": who}, headers=HEADERS
            )
            assert options.status_code == expected, options.text
            verified = await client.post(
                "/auth/passkeys/register/verify",
                json={"user": who, "credential": {}, "name": "Key"},
                headers=HEADERS,
            )
            assert verified.status_code == expected, verified.text


async def test_a_personal_token_cannot_set_up_a_security_key(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        await add_user(hub, harness, handle="bob", hub_admin=False)
        answer = await sign_in(client, clock, user="alice")
        headers = write_headers(session_cookie(answer))
        created = await client.post(
            "/auth/account/tokens",
            json={"name": "laptop", "scopes": ["read"], "workspaces": ["default"]},
            headers=headers,
        )
        assert created.status_code == 201, created.text
        token = created.json()["token"]
        refused = await client.post(
            "/auth/passkeys/register/options",
            json={"user": "bob"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert refused.status_code in {401, 403}, refused.text


async def passkey_person(
    client: httpx.AsyncClient,
    hub: DBManager,
    auth: SoftAuthenticator,
    *,
    handle: str = "bob",
) -> tuple[User, str]:
    """A person with only a passkey, signed in: their record and session cookie."""
    user = await hub.upsert_record(
        User(
            handle=handle,
            display_name=handle.title(),
            email=f"{handle}@example.com",
            status=UserStatus.ACTIVE,
            hub_admin=False,
        )
    )
    await hub.upsert_record(Membership(user=handle, workspace="default", role=Role.MEMBER))
    options = await client.post(
        "/auth/passkeys/register/options", json={"user": handle}, headers=HEADERS
    )
    assert options.status_code == 200, options.text
    verified = await client.post(
        "/auth/passkeys/register/verify",
        json={"user": handle, "credential": auth.register(options.json()), "name": "Laptop"},
        headers=HEADERS,
    )
    assert verified.status_code == 200, verified.text
    signed_in = await passkey_sign_in(client, auth, handle)
    cookie = session_cookie(signed_in)
    client.cookies.clear()
    return user, cookie


async def passkey_sign_in(
    client: httpx.AsyncClient, auth: SoftAuthenticator, handle: str
) -> httpx.Response:
    options = await client.post("/auth/passkeys/sign-in/options", json={"user": handle})
    assert options.status_code == 200, options.text
    return await client.post(
        "/auth/passkeys/sign-in/verify",
        json={"credential": auth.authenticate(options.json())},
    )


async def test_a_passkey_only_person_adds_a_password_and_authenticator_in_one_go(
    tmp_path: Path,
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        second = await passkey_sign_in(client, auth, "bob")
        assert second.status_code == 200, second.text
        second_cookie = session_cookie(second)
        client.cookies.clear()
        before = await client.get("/auth/account", headers=write_headers(cookie))
        assert before.status_code == 200, before.text
        assert before.json()["has_password"] is False
        assert before.json()["totp"] == {"configured": False, "confirmed": False}
        assert len(before.json()["passkeys"]) == 1
        assert len(before.json()["sessions"]) == 2

        started = await client.post(
            "/auth/account/password/setup", json={}, headers=write_headers(cookie)
        )
        assert started.status_code == 200, started.text
        secret = started.json()["secret"]
        assert secret != ""
        assert "recovery_codes" not in started.json()
        # Nothing is stored before the first code is right.
        assert (
            await hub.list_records(PasswordCredential, RecordQuery(where={"user_id": bob.id})) == []
        )
        assert await hub.list_records(TotpCredential, RecordQuery(where={"user_id": bob.id})) == []

        new_password = "a brand new password"  # noqa: S105
        await clock.advance(timedelta(seconds=30))
        confirmed = await client.post(
            "/auth/account/password/confirm",
            json={"password": new_password, "code": totp(secret, at=clock.now())},
            headers=write_headers(cookie),
        )
        assert confirmed.status_code == 200, confirmed.text
        body = confirmed.json()
        assert body["added"] is True
        codes = body["recovery_codes"]
        assert len(codes) == 10
        after = await client.get("/auth/account", headers=write_headers(cookie))
        assert after.status_code == 200, after.text
        account = after.json()
        assert account["has_password"] is True
        assert account["totp"] == {"configured": True, "confirmed": True}
        assert account["recovery_codes_left"] == 10
        assert len(account["passkeys"]) == 1
        assert len(account["sessions"]) == 2
        # The other session that was there stays signed in.
        still = await client.get("/auth/account", headers=write_headers(second_cookie))
        assert still.status_code == 200, still.text
        [credential] = await hub.list_records(
            PasswordCredential, RecordQuery(where={"user_id": bob.id})
        )
        assert credential.hash != new_password
        assert credential.hash.startswith("$argon2")

        # Sign in with the new password and a code from the authenticator app.
        await clock.advance(timedelta(seconds=30))
        signed_in = await client.post(
            "/auth/sign-in",
            json={"user": "bob", "password": new_password, "code": totp(secret, at=clock.now())},
        )
        assert signed_in.status_code == 200, signed_in.text
        # And with one of the recovery codes.
        await clock.advance(timedelta(seconds=30))
        recovered = await client.post(
            "/auth/sign-in",
            json={"user": "bob", "password": new_password, "code": codes[0]},
        )
        assert recovered.status_code == 200, recovered.text


async def test_adding_a_password_leaves_the_person_a_notice_of_their_own_change(
    tmp_path: Path,
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        started = await client.post(
            "/auth/account/password/setup", json={}, headers=write_headers(cookie)
        )
        assert started.status_code == 200, started.text
        secret = started.json()["secret"]
        await clock.advance(timedelta(seconds=30))
        confirmed = await client.post(
            "/auth/account/password/confirm",
            json={"password": "a brand new password", "code": totp(secret, at=clock.now())},
            headers=write_headers(cookie),
        )
        assert confirmed.status_code == 200, confirmed.text
        notices = await hub.list_records(AccessNotice, RecordQuery(where={"user_id": bob.id}))
        [notice] = [one for one in notices if one.what is AccessNoticeKind.PASSWORD_ADDED]
        assert notice.by == "bob"
        listed = await client.get("/hub/notices", headers=write_headers(cookie))
        assert listed.status_code == 200, listed.text
        assert listed.json()["unseen"] >= 1
        [listed_notice] = [
            one for one in listed.json()["notices"] if one["what"] == "password_added"
        ]
        assert listed_notice["seen"] is False
        seen = await client.post("/hub/notices/seen", headers=write_headers(cookie), json={})
        assert seen.status_code == 200, seen.text
        cleared = await client.get("/hub/notices", headers=write_headers(cookie))
        assert all(one["seen"] for one in cleared.json()["notices"])


async def test_adding_a_password_stores_nothing_until_the_code_is_right(
    tmp_path: Path,
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        started = await client.post(
            "/auth/account/password/setup", json={}, headers=write_headers(cookie)
        )
        assert started.status_code == 200, started.text
        secret = started.json()["secret"]
        await clock.advance(timedelta(seconds=30))
        code = totp(secret, at=clock.now())
        wrong = "000000" if code != "000000" else "111111"
        refused = await client.post(
            "/auth/account/password/confirm",
            json={"password": "a brand new password", "code": wrong},
            headers=write_headers(cookie),
        )
        assert refused.status_code == 401, refused.text
        assert "not valid" in refused.text
        weak = await client.post(
            "/auth/account/password/confirm",
            json={"password": "short", "code": code},
            headers=write_headers(cookie),
        )
        assert weak.status_code == 400, weak.text
        assert "at least 8 characters" in weak.text
        assert (
            await hub.list_records(PasswordCredential, RecordQuery(where={"user_id": bob.id})) == []
        )
        assert await hub.list_records(TotpCredential, RecordQuery(where={"user_id": bob.id})) == []
        account = await client.get("/auth/account", headers=write_headers(cookie))
        assert account.status_code == 200, account.text
        assert account.json()["has_password"] is False
        assert account.json()["totp"] == {"configured": False, "confirmed": False}
        # A wrong code does not use up the right one: the same code still confirms.
        confirmed = await client.post(
            "/auth/account/password/confirm",
            json={"password": "a brand new password", "code": code},
            headers=write_headers(cookie),
        )
        assert confirmed.status_code == 200, confirmed.text


async def test_an_expired_password_setup_stores_nothing_and_a_new_one_replaces_it(
    tmp_path: Path,
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        first = await client.post(
            "/auth/account/password/setup", json={}, headers=write_headers(cookie)
        )
        assert first.status_code == 200, first.text
        await clock.advance(timedelta(seconds=30))
        first_code = totp(first.json()["secret"], at=clock.now())
        second = await client.post(
            "/auth/account/password/setup", json={}, headers=write_headers(cookie)
        )
        assert second.status_code == 200, second.text
        second_secret = second.json()["secret"]
        assert second_secret != first.json()["secret"]
        # The earlier setup's secret no longer works.
        stale = await client.post(
            "/auth/account/password/confirm",
            json={"password": "a brand new password", "code": first_code},
            headers=write_headers(cookie),
        )
        assert stale.status_code == 401, stale.text
        # A setup left longer than its lifetime expires and stores nothing (confirming it's
        # you again with the passkey, since a confirmation also lasts only ten minutes).
        await clock.advance(timedelta(minutes=16))
        confirm_options = await client.post(
            "/auth/account/confirm/options", json={}, headers=write_headers(cookie)
        )
        assert confirm_options.status_code == 200, confirm_options.text
        confirmed_again = await client.post(
            "/auth/account/confirm",
            json={"credential": auth.authenticate(confirm_options.json()["passkey"])},
            headers=write_headers(cookie),
        )
        assert confirmed_again.status_code == 200, confirmed_again.text
        expired = await client.post(
            "/auth/account/password/confirm",
            json={"password": "a brand new password", "code": totp(second_secret, at=clock.now())},
            headers=write_headers(cookie),
        )
        assert expired.status_code == 404, expired.text
        assert "expired" in expired.text.lower()
        assert (
            await hub.list_records(PasswordCredential, RecordQuery(where={"user_id": bob.id})) == []
        )
        assert await hub.list_records(TotpCredential, RecordQuery(where={"user_id": bob.id})) == []


async def test_adding_a_password_is_refused_when_the_account_has_one(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, clock, _app):
        cookie = session_cookie(await sign_in(client, clock))
        client.cookies.clear()
        started = await client.post(
            "/auth/account/password/setup", json={}, headers=write_headers(cookie)
        )
        assert started.status_code == 403, started.text
        assert "already has a password" in started.text
        confirmed = await client.post(
            "/auth/account/password/confirm",
            json={"password": "another password", "code": "123456"},
            headers=write_headers(cookie),
        )
        assert confirmed.status_code == 403, confirmed.text
        assert "already has a password" in confirmed.text
        # The old password still works.
        await clock.advance(timedelta(seconds=30))
        old = await sign_in(client, clock)
        assert old.status_code == 200, old.text


async def test_adding_a_password_is_refused_for_tokens_agents_and_the_api_key(
    tmp_path: Path,
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        personal = (
            await AccessTokens(hub, clock=clock).issue(
                "bob", "laptop", scopes=["admin"], workspaces=None
            )
        ).token
        agent = "udl_agent_not-a-real-token"
        for path in ("/auth/account/password/setup", "/auth/account/password/confirm"):
            body: dict[str, object] = (
                {}
                if path.endswith("/setup")
                else {"password": "a brand new password", "code": "123456"}
            )
            for token in (personal, agent):
                with_cookie = await client.post(
                    path,
                    json=body,
                    headers={**write_headers(cookie), "Authorization": f"Bearer {token}"},
                )
                assert with_cookie.status_code == 403, (path, token, with_cookie.text)
                assert "token" in with_cookie.text.lower()
                bare = await client.post(
                    path,
                    json=body,
                    headers={"Authorization": f"Bearer {token}", "Origin": ORIGIN},
                )
                assert bare.status_code == 403, (path, token, bare.text)
            by_key = await client.post(path, json=body, headers={**HEADERS, "Origin": ORIGIN})
            assert by_key.status_code == 401, (path, by_key.text)
            anonymous = await client.post(path, json=body, headers={"Origin": ORIGIN})
            assert anonymous.status_code == 401, (path, anonymous.text)
        assert (
            await hub.list_records(PasswordCredential, RecordQuery(where={"user_id": bob.id})) == []
        )
        assert await hub.list_records(TotpCredential, RecordQuery(where={"user_id": bob.id})) == []


async def test_the_audit_log_says_a_password_was_added_and_nothing_of_it(tmp_path: Path) -> None:
    from udl.audit.log import AuditLog

    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        turned_on = await client.post("/hub/audit", json={"enabled": True}, headers=HEADERS)
        assert turned_on.status_code == 200, turned_on.text
        _bob, cookie = await passkey_person(client, hub, auth)
        started = await client.post(
            "/auth/account/password/setup", json={}, headers=write_headers(cookie)
        )
        assert started.status_code == 200, started.text
        secret = started.json()["secret"]
        password = "the password to keep out of the audit log"  # noqa: S105
        await clock.advance(timedelta(seconds=30))
        code = totp(secret, at=clock.now())
        confirmed = await client.post(
            "/auth/account/password/confirm",
            json={"password": password, "code": code},
            headers=write_headers(cookie),
        )
        assert confirmed.status_code == 200, confirmed.text
        codes = confirmed.json()["recovery_codes"]
        entries = await AuditLog(hub, "hub").entries()
    added = [one for one in entries if one.action == "account.password_added"]
    assert len(added) == 1
    entry = added[0]
    assert entry.actor == "user:bob"
    assert entry.target is not None
    assert entry.target.kind == "user"
    assert entry.target.key == "bob"
    assert entry.request == {}
    text = entry.model_dump_json()
    for value in (password, secret, code, *codes):
        assert value not in text


async def test_the_audit_log_leaves_out_adding_a_password_when_changes_are_off(
    tmp_path: Path,
) -> None:
    from udl.audit.log import AuditLog

    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        turned_on = await client.post("/hub/audit", json={"enabled": True}, headers=HEADERS)
        assert turned_on.status_code == 200, turned_on.text
        choices = await client.post("/hub/audit/choices", json={"changes": False}, headers=HEADERS)
        assert choices.status_code == 200, choices.text
        _bob, cookie = await passkey_person(client, hub, auth)
        started = await client.post(
            "/auth/account/password/setup", json={}, headers=write_headers(cookie)
        )
        assert started.status_code == 200, started.text
        secret = started.json()["secret"]
        await clock.advance(timedelta(seconds=30))
        confirmed = await client.post(
            "/auth/account/password/confirm",
            json={"password": "a brand new password", "code": totp(secret, at=clock.now())},
            headers=write_headers(cookie),
        )
        assert confirmed.status_code == 200, confirmed.text
        entries = await AuditLog(hub, "hub").entries()
    assert not [one for one in entries if one.action == "account.password_added"]


async def test_two_password_additions_at_the_same_moment_store_one_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time as clock_time

    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        started = await client.post(
            "/auth/account/password/setup", json={}, headers=write_headers(cookie)
        )
        assert started.status_code == 200, started.text
        secret = started.json()["secret"]
        await clock.advance(timedelta(seconds=30))
        code = totp(secret, at=clock.now())

        def slow_hash(password: str) -> str:
            clock_time.sleep(0.3)
            return hash_password(password)

        monkeypatch.setattr("udl.interfaces.web.people.hash_password", slow_hash)
        first, second = await asyncio.gather(
            client.post(
                "/auth/account/password/confirm",
                json={"password": "a brand new password", "code": code},
                headers=write_headers(cookie),
            ),
            client.post(
                "/auth/account/password/confirm",
                json={"password": "another brand new password", "code": code},
                headers=write_headers(cookie),
            ),
        )
        assert sorted([first.status_code, second.status_code]) == [200, 404], (
            first.text,
            second.text,
        )
        records = await hub.list_records(PasswordCredential, RecordQuery(where={"user_id": bob.id}))
        assert len(records) == 1


async def test_a_password_addition_that_cannot_be_stored_can_be_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        started = await client.post(
            "/auth/account/password/setup", json={}, headers=write_headers(cookie)
        )
        assert started.status_code == 200, started.text
        secret = started.json()["secret"]
        await clock.advance(timedelta(seconds=30))
        code = totp(secret, at=clock.now())
        original = hub.upsert_records
        failed = False

        async def failing(records: list[Record]) -> list[Record]:
            nonlocal failed
            if not failed and any(isinstance(record, PasswordCredential) for record in records):
                failed = True
                raise RuntimeError("the store failed")
            return await original(records)

        monkeypatch.setattr(hub, "upsert_records", failing)
        with pytest.raises(RuntimeError):
            await client.post(
                "/auth/account/password/confirm",
                json={"password": "a brand new password", "code": code},
                headers=write_headers(cookie),
            )
        assert (
            await hub.list_records(PasswordCredential, RecordQuery(where={"user_id": bob.id})) == []
        )
        assert await hub.list_records(TotpCredential, RecordQuery(where={"user_id": bob.id})) == []
        retry = await client.post(
            "/auth/account/password/confirm",
            json={"password": "a brand new password", "code": code},
            headers=write_headers(cookie),
        )
        assert retry.status_code == 200, retry.text
        assert (
            len(await hub.list_records(PasswordCredential, RecordQuery(where={"user_id": bob.id})))
            == 1
        )


FIREFOX_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:120.0) Gecko/20100101 Firefox/120.0"


def waiting_cookie_headers(answer: httpx.Response) -> list[str]:
    return [
        header
        for header in answer.headers.get_list("set-cookie")
        if header.startswith(f"{DEVICE_WAITING_COOKIE}=")
    ]


def waiting_cookie(answer: httpx.Response, *, secure: bool = False) -> str:
    for header in waiting_cookie_headers(answer):
        value = header.split(";", 1)[0].split("=", 1)[1]
        assert "HttpOnly" in header
        assert ("Secure" in header) is secure
        assert "SameSite=strict" in header or "samesite=strict" in header
        assert "Path=/auth/device" in header
        return value
    raise AssertionError(
        f"no {DEVICE_WAITING_COOKIE} cookie in {answer.headers.get_list('set-cookie')}"
    )


def cleared_waiting_cookie(answer: httpx.Response, *, secure: bool = False) -> None:
    headers = waiting_cookie_headers(answer)
    assert headers, (
        f"no cleared {DEVICE_WAITING_COOKIE} cookie in {answer.headers.get_list('set-cookie')}"
    )
    header = headers[0]
    assert header.split(";", 1)[0] in (
        f"{DEVICE_WAITING_COOKIE}=",
        f'{DEVICE_WAITING_COOKIE}=""',
    )
    assert "Max-Age=0" in header or "max-age=0" in header
    assert ("Secure" in header) is secure
    assert "Path=/auth/device" in header


async def start_device_sign_in(
    client: httpx.AsyncClient, *, user_agent: str = FIREFOX_UA
) -> dict[str, str]:
    started = await client.post(
        "/auth/device/start",
        json={},
        headers={"Origin": ORIGIN, "User-Agent": user_agent},
    )
    assert started.status_code == 200, started.text
    body = started.json()
    waiting = waiting_cookie(started)
    client.cookies.clear()
    assert waiting not in started.text
    return {
        "link": body["link"],
        "code": body["code"],
        "number": body["number"],
        "expires_at": body["expires_at"],
        "url": body["url"],
        "waiting": waiting,
    }


async def device_status(
    client: httpx.AsyncClient, waiting: str, *, origin: str = ORIGIN
) -> httpx.Response:
    return await client.post(
        "/auth/device/status",
        json={},
        headers={
            "Origin": origin,
            "Cookie": f"{DEVICE_WAITING_COOKIE}={waiting}",
            "User-Agent": FIREFOX_UA,
        },
    )


async def test_the_waiting_cookie_is_secure_only_over_https(tmp_path: Path) -> None:
    for public_url, origin, secure, folder in (
        (ORIGIN, ORIGIN, False, "http"),
        ("https://hub.example", "https://hub.example", True, "https"),
    ):
        home = tmp_path / folder
        home.mkdir()
        async with hub_client(home, public_url=public_url) as (
            client,
            _hub,
            _harness,
            clock,
            _app,
        ):
            signed = await sign_in(client, clock)
            assert signed.status_code == 200, signed.text
            session_name, cookie = named_session_cookie(signed)
            client.cookies.clear()
            started = await client.post(
                "/auth/device/start",
                json={},
                headers={"Origin": origin, "User-Agent": FIREFOX_UA},
            )
            assert started.status_code == 200, started.text
            waiting = waiting_cookie(started, secure=secure)
            assert started.json()["url"].startswith(f"{origin}/ui/another-device#")
            denied = await client.post(
                "/auth/device/approve",
                json={"link": started.json()["link"], "allow": False},
                headers={
                    "Cookie": f"{session_name}={cookie}",
                    CSRF_HEADER: CSRF_VALUE,
                    "Origin": origin,
                },
            )
            assert denied.status_code == 200, denied.text
            refused = await device_status(client, waiting, origin=origin)
            assert refused.status_code == 200, refused.text
            assert refused.json()["state"] == "refused"
            cleared_waiting_cookie(refused, secure=secure)


async def test_sign_in_with_another_device_from_start_to_finish(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        link, code = started["link"], started["code"]
        waiting, number = started["waiting"], started["number"]
        assert len(link) >= 32
        assert len(waiting) >= 32
        assert waiting != link
        assert len(code) == 9
        assert code[4] == "-"
        assert len(number) == 2
        assert number.isdigit()
        assert started["url"] == f"{ORIGIN}/ui/another-device#{link}"
        assert started["expires_at"] == (clock.now() + timedelta(minutes=5)).isoformat()
        assert (await device_status(client, waiting)).json() == {"state": "pending"}
        assert (
            len(await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))) == 1
        )

        # The signed-in device inspects the link: it sees which browser asks, from where and
        # when, and three numbers (not which one is the waiting browser's).
        inspected = await client.post(
            "/auth/device/inspect", json={"link": link}, headers=write_headers(cookie)
        )
        assert inspected.status_code == 200, inspected.text
        found = inspected.json()
        assert set(found) == {"browser", "address", "asked_at", "expires_at", "numbers"}
        assert found["browser"] == "Firefox on Linux"
        assert found["address"] == "127.0.0.1"
        assert found["expires_at"] == started["expires_at"]
        assert found["asked_at"] == clock.now().isoformat()
        assert len(found["numbers"]) == 3
        assert len(set(found["numbers"])) == 3
        assert all(len(one) == 2 and one.isdigit() for one in found["numbers"])
        assert number in found["numbers"]
        # Opening the link alone approves nothing.
        assert (await device_status(client, waiting)).json() == {"state": "pending"}
        assert (
            len(await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))) == 1
        )

        approved = await client.post(
            "/auth/device/approve",
            json={"link": link, "number": number},
            headers=write_headers(cookie),
        )
        assert approved.status_code == 200, approved.text
        assert approved.json() == {
            "approved": True,
            "browser": "Firefox on Linux",
            "address": "127.0.0.1",
        }
        claimed = await device_status(client, waiting)
        assert claimed.status_code == 200, claimed.text
        assert claimed.json() == {"state": "signed_in", "user": "bob"}
        cookie_a = session_cookie(claimed)
        client.cookies.clear()
        account = await client.get("/auth/account", headers=write_headers(cookie_a))
        assert account.status_code == 200, account.text
        sessions = account.json()["sessions"]
        assert len(sessions) == 2
        [new_session] = [one for one in sessions if one["user_agent"] == "Firefox on Linux"]
        assert new_session["ip"] == "127.0.0.1"
        assert new_session["current"] is True
        assert new_session["signed_in_with"] == "another_device"
        records = await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))
        [record] = [one for one in records if one.user_agent == "Firefox on Linux"]
        assert record.signed_in_with == "another_device"
        notices = await client.get("/hub/notices", headers=write_headers(cookie_a))
        assert notices.status_code == 200, notices.text
        listed = notices.json()
        assert listed["unseen"] >= 1
        [notice] = [one for one in listed["notices"] if one["what"] == "signed_in_elsewhere"]
        assert notice["by"] == "Firefox on Linux"
        assert notice["seen"] is False
        seen = await client.post("/hub/notices/seen", headers=write_headers(cookie_a), json={})
        assert seen.status_code == 200, seen.text
        assert seen.json()["unseen"] == 0
        cleared = await client.get("/hub/notices", headers=write_headers(cookie_a))
        assert all(one["seen"] for one in cleared.json()["notices"])


async def test_sign_in_with_another_device_by_typing_the_code(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        _bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        waiting, code = started["waiting"], started["code"]
        typed = f" {code.lower().replace('-', ' ')} "
        inspected = await client.post(
            "/auth/device/inspect", json={"code": typed}, headers=write_headers(cookie)
        )
        assert inspected.status_code == 200, inspected.text
        found = inspected.json()
        assert found["browser"] == "Firefox on Linux"
        assert "numbers" not in found
        approved = await client.post(
            "/auth/device/approve", json={"code": typed}, headers=write_headers(cookie)
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["approved"] is True
        claimed = await device_status(client, waiting)
        assert claimed.status_code == 200, claimed.text
        assert claimed.json() == {"state": "signed_in", "user": "bob"}


async def test_a_device_sign_in_code_expires_after_five_minutes(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        _bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        link, code, waiting, number = (
            started["link"],
            started["code"],
            started["waiting"],
            started["number"],
        )
        await clock.advance(timedelta(minutes=5, seconds=1))
        for path, body, status in (
            ("/auth/device/inspect", {"link": link}, 404),
            ("/auth/device/approve", {"link": link, "number": number}, 404),
            ("/auth/device/inspect", {"code": code}, 401),
            ("/auth/device/approve", {"code": code}, 401),
        ):
            refused = await client.post(path, json=body, headers=write_headers(cookie))
            assert refused.status_code == status, (path, refused.text)
            if status == 401:
                assert refused.json()["message"] == "That code is not right"
        assert (await device_status(client, waiting)).status_code == 404


async def test_a_device_sign_in_code_works_once(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        waiting, code = started["waiting"], started["code"]
        first = await client.post(
            "/auth/device/approve", json={"code": code}, headers=write_headers(cookie)
        )
        assert first.status_code == 200, first.text
        again = await client.post(
            "/auth/device/approve", json={"code": code}, headers=write_headers(cookie)
        )
        assert again.status_code == 404, again.text
        claimed = await device_status(client, waiting)
        assert claimed.status_code == 200, claimed.text
        reused = await device_status(client, waiting)
        assert reused.status_code == 404, reused.text
        assert (
            len(await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))) == 2
        )


async def test_a_refused_device_sign_in_creates_no_session(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        link, waiting = started["link"], started["waiting"]
        denied = await client.post(
            "/auth/device/approve",
            json={"link": link, "allow": False},
            headers=write_headers(cookie),
        )
        assert denied.status_code == 200, denied.text
        assert denied.json() == {"approved": False}
        ended = await device_status(client, waiting)
        assert ended.status_code == 200, ended.text
        assert ended.json() == {
            "state": "refused",
            "message": "The sign-in was refused on the other device.",
        }
        assert (await device_status(client, waiting)).status_code == 404
        assert (
            len(await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))) == 1
        )


async def test_wrong_device_code_answers_alike_with_or_without_a_waiting_request(
    tmp_path: Path,
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path, max_failures=100) as (client, hub, _harness, _clock, _app):
        _bob, cookie = await passkey_person(client, hub, auth)
        empty = await client.post(
            "/auth/device/inspect", json={"code": "AAAA-AAAA"}, headers=write_headers(cookie)
        )
        empty_approve = await client.post(
            "/auth/device/approve", json={"code": "AAAA-AAAA"}, headers=write_headers(cookie)
        )
        started = await start_device_sign_in(client)
        wrong = "AAAA-AAAA" if started["code"] != "AAAA-AAAA" else "BBBB-BBBB"
        waiting = await client.post(
            "/auth/device/inspect", json={"code": wrong}, headers=write_headers(cookie)
        )
        waiting_approve = await client.post(
            "/auth/device/approve", json={"code": wrong}, headers=write_headers(cookie)
        )
        assert (
            empty.status_code
            == waiting.status_code
            == empty_approve.status_code
            == waiting_approve.status_code
            == 401
        )
        assert empty.json() == waiting.json() == empty_approve.json() == waiting_approve.json()
        assert empty.json()["code"] == "unauthorized"
        assert empty.json()["message"] == "That code is not right"


async def test_wrong_device_codes_are_counted_when_no_request_waits(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path, max_failures=3) as (client, hub, _harness, _clock, _app):
        _bob, cookie = await passkey_person(client, hub, auth)
        for _ in range(3):
            refused = await client.post(
                "/auth/device/inspect", json={"code": "AAAA-AAAA"}, headers=write_headers(cookie)
            )
            assert refused.status_code == 401, refused.text
        locked = await client.post(
            "/auth/device/inspect", json={"code": "AAAA-AAAA"}, headers=write_headers(cookie)
        )
        assert locked.status_code == 429, locked.text
        started = await start_device_sign_in(client)
        locked_good = await client.post(
            "/auth/device/inspect", json={"code": started["code"]}, headers=write_headers(cookie)
        )
        assert locked_good.status_code == 429, locked_good.text


async def test_wrong_device_sign_in_codes_are_limited_like_passwords(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path, max_failures=3) as (client, hub, _harness, clock, _app):
        _bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        code = started["code"]
        wrong = "AAAA-AAAA" if code != "AAAA-AAAA" else "BBBB-BBBB"
        for _ in range(3):
            refused = await client.post(
                "/auth/device/inspect", json={"code": wrong}, headers=write_headers(cookie)
            )
            assert refused.status_code == 401, refused.text
            assert code not in refused.text
        locked = await client.post(
            "/auth/device/inspect", json={"code": code}, headers=write_headers(cookie)
        )
        assert locked.status_code == 429, locked.text
        locked_approve = await client.post(
            "/auth/device/approve", json={"code": code}, headers=write_headers(cookie)
        )
        assert locked_approve.status_code == 429, locked_approve.text
        # Another person from the same address is not locked by bob's failures: the count is
        # per person too.
        signed_in = await sign_in(client, clock)
        assert signed_in.status_code == 200, signed_in.text
        alice_cookie = session_cookie(signed_in)
        client.cookies.clear()
        allowed = await client.post(
            "/auth/device/inspect", json={"code": code}, headers=write_headers(alice_cookie)
        )
        assert allowed.status_code == 200, allowed.text
        assert (await device_status(client, started["waiting"])).status_code == 200


async def test_a_disabled_person_cannot_sign_in_with_another_device(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        link, number, waiting = started["link"], started["number"], started["waiting"]
        await hub.upsert_record(bob.model_copy(update={"status": UserStatus.DISABLED}))
        refused = await client.post(
            "/auth/device/approve",
            json={"link": link, "number": number},
            headers=write_headers(cookie),
        )
        assert refused.status_code == 401, refused.text
        sessions = await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))
        assert not [one for one in sessions if one.signed_in_with == "another_device"]
        assert (await device_status(client, waiting)).json() == {"state": "pending"}


async def test_a_person_disabled_after_approval_cannot_be_signed_in(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        link, number, waiting = started["link"], started["number"], started["waiting"]
        approved = await client.post(
            "/auth/device/approve",
            json={"link": link, "number": number},
            headers=write_headers(cookie),
        )
        assert approved.status_code == 200, approved.text
        await hub.upsert_record(bob.model_copy(update={"status": UserStatus.DISABLED}))
        refused = await device_status(client, waiting)
        assert refused.status_code == 401, refused.text
        cleared_waiting_cookie(refused)
        assert (
            len(await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))) == 1
        )


async def test_the_waiting_cookie_goes_when_the_request_is_gone(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        _bob, _cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        await clock.advance(timedelta(minutes=6))
        expired = await device_status(client, started["waiting"])
        assert expired.status_code == 404, expired.text
        cleared_waiting_cookie(expired)
        bogus = await device_status(client, "not-a-real-waiting")
        assert bogus.status_code == 404, bogus.text
        cleared_waiting_cookie(bogus)


async def test_two_device_sign_in_polls_at_once_create_one_session(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        link, number, waiting = started["link"], started["number"], started["waiting"]
        approved = await client.post(
            "/auth/device/approve",
            json={"link": link, "number": number},
            headers=write_headers(cookie),
        )
        assert approved.status_code == 200, approved.text
        first, second = await asyncio.gather(
            device_status(client, waiting), device_status(client, waiting)
        )
        assert sorted([first.status_code, second.status_code]) == [200, 404], (
            first.text,
            second.text,
        )
        assert (
            len(await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))) == 2
        )


async def test_a_device_sign_in_link_cannot_check_its_status(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        link, number, waiting = started["link"], started["number"], started["waiting"]
        assert (await device_status(client, link)).status_code == 404
        body = await client.post(
            "/auth/device/status", json={"link": link}, headers={"Origin": ORIGIN}
        )
        assert body.status_code == 404
        approved = await client.post(
            "/auth/device/approve",
            json={"link": link, "number": number},
            headers=write_headers(cookie),
        )
        assert approved.status_code == 200, approved.text
        assert (await device_status(client, link)).status_code == 404
        body_after = await client.post(
            "/auth/device/status", json={"link": link}, headers={"Origin": ORIGIN}
        )
        assert body_after.status_code == 404
        assert (await device_status(client, waiting)).json() == {
            "state": "signed_in",
            "user": "bob",
        }
        assert (
            len(await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))) == 2
        )


async def test_a_device_sign_in_waiting_secret_cannot_be_used_to_inspect_or_approve(
    tmp_path: Path,
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        waiting = started["waiting"]
        for path in ("/auth/device/inspect", "/auth/device/approve"):
            for body in ({"link": waiting}, {"waiting": waiting}, {}):
                refused = await client.post(path, json=body, headers=write_headers(cookie))
                assert refused.status_code in (400, 404), (path, body, refused.text)
            with_waiting_cookie = await client.post(
                path,
                json={},
                headers={
                    **write_headers(cookie),
                    "Cookie": f"{SESSION_COOKIE}={cookie}; {DEVICE_WAITING_COOKIE}={waiting}",
                },
            )
            assert with_waiting_cookie.status_code in (400, 404), with_waiting_cookie.text
        assert (await device_status(client, waiting)).json() == {"state": "pending"}
        assert (
            len(await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))) == 1
        )


async def test_another_browser_without_the_waiting_cookie_gets_nothing(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        _bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        link, number, waiting = started["link"], started["number"], started["waiting"]
        approved = await client.post(
            "/auth/device/approve",
            json={"link": link, "number": number},
            headers=write_headers(cookie),
        )
        assert approved.status_code == 200, approved.text
        without = await client.post("/auth/device/status", json={}, headers={"Origin": ORIGIN})
        assert without.status_code == 404
        other = await device_status(client, "not-the-waiting-secret")
        assert other.status_code == 404
        assert (await device_status(client, waiting)).json()["state"] == "signed_in"


async def test_a_wrong_number_ends_the_device_sign_in_request(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        link, number, waiting = started["link"], started["number"], started["waiting"]
        inspected = await client.post(
            "/auth/device/inspect", json={"link": link}, headers=write_headers(cookie)
        )
        assert inspected.status_code == 200, inspected.text
        numbers = inspected.json()["numbers"]
        wrong = next(one for one in numbers if one != number)
        refused = await client.post(
            "/auth/device/approve",
            json={"link": link, "number": wrong},
            headers=write_headers(cookie),
        )
        assert refused.status_code == 401, refused.text
        assert "number" in refused.text.lower()
        ended = await device_status(client, waiting)
        assert ended.status_code == 200, ended.text
        assert ended.json() == {
            "state": "refused",
            "message": "The sign-in was refused on the other device.",
        }
        assert (await device_status(client, waiting)).status_code == 404
        again = await client.post(
            "/auth/device/approve",
            json={"link": link, "number": number},
            headers=write_headers(cookie),
        )
        assert again.status_code == 404
        assert (
            len(await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))) == 1
        )


async def test_starting_device_sign_ins_is_limited_per_address(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, _clock, _app):
        for _ in range(5):
            await start_device_sign_in(client)
        refused = await client.post(
            "/auth/device/start",
            json={},
            headers={"Origin": ORIGIN, "User-Agent": FIREFOX_UA},
        )
        assert refused.status_code == 429, refused.text
        assert len(refused.json()["message"]) > 0
        assert refused.json()["message"] != "Too many sign-in attempts: try again later"


async def test_starting_device_sign_ins_is_limited_in_all(tmp_path: Path) -> None:
    async with hub_client(tmp_path) as (_client, _hub, _harness, _clock, app):
        for index in range(100):
            address = f"10.0.0.{index + 1}"
            transport = httpx.ASGITransport(app=app, client=(address, 1234))
            async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as one:
                for _ in range(5):
                    started = await one.post(
                        "/auth/device/start",
                        json={},
                        headers={"Origin": ORIGIN, "User-Agent": FIREFOX_UA},
                    )
                    assert started.status_code == 200, (address, started.text)
                    # (Each request is another browser: without clearing the cookie, the same
                    # browser's next request would replace its own waiting request.)
                    one.cookies.clear()
        transport = httpx.ASGITransport(app=app, client=("10.0.1.1", 1234))
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as one:
            refused = await one.post(
                "/auth/device/start",
                json={},
                headers={"Origin": ORIGIN, "User-Agent": FIREFOX_UA},
            )
            assert refused.status_code == 429, refused.text
            assert len(refused.json()["message"]) > 0


async def test_wrong_device_sign_in_codes_count_per_address(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path, max_failures=100, max_address_failures=3) as (
        client,
        hub,
        _harness,
        _clock,
        _app,
    ):
        _bob, cookie = await passkey_person(client, hub, auth)
        _carol, carol_cookie = await passkey_person(client, hub, authenticator(), handle="carol")
        started = await start_device_sign_in(client)
        code = started["code"]
        wrong = "AAAA-AAAA" if code != "AAAA-AAAA" else "BBBB-BBBB"
        for _ in range(3):
            refused = await client.post(
                "/auth/device/inspect", json={"code": wrong}, headers=write_headers(cookie)
            )
            assert refused.status_code == 401, refused.text
        # The address is locked for another signed-in person too.
        locked = await client.post(
            "/auth/device/inspect", json={"code": code}, headers=write_headers(carol_cookie)
        )
        assert locked.status_code == 429, locked.text


async def test_an_approval_is_not_good_after_the_approving_session_ends(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        bob, cookie = await passkey_person(client, hub, auth)
        sessions = await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))
        assert len(sessions) == 1
        approver_session = sessions[0]
        started = await start_device_sign_in(client)
        link, number, waiting = started["link"], started["number"], started["waiting"]
        approved = await client.post(
            "/auth/device/approve",
            json={"link": link, "number": number},
            headers=write_headers(cookie),
        )
        assert approved.status_code == 200, approved.text
        ended = await client.delete(
            f"/auth/account/sessions/{approver_session.id}", headers=write_headers(cookie)
        )
        assert ended.status_code == 200, ended.text
        refused = await device_status(client, waiting)
        assert refused.status_code == 401, refused.text
        cleared_waiting_cookie(refused)
        assert (
            len(await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))) == 0
        )


async def test_device_sign_in_is_refused_for_tokens_agents_and_the_api_key(
    tmp_path: Path,
) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        _bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        link, number = started["link"], started["number"]
        personal = (
            await AccessTokens(hub, clock=clock).issue(
                "bob", "laptop", scopes=["admin"], workspaces=None
            )
        ).token
        agent = "udl_agent_not-a-real-token"
        for path in ("/auth/device/inspect", "/auth/device/approve"):
            for bearer in (personal, agent):
                with_cookie = await client.post(
                    path,
                    json={"link": link, "number": number},
                    headers={**write_headers(cookie), "Authorization": f"Bearer {bearer}"},
                )
                assert with_cookie.status_code == 403, (path, bearer, with_cookie.text)
                assert "token" in with_cookie.text.lower()
                bare = await client.post(
                    path,
                    json={"link": link, "number": number},
                    headers={"Authorization": f"Bearer {bearer}", "Origin": ORIGIN},
                )
                assert bare.status_code == 403, (path, bare.text)
            by_key = await client.post(
                path, json={"link": link, "number": number}, headers={**HEADERS, "Origin": ORIGIN}
            )
            assert by_key.status_code == 401, (path, by_key.text)
            anonymous = await client.post(
                path, json={"link": link, "number": number}, headers={"Origin": ORIGIN}
            )
            assert anonymous.status_code == 401, (path, anonymous.text)


async def test_the_audit_log_names_the_person_for_a_device_sign_in_and_never_the_code(
    tmp_path: Path,
) -> None:
    from udl.audit.log import AuditLog

    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        turned_on = await client.post("/hub/audit", json={"enabled": True}, headers=HEADERS)
        assert turned_on.status_code == 200, turned_on.text
        _bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        link, code, waiting, number = (
            started["link"],
            started["code"],
            started["waiting"],
            started["number"],
        )
        approved = await client.post(
            "/auth/device/approve",
            json={"link": link, "number": number},
            headers=write_headers(cookie),
        )
        assert approved.status_code == 200, approved.text
        before = await AuditLog(hub, "hub").entries()
        assert not [one for one in before if one.action == "account.signed_in_with_device"]
        claimed = await device_status(client, waiting)
        assert claimed.status_code == 200, claimed.text
        assert claimed.json()["state"] == "signed_in"
        cleared_waiting_cookie(claimed)
        entries = await AuditLog(hub, "hub").entries()
    signed_in = [one for one in entries if one.action == "account.signed_in_with_device"]
    assert len(signed_in) == 1
    entry = signed_in[0]
    assert entry.actor == "user:bob"
    assert entry.target is not None
    assert entry.target.kind == "user"
    assert entry.target.key == "bob"
    assert entry.request == {}
    assert entry.origin.user_agent == FIREFOX_UA
    text = entry.model_dump_json()
    for value in (link, waiting, code, code.replace("-", "")):
        assert value not in text


async def test_the_audit_log_leaves_out_device_sign_in_when_sign_ins_are_off(
    tmp_path: Path,
) -> None:
    from udl.audit.log import AuditLog

    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        turned_on = await client.post("/hub/audit", json={"enabled": True}, headers=HEADERS)
        assert turned_on.status_code == 200, turned_on.text
        choices = await client.post("/hub/audit/choices", json={"sign_ins": False}, headers=HEADERS)
        assert choices.status_code == 200, choices.text
        _bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        approved = await client.post(
            "/auth/device/approve",
            json={"link": started["link"], "number": started["number"]},
            headers=write_headers(cookie),
        )
        assert approved.status_code == 200, approved.text
        claimed = await device_status(client, started["waiting"])
        assert claimed.status_code == 200, claimed.text
        assert claimed.json()["state"] == "signed_in"
        entries = await AuditLog(hub, "hub").entries()
    assert not [one for one in entries if one.action == "account.signed_in_with_device"]


async def test_every_look_shows_the_same_three_numbers(tmp_path: Path) -> None:
    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, _clock, _app):
        _bob, cookie = await passkey_person(client, hub, auth)
        started = await start_device_sign_in(client)
        link, number = started["link"], started["number"]
        looks: list[list[str]] = []
        for _ in range(3):
            inspected = await client.post(
                "/auth/device/inspect", json={"link": link}, headers=write_headers(cookie)
            )
            assert inspected.status_code == 200, inspected.text
            looks.append(inspected.json()["numbers"])
        assert looks[0] == looks[1] == looks[2]
        assert len(set(looks[0])) == 3
        assert number in looks[0]


async def test_two_people_approving_at_once_approve_once_and_audit_once(tmp_path: Path) -> None:
    from udl.audit.log import AuditLog

    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        turned_on = await client.post("/hub/audit", json={"enabled": True}, headers=HEADERS)
        assert turned_on.status_code == 200, turned_on.text
        _bob, bob_cookie = await passkey_person(client, hub, auth)
        signed_in = await sign_in(client, clock)
        assert signed_in.status_code == 200, signed_in.text
        alice_cookie = session_cookie(signed_in)
        client.cookies.clear()
        started = await start_device_sign_in(client)
        link, number = started["link"], started["number"]
        first, second = await asyncio.gather(
            client.post(
                "/auth/device/approve",
                json={"link": link, "number": number},
                headers=write_headers(bob_cookie),
            ),
            client.post(
                "/auth/device/approve",
                json={"link": link, "number": number},
                headers=write_headers(alice_cookie),
            ),
        )
        assert sorted([first.status_code, second.status_code]) == [200, 404], (
            first.text,
            second.text,
        )
        claimed = await device_status(client, started["waiting"])
        assert claimed.status_code == 200, claimed.text
        assert claimed.json()["state"] == "signed_in"
        entries = await AuditLog(hub, "hub").entries()
        signed = [one for one in entries if one.action == "account.signed_in_with_device"]
        assert len(signed) == 1
        records = await hub.list_records(PersonSession, RecordQuery())
        assert len([one for one in records if one.signed_in_with == "another_device"]) == 1


async def test_the_audit_log_records_a_device_sign_in_only_when_the_waiting_browser_signs_in(
    tmp_path: Path,
) -> None:
    from udl.audit.log import AuditLog

    auth = authenticator()
    async with hub_client(tmp_path) as (client, hub, _harness, clock, _app):
        turned_on = await client.post("/hub/audit", json={"enabled": True}, headers=HEADERS)
        assert turned_on.status_code == 200, turned_on.text
        bob, cookie = await passkey_person(client, hub, auth)
        sessions = await hub.list_records(PersonSession, RecordQuery(where={"user_id": bob.id}))
        assert len(sessions) == 1
        approver_session = sessions[0]
        # Approved, then the approver signed out before the waiting browser asked again.
        ended_start = await start_device_sign_in(client)
        approved = await client.post(
            "/auth/device/approve",
            json={"link": ended_start["link"], "number": ended_start["number"]},
            headers=write_headers(cookie),
        )
        assert approved.status_code == 200, approved.text
        ended = await client.delete(
            f"/auth/account/sessions/{approver_session.id}", headers=write_headers(cookie)
        )
        assert ended.status_code == 200, ended.text
        refused = await device_status(client, ended_start["waiting"])
        assert refused.status_code == 401, refused.text
        entries = await AuditLog(hub, "hub").entries()
        assert not [one for one in entries if one.action == "account.signed_in_with_device"]
        # Approved, and the waiting browser never asks again.
        signed = await sign_in(client, clock)
        assert signed.status_code == 200, signed.text
        alice_cookie = session_cookie(signed)
        client.cookies.clear()
        never_start = await start_device_sign_in(client)
        approved = await client.post(
            "/auth/device/approve",
            json={"link": never_start["link"], "number": never_start["number"]},
            headers=write_headers(alice_cookie),
        )
        assert approved.status_code == 200, approved.text
        entries = await AuditLog(hub, "hub").entries()
        assert not [one for one in entries if one.action == "account.signed_in_with_device"]
        # The good way: the waiting browser asks again and signs in.
        good = await start_device_sign_in(client)
        approved = await client.post(
            "/auth/device/approve",
            json={"link": good["link"], "number": good["number"]},
            headers=write_headers(alice_cookie),
        )
        assert approved.status_code == 200, approved.text
        claimed = await device_status(client, good["waiting"])
        assert claimed.status_code == 200, claimed.text
        assert claimed.json()["state"] == "signed_in"
        entries = await AuditLog(hub, "hub").entries()
        signed_in = [one for one in entries if one.action == "account.signed_in_with_device"]
        assert len(signed_in) == 1
        assert signed_in[0].actor == "user:alice"
        assert signed_in[0].origin.user_agent == FIREFOX_UA


async def test_starting_again_from_the_same_browser_replaces_its_waiting_request(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, _hub, _harness, _clock, _app):
        first = await start_device_sign_in(client)
        waiting = first["waiting"]
        for _ in range(5):
            started = await client.post(
                "/auth/device/start",
                json={},
                headers={
                    "Origin": ORIGIN,
                    "User-Agent": FIREFOX_UA,
                    "Cookie": f"{DEVICE_WAITING_COOKIE}={waiting}",
                },
            )
            assert started.status_code == 200, started.text
            waiting = waiting_cookie(started)
        assert (await device_status(client, first["waiting"])).status_code == 404
        assert (await device_status(client, waiting)).json() == {"state": "pending"}
        # Replacing the browser's own request does not free a place for another browser
        # from the same address beyond the limit.
        for _ in range(4):
            await start_device_sign_in(client)
        refused = await client.post(
            "/auth/device/start",
            json={},
            headers={"Origin": ORIGIN, "User-Agent": FIREFOX_UA},
        )
        assert refused.status_code == 429, refused.text
