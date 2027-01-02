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
from udl.db.records import Record, RecordQuery
from udl.errors import DoesNotExist, NotAllowed, UDLError, Unauthorized
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import Membership, Role, User, UserStatus
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import name_rewrite
from udl.plugins.apps.orch.agents import Agent as AgentShape
from udl.plugins.apps.orch.agents import AgentRole, SessionState
from udl.plugins.apps.orch.models import READY, Inbox, OwnerKind, QuestionState, Waiting
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    AgentSession,
    AgentTokenRecords,
    Chat,
    ChatTokenRecords,
    Feature,
    FeatureRecords,
    HumanAction,
    Link,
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
    assert made.owner is None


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
        with pytest.raises(NotAllowed, match="server's owner"):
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
    assert found.owner is None


async def test_a_backfilled_hub_admin_who_is_not_a_member_owns_the_agent(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    alice = await add_user(hub, "alice", role=Role.ADMIN, hub_admin=True)
    for membership in await hub.list_records(
        Membership, RecordQuery(where={"user": "alice", "workspace": "acme"})
    ):
        await hub.delete_record(Membership, membership.id)
    records = AppRecords(service.db)
    await AgentRecords(records).save_agent(Agent(name="old", title="Old", runner="fake"))

    await name_rewrite.rewrite(records, hub=hub, workspace="acme")

    found = await AgentRecords(records).agent("old")
    assert found is not None
    assert found.owner == alice.handle
    again = await service.call("orch_set_agent", {"name": "old", "owner": alice.handle})
    assert isinstance(again, AgentShape)
    assert again.owner == alice.handle
    await tokens_for(service).issue("old", TOKEN)
    who = await tokens_for(service).principal_for(TOKEN)
    assert who is not None
    assert who.on_behalf_of is not None
    assert who.on_behalf_of.name == alice.handle
    assert who.on_behalf_of.hub_admin is True


async def test_the_inbox_says_which_who_it_used(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.MEMBER)

    alice = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        mine = await service.call("orch_inbox", {})
        assert isinstance(mine, Inbox)
        assert mine.who == "me"
        everything = await service.call("orch_inbox", {"who": "all"})
        assert isinstance(everything, Inbox)
        assert everything.who == "all"
    finally:
        current_principal.reset(alice)

    owner = await service.call("orch_inbox", {})
    assert isinstance(owner, Inbox)
    assert owner.who == "all"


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
        mine = await service.call("orch_inbox", {"who": "me"})
        assert isinstance(mine, Inbox)
        assert [one.key for one in mine.actions] == ["A-1"]
        assert [one.key for one in mine.questions] == ["Q-1"]
    finally:
        current_principal.reset(alice)

    bob = current_principal.set(Principal(kind=PrincipalKind.USER, name="bob"))
    try:
        mine = await service.call("orch_inbox", {"who": "me"})
        assert isinstance(mine, Inbox)
        assert [one.key for one in mine.actions] == ["A-2"]
        assert mine.questions == []
        # (A question to anyone is for those who may answer it, and Alice's to-do is Alice's:
        # "all" is what Bob may see, 45.55.)
        everything = await service.call("orch_inbox", {"who": "all"})
        assert isinstance(everything, Inbox)
        assert everything.questions == []
        assert [one.key for one in everything.actions] == ["A-2"]
    finally:
        current_principal.reset(bob)


async def test_changing_an_agents_owner_deletes_its_tokens(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.ADMIN)
    await add_user(hub, "bob", role=Role.MEMBER)
    await add_user(hub, "root", role=Role.ADMIN, hub_admin=True)
    await _agent_with_token(service, hub, "doer", "alice")

    root = current_principal.set(Principal(kind=PrincipalKind.USER, name="root", hub_admin=True))
    try:
        changed = await service.call("orch_set_agent", {"name": "doer", "owner": "bob"})
    finally:
        current_principal.reset(root)
    assert isinstance(changed, AgentShape)
    assert changed.owner == "bob"
    assert await tokens_for(service).principal_for(TOKEN) is None


async def test_an_owner_cannot_give_an_agent_away_or_to_the_server_owner(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.ADMIN)
    await add_user(hub, "bob", role=Role.ADMIN)
    await add_user(hub, "root", role=Role.ADMIN, hub_admin=True)
    await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(name="doer", title="Doer", runner="fake", owner="alice")
    )

    alice = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        with pytest.raises(NotAllowed, match="hub admin"):
            await service.call("orch_set_agent", {"name": "doer", "owner": "bob"})
    finally:
        current_principal.reset(alice)

    root = current_principal.set(Principal(kind=PrincipalKind.USER, name="root", hub_admin=True))
    try:
        with pytest.raises(NotAllowed, match="server's owner"):
            await service.call("orch_set_agent", {"name": "doer", "owner": ""})
    finally:
        current_principal.reset(root)


async def test_an_agent_or_chat_makes_an_agent_for_the_person_behind_it(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.plugins.apps.orch.agents import SetAgentRequest

    service, hub = hub_service
    await add_user(hub, "alice", role=Role.ADMIN)
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    alice_person = Principal(kind=PrincipalKind.USER, name="alice")
    seed_token = current_principal.set(alice_person)
    try:
        await app.set_agent(
            SetAgentRequest(
                name="maker",
                title="Maker",
                runner="fake",
                access=["agent-makes-agents"],
            )
        )
    finally:
        current_principal.reset(seed_token)
    for caller in (
        Principal(
            kind=PrincipalKind.AGENT,
            name="maker",
            roles=("agent-makes-agents",),
            on_behalf_of=alice_person,
        ),
        Principal(kind=PrincipalKind.CHAT, name="chat", on_behalf_of=alice_person),
    ):
        token = current_principal.set(caller)
        try:
            made = await app.set_agent(
                SetAgentRequest(
                    name=f"doer-{caller.kind}",
                    title="Doer",
                    like="maker",
                    access=["agent-makes-agents"],
                )
            )
            with pytest.raises(NotAllowed):
                await app.set_agent(
                    SetAgentRequest(name=f"own-{caller.kind}", title="Own", runner="fake")
                )
        finally:
            current_principal.reset(token)
        assert made.owner == "alice"


async def test_a_hub_admin_cannot_make_an_agent_for_the_server_owner(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "root", role=Role.ADMIN, hub_admin=True)
    root = current_principal.set(Principal(kind=PrincipalKind.USER, name="root", hub_admin=True))
    try:
        with pytest.raises(NotAllowed, match="server's owner"):
            await service.call(
                "orch_set_agent",
                {"name": "doer", "title": "Doer", "runner": "fake", "owner": ""},
            )
    finally:
        current_principal.reset(root)


async def test_a_person_cannot_make_an_agent_for_somebody_else(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.ADMIN)
    await add_user(hub, "bob", role=Role.MEMBER)
    alice = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        with pytest.raises(NotAllowed, match="hub admin"):
            await service.call(
                "orch_set_agent",
                {"name": "doer", "title": "Doer", "runner": "fake", "owner": "bob"},
            )
    finally:
        current_principal.reset(alice)


async def test_the_default_inbox_is_me_for_a_person_and_all_for_an_agent(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.MEMBER)
    await add_user(hub, "bob", role=Role.MEMBER)
    records = AppRecords(service.db)
    await records.save(
        HumanAction(project="udl", key="A-1", title="Alice's", assignee="user:alice")
    )
    await records.save(HumanAction(project="udl", key="A-2", title="Bob's", assignee="user:bob"))
    await AgentRecords(records).save_agent(
        Agent(name="watcher", title="Watcher", runner="fake", role=AgentRole.REVIEWER)
    )
    await records.save(
        HumanAction(project="udl", key="A-3", title="The watcher's", assignee="watcher")
    )
    await records.save(
        HumanAction(
            project="udl",
            key="A-4",
            title="Bob's, from the watcher",
            assignee="user:bob",
            made_by="watcher",
        )
    )

    alice = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        mine = await service.call("orch_inbox", {})
        assert isinstance(mine, Inbox)
        assert [one.key for one in mine.actions] == ["A-1"]
    finally:
        current_principal.reset(alice)

    agent = current_principal.set(
        Principal(kind=PrincipalKind.AGENT, name="watcher", role="reviewer")
    )
    try:
        everything = await service.call("orch_inbox", {})
        assert isinstance(everything, Inbox)
        # (An agent's "all" is what is for it and what it asked of others, 45.55.)
        assert [one.key for one in everything.actions] == ["A-3", "A-4"]
    finally:
        current_principal.reset(agent)


async def test_me_shows_unassigned_actions_only_to_those_who_may_write(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.people.records import ProjectRole
    from udl.plugins.apps.orch.records import ProjectMember as ProjectMemberRecord

    service, hub = hub_service
    await add_user(hub, "gina", role=Role.GUEST)
    await add_user(hub, "carl", role=Role.GUEST)
    await add_user(hub, "mia", role=Role.MEMBER)
    records = AppRecords(service.db)
    await records.save(ProjectMemberRecord(project="udl", user="gina", role=ProjectRole.VIEWER))
    await records.save(
        ProjectMemberRecord(project="udl", user="carl", role=ProjectRole.CONTRIBUTOR)
    )
    await records.save(ProjectMemberRecord(project="udl", user="mia", role=ProjectRole.MAINTAINER))
    await records.save(HumanAction(project="udl", key="A-1", title="Nobody's"))
    await records.save(HumanAction(project="udl", key="A-2", title="Gina's", assignee="user:gina"))
    await records.save(HumanAction(project="udl", key="A-3", title="Carl's", assignee="user:carl"))
    await records.save(HumanAction(project="udl", key="A-4", title="Mia's", assignee="user:mia"))

    gina = current_principal.set(Principal(kind=PrincipalKind.USER, name="gina"))
    try:
        found = await service.call("orch_inbox", {"who": "me"})
        assert isinstance(found, Inbox)
        assert [one.key for one in found.actions] == ["A-2"]
    finally:
        current_principal.reset(gina)

    carl = current_principal.set(Principal(kind=PrincipalKind.USER, name="carl"))
    try:
        found = await service.call("orch_inbox", {"who": "me"})
        assert isinstance(found, Inbox)
        assert [one.key for one in found.actions] == ["A-1", "A-3"]
    finally:
        current_principal.reset(carl)

    mia = current_principal.set(Principal(kind=PrincipalKind.USER, name="mia"))
    try:
        found = await service.call("orch_inbox", {"who": "me"})
        assert isinstance(found, Inbox)
        assert [one.key for one in found.actions] == ["A-1", "A-4"]
    finally:
        current_principal.reset(mia)


async def test_an_old_name_that_matches_nobody_counts_as_nobody(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "carl", role=Role.MEMBER)
    records = AppRecords(service.db)
    await records.save(HumanAction(project="udl", key="A-1", title="Old", assignee="human:bob"))
    await records.save(HumanAction(project="udl", key="A-2", title="Mine", assignee="user:carl"))

    carl = current_principal.set(Principal(kind=PrincipalKind.USER, name="carl"))
    try:
        found = await service.call("orch_inbox", {"who": "me"})
        assert isinstance(found, Inbox)
        assert [one.key for one in found.actions] == ["A-1", "A-2"]
    finally:
        current_principal.reset(carl)


async def test_somebody_without_any_permission_sees_an_empty_inbox(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "nobody", role=Role.GUEST)
    records = AppRecords(service.db)
    await records.save(HumanAction(project="udl", key="A-1", title="Nobody's"))
    await QuestionRecords(records).save_question(
        Question(project="udl", key="Q-1", title="Which?", to="humans", state=QuestionState.OPEN)
    )

    from udl.plugins.apps.orch.models import InboxRequest

    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    nobody = current_principal.set(Principal(kind=PrincipalKind.USER, name="nobody"))
    try:
        # A project they may not read is not there, as far as they can tell (57.3).
        with pytest.raises(DoesNotExist):
            await app.inbox(InboxRequest(project="udl", who="all"), service=service)
        # Without a project named, the inbox is empty and names no project they may not read.
        found = await app.inbox(InboxRequest(who="all"), service=service)
        assert isinstance(found, Inbox)
        assert found.project is None
        assert found.actions == []
        assert found.questions == []
        assert found.merge.ready == []
        assert found.agents == []
        assert "udl" not in found.model_dump_json()
        # With no project at all the answer is the same, word for word (bar the read's time).
        await ProjectRecords(records).delete_project("udl")
        empty = await app.inbox(InboxRequest(who="all"), service=service)
        assert isinstance(empty, Inbox)
        assert empty.project is None
        assert empty.model_dump(exclude={"updated_at"}) == found.model_dump(exclude={"updated_at"})
    finally:
        current_principal.reset(nobody)


async def test_an_unreadable_chat_name_is_refused_on_a_hub(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _hub = hub_service
    records = AppRecords(service.db)
    chat = await records.save(Chat(owner="not-a-person", runner="fake"))
    await ChatTokenRecords(records).issue(chat, "chat-token")

    with pytest.raises(Unauthorized, match="cannot be read"):
        await tokens_for(service).principal_for("chat-token")


async def test_a_chat_with_the_old_spelling_is_refused_on_a_hub(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.MEMBER)
    records = AppRecords(service.db)
    chat = await records.save(Chat(owner="human:alice", runner="fake"))
    await ChatTokenRecords(records).issue(chat, "chat-token")

    with pytest.raises(Unauthorized, match="cannot be read"):
        await tokens_for(service).principal_for("chat-token")


async def test_a_failed_token_deletion_leaves_the_owner_unchanged(
    hub_service: tuple[UDLService, DBManager], monkeypatch: pytest.MonkeyPatch
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.ADMIN)
    await add_user(hub, "bob", role=Role.MEMBER)
    await add_user(hub, "root", role=Role.ADMIN, hub_admin=True)
    await _agent_with_token(service, hub, "doer", "alice")

    async def broken(self: AgentTokenRecords, agent: str) -> bool:
        raise UDLError("could not delete tokens")

    monkeypatch.setattr(AgentTokenRecords, "delete_for", broken)
    root = current_principal.set(Principal(kind=PrincipalKind.USER, name="root", hub_admin=True))
    try:
        with pytest.raises(UDLError, match="could not delete tokens"):
            await service.call("orch_set_agent", {"name": "doer", "owner": "bob"})
    finally:
        current_principal.reset(root)
    found = await AgentRecords(AppRecords(service.db)).agent("doer")
    assert found is not None
    assert found.owner == "alice"
    assert await tokens_for(service).principal_for(TOKEN) is not None


async def test_the_inbox_reads_once_who_of_its_assignees_is_still_here(
    hub_service: tuple[UDLService, DBManager], monkeypatch: pytest.MonkeyPatch
) -> None:
    service, hub = hub_service
    await add_user(hub, "carl", role=Role.MEMBER)
    records = AppRecords(service.db)
    for key, ghost in (("A-1", "user:ghost"), ("A-2", "user:ghost"), ("A-3", "user:spirit")):
        await records.save(HumanAction(project="udl", key=key, title=key, assignee=ghost))
    asked: list[frozenset[object]] = []
    listing = hub.list_records

    async def counted[R: Record](kind: type[R], query: RecordQuery) -> list[R]:
        if kind is User and "handle" in query.among:
            asked.append(frozenset(query.among["handle"]))
        return await listing(kind, query)

    monkeypatch.setattr(hub, "list_records", counted)
    carl = current_principal.set(Principal(kind=PrincipalKind.USER, name="carl"))
    try:
        found = await service.call("orch_inbox", {"who": "me"})
    finally:
        current_principal.reset(carl)
    assert isinstance(found, Inbox)
    assert [one.key for one in found.actions] == ["A-1", "A-2", "A-3"]
    assert all(one.for_me and one.returned for one in found.actions)
    assert asked == [frozenset({"ghost", "spirit"})]


async def test_a_hub_without_an_api_key_issues_an_agent_token_through_the_operation(
    tmp_path: Path,
) -> None:
    registry = orch_registry()
    config = hub_settings()
    async with (
        hub_manager(config, registry) as hub,
        UDLService(
            settings(tmp_path, hub=config, api=APISettings()),
            registry=registry,
            workspace="acme",
            hub_db=hub,
        ) as service,
    ):
        await add_user(hub, "alice", role=Role.ADMIN)
        await AgentRecords(AppRecords(service.db)).save_agent(
            Agent(name="doer", title="Doer", runner="fake", owner="alice")
        )
        alice = current_principal.set(
            Principal(kind=PrincipalKind.USER, name="alice", role="admin", workspace="acme")
        )
        try:
            issued = await service.call("orch_issue_token", {"agent": "doer"})
        finally:
            current_principal.reset(alice)
        assert isinstance(issued, IssueTokenResponse)
        assert issued.agent == "doer"
        assert issued.token.startswith("udl_agent_")
        found = await tokens_for(service).principal_for(issued.token)
        assert found is not None
        assert found.kind is PrincipalKind.AGENT
        assert found.name == "doer"
        assert found.on_behalf_of is not None
        assert found.on_behalf_of.name == "alice"


async def test_waiting_matches_the_inbox_for_an_admin_a_denied_feature_and_a_feature_guest(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.people.policy import Statement
    from udl.people.records import CustomRole, RoleBinding

    service, hub = hub_service
    users = {
        "ada": await add_user(hub, "ada", role=Role.ADMIN),
        "den": await add_user(hub, "den", role=Role.GUEST),
        "fay": await add_user(hub, "fay", role=Role.GUEST),
    }
    await hub.upsert_record(
        CustomRole(
            workspace="acme",
            name="deny-f2",
            statements=[
                Statement(
                    effect="allow",
                    permissions=("orch.read", "decide.answer", "orch.write"),
                    resources=("project:udl",),
                ),
                Statement(
                    effect="deny", permissions=("orch.read",), resources=("feature:udl/F-2",)
                ),
            ],
        )
    )
    await hub.upsert_record(RoleBinding(workspace="acme", subject="user:den", role="deny-f2"))
    await hub.upsert_record(
        CustomRole(
            workspace="acme",
            name="only-f1",
            statements=[
                Statement(
                    effect="allow", permissions=("orch.read",), resources=("feature:udl/F-1",)
                ),
                Statement(
                    effect="allow",
                    permissions=("decide.answer", "orch.write"),
                    resources=("project:udl",),
                ),
            ],
        )
    )
    await hub.upsert_record(RoleBinding(workspace="acme", subject="user:fay", role="only-f1"))
    records = AppRecords(service.db)
    await records.save(Feature(project="udl", key="F-2", title="Other feature"))
    await TaskRecords(records).save_task(
        Task(project="udl", feature="F-2", key="F-2.1", title="In F-2")
    )
    for project, key, title in (
        ("udl", "F-1.1", "In F-1"),
        ("udl", "F-2.1", "In F-2"),
    ):
        await QuestionRecords(records).save_question(
            Question(project=project, key=f"Q-{key}", title=f"Ask {title}", task=key)
        )
        await records.save(
            HumanAction(project=project, key=f"A-{key}", title=f"Do {title}", task=key)
        )
    for user, row in users.items():
        who = Principal(
            kind=PrincipalKind.USER,
            name=user,
            user_id=row.id,
            role="admin" if user == "ada" else "guest",
            workspace="acme",
        )
        await _waiting_matches_inbox_for(service, who, ["udl"])
    # (A guest of F-1 does not get the to-do in F-2 in the bell either.)
    fay = users["fay"]
    token = current_principal.set(
        Principal(
            kind=PrincipalKind.USER,
            name="fay",
            user_id=fay.id,
            role="guest",
            workspace="acme",
        )
    )
    try:
        waiting = await service.call("orch_waiting", {})
        assert isinstance(waiting, Waiting)
        assert {one.title for one in waiting.lines} >= {"Ask In F-1", "Do In F-1"}
        assert not any("F-2" in one.title for one in waiting.lines)
    finally:
        current_principal.reset(token)


async def test_waiting_matches_the_inbox_for_an_agent_held_under_its_owners_ceiling(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.people.policy import Statement
    from udl.people.records import CustomRole, RoleBinding

    service, hub = hub_service
    await add_user(hub, "alice", role=Role.GUEST)
    await hub.upsert_record(
        CustomRole(
            workspace="acme",
            name="agent-owner-f1",
            statements=[
                Statement(
                    effect="allow",
                    permissions=("orch.read", "decide.answer", "orch.write"),
                    resources=("project:udl",),
                ),
                Statement(
                    effect="deny", permissions=("orch.read",), resources=("feature:udl/F-2",)
                ),
            ],
        )
    )
    await hub.upsert_record(
        RoleBinding(workspace="acme", subject="user:alice", role="agent-owner-f1")
    )
    await _agent_with_token(service, hub, "doer", "alice")
    records = AppRecords(service.db)
    agents = AgentRecords(records)
    doer = await agents.agent("doer")
    assert doer is not None
    await agents.save_agent(doer.model_copy(update={"role": AgentRole.REVIEWER}))
    await records.save(Feature(project="udl", key="F-2", title="Other feature"))
    await TaskRecords(records).save_task(
        Task(project="udl", feature="F-2", key="F-2.1", title="In F-2")
    )
    for key, title in (("F-1.1", "In F-1"), ("F-2.1", "In F-2")):
        await QuestionRecords(records).save_question(
            Question(project="udl", key=f"Q-{key}", title=f"Ask {title}", task=key)
        )
        await records.save(
            HumanAction(project="udl", key=f"A-{key}", title=f"Do {title}", task=key)
        )
    who = await tokens_for(service).principal_for(TOKEN)
    assert who is not None
    assert who.on_behalf_of is not None
    assert who.on_behalf_of.name == "alice"
    await _waiting_matches_inbox_for(service, who, ["udl"])


async def test_waiting_reads_only_open_records_and_the_tasks_they_name(
    hub_service: tuple[UDLService, DBManager], monkeypatch: pytest.MonkeyPatch
) -> None:

    from udl.plugins.apps.orch.models import DONE, ActionState

    service, _hub = hub_service
    records = AppRecords(service.db)
    await records.save_all(
        [
            Task(project="udl", feature="F-1", key=f"done-{i}", title="Done", state=DONE)
            for i in range(5000)
        ]
    )
    await records.save_all(
        [
            Question(
                project="udl",
                key=f"Q-done-{i}",
                title="Done",
                to="humans",
                state=QuestionState.CLOSED,
            )
            for i in range(5000)
        ]
    )
    await records.save_all(
        [
            HumanAction(
                project="udl",
                key=f"A-done-{i}",
                title="Done",
                state=ActionState.DONE,
            )
            for i in range(5000)
        ]
    )
    for i in range(5):
        key = f"ready-{i}"
        await records.save(Task(project="udl", feature="F-1", key=key, title=key, state=READY))
        await records.save(Question(project="udl", key=f"Q-{key}", title=key, task=key))
        await records.save(HumanAction(project="udl", key=f"A-{key}", title=key, task=key))
    seen = 0
    original = AppRecords.list

    async def spy[R: Record](
        self: AppRecords, kind: type[R], query: RecordQuery | None = None
    ) -> list[R]:
        nonlocal seen
        found = await original(self, kind, query)
        seen += len(found)
        return found

    monkeypatch.setattr(AppRecords, "list", spy)
    token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
    try:
        found = await service.call("orch_waiting", {})
    finally:
        current_principal.reset(token)
    assert isinstance(found, Waiting)
    assert len([one for one in found.lines if one.kind == "question"]) == 5
    assert len([one for one in found.lines if one.kind == "action"]) == 5
    assert seen < 100, f"waiting read {seen} records"


async def test_a_guest_sees_their_projects_guards_and_no_other(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    """A guest with a viewer seat sees alpha's guards, is refused beta's, and may change none."""
    from udl.people.records import ProjectRole
    from udl.plugins.apps.orch.models import Guards
    from udl.plugins.apps.orch.records import ProjectMember as ProjectMemberRecord

    service, hub = hub_service
    await add_user(hub, "gina", role=Role.GUEST)
    for name in ("alpha", "beta"):
        await service.call("orch_set_project", {"name": name, "title": name.title()})
        await service.call(
            "orch_set_repo",
            {
                "project": name,
                "name": f"{name}-repo",
                "github": f"acme/{name}",
                "account": "github:work",
            },
        )
        await service.call(
            "orch_set_guard",
            {
                "project": name,
                "repo": f"{name}-repo",
                "name": "gate",
                "guard": {"command": ["make", name]},
            },
        )
    await service.call(
        "orch_set_feature", {"project": "alpha", "key": "a1", "title": "Alpha screens"}
    )
    await service.call(
        "orch_set_task",
        {"project": "alpha", "key": "a1.1", "feature": "a1", "title": "Alpha work"},
    )
    records = AppRecords(service.db)
    await records.save(ProjectMemberRecord(project="alpha", user="gina", role=ProjectRole.VIEWER))

    gina = current_principal.set(Principal(kind=PrincipalKind.USER, name="gina"))
    try:
        seen = await service.call("orch_list_guards", {"project": "alpha", "repo": "alpha-repo"})
        assert isinstance(seen, Guards)
        assert set(seen.guards) == {"gate"}
        assert seen.may_change is False

        with pytest.raises(DoesNotExist) as beta:
            await service.call("orch_list_guards", {"project": "beta"})
        with pytest.raises(DoesNotExist) as nope:
            await service.call("orch_list_guards", {"project": "nope"})
        assert str(beta.value) == str(nope.value)

        with pytest.raises(DoesNotExist) as beta_repo:
            await service.call("orch_list_guards", {"project": "beta", "repo": "beta-repo"})
        with pytest.raises(DoesNotExist) as nope_repo:
            await service.call("orch_list_guards", {"project": "nope", "repo": "beta-repo"})
        assert str(beta_repo.value) == str(nope_repo.value)

        for name, request in [
            (
                "orch_set_guard",
                {
                    "project": "alpha",
                    "repo": "alpha-repo",
                    "name": "format",
                    "guard": {"command": ["true"]},
                },
            ),
            ("orch_remove_guard", {"project": "alpha", "repo": "alpha-repo", "name": "gate"}),
            ("orch_run_checks", {"project": "alpha", "key": "a1.1", "check": "gate"}),
        ]:
            with pytest.raises(NotAllowed):
                await service.call(name, request)
    finally:
        current_principal.reset(gina)


async def test_waiting_shows_a_guest_only_their_own_projects(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    """45.17: a guest of one project sees that project's waiting lines and no other project's."""
    from udl.people.records import ProjectRole
    from udl.plugins.apps.orch.records import ProjectMember as ProjectMemberRecord

    service, hub = hub_service
    await add_user(hub, "gina", role=Role.GUEST)
    records = AppRecords(service.db)
    await records.save(Project(name="other", title="Other"))
    await records.save(ProjectMemberRecord(project="udl", user="gina", role=ProjectRole.VIEWER))
    await records.save(HumanAction(project="udl", key="A-1", title="In udl", assignee="user:gina"))
    await records.save(
        HumanAction(project="other", key="A-1", title="In other", assignee="user:gina")
    )
    await QuestionRecords(records).save_question(
        Question(project="udl", key="Q-1", title="Asked in udl", to="humans")
    )
    await QuestionRecords(records).save_question(
        Question(project="other", key="Q-1", title="Asked in other", to="humans")
    )

    gina = current_principal.set(Principal(kind=PrincipalKind.USER, name="gina"))
    try:
        found = await service.call("orch_waiting", {})
        assert isinstance(found, Waiting)
        projects = {one.project for one in found.lines}
        assert projects == {"udl"}
        assert any(one.title == "In udl" for one in found.lines)
    finally:
        current_principal.reset(gina)


async def _waiting_matches_inbox_for(
    service: UDLService, who: Principal, projects: list[str]
) -> None:
    """Waiting's lines are the inbox's own (`who=me`) over every project the person sees."""
    token = current_principal.set(who)
    try:
        waiting = await service.call("orch_waiting", {})
        assert isinstance(waiting, Waiting)
        for project in projects:
            inbox = await service.call("orch_inbox", {"project": project, "who": "me"})
            assert isinstance(inbox, Inbox)
            expected: set[tuple[str, str]] = (
                {("question", one.key) for one in inbox.questions}
                | {("action", one.key) for one in inbox.actions}
                | {("merge", one.task) for one in inbox.merge.ready}
            )
            got: set[tuple[str, str]] = {
                (one.kind, one.key) for one in waiting.lines if one.project == project
            }
            assert got == expected
        assert all(one.project in projects for one in waiting.lines)
    finally:
        current_principal.reset(token)


async def test_waiting_matches_the_inbox_for_the_owner_a_member_and_a_guest(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.people.records import ProjectRole
    from udl.plugins.apps.orch.records import ProjectMember as ProjectMemberRecord

    service, hub = hub_service
    await add_user(hub, "mia", role=Role.MEMBER)
    await add_user(hub, "gina", role=Role.GUEST)
    records = AppRecords(service.db)
    await records.save(Project(name="other", title="Other"))
    await records.save(ProjectMemberRecord(project="udl", user="gina", role=ProjectRole.MAINTAINER))
    await records.save(HumanAction(project="udl", key="A-1", title="Unassigned in udl"))
    await records.save(HumanAction(project="other", key="A-1", title="Unassigned in other"))
    await QuestionRecords(records).save_question(
        Question(project="udl", key="Q-1", title="Asked in udl", to="humans")
    )
    await QuestionRecords(records).save_question(
        Question(project="other", key="Q-1", title="Asked in other", to="humans")
    )
    await _waiting_matches_inbox_for(
        service, Principal(kind=PrincipalKind.OWNER, name="owner"), ["udl", "other"]
    )
    await _waiting_matches_inbox_for(
        service, Principal(kind=PrincipalKind.USER, name="mia"), ["udl", "other"]
    )
    await _waiting_matches_inbox_for(
        service, Principal(kind=PrincipalKind.USER, name="gina"), ["udl"]
    )


async def test_waiting_leaves_out_a_merge_for_a_member_without_decide_merge(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    """45.17: a member who may read a project but not merge it sees its questions and actions,
    and no pull ready to merge; a maintainer sees the pull too."""
    from udl.people.records import ProjectRole
    from udl.plugins.apps.orch.records import ProjectMember as ProjectMemberRecord

    service, hub = hub_service
    await add_user(hub, "vera", role=Role.GUEST)
    await add_user(hub, "matt", role=Role.GUEST)
    records = AppRecords(service.db)
    await records.save(Project(name="other", title="Other"))
    await records.save(
        ProjectMemberRecord(project="udl", user="vera", role=ProjectRole.CONTRIBUTOR)
    )
    await records.save(ProjectMemberRecord(project="udl", user="matt", role=ProjectRole.MAINTAINER))
    await records.save(
        ProjectMemberRecord(project="other", user="matt", role=ProjectRole.MAINTAINER)
    )
    tasks = TaskRecords(records)
    for project, feature, key in [("udl", "F-1", "F-1.1"), ("other", "F-2", "F-2.1")]:
        if project != "udl":
            await records.save(Feature(project=project, key=feature, title="Other work"))
            await tasks.save_task(
                Task(project=project, feature=feature, key=key, title="Other task")
            )
        task = await tasks.task(project, key)
        assert task is not None
        await records.save(task.model_copy(update={"state": READY}))
        await records.save(
            Link(
                project=project,
                owner_kind=OwnerKind.TASK,
                owner=key,
                link_kind="pull",
                url=f"https://github.com/acme/{project}/pull/1",
                title=project,
            )
        )
    await records.save(
        HumanAction(project="udl", key="A-1", title="For vera", assignee="user:vera")
    )
    await records.save(
        HumanAction(project="other", key="A-1", title="For matt", assignee="user:matt")
    )

    await _waiting_matches_inbox_for(
        service, Principal(kind=PrincipalKind.USER, name="vera"), ["udl"]
    )
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="vera"))
    try:
        waiting = await service.call("orch_waiting", {})
        assert isinstance(waiting, Waiting)
        assert not any(one.kind == "merge" for one in waiting.lines)
        assert any(one.title == "For vera" for one in waiting.lines)
    finally:
        current_principal.reset(token)
    await _waiting_matches_inbox_for(
        service, Principal(kind=PrincipalKind.USER, name="matt"), ["udl", "other"]
    )


async def test_waiting_matches_the_inbox_for_an_agent_acting_for_somebody(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await add_user(hub, "alice", role=Role.MEMBER)
    await _agent_with_token(service, hub, "doer", "alice")
    records = AppRecords(service.db)
    agents = AgentRecords(records)
    doer = await agents.agent("doer")
    assert doer is not None
    await agents.save_agent(doer.model_copy(update={"role": AgentRole.REVIEWER}))
    await records.save(Project(name="other", title="Other"))
    await records.save(
        HumanAction(project="udl", key="A-1", title="For alice", assignee="user:alice")
    )
    await records.save(
        HumanAction(project="other", key="A-1", title="Also alice", assignee="user:alice")
    )
    await QuestionRecords(records).save_question(
        Question(project="udl", key="Q-1", title="Asked in udl", to="humans")
    )
    await QuestionRecords(records).save_question(
        Question(project="other", key="Q-1", title="Asked in other", to="humans")
    )
    who = await tokens_for(service).principal_for(TOKEN)
    assert who is not None
    await _waiting_matches_inbox_for(service, who, ["udl", "other"])


async def test_waiting_matches_the_inbox_for_an_agent_whose_models_are_all_out(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.people.records import ProjectRole
    from udl.plugins.apps.orch.records import ModelOutageRecords
    from udl.plugins.apps.orch.records import ProjectMember as ProjectMemberRecord

    service, hub = hub_service
    await add_user(hub, "alice", role=Role.MEMBER)
    records = AppRecords(service.db)
    await records.save(Project(name="other", title="Other"))
    await records.save(
        ProjectMemberRecord(project="udl", user="alice", role=ProjectRole.CONTRIBUTOR)
    )
    await records.save(
        ProjectMemberRecord(project="other", user="alice", role=ProjectRole.CONTRIBUTOR)
    )
    await AgentRecords(records).save_agent(
        Agent(
            name="idle",
            title="Idle",
            runner="fake",
            model="one",
            fallbacks=["two"],
            owner="alice",
            brief="Idle.",
        )
    )
    now = datetime.now(UTC)
    outages = ModelOutageRecords(records)
    await outages.record("idle", "one", until=now + timedelta(hours=8), why="out", since=now)
    await outages.record("idle", "two", until=now + timedelta(hours=8), why="out", since=now)
    await _waiting_matches_inbox_for(
        service, Principal(kind=PrincipalKind.USER, name="alice"), ["udl", "other"]
    )


async def test_waiting_reads_the_same_number_of_times_with_two_and_with_twenty_projects(
    hub_service: tuple[UDLService, DBManager], monkeypatch: pytest.MonkeyPatch
) -> None:

    service, _hub = hub_service
    records = AppRecords(service.db)
    await records.save(Project(name="other", title="Other"))
    await records.save(HumanAction(project="udl", key="A-1", title="One"))
    await records.save(HumanAction(project="other", key="A-1", title="Other"))
    seen: list[type[Record]] = []
    original = AppRecords.list

    async def spy[R: Record](
        self: AppRecords, kind: type[R], query: RecordQuery | None = None
    ) -> list[R]:
        seen.append(kind)
        return await original(self, kind, query)

    monkeypatch.setattr(AppRecords, "list", spy)
    token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
    try:
        await service.call("orch_waiting", {})
        two = len(seen)
        for index in range(18):
            await records.save(Project(name=f"p{index:02d}", title=f"P{index}"))
        seen.clear()
        await service.call("orch_waiting", {})
        twenty = len(seen)
    finally:
        current_principal.reset(token)
    assert two > 0
    assert twenty == two
