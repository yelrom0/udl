"""
------------------------
- test_agent_reads.py -
------------------------

Every reading operation of orch an agent role may call gives the same number of things as for
the server's owner: an agent's narrow permissions count as reading in the list filters too.
"""

# System Imports
from collections.abc import AsyncIterator
from pathlib import Path

# Package Imports
import pytest
from pydantic import BaseModel, JsonValue, SecretStr

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.config import APISettings
from udl.core.operations import Operation
from udl.core.service import UDLService
from udl.db.models import JsonObject
from udl.errors import DoesNotExist, NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.permissions import agent_access_roles
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.agents import AgentRole
from udl.plugins.apps.orch.models import OwnerKind
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Feature,
    FeatureRecords,
    Project,
    ProjectRecords,
    Task,
    TaskRecords,
)

AGENT = "deepseek-a"


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "workspaces": {"acme": {"local": True}},
        }
    )


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[UDLService]:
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
        await AgentRecords(records).save_agent(
            Agent(
                name="watcher",
                title="Watcher",
                runner="fake",
                role=AgentRole.REVIEWER,
            )
        )
        await service.call("orch_ask", {"task": "F-1.1", "title": "Question one"})
        await service.call("orch_set_action", {"title": "Do it", "task": "F-1.1", "project": "udl"})
        await service.call(
            "orch_add_note",
            {"owner_kind": OwnerKind.TASK, "owner": "F-1.1", "text": "A note"},
        )
        yield service


def _but_asked(name: str, answer: BaseModel) -> JsonObject:
    """What `answer` says, without the questions and to-dos of the lists that have each only for
    whom it is for (45.55, `test_addressing.py`): these are for anyone, so for no agent."""
    found = answer.model_dump(mode="json")
    if name in {"list_actions", "list_questions", "inbox", "waiting"}:
        asked = {"actions", "questions", "lines"}
        return {key: value for key, value in found.items() if key not in asked}
    return found


def _count(value: JsonValue) -> int:
    if isinstance(value, list):
        return len(value) + sum(_count(one) for one in value)
    if isinstance(value, dict):
        return sum(_count(one) for one in value.values())
    return 0


def _request(op: Operation, name: str) -> BaseModel | None:
    values: dict[str, str] = {
        "project": "udl",
        "key": "F-1" if name == "get_feature" else "F-1.1",
        "task": "F-1.1",
        "name": "watcher" if name == "get_agent" else "udl",
        "agent": "watcher",
        "query": "One",
        "url": "http://example.com",
    }
    kwargs: dict[str, str] = {}
    for field, info in op.request.model_fields.items():
        if not info.is_required():
            continue
        if field not in values:
            return None
        kwargs[field] = values[field]
    return op.request.model_construct(None, **kwargs)


def _role(role: str, powers: tuple[str, ...] = ()) -> Principal:
    return Principal(
        kind=PrincipalKind.AGENT,
        name=AGENT,
        role=role,
        roles=agent_access_roles(role, powers),
    )


@pytest.mark.parametrize(
    ("role", "powers"),
    [
        ("implementer", ()),
        ("manager", ()),
        ("manager", ("assign",)),
        ("manager", ("answer",)),
        ("manager", ("review",)),
        ("manager", ("plan",)),
        ("reviewer", ()),
    ],
)
async def test_every_reading_operation_an_agent_role_may_call_shows_the_owners_count(
    service: UDLService, role: str, powers: tuple[str, ...]
) -> None:
    owner_token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
    try:
        owner_counts: dict[str, int] = {}
        requests: dict[str, BaseModel] = {}
        for op in Orch.operations():
            if not op.hints.read_only:
                continue
            request = _request(op, op.name)
            if request is None:
                continue
            try:
                result: BaseModel | None = await service.call(f"orch_{op.name}", request)
            except Exception:  # noqa: BLE001 - (an operation that needs data the test has not made)
                result = None
            if result is None:
                continue
            requests[op.name] = request
            owner_counts[op.name] = _count(_but_asked(op.name, result))
    finally:
        current_principal.reset(owner_token)

    token = current_principal.set(_role(role, powers))
    try:
        checked: list[str] = []
        for name, request in requests.items():
            try:
                result = await service.call(f"orch_{name}", request)
            except DoesNotExist, NotAllowed:
                continue
            assert _count(_but_asked(name, result)) == owner_counts[name], (
                role,
                powers,
                name,
            )
            checked.append(name)
        assert checked, (role, powers)
        if role == "implementer":
            assert "list_tasks" in checked
            assert "list_questions" in checked
        if role == "reviewer":
            for name in ("list_projects", "list_actions", "list_agents", "search", "inbox"):
                assert name in checked
    finally:
        current_principal.reset(token)
