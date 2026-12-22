"""
---------------------
- test_permissions.py -
---------------------

The permission catalogue and built-in roles (32.7-engine): every operation's permission, the
committed role table fixture, resource hints, and the policy engine's properties.
"""

# System Imports
import difflib
from pathlib import Path

# Package Imports
import pytest
from pydantic import BaseModel

# Local Imports
from udl.core.operations import Operation, OperationHints, OperationRegistry, project_resource
from udl.errors import PluginError
from udl.people.permissions import (
    BUILT_IN_ROLES,
    PermissionInfo,
    area_of,
    catalogue,
    project_roles,
    required_permission,
)
from udl.people.policy import evaluate
from udl.plugins.registry import PluginRegistry

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "permissions_table.txt"


@pytest.fixture(scope="module")
def registry() -> OperationRegistry:
    return OperationRegistry.discover(PluginRegistry.discover(builtin_only=True))


def table_lines(registry: OperationRegistry) -> list[str]:
    lines: list[str] = []
    roles = {**BUILT_IN_ROLES, **project_roles("demo")}
    for role, statements in roles.items():
        for op in sorted(registry, key=lambda one: one.name):
            permission = required_permission(op)
            resource = "project:demo" if op.hints.resource is not None else "workspace"
            allowed = evaluate(statements, permission, resource).allowed
            lines.append(f"{role}\t{op.name}\t{permission}\t{resource}\t{allowed}")
    return lines


def test_the_built_in_role_table_matches_the_committed_fixture(
    registry: OperationRegistry,
) -> None:
    actual = table_lines(registry)
    expected = FIXTURE.read_text().splitlines()
    if actual != expected:
        diff = "\n".join(
            difflib.unified_diff(expected, actual, fromfile="fixture", tofile="actual", lineterm="")
        )
        pytest.fail(
            "The permission table changed. Read the diff, then regenerate with "
            f"`uv run python scripts/permissions_table.py`:\n{diff}"
        )


def test_every_operation_has_exactly_one_permission_in_the_catalogue(
    registry: OperationRegistry,
) -> None:
    found = catalogue(registry)

    for op in registry:
        permission = required_permission(op)
        assert permission in found, op.name
        info = found[permission]
        assert isinstance(info, PermissionInfo)
        assert info.name == permission
        assert info.title
        assert info.summary


def test_the_catalogue_has_the_named_and_area_permissions(registry: OperationRegistry) -> None:
    found = catalogue(registry)

    for name in (
        "downloads.read",
        "downloads.write",
        "downloads.admin",
        "events.read",
        "automations.admin",
        "accounts.read",
        "ai.read",
        "hosts.read",
        "settings.read",
        "orch.read",
        "github.read",
        "decide.answer",
        "decide.assign",
        "decide.merge",
        "decide.done",
        "decide.accept_proposal",
        "decide.grant",
        "audit.read",
        "analytics.read",
        "pages.publish",
        "sessions.read",
        "workspace.delete",
        "workspace.owners",
        "hub.admin",
    ):
        assert name in found, name
        assert found[name].title
        assert found[name].summary


def test_an_unknown_permission_fails_at_start_up_with_the_operation_name() -> None:
    class Request(BaseModel):
        pass

    async def broken(service: object, request: Request) -> Request:
        """A broken operation."""
        return request

    op = Operation.of(
        broken,
        name="broken",
        title="Broken",
        hints=OperationHints(permission="bogus.permission"),
    ).in_namespace("gizmo", kind="udl.apps")

    with pytest.raises(PluginError, match="broken") as raised:
        catalogue(OperationRegistry([op]))
    assert "bogus.permission" in str(raised.value)
    with pytest.raises(PluginError, match="broken"):
        required_permission(op)


def test_resource_is_set_on_every_operation_whose_request_has_a_project(
    registry: OperationRegistry,
) -> None:
    for op in registry:
        if "project" not in op.request.model_fields:
            continue
        assert op.hints.resource is not None, op.name
        with_project = op.request.model_construct(project="demo")
        assert op.hints.resource(with_project) == "project:demo", op.name
        without = op.request.model_construct(project=None)
        assert op.hints.resource(without) == "workspace", op.name


def test_project_resource_returns_workspace_when_there_is_no_project() -> None:
    class Plain(BaseModel):
        pass

    class Named(BaseModel):
        project: str | None = None

    assert project_resource(Plain()) == "workspace"
    assert project_resource(Named()) == "workspace"
    assert project_resource(Named(project=None)) == "workspace"
    assert project_resource(Named(project="acme")) == "project:acme"


def test_required_permission_follows_the_area_and_hints(registry: OperationRegistry) -> None:
    assert required_permission(registry.get("download")) == "downloads.write"
    assert required_permission(registry.get("list_downloads")) == "downloads.read"
    assert required_permission(registry.get("sync_databases")) == "settings.admin"
    assert required_permission(registry.get("list_events")) == "events.read"
    assert required_permission(registry.get("set_schedule")) == "automations.admin"
    assert required_permission(registry.get("list_accounts")) == "accounts.read"
    assert required_permission(registry.get("list_ai_providers")) == "ai.read"
    assert required_permission(registry.get("list_hosts")) == "hosts.read"
    assert required_permission(registry.get("get_config")) == "settings.read"
    assert required_permission(registry.get("orch_get_session")) == "sessions.read"
    assert required_permission(registry.get("orch_answer")) == "decide.answer"
    assert required_permission(registry.get("orch_assign")) == "decide.assign"
    assert required_permission(registry.get("orch_merge")) == "decide.merge"
    assert required_permission(registry.get("orch_move_task")) == "orch.write"
    assert required_permission(registry.get("orch_chat_permission")) == "decide.answer"
    assert required_permission(registry.get("github_open_pull")) == "github.write"
    assert required_permission(registry.get("github_merge_pull")) == "github.admin"
    assert area_of(registry.get("fetch_pages")) == "downloads"


def test_required_permission_without_an_explicit_one_uses_admin_read_or_write() -> None:
    class Request(BaseModel):
        pass

    async def plain(service: object, request: Request) -> Request:
        """Plain."""
        return request

    def make(hints: OperationHints) -> Operation:
        return Operation.of(plain, name="do", title="Do", hints=hints).in_namespace(
            "gizmo", kind="udl.apps"
        )

    assert required_permission(make(OperationHints())) == "gizmo.write"
    assert required_permission(make(OperationHints(read_only=True))) == "gizmo.read"
    assert required_permission(make(OperationHints(admin=True))) == "gizmo.admin"
    assert required_permission(make(OperationHints(admin=True, read_only=True))) == "gizmo.admin"
    assert required_permission(make(OperationHints(permission="sessions.read"))) == "sessions.read"


def test_built_in_roles_only_allow_never_deny() -> None:
    for role, statements in BUILT_IN_ROLES.items():
        assert all(statement.effect == "allow" for statement in statements), role
        assert role in {"owner", "admin", "member", "guest"}
    assert BUILT_IN_ROLES["guest"] == ()


def test_owner_may_do_everything_in_the_workspace_but_is_not_hub_admin() -> None:
    owner = BUILT_IN_ROLES["owner"]

    assert evaluate(owner, "downloads.read", "workspace").allowed
    assert evaluate(owner, "workspace.delete", "workspace").allowed
    assert evaluate(owner, "workspace.owners", "workspace").allowed
    assert evaluate(owner, "orch.write", "project:alpha").allowed
    assert not evaluate(owner, "hub.admin", "workspace").allowed


def test_admin_has_admin_but_not_workspace_deletion_owners_or_hub_admin() -> None:
    admin = BUILT_IN_ROLES["admin"]

    assert evaluate(admin, "downloads.admin", "workspace").allowed
    assert evaluate(admin, "decide.answer", "project:alpha").allowed
    assert evaluate(admin, "sessions.read", "workspace").allowed
    assert evaluate(admin, "pages.publish", "workspace").allowed
    assert not evaluate(admin, "workspace.delete", "workspace").allowed
    assert not evaluate(admin, "workspace.owners", "workspace").allowed
    assert not evaluate(admin, "hub.admin", "workspace").allowed


def test_member_has_read_write_and_only_what_projects_give() -> None:
    member = BUILT_IN_ROLES["member"]

    assert evaluate(member, "downloads.read", "workspace").allowed
    assert evaluate(member, "downloads.write", "workspace").allowed
    assert not evaluate(member, "downloads.admin", "workspace").allowed
    assert not evaluate(member, "orch.admin", "workspace").allowed
    assert not evaluate(member, "decide.answer", "project:alpha").allowed
    assert not evaluate(member, "sessions.read", "project:alpha").allowed
    assert not evaluate(member, "audit.read", "project:alpha").allowed
    assert not evaluate(member, "analytics.read", "project:alpha").allowed


def test_guest_alone_gets_nothing() -> None:
    guest = BUILT_IN_ROLES["guest"]

    assert not evaluate(guest, "orch.read", "project:alpha").allowed
    assert not evaluate(guest, "orch.read", "workspace").allowed
    assert not evaluate(guest, "downloads.read", "workspace").allowed


def test_project_roles_are_a_function_of_one_project() -> None:
    alpha = project_roles("alpha")
    maintainer = alpha["maintainer"]
    contributor = alpha["contributor"]
    viewer = alpha["viewer"]

    assert evaluate(maintainer, "orch.write", "project:alpha").allowed
    assert evaluate(maintainer, "decide.answer", "project:alpha").allowed
    assert evaluate(maintainer, "sessions.read", "project:alpha").allowed
    assert not evaluate(maintainer, "decide.grant", "project:alpha").allowed
    assert not evaluate(maintainer, "orch.write", "workspace").allowed
    assert not evaluate(maintainer, "orch.write", "project:beta").allowed

    assert evaluate(contributor, "orch.read", "project:alpha").allowed
    assert evaluate(contributor, "orch.write", "project:alpha").allowed
    assert not evaluate(contributor, "sessions.read", "project:alpha").allowed
    assert not evaluate(contributor, "decide.answer", "project:alpha").allowed
    assert not evaluate(contributor, "orch.read", "project:beta").allowed

    assert evaluate(viewer, "orch.read", "project:alpha").allowed
    assert not evaluate(viewer, "orch.write", "project:alpha").allowed
    assert not evaluate(viewer, "orch.read", "workspace").allowed
    assert not evaluate(viewer, "orch.read", "project:beta").allowed


def test_project_roles_are_the_three_project_roles() -> None:
    assert set(project_roles("alpha")) == {"maintainer", "contributor", "viewer"}


def test_an_operation_without_a_known_area_fails_at_start_up() -> None:
    class Request(BaseModel):
        pass

    async def stray(service: object, request: Request) -> Request:
        """Stray."""
        return request

    op = Operation.of(stray, name="stray", title="Stray")
    with pytest.raises(PluginError, match="stray") as raised:
        area_of(op)
    assert "area" in str(raised.value).lower()
