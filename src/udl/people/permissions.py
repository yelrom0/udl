"""
----------------
- permissions.py -
----------------

The permission catalogue (32.7-engine): what permissions exist, what each operation needs, and
the built-in roles' statements. The policy engine (`udl.people.policy`) evaluates them.
"""

# System Imports
from collections.abc import Iterable, Mapping, Sequence
from difflib import get_close_matches
from typing import Final

# Package Imports
from pydantic import BaseModel, ConfigDict

# Local Imports
from udl.core.operations import (
    Operation,
    OperationRegistry,
    account_resource,
    host_resource,
)
from udl.errors import ConfigError, NotAllowed, PluginError
from udl.people.policy import (
    EVERY,
    NAMED_AREAS,
    WORKSPACE,
    Decision,
    Statement,
    evaluate,
    evaluate_any,
    matches_permission,
)

__all__ = [
    "AREAS",
    "BUILT_IN_ROLES",
    "MCP_CONNECT",
    "NAMED_PERMISSIONS",
    "PermissionInfo",
    "agent_access_roles",
    "area_of",
    "catalogue",
    "connect_refusal_message",
    "connect_refused",
    "evaluate_for",
    "evaluate_read",
    "may_connect",
    "project_statements",
    "reads_anywhere",
    "required_permission",
    "role_table_lines",
    "validate_role_statements",
    "workspace_statements",
]

AREAS: Final[tuple[str, ...]] = (
    "downloads",
    "events",
    "automations",
    "accounts",
    "ai",
    "hosts",
    "settings",
    "people",
    "hub",
)
"""The areas udl's own operations are in (a plugin's area is its name)."""


class PermissionInfo(BaseModel):
    """A permission in the catalogue, with plain words for a person to read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    """The permission's name (e.g. `orch.write`, `sessions.read`)."""
    title: str
    """A few words naming it."""
    summary: str
    """One plain sentence about what it allows."""


MCP_CONNECT: Final = "mcp.connect"
"""The permission that lets a person connect MCP clients to a workspace."""


def _named(name: str, title: str, summary: str) -> PermissionInfo:
    return PermissionInfo(name=name, title=title, summary=summary)


NAMED_PERMISSIONS: Final[tuple[PermissionInfo, ...]] = (
    _named("decide.answer", "Answer questions", "Answer questions tasks and features ask."),
    _named(
        "decide.assign",
        "Assign work",
        "Assign tasks to agents and reorder or remove them from queues.",
    ),
    _named("decide.merge", "Merge pulls", "Merge a task's pull request."),
    _named("decide.done", "Finish tasks", "Mark a task or promotion done."),
    _named(
        "decide.accept_proposal",
        "Accept proposals",
        "Accept a proposed change to the knowledge base.",
    ),
    _named("decide.grant", "Grant access", "Grant a device or person access."),
    _named("audit.read", "Read the audit log", "See who did what and when."),
    _named("analytics.read", "Read analytics", "See task and agent metrics."),
    _named("pages.publish", "Publish pages", "Make a page visible outside the workspace."),
    _named("sessions.read", "Read sessions", "Read an agent session's transcript."),
    _named("workspace.delete", "Delete a workspace", "Delete a workspace and its data."),
    _named(
        "workspace.owners",
        "Manage workspace owners",
        "Add, remove or change a workspace's owners.",
    ),
    _named("hub.admin", "Administer the hub", "Manage the hub's workspaces and settings."),
    _named(
        "local.run",
        "Use this machine",
        "Run programs and write files on the hub's machine.",
    ),
    _named(
        MCP_CONNECT,
        "Connect MCP clients",
        "Let a program such as Claude Code or claude.ai use a workspace as you.",
    ),
    _named("orch.work", "Do agent work", "Work on its own tasks: notes, pushes and readiness."),
    _named("orch.supervise", "Supervise reports", "Pass up and close its reports' questions."),
    _named("orch.agents", "Make and change agents", "Create, pause, resume and delete agents."),
    _named("orch.assigns", "Assign work to agents", "Assign, reorder and suggest tasks."),
    _named("orch.answers", "Answer agent questions", "Answer questions agents ask."),
    _named("orch.review", "Review reports", "Review a report's work before it is ready."),
    _named("orch.plan", "Plan reports' work", "Create and split tasks for its reports."),
    _named("orch.review_all", "Review every orch operation", "The reviewer's older broad access."),
    _named("github.pull", "Read a pull request", "Read one pull request and its checks."),
)
"""The permissions named beside the areas' own."""

_NAMED_BY_NAME: Final = {info.name: info for info in NAMED_PERMISSIONS}

_AREA_WORDS: Final[dict[str, tuple[str, str]]] = {
    "downloads": ("Downloads", "Download URLs and manage sites, chains and their files."),
    "events": ("Events", "See, emit and replay events on udl's event bus."),
    "automations": ("Automations", "Manage automations, schedules and their runs."),
    "accounts": ("Accounts", "Connect and manage the accounts udl uses."),
    "ai": ("AI providers", "Configure the AI providers udl talks to."),
    "hosts": ("Hosts", "See and manage the machines udl runs commands on."),
    "settings": ("Settings", "See and change udl's settings, plugins and databases."),
    "people": ("People", "Manage people, their sign-in and their access."),
    "hub": ("Hub", "Manage the hub, its workspaces and its settings."),
}
"""Plain words for udl's own areas: a title and one sentence describing each."""

_CORE_MODULE_AREAS: Final[dict[str, str]] = {
    "udl.core.models": "downloads",
    "udl.db.models": "downloads",
    "udl.fetch.models": "downloads",
    "udl.automations.models": "automations",
    "udl.integrations.models": "accounts",
    "udl.hosts.models": "hosts",
    "udl.plugins.ai.models": "ai",
    "udl.plugins.secrets.models": "settings",
    "udl.audit.models": "hub",
}
_EVENT_OPERATIONS: Final = frozenset(
    {"list_event_types", "list_events", "get_event", "emit_event", "replay_event"}
)
_SETTINGS_OPERATIONS: Final = frozenset(
    {
        "list_databases",
        "sync_databases",
        "list_plugins",
        "get_plugin_settings",
        "set_plugin_settings",
        "get_config",
    }
)


def _in_package(module: str, package: str) -> bool:
    """Whether `module` is `package` or one of its submodules."""
    return module == package or module.startswith(f"{package}.")


def area_of(op: Operation) -> str:
    """The area `op` belongs to: its plugin's name, or the module a core operation is in."""
    if op.namespace is not None:
        return op.namespace
    module = op.request.__module__
    if module == "udl.automations.models" and op.name in _EVENT_OPERATIONS:
        return "events"
    if op.name in _SETTINGS_OPERATIONS:
        return "settings"
    if module in _CORE_MODULE_AREAS:
        return _CORE_MODULE_AREAS[module]
    method_module = op.method.__module__
    if _in_package(module, "udl.people") or _in_package(method_module, "udl.people"):
        return "people"
    if _in_package(module, "udl.hub") or _in_package(method_module, "udl.hub"):
        return "hub"
    raise PluginError(
        f"The operation {op.name} is in an unknown area ({module})",
        hint="Put it in a plugin namespace, or add its module to the permission catalogue.",
    )


def required_permission(op: Operation) -> str:
    """The permission `op` needs: its explicit `OperationHints.permission`, else its area's
    `admin` for an admin operation, `read` for a read-only one and `write` otherwise."""
    area = area_of(op)
    if op.hints.permission is not None:
        permission = op.hints.permission
        known = _known_names({area})
        if permission not in known:
            raise PluginError(
                f"The operation {op.name} needs {permission!r}, which is not in the permission "
                "catalogue",
                hint="Add it to the catalogue, or use one of the catalogue's names.",
            )
        return permission
    if op.hints.admin:
        return f"{area}.admin"
    if op.hints.read_only:
        return f"{area}.read"
    return f"{area}.write"


def _known_names(areas: Iterable[str]) -> set[str]:
    names = set(_NAMED_BY_NAME)
    for area in (*AREAS, *areas):
        for action in ("read", "write", "admin"):
            names.add(f"{area}.{action}")
    return names


def _area_permission(
    area: str, action: str, title: str | None = None, summary: str = ""
) -> PermissionInfo:
    name = f"{area}.{action}"
    if name in _NAMED_BY_NAME:
        return _NAMED_BY_NAME[name]
    if area in _AREA_WORDS:
        display, sentence = _AREA_WORDS[area]
    else:
        display = title or area
        sentence = ""
    if action == "read":
        if sentence:
            return _named(name, f"Read {display}", sentence)
        about = f"See what {display} holds."
        return _named(name, f"Read {display}", f"{about} {summary}".strip())
    if action == "write":
        if sentence:
            return _named(name, f"Change {display}", sentence)
        return _named(name, f"Change {display}", f"Change what {display} holds.")
    if sentence:
        return _named(name, f"Administer {display}", sentence)
    return _named(name, f"Administer {display}", f"Change {display}'s settings and administration.")


def catalogue(registry: OperationRegistry) -> dict[str, PermissionInfo]:
    """The permission catalogue: every area's `read`, `write` and `admin`, and the named ones.

    Raises PluginError naming the operation when one needs a permission not in the catalogue, or
    a plugin uses one of the named permission areas as its namespace."""
    ops = list(registry)
    areas: set[str] = set(AREAS)
    for op in ops:
        if op.namespace is not None and op.namespace in NAMED_AREAS:
            raise PluginError(
                f"The operation {op.name} uses the named permission area {op.namespace!r} as "
                "its namespace",
                hint="Rename the plugin so it does not shadow a named permission area.",
            )
        areas.add(area_of(op))
    titles = registry.plugin_titles
    summaries = registry.plugin_summaries
    found: dict[str, PermissionInfo] = {}
    for area in sorted(areas):
        for action in ("read", "write", "admin"):
            info = _area_permission(area, action, titles.get(area), summaries.get(area, ""))
            found[info.name] = info
    for info in NAMED_PERMISSIONS:
        found[info.name] = info
    for op in ops:
        required_permission(op)
        if op.hints.narrow is not None:
            area = area_of(op)
            if op.hints.narrow not in _known_names({area}):
                raise PluginError(
                    f"The operation {op.name} has narrow permission {op.hints.narrow!r}, "
                    "which is not in the permission catalogue",
                    hint="Add it to the catalogue, or use one of the catalogue's names.",
                )
    return found


def _allow(permissions: tuple[str, ...], resources: tuple[str, ...] = (WORKSPACE,)) -> Statement:
    return Statement(effect="allow", permissions=permissions, resources=resources)


BUILT_IN_ROLES: Final[Mapping[str, tuple[Statement, ...]]] = {
    "owner": (_allow((EVERY,)),),
    "admin": (
        _allow(
            (
                "*.read",
                "*.write",
                "*.admin",
                "decide.*",
                "audit.read",
                "analytics.read",
                "pages.publish",
                "sessions.read",
                "local.run",
                "orch.agents",
                MCP_CONNECT,
            )
        ),
    ),
    "member": (_allow(("*.read", "*.write", MCP_CONNECT)),),
    # A guest's access is what its project roles give it; the workspace role alone gives nothing.
    "guest": (),
    # An agent's built-in roles (57.4): its role is one of these; they hold only the narrow
    # permissions and never the workspace, people or hub administration ones.
    "agent-worker": (_allow(("orch.work", "github.pull")),),
    "agent-supervisor": (_allow(("orch.work", "github.pull", "orch.supervise", "orch.agents")),),
    "agent-makes-agents": (_allow(("orch.agents",)),),
    "agent-assigns": (_allow(("orch.assigns",)),),
    "agent-answers": (_allow(("orch.answers",)),),
    "agent-reviews": (_allow(("orch.review",)),),
    "agent-plans": (_allow(("orch.plan",)),),
    "agent-reviewer": (
        _allow(
            (
                "orch.work",
                "orch.supervise",
                "orch.assigns",
                "orch.answers",
                "orch.review",
                "orch.plan",
                "orch.review_all",
            )
        ),
    ),
    # An automation's default access (57.4).
    "automation-basic": (
        _allow(
            (
                "*.read",
                "*.write",
                "decide.answer",
                "decide.assign",
                "decide.merge",
                "decide.done",
                "orch.work",
                "orch.supervise",
                "orch.assigns",
                "orch.answers",
                "orch.review",
                "orch.plan",
                "github.pull",
            )
        ),
    ),
}
"""The built-in workspace roles' statements: only allows (a deny would hold for a stronger
role too)."""

_AGENT_POWER_ROLES: Final[Mapping[str, str]] = {
    "assign": "agent-assigns",
    "answer": "agent-answers",
    "review": "agent-reviews",
    "plan": "agent-plans",
    "agents": "agent-makes-agents",
}
"""The access role for each old manager power."""


def agent_access_roles(role: str | None, powers: Iterable[str] = ()) -> tuple[str, ...]:
    """The built-in access roles an agent of the old `role` (and `powers`) holds (57.4). An
    unknown or empty role gets nothing, never a default role."""
    if role == "implementer":
        return ("agent-worker",)
    if role == "reviewer":
        return ("agent-reviewer",)
    if role == "manager":
        names = ["agent-supervisor"]
        given = set(powers)
        for power, name in _AGENT_POWER_ROLES.items():
            if power in given:
                names.append(name)
        return tuple(names)
    return ()


READ_NARROW: Final = (
    "orch.work",
    "orch.supervise",
    "orch.assigns",
    "orch.answers",
    "orch.review",
    "orch.plan",
    "orch.review_all",
)
"""The narrow permissions that also allow a list filter's `orch.read` check (57.4)."""


def evaluate_for(
    statements: Sequence[Statement], permission: str, narrow: str | None, resource: str
) -> Decision:
    """Evaluate `permission` (and its `narrow` permission, if any) on `resource`: the one
    helper for the service, the catalogue and the role table (57.4)."""
    permissions = (permission,) if narrow is None else (permission, narrow)
    return evaluate_any(statements, permissions, resource)


def evaluate_read(statements: Sequence[Statement], resource: str) -> Decision:
    """Evaluate the `orch.read` filter check, taking any agent narrow permission too."""
    return evaluate_any(statements, ("orch.read", *READ_NARROW), resource)


def reads_anywhere(
    statements: Sequence[Statement], ceiling: Sequence[Statement] | None = None
) -> bool:
    """Whether `statements` (and the ceiling, when there is one) allow the `orch.read` filter
    check on anything at all, taking any agent narrow permission too."""
    from udl.people.grants import allowed_anywhere

    return any(allowed_anywhere(statements, one) for one in ("orch.read", *READ_NARROW)) and (
        ceiling is None
        or any(allowed_anywhere(ceiling, one) for one in ("orch.read", *READ_NARROW))
    )


_STANDALONE_PERMISSIONS: Final = (MCP_CONNECT,)
"""Named permissions with no operation of their own, shown in the role table."""


def workspace_statements(role: str) -> tuple[Statement, ...]:
    """The statements a workspace role gives, or none for a role that is not built in."""
    return BUILT_IN_ROLES.get(role, ())


def may_connect(role: str | None, *, hub_admin: bool = False) -> bool:
    """Whether a person with `role` in a workspace may connect MCP clients to it."""
    if hub_admin:
        return True
    statements = workspace_statements(role or "")
    return evaluate(statements, MCP_CONNECT, WORKSPACE).allowed


def connect_refusal_message(workspace: str | None = None) -> str:
    """The sentence shown when a person may not connect MCP clients to `workspace`, or to any
    workspace when `workspace` is None."""
    where = f"workspace {workspace!r}" if workspace is not None else "any workspace"
    return (
        f"You do not have the {MCP_CONNECT} permission in {where}. "
        "Ask a workspace admin or owner to give it to you."
    )


def connect_refused(workspace: str) -> NotAllowed:
    """The 403 raised at an MCP address when a person may not connect MCP clients there."""
    return NotAllowed(connect_refusal_message(workspace))


def not_a_member(workspace: str, *, hub_admin: bool) -> NotAllowed:
    """The refusal of a person who connects a program to a workspace they are not in, with what
    gets them in: a hub admin can do that themselves."""
    return NotAllowed(
        f"You are not a member of workspace {workspace!r}",
        hint="You are a hub admin: add yourself to it under Settings, Members."
        if hub_admin
        else "Ask a hub admin to add you to it.",
    )


_PROJECT_ROLE_PERMISSIONS: Final[Mapping[str, tuple[str, ...]]] = {
    "guest": ("orch.read",),
    "maintainer": (
        "orch.*",
        "decide.answer",
        "decide.assign",
        "decide.merge",
        "decide.done",
        "decide.accept_proposal",
        "sessions.read",
    ),
    "contributor": ("orch.read", "orch.write"),
    "viewer": ("orch.read",),
}


def project_statements(role: str, project: str) -> tuple[Statement, ...]:
    """The project-bound statements for `role` on exactly `project:<name>`.

    A project role is a function of one project: its statements never cover another project.
    A project's name has no `*` or `/`, so it needs no escaping in the resource.
    """
    permissions = _PROJECT_ROLE_PERMISSIONS.get(role)
    if permissions is None:
        known = ", ".join(sorted(_PROJECT_ROLE_PERMISSIONS))
        raise ValueError(f"{role!r} is not a project role (the project roles: {known})")
    resource = f"project:{project}"
    return (_allow(permissions, (resource,)),)


def validate_role_statements(statements: Sequence[Statement], registry: OperationRegistry) -> None:
    """Refuse a custom role whose permission glob matches nothing in the catalogue: a typo,
    naming the three closest catalogue names."""
    known = sorted(catalogue(registry))
    for statement in statements:
        for pattern in statement.permissions:
            if any(matches_permission(pattern, name, statement.effect) for name in known):
                continue
            closest = get_close_matches(pattern, known, n=3)
            suggestion = (
                f" Did you mean {' or '.join(repr(name) for name in closest)}?" if closest else ""
            )
            raise ConfigError(
                f"{pattern!r} is not a permission in the catalogue.{suggestion}",
                hint="Use a permission from the catalogue, or a glob that matches one.",
            )


def role_table_lines(registry: OperationRegistry) -> list[str]:
    """The built-in roles' permission table, one line per role, operation and resource."""
    from udl.hub.operations import hub_operations

    hub_ops = hub_operations()
    ops = {**{op.name: op for op in registry}, **hub_ops}
    roles = [
        ("owner", BUILT_IN_ROLES["owner"]),
        ("admin", BUILT_IN_ROLES["admin"]),
        ("member", BUILT_IN_ROLES["member"]),
        ("guest", BUILT_IN_ROLES["guest"]),
        ("guest (project demo)", project_statements("guest", "demo")),
        ("maintainer (project demo)", project_statements("maintainer", "demo")),
        ("contributor (project demo)", project_statements("contributor", "demo")),
        ("viewer (project demo)", project_statements("viewer", "demo")),
    ]
    lines: list[str] = []
    for role, statements in roles:
        for name in sorted(ops):
            op = ops[name]
            permission = required_permission(op)
            if op.hub_rule == "hub" or permission == "hub.admin":
                resources = ["hub"]
            elif op.hub_rule == "workspace":
                resources = ["workspace"]
            elif op.hub_rule == "own":
                resources = ["own"]
            elif op.hints.resource is account_resource:
                resources = ["account:github:work"]
            elif op.hints.resource is host_resource:
                resources = ["host:local"]
            elif op.hints.resource is not None:
                resources = ["project:demo", "project:other"]
            else:
                resources = ["workspace"]
            for resource in resources:
                # (An `own` operation is allowed by the hub's `own` rule for every role: it is
                # about the caller's own account, whatever the role's statements say.)
                allowed = (
                    True
                    if op.hub_rule == "own"
                    else evaluate(statements, permission, resource).allowed
                )
                lines.append(f"{role}\t{name}\t{permission}\t{resource}\t{allowed}")
        for permission in _STANDALONE_PERMISSIONS:
            allowed = evaluate(statements, permission, WORKSPACE).allowed
            lines.append(f"{role}\t{permission}\t{permission}\t{WORKSPACE}\t{allowed}")
    return lines
