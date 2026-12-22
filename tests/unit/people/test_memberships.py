"""
---------------------
- test_memberships.py -
---------------------

Memberships of a hub's workspaces (32.1): the last owner of a workspace cannot be removed or
demoted, and the people records validate and default as their card says.
"""

# System Imports
import hashlib
from datetime import timedelta

# Package Imports
import pytest
from pydantic import ValidationError

# Local Imports
from udl.db.models import utcnow
from udl.db.records import RecordQuery, RecordScope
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


async def test_a_workspace_keeps_its_last_owner_when_demoting_or_removing_them(
    registry: PluginRegistry,
) -> None:
    async with hub_manager(hub_settings(), registry) as hub:
        memberships = Memberships(hub)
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
        memberships = Memberships(hub)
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
        memberships = Memberships(hub)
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
        memberships = Memberships(hub)
        await memberships.set("alice", "acme", Role.OWNER)
        await memberships.set("bob", "acme", Role.MEMBER)
        await memberships.set("alice", "other", Role.GUEST)

        assert {m.user for m in await memberships.for_workspace("acme")} == {"alice", "bob"}
        assert {m.workspace for m in await memberships.for_user("alice")} == {"acme", "other"}
        assert await memberships.get("nobody", "acme") is None
        assert await memberships.remove("nobody", "acme") is False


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
    example = Invite.example()
    assert example.used_by is None
    assert User.example().status is UserStatus.ACTIVE
    assert Membership.example().role is Role.OWNER
