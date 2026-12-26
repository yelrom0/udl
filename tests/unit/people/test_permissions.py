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
from udl.hub.operations import hub_operations
from udl.people.permissions import (
    BUILT_IN_ROLES,
    MCP_CONNECT,
    NAMED_PERMISSIONS,
    PermissionInfo,
    area_of,
    catalogue,
    connect_refusal_message,
    may_connect,
    project_statements,
    required_permission,
    role_table_lines,
)
from udl.people.policy import NAMED_AREAS, evaluate
from udl.plugins.registry import PluginRegistry

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "permissions_table.txt"


@pytest.fixture(scope="module")
def registry() -> OperationRegistry:
    return OperationRegistry.discover(PluginRegistry.discover(builtin_only=True))


def test_the_built_in_role_table_matches_the_committed_fixture(
    registry: OperationRegistry,
) -> None:
    actual = role_table_lines(registry)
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
        "local.run",
        "mcp.connect",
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
        assert role in {
            "owner",
            "admin",
            "member",
            "guest",
            "agent-worker",
            "agent-supervisor",
            "agent-assigns",
            "agent-answers",
            "agent-reviews",
            "agent-plans",
            "agent-makes-agents",
            "agent-reviewer",
            "automation-basic",
        }
    assert BUILT_IN_ROLES["guest"] == ()


def test_owner_may_do_everything_in_the_workspace_but_is_not_hub_admin() -> None:
    owner = BUILT_IN_ROLES["owner"]

    assert evaluate(owner, "downloads.read", "workspace").allowed
    assert evaluate(owner, "workspace.delete", "workspace").allowed
    assert evaluate(owner, "workspace.owners", "workspace").allowed
    assert evaluate(owner, "orch.write", "project:alpha").allowed
    assert evaluate(owner, "local.run", "workspace").allowed
    assert evaluate(owner, "mcp.connect", "workspace").allowed
    assert not evaluate(owner, "hub.admin", "workspace").allowed


def test_admin_has_admin_but_not_workspace_deletion_owners_or_hub_admin() -> None:
    admin = BUILT_IN_ROLES["admin"]

    assert evaluate(admin, "downloads.admin", "workspace").allowed
    assert evaluate(admin, "decide.answer", "project:alpha").allowed
    assert evaluate(admin, "sessions.read", "workspace").allowed
    assert evaluate(admin, "pages.publish", "workspace").allowed
    assert evaluate(admin, "local.run", "workspace").allowed
    assert evaluate(admin, "mcp.connect", "workspace").allowed
    assert not evaluate(admin, "workspace.delete", "workspace").allowed
    assert not evaluate(admin, "workspace.owners", "workspace").allowed
    assert not evaluate(admin, "hub.admin", "workspace").allowed


def test_member_has_read_write_and_only_what_projects_give() -> None:
    member = BUILT_IN_ROLES["member"]

    assert evaluate(member, "downloads.read", "workspace").allowed
    assert evaluate(member, "downloads.write", "workspace").allowed
    assert evaluate(member, "mcp.connect", "workspace").allowed
    assert not evaluate(member, "local.run", "workspace").allowed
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
    assert not evaluate(guest, "local.run", "workspace").allowed
    assert not evaluate(guest, MCP_CONNECT, "workspace").allowed


@pytest.mark.parametrize("role", ["owner", "admin", "member"])
def test_a_role_that_may_connect_does(role: str) -> None:
    assert may_connect(role)


def test_a_guest_or_no_role_may_not_connect() -> None:
    assert not may_connect("guest")
    assert not may_connect(None)
    assert not may_connect("not-a-role")


def test_a_hub_admin_may_connect_even_as_a_guest() -> None:
    assert may_connect("guest", hub_admin=True)


def test_connect_refusal_message_names_the_workspace_or_all_workspaces() -> None:
    assert "workspace 'acme'" in connect_refusal_message("acme")
    assert "any workspace" in connect_refusal_message()
    assert MCP_CONNECT in connect_refusal_message("acme")
    assert MCP_CONNECT in connect_refusal_message()


def test_project_statements_are_bound_to_one_project() -> None:
    maintainer = project_statements("maintainer", "alpha")
    contributor = project_statements("contributor", "alpha")
    viewer = project_statements("viewer", "alpha")
    guest = project_statements("guest", "alpha")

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

    assert evaluate(guest, "orch.read", "project:alpha").allowed
    assert not evaluate(guest, "orch.write", "project:alpha").allowed
    assert not evaluate(guest, "orch.read", "workspace").allowed
    assert not evaluate(guest, "orch.read", "project:beta").allowed


def test_project_statements_use_the_project_name_as_it_is() -> None:
    statements = project_statements("viewer", "alpha")

    assert evaluate(statements, "orch.read", "project:alpha").allowed
    assert not evaluate(statements, "orch.read", "project:alphab").allowed


def test_project_statements_need_a_project_role() -> None:
    with pytest.raises(ValueError, match="owner"):
        project_statements("owner", "alpha")


def test_the_table_includes_mcp_connect_for_each_role(registry: OperationRegistry) -> None:
    lines = role_table_lines(registry)
    by_role = {
        parts[0]: parts[2:5] for line in lines if (parts := line.split("\t"))[1] == "mcp.connect"
    }

    assert by_role["owner"] == ["mcp.connect", "workspace", "True"]
    assert by_role["admin"] == ["mcp.connect", "workspace", "True"]
    assert by_role["member"] == ["mcp.connect", "workspace", "True"]
    assert by_role["guest"] == ["mcp.connect", "workspace", "False"]
    assert by_role["guest (project demo)"] == ["mcp.connect", "workspace", "False"]


def test_the_table_includes_the_hub_operations_on_the_hub_resource(
    registry: OperationRegistry,
) -> None:
    hub_names = {name for name, op in hub_operations().items() if op.hub_rule == "hub"}
    lines = role_table_lines(registry)
    hub_lines = [line for line in lines if line.split("\t")[1] in hub_names]

    assert hub_lines
    assert all(line.split("\t")[3] == "hub" for line in hub_lines)
    assert all(line.split("\t")[4] == "False" for line in hub_lines)


def test_own_operations_are_allowed_for_every_role_in_the_table(
    registry: OperationRegistry,
) -> None:
    own_names = {name for name, op in hub_operations().items() if op.hub_rule == "own"}
    lines = role_table_lines(registry)
    roles = {line.split("\t")[0] for line in lines}
    own_lines = [line.split("\t") for line in lines if line.split("\t")[1] in own_names]

    assert own_names
    assert {(parts[0], parts[1]) for parts in own_lines} == {
        (role, name) for role in roles for name in own_names
    }
    assert all(parts[3] == "own" for parts in own_lines)
    assert all(parts[4] == "True" for parts in own_lines)


def test_the_table_puts_workspace_people_operations_on_the_workspace(
    registry: OperationRegistry,
) -> None:
    names = {"list_users", "invite_user", "set_membership", "remove_member"}
    lines = [
        line.split("\t") for line in role_table_lines(registry) if line.split("\t")[1] in names
    ]
    by_role = {(parts[0], parts[1]): parts for parts in lines}

    assert by_role[("owner", "list_users")][2:5] == ["people.read", "workspace", "True"]
    assert by_role[("admin", "invite_user")][2:5] == ["people.admin", "workspace", "True"]
    assert by_role[("member", "invite_user")][2:5] == ["people.admin", "workspace", "False"]
    assert by_role[("guest", "list_users")][2:5] == ["people.read", "workspace", "False"]


def test_browser_pairing_operations_are_hub_admins_only(
    registry: OperationRegistry,
) -> None:
    lines = role_table_lines(registry)
    for name in ("pair_browser", "list_browsers", "forget_browser"):
        op = registry.get(name)
        assert required_permission(op) == "hub.admin"
        assert op.hints.resource is not None
        assert op.hints.resource(op.request.model_construct()) == "hub"
        found = [line.split("\t") for line in lines if line.split("\t")[1] == name]
        assert found
        assert all(parts[2] == "hub.admin" for parts in found)
        assert all(parts[3] == "hub" for parts in found)
        assert all(parts[4] == "False" for parts in found)


def test_the_table_shows_projects_the_role_is_in_and_not_in(registry: OperationRegistry) -> None:
    lines = role_table_lines(registry)
    maintainer = {
        (line.split("\t")[1], line.split("\t")[3]): line.split("\t")[4] == "True"
        for line in lines
        if line.startswith("maintainer (project demo)\t")
    }
    assert maintainer[("orch_get_task", "project:demo")]
    assert not maintainer[("orch_get_task", "project:other")]


@pytest.mark.parametrize("role", ["owner", "admin", "member", "guest"])
def test_a_built_in_role_keeps_what_it_may_do_on_the_workspace(
    role: str, registry: OperationRegistry
) -> None:
    """A built-in role that may do an operation on the workspace still may on every resource
    the operation touches (57.3's hierarchy: the workspace covers them all but the hub)."""
    statements = BUILT_IN_ROLES[role]
    for line in role_table_lines(registry):
        line_role, _name, permission, resource, allowed = line.split("\t")
        if line_role.split(" (")[0] != role or resource == "hub":
            continue
        if evaluate(statements, permission, "workspace").allowed:
            assert allowed == "True", line


def test_plugin_areas_use_the_plugins_own_title(registry: OperationRegistry) -> None:
    found = catalogue(registry)

    assert found["orch.read"].title == "Read Orchestrator"
    assert "Orchestrator" in found["orch.read"].summary
    assert found["orch.write"].title == "Change Orchestrator"
    assert found["orch.admin"].title == "Administer Orchestrator"


def test_udl_areas_have_written_sentences(registry: OperationRegistry) -> None:
    found = catalogue(registry)

    assert found["downloads.read"].title == "Read Downloads"
    assert found["downloads.read"].summary == (
        "Download URLs and manage sites, chains and their files."
    )
    assert found["people.admin"].summary == "Manage people, their sign-in and their access."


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


def test_named_areas_are_the_namespaces_of_the_named_permissions() -> None:
    prefixes = {info.name.split(".", 1)[0] for info in NAMED_PERMISSIONS}
    assert prefixes >= NAMED_AREAS
    assert {"orch", "github"} == prefixes - NAMED_AREAS


def test_a_plugin_cannot_use_a_named_permission_area_as_its_namespace() -> None:
    class Request(BaseModel):
        pass

    async def read(service: object, request: Request) -> Request:
        """Read."""
        return request

    op = Operation.of(read, name="read", title="Read").in_namespace("audit", kind="udl.apps")
    with pytest.raises(PluginError, match="audit") as raised:
        catalogue(OperationRegistry([op]))
    assert op.name in str(raised.value)


def test_a_deny_on_one_feature_does_not_hide_its_project_from_may_see() -> None:
    from udl.people.grants import ResourceFilter, allowed_anywhere
    from udl.people.policy import Statement

    allowed = Statement(effect="allow", permissions=("orch.read",), resources=("project:udl",))
    deny = Statement(effect="deny", permissions=("orch.read",), resources=("feature:udl/42",))
    assert allowed_anywhere([allowed, deny], "orch.read")
    assert ResourceFilter((allowed, deny), "orch.read").may_see("project:udl")

    only = Statement(effect="allow", permissions=("orch.read",), resources=("feature:udl/42",))
    same = Statement(effect="deny", permissions=("orch.read",), resources=("feature:udl/42",))
    assert not ResourceFilter((only, same), "orch.read").may_see("project:udl")
    assert not allowed_anywhere([only, same], "orch.read")


def test_allowed_anywhere_finds_what_a_deny_does_not_cover() -> None:
    from udl.people.grants import allowed_anywhere
    from udl.people.policy import Effect, Statement

    def statement(effect: Effect, *resources: str) -> Statement:
        return Statement(effect=effect, permissions=("orch.read",), resources=resources)

    assert allowed_anywhere(
        [statement("allow", "project:*"), statement("deny", "project:secret")], "orch.read"
    )
    assert allowed_anywhere([statement("allow", "host:web*")], "orch.read")
    assert not allowed_anywhere(
        [statement("allow", "feature:udl/42"), statement("deny", "feature:udl/42")], "orch.read"
    )


def test_check_guard_image_has_the_same_roles_as_set_guard() -> None:
    lines = FIXTURE.read_text().splitlines()
    check = [line.split("\t") for line in lines if line.split("\t")[1] == "orch_check_guard_image"]
    setting = [line.split("\t") for line in lines if line.split("\t")[1] == "orch_set_guard"]
    assert check
    assert [(one[0], *one[2:]) for one in check] == [(one[0], *one[2:]) for one in setting]
