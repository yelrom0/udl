"""
------------------
- test_sessions.py -
------------------

The session and pairing store (udl.interfaces.web.sessions): tokens a browser keeps, that expire
after [web] session_hours and slide when used, and pairing codes that work once for
[web] pairing_minutes. Also the sign-in attempts one client may make.
"""

# System Imports
import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Package Imports
import pytest
from fastapi import Response
from pydantic import SecretStr

# Local Imports
from support.clock import FakeClock
from support.interfaces import Harness
from udl.config import APISettings, DBConnectionConfig, WebSettings
from udl.db.records import Record, RecordQuery, RecordScope, SyncRule, record_kinds
from udl.hub.config import HubSettings
from udl.interfaces.web.records import WebPairing, WebSession
from udl.interfaces.web.sessions import (
    Attempts,
    SessionCheck,
    SessionStore,
    browser_label,
    local_host,
    pairing_links,
    set_session_cookie,
    web_links,
)

KEY = "s3cret"


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("localhost", "127.0.0.1"),
        ("127.0.0.1", "127.0.0.1"),
        ("0.0.0.0", "127.0.0.1"),  # noqa: S104
        ("::", "127.0.0.1"),
        ("::1", "[::1]"),
        ("[::1]", "[::1]"),
        ("192.0.2.10", "192.0.2.10"),
        ("2001:db8::1", "[2001:db8::1]"),
    ],
)
def test_the_local_host_for_an_address(host: str, expected: str) -> None:
    assert local_host(host) == expected


@pytest.mark.parametrize("host", ["::1", "[::1]"])
async def test_pairing_and_web_links_use_ipv6_loopback_when_api_host_is_ipv6_loopback(
    tmp_path: Path, host: str
) -> None:
    harness = Harness(
        tmp_path,
        api=APISettings(api_key=SecretStr(KEY), host=host, port=9999),
        web=WebSettings(enabled=True),
    )
    assert pairing_links(harness.settings, "code") == ["http://[::1]:9999/ui/pair#code"]
    assert web_links(harness.settings) == ["http://[::1]:9999/ui/"]


def test_pairing_links_and_cookie_use_the_hub_public_url(tmp_path: Path) -> None:
    hub = HubSettings.model_validate(
        {
            "enabled": True,
            "public_url": "https://hub.example",
            "db": [DBConnectionConfig(name="hub", plugin="memory", url="memory://", primary=True)],
        }
    )
    harness = Harness(
        tmp_path,
        api=APISettings(api_key=SecretStr(KEY), port=9999),
        web=WebSettings(enabled=True),
        hub=hub,
    )

    assert pairing_links(harness.settings, "code") == ["https://hub.example/ui/pair#code"]
    assert web_links(harness.settings) == ["https://hub.example/ui/"]
    answer = Response()
    set_session_cookie(
        answer, "token", harness.settings, SessionStore(harness.settings, harness.db)
    )
    assert "secure" in answer.headers["set-cookie"].lower()


def secured(
    tmp_path: Path,
    *,
    session_hours: int = 720,
    pairing_minutes: int = 5,
    key: str = KEY,
    clock: FakeClock | None = None,
) -> Harness:
    """A harness whose server has an API key (so sessions and pairings have an HMAC key)."""
    return Harness(
        tmp_path,
        clock=clock,
        api=APISettings(api_key=SecretStr(key)),
        web=WebSettings(enabled=True, session_hours=session_hours, pairing_minutes=pairing_minutes),
    )


async def sessions_of(harness: Harness) -> list[WebSession]:
    return await harness.db.list_records(WebSession, RecordQuery())


async def test_both_web_kinds_are_runtime_records_never_synced() -> None:
    kinds = {kind.kind: kind for kind in record_kinds()}

    assert kinds["web_session"] is WebSession
    assert kinds["web_pairing"] is WebPairing
    for kind in (WebSession, WebPairing):
        assert kind.scope is RecordScope.RUNTIME
        assert kind.sync is SyncRule.NEVER
        assert kind.example() is not None


async def test_a_session_lives_for_its_hours(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, session_hours=2, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)
        token = await store.sign_in("Firefox on Linux")

        await clock.advance(timedelta(minutes=59))
        assert await store.is_live(token)
        await clock.advance(timedelta(hours=1, minutes=2))
        assert not await store.is_live(token)


async def test_a_use_after_an_hour_slides_the_session_and_writes_at_most_once_an_hour(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, session_hours=2, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)
        token = await store.sign_in("Firefox on Linux")
        [first] = await sessions_of(harness)
        assert (first.label, first.expires_at, first.last_seen_at) == (
            "Firefox on Linux",
            clock.now() + timedelta(hours=2),
            clock.now(),
        )

        # (Within the hour nothing is written: a page's poll is not a write each time.)
        await clock.advance(timedelta(minutes=59))
        assert await store.check(token) == SessionCheck(live=True, slid=False)
        [early] = await sessions_of(harness)
        assert early.expires_at == first.expires_at
        assert early.last_seen_at == first.last_seen_at
        assert early.updated_at == first.updated_at

        # (After an hour, a use renews it from now.)
        await clock.advance(timedelta(minutes=2))
        assert await store.check(token) == SessionCheck(live=True, slid=True)
        [slid] = await sessions_of(harness)
        assert slid.expires_at == clock.now() + timedelta(hours=2)
        assert slid.last_seen_at == clock.now()
        assert slid.updated_at == clock.now()

        # (And not again within the next hour.)
        await clock.advance(timedelta(minutes=30))
        assert await store.check(token) == SessionCheck(live=True, slid=False)
        [still] = await sessions_of(harness)
        assert still.expires_at == slid.expires_at
        assert still.last_seen_at == slid.last_seen_at
        assert still.updated_at == slid.updated_at


async def test_a_slide_does_not_bring_back_a_forgotten_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, session_hours=2, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)
        token = await store.sign_in("Firefox on Linux")
        await clock.advance(timedelta(hours=1, minutes=1))

        listed = harness.db.list_records
        forgotten = False

        async def list_records[R: Record](kind: type[R], query: RecordQuery) -> list[R]:
            nonlocal forgotten
            found = await listed(kind, query)
            if kind is WebSession and found and not forgotten:
                forgotten = True
                await harness.db.delete_record(WebSession, found[0].id)
            return found

        monkeypatch.setattr(harness.db, "list_records", list_records)

        assert not (await store.check(token)).live
        assert await sessions_of(harness) == []


async def test_signing_out_drops_a_session(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)
        token = await store.sign_in()

        await store.sign_out(token)

        assert not await store.is_live(token)
        assert await store.live() == 0


async def test_a_token_is_a_256_bit_random_url_safe_string(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)
        tokens = {await store.sign_in() for _ in range(50)}

    assert len(tokens) == 50
    assert all(len(token) >= 43 for token in tokens)
    assert all(
        set(token) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
        for token in tokens
    )


async def test_an_unknown_or_missing_token_is_not_live(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)

        assert not await store.is_live(None)
        assert not await store.is_live("")
        assert not await store.is_live("not-a-token")


async def test_an_expired_session_is_forgotten(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, session_hours=1, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)
        token = await store.sign_in()

        await clock.advance(timedelta(hours=2))
        assert not await store.is_live(token)
        # (It is not kept around: a long-running server does not grow with every sign-in.)
        assert await store.live() == 0
        assert await sessions_of(harness) == []


async def test_an_expired_session_is_gone_after_the_next_sign_in(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, session_hours=1, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)
        gone = await store.sign_in()
        await clock.advance(timedelta(hours=2))  # (the browser never comes back)

        again = await store.sign_in()

        assert await store.count() == 1  # (the expired one was swept when the next signed in)
        assert await store.is_live(again)
        assert not await store.is_live(gone)


async def test_a_changed_api_key_ends_sessions_and_codes(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)
        token = await store.sign_in()
        code, _ = await store.new_pairing()
        assert await store.is_live(token)
        assert await store.pairing_live(code)

        changed = harness.settings.model_copy(
            update={"api": APISettings(api_key=SecretStr("another-key"))}
        )
        other = SessionStore(changed, harness.db, clock=clock)

        assert not await other.is_live(token)
        assert not await other.pairing_live(code)
        assert await other.pair(code) is None


async def test_a_code_is_single_use_even_when_redeemed_twice_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)
        code, _ = await store.new_pairing()
        # (Both redemptions find the code before either has spent it.)
        both = asyncio.Event()
        listed = 0
        original = harness.db.list_records

        async def list_records[R: Record](kind: type[R], query: RecordQuery) -> list[R]:
            nonlocal listed
            found = await original(kind, query)
            if kind.kind == "web_pairing":
                listed += 1
                if listed == 2:
                    both.set()
                await both.wait()
            return found

        monkeypatch.setattr(harness.db, "list_records", list_records)
        first, second = await asyncio.gather(store.pair(code), store.pair(code))

        assert sum(token is not None for token in (first, second)) == 1
        assert await store.live() == 1
        assert not await store.pairing_live(code)


async def test_an_expired_code_is_not_redeemed(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, pairing_minutes=5, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)
        code, expires = await store.new_pairing()
        assert expires == clock.now() + timedelta(minutes=5)
        assert await store.pairing_live(code)

        await clock.advance(timedelta(minutes=5, seconds=1))

        assert not await store.pairing_live(code)
        assert await store.pair(code) is None
        assert await store.live() == 0


async def test_a_pairing_code_is_a_256_bit_random_url_safe_string(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)
        codes = {(await store.new_pairing())[0] for _ in range(20)}

    assert len(codes) == 20
    assert all(len(code) >= 43 for code in codes)
    assert all(
        set(code) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
        for code in codes
    )


async def test_the_label_is_cut_to_80_characters(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)

        await store.sign_in("x" * 200)

        [session] = await sessions_of(harness)
        assert len(session.label) == 80
        assert session.label == "x" * 80


def test_a_browser_label_is_the_browser_and_system_from_the_user_agent() -> None:
    firefox = "Mozilla/5.0 (X11; Linux x86_64; rv:120.0) Gecko/20100101 Firefox/120.0"
    chrome = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
    safari = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.0 Safari/605.1.15"
    )

    assert browser_label(firefox) == "Firefox on Linux"
    assert browser_label(chrome) == "Chrome on Windows"
    assert browser_label(safari) == "Safari on macOS"
    assert browser_label(None) == "unknown browser"
    assert browser_label("") == "unknown browser"
    # (Untrusted text is cut, never stored whole.)
    assert browser_label("z" * 200) == "z" * 80


async def test_listing_and_forgetting_browsers(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)
        token = await store.sign_in("Firefox on Linux")

        found = await store.browsers()
        assert [one.label for one in found] == ["Firefox on Linux"]
        assert await store.forget(found[0].id)
        assert not await store.is_live(token)
        assert await store.browsers() == []
        assert not await store.forget(found[0].id)


class Clock:
    """A clock the attempts tests move."""

    def __init__(self) -> None:
        self.now = datetime(2026, 11, 19, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, by: timedelta) -> None:
        self.now += by


def test_a_client_that_has_gone_quiet_is_forgotten() -> None:
    clock = Clock()
    attempts = Attempts(limit=3, window=timedelta(minutes=1), now=clock)
    attempts.record("10.0.0.1")
    clock.advance(timedelta(minutes=2))  # (it never comes back)

    attempts.record("10.0.0.2")  # (another client tries, and the quiet one is swept)

    assert len(attempts) == 1


async def test_signing_out_an_unknown_token_is_harmless(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, clock=clock)
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)

        await store.sign_out("nothing")


def test_ten_attempts_a_minute_per_client() -> None:
    clock = Clock()
    attempts = Attempts(limit=10, window=timedelta(minutes=1), now=clock)

    for _ in range(10):
        assert attempts.allowed("1.2.3.4")
        attempts.record("1.2.3.4")

    assert not attempts.allowed("1.2.3.4")
    # (Another client has its own ten.)
    assert attempts.allowed("5.6.7.8")
    clock.advance(timedelta(minutes=1, seconds=1))
    assert attempts.allowed("1.2.3.4")
