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
    max_nudges: int = 2,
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
            {"name": "mine", "title": "Mine", "host": "other"},
        )
    # A hub admin's session is free.
    made = await _call_as(
        service,
        Principal(kind=PrincipalKind.USER, name="admin", hub_admin=True),
        "orch_set_agent",
        {"name": "mine", "title": "Mine", "host": "other"},
    )
    assert isinstance(made, AgentShape)
    assert made.host == "other"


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


async def test_like_takes_only_how_it_runs_not_title_brief_or_projects(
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
    assert made.brief == ""
    assert made.projects == []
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
    orch.settings = OrchSettings(agents_per_maker=1)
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
    with pytest.raises(NotAllowed, match="1"):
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
    }
    assert set(decisions) == set(SetAgentRequest.model_fields)
