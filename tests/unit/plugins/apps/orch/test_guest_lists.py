"""
-----------------------
- test_guest_lists.py -
-----------------------

A guest sees only the projects they are a member of in orch's lists (32.7).
"""

# System Imports
from collections.abc import AsyncIterator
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
from udl.people.records import Membership, ProjectRole, Role, User, UserStatus
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.agents import Agents
from udl.plugins.apps.orch.models import (
    Actions,
    Features,
    FoundTasks,
    Inbox,
    MergeList,
    MergePolicy,
    Projects,
    Questions,
    Tasks,
)
from udl.plugins.apps.orch.records import (
    Feature,
    FeatureRecords,
    Project,
    ProjectMember,
    ProjectRecords,
    Task,
    TaskRecords,
)


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )


@pytest.fixture
async def hub_service(tmp_path: Path) -> AsyncIterator[tuple[UDLService, DBManager]]:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(settings(tmp_path), registry=registry, workspace="acme", hub_db=hub) as service,
    ):
        records = AppRecords(service.db)
        projects = ProjectRecords(records)
        await projects.save_project(
            Project(name="udl", title="udl", merge=MergePolicy.HUMAN, rules="Rules.")
        )
        await projects.save_project(
            Project(name="other", title="other", merge=MergePolicy.HUMAN, rules="Rules.")
        )
        features = FeatureRecords(records)
        await features.save_feature(Feature(project="udl", key="26", title="One", spec="Spec."))
        await features.save_feature(Feature(project="other", key="1", title="Two", spec="Spec."))
        tasks = TaskRecords(records)
        await tasks.save_task(Task(project="udl", feature="26", key="26.1", title="Mine"))
        await tasks.save_task(Task(project="other", feature="1", key="1.1", title="Theirs"))
        yield service, hub


async def add_guest(service: UDLService, hub: DBManager) -> User:
    user = await hub.upsert_record(
        User(handle="gina", display_name="Gina", status=UserStatus.ACTIVE)
    )
    await hub.upsert_record(Membership(user="gina", workspace="acme", role=Role.GUEST))
    await service.db.upsert_record(
        ProjectMember(project="udl", user="gina", role=ProjectRole.VIEWER)
    )
    return user


async def test_a_guest_lists_only_their_projects(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    user = await add_guest(service, hub)
    token = current_principal.set(
        Principal(
            kind=PrincipalKind.USER,
            name=user.handle,
            user_id=user.id,
            workspace="acme",
            role="guest",
        )
    )
    try:
        listed = await service.call("orch_list_projects", {})
        assert isinstance(listed, Projects)
        assert [one.name for one in listed.projects] == ["udl"]

        with pytest.raises(NotAllowed):
            await service.call("orch_list_tasks", {"project": "other"})

        tasks = await service.call("orch_list_tasks", {"project": "udl"})
        assert isinstance(tasks, Tasks)
        assert [one.key for one in tasks.tasks] == ["26.1"]
    finally:
        current_principal.reset(token)


async def test_a_guest_s_inbox_and_search_default_to_their_project(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    user = await add_guest(service, hub)
    token = current_principal.set(
        Principal(
            kind=PrincipalKind.USER,
            name=user.handle,
            user_id=user.id,
            workspace="acme",
            role="guest",
        )
    )
    try:
        inbox = await service.call("orch_inbox", {})
        assert isinstance(inbox, Inbox)
        assert inbox.project == "udl"
        found = await service.call("orch_search", {"query": "Mine"})
        assert isinstance(found, FoundTasks)
        assert found.project == "udl"
        assert [one.key for one in found.tasks] == ["26.1"]
    finally:
        current_principal.reset(token)


async def test_a_member_lists_every_project(hub_service: tuple[UDLService, DBManager]) -> None:
    service, hub = hub_service
    user = await hub.upsert_record(User(handle="mia", display_name="Mia", status=UserStatus.ACTIVE))
    await hub.upsert_record(Membership(user="mia", workspace="acme", role=Role.MEMBER))
    token = current_principal.set(
        Principal(
            kind=PrincipalKind.USER,
            name=user.handle,
            user_id=user.id,
            workspace="acme",
            role="member",
        )
    )
    try:
        listed = await service.call("orch_list_projects", {})
        assert isinstance(listed, Projects)
        assert sorted(one.name for one in listed.projects) == ["other", "udl"]
    finally:
        current_principal.reset(token)


async def test_a_guest_s_every_project_list_defaults_to_their_project(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    user = await add_guest(service, hub)
    token = current_principal.set(
        Principal(
            kind=PrincipalKind.USER,
            name=user.handle,
            user_id=user.id,
            workspace="acme",
            role="guest",
        )
    )
    try:
        features = await service.call("orch_list_features", {})
        assert isinstance(features, Features)
        assert features.project == "udl"
        assert [one.key for one in features.features] == ["26"]

        actions = await service.call("orch_list_actions", {})
        assert isinstance(actions, Actions)
        assert actions.project == "udl"

        questions = await service.call("orch_list_questions", {})
        assert isinstance(questions, Questions)
        assert questions.project == "udl"

        merged = await service.call("orch_merge_list", {})
        assert isinstance(merged, MergeList)
        assert merged.ready == []

        for operation in (
            "orch_list_features",
            "orch_list_tasks",
            "orch_list_actions",
            "orch_list_questions",
            "orch_merge_list",
            "orch_inbox",
            "orch_search",
        ):
            request = {"query": "Theirs"} if operation == "orch_search" else {}
            with pytest.raises(NotAllowed):
                await service.call(operation, {**request, "project": "other"})
    finally:
        current_principal.reset(token)


async def test_a_guest_s_agents_list_shows_only_agents_on_their_projects(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.plugins.apps.orch.agents import ListAgentsRequest
    from udl.plugins.apps.orch.records import Agent, AgentRecords

    service, hub = hub_service
    user = await add_guest(service, hub)
    agents = AgentRecords(AppRecords(service.db))
    await agents.save_agent(Agent(name="mine", title="Mine", runner="fake", projects=["udl"]))
    await agents.save_agent(Agent(name="theirs", title="Theirs", runner="fake", projects=["other"]))
    token = current_principal.set(
        Principal(
            kind=PrincipalKind.USER,
            name=user.handle,
            user_id=user.id,
            workspace="acme",
            role="guest",
        )
    )
    try:
        listed = await service.call("orch_list_agents", ListAgentsRequest(project="udl"))
        assert isinstance(listed, Agents)
        assert [one.agent.name for one in listed.items] == ["mine"]
        with pytest.raises(NotAllowed):
            await service.call("orch_list_agents", ListAgentsRequest(project="other"))
        all_agents = await service.call("orch_list_agents", ListAgentsRequest())
        assert isinstance(all_agents, Agents)
        assert [one.agent.name for one in all_agents.items] == ["mine"]
    finally:
        current_principal.reset(token)
