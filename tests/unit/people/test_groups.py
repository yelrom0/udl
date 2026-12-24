"""
---------------
- test_groups.py -
---------------

Groups of people and agents (57.1): their records, the provider that keeps them, and the
rules that a group's members are real members of its workspace, that groups do not nest, and
that a provider-managed group is read-only by hand.
"""

# System Imports
import asyncio

# Package Imports
import pytest

# Local Imports
from udl.config import DBConnectionConfig, DBSettings
from udl.db.manager import DBManager
from udl.db.records import Record, RecordScope
from udl.errors import ConfigError, DoesNotExist, NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.groups import Groups
from udl.people.records import Group, GroupMember, Membership, Role, User, UserStatus
from udl.plugins.apps.orch.records import Agent as AgentRecord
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


async def no_agents(name: str) -> bool:
    return False


async def seed_hub(db: DBManager) -> None:
    await db.upsert_record(
        User(handle="alice", email="alice@example.com", status=UserStatus.ACTIVE)
    )
    await db.upsert_record(User(handle="bob", email="bob@example.com", status=UserStatus.ACTIVE))
    await db.upsert_record(Membership(user="alice", workspace="acme", role=Role.MEMBER))
    await db.upsert_record(Membership(user="bob", workspace="other", role=Role.MEMBER))


def test_groups_are_hub_records_with_their_constraints() -> None:
    group = Group.example()
    member = GroupMember.example()
    assert group.scope is RecordScope.HUB
    assert member.scope is RecordScope.HUB
    assert Group.unique == (("workspace", "name"),)
    assert GroupMember.unique == (("workspace", "group", "member"),)
    assert group.name == "editors"
    assert group.managed_by == "people"
    assert member.member == "user:alice"
    assert member.added_by == "user:alice"
    assert member.managed_by == "people"


def test_a_group_provider_is_people_or_a_provider_name() -> None:
    assert Group(workspace="acme", name="editors", managed_by="provider:gmail").managed_by == (
        "provider:gmail"
    )
    with pytest.raises(ValueError, match="pattern"):
        Group(workspace="acme", name="editors", managed_by="gmail")


async def test_groups_are_listed_created_changed_and_deleted(registry: PluginRegistry) -> None:
    async with hub_manager(hub_settings(), registry) as db:
        await seed_hub(db)
        groups = Groups(db, hub=True, workspace="acme", agent_exists=no_agents)
        created = await groups.set("editors", title="Editors", description="People who edit")
        assert created.name == "editors"
        assert created.managed_by == "people"
        assert [one.name for one in await groups.list()] == ["editors"]
        assert (await groups.get("editors")).title == "Editors"
        changed = await groups.set("editors", title="Writers")
        assert changed.title == "Writers"
        other = await Groups(db, hub=True, workspace="other", agent_exists=no_agents).set("editors")
        assert other.name == "editors"  # (unique per workspace)
        assert await groups.delete("editors") is True
        with pytest.raises(DoesNotExist):
            await groups.get("editors")
        assert (
            await Groups(db, hub=True, workspace="other", agent_exists=no_agents).get("editors")
        ).name == "editors"


async def test_a_group_takes_only_real_members_of_its_workspace(
    registry: PluginRegistry,
) -> None:
    async with hub_manager(hub_settings(), registry) as db:
        await seed_hub(db)
        groups = Groups(db, hub=True, workspace="acme", agent_exists=no_agents)
        await groups.set("editors")
        added = await groups.add("editors", "user:alice", added_by="user:alice")
        assert added.member == "user:alice"
        assert added.added_by == "user:alice"
        assert await groups.add("editors", "user:alice") == added
        assert [one.member for one in await groups.members("editors")] == ["user:alice"]
        with pytest.raises(NotAllowed):
            await groups.add("editors", "user:bob")  # (bob is in another workspace)
        with pytest.raises(NotAllowed):
            await groups.add("editors", "user:nobody")
        with pytest.raises(ConfigError):
            await groups.add("editors", "alice")
        with pytest.raises(NotAllowed, match="nest"):
            await groups.add("editors", "group:other")
        with pytest.raises(DoesNotExist):
            await groups.add("missing", "user:alice")
        assert await groups.remove("editors", "user:alice") is True
        assert await groups.remove("editors", "user:alice") is False


async def test_two_adds_at_once_answer_the_member_that_is_there(
    registry: PluginRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub_manager(hub_settings(), registry) as db:
        await seed_hub(db)
        groups = Groups(db, hub=True, workspace="acme", agent_exists=no_agents)
        await groups.set("editors")
        original = db.upsert_record
        gate = asyncio.Event()
        entered = 0

        async def slow_upsert[R: Record](record: R) -> R:
            nonlocal entered
            entered += 1
            if entered == 2:
                gate.set()
            await gate.wait()
            return await original(record)

        monkeypatch.setattr(db, "upsert_record", slow_upsert)
        first, second = await asyncio.gather(
            groups.add("editors", "user:alice"),
            groups.add("editors", "user:alice"),
        )
        assert first == second
        assert [one.member for one in await groups.members("editors")] == ["user:alice"]


async def test_agents_must_exist_to_join_a_group(registry: PluginRegistry) -> None:
    async with hub_manager(hub_settings(), registry) as db:
        await seed_hub(db)
        agents = {"bot"}
        groups = Groups(
            db,
            hub=True,
            workspace="acme",
            agent_exists=lambda name: asyncio.sleep(0, result=name in agents),
        )
        await groups.set("editors")
        await groups.add("editors", "agent:bot")
        with pytest.raises(NotAllowed):
            await groups.add("editors", "agent:missing")
        agents.remove("bot")
        assert await groups.remove_member_everywhere("agent:bot") == 1
        assert await groups.members("editors") == []
        with pytest.raises(NotAllowed):
            await groups.add("editors", "agent:bot")


async def test_a_provider_managed_group_is_read_only_by_hand(registry: PluginRegistry) -> None:
    async with hub_manager(hub_settings(), registry) as db:
        await seed_hub(db)
        groups = Groups(db, hub=True, workspace="acme", agent_exists=no_agents)
        await groups.set("mail-team", managed_by="provider:gmail")
        with pytest.raises(NotAllowed, match="provider:gmail"):
            await groups.add("mail-team", "user:alice")
        with pytest.raises(NotAllowed, match="provider:gmail"):
            await groups.set("mail-team", title="Nope")
        with pytest.raises(NotAllowed, match="provider:gmail"):
            await groups.delete("mail-team")


async def test_membership_changes_say_who_was_added_and_removed(
    registry: PluginRegistry,
) -> None:
    async with hub_manager(hub_settings(), registry) as db:
        await seed_hub(db)
        changes: list[tuple[str, list[str], list[str]]] = []

        async def changed(group: Group, added: list[str], removed: list[str]) -> None:
            changes.append((group.name, added, removed))

        groups = Groups(db, hub=True, workspace="acme", agent_exists=no_agents, on_changed=changed)
        await groups.set("editors")
        await groups.set("editors", title="Writers")
        await groups.add("editors", "user:alice")
        await groups.remove("editors", "user:alice")
        await groups.delete("editors")
        assert changes == [
            ("editors", [], []),
            ("editors", [], []),
            ("editors", ["user:alice"], []),
            ("editors", [], ["user:alice"]),
            ("editors", [], []),
        ]


async def test_removing_a_member_takes_them_out_of_every_group(
    registry: PluginRegistry,
) -> None:
    async with hub_manager(hub_settings(), registry) as db:
        await seed_hub(db)
        groups = Groups(db, hub=True, workspace="acme", agent_exists=no_agents)
        await groups.set("editors")
        await groups.set("writers")
        await groups.add("editors", "user:alice")
        await groups.add("writers", "user:alice")
        assert await groups.remove_member_everywhere("user:alice") == 2
        assert await groups.members("editors") == []
        assert await groups.members("writers") == []


async def test_a_standalone_udl_keeps_groups_with_its_owner_and_agents(
    registry: PluginRegistry,
) -> None:
    settings = DBSettings(
        connections=[
            DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
        ]
    )
    async with DBManager(settings, registry) as db:
        await db.upsert_record(
            AgentRecord.model_validate({"name": "bot", "title": "Bot", "runner": "fake"})
        )
        groups = Groups(
            db,
            hub=False,
            workspace="default",
            agent_exists=lambda name: asyncio.sleep(0, result=name == "bot"),
        )
        await groups.set("editors")
        await groups.add("editors", "user:owner")
        await groups.add("editors", "agent:bot")
        assert sorted(one.member for one in await groups.members("editors")) == [
            "agent:bot",
            "user:owner",
        ]
        with pytest.raises(NotAllowed):
            await groups.add("editors", "user:alice")
        with pytest.raises(NotAllowed):
            await groups.add("editors", "agent:missing")
