"""
----------------------------------
- test_agents_make_agents.py -
----------------------------------

62.14: agents can make agents. A permission of its own (`orch.agents`) guards the four
operations, a maker can only hand on what it has, and `agents_per_maker` caps what one
maker creates.
"""

# System Imports
import asyncio
from collections.abc import AsyncIterator, Mapping
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.models import JsonObject
from udl.errors import NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.policy import Statement
from udl.people.principals import OWNER, Principal, PrincipalKind, current_principal
from udl.people.records import AccessRule, Membership, Role, User, UserStatus
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.agents import Agent as AgentShape
from udl.plugins.apps.orch.agents import AgentRole
from udl.plugins.apps.orch.records import Agent, AgentRecords
from udl.plugins.apps.orch.settings import OrchSettings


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
        yield service, hub


async def _user(hub: DBManager, handle: str, role: Role = Role.MEMBER) -> None:
    await hub.upsert_record(
        User(
            handle=handle,
            display_name=handle.title(),
            email=f"{handle}@example.com",
            status=UserStatus.ACTIVE,
        )
    )
    await hub.upsert_record(Membership(user=handle, workspace="acme", role=role))


async def _allow_making(hub: DBManager, subject: str) -> None:
    await hub.upsert_record(
        AccessRule(
            workspace="acme",
            subject=subject,
            statement=Statement(
                effect="allow",
                permissions=("orch.agents", "orch.work", "github.pull"),
                resources=("workspace",),
            ),
            created_by="owner",
        )
    )


async def _agent(
    service: UDLService,
    name: str,
    *,
    owner: str | None = None,
    role: AgentRole = AgentRole.IMPLEMENTER,
    access: list[str] | None = None,
    manager: str | None = None,
    host: str = "local",
    runner: str = "claude-code",
    runner_options: JsonObject | None = None,
    model: str = "openrouter/deepseek/deepseek-v4.1-flash",
    projects: list[str] | None = None,
    max_open_tasks: int = 3,
) -> Agent:
    return await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(
            name=name,
            owner=owner,
            title=name,
            runner=runner,
            runner_options=runner_options or {},
            model=model,
            host=host,
            role=role,
            access=access,
            manager=manager,
            projects=projects or [],
            max_open_tasks=max_open_tasks,
        )
    )


async def _call_as(
    service: UDLService,
    who: Principal,
    operation: str,
    request: Mapping[str, object],
) -> object:
    token = current_principal.set(who)
    try:
        return await service.call(operation, request)
    finally:
        current_principal.reset(token)


async def test_an_agent_with_the_right_creates_a_helper_like_itself(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    maker = await _agent(
        service,
        "maker",
        owner="alice",
        role=AgentRole.MANAGER,
        access=["agent-supervisor", "agent-makes-agents"],
        model="openrouter/deepseek/deepseek-v4.1-flash",
    )
    who = Principal(
        kind=PrincipalKind.AGENT,
        name=maker.name,
        role="manager",
        roles=tuple(maker.access_roles()),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    made = await _call_as(
        service,
        who,
        "orch_set_agent",
        {
            "name": "helper",
            "title": "Helper",
            "like": "maker",
            "brief": "Do the small things.",
        },
    )
    assert isinstance(made, AgentShape)
    assert made.name == "helper"
    assert made.owner == "alice"
    assert made.manager == "maker"
    assert isinstance(made, AgentShape)
    assert made.made_by == "maker"
    assert made.enabled is True
    assert made.host == "local"
    assert isinstance(made, AgentShape)
    assert made.runner == "claude-code"


async def test_an_agent_may_not_hand_on_more_than_it_has(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    maker = await _agent(
        service,
        "maker",
        owner="alice",
        role=AgentRole.MANAGER,
        access=["agent-supervisor", "agent-makes-agents"],
    )
    await hub.upsert_record(
        AccessRule(
            workspace="acme",
            subject="user:alice",
            statement=Statement(
                effect="allow",
                permissions=("orch.agents", "orch.work", "github.pull"),
                resources=("workspace",),
            ),
            created_by="owner",
        )
    )
    who = Principal(
        kind=PrincipalKind.AGENT,
        name=maker.name,
        role="manager",
        roles=tuple(maker.access_roles()),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    # A role with a statement the maker does not hold (orch.admin on the workspace).
    await service.roles().save_role(
        "too-strong",
        title="Too strong",
        description="",
        statements=[
            Statement(
                effect="allow",
                permissions=("orch.admin",),
                resources=("workspace",),
            )
        ],
    )
    with pytest.raises(NotAllowed, match="more than"):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {
                "name": "helper",
                "title": "Helper",
                "like": "maker",
                "access": ["too-strong"],
            },
        )


async def test_the_maker_count_stops_a_maker_at_its_limit(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    maker = await _agent(
        service,
        "maker",
        owner="alice",
        role=AgentRole.MANAGER,
        access=["agent-supervisor", "agent-makes-agents"],
    )
    await _allow_making(hub, "user:alice")
    who = Principal(
        kind=PrincipalKind.AGENT,
        name=maker.name,
        role="manager",
        roles=tuple(maker.access_roles()),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    orch = await service.apps.get("orch")
    orch.settings = OrchSettings(agents_per_maker=2)
    for index in range(2):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": f"h{index}", "title": f"H{index}", "like": "maker"},
        )
    with pytest.raises(NotAllowed, match="2"):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "h2", "title": "H2", "like": "maker"},
        )


async def test_two_agents_made_at_the_same_moment_obey_the_limit(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    maker = await _agent(
        service,
        "maker",
        owner="alice",
        role=AgentRole.MANAGER,
        access=["agent-supervisor", "agent-makes-agents"],
    )
    await _allow_making(hub, "user:alice")
    who = Principal(
        kind=PrincipalKind.AGENT,
        name=maker.name,
        role="manager",
        roles=tuple(maker.access_roles()),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    orch = await service.apps.get("orch")
    orch.settings = OrchSettings(agents_per_maker=1)
    results = await asyncio.gather(
        _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "one", "title": "One", "like": "maker"},
        ),
        _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "two", "title": "Two", "like": "maker"},
        ),
        return_exceptions=True,
    )
    made = [one for one in results if not isinstance(one, Exception)]
    refused = [one for one in results if isinstance(one, NotAllowed)]
    assert len(made) == 1
    assert len(refused) == 1


async def test_a_member_without_the_right_cannot_make_an_agent(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    with pytest.raises(NotAllowed, match=r"orch\.agents"):
        await _call_as(
            service,
            Principal(kind=PrincipalKind.USER, name="alice"),
            "orch_set_agent",
            {"name": "helper", "title": "Helper", "runner": "claude-code"},
        )


async def test_a_member_with_the_right_makes_an_agent_like_one_of_its_own(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    await _agent(service, "mine", owner="alice", model="openrouter/deepseek/deepseek-v4.1-flash")
    made = await _call_as(
        service,
        Principal(kind=PrincipalKind.USER, name="alice"),
        "orch_set_agent",
        {"name": "trial", "title": "Trial", "like": "mine"},
    )
    assert isinstance(made, AgentShape)
    assert made.owner == "alice"
    assert made.made_by == "alice"
    assert made.model == "openrouter/deepseek/deepseek-v4.1-flash"


async def test_an_example_one_may_not_use_does_not_say_whether_it_exists(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _user(hub, "bob")
    await _allow_making(hub, "user:alice")
    await _agent(service, "bobs", owner="bob")
    who = Principal(kind=PrincipalKind.USER, name="alice")
    with pytest.raises(NotAllowed) as forbidden:
        await _call_as(service, who, "orch_set_agent", {"name": "x", "title": "X", "like": "bobs"})
    with pytest.raises(NotAllowed) as missing:
        await _call_as(
            service, who, "orch_set_agent", {"name": "x", "title": "X", "like": "nobody"}
        )
    assert str(forbidden.value) == str(missing.value)


async def test_an_agent_cannot_edit_itself_or_its_supervisor(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    boss = await _agent(
        service,
        "boss",
        owner="alice",
        role=AgentRole.MANAGER,
        access=["agent-supervisor", "agent-makes-agents"],
    )
    await _agent(
        service,
        "worker",
        owner="alice",
        manager=boss.name,
        access=["agent-supervisor", "agent-makes-agents"],
    )
    who = Principal(
        kind=PrincipalKind.AGENT,
        name="worker",
        role="manager",
        roles=("agent-supervisor", "agent-makes-agents"),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    with pytest.raises(NotAllowed):
        await _call_as(service, who, "orch_set_agent", {"name": "worker", "title": "Me"})
    with pytest.raises(NotAllowed):
        await _call_as(service, who, "orch_set_agent", {"name": "boss", "title": "Boss"})


async def test_an_agent_with_only_orch_agents_may_make_a_helper_with_no_rights(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    await service.roles().save_role(
        "maker-only",
        title="Maker only",
        description="",
        statements=[
            Statement(
                effect="allow",
                permissions=("orch.agents",),
                resources=("workspace",),
            )
        ],
    )
    maker = await _agent(
        service,
        "maker",
        owner="alice",
        role=AgentRole.MANAGER,
        access=["maker-only"],
    )
    who = Principal(
        kind=PrincipalKind.AGENT,
        name=maker.name,
        role="manager",
        roles=("maker-only",),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    made = await _call_as(
        service,
        who,
        "orch_set_agent",
        {"name": "helper", "title": "Helper", "like": "maker", "access": []},
    )
    assert isinstance(made, AgentShape)
    assert made.name == "helper"
    assert made.access == []
    assert made.manager == "maker"


async def test_a_member_maker_cannot_change_how_it_runs(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    await _agent(service, "mine", owner="alice")
    who = Principal(kind=PrincipalKind.USER, name="alice")
    for asked in (
        {"name": "h", "title": "H", "like": "mine", "host": "other"},
        {"name": "h", "title": "H", "like": "mine", "runner_options": {"model": "x"}},
        {"name": "h", "title": "H", "like": "mine", "fallbacks": ["openai/gpt"]},
        {"name": "h", "title": "H", "like": "mine", "max_open_tasks": 5},
    ):
        with pytest.raises(NotAllowed):
            await _call_as(service, who, "orch_set_agent", asked)


async def test_a_member_maker_cannot_choose_another_provider_or_project(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    await _agent(service, "mine", owner="alice", projects=["one"])
    who = Principal(kind=PrincipalKind.USER, name="alice")
    with pytest.raises(NotAllowed):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "h", "title": "H", "like": "mine", "model": "openai/gpt"},
        )
    with pytest.raises(NotAllowed):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "h", "title": "H", "like": "mine", "projects": ["two"]},
        )


async def test_a_member_without_the_right_is_refused_every_agents_operation(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _agent(service, "mine", owner="alice")
    who = Principal(kind=PrincipalKind.USER, name="alice")
    for operation, asked in (
        ("orch_set_agent", {"name": "h", "title": "H", "like": "mine"}),
        ("orch_pause_agent", {"name": "mine"}),
        ("orch_resume_agent", {"name": "mine"}),
        ("orch_delete_agent", {"name": "mine"}),
    ):
        with pytest.raises(NotAllowed, match=r"orch\.agents"):
            await _call_as(service, who, operation, asked)


async def test_an_owner_may_set_how_it_runs_without_a_like(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _hub = hub_service
    made = await _call_as(
        service,
        OWNER,
        "orch_set_agent",
        {
            "name": "any",
            "title": "Any",
            "runner": "fake",
            "host": "other",
            "model": "openai/gpt",
            "projects": ["two"],
            "max_open_tasks": 7,
        },
    )
    assert isinstance(made, AgentShape)
    assert made.host == "other"
    assert made.model == "openai/gpt"
    assert made.projects == ["two"]
    assert isinstance(made, AgentShape)
    assert made.max_open_tasks == 7
