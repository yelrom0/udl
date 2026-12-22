"""
------------------
- test_tokens.py -
------------------

Personal access tokens (32.5): shown once, stored hashed, limited by workspace, scope and
expiry, and stopping the moment they are revoked.
"""

# System Imports
import hashlib
from datetime import datetime, timedelta
from uuid import uuid4

# Package Imports
import pytest
from pydantic import BaseModel, ValidationError

# Local Imports
from support.clock import FakeClock
from udl.db.manager import DBManager
from udl.db.models import utcnow
from udl.db.records import RecordQuery, RecordScope
from udl.errors import NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.hub.records import WorkspaceName
from udl.people.records import AccessToken, TokenScope, User, UserStatus
from udl.people.tokens import (
    DEFAULT_TOKEN_LIFETIME,
    MAX_TOKEN_LIFETIME,
    TOKEN_PREFIX,
    AccessTokens,
    hash_token,
    prefix_of,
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


async def save_user(hub: DBManager, handle: str, status: UserStatus = UserStatus.ACTIVE) -> User:
    """A user record on the hub, active unless a test says otherwise."""
    return await hub.upsert_record(User(handle=handle, display_name=handle, status=status))


def test_an_access_token_is_a_hub_record_with_a_unique_hash() -> None:
    assert AccessToken.scope is RecordScope.HUB
    assert AccessToken.unique == (("hash",),)
    assert "user_id" in AccessToken.indexed
    assert AccessToken.example().user == "alice"


def test_an_access_token_validates_its_prefix_hash_and_scopes() -> None:
    base = {
        "user": "alice",
        "user_id": str(uuid4()),
        "name": "laptop",
        "prefix": "udl_pat_AbCdEfGh",
        "hash": hashlib.sha256(b"token").hexdigest(),
        "scopes": ["read"],
    }
    assert AccessToken.model_validate(base).workspaces is None
    cases: list[dict[str, object]] = [
        {"prefix": "udl_pat_short"},
        {"prefix": "other_AbCdEfGh"},
        {"hash": "not-a-sha256"},
        {"scopes": []},
        {"scopes": ["unknown"]},
        {"workspaces": ["Bad Workspace"]},
    ]
    for bad in cases:
        with pytest.raises(ValidationError):
            AccessToken.model_validate({**base, **bad})


def test_an_access_token_defaults_to_ninety_days_and_no_workspace_limit() -> None:
    token = AccessToken(
        user="alice",
        user_id=uuid4(),
        name="laptop",
        prefix="udl_pat_AbCdEfGh",
        hash=hashlib.sha256(b"token").hexdigest(),
        scopes=["read"],
    )
    assert token.workspaces is None
    assert token.last_used_at is None
    assert abs((token.expires_at - token.created_at) - DEFAULT_TOKEN_LIFETIME) < timedelta(
        seconds=1
    )


async def test_issuing_a_token_shows_it_once_and_stores_only_its_prefix_and_hash(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        alice = await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        issued = await tokens.issue("alice", "laptop", scopes=["read", "write"])
        token = issued.token
        record = issued.access_token

        assert token.startswith(TOKEN_PREFIX)
        assert len(token) > len(TOKEN_PREFIX) + 8
        assert record.prefix == prefix_of(token)
        assert record.prefix == token[: len(TOKEN_PREFIX) + 8]
        assert len(record.prefix) == len(TOKEN_PREFIX) + 8
        assert record.hash == hash_token(token)
        assert record.hash == hashlib.sha256(token.encode()).hexdigest()
        assert token not in record.model_dump_json()
        assert record.user == "alice"
        assert record.user_id == alice.id
        assert record.name == "laptop"
        assert record.scopes == ["read", "write"]
        assert record.workspaces is None
        assert record.last_used_at is None
        assert record.expires_at == clock.now() + DEFAULT_TOKEN_LIFETIME

        stored = await hub.list_records(AccessToken, RecordQuery())
        assert stored == [record]


async def test_listing_tokens_shows_prefixes_never_the_token_and_revoking_deletes_it(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        await save_user(hub, "alice")
        await save_user(hub, "bob")
        tokens = AccessTokens(hub, clock=clock)
        first = await tokens.issue("alice", "laptop", scopes=["read"])
        second = await tokens.issue("alice", "phone", scopes=["admin"])
        third = await tokens.issue("bob", "desktop", scopes=["read"])

        listed = await tokens.list("alice")
        assert {one.id for one in listed} == {first.access_token.id, second.access_token.id}
        assert {one.id for one in await tokens.list()} == {
            first.access_token.id,
            second.access_token.id,
            third.access_token.id,
        }
        assert first.token not in "".join(one.model_dump_json() for one in listed)

        assert await tokens.revoke(first.access_token.id) is True
        assert await tokens.revoke(first.access_token.id) is False
        assert await tokens.get(first.access_token.id) is None
        assert await tokens.verify(first.token) is None
        assert await tokens.verify(second.token) is not None


async def test_a_token_stops_working_at_its_expiry(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        issued = await tokens.issue("alice", "laptop", scopes=["read"])
        assert await tokens.verify(issued.token) is not None

        await clock.advance(DEFAULT_TOKEN_LIFETIME - timedelta(seconds=1))
        assert await tokens.verify(issued.token) is not None
        await clock.advance(timedelta(seconds=1))
        assert await tokens.verify(issued.token) is None


async def test_a_token_lasts_at_most_a_year_unless_a_hub_admin_makes_it_longer(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        with pytest.raises(NotAllowed, match="year"):
            await tokens.issue(
                "alice",
                "forever",
                scopes=["read"],
                expires_at=clock.now() + MAX_TOKEN_LIFETIME + timedelta(seconds=1),
            )
        long = await tokens.issue(
            "alice",
            "forever",
            scopes=["read"],
            expires_at=clock.now() + MAX_TOKEN_LIFETIME + timedelta(days=1),
            allow_long=True,
        )
        assert long.access_token.expires_at > clock.now() + MAX_TOKEN_LIFETIME
        assert await tokens.verify(long.token) is not None


async def test_a_token_is_limited_to_its_workspaces(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        limited = await tokens.issue("alice", "work", scopes=["read"], workspaces=["a"])
        everywhere = await tokens.issue("alice", "all", scopes=["read"])

        assert await tokens.verify(limited.token, workspace="a") is not None
        assert await tokens.verify(limited.token, workspace="b") is None
        assert await tokens.verify(everywhere.token, workspace="a") is not None
        assert await tokens.verify(everywhere.token, workspace="b") is not None


async def test_a_token_is_limited_to_its_scopes(registry: PluginRegistry, clock: FakeClock) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        read = await tokens.issue("alice", "read", scopes=["read"])
        write = await tokens.issue("alice", "write", scopes=["write"])
        admin = await tokens.issue("alice", "admin", scopes=["admin"])

        assert await tokens.verify(read.token, scope="read") is not None
        assert await tokens.verify(read.token, scope="write") is None
        assert await tokens.verify(read.token, scope="admin") is None

        assert await tokens.verify(write.token, scope="read") is not None
        assert await tokens.verify(write.token, scope="write") is not None
        assert await tokens.verify(write.token, scope="admin") is None

        assert await tokens.verify(admin.token, scope="read") is not None
        assert await tokens.verify(admin.token, scope="write") is not None
        assert await tokens.verify(admin.token, scope="admin") is not None


async def test_using_a_token_notes_when_it_was_last_used(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        issued = await tokens.issue("alice", "laptop", scopes=["read"])

        verified = await tokens.verify(issued.token)
        assert verified is not None
        assert verified.last_used_at is None
        stored = await tokens.get(issued.access_token.id)
        assert stored is not None
        assert stored.last_used_at is None

        await clock.advance(timedelta(minutes=5))
        used = await tokens.use(issued.token, workspace="a", scope="read")
        assert used is not None
        assert used.last_used_at == clock.now()
        stored = await tokens.get(issued.access_token.id)
        assert stored is not None
        assert stored.last_used_at == clock.now()
        assert used == stored

        # (A refused use does not touch it.)
        await clock.advance(timedelta(minutes=5))
        assert await tokens.use(issued.token, scope="admin") is None
        stored = await tokens.get(issued.access_token.id)
        assert stored is not None
        assert stored.last_used_at == clock.now() - timedelta(minutes=5)


async def test_only_an_active_user_s_token_passes(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        tokens = AccessTokens(hub, clock=clock)
        for status in UserStatus:
            handle = f"user-{status.value}"
            user = await save_user(hub, handle, UserStatus.ACTIVE)
            issued = await tokens.issue(handle, "laptop", scopes=["read"])
            if status is not UserStatus.ACTIVE:
                await hub.upsert_record(user.model_copy(update={"status": status}))
            checked = await tokens.verify(issued.token)
            if status is UserStatus.ACTIVE:
                assert checked is not None
                assert await tokens.use(issued.token) is not None
            else:
                assert checked is None
                assert await tokens.use(issued.token) is None


async def test_issuing_refuses_an_unknown_or_inactive_user(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        tokens = AccessTokens(hub, clock=clock)
        with pytest.raises(NotAllowed, match="Unknown user"):
            await tokens.issue("nobody", "laptop", scopes=["read"])
        for status in UserStatus:
            if status is UserStatus.ACTIVE:
                continue
            handle = f"user-{status.value}"
            await save_user(hub, handle, status)
            with pytest.raises(NotAllowed, match="not active"):
                await tokens.issue(handle, "laptop", scopes=["read"])
        assert await tokens.list() == []


async def test_a_token_stops_working_after_its_user_is_deleted_and_replaced(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        alice = await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        old = await tokens.issue("alice", "old", scopes=["read"])
        assert old.access_token.user_id == alice.id
        assert await tokens.verify(old.token) is not None

        assert await hub.delete_record(User, alice.id) is True
        assert await tokens.verify(old.token) is None

        replacement = await save_user(hub, "alice")
        assert replacement.id != alice.id
        assert await tokens.verify(old.token) is None
        assert await tokens.use(old.token) is None
        new = await tokens.issue("alice", "new", scopes=["read"])
        assert new.access_token.user_id == replacement.id
        assert await tokens.verify(new.token) is not None
        assert await tokens.verify(old.token) is None


async def test_issuing_validates_its_name_and_scopes(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        for name in ("", "bad name", "a" * 101):
            with pytest.raises(NotAllowed, match="name"):
                await tokens.issue("alice", name, scopes=["read"])
        with pytest.raises(NotAllowed, match="scope"):
            await tokens.issue("alice", "laptop", scopes=[])

        class ScopeRequest(BaseModel):
            scopes: list[str]

        untyped = ScopeRequest.model_validate_json('{"scopes": ["read", "unknown"]}')
        with pytest.raises(NotAllowed, match="Unknown token scope 'unknown'"):
            await tokens.issue("alice", "laptop", scopes=untyped.scopes)
        issued = await tokens.issue("alice", "laptop", scopes=["read", "read", "write"])
        assert issued.access_token.scopes == ["read", "write"]


async def test_a_use_that_loses_the_race_with_a_revoke_does_not_bring_the_token_back(
    registry: PluginRegistry, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        issued = await tokens.issue("alice", "laptop", scopes=["read"])
        verified = tokens.verify

        async def verify_then_revoke(
            token: str,
            *,
            workspace: WorkspaceName | None = None,
            scope: TokenScope | None = None,
        ) -> AccessToken | None:
            found = await verified(token, workspace=workspace, scope=scope)
            if found is not None:
                await tokens.revoke(found.id)
            return found

        monkeypatch.setattr(tokens, "verify", verify_then_revoke)
        await clock.advance(timedelta(minutes=5))
        assert await tokens.use(issued.token) is None
        monkeypatch.undo()
        assert await verified(issued.token) is None
        assert await tokens.get(issued.access_token.id) is None


async def test_a_use_that_loses_the_race_with_a_narrowing_is_refused(
    registry: PluginRegistry, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        issued = await tokens.issue("alice", "laptop", scopes=["read", "admin"])
        verified = tokens.verify
        narrowed = False

        async def verify_then_narrow(
            token: str,
            *,
            workspace: WorkspaceName | None = None,
            scope: TokenScope | None = None,
        ) -> AccessToken | None:
            nonlocal narrowed
            found = await verified(token, workspace=workspace, scope=scope)
            if found is not None and not narrowed:
                narrowed = True
                await hub.upsert_record(found.model_copy(update={"scopes": ["read"]}))
            return found

        monkeypatch.setattr(tokens, "verify", verify_then_narrow)
        await clock.advance(timedelta(minutes=5))
        assert await tokens.use(issued.token, scope="admin") is None


async def test_a_use_that_loses_the_race_with_another_use_still_passes(
    registry: PluginRegistry, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        issued = await tokens.issue("alice", "laptop", scopes=["read"])
        verified = tokens.verify
        noted = False

        async def verify_then_note(
            token: str,
            *,
            workspace: WorkspaceName | None = None,
            scope: TokenScope | None = None,
        ) -> AccessToken | None:
            nonlocal noted
            found = await verified(token, workspace=workspace, scope=scope)
            if found is not None and not noted:
                noted = True
                await hub.upsert_record(found.model_copy(update={"last_used_at": clock.now()}))
            return found

        monkeypatch.setattr(tokens, "verify", verify_then_note)
        await clock.advance(timedelta(minutes=5))
        used = await tokens.use(issued.token, scope="read")
        assert used is not None
        assert used.last_used_at == clock.now()


async def test_issuing_refuses_an_expiry_in_the_past(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        with pytest.raises(NotAllowed, match="future"):
            await tokens.issue(
                "alice",
                "past",
                scopes=["read"],
                expires_at=clock.now() - timedelta(seconds=1),
            )


async def test_issuing_refuses_an_expiry_without_a_time_zone(
    registry: PluginRegistry, clock: FakeClock
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        with pytest.raises(NotAllowed, match="time zone"):
            await tokens.issue(
                "alice",
                "naive",
                scopes=["read"],
                expires_at=datetime(2027, 1, 1),
            )


async def test_last_used_at_is_noted_at_most_once_a_minute(
    registry: PluginRegistry, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        await save_user(hub, "alice")
        tokens = AccessTokens(hub, clock=clock)
        issued = await tokens.issue("alice", "laptop", scopes=["read"])
        original = hub.swap_record
        writes = 0

        async def counting_swap(old: AccessToken, new: AccessToken) -> bool:
            nonlocal writes
            writes += 1
            return await original(old, new)

        monkeypatch.setattr(hub, "swap_record", counting_swap)
        await clock.advance(timedelta(minutes=5))
        first = await tokens.use(issued.token)
        assert first is not None
        assert first.last_used_at == clock.now()
        assert writes == 1

        await clock.advance(timedelta(seconds=30))
        second = await tokens.use(issued.token)
        assert second is not None
        assert second.last_used_at == clock.now() - timedelta(seconds=30)
        assert writes == 1
        stored = await tokens.get(issued.access_token.id)
        assert stored is not None
        assert stored.last_used_at == first.last_used_at

        await clock.advance(timedelta(seconds=30))
        third = await tokens.use(issued.token)
        assert third is not None
        assert third.last_used_at == clock.now()
        assert writes == 2


def test_access_token_allows_checks_its_workspace_scope_and_expiry_directly() -> None:
    token = AccessToken(
        user="alice",
        user_id=uuid4(),
        name="laptop",
        prefix="udl_pat_AbCdEfGh",
        hash=hashlib.sha256(b"token").hexdigest(),
        workspaces=["a"],
        scopes=["write"],
        expires_at=utcnow() + timedelta(days=1),
    )
    now = token.created_at + timedelta(hours=1)
    assert token.allows(workspace="a", scope="read", now=now) is True
    assert token.allows(workspace="a", scope="write", now=now) is True
    assert token.allows(workspace="a", scope="admin", now=now) is False
    assert token.allows(workspace="b", scope="read", now=now) is False
    assert token.allows(workspace="a", scope="read", now=token.expires_at) is False
