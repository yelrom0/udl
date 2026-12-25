"""
----------
- grants.py -
----------

What a person may do in a workspace and its projects (32.7): the statements for one principal,
read fresh at every call from their membership, project roles and a project's decisions. The
policy engine (`udl.people.policy`) evaluates them; nothing here caches a role. A failing hub
read refuses the call: it never falls back to more.
"""

# System Imports
from collections.abc import Sequence
from typing import Final

# Local Imports
from udl.core.contracts import PermissionService
from udl.core.operations import OperationRegistry
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import NotAllowed
from udl.people.permissions import AREAS, area_of, workspace_statements
from udl.people.policy import EVERY, WORKSPACE, Statement, evaluate
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import Membership
from udl.plugins.apps.base import AppPlugin, AppRecords
from udl.plugins.registry import APPS, PluginRegistry

__all__ = [
    "LOCAL_RUN_HINT",
    "LOCAL_RUN_MESSAGE",
    "allowed_anywhere",
    "local_run_refusal",
    "manageable_areas",
    "needs_permission_check",
    "readable_areas",
    "require_local_run",
    "require_permission",
    "require_permission_anywhere",
    "statements_for",
]

_HUB: Final = "hub"


def _allow(permissions: tuple[str, ...], resources: tuple[str, ...]) -> Statement:
    return Statement(effect="allow", permissions=permissions, resources=resources)


def _workspace_everything() -> Statement:
    """Every workspace and project, but not the hub."""
    return _allow((EVERY,), (WORKSPACE,))


def _everything() -> tuple[Statement, ...]:
    """The server's owner and a hub admin: every workspace and project, and the hub itself."""
    return (_workspace_everything(), _allow((EVERY,), (_HUB,)))


def _without_hub(statements: Sequence[Statement]) -> tuple[Statement, ...]:
    """Statements that speak about the hub are never given to an agent or a chat."""
    return tuple(
        statement
        for statement in statements
        if not any(resource == _HUB for resource in statement.resources)
    )


async def statements_for(
    principal: Principal,
    workspace: str | None,
    *,
    hub: DBManager | None,
    db: DBManager | None,
    registry: PluginRegistry | None = None,
) -> tuple[Statement, ...]:
    """The statements for `principal` in `workspace`, read now.

    The server's owner and a hub admin get everything (the hub itself only for them); a person
    gets their workspace role's statements plus what the apps' records give them. An agent or a
    chat acts for its `on_behalf_of` person when it has one; its role table stays the check for
    what it may call. Any other kind gets nothing.
    """
    if principal.read_only_project is not None:
        from udl.people.policy import Statement

        return (
            Statement(
                effect="allow",
                permissions=("orch.read",),
                resources=(f"project:{principal.read_only_project}",),
            ),
        )
    if principal.kind in (PrincipalKind.AGENT, PrincipalKind.CHAT, PrincipalKind.SYSTEM):
        if principal.on_behalf_of is None:
            return ()
        return _without_hub(
            await statements_for(
                principal.on_behalf_of, workspace, hub=hub, db=db, registry=registry
            )
        )
    if principal.kind is PrincipalKind.OWNER or principal.is_hub_admin:
        return _everything()
    if principal.kind is not PrincipalKind.USER:
        return ()
    if hub is None or db is None or workspace is None:
        return ()
    found = await AppRecords(hub).list(
        Membership, RecordQuery(where={"user": principal.name, "workspace": workspace}, limit=1)
    )
    if not found:
        return ()
    membership = found[0]
    statements: list[Statement] = list(workspace_statements(membership.role.value))
    if registry is not None:
        records = AppRecords(db)
        for info, cls in registry.entries():
            if info.kind != APPS.group:
                continue
            if not issubclass(cls, AppPlugin):
                continue
            statements.extend(await cls.person_statements(records=records, user=principal.name))
    return tuple(statements)


def allowed_anywhere(statements: Sequence[Statement], permission: str) -> bool:
    """Whether `statements` allow `permission` on the workspace or on at least one project they
    mention (the check before a request is validated, so a stranger learns nothing from it)."""
    if evaluate(statements, permission, WORKSPACE).allowed:
        return True
    projects = {
        resource
        for statement in statements
        for resource in statement.resources
        if resource.startswith("project:")
    }
    return any(evaluate(statements, permission, project).allowed for project in projects)


def needs_permission_check(who: Principal | None) -> bool:
    """Whether `who` is held to the policy for an operation: udl's own Python (None) and an agent
    or chat without a person behind it (its role table is the check) pass; every other caller is
    checked, and an unknown kind is refused by `statements_for` giving it nothing."""
    if who is None:
        return False
    if who.read_only_project is not None:
        return True
    return not (who.kind in (PrincipalKind.AGENT, PrincipalKind.CHAT) and who.on_behalf_of is None)


LOCAL_RUN_MESSAGE: Final = (
    "This runs programs on the hub's machine, which only this workspace's owners and admins may do"
)
LOCAL_RUN_HINT: Final = "Run it on one of your devices: on=<device>"


def local_run_refusal(statements: Sequence[Statement] | None) -> NotAllowed | None:
    """The refusal when `statements` do not allow `local.run` on the workspace; None when they
    do or the caller is not held to the policy (`statements` is None)."""
    if statements is None or evaluate(statements, "local.run", WORKSPACE).allowed:
        return None
    return NotAllowed(LOCAL_RUN_MESSAGE, hint=LOCAL_RUN_HINT)


def _areas_allowed(
    statements: Sequence[Statement], registry: OperationRegistry, action: str
) -> list[str]:
    """The catalogue's areas whose `<area>.<action>` permission `statements` allow on the
    workspace (or the hub, for the hub's own area), sorted."""
    areas = set(AREAS)
    areas.update(area_of(op) for op in registry)
    return sorted(
        area
        for area in areas
        if (
            evaluate(statements, f"{area}.{action}", _HUB).allowed
            if area == _HUB
            else allowed_anywhere(statements, f"{area}.{action}")
        )
    )


def readable_areas(statements: Sequence[Statement], registry: OperationRegistry) -> list[str]:
    """The catalogue's areas whose `<area>.read` permission `statements` allow on the
    workspace, sorted: what the shell shows a person in its navigation."""
    return _areas_allowed(statements, registry, "read")


def manageable_areas(statements: Sequence[Statement], registry: OperationRegistry) -> list[str]:
    """The catalogue's areas whose `<area>.admin` permission `statements` allow on the
    workspace (or the hub, for the hub's own area), sorted: the pages a person administers."""
    return _areas_allowed(statements, registry, "admin")


async def require_local_run(service: PermissionService) -> None:
    """Refuse the current caller unless `local.run` is allowed on the workspace: used when a
    caller saves options that would later run a program, name a file or write a folder."""
    who = current_principal.get()
    if who is None or not needs_permission_check(who):
        return
    statements = await statements_for(
        who,
        service.workspace,
        hub=service.hub_db,
        db=service.db,
        registry=service.registry,
    )
    if (refusal := local_run_refusal(statements)) is not None:
        raise refusal


async def require_permission(service: PermissionService, permission: str, resource: str) -> None:
    """Refuse the current caller unless `statements_for` allows `permission` on `resource`."""
    who = current_principal.get()
    if who is None or not needs_permission_check(who):
        return
    statements = await statements_for(
        who,
        service.workspace,
        hub=service.hub_db,
        db=service.db,
        registry=service.registry,
    )
    if not evaluate(statements, permission, resource).allowed:
        raise NotAllowed(
            f"{permission} is needed here",
            hint="Ask a workspace owner or admin for access.",
        )


async def require_permission_anywhere(service: PermissionService, permission: str) -> None:
    """Refuse the current caller unless it holds `permission` on the workspace or a project."""
    who = current_principal.get()
    if who is None or not needs_permission_check(who):
        return
    statements = await statements_for(
        who,
        service.workspace,
        hub=service.hub_db,
        db=service.db,
        registry=service.registry,
    )
    if not allowed_anywhere(statements, permission):
        raise NotAllowed(
            f"{permission} is needed here",
            hint="Ask a workspace owner or admin for access.",
        )
