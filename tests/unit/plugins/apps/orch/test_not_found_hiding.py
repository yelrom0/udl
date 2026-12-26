"""A guest's miss on something hidden is refused in the audit log, and a real miss is not_found."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from pydantic import BaseModel

from support.engine import settings
from support.orch import orch_registry
from udl.audit.log import AuditLog
from udl.audit.models import AuditOutcome
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.records import Record, RecordQuery
from udl.errors import DoesNotExist
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.policy import Statement
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import CustomRole, Membership, Role, RoleBinding, User, UserStatus
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import MergePolicy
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


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )


@pytest.fixture
async def audited_service(tmp_path: Path) -> AsyncIterator[tuple[UDLService, DBManager]]:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(
            settings(
                tmp_path,
                audit={"enabled": True, "reads": True},
            ),
            registry=registry,
            workspace="acme",
            hub_db=hub,
        ) as service,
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
        await features.save_feature(Feature(project="udl", key="1", title="Hidden", spec="Spec."))
        await features.save_feature(Feature(project="other", key="1", title="Two", spec="Spec."))
        tasks = TaskRecords(records)
        await tasks.save_task(Task(project="udl", feature="26", key="26.1", title="Mine"))
        await tasks.save_task(Task(project="udl", feature="1", key="1.1", title="Theirs"))
        await tasks.save_task(Task(project="other", feature="1", key="1.1", title="Other"))
        yield service, hub


async def add_feature_guest(service: UDLService, hub: DBManager) -> User:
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
    return user


async def test_a_hidden_task_is_refused_in_the_log_and_a_missing_one_is_not_found(
    audited_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = audited_service
    user = await add_feature_guest(service, hub)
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
        with pytest.raises(DoesNotExist) as hidden:
            await service.call("orch_get_task", {"project": "udl", "key": "1.1"})
        assert hidden.value.hidden is True
        with pytest.raises(DoesNotExist) as missing:
            await service.call("orch_get_task", {"project": "udl", "key": "99.9"})
        assert missing.value.hidden is False
        assert hidden.value.code is missing.value.code
        assert str(hidden.value) == str(missing.value)
        assert hidden.value.hint == missing.value.hint
        assert hidden.value.to_info().model_dump() == missing.value.to_info().model_dump()
        assert "hidden" not in hidden.value.to_info().model_dump_json()
        assert "hidden" not in missing.value.to_info().model_dump_json()
    finally:
        current_principal.reset(token)
    entries = [
        one
        for one in await AuditLog(service.db, service.audit_log).entries()
        if one.action == "orch_get_task"
    ]
    assert [(one.request.get("key"), one.outcome) for one in entries] == [
        ("1.1", AuditOutcome.REFUSED),
        ("99.9", AuditOutcome.NOT_FOUND),
    ]


async def test_a_missing_task_for_a_member_is_not_found_in_the_log(
    audited_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = audited_service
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
        with pytest.raises(DoesNotExist) as missing:
            await service.call("orch_get_task", {"project": "udl", "key": "99.9"})
        assert missing.value.hidden is False
    finally:
        current_principal.reset(token)
    entries = [
        one
        for one in await AuditLog(service.db, service.audit_log).entries()
        if one.action == "orch_get_task"
    ]
    assert [one.outcome for one in entries] == [AuditOutcome.NOT_FOUND]


async def test_with_the_refused_choice_off_neither_call_is_recorded_and_on_both_are(
    audited_service: tuple[UDLService, DBManager],
) -> None:
    from udl.people.operations import SetAuditChoicesRequest

    service, hub = audited_service
    user = await add_feature_guest(service, hub)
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
        await service.set_audit_choices(SetAuditChoicesRequest(refused=False))
        for key in ("1.1", "99.9"):
            with pytest.raises(DoesNotExist):
                await service.call("orch_get_task", {"project": "udl", "key": key})
        entries = [
            one
            for one in await AuditLog(service.db, service.audit_log).entries()
            if one.action == "orch_get_task"
        ]
        assert entries == []

        await service.set_audit_choices(SetAuditChoicesRequest(refused=True))
        for key in ("1.1", "99.9"):
            with pytest.raises(DoesNotExist):
                await service.call("orch_get_task", {"project": "udl", "key": key})
        entries = [
            one
            for one in await AuditLog(service.db, service.audit_log).entries()
            if one.action == "orch_get_task"
        ]
        assert [(one.request.get("key"), one.outcome) for one in entries] == [
            ("1.1", AuditOutcome.REFUSED),
            ("99.9", AuditOutcome.NOT_FOUND),
        ]
    finally:
        current_principal.reset(token)


async def add_member(hub: DBManager, handle: str = "mia") -> User:
    user = await hub.upsert_record(
        User(handle=handle, display_name=handle.title(), status=UserStatus.ACTIVE)
    )
    await hub.upsert_record(Membership(user=handle, workspace="acme", role=Role.MEMBER))
    return user


def principal_for_user(user: User, role: str) -> Principal:
    return Principal(
        kind=PrincipalKind.USER,
        name=user.handle,
        user_id=user.id,
        workspace="acme",
        role=role,
    )


async def count_queries(service: UDLService, operation: str, body: dict[str, object]) -> int:
    seen = {"n": 0}
    original_list = service.db.list_records
    original_get = service.db.get_record

    async def listing(kind: type[Record], query: RecordQuery) -> list[Record]:
        seen["n"] += 1
        return list(await original_list(kind, query))

    async def getting(kind: type[Record], record_id: object) -> object:
        seen["n"] += 1
        return await original_get(kind, record_id)  # type: ignore[arg-type]

    name = "list_records"
    other_name = "get_record"
    setattr(service.db, name, listing)
    setattr(service.db, other_name, getting)
    try:
        await service.call(operation, body)
    finally:
        setattr(service.db, name, original_list)
        setattr(service.db, other_name, original_get)
    return seen["n"]


async def test_an_allowed_call_reads_no_more_than_before_33_15(
    audited_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = audited_service
    user = await add_member(hub)
    records = AppRecords(service.db)
    await AgentRecords(records).save_agent(Agent(name="doer", title="Doer", runner="command"))
    token = current_principal.set(principal_for_user(user, "member"))
    try:
        counts = {
            "get_feature": await count_queries(
                service, "orch_get_feature", {"project": "udl", "key": "26"}
            ),
            "list_tasks": await count_queries(
                service, "orch_list_tasks", {"project": "udl", "feature": "26"}
            ),
            "get_agent": await count_queries(service, "orch_get_agent", {"name": "doer"}),
        }
    finally:
        current_principal.reset(token)
    assert counts == {"get_feature": 22, "list_tasks": 8, "get_agent": 15}


async def test_a_missing_thing_in_a_hidden_project_is_refused_like_a_hidden_one(
    audited_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = audited_service
    user = await add_feature_guest(service, hub)
    token = current_principal.set(principal_for_user(user, "guest"))
    try:
        with pytest.raises(DoesNotExist) as hidden:
            await service.call("orch_get_task", {"project": "other", "key": "1.1"})
        with pytest.raises(DoesNotExist) as missing:
            await service.call("orch_get_task", {"project": "other", "key": "99.9"})
        assert hidden.value.hidden is True
        assert missing.value.hidden is True
        assert hidden.value.to_info().model_dump() == missing.value.to_info().model_dump()
        with pytest.raises(DoesNotExist) as missing_feature:
            await service.call("orch_get_feature", {"project": "other", "key": "9"})
        assert missing_feature.value.hidden is True
    finally:
        current_principal.reset(token)
    entries = [
        one
        for one in await AuditLog(service.db, service.audit_log).entries()
        if one.action in ("orch_get_task", "orch_get_feature")
    ]
    assert [(one.action, one.outcome) for one in entries] == [
        ("orch_get_task", AuditOutcome.REFUSED),
        ("orch_get_task", AuditOutcome.REFUSED),
        ("orch_get_feature", AuditOutcome.REFUSED),
    ]


async def test_a_missing_thing_where_the_caller_may_see_is_not_found(
    audited_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = audited_service
    member = await add_member(hub)
    token = current_principal.set(principal_for_user(member, "member"))
    try:
        with pytest.raises(DoesNotExist) as project:
            await service.call("orch_get_project", {"name": "nope"})
        assert project.value.hidden is False
        with pytest.raises(DoesNotExist) as feature:
            await service.call("orch_get_feature", {"project": "udl", "key": "99"})
        assert feature.value.hidden is False
        with pytest.raises(DoesNotExist) as agent:
            await service.call("orch_get_agent", {"name": "nobody"})
        assert agent.value.hidden is False
    finally:
        current_principal.reset(token)


async def test_a_missing_project_is_refused_where_the_caller_sees_no_workspace_part(
    audited_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = audited_service
    user = await add_feature_guest(service, hub)
    token = current_principal.set(principal_for_user(user, "guest"))
    try:
        with pytest.raises(DoesNotExist) as hidden:
            await service.call("orch_get_project", {"name": "other"})
        assert hidden.value.hidden is True
        with pytest.raises(DoesNotExist) as missing:
            await service.call("orch_get_project", {"name": "nope"})
        assert missing.value.hidden is False
    finally:
        current_principal.reset(token)


def test_a_request_naming_no_resource_is_not_missing() -> None:
    from udl.core.service import all_missing_resources

    assert all_missing_resources(()) is False


class _Probe(BaseModel):
    project: str | None = None
    name: str | None = None
    key: str | None = None
    feature: str | None = None
    agent: str | None = None


async def test_a_task_list_of_a_missing_feature_is_not_found_and_a_hidden_one_refused(
    audited_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = audited_service
    user = await add_feature_guest(service, hub)
    token = current_principal.set(principal_for_user(user, "guest"))
    try:
        with pytest.raises(DoesNotExist) as hidden:
            await service.call("orch_list_tasks", {"project": "udl", "feature": "1"})
        assert hidden.value.hidden is True
        with pytest.raises(DoesNotExist) as missing:
            await service.call("orch_list_tasks", {"project": "udl", "feature": "99"})
        assert missing.value.hidden is False
        assert hidden.value.code == missing.value.code
        assert hidden.value.hint == missing.value.hint
        assert hidden.value.exit_code == missing.value.exit_code
        assert "hidden" not in hidden.value.to_info().model_dump_json()
        assert "hidden" not in missing.value.to_info().model_dump_json()
    finally:
        current_principal.reset(token)
    entries = [
        one
        for one in await AuditLog(service.db, service.audit_log).entries()
        if one.action == "orch_list_tasks"
    ]
    assert [(one.request.get("feature"), one.outcome) for one in entries] == [
        ("1", AuditOutcome.REFUSED),
        ("99", AuditOutcome.NOT_FOUND),
    ]


async def test_every_resource_rule_asks_about_the_same_field_it_reads(
    audited_service: tuple[UDLService, DBManager],
) -> None:
    from udl.plugins.apps.orch.plugin import Orch

    service, _ = audited_service
    await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(name="doer", title="Doer", runner="command")
    )
    base = {"project": "udl", "name": "doer", "key": "26", "feature": "26", "agent": "doer"}
    fields: dict[str, tuple[tuple[str, str, str], ...]] = {
        "_project_resource": (("project", "udl", "nope"),),
        "_named_project_resource": (("name", "udl", "nope"),),
        "_feature_resource": (("key", "26", "99"),),
        "_list_tasks_resource": (("feature", "26", "99"),),
        "_agent_resource": (("agent", "doer", "nobody"),),
        "_named_agent_resource": (("name", "doer", "nobody"),),
        "_filtered_project_resource": (("project", "udl", "nope"),),
        "_guard_image_resource": (("project", "udl", "nope"),),
        "_project_and_agent_resource": (("project", "udl", "nope"),),
        "_project_and_account_resource": (("project", "udl", "nope"),),
        "_promote_resource": (("project", "udl", "nope"),),
        "_reorder_queue_resource": (("project", "udl", "nope"),),
    }
    checked = 0
    for op in Orch.operations():
        exists = op.hints.resource_exists
        rule = op.hints.resource_async
        if exists is None:
            continue
        assert rule is not None, op.name
        assert rule.__name__ in fields, f"{op.name}: add its fields to this test"
        for field, good_value, bad_value in fields[rule.__name__]:
            bad = _Probe(**{**base, field: bad_value})
            good = _Probe(**{**base, field: good_value})
            assert await exists(service, bad) is False, f"{op.name}: missing {field} read as there"
            assert await exists(service, good) is True, (
                f"{op.name}: present {field} read as missing"
            )
        checked += 1
    assert checked >= 10
