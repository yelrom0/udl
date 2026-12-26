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

from udl.core.operations import Operation, Touches
from udl.core.service import UDLService
from udl.people.permissions import BUILT_IN_ROLES, project_statements, required_permission
from udl.people.policy import ANYWHERE, WORKSPACE, Statement, evaluate
from udl.plugins.apps.orch import records as stored
from udl.plugins.apps.orch.models import OwnerKind
from udl.plugins.apps.orch.plugin import (
    _WORKSPACE_OPERATIONS,  # pyright: ignore[reportPrivateUsage]
    ORCH_RESOURCES,
    Orch,
)
from udl.plugins.runners.base import SessionRef


async def touches_of(op: Operation, service: UDLService, request: BaseModel) -> Touches:
    rule = op.hints.resource_async
    assert rule is not None, op.name
    found = await rule(service, request)
    if isinstance(found, Touches):
        return found
    if isinstance(found, str):
        return Touches(on=(found,))
    return Touches(on=tuple(found))


async def resource_of(
    op: Operation, service: UDLService, request: BaseModel
) -> str | tuple[str, ...]:
    found = await touches_of(op, service, request)
    if len(found.on) == 1 and not found.beside:
        return found.on[0]
    return (*found.on, *found.beside)


async def resources_of(op: Operation, service: UDLService, request: BaseModel) -> tuple[str, ...]:
    found = await resource_of(op, service, request)
    return (found,) if isinstance(found, str) else found


def allowed(statements: Sequence[Statement], permission: str, found: str | tuple[str, ...]) -> bool:
    resources = (found,) if isinstance(found, str) else found
    return all(evaluate(statements, permission, resource).allowed for resource in resources)


def test_every_orch_operation_has_a_resource_rule() -> None:
    ops = Orch.operations()

    assert {op.name for op in ops} == set(ORCH_RESOURCES)
<<<<<<< HEAD
    assert len(ops) == 97
=======
    assert len(ops) == 98
>>>>>>> 37dfe6f1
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
    session_touches = await touches_of(by_name["get_session"], service, get_session)
    assert session_touches.on == ("project:other",)
    assert session_touches.beside == ("agent:fake-a",)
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
    reorder_touches = await touches_of(by_name["reorder_queue"], service, reorder)
    assert reorder_touches.on == ("feature:udl/26/26.1", "feature:udl/26/26.2")
    assert reorder_touches.beside == ("agent:deepseek-a",)


async def test_project_roles_keep_the_operations_they_may_do_on_their_project(
    service: UDLService,
) -> None:
    """57.3: an `on` resource must be allowed and a `beside` one only not denied, so a project
    role keeps what it could do before (the old check required the agent, account and host too)."""
    by_name = {op.name: op for op in Orch.operations()}
    roles = {
        "owner": BUILT_IN_ROLES["owner"],
        "admin": BUILT_IN_ROLES["admin"],
        "member": BUILT_IN_ROLES["member"],
        "guest": BUILT_IN_ROLES["guest"],
        "maintainer": project_statements("maintainer", "udl"),
        "contributor": project_statements("contributor", "udl"),
        "viewer": project_statements("viewer", "udl"),
    }
    for role, statements in roles.items():
        for name, op in by_name.items():
            request = op.request.model_construct(
                project="udl", agent="bot", account="github:x", host="local"
            )
            touches = await touches_of(op, service, request)
            permission = required_permission(service.operations.get(f"orch_{name}"))
            old_allowed = all(
                evaluate(statements, permission, one).allowed
                for one in (*touches.on, *touches.beside)
            )
            if old_allowed:
                assert all(evaluate(statements, permission, one).allowed for one in touches.on), (
                    role,
                    name,
                )
                for one in touches.beside:
                    decision = evaluate(statements, permission, one)
                    assert decision.allowed or decision.by is None or decision.by.effect != "deny"

    maintainer = roles["maintainer"]
    from udl.plugins.apps.base import AppRecords

    session = await AppRecords(service.db).save(
        stored.AgentSession(
            agent="bot",
            project="udl",
            task="probe-key",
            ref=SessionRef(runner="fake", id="s1", cwd="/", host="local"),
        )
    )
    for name in ("assign", "get_session", "stop_session", "get_queue", "my_task", "suggest"):
        op = by_name[name]
        request = op.request.model_construct(
            project="udl", key="probe-key", task="probe-key", agent="bot", session=session.id
        )
        touches = await touches_of(op, service, request)
        assert touches.on, name
        permission = required_permission(service.operations.get(f"orch_{name}"))
        assert all(evaluate(maintainer, permission, one).allowed for one in touches.on), name
        for one in touches.beside:
            decision = evaluate(maintainer, permission, one)
            assert decision.allowed or decision.by is None or decision.by.effect != "deny"


async def test_list_mentionable_is_a_project_operation_refused_to_guests_and_outsiders(
    service: UDLService,
) -> None:
    by_name = {op.name: op for op in Orch.operations()}
    op = by_name["list_mentionable"]
    resource = await resource_of(op, service, op.request.model_construct())
    registered = service.operations.get("orch_list_mentionable")

    assert isinstance(resource, str)
    assert resource == "project:udl"
    assert not evaluate(BUILT_IN_ROLES["guest"], required_permission(registered), resource).allowed
    assert not evaluate(
        project_statements("viewer", "other"), required_permission(registered), resource
    ).allowed
    assert evaluate(
        project_statements("maintainer", "udl"), required_permission(registered), resource
    ).allowed


async def test_stop_and_retry_mention_use_the_run_s_own_project(service: UDLService) -> None:
    from udl.plugins.apps.orch.models import Mention
    from udl.plugins.apps.orch.records import MentionRun

    run = await service.db.upsert_record(
        MentionRun(
            project="other",
            note=uuid4(),
            owner_kind=OwnerKind.TASK,
            owner=uuid4(),
            owner_key="1.1",
            model=Mention(provider="fake", host="fake", model="opus", name="Opus"),
            name="Opus",
            asked_by="user:owner",
        )
    )
    by_name = {op.name: op for op in Orch.operations()}
    for name in ("stop_mention", "retry_mention"):
        request = by_name[name].request.model_construct(run=run.id)
        assert await resource_of(by_name[name], service, request) == "project:other"
        missing = by_name[name].request.model_construct(run=uuid4())
        assert await resource_of(by_name[name], service, missing) == WORKSPACE
