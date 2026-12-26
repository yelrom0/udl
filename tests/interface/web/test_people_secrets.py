"""
-------------------------
- test_people_secrets.py -
-------------------------

32.12: no password, TOTP secret, recovery code, session cookie, personal token or OAuth token
is logged or stored in the clear on a hub. The test walks through every way a secret comes in
or goes out, then checks every captured value against the log records, every table of the hub's
SQLite database, and the workspace's events (and any audit records).
"""

# System Imports
import base64
import hashlib
import logging
import re
import secrets
import sqlite3
import traceback
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager, closing
from datetime import timedelta
from pathlib import Path
from typing import Final
from urllib.parse import parse_qs, urlsplit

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
from udl.db.records import RecordQuery
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.interfaces.web.sessions import (
    CSRF_HEADER,
    CSRF_VALUE,
    DEVICE_WAITING_COOKIE,
    SESSION_COOKIE,
)
from udl.people.records import (
    Invite,
    Membership,
    PasswordCredential,
    Role,
    TotpCredential,
    User,
    UserStatus,
)
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import DATABASES
from udl.plugins.secrets.base import SecretRef

KEY: Final = "s3cret"
HEADERS: Final = {"X-API-Key": KEY}
ORIGIN: Final = "http://localhost:8765"
PASSWORD: Final = "correct horse battery staple"  # noqa: S105
SECRET: Final = "JBSWY3DPEHPK3PXP"  # noqa: S105
RECOVERY: Final = "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE"
TOTP_REF: Final = SecretRef.of("hub", "auth", "alice", "totp")
MCP_HEADERS: Final = {"Accept": "application/json, text/event-stream"}
INITIALIZE: Final = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


def hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [
                {
                    "name": "hub",
                    "plugin": "sqlite",
                    "url": f"sqlite:///{tmp_path / 'hub.db'}",
                    "primary": True,
                }
            ],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
            "public_url": ORIGIN,
            "oauth": {"enabled": True, "registration": "open"},
            "auth": {"max_failures": 10, "lockout": "15m"},
        }
    )


async def add_alice(hub: DBManager, harness: Harness) -> User:
    user = await hub.upsert_record(
        User(
            handle="alice",
            display_name="Alice",
            email="alice@example.com",
            status=UserStatus.ACTIVE,
            hub_admin=True,
        )
    )
    await hub.upsert_record(
        PasswordCredential(user="alice", user_id=user.id, hash=hash_password(PASSWORD))
    )
    ref = SecretRef.of("hub", "auth", "alice", "totp")
    await harness.secrets.set(ref, SecretStr(SECRET))
    await hub.upsert_record(
        TotpCredential(
            user="alice",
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
        hub=hub_settings(tmp_path),
        web=WebSettings(enabled=True),
    )
    harness.registry.register(DATABASES, SQLitePlugin)
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        hub = app.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="default"))
        await add_alice(hub, harness)
        await hub.upsert_record(Membership(user="alice", workspace="default", role=Role.OWNER))
        yield client, hub, harness, clock, app


def session_cookie(answer: httpx.Response) -> str:
    for header in answer.headers.get_list("set-cookie"):
        if header.startswith(f"{SESSION_COOKIE}="):
            return header.split(";", 1)[0].split("=", 1)[1]
    raise AssertionError(f"no {SESSION_COOKIE} cookie in {answer.headers.get_list('set-cookie')}")


def waiting_cookie(answer: httpx.Response) -> str:
    for header in answer.headers.get_list("set-cookie"):
        if header.startswith(f"{DEVICE_WAITING_COOKIE}="):
            return header.split(";", 1)[0].split("=", 1)[1]
    raise AssertionError(
        f"no {DEVICE_WAITING_COOKIE} cookie in {answer.headers.get_list('set-cookie')}"
    )


def write_headers(cookie: str) -> dict[str, str]:
    return {
        "Cookie": f"{SESSION_COOKIE}={cookie}",
        CSRF_HEADER: CSRF_VALUE,
        "Origin": ORIGIN,
    }


@pytest.fixture
def enable_all_logging(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Every logger at DEBUG, propagating to the root that `caplog` captures, and put back."""
    root = logging.getLogger()
    previous_root_level = root.level
    previous = [
        (logger, logger.level, logger.propagate)
        for logger in list(logging.root.manager.loggerDict.values())
        if isinstance(logger, logging.Logger)
    ]
    caplog.set_level(logging.DEBUG)
    root.setLevel(logging.DEBUG)
    for logger, _, _ in previous:
        logger.setLevel(logging.DEBUG)
        logger.propagate = True
    try:
        yield
    finally:
        for logger, level, propagate in previous:
            logger.setLevel(level)
            logger.propagate = propagate
        root.setLevel(previous_root_level)


def _record_texts(record: logging.LogRecord) -> Iterator[str]:
    yield record.getMessage()
    yield repr(record.args)
    if record.exc_info is not None and record.exc_info[0] is not None:
        yield "".join(traceback.format_exception(*record.exc_info))
    if record.exc_text:
        yield record.exc_text


_DIGITS: Final = re.compile(r"^[0-9]+$")


def secret_in_text(secret: str, text: str) -> bool:
    """Whether a secret is in a text; a six-digit code must stand alone, not inside a hash/time."""
    if _DIGITS.fullmatch(secret) is not None:
        return re.search(rf"(?<![0-9A-Za-z.]){re.escape(secret)}(?![0-9A-Za-z])", text) is not None
    return secret in text


def secret_in_logs(secret: str, records: list[logging.LogRecord]) -> bool:
    return any(secret_in_text(secret, text) for record in records for text in _record_texts(record))


def assert_no_secret_logged(values: dict[str, str], records: list[logging.LogRecord]) -> None:
    for label, secret in values.items():
        for record in records:
            assert not secret_in_logs(secret, [record]), (
                f"the {label} appeared in log record {record.name} ({record.levelname})"
            )


def sqlite_texts(path: Path) -> Iterator[tuple[str, str]]:
    """Every value in every table of the SQLite file, with its table's name."""
    with closing(sqlite3.connect(path)) as connection:
        tables = [
            row[0]
            for row in connection.execute(
                "select name from sqlite_master where type = 'table' order by name"
            )
        ]
        for table in tables:
            quoted = '"' + str(table).replace('"', '""') + '"'
            for row in connection.execute(f"select * from {quoted}"):  # noqa: S608
                for value in row:
                    if value is None:
                        continue
                    if isinstance(value, bytes):
                        yield str(table), value.decode("utf-8", errors="ignore")
                    else:
                        yield str(table), str(value)


def assert_no_secret_in_databases(values: dict[str, str], paths: list[Path]) -> None:
    for path in paths:
        if not path.exists():
            continue
        for label, secret in values.items():
            for table, text in sqlite_texts(path):
                assert not secret_in_text(secret, text), (
                    f"the {label} appeared in {path.name}, table {table}"
                )


async def test_no_password_code_or_token_is_logged_or_stored(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, enable_all_logging: None
) -> None:
    async with hub_client(tmp_path) as (client, hub, harness, clock, _app):
        values: dict[str, str] = {}

        def remember(label: str, value: str) -> None:
            assert value, label
            assert value not in values.values(), label
            values[label] = value

        # 1. An invitation is accepted: its token, password, TOTP secret, code and ten recovery
        # codes.
        invite_token = "invite-token-32.12-UNIQUE-0001"  # noqa: S105
        remember("invitation token", invite_token)
        await hub.upsert_record(
            Invite(
                workspace="default",
                role=Role.MEMBER,
                email="bob@example.com",
                token_hash=hashlib.sha256(invite_token.encode()).hexdigest(),
                created_by="alice",
            )
        )
        lookup = await client.post("/auth/invite/lookup", json={"token": invite_token})
        assert lookup.status_code == 200, lookup.text
        options = await client.post("/auth/invite/password/options", json={"token": invite_token})
        assert options.status_code == 200, options.text
        invite_secret = options.json()["secret"]
        remember("invitation TOTP secret", invite_secret)
        await clock.advance(timedelta(seconds=30))
        invite_code = totp(invite_secret, at=clock.now())
        remember("invitation TOTP code", invite_code)
        accept_password = "Accept Password 32.12 #2!"  # noqa: S105
        remember("invitation password", accept_password)
        accepted = await client.post(
            "/auth/invite/accept",
            json={
                "token": invite_token,
                "handle": "bob",
                "display_name": "Bob",
                "password": accept_password,
                "code": invite_code,
            },
        )
        assert accepted.status_code == 200, accepted.text
        accepted_body = accepted.json()
        accept_recovery_codes = accepted_body["recovery_codes"]
        assert len(accept_recovery_codes) == 10
        for index, code in enumerate(accept_recovery_codes):
            remember(f"invitation recovery code {index}", code)
        accept_cookie = session_cookie(accepted)
        remember("session cookie from invitation", accept_cookie)

        # 2. Signing in: right, a wrong password, a wrong code, and a recovery code.
        await clock.advance(timedelta(seconds=30))
        sign_in_code = totp(invite_secret, at=clock.now())
        remember("sign-in TOTP code", sign_in_code)
        right = await client.post(
            "/auth/sign-in",
            json={"user": "bob", "password": accept_password, "code": sign_in_code},
        )
        assert right.status_code == 200, right.text
        sign_in_cookie = session_cookie(right)
        remember("session cookie from sign-in", sign_in_cookie)
        wrong_password = "Wrong Password 32.12 #3!"  # noqa: S105
        wrong_code = "wrong-code-32.12-UNIQUE-4"
        remember("wrong password", wrong_password)
        remember("wrong code", wrong_code)
        bad_password = await client.post(
            "/auth/sign-in",
            json={"user": "bob", "password": wrong_password, "code": wrong_code},
        )
        assert bad_password.status_code == 401, bad_password.text
        bad_code = await client.post(
            "/auth/sign-in",
            json={"user": "bob", "password": accept_password, "code": wrong_code},
        )
        assert bad_code.status_code == 401, bad_code.text
        recovery = await client.post(
            "/auth/sign-in",
            json={"user": "bob", "password": accept_password, "code": accept_recovery_codes[0]},
        )
        assert recovery.status_code == 200, recovery.text
        recovery_cookie = session_cookie(recovery)
        remember("session cookie from recovery sign-in", recovery_cookie)

        # 2b. Signing in another device: its link, waiting cookie, code, number and session
        # cookie.
        device_started = await client.post(
            "/auth/device/start",
            json={},
            headers={"Origin": ORIGIN, "User-Agent": "Firefox/120.0"},
        )
        assert device_started.status_code == 200, device_started.text
        device_body = device_started.json()
        device_link = device_body["link"]
        device_code = device_body["code"]
        device_number = device_body["number"]
        device_waiting = waiting_cookie(device_started)
        remember("device sign-in link", device_link)
        remember("device sign-in waiting", device_waiting)
        remember("device sign-in code", device_code)
        remember("device sign-in raw code", device_code.replace("-", ""))
        device_inspect = await client.post(
            "/auth/device/inspect",
            json={"code": device_code},
            headers=write_headers(sign_in_cookie),
        )
        assert device_inspect.status_code == 200, device_inspect.text
        device_approve = await client.post(
            "/auth/device/approve",
            json={"link": device_link, "number": device_number},
            headers=write_headers(sign_in_cookie),
        )
        assert device_approve.status_code == 200, device_approve.text
        device_claimed = await client.post(
            "/auth/device/status",
            json={},
            headers={"Origin": ORIGIN, "Cookie": f"{DEVICE_WAITING_COOKIE}={device_waiting}"},
        )
        assert device_claimed.status_code == 200, device_claimed.text
        remember("session cookie from another device", session_cookie(device_claimed))

        # 3. Changing the password, a new TOTP secret, new recovery codes, and signing in with
        # them.
        new_password = "New Password 32.12 #5!"  # noqa: S105
        remember("new password", new_password)
        changed = await client.post(
            "/auth/account/password",
            json={"new_password": new_password},
            headers=write_headers(sign_in_cookie),
        )
        assert changed.status_code == 200, changed.text
        await clock.advance(timedelta(seconds=30))
        setup = await client.post(
            "/auth/account/totp/setup",
            json={},
            headers=write_headers(sign_in_cookie),
        )
        assert setup.status_code == 200, setup.text
        setup_body = setup.json()
        new_secret = setup_body["secret"]
        remember("new TOTP secret", new_secret)
        new_recovery_codes = setup_body["recovery_codes"]
        assert len(new_recovery_codes) == 10
        for index, code in enumerate(new_recovery_codes):
            remember(f"new recovery code {index}", code)
        await clock.advance(timedelta(seconds=30))
        new_totp_code = totp(new_secret, at=clock.now())
        remember("new TOTP confirmation code", new_totp_code)
        confirmed = await client.post(
            "/auth/account/totp/confirm",
            json={"code": new_totp_code},
            headers=write_headers(sign_in_cookie),
        )
        assert confirmed.status_code == 200, confirmed.text
        await clock.advance(timedelta(seconds=30))
        new_sign_in_code = totp(new_secret, at=clock.now())
        remember("new TOTP sign-in code", new_sign_in_code)
        new_right = await client.post(
            "/auth/sign-in",
            json={"user": "bob", "password": new_password, "code": new_sign_in_code},
        )
        assert new_right.status_code == 200, new_right.text
        new_cookie = session_cookie(new_right)
        remember("session cookie from new sign-in", new_cookie)

        # 4. Making and using a personal token.
        created = await client.post(
            "/auth/account/tokens",
            json={"name": "laptop", "scopes": ["read"], "workspaces": ["default"]},
            headers=write_headers(sign_in_cookie),
        )
        assert created.status_code == 201, created.text
        personal_token = created.json()["token"]
        remember("personal token", personal_token)
        used_personal = await client.get(
            "/status", headers={"Authorization": f"Bearer {personal_token}"}
        )
        assert used_personal.status_code == 200, used_personal.text

        # 5. The OAuth authorization code, access token and refresh token.
        registered = await client.post(
            "/oauth/register",
            json={
                "client_name": "32.12 app",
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
                "state": "s32",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": f"{ORIGIN}/w/default/mcp",
                "scope": "read write",
            },
        )
        assert start.status_code == 302, start.text
        location = start.headers["location"]
        assert location.startswith("/ui/authorize#")
        request_id = location.split("#", 1)[1]
        answered = await client.post(
            f"/auth/oauth/requests/{request_id}",
            json={"allow": True, "workspace": "default", "scopes": ["read", "write"]},
            headers=write_headers(sign_in_cookie),
        )
        assert answered.status_code == 200, answered.text
        redirect_to = str(answered.json()["redirect_to"])
        oauth_code = parse_qs(urlsplit(redirect_to).query)["code"][0]
        remember("OAuth authorization code", oauth_code)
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
        assert exchanged.status_code == 200, exchanged.text
        exchanged_body = exchanged.json()
        access_token = exchanged_body["access_token"]
        refresh_token = exchanged_body["refresh_token"]
        remember("OAuth access token", access_token)
        remember("OAuth refresh token", refresh_token)
        used_mcp = await client.post(
            "/w/default/mcp",
            json=INITIALIZE,
            headers={**MCP_HEADERS, "Authorization": f"Bearer {access_token}"},
        )
        assert used_mcp.status_code == 200, used_mcp.text
        refreshed = await client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
                "resource": f"{ORIGIN}/w/default/mcp",
            },
        )
        assert refreshed.status_code == 200, refreshed.text
        refreshed_body = refreshed.json()
        new_access_token = refreshed_body["access_token"]
        new_refresh_token = refreshed_body["refresh_token"]
        remember("OAuth refreshed access token", new_access_token)
        remember("OAuth rotated refresh token", new_refresh_token)
        used_new_mcp = await client.post(
            "/w/default/mcp",
            json=INITIALIZE,
            headers={**MCP_HEADERS, "Authorization": f"Bearer {new_access_token}"},
        )
        assert used_new_mcp.status_code == 200, used_new_mcp.text

        # 6. The device code and the personal token it gives.
        device_started = await client.post(
            "/oauth/device_authorization",
            data={"client_id": "udl-cli", "scope": "read write", "name": "laptop-32-12"},
        )
        assert device_started.status_code == 200, device_started.text
        device_body = device_started.json()
        device_code = device_body["device_code"]
        user_code = device_body["user_code"]
        remember("device code", device_code)
        device_page = await client.get(
            "/auth/oauth/device",
            params={"user_code": user_code},
            headers={"Cookie": f"{SESSION_COOKIE}={sign_in_cookie}"},
        )
        assert device_page.status_code == 200, device_page.text
        device_approved = await client.post(
            "/auth/oauth/device",
            params={"user_code": user_code},
            json={"allow": True, "workspace": "default", "scopes": ["read", "write"]},
            headers=write_headers(sign_in_cookie),
        )
        assert device_approved.status_code == 200, device_approved.text
        device_tokens = await client.post(
            "/oauth/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": device_code,
                "client_id": "udl-cli",
            },
        )
        assert device_tokens.status_code == 200, device_tokens.text
        device_access = device_tokens.json()["access_token"]
        remember("device access token", device_access)
        used_device = await client.get(
            "/status", headers={"Authorization": f"Bearer {device_access}"}
        )
        assert used_device.status_code == 200, used_device.text

        # 7. A refused request does not repeat the password or code that was sent: every
        # /auth/... body with a field missing, too short or too long is refused, and its text
        # holds none of the values sent.
        invalid_password = "Invalid Password 32.12 SENTINEL #7!"  # noqa: S105
        invalid_code = "invalid-code-32.12-SENTINEL-8"
        too_long_password = invalid_password + "x" * 1024
        too_long_code = invalid_code + "x" * 64
        too_long_token = "invalid-token-32.12-SENTINEL-" + "x" * 256
        too_long_name = "invalid-name-32.12-SENTINEL-" + "x" * 100
        too_long_handle = "invalid-handle-32.12-SENTINEL-" + "x" * 64
        remember("invalid-body password", invalid_password)
        remember("invalid-body code", invalid_code)
        remember("too-long password", too_long_password)
        remember("too-long code", too_long_code)
        remember("too-long token", too_long_token)
        remember("too-long name", too_long_name)
        remember("too-long handle", too_long_handle)
        invalid_cases: list[tuple[str, dict[str, object]]] = [
            # sign-in
            ("/auth/sign-in", {"password": invalid_password, "code": invalid_code}),
            ("/auth/sign-in", {"user": "bob", "code": invalid_code}),
            ("/auth/sign-in", {"user": "bob", "password": "", "code": invalid_code}),
            (
                "/auth/sign-in",
                {"user": "bob", "password": too_long_password, "code": invalid_code},
            ),
            (
                "/auth/sign-in",
                {"user": "bob", "password": invalid_password, "code": too_long_code},
            ),
            # invitations
            ("/auth/invite/lookup", {}),
            ("/auth/invite/lookup", {"token": ""}),
            ("/auth/invite/lookup", {"token": too_long_token}),
            ("/auth/invite/password/options", {}),
            ("/auth/invite/password/options", {"token": ""}),
            ("/auth/invite/password/options", {"token": too_long_token}),
            (
                "/auth/invite/accept",
                {"token": "x", "password": invalid_password, "code": invalid_code},
            ),
            (
                "/auth/invite/accept",
                {
                    "token": "x",
                    "handle": "bob",
                    "password": "short",
                    "code": invalid_code,
                },
            ),
            (
                "/auth/invite/accept",
                {
                    "token": "x",
                    "handle": "bob",
                    "password": too_long_password,
                    "code": invalid_code,
                },
            ),
            (
                "/auth/invite/accept",
                {
                    "token": "x",
                    "handle": "bob",
                    "password": invalid_password,
                    "code": too_long_code,
                },
            ),
            (
                "/auth/invite/accept",
                {
                    "token": too_long_token,
                    "handle": "bob",
                    "password": invalid_password,
                    "code": invalid_code,
                },
            ),
            ("/auth/invite/passkey/options", {"token": "x"}),
            (
                "/auth/invite/passkey/options",
                {"token": "x", "handle": too_long_handle},
            ),
            ("/auth/invite/passkey/options", {"token": too_long_token, "handle": "bob"}),
            (
                "/auth/invite/passkey/verify",
                {"token": "x", "name": "Passkey"},
            ),
            (
                "/auth/invite/passkey/verify",
                {"token": "x", "credential": {}, "name": too_long_name},
            ),
            (
                "/auth/invite/passkey/verify",
                {"token": too_long_token, "credential": {}, "name": "Passkey"},
            ),
            # sign-in resets
            ("/auth/reset/lookup", {}),
            ("/auth/reset/lookup", {"token": ""}),
            ("/auth/reset/lookup", {"token": too_long_token}),
            ("/auth/reset/password/options", {}),
            ("/auth/reset/password/options", {"token": too_long_token}),
            (
                "/auth/reset/password/accept",
                {"token": "x", "password": "short", "code": invalid_code},
            ),
            (
                "/auth/reset/password/accept",
                {"token": "x", "password": too_long_password, "code": invalid_code},
            ),
            (
                "/auth/reset/password/accept",
                {"token": "x", "password": invalid_password, "code": too_long_code},
            ),
            (
                "/auth/reset/password/accept",
                {
                    "token": too_long_token,
                    "password": invalid_password,
                    "code": invalid_code,
                },
            ),
            ("/auth/reset/passkey/options", {}),
            ("/auth/reset/passkey/options", {"token": too_long_token}),
            ("/auth/reset/passkey/verify", {"token": "x", "name": "Passkey"}),
            (
                "/auth/reset/passkey/verify",
                {"token": "x", "credential": {}, "name": too_long_name},
            ),
            (
                "/auth/reset/passkey/verify",
                {"token": too_long_token, "credential": {}, "name": "Passkey"},
            ),
            # account
            ("/auth/account/password", {"new_password": "short"}),
            ("/auth/account/password", {"new_password": too_long_password}),
            ("/auth/account/password/confirm", {"code": invalid_code}),
            ("/auth/account/password/confirm", {"password": invalid_password}),
            ("/auth/account/password/confirm", {"password": "short", "code": invalid_code}),
            (
                "/auth/account/password/confirm",
                {"password": too_long_password, "code": invalid_code},
            ),
            (
                "/auth/account/password/confirm",
                {"password": invalid_password, "code": too_long_code},
            ),
            ("/auth/account/totp/confirm", {}),
            ("/auth/account/totp/confirm", {"code": ""}),
            ("/auth/account/totp/confirm", {"code": too_long_code}),
            ("/auth/account/tokens", {}),
            ("/auth/account/tokens", {"name": ""}),
            ("/auth/account/tokens", {"name": too_long_name}),
            # signing in another device
            ("/auth/device/inspect", {}),
            ("/auth/device/inspect", {"link": "", "code": ""}),
            ("/auth/device/inspect", {"link": too_long_token}),
            ("/auth/device/inspect", {"code": too_long_code}),
            ("/auth/device/inspect", {"link": "x", "code": "y"}),
            ("/auth/device/approve", {}),
            ("/auth/device/approve", {"link": "", "code": ""}),
            ("/auth/device/approve", {"link": too_long_token}),
            ("/auth/device/approve", {"code": too_long_code}),
            ("/auth/device/approve", {"link": "x", "code": "y"}),
            # passkeys
            ("/auth/passkeys/register/options", {}),
            ("/auth/passkeys/register/options", {"user": ""}),
            ("/auth/passkeys/register/options", {"user": too_long_handle}),
            (
                "/auth/passkeys/register/verify",
                {"credential": {}, "name": "Passkey"},
            ),
            (
                "/auth/passkeys/register/verify",
                {"user": "bob", "name": "Passkey"},
            ),
            (
                "/auth/passkeys/register/verify",
                {"user": "bob", "credential": {}, "name": too_long_name},
            ),
            ("/auth/passkeys/sign-in/options", {"user": ""}),
            ("/auth/passkeys/sign-in/options", {"user": too_long_handle}),
            ("/auth/passkeys/sign-in/verify", {}),
            ("/auth/passkeys/sign-in/verify", {"credential": "not-an-object"}),
            # OAuth answer pages
            (
                "/auth/oauth/requests/00000000-0000-0000-0000-000000000000",
                {"allow": "not-a-bool", "password": invalid_password, "code": invalid_code},
            ),
            (
                "/auth/oauth/device",
                {
                    "allow": "not-a-bool",
                    "password": invalid_password,
                    "code": invalid_code,
                },
            ),
        ]
        for path, payload in invalid_cases:
            refused = await client.post(path, json=payload, headers=write_headers(sign_in_cookie))
            # The hub refuses malformed bodies with 400 (`_bad_body`), not FastAPI's 422.
            assert refused.status_code == 400, (
                path,
                refused.status_code,
                refused.text,
            )
            for label, secret in values.items():
                assert not secret_in_text(secret, refused.text), f"the {label} was echoed by {path}"

        # 8. A sign-in reset link: its token, new TOTP secret, code, password and recovery codes.
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=_app), base_url=BASE_URL
        ) as admin_client:
            made = await admin_client.post("/hub/users/alice/reset-sign-in", headers=HEADERS)
            assert made.status_code == 201, made.text
            reset_link = made.json()["link"]
            reset_token = reset_link.split("#", 1)[1]
            remember("sign-in reset token", reset_token)
            found = await admin_client.post("/auth/reset/lookup", json={"token": reset_token})
            assert found.status_code == 200, found.text
            reset_options = await admin_client.post(
                "/auth/reset/password/options", json={"token": reset_token}
            )
            assert reset_options.status_code == 200, reset_options.text
            reset_secret = reset_options.json()["secret"]
            remember("reset TOTP secret", reset_secret)
            await clock.advance(timedelta(seconds=30))
            reset_code = totp(reset_secret, at=clock.now())
            remember("reset TOTP code", reset_code)
            reset_password = "Reset Password 32.12 #9!"  # noqa: S105
            remember("reset password", reset_password)
            reset_accepted = await admin_client.post(
                "/auth/reset/password/accept",
                json={"token": reset_token, "password": reset_password, "code": reset_code},
            )
            assert reset_accepted.status_code == 200, reset_accepted.text
            for index, code in enumerate(reset_accepted.json()["recovery_codes"]):
                remember(f"reset recovery code {index}", code)
            remember("session cookie from reset", session_cookie(reset_accepted))

        # 9. A passkey-only person adds a password and authenticator app: its password, a wrong
        # code, the TOTP secret and first code, and the ten recovery codes.
        await hub.upsert_record(
            User(
                handle="carol",
                display_name="Carol",
                email="carol@example.com",
                status=UserStatus.ACTIVE,
                hub_admin=False,
            )
        )
        await hub.upsert_record(Membership(user="carol", workspace="default", role=Role.MEMBER))
        client.cookies.clear()
        passkey_auth = SoftAuthenticator(origin=ORIGIN, rp_id="localhost")
        register_options = await client.post(
            "/auth/passkeys/register/options", json={"user": "carol"}, headers=HEADERS
        )
        assert register_options.status_code == 200, register_options.text
        registered = await client.post(
            "/auth/passkeys/register/verify",
            json={
                "user": "carol",
                "credential": passkey_auth.register(register_options.json()),
                "name": "Laptop",
            },
            headers=HEADERS,
        )
        assert registered.status_code == 200, registered.text
        carol_options = await client.post("/auth/passkeys/sign-in/options", json={"user": "carol"})
        assert carol_options.status_code == 200, carol_options.text
        carol_signed = await client.post(
            "/auth/passkeys/sign-in/verify",
            json={"credential": passkey_auth.authenticate(carol_options.json())},
        )
        assert carol_signed.status_code == 200, carol_signed.text
        carol_cookie = session_cookie(carol_signed)
        remember("session cookie from passkey sign-in", carol_cookie)
        add_setup = await client.post(
            "/auth/account/password/setup", json={}, headers=write_headers(carol_cookie)
        )
        assert add_setup.status_code == 200, add_setup.text
        add_secret = add_setup.json()["secret"]
        remember("added password TOTP secret", add_secret)
        await clock.advance(timedelta(seconds=30))
        wrong_add_password = "Wrong Add Password 32.12 #10!"  # noqa: S105
        wrong_add_code = "wrong-add-code-32.12-UNIQUE-11"
        remember("wrong added password", wrong_add_password)
        remember("wrong added code", wrong_add_code)
        add_wrong = await client.post(
            "/auth/account/password/confirm",
            json={"password": wrong_add_password, "code": wrong_add_code},
            headers=write_headers(carol_cookie),
        )
        assert add_wrong.status_code == 401, add_wrong.text
        add_code = totp(add_secret, at=clock.now())
        remember("added password TOTP code", add_code)
        add_password = "Added Password 32.12 #12!"  # noqa: S105
        remember("added password", add_password)
        add_confirmed = await client.post(
            "/auth/account/password/confirm",
            json={"password": add_password, "code": add_code},
            headers=write_headers(carol_cookie),
        )
        assert add_confirmed.status_code == 200, add_confirmed.text
        for index, code in enumerate(add_confirmed.json()["recovery_codes"]):
            remember(f"added password recovery code {index}", code)

        # (A workspace request makes sure the default workspace database exists too.)
        sites = await client.get("/sites", headers=write_headers(sign_in_cookie))
        assert sites.status_code == 200, sites.text

        # The TOTP secret is only in the secret store, by its reference.
        bob = (await hub.list_records(User, RecordQuery(where={"handle": "bob"})))[0]
        [totp_record] = await hub.list_records(
            TotpCredential, RecordQuery(where={"user_id": bob.id})
        )
        stored_secret = await harness.secrets.get(totp_record.secret)
        assert stored_secret is not None
        assert stored_secret.get_secret_value() == new_secret

        assert_no_secret_logged(values, caplog.records)
        assert_no_secret_in_databases(
            values,
            [tmp_path / "hub.db", tmp_path / "workspaces" / "default.db"],
        )


def test_the_secret_check_finds_a_value_logged_on_purpose(
    caplog: pytest.LogCaptureFixture, enable_all_logging: None
) -> None:
    logged_on_purpose = "logged-on-purpose-32.12-UNIQUE-0006"
    logger = logging.getLogger("udl.test.secrets")
    logger.debug("a value: %s", logged_on_purpose)
    assert secret_in_logs(logged_on_purpose, caplog.records)


def test_a_digit_only_secret_is_found_on_its_own_in_a_text() -> None:
    assert secret_in_text("123456", "the code is 123456")
    assert secret_in_text("123456", "123456")
    assert not secret_in_text("123456", "1234567")


def test_a_digit_only_secret_is_not_found_inside_a_hash_or_a_time() -> None:
    assert not secret_in_text("123456", "sha256:deadbeef123456cafe")
    assert not secret_in_text("123456", "2026-12-24T06:30:12.123456+00:00")


@pytest.fixture
def probe_logger() -> Iterator[logging.Logger]:
    logger = logging.getLogger("udl.test.secrets.probe")
    original_level, original_propagate = logger.level, logger.propagate
    logger.setLevel(logging.WARNING)
    logger.propagate = False
    try:
        yield logger
    finally:
        try:
            assert logger.level == logging.WARNING
            assert logger.propagate is False
        finally:
            logger.setLevel(original_level)
            logger.propagate = original_propagate


def test_enable_all_logging_puts_every_logger_back(
    probe_logger: logging.Logger, enable_all_logging: None
) -> None:
    assert probe_logger.level == logging.DEBUG
    assert probe_logger.propagate is True
