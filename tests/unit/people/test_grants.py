"""
----------------
- test_grants.py -
----------------

What a principal may do through the policy (32.7): the server's owner, a hub admin, workspace
owners, members, guests, project roles, agents and chats.
"""

# System Imports
import asyncio
from pathlib import Path

# Package Imports
import pytest
from hypothesis import given
from hypothesis import strategies as st

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.hub.records import Workspace, WorkspaceName
from udl.hub.services import WorkspaceServices
from udl.people.grants import allowed_anywhere, needs_permission_check, statements_for
from udl.people.memberships import Memberships
from udl.people.policy import WORKSPACE, evaluate
from udl.people.principals import OWNER, Principal, PrincipalKind
from udl.people.records import Membership, ProjectRole, Role, UserHandle
from udl.plugins.apps.orch.records import Project, ProjectMember


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )


def test_the_owner_of_a_workspace_is_not_a_hub_admin_and_cannot_reach_another(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        registry = orch_registry()
        async with (
            hub_manager(hub_settings(), registry) as hub,
            DBManager(settings(tmp_path).db, registry) as db,
        ):
            await hub.upsert_record(Membership(user="alice", workspace="acme", role=Role.OWNER))
            await hub.upsert_record(Membership(user="bob", workspace="other", role=Role.OWNER))

            alice = await statements_for(
                Principal(kind=PrincipalKind.USER, name="alice"),
                "acme",
                hub=hub,
                db=db,
                registry=registry,
            )

            assert evaluate(alice, "downloads.read", WORKSPACE).allowed
            assert evaluate(alice, "downloads.write", WORKSPACE).allowed
            assert evaluate(alice, "workspace.delete", WORKSPACE).allowed
            assert not evaluate(alice, "hub.admin", "hub").allowed
            assert not evaluate(alice, "hub.read", "hub").allowed

            elsewhere = await statements_for(
                Principal(kind=PrincipalKind.USER, name="alice"),
                "other",
                hub=hub,
                db=db,
                registry=registry,
            )
            assert elsewhere == ()
            assert not evaluate(elsewhere, "downloads.read", WORKSPACE).allowed

    asyncio.run(run())


def test_a_hub_admin_and_the_server_owner_get_everything_including_the_hub(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        registry = orch_registry()
        async with (
            hub_manager(hub_settings(), registry) as hub,
            DBManager(settings(tmp_path).db, registry) as db,
        ):
            for who in (
                OWNER,
                Principal(kind=PrincipalKind.USER, name="root", hub_admin=True),
            ):
                statements = await statements_for(who, "acme", hub=hub, db=db, registry=registry)
                assert evaluate(statements, "hub.admin", "hub").allowed
                assert evaluate(statements, "downloads.read", WORKSPACE).allowed
                assert evaluate(statements, "orch.write", "project:udl").allowed

    asyncio.run(run())


def test_an_agent_or_chat_never_gets_a_statement_on_the_hub(tmp_path: Path) -> None:
    async def run() -> None:
        registry = orch_registry()
        async with (
            hub_manager(hub_settings(), registry) as hub,
            DBManager(settings(tmp_path).db, registry) as db,
        ):
            for behalf in (
                OWNER,
                Principal(kind=PrincipalKind.USER, name="root", hub_admin=True),
            ):
                chat = Principal(kind=PrincipalKind.CHAT, name="agent", on_behalf_of=behalf)
                chat_statements = await statements_for(
                    chat, "acme", hub=hub, db=db, registry=registry
                )
                assert evaluate(chat_statements, "downloads.read", WORKSPACE).allowed
                assert not evaluate(chat_statements, "hub.admin", "hub").allowed
                agent = Principal(
                    kind=PrincipalKind.AGENT, name="agent", role="implementer", on_behalf_of=behalf
                )
                agent_statements = await statements_for(
                    agent, "acme", hub=hub, db=db, registry=registry
                )
                assert evaluate(agent_statements, "orch.work", WORKSPACE).allowed
                assert not evaluate(agent_statements, "hub.admin", "hub").allowed
                assert not evaluate(agent_statements, "downloads.read", WORKSPACE).allowed

    asyncio.run(run())


def test_an_agent_or_chat_without_a_person_gets_nothing() -> None:
    async def run() -> None:
        for kind in (PrincipalKind.AGENT, PrincipalKind.CHAT):
            who = Principal(kind=kind, name="agent")
            assert await statements_for(who, "acme", hub=None, db=None) == ()
            assert needs_permission_check(who) is (kind is PrincipalKind.AGENT)

    asyncio.run(run())


async def test_an_agent_without_a_role_is_refused_every_call(tmp_path: Path) -> None:
    from udl.core.models import DownloadList
    from udl.core.service import UDLService
    from udl.errors import NotAllowed
    from udl.people.operations import AuditStatus
    from udl.people.principals import current_principal

    service = UDLService(settings(tmp_path), registry=orch_registry())
    async with service:
        agent = Principal(kind=PrincipalKind.AGENT, name="fake-a")
        token = current_principal.set(agent)
        try:
            with pytest.raises(NotAllowed):
                await service.call("emit_event", {"type": "custom.refused", "data": {}})
            with pytest.raises(NotAllowed):
                await service.call("set_audit_enabled", {"enabled": True})
            with pytest.raises(NotAllowed):
                await service.call("list_downloads", {})
        finally:
            current_principal.reset(token)
        status = await service.call("get_audit_status", {})
        assert isinstance(status, AuditStatus)
        assert status.enabled is False
        downloads = await service.call("list_downloads", {})
        assert isinstance(downloads, DownloadList)
        assert downloads.downloads == []


@given(
    kind=st.sampled_from(list(PrincipalKind)),
    hub_admin=st.booleans(),
    behalf=st.sampled_from([None, OWNER]),
)
def test_no_principal_without_a_rule_is_ever_allowed_anything(
    kind: PrincipalKind, hub_admin: bool, behalf: Principal | None
) -> None:
    who = Principal(kind=kind, name="someone", hub_admin=hub_admin, on_behalf_of=behalf)
    statements = asyncio.run(statements_for(who, None, hub=None, db=None))

    if kind in (PrincipalKind.OWNER, PrincipalKind.USER) and (
        kind is PrincipalKind.OWNER or hub_admin
    ):
        assert evaluate(statements, "downloads.read", WORKSPACE).allowed
        assert evaluate(statements, "hub.admin", "hub").allowed
        return
    if kind is PrincipalKind.CHAT and behalf is OWNER:
        assert evaluate(statements, "downloads.read", WORKSPACE).allowed
        assert not evaluate(statements, "hub.admin", "hub").allowed
        return
    if kind in (PrincipalKind.AGENT, PrincipalKind.SYSTEM) and behalf is OWNER:
        assert not evaluate(statements, "hub.admin", "hub").allowed
        if kind is PrincipalKind.SYSTEM:
            assert evaluate(statements, "downloads.read", WORKSPACE).allowed
        else:
            assert statements == ()
        return
    assert statements == ()
    assert not evaluate(statements, "downloads.read", WORKSPACE).allowed


async def test_project_roles_and_decisions_give_a_person_their_project_rights(
    tmp_path: Path,
) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await hub.upsert_record(Membership(user="alice", workspace="acme", role=Role.MEMBER))
        await hub.upsert_record(Membership(user="bob", workspace="acme", role=Role.ADMIN))
        await hub.upsert_record(Membership(user="carol", workspace="acme", role=Role.GUEST))
        await db.upsert_record(
            Project.model_validate(
                {"name": "udl", "title": "udl", "decisions": {"merge": [], "done": ["contributor"]}}
            )
        )
        await db.upsert_record(
            ProjectMember(project="udl", user="alice", role=ProjectRole.MAINTAINER)
        )
        await db.upsert_record(
            ProjectMember(project="udl", user="carol", role=ProjectRole.CONTRIBUTOR)
        )

        alice = await statements_for(
            Principal(kind=PrincipalKind.USER, name="alice"),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        assert evaluate(alice, "orch.read", "project:udl").allowed
        assert evaluate(alice, "orch.write", "project:udl").allowed
        assert evaluate(alice, "sessions.read", "project:udl").allowed
        assert evaluate(alice, "decide.answer", "project:udl").allowed
        assert not evaluate(alice, "decide.merge", "project:udl").allowed
        assert not evaluate(alice, "decide.done", "project:udl").allowed

        carol = await statements_for(
            Principal(kind=PrincipalKind.USER, name="carol"),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        assert evaluate(carol, "decide.done", "project:udl").allowed
        assert not evaluate(carol, "decide.answer", "project:udl").allowed
        assert evaluate(carol, "orch.write", "project:udl").allowed

        bob = await statements_for(
            Principal(kind=PrincipalKind.USER, name="bob"),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        assert evaluate(bob, "decide.merge", "project:udl").allowed
        assert evaluate(bob, "decide.done", "project:udl").allowed


async def test_a_guest_gets_only_their_projects_and_nothing_on_the_workspace(
    tmp_path: Path,
) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await hub.upsert_record(Membership(user="gina", workspace="acme", role=Role.GUEST))
        await db.upsert_record(Project(name="udl", title="udl"))
        await db.upsert_record(ProjectMember(project="udl", user="gina", role=ProjectRole.VIEWER))

        statements = await statements_for(
            Principal(kind=PrincipalKind.USER, name="gina"),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )

        assert evaluate(statements, "orch.read", "project:udl").allowed
        assert not evaluate(statements, "orch.write", "project:udl").allowed
        assert not evaluate(statements, "downloads.read", WORKSPACE).allowed
        assert not evaluate(statements, "orch.read", WORKSPACE).allowed
        assert allowed_anywhere(statements, "orch.read")
        assert not allowed_anywhere(statements, "orch.write")


async def test_a_project_roles_are_forgotten_when_the_person_is_removed(
    tmp_path: Path,
) -> None:
    registry = orch_registry()
    async with hub_manager(hub_settings(), registry) as hub:
        services = WorkspaceServices(settings(tmp_path), registry=registry, hub=hub)
        await hub.upsert_record(Workspace(name="acme", title="Acme", node_db=True))
        service = await services.get("acme")
        await service.db.upsert_record(
            ProjectMember(project="udl", user="alice", role=ProjectRole.MAINTAINER)
        )

        async def on_removed(user: UserHandle, workspace: WorkspaceName) -> None:
            await services.forget_person(workspace, user)

        memberships = Memberships(hub, on_removed=on_removed)
        await memberships.set("alice", "acme", Role.MEMBER)

        assert await memberships.remove("alice", "acme") is True
        assert await service.db.list_records(ProjectMember, RecordQuery()) == []
        await services.close_all()


async def test_a_removal_that_fails_to_forget_the_project_roles_leaves_the_membership(
    tmp_path: Path,
) -> None:
    async with hub_manager(hub_settings(), orch_registry()) as hub:

        async def noop(user: UserHandle, workspace: WorkspaceName) -> None:
            pass

        memberships = Memberships(hub, on_removed=noop)
        await memberships.set("alice", "acme", Role.MEMBER)
        failed = True

        async def on_removed(user: UserHandle, workspace: WorkspaceName) -> None:
            if failed:
                raise RuntimeError("cannot forget")

        memberships = Memberships(hub, on_removed=on_removed)
        with pytest.raises(RuntimeError, match="cannot forget"):
            await memberships.remove("alice", "acme")
        assert await memberships.get("alice", "acme") is not None

        failed = False
        assert await memberships.remove("alice", "acme") is True
        assert await memberships.get("alice", "acme") is None


async def test_a_project_roles_are_forgotten_using_the_running_workspace_service(
    tmp_path: Path,
) -> None:
    registry = orch_registry()
    async with hub_manager(hub_settings(), registry) as hub:
        services = WorkspaceServices(settings(tmp_path), registry=registry, hub=hub)
        await hub.upsert_record(Workspace(name="acme", title="Acme", node_db=True))
        running = await services.get("acme")
        await running.db.upsert_record(
            ProjectMember(project="udl", user="alice", role=ProjectRole.MAINTAINER)
        )
        await services.forget_person("acme", "alice")
        assert await running.db.list_records(ProjectMember, RecordQuery()) == []
        await services.close_all()


async def test_an_unknown_caller_kind_is_refused_by_the_policy(
    tmp_path: Path,
) -> None:
    from udl.core.service import UDLService
    from udl.errors import NotAllowed
    from udl.people.grants import require_permission
    from udl.people.principals import current_principal

    service = UDLService(settings(tmp_path), registry=orch_registry())
    async with service:
        for kind in (PrincipalKind.DEVICE, PrincipalKind.PUBLIC, PrincipalKind.SYSTEM):
            token = current_principal.set(Principal(kind=kind, name="someone"))
            try:
                with pytest.raises(NotAllowed, match=r"downloads\.read"):
                    await require_permission(service, "downloads.read", WORKSPACE)
                with pytest.raises(NotAllowed, match=r"needs the downloads\.read permission"):
                    await service.call("list_downloads", {})
            finally:
                current_principal.reset(token)


async def test_an_agent_without_a_person_passes_the_policy_to_its_role_table(
    tmp_path: Path,
) -> None:
    from udl.core.service import UDLService
    from udl.errors import NotAllowed
    from udl.people.grants import require_permission
    from udl.people.principals import current_principal

    service = UDLService(settings(tmp_path), registry=orch_registry())
    async with service:
        agent = Principal(kind=PrincipalKind.AGENT, name="fake-a", role="implementer")
        token = current_principal.set(agent)
        try:
            await require_permission(service, "orch.work", WORKSPACE)
            with pytest.raises(NotAllowed, match=r"may not use downloads\.read"):
                await require_permission(service, "downloads.read", WORKSPACE)
        finally:
            current_principal.reset(token)


async def test_the_statements_are_read_once_for_both_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.core.service import UDLService
    from udl.people import grants
    from udl.people.principals import current_principal

    service = UDLService(settings(tmp_path), registry=orch_registry())
    async with service:
        calls: list[object] = []
        original = grants.statements_for

        async def counted(*args: object, **kwargs: object) -> object:
            calls.append(args)
            return await original(*args, **kwargs)  # pyright: ignore[reportArgumentType]

        monkeypatch.setattr(grants, "statements_for", counted)
        token = current_principal.set(OWNER)
        try:
            await service.call("list_downloads", {})
        finally:
            current_principal.reset(token)
        assert len(calls) == 1


def test_touches_needs_an_on_resource_and_anywhere_is_only_whole() -> None:
    from udl.core.operations import Touches
    from udl.people.grants import permitted
    from udl.people.policy import ANYWHERE, Statement

    with pytest.raises(ValueError, match="at least one"):
        Touches(on=())
    statements = (Statement(effect="allow", permissions=("*",), resources=("workspace",)),)
    assert permitted(statements, "orch.read", Touches(on=("workspace",))) is True
    assert permitted(statements, "orch.read", Touches(on=("workspace", ANYWHERE))) is False
    assert permitted(statements, "orch.read", Touches(on=(ANYWHERE,))) is True


def test_the_filtering_lists_declare_filters_itself() -> None:
    from udl.core.operations import OperationRegistry

    operations = OperationRegistry.discover(orch_registry())
    filtering = {
        "list_features",
        "list_tasks",
        "list_questions",
        "list_actions",
        "merge_list",
        "inbox",
        "search",
        "list_agents",
    }
    for operation in operations:
        if operation.name.startswith("orch_") and operation.name[len("orch_") :] in filtering:
            assert operation.hints.filters_itself, operation.name


def test_the_ceiling_does_not_count_a_narrow_permission() -> None:
    from udl.core.operations import Touches
    from udl.people.grants import allowed_anywhere, permitted
    from udl.people.policy import Statement

    own = (Statement(effect="allow", permissions=("orch.write",), resources=("*",)),)
    ceiling = (Statement(effect="allow", permissions=("orch.work",), resources=("*",)),)
    touches = Touches(on=("project:udl",))
    assert permitted(own, "orch.write", touches, narrow="orch.work") is True
    assert permitted(own, "orch.write", touches, ceiling=ceiling, narrow="orch.work") is False
    assert allowed_anywhere(own, "orch.write", narrow="orch.work") is True
    assert allowed_anywhere(own, "orch.write", ceiling=ceiling, narrow="orch.work") is False
