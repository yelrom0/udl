"""
-----------------------
- test_guest_lists.py -
-----------------------

A guest sees only the projects they are a member of in orch's lists (32.7).
"""

# System Imports
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.errors import DoesNotExist
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.policy import Statement
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import (
    CustomRole,
    Membership,
    ProjectRole,
    Role,
    RoleBinding,
    User,
    UserStatus,
)
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.agents import AgentRole, Agents, SessionState
from udl.plugins.apps.orch.models import (
    Actions,
    Features,
    FoundTasks,
    GatePurpose,
    GateState,
    Inbox,
    LocatedKeys,
    MergeList,
    MergePolicy,
    Projects,
    Questions,
    Tasks,
)
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    AgentSession,
    Feature,
    FeatureRecords,
    GateJob,
    GateJobRecords,
    HostIssue,
    HumanAction,
    Project,
    ProjectMember,
    ProjectRecords,
    Question,
    SessionRecords,
    Task,
    TaskRecords,
)
from udl.plugins.runners.base import SessionRef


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

        with pytest.raises(DoesNotExist):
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
            with pytest.raises(DoesNotExist):
                await service.call(operation, {**request, "project": "other"})
    finally:
        current_principal.reset(token)


async def test_a_guest_s_inbox_shows_only_visible_agents_and_hides_other_tasks(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    user = await add_guest(service, hub)
    records = AppRecords(service.db)
    agents = AgentRecords(records)
    sessions = SessionRecords(records)
    await agents.save_agent(Agent(name="mine", title="Mine", runner="fake", projects=["udl"]))
    await agents.save_agent(
        Agent(name="both", title="Both", runner="fake", projects=["udl", "other"])
    )
    await agents.save_agent(Agent(name="theirs", title="Theirs", runner="fake", projects=["other"]))
    await sessions.save_session(
        AgentSession(
            agent="mine",
            project="other",
            task="1.1",
            ref=SessionRef(runner="fake", id="o1", cwd="/", host="local"),
            state=SessionState.RUNNING,
        )
    )
    await sessions.save_session(
        AgentSession(
            agent="both",
            project="udl",
            task="26.1",
            ref=SessionRef(runner="fake", id="u1", cwd="/", host="local"),
            state=SessionState.RUNNING,
        )
    )
    await records.save(HostIssue(host="jeff", issue="disk", detail="full"))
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
        listed = await service.call("orch_list_agents", {})
        assert isinstance(listed, Agents)
        listed_names = [one.agent.name for one in listed.items]
        inbox = await service.call("orch_inbox", {})
        assert isinstance(inbox, Inbox)
        assert [one.name for one in inbox.agents] == listed_names == ["both", "mine"]
        by_name = {one.name: one for one in inbox.agents}
        assert by_name["mine"].task is None
        assert "1.1" not in by_name["mine"].line
        assert by_name["both"].task == "26.1"
        assert "26.1" in by_name["both"].line
        assert inbox.hosts == []
    finally:
        current_principal.reset(token)
    owner_token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
    try:
        owner_inbox = await service.call("orch_inbox", {"project": "udl"})
        assert isinstance(owner_inbox, Inbox)
        assert [one.name for one in owner_inbox.agents] == ["both", "mine", "theirs"]
        assert len(owner_inbox.hosts) == 1
    finally:
        current_principal.reset(owner_token)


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
        with pytest.raises(DoesNotExist):
            await service.call("orch_list_agents", ListAgentsRequest(project="other"))
        all_agents = await service.call("orch_list_agents", ListAgentsRequest())
        assert isinstance(all_agents, Agents)
        assert [one.agent.name for one in all_agents.items] == ["mine"]
    finally:
        current_principal.reset(token)


async def test_a_guest_s_agents_have_no_other_projects_sessions_or_queues(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    user = await add_guest(service, hub)
    records = AppRecords(service.db)
    agents = AgentRecords(records)
    sessions = SessionRecords(records)
    await agents.save_agent(
        Agent(
            name="mine",
            title="Mine",
            runner="fake",
            role=AgentRole.MANAGER,
            projects=["udl", "other"],
            brief="secret brief",
            runner_options={"args": ["--secret"]},
            host="other-host",
            last_news="secret news",
            last_merge_news="secret merge news",
        )
    )
    await agents.save_agent(
        Agent(
            name="report-udl", title="Report UDL", runner="fake", manager="mine", projects=["udl"]
        )
    )
    await agents.save_agent(
        Agent(
            name="report-other",
            title="Report other",
            runner="fake",
            manager="mine",
            projects=["other"],
        )
    )
    await agents.save_agent(Agent(name="view-agent", title="View", runner="fake", projects=["udl"]))
    await sessions.save_session(
        AgentSession(
            agent="mine",
            project="other",
            task="1.1",
            ref=SessionRef(runner="fake", id="o1", cwd="/", host="local"),
            state=SessionState.IDLE,
            last_text="other transcript",
        )
    )
    await sessions.save_session(
        AgentSession(
            agent="view-agent",
            project="udl",
            task="26.1",
            ref=SessionRef(runner="fake", id="u1", cwd="/", host="local"),
            state=SessionState.IDLE,
            last_text="udl transcript",
        )
    )
    await service.call("orch_assign", {"key": "26.1", "agent": "mine", "project": "udl"})
    await service.call("orch_assign", {"key": "1.1", "agent": "mine", "project": "other"})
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
        for request in ({}, {"project": "udl"}):
            listed = await service.call("orch_list_agents", request)
            assert isinstance(listed, Agents)
            by_name = {one.agent.name: one for one in listed.items}
            assert sorted(by_name) == ["mine", "report-udl", "view-agent"]
            mine = by_name["mine"]
            assert [one.key for one in mine.queue] == ["26.1"]
            assert mine.session is None
            assert mine.agent.brief == ""
            assert mine.agent.runner_options == {}
            assert mine.agent.host == "local"
            assert mine.agent.projects == ["udl"]
            assert mine.agent.title == "Mine"
            assert mine.agent.role is AgentRole.MANAGER
            assert mine.reports == ["report-udl"]
            assert by_name["view-agent"].session is None
    finally:
        current_principal.reset(token)


async def test_a_project_maintainer_sees_a_session_on_their_project(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    user = await hub.upsert_record(
        User(handle="maint", display_name="Maint", status=UserStatus.ACTIVE)
    )
    await hub.upsert_record(Membership(user="maint", workspace="acme", role=Role.GUEST))
    await service.db.upsert_record(
        ProjectMember(project="udl", user="maint", role=ProjectRole.MAINTAINER)
    )
    records = AppRecords(service.db)
    await AgentRecords(records).save_agent(
        Agent(name="mine", title="Mine", runner="fake", projects=["udl"], brief="secret")
    )
    await SessionRecords(records).save_session(
        AgentSession(
            agent="mine",
            project="udl",
            task="26.1",
            ref=SessionRef(runner="fake", id="u1", cwd="/", host="local"),
            state=SessionState.IDLE,
            last_text="udl transcript",
        )
    )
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
        listed = await service.call("orch_list_agents", {})
        assert isinstance(listed, Agents)
        assert [one.agent.name for one in listed.items] == ["mine"]
        assert listed.items[0].session is not None
        assert listed.items[0].session.last_text == "udl transcript"
        assert listed.items[0].agent.brief == ""
    finally:
        current_principal.reset(token)


async def test_the_owner_sees_an_agent_naming_a_missing_project(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _ = hub_service
    await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(
            name="gone",
            title="Gone",
            runner="fake",
            projects=["renamed-away"],
            brief="kept",
            runner_options={"args": ["--kept"]},
            host="other-host",
        )
    )
    token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
    try:
        listed = await service.call("orch_list_agents", {})
        assert isinstance(listed, Agents)
        assert [one.agent.name for one in listed.items] == ["gone"]
        one = listed.items[0]
        assert one.agent.projects == ["renamed-away"]
        assert one.agent.brief == "kept"
        assert one.agent.runner_options == {"args": ["--kept"]}
        assert one.agent.host == "other-host"
    finally:
        current_principal.reset(token)


async def test_a_guest_bound_to_one_feature_sees_only_that_feature_and_its_work(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    user = await hub.upsert_record(User(handle="fay", display_name="Fay", status=UserStatus.ACTIVE))
    await hub.upsert_record(Membership(user="fay", workspace="acme", role=Role.GUEST))
    await hub.upsert_record(
        CustomRole(
            workspace="acme",
            name="feature-reader",
            statements=[
                Statement(
                    effect="allow",
                    permissions=("orch.read",),
                    resources=("feature:udl/26",),
                )
            ],
        )
    )
    await hub.upsert_record(
        RoleBinding(workspace="acme", subject="user:fay", role="feature-reader")
    )
    records = AppRecords(service.db)
    await records.save(Question(project="udl", key="Q-1", title="Ask 26", task="26.1"))
    await records.save(Question(project="udl", key="Q-2", title="Ask elsewhere"))
    await records.save(HumanAction(project="udl", key="A-1", title="Do 26", task="26.1"))
    await records.save(HumanAction(project="udl", key="A-2", title="Do elsewhere"))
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
        features = await service.call("orch_list_features", {"project": "udl"})
        assert isinstance(features, Features)
        assert [one.key for one in features.features] == ["26"]
        tasks = await service.call("orch_list_tasks", {"project": "udl"})
        assert isinstance(tasks, Tasks)
        assert [one.key for one in tasks.tasks] == ["26.1"]
        questions = await service.call("orch_list_questions", {"project": "udl"})
        assert isinstance(questions, Questions)
        assert [one.key for one in questions.questions] == ["Q-1"]
        actions = await service.call("orch_list_actions", {"project": "udl"})
        assert isinstance(actions, Actions)
        assert [one.key for one in actions.actions] == ["A-1"]
        with pytest.raises(DoesNotExist):
            await service.call("orch_get_task", {"project": "udl", "key": "1.1"})
        with pytest.raises(DoesNotExist):
            await service.call("orch_get_task", {"project": "other", "key": "1.1"})
    finally:
        current_principal.reset(token)


async def test_a_guest_is_not_told_about_another_project_s_waiting_gate_jobs(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    user = await add_guest(service, hub)
    records = AppRecords(service.db)
    await AgentRecords(records).save_agent(Agent(name="doer", title="doer", runner="fake"))
    jobs = GateJobRecords(records)
    now = datetime(2026, 12, 25, tzinfo=UTC)

    async def waiting(project: str, task: str, count: int) -> None:
        for _ in range(count):
            await jobs.save(
                GateJob(
                    project=project,
                    task=task,
                    agent="doer",
                    host="local",
                    purpose=GatePurpose.PUSH,
                    state=GateState.WAITING,
                    queued_at=now,
                )
            )

    await waiting("other", "1.1", 3)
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
        listed = await service.call("orch_list_agents", {})
        assert isinstance(listed, Agents)
        assert listed.note == ""

        await waiting("udl", "26.1", 3)
        listed = await service.call("orch_list_agents", {})
        assert isinstance(listed, Agents)
        assert "local has 3 gate jobs waiting" in listed.note
    finally:
        current_principal.reset(token)


async def test_locate_follows_project_read_rules_per_item(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    user = await add_guest(service, hub)
    records = AppRecords(service.db)
    projects = ProjectRecords(records)
    await projects.save_project(Project(name="platform", title="platform"))
    features = FeatureRecords(records)
    await features.save_feature(Feature(project="other", key="99", title="Other feature"))
    await features.save_feature(Feature(project="platform", key="98", title="Platform feature"))
    tasks = TaskRecords(records)
    await tasks.save_task(Task(project="other", feature="99", key="99.1", title="Other task"))
    await tasks.save_task(Task(project="platform", feature="98", key="98.1", title="Platform task"))
    await records.save(Question(project="other", key="Q-OTHER", title="Other q", task="99.1"))
    await records.save(Question(project="platform", key="Q-PLAT", title="Platform q", task="98.1"))
    await records.save(HumanAction(project="other", key="A-OTHER", title="Other a", task="99.1"))
    await records.save(
        HumanAction(project="platform", key="A-PLAT", title="Platform a", task="98.1")
    )
    await records.save(Question(project="udl", key="Q-MINE", title="My q", task="26.1"))
    await records.save(HumanAction(project="udl", key="A-MINE", title="My a", task="26.1"))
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
        for kind, mine, other, platform, missing in (
            ("task", "26.1", "99.1", "98.1", "nope-task"),
            ("feature", "26", "99", "98", "nope-feature"),
            ("question", "Q-MINE", "Q-OTHER", "Q-PLAT", "nope-question"),
            ("action", "A-MINE", "A-OTHER", "A-PLAT", "nope-action"),
        ):
            found = await service.call("orch_locate", {"kind": kind, "key": mine})
            assert isinstance(found, LocatedKeys)
            assert [one.project for one in found.found] == ["udl"]
            for unreadable in (other, platform):
                hidden = await service.call("orch_locate", {"kind": kind, "key": unreadable})
                none = await service.call("orch_locate", {"kind": kind, "key": missing})
                assert isinstance(hidden, LocatedKeys)
                assert isinstance(none, LocatedKeys)
                assert hidden.model_dump() == none.model_dump()
    finally:
        current_principal.reset(token)


async def test_locate_follows_single_feature_read_rules(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    user = await hub.upsert_record(User(handle="fay", display_name="Fay", status=UserStatus.ACTIVE))
    await hub.upsert_record(Membership(user="fay", workspace="acme", role=Role.GUEST))
    await hub.upsert_record(
        CustomRole(
            workspace="acme",
            name="feature-reader",
            statements=[
                Statement(
                    effect="allow",
                    permissions=("orch.read",),
                    resources=("feature:udl/26",),
                )
            ],
        )
    )
    await hub.upsert_record(
        RoleBinding(workspace="acme", subject="user:fay", role="feature-reader")
    )
    records = AppRecords(service.db)
    await records.save(Question(project="udl", key="Q-MINE", title="Ask 26", task="26.1"))
    await records.save(HumanAction(project="udl", key="A-MINE", title="Do 26", task="26.1"))
    await records.save(Question(project="other", key="Q-OTHER", title="Ask other", task="1.1"))
    await records.save(HumanAction(project="other", key="A-OTHER", title="Do other", task="1.1"))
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
        for kind, mine, other, missing in (
            ("task", "26.1", "1.1", "nope-task"),
            ("feature", "26", "1", "nope-feature"),
            ("question", "Q-MINE", "Q-OTHER", "nope-question"),
            ("action", "A-MINE", "A-OTHER", "nope-action"),
        ):
            found = await service.call("orch_locate", {"kind": kind, "key": mine})
            assert isinstance(found, LocatedKeys)
            assert [one.project for one in found.found] == ["udl"]
            hidden = await service.call("orch_locate", {"kind": kind, "key": other})
            none = await service.call("orch_locate", {"kind": kind, "key": missing})
            assert isinstance(hidden, LocatedKeys)
            assert isinstance(none, LocatedKeys)
            assert hidden.model_dump() == none.model_dump()
    finally:
        current_principal.reset(token)
