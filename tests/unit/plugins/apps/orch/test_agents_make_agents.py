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
from udl.db.records import Record, RecordQuery
from udl.errors import NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.policy import Statement
from udl.people.principals import OWNER, Principal, PrincipalKind, current_principal
from udl.people.records import AccessRule, Membership, Role, User, UserStatus
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.agents import Agent as AgentShape
from udl.plugins.apps.orch.agents import AgentInfo, AgentRole, Agents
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
    max_nudges: int = 2,
    made_by: str | None = None,
) -> Agent:
    return await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(
            name=name,
            owner=owner,
            made_by=made_by,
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
            max_nudges=max_nudges,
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
    assert made.made_by == "agent:maker"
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
    assert made.made_by == "user:alice"
    assert made.model == "openrouter/deepseek/deepseek-v4.1-flash"


async def test_the_list_says_who_may_control_each_agent(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _user(hub, "bob")
    await _allow_making(hub, "user:alice")
    await _agent(service, "mine", owner="alice")
    await _agent(service, "bobs", owner="bob")
    await hub.upsert_record(
        AccessRule(
            workspace="acme",
            subject="agent:mine",
            statement=Statement(
                effect="allow",
                permissions=("orch.read",),
                resources=("workspace",),
            ),
            created_by="owner",
        )
    )
    listed = await _call_as(
        service, Principal(kind=PrincipalKind.USER, name="alice"), "orch_list_agents", {}
    )
    assert isinstance(listed, Agents)
    by_name = {one.agent.name: one for one in listed.items}
    assert by_name["mine"].can_control is True
    assert by_name["bobs"].can_control is False
    self_list = await _call_as(
        service,
        Principal(
            kind=PrincipalKind.AGENT,
            name="mine",
            roles=("agent-worker",),
            on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
        ),
        "orch_list_agents",
        {},
    )
    assert isinstance(self_list, Agents)
    self_by_name = {one.agent.name: one for one in self_list.items}
    assert self_by_name["mine"].can_control is False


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
    made = await _call_as(
        service,
        who,
        "orch_set_agent",
        {"name": "h", "title": "H", "like": "mine", "projects": ["two"]},
    )
    assert isinstance(made, AgentShape)
    assert made.projects == ["two"]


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


async def test_free_maker_is_decided_by_orch_admin_and_unlimited_credential(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "admin", Role.ADMIN)
    await _agent(service, "mine", owner="admin", host="local", model="openrouter/a/b")
    made = await _call_as(
        service,
        Principal(kind=PrincipalKind.USER, name="admin"),
        "orch_set_agent",
        {
            "name": "mine",
            "title": "Mine",
            "host": "other",
            "model": "openai/gpt",
            "max_open_tasks": 9,
        },
    )
    assert isinstance(made, AgentShape)
    assert made.host == "other"
    assert made.model == "openai/gpt"
    # A hub admin's token without the admin scope is bound.
    with pytest.raises(NotAllowed):
        await _call_as(
            service,
            Principal(
                kind=PrincipalKind.USER,
                name="admin",
                hub_admin=True,
                scopes=frozenset({"write"}),
            ),
            "orch_set_agent",
            {"name": "mine", "title": "Mine", "host": "third"},
        )
    # A hub admin's session is free.
    made = await _call_as(
        service,
        Principal(kind=PrincipalKind.USER, name="admin", hub_admin=True),
        "orch_set_agent",
        {"name": "mine", "title": "Mine", "host": "third"},
    )
    assert isinstance(made, AgentShape)
    assert made.host == "third"


async def test_automation_basic_has_no_orch_agents_and_an_automation_with_it_is_bound(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    await _agent(service, "mine", owner="alice")
    alice = Principal(kind=PrincipalKind.USER, name="alice")
    plain = Principal(
        kind=PrincipalKind.SYSTEM,
        name="automation",
        roles=("automation-basic",),
        on_behalf_of=alice,
    )
    with pytest.raises(NotAllowed, match=r"orch\.agents"):
        await _call_as(
            service, plain, "orch_set_agent", {"name": "h", "title": "H", "like": "mine"}
        )
    allowed = Principal(
        kind=PrincipalKind.SYSTEM,
        name="automation",
        roles=("automation-basic", "agent-makes-agents"),
        on_behalf_of=alice,
    )
    from uuid import uuid4

    from udl.automations.events import CurrentRun, current_run

    token = current_run.set(CurrentRun(id=uuid4(), depth=0, action="digest"))
    try:
        made = await _call_as(
            service, allowed, "orch_set_agent", {"name": "h", "title": "H", "like": "mine"}
        )
        assert isinstance(made, AgentShape)
        assert made.made_by == "automation:digest"
        with pytest.raises(NotAllowed):
            await _call_as(
                service,
                allowed,
                "orch_set_agent",
                {"name": "h", "title": "H", "host": "other"},
            )
    finally:
        current_run.reset(token)


async def test_denies_count_and_two_statements_can_cover_one_role(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _agent(service, "mine", owner="alice")
    for permissions in (
        ("orch.agents", "orch.work", "github.pull"),
        ("orch.review",),
    ):
        await hub.upsert_record(
            AccessRule(
                workspace="acme",
                subject="user:alice",
                statement=Statement(
                    effect="allow",
                    permissions=permissions,
                    resources=("workspace",),
                ),
                created_by="owner",
            )
        )
    await service.roles().save_role(
        "review-role",
        title="Review",
        description="",
        statements=[
            Statement(effect="allow", permissions=("orch.review",), resources=("workspace",))
        ],
    )
    who = Principal(kind=PrincipalKind.USER, name="alice")
    # Two maker statements together cover a role whose statement names both.
    await service.roles().save_role(
        "two-perms",
        title="Two",
        description="",
        statements=[
            Statement(
                effect="allow",
                permissions=("orch.review", "orch.agents"),
                resources=("workspace",),
            )
        ],
    )
    made = await _call_as(
        service,
        who,
        "orch_set_agent",
        {
            "name": "h",
            "title": "H",
            "like": "mine",
            "access": ["two-perms"],
        },
    )
    assert isinstance(made, AgentShape)
    await service.roles().save_role(
        "glob-role",
        title="Glob",
        description="",
        statements=[
            Statement(effect="allow", permissions=("orch.rev*",), resources=("workspace",))
        ],
    )
    with pytest.raises(NotAllowed, match="more than"):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "hglob", "title": "H", "like": "mine", "access": ["glob-role"]},
        )
    # A deny on one project blocks handing on the workspace permission.
    await hub.upsert_record(
        AccessRule(
            workspace="acme",
            subject="user:alice",
            statement=Statement(
                effect="deny",
                permissions=("orch.review",),
                resources=("project:secret",),
            ),
            created_by="owner",
            reason="test",
        )
    )
    with pytest.raises(NotAllowed, match="more than"):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {
                "name": "h2",
                "title": "H2",
                "like": "mine",
                "access": ["review-role"],
            },
        )


async def test_editing_without_like_is_bounded_by_the_agent_own_record(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    await _agent(
        service,
        "mine",
        owner="alice",
        model="openrouter/a/b",
        max_open_tasks=3,
        max_nudges=2,
    )
    who = Principal(kind=PrincipalKind.USER, name="alice")
    with pytest.raises(NotAllowed):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "mine", "model": "openai/gpt"},
        )
    with pytest.raises(NotAllowed):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "mine", "max_open_tasks": 4},
        )
    with pytest.raises(NotAllowed):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "mine", "max_nudges": 3},
        )
    made = await _call_as(
        service,
        who,
        "orch_set_agent",
        {"name": "mine", "model": "openrouter/a/c", "max_open_tasks": 2, "max_nudges": 1},
    )
    assert isinstance(made, AgentShape)
    assert made.model == "openrouter/a/c"
    assert made.max_open_tasks == 2
    assert made.max_nudges == 1


async def test_a_bound_agent_maker_cannot_use_a_subordinate_with_higher_limits_as_like(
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
        max_open_tasks=2,
        max_nudges=1,
    )
    await _agent(
        service,
        "helper",
        owner="alice",
        manager="maker",
        made_by="agent:maker",
        max_open_tasks=5,
        max_nudges=4,
    )
    who = Principal(
        kind=PrincipalKind.AGENT,
        name="maker",
        role="manager",
        roles=tuple(maker.access_roles()),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    with pytest.raises(NotAllowed, match=r"max_open_tasks.*2"):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "made", "title": "Made", "like": "helper"},
        )
    with pytest.raises(NotAllowed, match=r"max_nudges.*1"):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "made", "title": "Made", "like": "helper", "max_open_tasks": 2},
        )
    made = await _call_as(
        service,
        who,
        "orch_set_agent",
        {"name": "made", "title": "Made", "like": "helper", "max_open_tasks": 2, "max_nudges": 1},
    )
    assert isinstance(made, AgentShape)
    assert made.max_open_tasks == 2
    assert made.max_nudges == 1


async def test_limits_are_the_smallest_of_the_maker_and_every_maker_above_it(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    await _agent(
        service,
        "top",
        owner="alice",
        role=AgentRole.MANAGER,
        access=["agent-supervisor", "agent-makes-agents"],
        max_open_tasks=2,
        max_nudges=1,
    )
    await _agent(
        service,
        "middle",
        owner="alice",
        role=AgentRole.MANAGER,
        access=["agent-supervisor", "agent-makes-agents"],
        manager="top",
        made_by="agent:top",
        max_open_tasks=4,
        max_nudges=3,
    )
    low = await _agent(
        service,
        "low",
        owner="alice",
        role=AgentRole.MANAGER,
        access=["agent-supervisor", "agent-makes-agents"],
        manager="middle",
        made_by="agent:middle",
        max_open_tasks=7,
        max_nudges=5,
    )
    who = Principal(
        kind=PrincipalKind.AGENT,
        name="low",
        role="manager",
        roles=tuple(low.access_roles()),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    with pytest.raises(NotAllowed, match=r"max_open_tasks.*2"):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "h", "title": "H", "like": "low", "max_open_tasks": 3, "max_nudges": 1},
        )
    with pytest.raises(NotAllowed, match=r"max_nudges.*1"):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "h", "title": "H", "like": "low", "max_open_tasks": 2, "max_nudges": 2},
        )
    made = await _call_as(
        service,
        who,
        "orch_set_agent",
        {"name": "h", "title": "H", "like": "low", "max_open_tasks": 2, "max_nudges": 1},
    )
    assert isinstance(made, AgentShape)
    assert made.max_open_tasks == 2
    assert made.max_nudges == 1


async def test_a_maker_cannot_raise_its_own_agents_limits_above_its_own(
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
        max_open_tasks=2,
        max_nudges=1,
    )
    who = Principal(
        kind=PrincipalKind.AGENT,
        name="maker",
        role="manager",
        roles=tuple(maker.access_roles()),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    made = await _call_as(
        service, who, "orch_set_agent", {"name": "helper", "title": "Helper", "like": "maker"}
    )
    assert isinstance(made, AgentShape)
    with pytest.raises(NotAllowed, match=r"max_open_tasks.*2"):
        await _call_as(service, who, "orch_set_agent", {"name": "helper", "max_open_tasks": 3})
    with pytest.raises(NotAllowed, match=r"max_nudges.*1"):
        await _call_as(service, who, "orch_set_agent", {"name": "helper", "max_nudges": 2})
    kept = await _call_as(
        service,
        who,
        "orch_set_agent",
        {"name": "helper", "max_open_tasks": 1, "max_nudges": 1},
    )
    assert isinstance(kept, AgentShape)
    assert kept.max_open_tasks == 1
    assert kept.max_nudges == 1


async def test_a_maker_may_edit_the_brief_of_an_agent_with_a_higher_limit(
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
        max_open_tasks=2,
        max_nudges=1,
    )
    await _agent(
        service,
        "helper",
        owner="alice",
        manager="maker",
        made_by="agent:maker",
        max_open_tasks=5,
        max_nudges=4,
    )
    who = Principal(
        kind=PrincipalKind.AGENT,
        name="maker",
        role="manager",
        roles=tuple(maker.access_roles()),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    edited = await _call_as(
        service, who, "orch_set_agent", {"name": "helper", "brief": "New brief"}
    )
    assert isinstance(edited, AgentShape)
    assert edited.brief == "New brief"
    assert edited.max_open_tasks == 5
    assert edited.max_nudges == 4
    with pytest.raises(NotAllowed, match=r"max_open_tasks.*2"):
        await _call_as(service, who, "orch_set_agent", {"name": "helper", "max_open_tasks": 6})
    lowered = await _call_as(
        service, who, "orch_set_agent", {"name": "helper", "max_open_tasks": 1}
    )
    assert isinstance(lowered, AgentShape)
    assert lowered.max_open_tasks == 1
    assert lowered.max_nudges == 4


async def test_a_bound_maker_keeps_enabled_and_paused_as_asked(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    await _agent(service, "mine", owner="alice")
    who = Principal(kind=PrincipalKind.USER, name="alice")
    made = await _call_as(
        service,
        who,
        "orch_set_agent",
        {"name": "off", "title": "Off", "like": "mine", "enabled": False, "paused": True},
    )
    assert isinstance(made, AgentShape)
    assert made.enabled is False
    assert made.paused is True
    default = await _call_as(
        service, who, "orch_set_agent", {"name": "on", "title": "On", "like": "mine"}
    )
    assert isinstance(default, AgentShape)
    assert default.enabled is True
    assert default.paused is False
    edited = await _call_as(service, who, "orch_set_agent", {"name": "on", "paused": True})
    assert isinstance(edited, AgentShape)
    assert edited.enabled is True
    assert edited.paused is True


async def test_the_agent_list_reads_agents_once_and_control_walks_up(
    hub_service: tuple[UDLService, DBManager], monkeypatch: pytest.MonkeyPatch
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
    )
    await hub.upsert_record(
        AccessRule(
            workspace="acme",
            subject="agent:maker",
            statement=Statement(
                effect="allow",
                permissions=("orch.read", "orch.agents", "orch.work"),
                resources=("workspace",),
            ),
            created_by="owner",
        )
    )
    await _agent(
        service,
        "child",
        owner="alice",
        role=AgentRole.MANAGER,
        manager="maker",
        made_by="agent:maker",
    )
    await _agent(service, "grandchild", owner="alice", manager="child")
    who = Principal(
        kind=PrincipalKind.AGENT,
        name="maker",
        role="manager",
        roles=tuple(maker.access_roles()),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )

    async def agent_reads(operation: str, request: Mapping[str, object]) -> tuple[int, int]:
        calls = 0
        records = 0
        original = service.db.list_records

        async def counting(kind: type[Record], query: RecordQuery) -> list[Record]:
            nonlocal calls, records
            found = await original(kind, query)
            if kind is Agent:
                calls += 1
                records += len(found)
            return list(found)

        with monkeypatch.context() as patch:
            patch.setattr(service.db, "list_records", counting)
            await _call_as(service, who, operation, request)
        return calls, records

    first_list = await agent_reads("orch_list_agents", {})
    first_pause = await agent_reads("orch_pause_agent", {"name": "grandchild"})
    await _call_as(service, who, "orch_resume_agent", {"name": "grandchild"})
    for number in range(27):
        await _agent(service, f"extra{number}", owner="alice", manager="maker")
    more_list = await agent_reads("orch_list_agents", {})
    more_pause = await agent_reads("orch_pause_agent", {"name": "grandchild"})
    assert first_list[0] == more_list[0] == 1
    assert first_pause[1] == more_pause[1]


async def test_person_projects_are_those_they_may_write_in(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice", Role.GUEST)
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
    await hub.upsert_record(
        AccessRule(
            workspace="acme",
            subject="user:alice",
            statement=Statement(
                effect="allow",
                permissions=("orch.write",),
                resources=("project:one",),
            ),
            created_by="owner",
        )
    )
    await hub.upsert_record(
        AccessRule(
            workspace="acme",
            subject="user:alice",
            statement=Statement(
                effect="deny",
                permissions=("orch.write",),
                resources=("project:two",),
            ),
            created_by="owner",
            reason="test",
        )
    )
    await _agent(service, "mine", owner="alice")
    who = Principal(kind=PrincipalKind.USER, name="alice")
    with pytest.raises(NotAllowed):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "h", "title": "H", "like": "mine", "projects": ["two"]},
        )
    with pytest.raises(NotAllowed):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "hall", "title": "H", "like": "mine"},
        )
    made = await _call_as(
        service,
        who,
        "orch_set_agent",
        {"name": "h", "title": "H", "like": "mine", "projects": ["one"]},
    )
    assert isinstance(made, AgentShape)
    assert made.projects == ["one"]


async def test_like_takes_brief_and_projects_from_the_example_but_not_title(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    await _agent(
        service,
        "model",
        owner="alice",
        model="openrouter/a/b",
        max_open_tasks=5,
        max_nudges=4,
    )

    example = await AgentRecords(AppRecords(service.db)).agent("model")
    assert example is not None
    await AgentRecords(AppRecords(service.db)).save_agent(
        example.model_copy(
            update={"title": "Example title", "brief": "Example brief", "projects": ["one"]}
        )
    )
    who = Principal(kind=PrincipalKind.USER, name="alice")
    made = await _call_as(
        service,
        who,
        "orch_set_agent",
        {"name": "trial", "title": "Trial", "like": "model"},
    )
    assert isinstance(made, AgentShape)
    assert made.title == "Trial"
    assert made.brief == "Example brief"
    assert made.projects == ["one"]
    assert made.max_open_tasks == 5
    assert made.max_nudges == 4
    # Editing an existing agent with like keeps its title, brief and projects.
    made2 = await _call_as(
        service,
        who,
        "orch_set_agent",
        {"name": "trial", "like": "model", "brief": "Its own brief"},
    )
    assert isinstance(made2, AgentShape)
    assert made2.title == "Trial"
    assert made2.brief == "Its own brief"


async def test_a_worker_with_the_right_places_and_controls_what_it_made(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    boss = await _agent(service, "boss", owner="alice", role=AgentRole.MANAGER)
    worker = await _agent(
        service,
        "worker",
        owner="alice",
        manager=boss.name,
        access=["agent-worker", "agent-makes-agents"],
    )
    who = Principal(
        kind=PrincipalKind.AGENT,
        name="worker",
        role="implementer",
        roles=tuple(worker.access_roles()),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    made = await _call_as(
        service,
        who,
        "orch_set_agent",
        {"name": "helper", "title": "Helper", "like": "worker", "access": []},
    )
    assert isinstance(made, AgentShape)
    assert made.manager == boss.name
    assert made.made_by == "agent:worker"
    paused = await _call_as(service, who, "orch_pause_agent", {"name": "helper"})
    assert isinstance(paused, AgentShape)
    assert paused.paused is True
    resumed = await _call_as(service, who, "orch_resume_agent", {"name": "helper"})
    assert isinstance(resumed, AgentShape)
    assert resumed.paused is False
    deleted = await _call_as(service, who, "orch_delete_agent", {"name": "helper"})
    assert getattr(deleted, "deleted", False) is True


async def test_no_agent_pauses_resumes_or_deletes_itself(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    await _agent(
        service,
        "self",
        owner="alice",
        role=AgentRole.MANAGER,
        access=["agent-supervisor", "agent-makes-agents"],
    )
    who = Principal(
        kind=PrincipalKind.AGENT,
        name="self",
        role="manager",
        roles=("agent-supervisor", "agent-makes-agents"),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    for operation in ("orch_pause_agent", "orch_resume_agent", "orch_delete_agent"):
        with pytest.raises(NotAllowed, match="itself"):
            await _call_as(service, who, operation, {"name": "self"})


async def test_made_by_names_kind_and_helpers_count_for_the_first_maker(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    alice = Principal(kind=PrincipalKind.USER, name="alice")
    orch = await service.apps.get("orch")
    orch.settings = OrchSettings(agents_per_maker=2)
    # Persons are not counted.
    await _agent(service, "base", owner="alice")
    first = await _call_as(
        service, alice, "orch_set_agent", {"name": "p1", "title": "P1", "like": "base"}
    )
    assert isinstance(first, AgentShape)
    assert first.made_by == "user:alice"
    await _call_as(service, alice, "orch_set_agent", {"name": "p2", "title": "P2", "like": "base"})
    # An agent maker and its helper count together for the first maker.
    maker = await _agent(
        service,
        "maker",
        owner="alice",
        access=["agent-worker", "agent-makes-agents"],
    )
    who = Principal(
        kind=PrincipalKind.AGENT,
        name="maker",
        role="implementer",
        roles=tuple(maker.access_roles()),
        on_behalf_of=alice,
    )
    h1 = await _call_as(
        service,
        who,
        "orch_set_agent",
        {
            "name": "h1",
            "title": "H1",
            "like": "maker",
            "access": ["agent-worker", "agent-makes-agents"],
        },
    )
    assert isinstance(h1, AgentShape)
    assert h1.made_by == "agent:maker"
    h1_who = Principal(
        kind=PrincipalKind.AGENT,
        name="h1",
        role="implementer",
        roles=tuple(h1.access or ()),
        on_behalf_of=alice,
    )
    h2 = await _call_as(
        service,
        h1_who,
        "orch_set_agent",
        {"name": "h2", "title": "H2", "like": "h1", "access": []},
    )
    assert isinstance(h2, AgentShape)
    with pytest.raises(NotAllowed, match="2"):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "h3", "title": "H3", "like": "maker", "access": []},
        )
    # A chat's made_by names the chat.
    from uuid import uuid4

    await _agent(service, "mine", owner="alice")
    chat_id = uuid4()
    chat = Principal(
        kind=PrincipalKind.CHAT,
        name="alice",
        chat=chat_id,
        on_behalf_of=alice,
    )
    made = await _call_as(
        service,
        chat,
        "orch_set_agent",
        {"name": "fromchat", "title": "From chat", "like": "mine"},
    )
    assert isinstance(made, AgentShape)
    assert made.made_by == f"chat:{chat_id}"
    with pytest.raises(NotAllowed):
        await _call_as(
            service,
            chat,
            "orch_set_agent",
            {"name": "fromchat", "title": "From chat", "host": "other"},
        )


async def test_set_agent_request_fields_each_have_a_decision(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.plugins.apps.orch.agents import SetAgentRequest

    decisions = {
        "name": "target",
        "like": "allowed",
        "owner": "refused",
        "title": "allowed",
        "runner": "refused",
        "runner_options": "refused",
        "model": "refused",
        "fallbacks": "refused",
        "fallback_after": "refused",
        "fallback_retry": "refused",
        "host": "refused",
        "role": "allowed",
        "access": "allowed",
        "manager": "allowed",
        "manages": "allowed",
        "projects": "allowed",
        "brief": "allowed",
        "max_nudges": "allowed",
        "max_open_tasks": "allowed",
        "enabled": "allowed",
        "paused": "allowed",
        "sign_ins": "refused",
    }
    assert set(decisions) == set(SetAgentRequest.model_fields)


async def test_count_covers_every_maker_above_and_passes_on_deletion(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    orch = await service.apps.get("orch")
    orch.settings = OrchSettings(agents_per_maker=5)
    await _agent(
        service,
        "root",
        owner="alice",
        access=["agent-worker", "agent-makes-agents"],
        made_by="user:alice",
    )
    root_who = Principal(
        kind=PrincipalKind.AGENT,
        name="root",
        role="implementer",
        roles=("agent-worker", "agent-makes-agents"),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    for index in range(4):
        made = await _call_as(
            service,
            root_who,
            "orch_set_agent",
            {
                "name": f"h{index}",
                "title": f"H{index}",
                "like": "root",
                "access": ["agent-worker", "agent-makes-agents"],
            },
        )
        assert isinstance(made, AgentShape)
    h0 = await AgentRecords(AppRecords(service.db)).agent("h0")
    assert h0 is not None
    h0_who = Principal(
        kind=PrincipalKind.AGENT,
        name="h0",
        role="implementer",
        roles=tuple(h0.access_roles()),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    fifth = await _call_as(
        service,
        h0_who,
        "orch_set_agent",
        {"name": "h5", "title": "H5", "like": "h0", "access": []},
    )
    assert isinstance(fifth, AgentShape)
    assert fifth.made_by == "agent:h0"
    with pytest.raises(NotAllowed, match="agent:root"):
        await _call_as(
            service,
            root_who,
            "orch_set_agent",
            {"name": "h6", "title": "H6", "like": "root", "access": []},
        )
    with pytest.raises(NotAllowed, match="agent:root"):
        await _call_as(
            service,
            h0_who,
            "orch_set_agent",
            {"name": "h7", "title": "H7", "like": "h0", "access": []},
        )
    # Deleting the middle maker passes what it made to its maker, keeping the root's count.
    agents = AgentRecords(AppRecords(service.db))
    await agents.delete_agent("h0")
    h5 = await agents.agent("h5")
    assert h5 is not None
    assert h5.made_by == "agent:root"
    # The root now has four descendants, so it can make one more, and then not another.
    made = await _call_as(
        service,
        root_who,
        "orch_set_agent",
        {"name": "h8", "title": "H8", "like": "root", "access": []},
    )
    assert isinstance(made, AgentShape)
    with pytest.raises(NotAllowed, match="agent:root"):
        await _call_as(
            service,
            root_who,
            "orch_set_agent",
            {"name": "h9", "title": "H9", "like": "root", "access": []},
        )
    # Deleting the root passes its helpers to the person, so the count is empty again.
    await agents.delete_agent("root")
    for name in ("h1", "h2", "h3", "h5", "h8"):
        one = await agents.agent(name)
        assert one is not None
        assert one.made_by == "user:alice"


async def test_automation_saved_with_server_key_still_controls_agents_for_old_operations(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _hub = hub_service
    await _agent(service, "someone", owner=None)
    from uuid import uuid4

    from udl.automations.events import CurrentRun, current_run

    who = Principal(
        kind=PrincipalKind.OWNER,
        name="owner",
        roles=("automation-basic", "agent-makes-agents"),
    )
    token = current_run.set(CurrentRun(id=uuid4(), depth=0, action="digest"))
    try:
        answered = await _call_as(service, who, "orch_clear_outage", {"name": "someone"})
        assert isinstance(answered, AgentInfo)
    finally:
        current_run.reset(token)


async def test_an_automation_saved_with_the_server_key_is_bound_and_keyed_by_name(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _hub = hub_service
    await _agent(service, "base", owner=None)
    from uuid import uuid4

    from udl.automations.events import CurrentRun, current_run

    who = Principal(
        kind=PrincipalKind.OWNER,
        name="owner",
        roles=("automation-basic", "agent-makes-agents"),
    )
    token = current_run.set(CurrentRun(id=uuid4(), depth=0, action="digest"))
    try:
        made = await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "auto-made", "title": "Auto", "like": "base", "access": []},
        )
        assert isinstance(made, AgentShape)
        assert made.made_by == "automation:digest"
        with pytest.raises(NotAllowed):
            await _call_as(
                service,
                who,
                "orch_set_agent",
                {"name": "auto-made", "title": "Auto", "host": "other"},
            )
        basic = Principal(
            kind=PrincipalKind.OWNER,
            name="owner",
            roles=("automation-basic",),
        )
        with pytest.raises(NotAllowed, match=r"orch\.agents"):
            await _call_as(
                service,
                basic,
                "orch_set_agent",
                {"name": "auto-basic", "title": "Auto", "like": "base"},
            )
    finally:
        current_run.reset(token)


async def test_new_like_copies_brief_and_projects_and_projects_are_narrowed(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    maker = await _agent(
        service,
        "maker",
        owner="alice",
        access=["agent-worker", "agent-makes-agents"],
        projects=["one", "two"],
    )
    await _agent(
        service,
        "example",
        owner="alice",
        projects=["two", "three"],
        made_by="agent:maker",
    )
    example = await AgentRecords(AppRecords(service.db)).agent("example")
    assert example is not None
    await AgentRecords(AppRecords(service.db)).save_agent(
        example.model_copy(update={"brief": "Example brief"})
    )
    who = Principal(
        kind=PrincipalKind.AGENT,
        name="maker",
        role="implementer",
        roles=tuple(maker.access_roles()),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    made = await _call_as(
        service,
        who,
        "orch_set_agent",
        {"name": "h", "title": "H", "like": "example", "access": []},
    )
    assert isinstance(made, AgentShape)
    assert made.brief == "Example brief"
    assert made.projects == ["two"]
    # (Named projects are refused when one is not allowed; they are not quietly dropped.)
    with pytest.raises(NotAllowed, match="project"):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {
                "name": "h2",
                "title": "H2",
                "like": "example",
                "projects": ["two", "three"],
                "access": [],
            },
        )
    made2 = await _call_as(
        service,
        who,
        "orch_set_agent",
        {
            "name": "h2",
            "title": "H2",
            "like": "example",
            "projects": ["one"],
            "access": [],
        },
    )
    assert isinstance(made2, AgentShape)
    assert made2.projects == ["one"]
    # (Asking for every project is refused too while the maker works on only some.)
    with pytest.raises(NotAllowed, match="every project"):
        await _call_as(
            service,
            who,
            "orch_set_agent",
            {"name": "h3", "title": "H3", "like": "example", "projects": [], "access": []},
        )


async def test_control_over_what_one_made_ends_when_owner_changes(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _user(hub, "bob")
    await _allow_making(hub, "user:alice")
    maker = await _agent(
        service,
        "maker",
        owner="alice",
        access=["agent-worker", "agent-makes-agents"],
    )
    who = Principal(
        kind=PrincipalKind.AGENT,
        name="maker",
        role="implementer",
        roles=tuple(maker.access_roles()),
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
    )
    helper = await _call_as(
        service,
        who,
        "orch_set_agent",
        {"name": "helper", "title": "Helper", "like": "maker", "access": []},
    )
    assert isinstance(helper, AgentShape)
    assert helper.made_by == "agent:maker"
    paused = await _call_as(service, who, "orch_pause_agent", {"name": "helper"})
    assert isinstance(paused, AgentShape)
    assert paused.paused is True
    await _call_as(
        service,
        Principal(kind=PrincipalKind.OWNER, name="owner"),
        "orch_set_agent",
        {"name": "helper", "owner": "bob"},
    )
    with pytest.raises(NotAllowed):
        await _call_as(service, who, "orch_resume_agent", {"name": "helper"})
    with pytest.raises(NotAllowed):
        await _call_as(service, who, "orch_delete_agent", {"name": "helper"})


TABLE_CASES: list[tuple[str, bool, bool, bool, bool]] = [
    ("owner", True, True, True, True),
    ("hub_admin", True, True, True, True),
    ("workspace_admin", True, True, False, True),
    ("member_with_right", True, True, False, True),
    ("member_no_right", False, False, False, False),
    ("guest", False, False, False, False),
    ("supervisor", True, True, False, True),
    ("supervisor_no_right", False, False, False, False),
    ("worker_with_right", True, False, False, True),
    ("worker_no_right", False, False, False, False),
    ("chat_with_right", True, True, False, True),
    ("chat_no_right", False, False, False, False),
    ("automation_with_right", True, True, True, True),
    ("automation_no_right", False, False, False, False),
    ("token_admin", True, True, True, True),
    ("token_no_admin", True, True, True, True),
]


@pytest.mark.parametrize(
    ("case", "allowed_own", "allowed_below", "allowed_other", "allowed_new"), TABLE_CASES
)
async def test_callers_by_operations_table(
    hub_service: tuple[UDLService, DBManager],
    case: str,
    allowed_own: bool,
    allowed_below: bool,
    allowed_other: bool,
    allowed_new: bool,
) -> None:
    from uuid import uuid4

    from udl.automations.events import CurrentRun, current_run

    service, hub = hub_service
    orch = await service.apps.get("orch")
    orch.settings = OrchSettings(agents_per_maker=0)
    await _user(hub, "alice")
    await _allow_making(hub, "user:alice")
    await _user(hub, "bob")
    await _user(hub, "guest", Role.GUEST)
    await _user(hub, "member")
    await _user(hub, "wsadmin", Role.ADMIN)
    await _user(hub, "hubadmin")
    await _user(hub, "tokenuser")
    await _user(hub, "carol")
    await _user(hub, "owner")
    alice = Principal(kind=PrincipalKind.USER, name="alice")
    owner = Principal(kind=PrincipalKind.OWNER, name="owner")
    chat_id = uuid4()
    current_run_token = None
    if case == "owner":
        who = owner
        handle = "owner"
    elif case == "hub_admin":
        who = Principal(kind=PrincipalKind.USER, name="hubadmin", hub_admin=True)
        handle = "hubadmin"
    elif case == "workspace_admin":
        who = Principal(kind=PrincipalKind.USER, name="wsadmin")
        handle = "wsadmin"
    elif case == "member_with_right":
        who = alice
        handle = "alice"
    elif case == "member_no_right":
        who = Principal(kind=PrincipalKind.USER, name="member")
        handle = "member"
    elif case == "guest":
        who = Principal(kind=PrincipalKind.USER, name="guest")
        handle = "guest"
    elif case == "supervisor":
        await _agent(
            service,
            "supervisor",
            owner="alice",
            role=AgentRole.MANAGER,
            access=["agent-supervisor"],
        )
        who = Principal(
            kind=PrincipalKind.AGENT,
            name="supervisor",
            role="manager",
            roles=("agent-supervisor",),
            on_behalf_of=alice,
        )
        handle = "alice"
    elif case == "supervisor_no_right":
        await _agent(
            service,
            "supervisor-no",
            owner="alice",
            role=AgentRole.MANAGER,
            access=["agent-worker"],
        )
        who = Principal(
            kind=PrincipalKind.AGENT,
            name="supervisor-no",
            role="manager",
            roles=("agent-worker",),
            on_behalf_of=alice,
        )
        handle = "alice"
    elif case == "worker_with_right":
        await _agent(
            service,
            "worker",
            owner="alice",
            access=["agent-worker", "agent-makes-agents"],
        )
        who = Principal(
            kind=PrincipalKind.AGENT,
            name="worker",
            role="implementer",
            roles=("agent-worker", "agent-makes-agents"),
            on_behalf_of=alice,
        )
        handle = "alice"
    elif case == "worker_no_right":
        await _agent(service, "worker-no", owner="alice", access=["agent-worker"])
        who = Principal(
            kind=PrincipalKind.AGENT,
            name="worker-no",
            role="implementer",
            roles=("agent-worker",),
            on_behalf_of=alice,
        )
        handle = "alice"
    elif case == "chat_with_right":
        who = Principal(
            kind=PrincipalKind.CHAT,
            name="alice",
            chat=chat_id,
            on_behalf_of=alice,
        )
        handle = "alice"
    elif case == "chat_no_right":
        who = Principal(
            kind=PrincipalKind.CHAT,
            name="carol",
            chat=chat_id,
            on_behalf_of=Principal(kind=PrincipalKind.USER, name="carol"),
        )
        handle = "carol"
    elif case == "automation_with_right":
        who = Principal(
            kind=PrincipalKind.OWNER,
            name="owner",
            roles=("automation-basic", "agent-makes-agents"),
        )
        handle = "alice"
        current_run_token = current_run.set(CurrentRun(id=uuid4(), depth=0, action="auto"))
    elif case == "automation_no_right":
        who = Principal(
            kind=PrincipalKind.OWNER,
            name="owner",
            roles=("automation-basic",),
        )
        handle = "alice"
        current_run_token = current_run.set(CurrentRun(id=uuid4(), depth=0, action="auto"))
    elif case == "token_admin":
        who = Principal(
            kind=PrincipalKind.USER,
            name="tokenuser",
            hub_admin=True,
            scopes=frozenset({"admin"}),
        )
        handle = "tokenuser"
    elif case == "token_no_admin":
        who = Principal(
            kind=PrincipalKind.USER,
            name="tokenuser",
            hub_admin=True,
            scopes=frozenset({"write"}),
        )
        handle = "tokenuser"
    else:
        raise AssertionError(case)
    try:
        boss_name = f"{case}-boss"
        if (
            not who.is_agent
            and not who.is_chat
            and not (who.kind is PrincipalKind.OWNER and who.roles is not None)
        ):
            await _agent(service, boss_name, owner=handle, role=AgentRole.MANAGER)

        async def make_target(name: str, kind: str) -> str:
            if kind == "own":
                if who.is_agent:
                    await _agent(
                        service,
                        name,
                        owner=handle,
                        access=[],
                        made_by=f"agent:{who.name}",
                    )
                elif who.is_chat:
                    await _agent(service, name, owner=handle, access=[], made_by=f"chat:{chat_id}")
                elif who.kind is PrincipalKind.OWNER and who.roles is not None:
                    await _agent(service, name, owner=None, access=[], made_by="automation:auto")
                else:
                    await _agent(service, name, owner=handle, access=[])
            elif kind == "below":
                if who.is_agent and who.role == "manager":
                    await _agent(
                        service,
                        name,
                        owner=handle,
                        access=[],
                        manager=who.name,
                    )
                elif who.is_chat:
                    await _agent(service, name, owner=handle, access=[], made_by=f"chat:{chat_id}")
                elif who.kind is PrincipalKind.OWNER and who.roles is not None:
                    await _agent(service, name, owner=None, access=[], made_by="automation:auto")
                elif not who.is_agent:
                    await _agent(service, name, owner=handle, access=[], manager=boss_name)
                else:
                    await _agent(service, name, owner=handle, access=[], made_by="agent:other")
            else:
                if who.kind is PrincipalKind.OWNER and who.roles is not None:
                    await _agent(service, name, owner=None, access=[], made_by="automation:other")
                else:
                    await _agent(service, name, owner="bob", access=[])
            return name

        # The agent a new one is like.
        if who.is_agent:
            like_name = who.name
        elif who.is_chat:
            like_name = f"{case}-base"
            await _agent(service, like_name, owner=handle, access=[], made_by=f"chat:{chat_id}")
        elif who.kind is PrincipalKind.OWNER and who.roles is not None:
            like_name = f"{case}-base"
            await _agent(service, like_name, owner=None, access=[])
        else:
            like_name = f"{case}-base"
            await _agent(service, like_name, owner=handle, access=[])

        async def call(op: str, request: Mapping[str, object]) -> bool:
            try:
                await _call_as(service, who, op, request)
                return True
            except NotAllowed:
                return False

        for kind, expected in (
            ("own", allowed_own),
            ("below", allowed_below),
            ("other", allowed_other),
        ):
            target = await make_target(f"{case}-set-{kind}", kind)
            got = await call("orch_set_agent", {"name": target, "title": "Changed"})
            assert got is expected, ("set", kind, case, got)
            for op in ("orch_pause_agent", "orch_resume_agent", "orch_delete_agent"):
                target = await make_target(f"{case}-{op}-{kind}", kind)
                got = await call(op, {"name": target})
                assert got is expected, (op, kind, case, got)
        new_name = f"{case}-new"
        got = await call(
            "orch_set_agent",
            {
                "name": new_name,
                "title": "New",
                "like": like_name,
                "access": [],
            },
        )
        assert got is allowed_new, ("set new", case, got)
    finally:
        if current_run_token is not None:
            current_run.reset(current_run_token)


async def test_get_agent_says_whether_the_caller_may_control_it(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _user(hub, "alice")
    await _user(hub, "bob")
    await _agent(service, "mine", owner="alice")
    owner = Principal(kind=PrincipalKind.USER, name="alice", workspace="acme")
    other = Principal(kind=PrincipalKind.USER, name="bob", workspace="acme")
    mine = await _call_as(service, owner, "orch_get_agent", {"name": "mine"})
    theirs = await _call_as(service, other, "orch_get_agent", {"name": "mine"})
    assert isinstance(mine, AgentInfo)
    assert mine.can_control is True
    assert isinstance(theirs, AgentInfo)
    assert theirs.can_control is False
