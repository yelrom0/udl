"""
-----------------------
- test_memberships.py -
-----------------------

Memberships of a hub's workspaces (32.1): the last owner of a workspace cannot be removed or
demoted, and the people records validate and default as their card says.
"""

# System Imports
import asyncio
import hashlib
from datetime import timedelta
from pathlib import Path
from uuid import UUID

# Package Imports
import pytest
from pydantic import ValidationError

# Local Imports
from udl.db.models import utcnow
from udl.db.records import Record, RecordQuery, RecordScope
from udl.errors import NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.memberships import Memberships
from udl.people.records import Invite, Membership, Role, User, UserStatus
from udl.plugins.registry import PluginRegistry


@pytest.fixture
def registry() -> PluginRegistry:
    return PluginRegistry.discover(builtin_only=True)


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )


async def noop_removed(user: str, workspace: str) -> None:
    """A no-op hook for the membership tests."""


async def add_active_users(hub: object, *handles: str) -> None:
    """Give each handle an active account (owners without an active account do not count)."""
    from udl.db.manager import DBManager

    assert isinstance(hub, DBManager)
    for handle in handles:
        await hub.upsert_record(
            User(handle=handle, email=f"{handle}@example.com", status=UserStatus.ACTIVE)
        )


async def test_a_workspace_keeps_its_last_owner_when_demoting_or_removing_them(
    registry: PluginRegistry,
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        memberships = Memberships(hub, on_removed=noop_removed)
        await memberships.set("alice", "acme", Role.OWNER)

        with pytest.raises(NotAllowed, match="owner"):
            await memberships.set("alice", "acme", Role.ADMIN)
        with pytest.raises(NotAllowed, match="owner"):
            await memberships.remove("alice", "acme")

        found = await memberships.get("alice", "acme")
        assert found is not None
        assert found.role is Role.OWNER


async def test_another_owner_lets_the_first_be_demoted_and_removed(
    registry: PluginRegistry,
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        memberships = Memberships(hub, on_removed=noop_removed)
        await add_active_users(hub, "alice", "bob")
        await memberships.set("alice", "acme", Role.OWNER)
        await memberships.set("bob", "acme", Role.OWNER)

        demoted = await memberships.set("alice", "acme", Role.ADMIN)
        assert demoted.role is Role.ADMIN
        assert await memberships.remove("alice", "acme") is True
        with pytest.raises(NotAllowed, match="owner"):
            await memberships.remove("bob", "acme")


async def test_setting_a_membership_again_changes_its_role_not_its_number(
    registry: PluginRegistry,
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        memberships = Memberships(hub, on_removed=noop_removed)
        first = await memberships.set("alice", "acme", Role.ADMIN)
        await memberships.set("alice", "acme", Role.MEMBER)

        found = await memberships.get("alice", "acme")
        assert found is not None
        assert found.id == first.id
        assert found.role is Role.MEMBER
        assert await hub.list_records(Membership, RecordQuery()) == [found]


async def test_memberships_are_listed_per_workspace_and_per_user(
    registry: PluginRegistry,
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        memberships = Memberships(hub, on_removed=noop_removed)
        await memberships.set("alice", "acme", Role.OWNER)
        await memberships.set("bob", "acme", Role.MEMBER)
        await memberships.set("alice", "other", Role.GUEST)

        assert {m.user for m in await memberships.for_workspace("acme")} == {"alice", "bob"}
        assert {m.workspace for m in await memberships.for_user("alice")} == {"acme", "other"}
        assert await memberships.get("nobody", "acme") is None
        assert await memberships.remove("nobody", "acme") is False


def settings_for(plugin: str, tmp_path: Path) -> HubSettings:
    if plugin == "memory":
        return hub_settings()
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
        }
    )


@pytest.mark.parametrize("plugin", ["memory", "sqlite"])
@pytest.mark.parametrize("first", ["remove", "demote"])
async def test_two_changes_at_once_leave_one_owner(
    registry: PluginRegistry, tmp_path: Path, plugin: str, first: str
) -> None:
    async with hub_manager(settings_for(plugin, tmp_path), registry) as hub:
        memberships = Memberships(hub, on_removed=noop_removed)
        await add_active_users(hub, "ann", "bob")
        await memberships.set("ann", "acme", Role.OWNER)
        await memberships.set("bob", "acme", Role.OWNER)
        one = Memberships(hub, on_removed=noop_removed)
        two = Memberships(hub, on_removed=noop_removed)

        async def remove_ann() -> bool:
            return await one.remove("ann", "acme")

        async def demote_bob() -> Membership:
            return await two.set("bob", "acme", Role.ADMIN)

        calls = (remove_ann(), demote_bob()) if first == "remove" else (demote_bob(), remove_ann())
        results = await asyncio.gather(*calls, return_exceptions=True)

        assert sum(isinstance(result, NotAllowed) for result in results) == 1
        owners = [
            member.user
            for member in await memberships.for_workspace("acme")
            if member.role is Role.OWNER
        ]
        assert owners == (["bob"] if first == "remove" else ["ann"])


async def test_a_demotion_is_undone_when_another_writer_demotes_the_other_owner(
    registry: PluginRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        memberships = Memberships(hub, on_removed=noop_removed)
        await add_active_users(hub, "ann", "bob")
        ann = await memberships.set("ann", "acme", Role.OWNER)
        bob = await memberships.set("bob", "acme", Role.OWNER)
        original_upsert = hub.upsert_record
        triggered = False

        async def upsert[R: Record](record: R) -> R:
            nonlocal triggered
            if not triggered and isinstance(record, Membership) and record.role is Role.ADMIN:
                triggered = True
                await original_upsert(bob.model_copy(update={"role": Role.ADMIN}))
            return await original_upsert(record)

        monkeypatch.setattr(hub, "upsert_record", upsert)

        with pytest.raises(NotAllowed, match="owner"):
            await memberships.set("ann", "acme", Role.ADMIN)

        assert triggered
        restored = await memberships.get("ann", "acme")
        assert restored is not None
        assert restored.id == ann.id
        assert restored.role is Role.OWNER
        other = await memberships.get("bob", "acme")
        assert other is not None
        assert other.role is Role.ADMIN


async def test_a_removal_is_undone_when_another_writer_demotes_the_other_owner(
    registry: PluginRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        memberships = Memberships(hub, on_removed=noop_removed)
        await add_active_users(hub, "ann", "bob")
        ann = await memberships.set("ann", "acme", Role.OWNER)
        bob = await memberships.set("bob", "acme", Role.OWNER)
        original_delete = hub.delete_record
        original_upsert = hub.upsert_record
        triggered = False

        async def delete[R: Record](kind: type[R], record_id: UUID) -> bool:
            nonlocal triggered
            if not triggered and kind is Membership and record_id == ann.id:
                triggered = True
                await original_upsert(bob.model_copy(update={"role": Role.ADMIN}))
            return await original_delete(kind, record_id)

        monkeypatch.setattr(hub, "delete_record", delete)

        with pytest.raises(NotAllowed, match="owner"):
            await memberships.remove("ann", "acme")

        assert triggered
        restored = await memberships.get("ann", "acme")
        assert restored is not None
        assert restored.id == ann.id
        assert restored.role is Role.OWNER
        other = await memberships.get("bob", "acme")
        assert other is not None
        assert other.role is Role.ADMIN


def test_the_people_records_are_hub_records_with_their_constraints() -> None:
    assert User.scope is RecordScope.HUB
    assert Membership.scope is RecordScope.HUB
    assert Invite.scope is RecordScope.HUB
    assert User.unique == (("handle",), ("email",))
    assert Membership.unique == (("user", "workspace"),)
    assert Invite.unique == (("token_hash",),)


def test_a_user_s_handle_is_lowercase_and_email_is_lowercased() -> None:
    user = User(handle="alice_1", email="ALICE@Example.COM")

    assert user.email == "alice@example.com"
    assert user.status is UserStatus.INVITED
    assert user.hub_admin is False
    assert user.default_workspace is None
    with pytest.raises(ValidationError):
        User(handle="Alice")
    with pytest.raises(ValidationError):
        User(handle="a")


def test_an_invite_lasts_seven_days_and_lowercases_its_email() -> None:
    before = utcnow()
    invite = Invite(
        workspace="acme",
        role=Role.MEMBER,
        email="BOB@Example.COM",
        token_hash=hashlib.sha256(b"hash").hexdigest(),
        created_by="admin",
    )

    assert invite.email == "bob@example.com"
    assert invite.used_by is None
    assert before + timedelta(days=7) <= invite.expires_at <= utcnow() + timedelta(days=7)


def test_the_people_examples_are_valid() -> None:
    example = Invite.example()
    assert example.used_by is None
    assert User.example().status is UserStatus.ACTIVE
    assert Membership.example().role is Role.OWNER
