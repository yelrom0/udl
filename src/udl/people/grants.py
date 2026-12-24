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
from datetime import datetime
from fnmatch import fnmatchcase
from typing import Final

# Local Imports
from udl.core.contracts import PermissionService
from udl.core.operations import OperationRegistry
from udl.db.manager import DBManager
from udl.db.models import utcnow
from udl.db.records import RecordQuery
from udl.errors import NotAllowed
from udl.people.memberships import active_owners
from udl.people.permissions import (
    AREAS,
    BUILT_IN_ROLES,
    area_of,
    workspace_statements,
)
from udl.people.policy import EVERY, WORKSPACE, Statement, evaluate
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import (
    AccessRule,
    CustomRole,
    GroupMember,
    Membership,
    Role,
    RoleBinding,
)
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
    """Statements with the hub taken out of their resources: workspace records never give
    rights on the hub, whoever they are for."""
    kept: list[Statement] = []
    for statement in statements:
        resources = tuple(resource for resource in statement.resources if resource != _HUB)
        if resources == statement.resources:
            kept.append(statement)
        elif resources:
            kept.append(statement.model_copy(update={"resources": resources}))
    return tuple(kept)


def _has_glob(pattern: str) -> bool:
    return any(character in pattern for character in "*?[")


def _intersect_resource(pattern: str, resource: str) -> str | None:
    """A pattern that matches only where both `pattern` and `resource` match (None: nowhere)."""
    if pattern == _HUB or resource == _HUB:
        return _HUB if pattern == _HUB and resource == _HUB else None
    if resource == WORKSPACE:
        return pattern
    if resource == EVERY:
        return pattern
    if pattern == EVERY:
        return resource
    if pattern == WORKSPACE:
        return resource
    if pattern == resource:
        return pattern
    pattern_glob = _has_glob(pattern)
    resource_glob = _has_glob(resource)
    if not pattern_glob and not resource_glob:
        return None
    if not pattern_glob:
        return pattern if fnmatchcase(pattern, resource) else None
    if not resource_glob:
        return resource if fnmatchcase(resource, pattern) else None
    return None


def _restrict_statement(statement: Statement, resource: str) -> Statement | None:
    """`statement` limited to where `resource` also matches; None when nowhere.

    When the overlap of two globs cannot be named, an allow is dropped (safe) while a deny
    keeps the binding's resource: rather too wide than gone."""
    if resource == WORKSPACE and all(pattern != _HUB for pattern in statement.resources):
        return statement
    kept: list[str] = []
    for pattern in statement.resources:
        intersected = _intersect_resource(pattern, resource)
        if intersected is None and statement.effect == "deny":
            intersected = resource
        if intersected is not None and intersected not in kept:
            kept.append(intersected)
    if not kept:
        return None
    limited = tuple(kept)
    if limited == statement.resources:
        return statement
    return statement.model_copy(update={"resources": limited})


async def _subjects_for(hub: DBManager, workspace: str, subject: str) -> tuple[str, ...]:
    """`subject` and the groups it is in, as role-binding/rule subjects."""
    subjects = [subject]
    groups = await AppRecords(hub).list(
        GroupMember, RecordQuery(where={"workspace": workspace, "member": subject})
    )
    subjects.extend(f"group:{group.group}" for group in groups)
    return tuple(subjects)


def _active(expires_at: datetime | None, now: datetime) -> bool:
    return expires_at is None or expires_at > now


async def _custom_statements_for_subjects(
    hub: DBManager,
    workspace: str,
    subjects: Sequence[str],
    now: datetime,
) -> list[Statement]:
    """The statements of the active role bindings and access rules of `subjects`."""
    records = AppRecords(hub)
    bindings: list[RoleBinding] = []
    rules: list[AccessRule] = []
    for subject in subjects:
        found_bindings = await records.list(
            RoleBinding, RecordQuery(where={"workspace": workspace, "subject": subject})
        )
        bindings.extend(binding for binding in found_bindings if _active(binding.expires_at, now))
        found_rules = await records.list(
            AccessRule, RecordQuery(where={"workspace": workspace, "subject": subject})
        )
        rules.extend(rule for rule in found_rules if _active(rule.expires_at, now))
    roles: dict[str, CustomRole] = {}
    for name in {binding.role for binding in bindings if binding.role not in BUILT_IN_ROLES}:
        found = await records.list(
            CustomRole, RecordQuery(where={"workspace": workspace, "name": name}, limit=1)
        )
        if found:
            roles[name] = found[0]
    statements: list[Statement] = []
    for binding in bindings:
        if binding.role in BUILT_IN_ROLES:
            role_statements = BUILT_IN_ROLES[binding.role]
        else:
            role = roles.get(binding.role)
            if role is None:
                continue
            role_statements = tuple(role.statements)
        for statement in role_statements:
            limited = _restrict_statement(statement, binding.resource)
            if limited is not None:
                statements.append(limited)
    for rule in rules:
        statements.append(rule.statement)
    return list(_without_hub(statements))


async def statements_for(
    principal: Principal,
    workspace: str | None,
    *,
    hub: DBManager | None,
    db: DBManager | None,
    registry: PluginRegistry | None = None,
    now: datetime | None = None,
) -> tuple[Statement, ...]:
    """The statements for `principal` in `workspace`, read now.

    The server's owner and a hub admin get everything (the hub itself only for them); a person
    gets their workspace role's statements, what the apps' records give them, and the active
    role bindings and access rules of the person and their groups. A binding's resource limits
    every statement of its role; an expired binding or rule gives nothing. An agent or a chat
    acts for its `on_behalf_of` person when it has one, and an agent's own bindings and rules
    are limited to what its owner may use; its role table stays the check for what it may call.
    The last owner of a workspace is never denied by a rule or a custom role. Any other kind
    gets nothing.
    """
    if principal.kind in (PrincipalKind.AGENT, PrincipalKind.CHAT, PrincipalKind.SYSTEM):
        if principal.on_behalf_of is None:
            return ()
        owner = await statements_for(
            principal.on_behalf_of,
            workspace,
            hub=hub,
            db=db,
            registry=registry,
            now=now,
        )
        if principal.kind is not PrincipalKind.AGENT or hub is None or workspace is None:
            return _without_hub(owner)
        current = now or utcnow()
        subjects = await _subjects_for(hub, workspace, f"agent:{principal.name}")
        own = await _custom_statements_for_subjects(hub, workspace, subjects, current)
        # (57.4 gives an agent what it holds itself. Until then it has all its owner's
        # statements, so its own allows add nothing; its own denies and its groups' denies
        # still count.)
        own_denies = [statement for statement in own if statement.effect == "deny"]
        return _without_hub((*owner, *own_denies))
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
    current = now or utcnow()
    statements: list[Statement] = list(workspace_statements(membership.role.value))
    if registry is not None:
        records = AppRecords(db)
        for info, cls in registry.entries():
            if info.kind != APPS.group:
                continue
            if not issubclass(cls, AppPlugin):
                continue
            statements.extend(await cls.person_statements(records=records, user=principal.name))
    subjects = await _subjects_for(hub, workspace, f"user:{principal.name}")
    statements.extend(await _custom_statements_for_subjects(hub, workspace, subjects, current))
    if membership.role is Role.OWNER:
        owners = await active_owners(hub, workspace)
        if len(owners) == 1 and owners[0].user == principal.name:
            statements = [statement for statement in statements if statement.effect != "deny"]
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
