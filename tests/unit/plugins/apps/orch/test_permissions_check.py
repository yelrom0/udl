"""
-----------------------------
- test_permissions_check.py -
-----------------------------

The permission check in `UDLService.call` and the operations that make a decision (32.7):
refusals happen before a request is validated, `orch_move_task` asks for `decide.done` and
`decide.merge`, and an agent with a person behind it is checked as that person.
"""

# System Imports
from collections.abc import AsyncIterator
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import NotAllowed
from udl.hosts.models import HostList
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.permissions import BUILT_IN_ROLES
from udl.people.policy import Statement
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import Membership, ProjectRole, Role, User, UserStatus
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import GuardImageCheck, Guards, MergePolicy, Tasks
from udl.plugins.apps.orch.models import Task as TaskShape
from udl.plugins.apps.orch.records import (
    DecisionKind,
    Feature,
    FeatureRecords,
    Project,
    ProjectMember,
    ProjectRecords,
    Repo,
    RepoRecords,
    Task,
    TaskRecords,
)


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
            settings(tmp_path, hub=hub_settings()),
            registry=registry,
            workspace="acme",
            hub_db=hub,
        ) as service,
    ):
        records = AppRecords(service.db)
        await ProjectRecords(records).save_project(
            Project(
                name="udl",
                title="udl",
                merge=MergePolicy.HUMAN,
                review_bot="claude[bot]",
                rules="Never push to main.",
            )
        )
        await FeatureRecords(records).save_feature(
            Feature(project="udl", key="26", title="Work tracking", spec="Phase 26.", order=26)
        )
        await TaskRecords(records).save_task(
            Task(project="udl", feature="26", key="26.1", title="Projects and repos")
        )
        yield service, hub


async def test_a_stranger_is_refused_before_the_request_is_validated(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _ = hub_service
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="stranger"))
    try:
        with pytest.raises(NotAllowed, match=r"needs the orch\.admin permission"):
            await service.call("orch_set_project", {})
    finally:
        current_principal.reset(token)


async def test_moving_to_done_or_merged_asks_for_the_decision_permission(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await hub.upsert_record(Membership(user="alice", workspace="acme", role=Role.MEMBER))
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        moved = await service.call(
            "orch_move_task", {"project": "udl", "key": "26.1", "to": "in_progress"}
        )
        assert isinstance(moved, TaskShape)
        assert moved.state == "in_progress"

        with pytest.raises(NotAllowed, match=r"decide\.done is needed here"):
            await service.call("orch_move_task", {"project": "udl", "key": "26.1", "to": "done"})
        with pytest.raises(NotAllowed, match=r"decide\.merge is needed here"):
            await service.call("orch_move_task", {"project": "udl", "key": "26.1", "to": "merged"})

        found = await TaskRecords(AppRecords(service.db)).task("udl", "26.1")
        assert found is not None
        assert found.state == "in_progress"
    finally:
        current_principal.reset(token)


async def test_a_project_decision_setting_can_take_merge_from_a_maintainer(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await hub.upsert_record(Membership(user="alice", workspace="acme", role=Role.MEMBER))
    await AppRecords(service.db).save(
        ProjectMember(project="udl", user="alice", role=ProjectRole.MAINTAINER)
    )
    project = await ProjectRecords(AppRecords(service.db)).project("udl")
    assert project is not None
    await ProjectRecords(AppRecords(service.db)).save_project(
        project.model_copy(update={"decisions": {**project.decisions, DecisionKind.MERGE: []}})
    )
    await TaskRecords(AppRecords(service.db)).save_task(
        Task(project="udl", feature="26", key="26.2", title="Features and tasks")
    )
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        await service.call("orch_move_task", {"project": "udl", "key": "26.2", "to": "in_progress"})
        with pytest.raises(NotAllowed, match=r"decide\.merge is needed here"):
            await service.call("orch_move_task", {"project": "udl", "key": "26.2", "to": "merged"})
        done = await service.call("orch_move_task", {"project": "udl", "key": "26.2", "to": "done"})
        assert isinstance(done, TaskShape)
        assert done.state == "done"
    finally:
        current_principal.reset(token)

    await hub.upsert_record(Membership(user="admin", workspace="acme", role=Role.ADMIN))
    await TaskRecords(AppRecords(service.db)).save_task(
        Task(project="udl", feature="26", key="26.3", title="A third task")
    )
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="admin"))
    try:
        await service.call("orch_move_task", {"project": "udl", "key": "26.3", "to": "in_progress"})
        merged = await service.call(
            "orch_move_task", {"project": "udl", "key": "26.3", "to": "merged"}
        )
        assert isinstance(merged, TaskShape)
        assert merged.state == "merged"
    finally:
        current_principal.reset(token)


async def _active_user(hub: DBManager, handle: str) -> None:
    await hub.upsert_record(
        User(
            handle=handle,
            display_name=handle.title(),
            email=f"{handle}@example.com",
            status=UserStatus.ACTIVE,
        )
    )


async def test_an_agent_acting_for_a_person_is_checked_as_that_person_each_call(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _active_user(hub, "bob")
    await hub.upsert_record(Membership(user="bob", workspace="acme", role=Role.MEMBER))
    agent = Principal(
        kind=PrincipalKind.AGENT,
        name="fake-a",
        role="reviewer",
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="bob"),
    )
    token = current_principal.set(agent)
    try:
        listed = await service.call("orch_list_tasks", {"project": "udl"})
        assert isinstance(listed, Tasks)
        assert listed.project == "udl"

        found = await hub.list_records(
            Membership, RecordQuery(where={"user": "bob", "workspace": "acme"})
        )
        await hub.upsert_record(found[0].model_copy(update={"role": Role.GUEST}))
        with pytest.raises(NotAllowed, match=r"owner may not use orch\.read"):
            await service.call("orch_list_tasks", {"project": "udl"})

        members = await AppRecords(service.db).list(ProjectMember, RecordQuery())
        assert members == []
    finally:
        current_principal.reset(token)


async def test_an_agent_is_refused_after_its_owner_is_made_a_guest(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _active_user(hub, "bob")
    await hub.upsert_record(Membership(user="bob", workspace="acme", role=Role.MEMBER))
    agent = Principal(
        kind=PrincipalKind.AGENT,
        name="fake-a",
        role="reviewer",
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="bob"),
    )
    token = current_principal.set(agent)
    try:
        listed = await service.call("orch_list_tasks", {"project": "udl"})
        assert isinstance(listed, Tasks)
        found = await hub.list_records(
            Membership, RecordQuery(where={"user": "bob", "workspace": "acme"})
        )
        await hub.upsert_record(found[0].model_copy(update={"role": Role.GUEST}))
        with pytest.raises(NotAllowed, match=r"owner may not use orch\.read"):
            await service.call("orch_list_tasks", {"project": "udl"})
    finally:
        current_principal.reset(token)


async def test_local_operations_need_local_run_on_a_hub(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await hub.upsert_record(Membership(user="alice", workspace="acme", role=Role.MEMBER))
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        with pytest.raises(
            NotAllowed,
            match="This runs programs on the hub's machine, which only this workspace's "
            "owners and admins may do",
        ):
            await service.call("list_hosts", {})
    finally:
        current_principal.reset(token)

    await hub.upsert_record(Membership(user="admin", workspace="acme", role=Role.ADMIN))
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="admin"))
    try:
        listed = await service.call("list_hosts", {})
        assert isinstance(listed, HostList)
        assert listed.hosts  # (the local host)
    finally:
        current_principal.reset(token)

    hub_admin = Principal(kind=PrincipalKind.USER, name="root", hub_admin=True)
    token = current_principal.set(hub_admin)
    try:
        listed = await service.call("list_hosts", {})
        assert isinstance(listed, HostList)
        assert listed.hosts
    finally:
        current_principal.reset(token)


async def test_an_agent_acting_for_a_member_cannot_run_local_operations(
    hub_service: tuple[UDLService, DBManager],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, hub = hub_service
    monkeypatch.setitem(
        BUILT_IN_ROLES,
        "agent-reviewer",
        (Statement(effect="allow", permissions=("hosts.read",)),),
    )
    await _active_user(hub, "bob")
    await hub.upsert_record(Membership(user="bob", workspace="acme", role=Role.MEMBER))
    agent = Principal(
        kind=PrincipalKind.AGENT,
        name="fake-a",
        role="reviewer",
        on_behalf_of=Principal(kind=PrincipalKind.USER, name="bob"),
    )
    token = current_principal.set(agent)
    try:
        with pytest.raises(NotAllowed, match=r"programs on the hub"):
            await service.call("list_hosts", {})
    finally:
        current_principal.reset(token)


async def test_check_guard_image_and_guard_changes_need_orch_admin(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    records = AppRecords(service.db)
    await RepoRecords(records).save_repo(
        Repo(
            project="udl",
            name="udl",
            github="yelrom0/udl",
            account="github:yelrom0",
            checkouts={"local": "~/Documents/code/udl"},
        )
    )
    await service.call(
        "orch_set_guard",
        {
            "project": "udl",
            "name": "box",
            "guard": {
                "run_in": "container",
                "command": ["true"],
                "image": "python@sha256:" + "a" * 64,
                "image_tag": "python:3.12",
            },
        },
    )
    cases: list[tuple[str, Principal, Role | None, ProjectRole | None, bool]] = [
        ("owner", Principal(kind=PrincipalKind.OWNER, name="owner"), None, None, True),
        ("admin", Principal(kind=PrincipalKind.USER, name="admin"), Role.ADMIN, None, True),
        ("member", Principal(kind=PrincipalKind.USER, name="member"), Role.MEMBER, None, False),
        (
            "guest",
            Principal(kind=PrincipalKind.USER, name="guest"),
            Role.GUEST,
            ProjectRole.VIEWER,
            False,
        ),
        (
            "maint",
            Principal(kind=PrincipalKind.USER, name="maint"),
            Role.MEMBER,
            ProjectRole.MAINTAINER,
            True,
        ),
        (
            "contrib",
            Principal(kind=PrincipalKind.USER, name="contrib"),
            Role.MEMBER,
            ProjectRole.CONTRIBUTOR,
            False,
        ),
        (
            "viewer",
            Principal(kind=PrincipalKind.USER, name="viewer"),
            Role.MEMBER,
            ProjectRole.VIEWER,
            False,
        ),
        (
            "gina",
            Principal(kind=PrincipalKind.USER, name="gina"),
            Role.GUEST,
            ProjectRole.VIEWER,
            False,
        ),
    ]
    for handle, _principal, membership, project_role, _may in cases:
        if membership is not None:
            await hub.upsert_record(Membership(user=handle, workspace="acme", role=membership))
        if project_role is not None:
            await records.save(ProjectMember(project="udl", user=handle, role=project_role))
    for _handle, principal, _membership, _project_role, may in cases:
        token = current_principal.set(principal)
        try:
            guards = await service.call("orch_list_guards", {"project": "udl"})
            assert isinstance(guards, Guards)
            assert guards.may_change is may
            if may:
                answer = await service.call(
                    "orch_check_guard_image",
                    {"project": "udl", "name": "box", "host": "elsewhere"},
                )
                assert isinstance(answer, GuardImageCheck)
                assert answer.problem is not None
                assert "local" in answer.problem
            else:
                with pytest.raises(NotAllowed, match=r"orch\.admin"):
                    await service.call(
                        "orch_check_guard_image",
                        {"project": "udl", "name": "box", "host": "elsewhere"},
                    )
        finally:
            current_principal.reset(token)
