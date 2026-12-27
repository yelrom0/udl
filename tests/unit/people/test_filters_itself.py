"""Generated check for 57.3's `filters_itself` operations: a caller limited to one feature
sees nothing from another project or another feature in the same project."""

# System Imports
import json
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from support.runners import FakeRunner
from udl.core.operations import Operation, OperationRegistry
from udl.core.service import UDLService
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.policy import Statement
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import (
    CustomRole,
    Membership,
    Role,
    RoleBinding,
    User,
    UserStatus,
)
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.agents import AgentInfo, SessionState
from udl.plugins.apps.orch.models import MergePolicy, OwnerKind
from udl.plugins.apps.orch.models import Principal as Actor
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    AgentReport,
    AgentSession,
    Feature,
    FeatureRecords,
    HumanAction,
    Link,
    Project,
    ProjectRecords,
    Question,
    Task,
    TaskRecords,
)
from udl.plugins.registry import RUNNERS, PluginRegistry
from udl.plugins.runners.base import SessionRef
from udl.plugins.runners.records import SignIn

FORBIDDEN = (
    "other",
    "OtherProject",
    "OtherFeature",
    "OtherTask",
    "OtherQuestion",
    "OtherAction",
    "theirs",
    "Hidden",
    "hidden",
)


def _operations() -> list[Operation]:
    return [
        op
        for op in OperationRegistry.discover(PluginRegistry.discover(builtin_only=True))
        if op.hints.filters_itself
    ]


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[tuple[UDLService, UUID]]:
    registry = orch_registry()
    registry.register(RUNNERS, FakeRunner)
    hub = HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )
    async with (
        hub_manager(hub, registry) as hub_db,
        UDLService(settings(tmp_path), registry=registry, workspace="acme", hub_db=hub_db) as one,
    ):
        records = AppRecords(one.db)
        await one.hosts.get("local")
        await records.save(
            SignIn(
                machine="local",
                harness="fake",
                name="Mine",
                folder="~/.local/share/udl/sign-ins/fake/Mine",
                signed_in=True,
            )
        )
        projects = ProjectRecords(records)
        await projects.save_project(
            Project(name="udl", title="Mine", merge=MergePolicy.HUMAN, rules="Rules.")
        )
        await projects.save_project(
            Project(name="other", title="OtherProject", merge=MergePolicy.HUMAN, rules="Rules.")
        )
        await records.save(AgentReport(project="udl", author="user:owner", text="MineReport"))
        await records.save(AgentReport(project="other", author="user:owner", text="HiddenReport"))
        features = FeatureRecords(records)
        await features.save_feature(Feature(project="udl", key="26", title="MineFeature"))
        await features.save_feature(Feature(project="udl", key="27", title="HiddenFeature"))
        await features.save_feature(Feature(project="other", key="1", title="OtherFeature"))
        tasks = TaskRecords(records)
        mine = await tasks.save_task(
            Task(project="udl", feature="26", key="26.1", title="MineTask")
        )
        await tasks.move(mine, "ready", by=Actor(kind="human", name="user:owner"))
        hidden = await tasks.save_task(
            Task(project="udl", feature="27", key="27.1", title="HiddenTask")
        )
        await tasks.move(hidden, "ready", by=Actor(kind="human", name="user:owner"))
        await tasks.save_task(Task(project="other", feature="1", key="1.1", title="OtherTask"))
        await records.save(
            Link(
                project="udl",
                owner_kind=OwnerKind.TASK,
                owner="26.1",
                link_kind="pull",
                url="https://github.com/yelrom0/udl/pull/1",
            )
        )
        await records.save(
            Link(
                project="udl",
                owner_kind=OwnerKind.TASK,
                owner="27.1",
                link_kind="pull",
                url="https://github.com/yelrom0/udl/pull/2",
            )
        )
        await records.save(Question(project="udl", key="Q-26", title="MineQuestion", task="26.1"))
        await records.save(Question(project="udl", key="Q-27", title="HiddenQuestion", task="27.1"))
        await records.save(Question(project="other", key="Q-1", title="OtherQuestion", task="1.1"))
        await records.save(HumanAction(project="udl", key="A-26", title="MineAction", task="26.1"))
        await records.save(
            HumanAction(project="udl", key="A-27", title="HiddenAction", task="27.1")
        )
        await records.save(HumanAction(project="other", key="A-1", title="OtherAction", task="1.1"))
        agents = AgentRecords(records)
        await agents.save_agent(
            Agent(name="mine", title="MineAgent", runner="fake", projects=["udl"])
        )
        await agents.save_agent(
            Agent(name="hidden", title="HiddenAgent", runner="fake", projects=["udl"])
        )
        await agents.save_agent(
            Agent(name="theirs", title="OtherAgent", runner="fake", projects=["other"])
        )
        await records.save(
            AgentSession(
                agent="hidden",
                project="udl",
                task="27.1",
                ref=SessionRef(runner="fake", id="h1", cwd="/", host="local"),
                state=SessionState.RUNNING,
                model="fake-model",
            )
        )
        await records.save(
            AgentSession(
                agent="mine",
                project="udl",
                task="26.1",
                ref=SessionRef(runner="fake", id="m1", cwd="/", host="local"),
                state=SessionState.RUNNING,
                model="fake-model",
            )
        )
        await hub_db.upsert_record(
            User(handle="gina", display_name="Gina", status=UserStatus.ACTIVE)
        )
        await hub_db.upsert_record(Membership(user="gina", workspace="acme", role=Role.GUEST))
        await hub_db.upsert_record(
            CustomRole(
                workspace="acme",
                name="one-feature",
                statements=[
                    Statement(effect="allow", permissions=("*",), resources=("feature:udl/26",)),
                    Statement(effect="allow", permissions=("*",), resources=("agent:*",)),
                    Statement(
                        effect="allow",
                        permissions=("*",),
                        resources=("sign_in:local/fake/Mine",),
                    ),
                    Statement(effect="allow", permissions=("*",), resources=("project:udl",)),
                    Statement(effect="deny", permissions=("*",), resources=("feature:udl/27",)),
                ],
            )
        )
        await hub_db.upsert_record(
            RoleBinding(
                workspace="acme",
                subject="user:gina",
                role="one-feature",
                resource="workspace",
            )
        )
        yield one, UUID("00000000-0000-0000-0000-000000000001")


async def test_get_agent_hides_the_agent_whose_work_is_not_readable(
    service: tuple[UDLService, UUID],
) -> None:
    from udl.errors import DoesNotExist

    one, user_id = service
    token = current_principal.set(
        Principal(
            kind=PrincipalKind.USER,
            name="gina",
            user_id=user_id,
            workspace="acme",
            role="guest",
        )
    )
    try:
        shown = await one.call("orch_get_agent", {"name": "mine"})
        assert isinstance(shown, AgentInfo)
        assert shown.agent.name == "mine"
        with pytest.raises(DoesNotExist):
            await one.call("orch_get_agent", {"name": "hidden"})
    finally:
        current_principal.reset(token)


async def test_every_filtering_operation_hides_what_the_caller_cannot_read(
    service: tuple[UDLService, UUID],
) -> None:
    one, user_id = service
    token = current_principal.set(
        Principal(
            kind=PrincipalKind.USER,
            name="gina",
            user_id=user_id,
            workspace="acme",
            role="guest",
        )
    )
    try:
        leaks: list[str] = []
        for op in _operations():
            request: dict[str, object] = {}
            if op.name == "orch_search":
                request = {"query": "Task"}
            elif op.name == "orch_model_activity":
                request = {"model": "fake-model"}
            elif op.name == "orch_progress":
                request = {"project": "udl"}
            elif op.name == "orch_references":
                request = {"project": "udl", "refs": ["26"]}
            try:
                answer = await one.call(op.name, request)
            except Exception as failure:  # noqa: BLE001 - a refusal is not a leak
                leaks.append(f"{op.name} raised {type(failure).__name__}: {failure}")
                continue
            shown = json.dumps(answer.model_dump(mode="json"), sort_keys=True)
            for word in FORBIDDEN:
                if word in shown:
                    leaks.append(f"{op.name} showed {word!r}")
            if "Mine" not in shown:
                leaks.append(f"{op.name} showed nothing of feature 26")
        assert not leaks, "\n".join(leaks)
    finally:
        current_principal.reset(token)
