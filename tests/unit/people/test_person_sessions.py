"""
------------------------
- test_person_sessions.py -
------------------------

People's web sessions (32.4): a 256-bit token stored only as its SHA-256, 12 hours sliding and
never past 30 days from creation, slid at most once an hour with swap_record so a revoked
session never comes back.
"""

# System Imports
import hashlib
from datetime import timedelta

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from udl.db.manager import DBManager
from udl.db.records import RecordQuery, RecordScope, SyncRule
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.records import PersonSession, User, UserStatus
from udl.people.sessions import (
    PERSON_SESSION_IDLE,
    PERSON_SESSION_MAX,
    PersonSessions,
    hash_session_token,
)
from udl.plugins.registry import PluginRegistry


@pytest.fixture
def registry() -> PluginRegistry:
    return PluginRegistry.discover(builtin_only=True)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )


async def save_user(hub: DBManager, handle: str = "alice") -> User:
    return await hub.upsert_record(
        User(handle=handle, display_name=handle, status=UserStatus.ACTIVE)
    )


def test_a_person_session_is_a_hub_record_with_a_unique_token_hash() -> None:
    assert PersonSession.scope is RecordScope.HUB
    assert PersonSession.sync is not SyncRule.NEVER
    assert PersonSession.unique == (("token_hash",),)
    assert "user_id" in PersonSession.indexed
    assert PersonSession.example().user == "alice"


async def test_signing_in_stores_only_the_hash_of_the_token(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        alice = await save_user(hub)
        sessions = PersonSessions(hub, clock=clock)
        token = await sessions.sign_in(
            alice,
            ip="203.0.113.5",
            user_agent="Firefox/128 on Linux" * 10,
            signed_in_with="password",
        )

        assert len(token) >= 43
        stored = await hub.list_records(PersonSession, RecordQuery())
        assert len(stored) == 1
        record = stored[0]
        assert record.user == "alice"
        assert record.user_id == alice.id
        assert record.token_hash == hash_session_token(token)
        assert record.token_hash == hashlib.sha256(token.encode()).hexdigest()
        assert token not in record.model_dump_json()
        assert record.expires_at == clock.now() + PERSON_SESSION_IDLE
        assert record.last_seen_at == clock.now()
        assert record.ip == "203.0.113.5"
        assert len(record.user_agent) == 80


async def test_signing_in_records_the_way_and_time_it_was_confirmed(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        alice = await save_user(hub)
        sessions = PersonSessions(hub, clock=clock)
        token = await sessions.sign_in(alice, signed_in_with="password")
        stored = await sessions.check(token, slide=False)
        assert stored is not None
        assert stored.signed_in_with == "password"
        assert stored.confirmed_at == clock.now()
        await hub.upsert_record(
            PersonSession(
                user=alice.handle,
                user_id=alice.id,
                token_hash=hash_session_token("older-token"),
                expires_at=clock.now() + PERSON_SESSION_IDLE,
                last_seen_at=clock.now(),
            )
        )
        older = await sessions.check("older-token", slide=False)
        assert older is not None
        assert older.signed_in_with is None
        assert older.confirmed_at is None


async def test_a_session_expires_and_is_dropped(registry: PluginRegistry, clock: FakeClock) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        alice = await save_user(hub)
        sessions = PersonSessions(hub, clock=clock)
        token = await sessions.sign_in(alice, signed_in_with="password")
        assert await sessions.check(token, slide=False) is not None

        await clock.advance(PERSON_SESSION_IDLE - timedelta(seconds=1))
        assert await sessions.check(token, slide=False) is not None
        await clock.advance(timedelta(seconds=1))
        assert await sessions.check(token, slide=False) is None
        assert await hub.list_records(PersonSession, RecordQuery()) == []


async def test_sliding_writes_at_most_once_an_hour_and_caps_at_thirty_days(
    registry: PluginRegistry, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        alice = await save_user(hub)
        sessions = PersonSessions(hub, clock=clock)
        token = await sessions.sign_in(alice, signed_in_with="password")
        original = hub.swap_record
        writes = 0

        async def counting_swap(old: PersonSession, new: PersonSession) -> bool:
            nonlocal writes
            writes += 1
            return await original(old, new)

        monkeypatch.setattr(hub, "swap_record", counting_swap)
        await clock.advance(timedelta(minutes=30))
        assert await sessions.check(token) is not None
        assert writes == 0

        await clock.advance(timedelta(minutes=31))
        slid = await sessions.check(token)
        assert slid is not None
        assert writes == 1
        assert slid.last_seen_at == clock.now()
        assert slid.expires_at == clock.now() + PERSON_SESSION_IDLE

        await clock.advance(timedelta(minutes=30))
        assert await sessions.check(token) is not None
        assert writes == 1

        # (Slide until the 30-day cap, and check that it never passes it.)
        created_at = slid.created_at
        last = slid
        while last.expires_at < created_at + PERSON_SESSION_MAX:
            await clock.advance(PERSON_SESSION_IDLE - timedelta(hours=1))
            nxt = await sessions.check(token)
            assert nxt is not None
            last = nxt
        assert last.expires_at == created_at + PERSON_SESSION_MAX

        await clock.advance(last.expires_at - clock.now())
        assert await sessions.check(token) is None
        assert await hub.list_records(PersonSession, RecordQuery()) == []


async def test_a_slide_that_loses_the_race_with_a_revoke_does_not_bring_the_session_back(
    registry: PluginRegistry, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        alice = await save_user(hub)
        sessions = PersonSessions(hub, clock=clock)
        token = await sessions.sign_in(alice, signed_in_with="password")
        original = hub.swap_record

        async def swap_then_revoke(old: PersonSession, new: PersonSession) -> bool:
            await hub.delete_record(PersonSession, old.id)
            return await original(old, new)

        monkeypatch.setattr(hub, "swap_record", swap_then_revoke)
        await clock.advance(timedelta(hours=2))
        assert await sessions.check(token) is None
        monkeypatch.undo()
        assert await sessions.check(token) is None
        assert await hub.list_records(PersonSession, RecordQuery()) == []


async def test_signing_out_ends_one_session_or_the_others(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        alice = await save_user(hub)
        bob = await save_user(hub, "bob")
        sessions = PersonSessions(hub, clock=clock)
        first = await sessions.sign_in(alice, signed_in_with="password")
        second = await sessions.sign_in(alice, signed_in_with="password")
        bobs = await sessions.sign_in(bob, signed_in_with="password")

        assert await sessions.sign_out(first) is True
        assert await sessions.sign_out(first) is False
        assert await sessions.check(first) is None
        second_record = await sessions.check(second)
        assert second_record is not None

        assert await sessions.sign_out_others(alice.id, keep=second_record.id) == 0
        third = await sessions.sign_in(alice, signed_in_with="password")
        third_record = await sessions.check(third)
        assert third_record is not None
        assert await sessions.sign_out_others(alice.id, keep=third_record.id) == 1
        assert await sessions.check(second) is None
        assert await sessions.check(third) is not None
        assert await sessions.check(bobs) is not None

        assert await sessions.sign_out_everywhere(alice.id) == 1
        assert await sessions.check(third) is None
        assert await sessions.check(bobs) is not None
