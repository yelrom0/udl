"""
-----------------------
- test_agents_access.py -
-----------------------

57.4: what an agent and an automation may do through a real service and a hub: an agent's role
is checked by the permission engine, never more than its owner, read fresh at every call.
"""

# System Imports
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from support.interfaces import Harness
from udl.automations.runner import ActionRunner
from udl.config import APISettings, WebSettings
from udl.core.service import UDLService
from udl.errors import ActionFailed, NotAllowed
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import Membership, ProjectRole, Role, User, UserStatus
from udl.plugins.actions.base import Action
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import Project, ProjectMember
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import APPS, DATABASES


def hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
            "public_url": "http://localhost:8765",
        }
    )


@asynccontextmanager
async def hub_service(
    tmp_path: Path,
) -> AsyncGenerator[tuple[UDLService, Any, Harness]]:
    clock = FakeClock()
    harness = Harness(
        tmp_path,
        clock=clock,
        api=APISettings(),
        hub=hub_settings(tmp_path),
        web=WebSettings(enabled=True),
    )
    harness.registry.register(DATABASES, SQLitePlugin)
    harness.registry.register(APPS, Orch)
    app = create_app(harness.settings, make_service=harness.service)
    async with app.router.lifespan_context(app):
        hub = app.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="default"))
        service = await app.state.workspace_services.get("default")
        yield service, hub, harness


async def call_as(service: UDLService, who: Principal, name: str, body: dict[str, Any]) -> Any:
    token = current_principal.set(who)
    try:
        return await service.call(name, body)
    finally:
        current_principal.reset(token)


async def test_an_owner_losing_a_permission_mid_task_refuses_the_agents_next_call(
    tmp_path: Path,
) -> None:
    async with hub_service(tmp_path) as (service, hub, _harness):
        alice = await hub.upsert_record(
            User(
                handle="alice",
                display_name="Alice",
                email="a@example.com",
                status=UserStatus.ACTIVE,
            )
        )
        membership = await hub.upsert_record(
            Membership(user="alice", workspace="default", role=Role.OWNER)
        )
        await service.db.upsert_record(Project(name="udl", title="udl"))
        agent = Principal(
            kind=PrincipalKind.AGENT,
            name="builder",
            role="reviewer",
            on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice", user_id=alice.id),
        )
        # (The owner is an owner: the agent may read the project.)
        await call_as(service, agent, "orch_list_projects", {})

        # (The owner is made a guest in the middle of the agent's work.)
        await hub.upsert_record(membership.model_copy(update={"role": Role.GUEST}))
        with pytest.raises(NotAllowed):
            await call_as(service, agent, "orch_list_projects", {})

        # (A guest with a viewer seat in the project may still read it.)
        await service.db.upsert_record(
            ProjectMember(project="udl", user="alice", role=ProjectRole.VIEWER)
        )
        await call_as(service, agent, "orch_list_projects", {})


async def test_an_agent_of_a_disabled_user_is_refused(tmp_path: Path) -> None:
    async with hub_service(tmp_path) as (service, hub, _harness):
        alice = await hub.upsert_record(
            User(
                handle="alice",
                display_name="Alice",
                email="a@example.com",
                status=UserStatus.ACTIVE,
            )
        )
        await hub.upsert_record(Membership(user="alice", workspace="default", role=Role.OWNER))
        await service.db.upsert_record(Project(name="udl", title="udl"))
        agent = Principal(
            kind=PrincipalKind.AGENT,
            name="builder",
            role="reviewer",
            on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice", user_id=alice.id),
        )
        await call_as(service, agent, "orch_list_projects", {})

        await hub.upsert_record(alice.model_copy(update={"status": UserStatus.DISABLED}))
        with pytest.raises(NotAllowed):
            await call_as(service, agent, "orch_list_projects", {})


async def test_every_built_in_agent_role_under_a_guest_owner_is_refused(tmp_path: Path) -> None:
    async with hub_service(tmp_path) as (service, hub, _harness):
        alice = await hub.upsert_record(
            User(
                handle="alice",
                display_name="Alice",
                email="a@example.com",
                status=UserStatus.ACTIVE,
            )
        )
        await hub.upsert_record(Membership(user="alice", workspace="default", role=Role.GUEST))
        await service.db.upsert_record(Project(name="udl", title="udl"))
        owner = Principal(kind=PrincipalKind.USER, name="alice", user_id=alice.id)
        for roles in (
            ("agent-worker",),
            ("agent-supervisor",),
            ("agent-assigns",),
            ("agent-answers",),
            ("agent-reviews",),
            ("agent-plans",),
            ("agent-reviewer",),
            ("agent-admin",),
        ):
            agent = Principal(
                kind=PrincipalKind.AGENT, name="builder", roles=roles, on_behalf_of=owner
            )
            with pytest.raises(NotAllowed):
                await call_as(service, agent, "orch_list_projects", {})


async def test_an_automation_whose_owner_left_is_refused(tmp_path: Path) -> None:
    async with hub_service(tmp_path) as (service, hub, _harness):
        alice = await hub.upsert_record(
            User(
                handle="alice",
                display_name="Alice",
                email="a@example.com",
                status=UserStatus.ACTIVE,
            )
        )
        membership = await hub.upsert_record(
            Membership(user="alice", workspace="default", role=Role.OWNER)
        )
        runner = ActionRunner(service)
        action = Action(
            name="act",
            plugin="script",
            options={},
            saved_by=alice.id,
            access=["automation-basic"],
        )
        who = await runner.principal_for(alice.id, action.access)
        assert who.on_behalf_of is not None
        assert who.on_behalf_of.name == "alice"

        await hub.upsert_record(membership.model_copy(update={"role": Role.GUEST}))
        # (Still a member, so it runs; the ceiling is what it may do.)
        who = await runner.principal_for(alice.id, action.access)
        assert who.on_behalf_of is not None

        await hub.delete_record(Membership, membership.id)
        with pytest.raises(ActionFailed, match="no longer a member"):
            await runner.principal_for(alice.id, action.access)

        await hub.upsert_record(alice.model_copy(update={"status": UserStatus.DISABLED}))
        with pytest.raises(ActionFailed, match="no longer active"):
            await runner.principal_for(alice.id, action.access)
