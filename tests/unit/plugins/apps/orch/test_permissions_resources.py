"""
------------------------------------------
- test_permissions_resources.py -
------------------------------------------

The orch operations' resource table (32.7): every operation says what it touches, a project
maintainer cannot reach the workspace's operations through orch's only project, and the
filtered lists are allowed anywhere.
"""

# System Imports
# Local Imports
from collections.abc import Sequence
from uuid import uuid4

from pydantic import BaseModel

from udl.core.operations import Operation
from udl.core.service import UDLService
from udl.people.permissions import project_statements, required_permission
from udl.people.policy import ANYWHERE, WORKSPACE, Statement, evaluate
from udl.plugins.apps.orch import records as stored
from udl.plugins.apps.orch.plugin import (
    _WORKSPACE_OPERATIONS,  # pyright: ignore[reportPrivateUsage]
    ORCH_RESOURCES,
    Orch,
)
from udl.plugins.runners.base import SessionRef


async def resource_of(
    op: Operation, service: UDLService, request: BaseModel
) -> str | tuple[str, ...]:
    rule = op.hints.resource_async
    assert rule is not None, op.name
    found = await rule(service, request)
    return found if isinstance(found, str) else tuple(found)


async def resources_of(op: Operation, service: UDLService, request: BaseModel) -> tuple[str, ...]:
    found = await resource_of(op, service, request)
    return (found,) if isinstance(found, str) else found


def allowed(statements: Sequence[Statement], permission: str, found: str | tuple[str, ...]) -> bool:
    resources = (found,) if isinstance(found, str) else found
    return all(evaluate(statements, permission, resource).allowed for resource in resources)


def test_every_orch_operation_has_a_resource_rule() -> None:
    ops = Orch.operations()

    assert {op.name for op in ops} == set(ORCH_RESOURCES)
    assert len(ops) == 79
    for op in ops:
        assert op.hints.resource_async is not None, op.name


async def test_project_operations_use_the_named_project_or_orch_s_only_project(
    service: UDLService,
) -> None:
    for op in Orch.operations():
        if op.name not in {
            "assign",
            "list_tasks",
            "move_task",
        }:
            continue
        named = op.request.model_construct(project="other")
        empty = op.request.model_construct(project=None)
        assert await resource_of(op, service, named) == "project:other"
        assert await resource_of(op, service, empty) == "project:udl"


async def test_named_projects_and_sessions_resolve_before_the_check(
    service: UDLService,
) -> None:
    by_name = {op.name: op for op in Orch.operations()}
    get_project = by_name["get_project"].request.model_construct(name="other")
    delete_project = by_name["delete_project"].request.model_construct(name="other")
    set_existing = by_name["set_project"].request.model_construct(name="udl")
    set_new = by_name["set_project"].request.model_construct(name="new")
    session = stored.AgentSession(
        agent="fake-a",
        project="other",
        task="1.1",
        ref=SessionRef(runner="fake", id="s1", cwd="/", host="local"),
    )
    await service.db.upsert_record(session)
    get_session = by_name["get_session"].request.model_construct(session=session.id)
    get_missing = by_name["get_session"].request.model_construct(session=uuid4())

    assert await resource_of(by_name["get_project"], service, get_project) == "project:other"
    assert await resource_of(by_name["delete_project"], service, delete_project) == "project:other"
    assert await resource_of(by_name["set_project"], service, set_existing) == "project:udl"
    assert await resource_of(by_name["set_project"], service, set_new) == WORKSPACE
    assert await resource_of(by_name["get_session"], service, get_session) == (
        "agent:fake-a",
        "project:other",
    )
    assert await resource_of(by_name["get_session"], service, get_missing) == WORKSPACE


async def test_filtered_lists_are_allowed_anywhere_and_named_lists_are_not(
    service: UDLService,
) -> None:
    by_name = {op.name: op for op in Orch.operations()}

    assert (
        await resource_of(
            by_name["list_projects"],
            service,
            by_name["list_projects"].request.model_construct(),
        )
        == ANYWHERE
    )
    for name in ("inbox", "search", "list_agents"):
        op = by_name[name]
        empty = op.request.model_construct(project=None)
        named = op.request.model_construct(project="other")
        assert await resource_of(op, service, empty) == ANYWHERE
        assert await resource_of(op, service, named) == "project:other"


async def test_a_maintainer_of_the_only_project_is_refused_the_workspace_operations(
    service: UDLService,
) -> None:
    maintainer = project_statements("maintainer", "udl")
    by_name = {op.name: op for op in Orch.operations()}

    for name in _WORKSPACE_OPERATIONS:
        op = by_name[name]
        request = op.request.model_construct()
        resource = await resource_of(op, service, request)
        assert resource == WORKSPACE, name
        registered = service.operations.get(f"orch_{name}")
        assert not allowed(maintainer, required_permission(registered), resource), name

    creating = by_name["set_project"].request.model_construct(name="new")
    resource = await resource_of(by_name["set_project"], service, creating)
    assert resource == WORKSPACE
    assert not allowed(
        maintainer, required_permission(service.operations.get("orch_set_project")), resource
    )


async def test_a_maintainer_may_use_project_operations_without_naming_the_project(
    service: UDLService,
) -> None:
    maintainer = project_statements("maintainer", "udl")
    by_name = {op.name: op for op in Orch.operations()}

    for name in ("assign", "list_tasks", "move_task", "get_feature"):
        op = by_name[name]
        request = op.request.model_construct()
        resource = await resource_of(op, service, request)
        assert resource == "project:udl", name
        registered = service.operations.get(f"orch_{name}")
        assert allowed(maintainer, required_permission(registered), resource), name


async def test_a_task_moving_features_requires_the_old_task_and_new_feature(
    service: UDLService,
) -> None:
    by_name = {op.name: op for op in Orch.operations()}
    op = by_name["set_task"]
    same = op.request.model_construct(project="udl", key="26.1", feature="26")
    moved = op.request.model_construct(project="udl", key="26.1", feature="27")
    new = op.request.model_construct(project="udl", key="26.3", feature="27")
    assert await resources_of(op, service, same) == ("feature:udl/26/26.1",)
    assert await resources_of(op, service, moved) == ("feature:udl/26/26.1", "feature:udl/27")
    assert await resources_of(op, service, new) == ("feature:udl/27/26.3",)


async def test_promote_and_reorder_name_every_task(service: UDLService) -> None:
    by_name = {op.name: op for op in Orch.operations()}
    promote = by_name["promote"].request.model_construct(project="udl", tasks=["26.1", "26.2"])
    assert await resources_of(by_name["promote"], service, promote) == (
        "feature:udl/26/26.1",
        "feature:udl/26/26.2",
    )
    reorder = by_name["reorder_queue"].request.model_construct(
        project="udl", agent="deepseek-a", keys=["26.1", "26.2"]
    )
    assert await resources_of(by_name["reorder_queue"], service, reorder) == (
        "feature:udl/26/26.1",
        "feature:udl/26/26.2",
        "agent:deepseek-a",
    )
