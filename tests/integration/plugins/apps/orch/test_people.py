"""
-------------------
- test_people.py -
-------------------

The orchestrator learns about people (32.8): agents have owners, only an owner controls its
agent, old agents are given to the hub's first admin, and each person has an inbox of their own.
"""

# System Imports
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.errors import NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import Membership, Role, User, UserStatus
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import name_rewrite
from udl.plugins.apps.orch.agents import Agent as AgentShape
from udl.plugins.apps.orch.models import Inbox, QuestionState
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Feature,
    FeatureRecords,
    HumanAction,
    Project,
    ProjectRecords,
    Question,
    QuestionRecords,
    Task,
    TaskRecords,
)


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "workspaces": {"acme": {"local": True}},
        }
    )


@pytest.fixture
async def hub_service(tmp_path: Path) -> AsyncIterator[tuple[UDLService, DBManager]]:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(
            settings(tmp_path, hub=hub_settings()),
            registry=registry,
            workspace="acme",
            hub_db=hub,
        ) as service,
    ):
        records = AppRecords(service.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await FeatureRecords(records).save_feature(
            Feature(project="udl", key="F-1", title="People", spec="32.8.")
        )
        await TaskRecords(records).save_task(
            Task(project="udl", feature="F-1", key="F-1.1", title="One")
        )
        yield service, hub


async def add_user(
    hub: DBManager,
    handle: str,
    *,
    role: Role = Role.MEMBER,
    hub_admin: bool = False,
    created_at: datetime | None = None,
) -> User:
    user = User(
        handle=handle,
        display_name=handle.title(),
        email=f"{handle}@example.com",
        status=UserStatus.ACTIVE,
        hub_admin=hub_admin,
    )
    if created_at is not None:
        user = user.model_copy(update={"created_at": created_at})
    await hub.upsert_record(user)
    await hub.upsert_record(Membership(user=handle, workspace="acme", role=role))
    return user


async def test_an_agent_needs_an_owner_on_a_hub(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.ADMIN)

    with pytest.raises(NotAllowed, match="needs an owner"):
        await service.call("orch_set_agent", {"name": "doer", "title": "Doer", "runner": "fake"})

    with pytest.raises(NotAllowed, match="no user 'ghost'"):
        await service.call(
            "orch_set_agent",
            {"name": "doer", "title": "Doer", "runner": "fake", "owner": "ghost"},
        )

    made = await service.call(
        "orch_set_agent",
        {"name": "doer", "title": "Doer", "runner": "fake", "owner": "alice"},
    )
    assert isinstance(made, AgentShape)
    assert made.owner == "alice"


async def test_only_the_owner_may_assign_pause_or_send(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.ADMIN)
    await add_user(hub, "bob", role=Role.ADMIN)
    await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(name="doer", title="Doer", runner="fake", owner="alice")
    )

    bob = current_principal.set(Principal(kind=PrincipalKind.USER, name="bob"))
    try:
        with pytest.raises(NotAllowed, match="owner of 'doer'"):
            await service.call("orch_assign", {"key": "F-1.1", "agent": "doer", "project": "udl"})
        with pytest.raises(NotAllowed, match="owner of 'doer'"):
            await service.call("orch_pause_agent", {"name": "doer"})
        with pytest.raises(NotAllowed, match="owner of 'doer'"):
            await service.call("orch_send", {"agent": "doer", "text": "Hello"})
    finally:
        current_principal.reset(bob)

    alice = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        await service.call("orch_assign", {"key": "F-1.1", "agent": "doer", "project": "udl"})
        paused = await service.call("orch_pause_agent", {"name": "doer"})
        assert isinstance(paused, AgentShape)
        assert paused.paused is True
    finally:
        current_principal.reset(alice)


async def test_old_agents_go_to_the_first_hub_admin(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    start = datetime(2026, 1, 1, tzinfo=UTC)
    await add_user(hub, "alice", role=Role.ADMIN, hub_admin=True, created_at=start)
    await add_user(
        hub,
        "bob",
        role=Role.ADMIN,
        hub_admin=True,
        created_at=start + timedelta(days=1),
    )
    await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(name="doer", title="Doer", runner="fake")
    )

    await name_rewrite.rewrite(AppRecords(service.db), hub=hub, workspace="acme")

    found = await AgentRecords(AppRecords(service.db)).agent("doer")
    assert found is not None
    assert found.owner == "alice"


async def test_each_person_has_their_own_inbox(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.ADMIN)
    await add_user(hub, "bob", role=Role.MEMBER)
    records = AppRecords(service.db)
    await records.save(
        HumanAction(project="udl", key="A-1", title="Alice's", assignee="user:alice")
    )
    await records.save(HumanAction(project="udl", key="A-2", title="Bob's", assignee="user:bob"))
    await QuestionRecords(records).save_question(
        Question(project="udl", key="Q-1", title="Which?", to="humans", state=QuestionState.OPEN)
    )

    alice = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        mine = await service.call("orch_inbox", {"for": "me"})
        assert isinstance(mine, Inbox)
        assert [one.key for one in mine.actions] == ["A-1"]
        assert [one.key for one in mine.questions] == ["Q-1"]
    finally:
        current_principal.reset(alice)

    bob = current_principal.set(Principal(kind=PrincipalKind.USER, name="bob"))
    try:
        mine = await service.call("orch_inbox", {"for": "me"})
        assert isinstance(mine, Inbox)
        assert [one.key for one in mine.actions] == ["A-2"]
        assert mine.questions == []
        everything = await service.call("orch_inbox", {"for": "all"})
        assert isinstance(everything, Inbox)
        assert [one.key for one in everything.questions] == ["Q-1"]
    finally:
        current_principal.reset(bob)
