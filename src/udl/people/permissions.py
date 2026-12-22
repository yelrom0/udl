"""
----------------
- permissions.py -
----------------

The permission catalogue (32.7-engine): what permissions exist, what each operation needs, and
the built-in roles' statements. The policy engine (`udl.people.policy`) evaluates them.
"""

# System Imports
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Final

# Package Imports
from pydantic import BaseModel, ConfigDict

# Local Imports
from udl.core.operations import Operation, OperationRegistry, project_resource
from udl.errors import PluginError
from udl.people.policy import EVERY, WORKSPACE, Decision, Statement, evaluate

if TYPE_CHECKING:
    from udl.plugins.registry import PluginRegistry

__all__ = [
    "AREAS",
    "BUILT_IN_ROLES",
    "NAMED_PERMISSIONS",
    "Decision",
    "PermissionInfo",
    "Statement",
    "area_of",
    "catalogue",
    "evaluate",
    "permission_catalogue",
    "project_resource",
    "project_roles",
    "required_permission",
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
)
"""The permissions named beside the areas' own."""

_NAMED_BY_NAME: Final = {info.name: info for info in NAMED_PERMISSIONS}

_CORE_MODULE_AREAS: Final[dict[str, str]] = {
    "udl.core.models": "downloads",
    "udl.db.models": "downloads",
    "udl.fetch.models": "downloads",
    "udl.automations.models": "automations",
    "udl.integrations.models": "accounts",
    "udl.hosts.models": "hosts",
    "udl.plugins.ai.models": "ai",
    "udl.plugins.secrets.models": "settings",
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
    if module.startswith("udl.people") or method_module.startswith("udl.people"):
        return "people"
    if module.startswith("udl.hub") or method_module.startswith("udl.hub"):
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


def _area_permission(area: str, action: str) -> PermissionInfo:
    name = f"{area}.{action}"
    if name in _NAMED_BY_NAME:
        return _NAMED_BY_NAME[name]
    if action == "read":
        return _named(name, f"Read {area}", f"Read {area} data and settings.")
    if action == "write":
        return _named(name, f"Write {area}", f"Change {area} data and settings.")
    return _named(name, f"Administer {area}", f"Change {area} settings and administration.")


def _operations(
    registry: OperationRegistry | dict[str, Operation] | PluginRegistry | None,
) -> list[Operation]:
    if registry is None:
        from udl.plugins.registry import PluginRegistry as Plugins

        return list(OperationRegistry.discover(Plugins.discover(builtin_only=True)))
    if isinstance(registry, OperationRegistry):
        return list(registry)
    from udl.plugins.registry import PluginRegistry as Plugins

    if isinstance(registry, Plugins):
        return list(OperationRegistry.discover(registry))
    return list(registry.values())


def catalogue(
    registry: OperationRegistry | dict[str, Operation] | PluginRegistry | None = None,
) -> dict[str, PermissionInfo]:
    """The permission catalogue: every area's `read`, `write` and `admin`, and the named ones.

    With no registry, udl's own and built-in plugins' operations are loaded. Raises PluginError
    naming the operation when one needs a permission not in the catalogue."""
    ops = _operations(registry)
    areas: set[str] = set(AREAS)
    for op in ops:
        areas.add(area_of(op))
    found: dict[str, PermissionInfo] = {}
    for area in sorted(areas):
        for action in ("read", "write", "admin"):
            info = _area_permission(area, action)
            found[info.name] = info
    for info in NAMED_PERMISSIONS:
        found[info.name] = info
    for op in ops:
        permission = required_permission(op)
        if permission not in found:
            raise PluginError(
                f"The operation {op.name} needs {permission!r}, which is not in the permission "
                "catalogue",
                hint="Add it to the catalogue, or use one of the catalogue's names.",
            )
    return found


permission_catalogue = catalogue
"""Another name for `catalogue`."""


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
            )
        ),
    ),
    "member": (_allow(("*.read", "*.write")),),
    # A guest's access is what its project roles give it; the workspace role alone gives nothing.
    "guest": (),
}
"""The built-in workspace roles' statements: only allows (a deny would hold for a stronger
role too)."""


def project_roles(project: str) -> Mapping[str, tuple[Statement, ...]]:
    """The project-bound roles for `project`, on `project:<name>` only.

    A project role is a function of one project: its statements never cover another project.
    """
    resource = f"project:{project}"
    return {
        "maintainer": (
            _allow(
                (
                    "orch.*",
                    "decide.answer",
                    "decide.assign",
                    "decide.merge",
                    "decide.done",
                    "decide.accept_proposal",
                    "sessions.read",
                ),
                (resource,),
            ),
        ),
        "contributor": (_allow(("orch.read", "orch.write"), (resource,)),),
        "viewer": (_allow(("orch.read",), (resource,)),),
    }
