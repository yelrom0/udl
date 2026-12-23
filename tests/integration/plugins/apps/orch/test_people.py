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
from pydantic import SecretStr

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.config import APISettings
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import NotAllowed, Unauthorized
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import Membership, Role, User, UserStatus
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import name_rewrite
from udl.plugins.apps.orch.agents import Agent as AgentShape
from udl.plugins.apps.orch.agents import SessionState
from udl.plugins.apps.orch.models import Inbox, QuestionState
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    AgentSession,
    Feature,
    FeatureRecords,
    HumanAction,
    Project,
    ProjectRecords,
    Question,
    QuestionRecords,
    SessionRecords,
    Task,
    TaskRecords,
)
from udl.plugins.apps.orch.tokens import IssueTokenResponse, tokens_for
from udl.plugins.runners.base import SessionRef

TOKEN = "udl_agent_test_owner_token"  # noqa: S105 - (a fake's own)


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
            settings(
                tmp_path,
                hub=hub_settings(),
                api=APISettings(api_key=SecretStr("s3cret")),
            ),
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


async def _agent_with_token(service: UDLService, hub: DBManager, name: str, owner: str) -> None:
    records = AppRecords(service.db)
    await AgentRecords(records).save_agent(
        Agent(name=name, title=name.title(), runner="fake", owner=owner)
    )
    await tokens_for(service).issue(name, TOKEN)


async def test_an_agents_token_acts_for_its_owner(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.MEMBER)
    await _agent_with_token(service, hub, "doer", "alice")

    found = await tokens_for(service).principal_for(TOKEN)

    assert found is not None
    assert found.kind is PrincipalKind.AGENT
    assert found.name == "doer"
    assert found.on_behalf_of is not None
    assert found.on_behalf_of.kind is PrincipalKind.USER
    assert found.on_behalf_of.name == "alice"
    assert found.on_behalf_of.role == "member"
    assert found.on_behalf_of.workspace == "acme"
    assert found.on_behalf_of.hub_admin is False


async def test_an_agents_token_is_refused_when_its_owner_is_disabled(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    alice = await add_user(hub, "alice", role=Role.MEMBER)
    await _agent_with_token(service, hub, "doer", "alice")
    await hub.upsert_record(alice.model_copy(update={"status": UserStatus.DISABLED}))

    with pytest.raises(Unauthorized, match="disabled"):
        await tokens_for(service).principal_for(TOKEN)


async def test_an_agents_token_is_refused_when_its_owner_is_removed(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.MEMBER)
    await _agent_with_token(service, hub, "doer", "alice")
    memberships = await hub.list_records(Membership, RecordQuery())
    for membership in memberships:
        await hub.delete_record(Membership, membership.id)

    with pytest.raises(Unauthorized, match="not a member"):
        await tokens_for(service).principal_for(TOKEN)


async def test_an_agents_token_follows_a_change_of_owner(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.MEMBER)
    await add_user(hub, "bob", role=Role.GUEST)
    await _agent_with_token(service, hub, "doer", "alice")
    agents = AgentRecords(AppRecords(service.db))
    found = await agents.agent("doer")
    assert found is not None
    await agents.save_agent(found.model_copy(update={"owner": "bob"}))

    who = await tokens_for(service).principal_for(TOKEN)

    assert who is not None
    assert who.on_behalf_of is not None
    assert who.on_behalf_of.name == "bob"
    assert who.on_behalf_of.role == "guest"


async def test_an_agent_with_no_owner_acts_for_the_server_owner(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.ADMIN)
    await _agent_with_token(service, hub, "doer", "")

    who = await tokens_for(service).principal_for(TOKEN)

    assert who is not None
    assert who.on_behalf_of is not None
    assert who.on_behalf_of.is_owner


async def test_a_new_agent_belongs_to_whoever_makes_it(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.ADMIN)

    alice = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        made = await service.call(
            "orch_set_agent", {"name": "doer", "title": "Doer", "runner": "fake"}
        )
    finally:
        current_principal.reset(alice)
    assert isinstance(made, AgentShape)
    assert made.owner == "alice"


async def test_a_new_agent_made_by_the_server_owner_has_no_owner(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.ADMIN)

    made = await service.call("orch_set_agent", {"name": "doer", "title": "Doer", "runner": "fake"})
    assert isinstance(made, AgentShape)
    assert made.owner == ""


async def test_an_agents_owner_must_be_an_active_member(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    alice = await add_user(hub, "alice", role=Role.ADMIN)
    await add_user(hub, "bob", role=Role.MEMBER)
    await hub.upsert_record(alice.model_copy(update={"status": UserStatus.DISABLED}))

    with pytest.raises(NotAllowed, match="no user 'ghost'"):
        await service.call(
            "orch_set_agent",
            {"name": "doer", "title": "Doer", "runner": "fake", "owner": "ghost"},
        )
    with pytest.raises(NotAllowed, match="active member"):
        await service.call(
            "orch_set_agent",
            {"name": "doer", "title": "Doer", "runner": "fake", "owner": "alice"},
        )

    await hub.upsert_record(alice.model_copy(update={"status": UserStatus.ACTIVE}))
    carol = User(
        handle="carol",
        display_name="Carol",
        email="carol@example.com",
        status=UserStatus.ACTIVE,
    )
    await hub.upsert_record(carol)
    with pytest.raises(NotAllowed, match="active member"):
        await service.call(
            "orch_set_agent",
            {"name": "doer", "title": "Doer", "runner": "fake", "owner": "carol"},
        )


async def test_only_the_owner_or_a_hub_admin_may_change_an_agents_owner(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.ADMIN)
    await add_user(hub, "bob", role=Role.ADMIN)
    await add_user(hub, "carol", role=Role.MEMBER)
    await add_user(hub, "root", role=Role.ADMIN, hub_admin=True)
    await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(name="doer", title="Doer", runner="fake", owner="alice")
    )

    bob = current_principal.set(Principal(kind=PrincipalKind.USER, name="bob"))
    try:
        with pytest.raises(NotAllowed, match="owner of 'doer'"):
            await service.call("orch_set_agent", {"name": "doer", "owner": "bob"})
    finally:
        current_principal.reset(bob)

    root = current_principal.set(Principal(kind=PrincipalKind.USER, name="root", hub_admin=True))
    try:
        changed = await service.call("orch_set_agent", {"name": "doer", "owner": "carol"})
    finally:
        current_principal.reset(root)
    assert isinstance(changed, AgentShape)
    assert changed.owner == "carol"

    alice = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        with pytest.raises(NotAllowed, match="owner of 'doer'"):
            await service.call("orch_pause_agent", {"name": "doer"})
    finally:
        current_principal.reset(alice)


async def test_only_the_owner_or_a_hub_admin_may_control_an_agent(
    hub_service: tuple[UDLService, DBManager],
    tmp_path: Path,
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.ADMIN)
    await add_user(hub, "bob", role=Role.ADMIN)
    await add_user(hub, "root", role=Role.ADMIN, hub_admin=True)
    records = AppRecords(service.db)
    await AgentRecords(records).save_agent(
        Agent(name="doer", title="Doer", runner="fake", owner="alice")
    )
    session = await SessionRecords(records).save_session(
        AgentSession(
            agent="doer",
            ref=SessionRef(runner="fake", id="s1", cwd=str(tmp_path), host="local"),
            state=SessionState.RUNNING,
        )
    )

    bob = current_principal.set(Principal(kind=PrincipalKind.USER, name="bob"))
    try:
        for operation, request in (
            ("orch_pause_agent", {"name": "doer"}),
            ("orch_resume_agent", {"name": "doer"}),
            ("orch_delete_agent", {"name": "doer"}),
            ("orch_stop_session", {"session": str(session.id)}),
            ("orch_issue_token", {"agent": "doer"}),
        ):
            with pytest.raises(NotAllowed, match="owner of 'doer'"):
                await service.call(operation, request)
    finally:
        current_principal.reset(bob)

    root = current_principal.set(Principal(kind=PrincipalKind.USER, name="root", hub_admin=True))
    try:
        paused = await service.call("orch_pause_agent", {"name": "doer"})
        assert isinstance(paused, AgentShape)
        assert paused.paused is True
        token = await service.call("orch_issue_token", {"agent": "doer"})
        assert isinstance(token, IssueTokenResponse)
        assert token.agent == "doer"
    finally:
        current_principal.reset(root)


async def test_an_agent_without_an_owner_belongs_to_the_server_owner(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "bob", role=Role.ADMIN)
    await add_user(hub, "root", role=Role.ADMIN, hub_admin=True)
    await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(name="doer", title="Doer", runner="fake")
    )

    bob = current_principal.set(Principal(kind=PrincipalKind.USER, name="bob"))
    try:
        with pytest.raises(NotAllowed, match="owner of 'doer'"):
            await service.call("orch_pause_agent", {"name": "doer"})
    finally:
        current_principal.reset(bob)

    root = current_principal.set(Principal(kind=PrincipalKind.USER, name="root", hub_admin=True))
    try:
        paused = await service.call("orch_pause_agent", {"name": "doer"})
    finally:
        current_principal.reset(root)
    assert isinstance(paused, AgentShape)
    assert paused.paused is True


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


async def test_only_an_active_hub_admin_gets_old_agents(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    start = datetime(2026, 1, 1, tzinfo=UTC)
    disabled = await add_user(hub, "alice", role=Role.ADMIN, hub_admin=True, created_at=start)
    await hub.upsert_record(disabled.model_copy(update={"status": UserStatus.DISABLED}))
    await add_user(hub, "bob", role=Role.OWNER, created_at=start + timedelta(days=1))
    await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(name="doer", title="Doer", runner="fake")
    )

    await name_rewrite.rewrite(AppRecords(service.db), hub=hub, workspace="acme")

    found = await AgentRecords(AppRecords(service.db)).agent("doer")
    assert found is not None
    assert found.owner == ""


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
