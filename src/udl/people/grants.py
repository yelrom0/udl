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
from dataclasses import dataclass
from datetime import datetime
from typing import Final

# Local Imports
from udl.core.contracts import PermissionService
from udl.core.operations import OperationRegistry, Touches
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
from udl.people.policy import (
    ANYWHERE,
    EVERY,
    WORKSPACE,
    Statement,
    evaluate,
    matches_permission,
)
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import (
    AccessRule,
    CustomRole,
    GroupMember,
    Membership,
    Role,
    RoleBinding,
)
from udl.people.resources import HUB, covers, intersect
from udl.plugins.apps.base import AppPlugin, AppRecords
from udl.plugins.registry import APPS, PluginRegistry

__all__ = [
    "LOCAL_RUN_HINT",
    "LOCAL_RUN_MESSAGE",
    "ResourceFilter",
    "allowed_anywhere",
    "local_run_refusal",
    "manageable_areas",
    "needs_permission_check",
    "permitted",
    "readable",
    "readable_areas",
    "readable_for",
    "require_local_run",
    "require_permission",
    "require_permission_anywhere",
    "statements_for",
]


def _allow(permissions: tuple[str, ...], resources: tuple[str, ...]) -> Statement:
    return Statement(effect="allow", permissions=permissions, resources=resources)


def _workspace_everything() -> Statement:
    """Every workspace and project, but not the hub."""
    return _allow((EVERY,), (WORKSPACE,))


def _everything() -> tuple[Statement, ...]:
    """The server's owner and a hub admin: every workspace and project, and the hub itself."""
    return (_workspace_everything(), _allow((EVERY,), (HUB,)))


def _without_hub(statements: Sequence[Statement]) -> tuple[Statement, ...]:
    """Statements with the hub taken out of their resources: workspace records never give
    rights on the hub, whoever they are for."""
    kept: list[Statement] = []
    for statement in statements:
        resources = tuple(resource for resource in statement.resources if resource != HUB)
        if resources == statement.resources:
            kept.append(statement)
        elif resources:
            kept.append(statement.model_copy(update={"resources": resources}))
    return tuple(kept)


def _restrict_statement(statement: Statement, resource: str) -> Statement | None:
    """`statement` limited to where `resource` also matches; None when nowhere."""
    if resource == WORKSPACE and all(pattern != HUB for pattern in statement.resources):
        return statement
    kept: list[str] = []
    for pattern in statement.resources:
        intersected = intersect(pattern, resource)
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


def permitted(statements: Sequence[Statement], permission: str, touches: Touches) -> bool:
    """Whether `statements` allow `permission` on every `on` resource and deny none of
    `beside` (the one check used by the service and by `require_permission`). `ANYWHERE` counts
    only when it is the whole `on`, never as one of several."""
    if not touches.on:
        return False
    if ANYWHERE in touches.on:
        if touches.on != (ANYWHERE,) or touches.beside:
            return False
        return allowed_anywhere(statements, permission)

    def denied(one: str) -> bool:
        decision = evaluate(statements, permission, one)
        return not decision.allowed and decision.by is not None and decision.by.effect == "deny"

    return all(evaluate(statements, permission, one).allowed for one in touches.on) and not any(
        denied(one) for one in touches.beside
    )


def _has_allowed(statements: Sequence[Statement], permission: str, within: str) -> bool:
    """Whether some allow for `permission` overlaps `within` and no single deny covers that
    overlap: the one helper for `allowed_anywhere` and `ResourceFilter.may_see`."""
    for statement in statements:
        if statement.effect != "allow":
            continue
        if not any(
            matches_permission(pattern, permission, "allow") for pattern in statement.permissions
        ):
            continue
        for pattern in statement.resources:
            candidate = intersect(pattern, within)
            if candidate is None:
                continue
            covered = any(
                deny.effect == "deny"
                and any(matches_permission(one, permission, "deny") for one in deny.permissions)
                and any(covers(one, candidate) for one in deny.resources)
                for deny in statements
            )
            if not covered:
                return True
    return False


@dataclass(frozen=True)
class ResourceFilter:
    """What a list may show: the resources the caller may read for one permission (57.3).

    `allows` is the exact check on one resource. `may_see` is for a parent shown in a list
    (a project holding a readable feature, or a feature holding a readable task): the resource
    itself is readable, or something under it is, unless a deny covers it."""

    statements: Sequence[Statement]
    permission: str
    unrestricted: bool = False

    def allows(self, resource: str) -> bool:
        """Whether the caller may read `resource` itself."""
        if self.unrestricted:
            return True
        return evaluate(self.statements, self.permission, resource).allowed

    def may_see(self, resource: str) -> bool:
        """Whether the caller may see `resource` itself or anything under it in a list."""
        if self.allows(resource):
            return True
        if self.unrestricted:
            return True
        return _has_allowed(self.statements, self.permission, resource)


async def readable(
    principal: Principal | None,
    permission: str,
    *,
    service: PermissionService | None = None,
    workspace: str | None = None,
    hub: DBManager | None = None,
    db: DBManager | None = None,
    registry: PluginRegistry | None = None,
    now: datetime | None = None,
) -> ResourceFilter:
    """The resource filter for `principal` reading `permission` (57.3): `service` supplies the
    workspace and its databases when they are not given."""
    if principal is None or not needs_permission_check(principal):
        return ResourceFilter((), permission, unrestricted=True)
    if service is not None:
        workspace = workspace if workspace is not None else service.workspace
        hub = hub if hub is not None else service.hub_db
        db = db if db is not None else service.db
        registry = registry if registry is not None else service.registry
    statements = await statements_for(
        principal,
        workspace if workspace is not None else principal.workspace,
        hub=hub,
        db=db,
        registry=registry,
        now=now,
    )
    return ResourceFilter(statements, permission)


async def readable_for(service: PermissionService, permission: str) -> ResourceFilter:
    """`readable` for the current caller and `service`."""
    return await readable(current_principal.get(), permission, service=service)


def allowed_anywhere(statements: Sequence[Statement], permission: str) -> bool:
    """Whether `statements` allow `permission` somewhere in the workspace: on the workspace, a
    project, a feature, a host or an agent (the check before a request is validated, so a
    stranger learns nothing from it)."""
    return _has_allowed(statements, permission, WORKSPACE)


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
            evaluate(statements, f"{area}.{action}", HUB).allowed
            if area == HUB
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


async def require_permission(
    service: PermissionService, permission: str, resource: str | Sequence[str] | Touches
) -> None:
    """Refuse the current caller unless `statements_for` allows `permission` on every `on`
    resource named (one resource, or several that must all be allowed) and no `beside` resource
    is denied."""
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
    touches: Touches | None
    if isinstance(resource, Touches):
        touches = resource
    elif isinstance(resource, str):
        touches = None if resource == ANYWHERE else Touches(on=(resource,))
    else:
        values = tuple(resource)
        touches = Touches(on=values) if values else None
    allowed = (
        allowed_anywhere(statements, permission)
        if isinstance(resource, str) and resource == ANYWHERE
        else touches is not None and permitted(statements, permission, touches)
    )
    if not allowed:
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
