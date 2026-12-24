"""Generated check for 57.3's `filters_itself` operations: a caller limited to one feature
sees nothing from another project or feature in any of them."""

# System Imports
import json
from collections.abc import AsyncIterator
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from support.orch import orch_registry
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
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Feature,
    FeatureRecords,
    HumanAction,
    Project,
    ProjectRecords,
    Question,
    Task,
    TaskRecords,
)
from udl.plugins.apps.orch.models import MergePolicy
from udl.plugins.registry import PluginRegistry

FORBIDDEN = (
    "other",
    "OtherProject",
    "OtherFeature",
    "OtherTask",
    "OtherQuestion",
    "OtherAction",
    "theirs",
)


def _operations() -> list[Operation]:
    return [
        op
        for op in OperationRegistry.discover(PluginRegistry.discover(builtin_only=True))
        if op.hints.filters_itself
    ]


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[tuple[UDLService, int]]:
    registry = orch_registry()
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
        projects = ProjectRecords(records)
        await projects.save_project(
            Project(name="udl", title="Mine", merge=MergePolicy.HUMAN, rules="Rules.")
        )
        await projects.save_project(
            Project(name="other", title="OtherProject", merge=MergePolicy.HUMAN, rules="Rules.")
        )
        features = FeatureRecords(records)
        await features.save_feature(Feature(project="udl", key="26", title="MineFeature"))
        await features.save_feature(Feature(project="other", key="1", title="OtherFeature"))
        tasks = TaskRecords(records)
        await tasks.save_task(Task(project="udl", feature="26", key="26.1", title="MineTask"))
        await tasks.save_task(Task(project="other", feature="1", key="1.1", title="OtherTask"))
        await records.save(Question(project="other", key="1.2", title="OtherQuestion", task="1.1"))
        await records.save(HumanAction(project="other", key="1.3", title="OtherAction", task="1.1"))
        agents = AgentRecords(records)
        await agents.save_agent(
            Agent(name="mine", title="MineAgent", runner="fake", projects=["udl"])
        )
        await agents.save_agent(
            Agent(name="theirs", title="OtherAgent", runner="fake", projects=["other"])
        )
        user = await hub_db.upsert_record(
            User(handle="gina", display_name="Gina", status=UserStatus.ACTIVE)
        )
        await hub_db.upsert_record(Membership(user="gina", workspace="acme", role=Role.GUEST))
        await hub_db.upsert_record(
            CustomRole(
                workspace="acme",
                name="one-feature",
                statements=[
                    Statement(effect="allow", permissions=("*",), resources=("workspace",))
                ],
            )
        )
        await hub_db.upsert_record(
            RoleBinding(
                workspace="acme",
                subject="user:gina",
                role="one-feature",
                resource="feature:udl/26",
            )
        )
        yield one, user.id


async def test_every_filtering_operation_hides_what_the_caller_cannot_read(
    service: tuple[UDLService, int],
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
                request = {"query": "Other"}
            try:
                answer = await one.call(op.name, request)
            except Exception as failure:  # noqa: BLE001 - a refusal is not a leak
                leaks.append(f"{op.name} raised {type(failure).__name__}: {failure}")
                continue
            shown = json.dumps(answer.model_dump(mode="json"), sort_keys=True)
            for word in FORBIDDEN:
                if word in shown:
                    leaks.append(f"{op.name} showed {word!r}")
        assert not leaks, "\n".join(leaks)
    finally:
        current_principal.reset(token)
