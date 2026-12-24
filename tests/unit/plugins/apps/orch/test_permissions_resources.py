"""
------------------------------------------
- test_permissions_resources.py -
------------------------------------------

The orch operations' resource table (32.7): every operation says what it touches, a project
maintainer cannot reach the workspace's operations through orch's only project, and the
filtered lists are allowed anywhere.
"""

# System Imports
from uuid import uuid4

# Local Imports
from pydantic import BaseModel

from udl.core.operations import Operation
from udl.core.service import UDLService
from udl.people.permissions import project_statements, required_permission
from udl.people.policy import ANYWHERE, WORKSPACE, evaluate
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import records as stored
from udl.plugins.apps.orch.models import BugSource
from udl.plugins.apps.orch.plugin import (
    _WORKSPACE_OPERATIONS,  # pyright: ignore[reportPrivateUsage]
    ORCH_RESOURCES,
    Orch,
)
from udl.plugins.runners.base import SessionRef

BUG_OPERATIONS = ("report_bug", "bugs", "bug_reports", "merge_bugs", "move_report")


async def resource_of(op: Operation, service: UDLService, request: BaseModel) -> str:
    rule = op.hints.resource_async
    assert rule is not None, op.name
    return await rule(service, request)


def test_every_orch_operation_has_a_resource_rule() -> None:
    ops = Orch.operations()

    assert {op.name for op in ops} == set(ORCH_RESOURCES)
    assert len(ops) == 84
    for op in ops:
        assert op.hints.resource_async is not None, op.name


async def test_project_operations_use_the_named_project_or_orch_s_only_project(
    service: UDLService,
) -> None:
    for op in Orch.operations():
        if op.name not in {"assign", "list_tasks", "move_task", *BUG_OPERATIONS}:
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
    assert await resource_of(by_name["get_session"], service, get_session) == "project:other"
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
        assert not evaluate(maintainer, required_permission(registered), resource).allowed, name

    creating = by_name["set_project"].request.model_construct(name="new")
    resource = await resource_of(by_name["set_project"], service, creating)
    assert resource == WORKSPACE
    assert not evaluate(
        maintainer, required_permission(service.operations.get("orch_set_project")), resource
    ).allowed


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
        assert evaluate(maintainer, required_permission(registered), resource).allowed, name


async def test_a_maintainer_of_one_project_is_refused_the_bug_operations_in_another(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    await records.save(stored.Project(name="other", title="Other"))
    await records.save(stored.Feature(project="other", key="1", title="Other"))
    await records.save(
        stored.Task(project="other", feature="1", key="1.1", title="One bug", tags=["bug"])
    )
    await records.save(
        stored.Task(project="other", feature="1", key="1.2", title="Another bug", tags=["bug"])
    )
    report = stored.BugReport(project="other", task="1.1", source=BugSource.PERSON)
    await records.save(report)

    by_name = {op.name: op for op in Orch.operations()}
    requests: dict[str, BaseModel] = {
        "report_bug": by_name["report_bug"].request.model_construct(project="other", title="A bug"),
        "bugs": by_name["bugs"].request.model_construct(project="other"),
        "bug_reports": by_name["bug_reports"].request.model_construct(project="other", task="1.1"),
        "merge_bugs": by_name["merge_bugs"].request.model_construct(
            project="other", source="1.1", into="1.2"
        ),
        "move_report": by_name["move_report"].request.model_construct(
            project="other", report=report.id, into="1.2"
        ),
    }
    maintainer = project_statements("maintainer", "udl")
    for name in BUG_OPERATIONS:
        op = by_name[name]
        resource = await resource_of(op, service, requests[name])
        assert resource == "project:other", name
        registered = service.operations.get(f"orch_{name}")
        permission = required_permission(registered)
        assert not evaluate(maintainer, permission, resource).allowed, name
        assert evaluate(maintainer, permission, "project:udl").allowed, name
