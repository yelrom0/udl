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
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

# Local Imports
from udl.clock import Clock, SystemClock
from udl.core.contracts import PermissionService
from udl.core.operations import OperationRegistry, Touches
from udl.db.manager import DBManager
from udl.db.models import utcnow
from udl.db.records import RecordQuery
from udl.errors import NotAllowed, OwnerMayNot
from udl.people.memberships import active_owners
from udl.people.permissions import (
    AREAS,
    BUILT_IN_ROLES,
    READ_NARROW,
    area_of,
    evaluate_for,
    evaluate_read,
    workspace_statements,
)
from udl.people.policy import (
    ANYWHERE,
    EVERY,
    WORKSPACE,
    Decision,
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
    User,
    UserStatus,
)
from udl.people.resources import HUB, covers, intersect
from udl.plugins.apps.base import AppPlugin, AppRecords
from udl.plugins.registry import APPS, PluginRegistry

__all__ = [
    "LOCAL_RUN_HINT",
    "LOCAL_RUN_MESSAGE",
    "ResourceFilter",
    "allowed_anywhere",
    "ceiling_for",
    "local_run_refusal",
    "manageable_areas",
    "needs_permission_check",
    "owner_refusal",
    "permitted",
    "readable",
    "readable_areas",
    "readable_for",
    "require_local_run",
    "require_permission",
    "require_permission_anywhere",
    "restrict_statement",
    "role_statements",
    "statements_cache",
    "statements_for",
    "statements_of_subjects",
]


_CACHE_TTL: Final = timedelta(seconds=5)
"""How long one entry in a call's statements cache is good for."""


class _CallCache:
    """What one operation call has already read, by principal and place.

    An object, not a plain dict, because `asyncio.create_task` copies the context: work a call
    starts shares this object. When the call ends it is emptied and marked closed, and a closed
    one is neither read nor filled, so a permission taken away counts from the next read even in
    a task the call left running. An entry also expires after `_CACHE_TTL` (on the service's
    clock), because some calls run for minutes."""

    def __init__(self, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self._statements: dict[tuple[object, ...], tuple[tuple[Statement, ...], datetime]] = {}
        self._ceilings: dict[tuple[object, ...], tuple[tuple[Statement, ...] | None, datetime]] = {}
        self._closed = False

    def _fresh(self, at: datetime) -> bool:
        return self._clock.now() - at < _CACHE_TTL

    def get_statements(self, key: tuple[object, ...]) -> tuple[Statement, ...] | None:
        if self._closed:
            return None
        entry = self._statements.get(key)
        if entry is None:
            return None
        value, at = entry
        if not self._fresh(at):
            del self._statements[key]
            return None
        return value

    def put_statements(self, key: tuple[object, ...], value: tuple[Statement, ...]) -> None:
        if not self._closed:
            self._statements[key] = (value, self._clock.now())

    def get_ceiling(self, key: tuple[object, ...]) -> tuple[bool, tuple[Statement, ...] | None]:
        if self._closed:
            return False, None
        entry = self._ceilings.get(key)
        if entry is None:
            return False, None
        value, at = entry
        if not self._fresh(at):
            del self._ceilings[key]
            return False, None
        return True, value

    def put_ceiling(self, key: tuple[object, ...], value: tuple[Statement, ...] | None) -> None:
        if not self._closed:
            self._ceilings[key] = (value, self._clock.now())

    def close(self) -> None:
        self._closed = True
        self._statements.clear()
        self._ceilings.clear()


_CALL_CACHE: ContextVar[_CallCache | None] = ContextVar("udl_call_cache", default=None)
"""The cache of the operation call running in this context (None outside a call)."""


@contextmanager
def statements_cache(clock: Clock | None = None) -> Generator[None]:
    """Keep what `statements_for` and `ceiling_for` read for one call, on `clock`'s five-second
    entries; the cache is closed and emptied when the call ends."""
    cache = _CallCache(clock)
    token = _CALL_CACHE.set(cache)
    try:
        yield
    finally:
        cache.close()
        _CALL_CACHE.reset(token)


def _cache_key(
    principal: Principal,
    workspace: str | None,
    hub: DBManager | None,
    db: DBManager | None,
    registry: PluginRegistry | None,
    now: datetime | None,
) -> tuple[object, ...]:
    return (
        principal,
        workspace,
        id(hub) if hub is not None else None,
        id(db) if db is not None else None,
        id(registry) if registry is not None else None,
        now,
    )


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


def restrict_statement(statement: Statement, resource: str) -> Statement | None:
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


async def role_statements(
    roles: Sequence[str],
    workspace: str | None,
    *,
    hub: DBManager | None,
    db: DBManager | None,
    now: datetime | None = None,
) -> list[Statement]:
    """The statements of the built-in and the workspace's own roles named in `roles`, with the
    hub taken out; a custom role that is gone gives nothing."""
    statements: list[Statement] = []
    custom_names: list[str] = []
    for name in roles:
        if name in BUILT_IN_ROLES:
            statements.extend(BUILT_IN_ROLES[name])
        elif name not in custom_names:
            custom_names.append(name)
    store = hub if hub is not None else db
    if custom_names and store is not None and workspace is not None:
        found = await AppRecords(store).list(
            CustomRole,
            RecordQuery(where={"workspace": workspace}, among={"name": frozenset(custom_names)}),
        )
        by_name = {role.name: role for role in found}
        for name in custom_names:
            role = by_name.get(name)
            if role is not None:
                statements.extend(role.statements)
    return list(_without_hub(statements))


async def statements_of_subjects(
    store: DBManager,
    workspace: str,
    subjects: Sequence[str],
    now: datetime,
) -> list[Statement]:
    """The active statements of the role bindings and access rules of `subjects`, read in one
    query per record kind."""
    records = AppRecords(store)
    wanted = frozenset(subjects)
    bindings = [
        binding
        for binding in await records.list(
            RoleBinding,
            RecordQuery(where={"workspace": workspace}, among={"subject": wanted}),
        )
        if _active(binding.expires_at, now)
    ]
    rules = [
        rule
        for rule in await records.list(
            AccessRule,
            RecordQuery(where={"workspace": workspace}, among={"subject": wanted}),
        )
        if _active(rule.expires_at, now)
    ]
    role_names = sorted(
        {binding.role for binding in bindings if binding.role not in BUILT_IN_ROLES}
    )
    roles: dict[str, CustomRole] = {}
    if role_names:
        found = await records.list(
            CustomRole,
            RecordQuery(where={"workspace": workspace}, among={"name": frozenset(role_names)}),
        )
        roles = {role.name: role for role in found}
    statements: list[Statement] = []
    for binding in bindings:
        if binding.role in BUILT_IN_ROLES:
            role_statements_list: Sequence[Statement] = BUILT_IN_ROLES[binding.role]
        else:
            role = roles.get(binding.role)
            if role is None:
                continue
            role_statements_list = role.statements
        for statement in role_statements_list:
            limited = restrict_statement(statement, binding.resource)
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
    """The statements for `principal` in `workspace`, read now (or handed on from what the
    current operation call has already read).

    The server's owner and a hub admin get everything (the hub itself only for them); a person
    gets their workspace role's statements, what the apps' records give them, and the active
    role bindings and access rules of the person and their groups. A binding's resource limits
    every statement of its role; an expired binding or rule gives nothing. An agent or a chat
    acts for its `on_behalf_of` person when it has one, and an agent's own bindings and rules
    are limited to what its owner may use; its role table stays the check for what it may call.
    The last owner of a workspace is never denied by a rule or a custom role. Any other kind
    gets nothing.
    """
    cache = _CALL_CACHE.get()
    key = _cache_key(principal, workspace, hub, db, registry, now)
    if cache is not None:
        cached = cache.get_statements(key)
        if cached is not None:
            return cached
    found = await _statements_for(principal, workspace, hub=hub, db=db, registry=registry, now=now)
    if cache is not None:
        cache.put_statements(key, found)
    return found


async def _statements_for(
    principal: Principal,
    workspace: str | None,
    *,
    hub: DBManager | None,
    db: DBManager | None,
    registry: PluginRegistry | None = None,
    now: datetime | None = None,
) -> tuple[Statement, ...]:
    if principal.read_only_project is not None:
        from udl.people.policy import Statement

        return (
            Statement(
                effect="allow",
                permissions=("orch.read",),
                resources=(f"project:{principal.read_only_project}",),
            ),
        )
    if principal.kind is PrincipalKind.AGENT:
        # (57.4: what an agent holds itself: its access roles and the custom roles, bindings and
        # rules of `agent:<name>` and its groups. Its owner's ceiling is checked beside this.)
        from udl.people.permissions import agent_access_roles

        roles = (
            principal.roles if principal.roles is not None else agent_access_roles(principal.role)
        )
        own_statements = await role_statements(roles, workspace, hub=hub, db=db, now=now)
        store = hub if hub is not None else db
        if store is not None and workspace is not None:
            current = now or utcnow()
            subjects = await _subjects_for(store, workspace, f"agent:{principal.name}")
            own_statements.extend(await statements_of_subjects(store, workspace, subjects, current))
        return tuple(own_statements)
    if principal.kind is PrincipalKind.CHAT:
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
        return _without_hub(owner)
    if principal.kind is PrincipalKind.SYSTEM:
        if principal.roles is not None:
            return tuple(await role_statements(principal.roles, workspace, hub=hub, db=db, now=now))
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
        return _without_hub(owner)
    if principal.kind is PrincipalKind.OWNER and principal.roles is not None:
        # (an automation saved by the server's key: the owner's rights, under its access roles)
        return tuple(await role_statements(principal.roles, workspace, hub=hub, db=db, now=now))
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
    statements.extend(await statements_of_subjects(hub, workspace, subjects, current))
    if membership.role is Role.OWNER:
        owners = await active_owners(hub, workspace)
        if len(owners) == 1 and owners[0].user == principal.name:
            statements = [statement for statement in statements if statement.effect != "deny"]
    return tuple(statements)


def _decision(
    statements: Sequence[Statement], permission: str, narrow: str | None, resource: str
) -> Decision:
    if permission == "orch.read" and narrow is None:
        return evaluate_read(statements, resource)
    return evaluate_for(statements, permission, narrow, resource)


def _permitted_by(
    statements: Sequence[Statement],
    permission: str,
    touches: Touches,
    narrow: str | None = None,
) -> bool:
    """Whether `statements` alone allow `permission` (or its `narrow` permission) on
    `touches`."""
    if not touches.on:
        return False
    if ANYWHERE in touches.on:
        if touches.on != (ANYWHERE,) or touches.beside:
            return False
        return allowed_anywhere(statements, permission, narrow=narrow)

    def denied(one: str) -> bool:
        decision = _decision(statements, permission, narrow, one)
        return not decision.allowed and decision.by is not None and decision.by.effect == "deny"

    return all(
        _decision(statements, permission, narrow, one).allowed for one in touches.on
    ) and not any(denied(one) for one in touches.beside)


def permitted(
    statements: Sequence[Statement],
    permission: str,
    touches: Touches,
    ceiling: Sequence[Statement] | None = None,
    narrow: str | None = None,
) -> bool:
    """Whether `statements` allow `permission` on every `on` resource and deny none of
    `beside` (the one check used by the service and by `require_permission`), and the ceiling
    (the owner's statements, when there is one) allows it too. `ANYWHERE` counts only when it is
    the whole `on`, never as one of several."""
    if not _permitted_by(statements, permission, touches, narrow):
        return False
    return ceiling is None or _permitted_by(ceiling, permission, touches, None)


def owner_refusal(who: Principal, permission: str, statements: Sequence[Statement]) -> OwnerMayNot:
    """The refusal for an agent or automation whose own statements allow it but whose owner's
    do not (57.4)."""
    return OwnerMayNot(
        f"`{who.name}` may, but its owner may not use {permission}",
        hint="Its owner's rights are the ceiling: ask the owner for access, or have it do this.",
    )


def _names(permission: str, narrow: str | None) -> tuple[str, ...]:
    if narrow is not None:
        return (permission, narrow)
    if permission == "orch.read":
        return ("orch.read", *READ_NARROW)
    return (permission,)


def _has_allowed(
    statements: Sequence[Statement],
    permission: str,
    within: str,
    narrow: str | None = None,
) -> bool:
    """Whether some allow for `permission` (or its `narrow` permission) overlaps `within` and
    no single deny covers that overlap: the one helper for `allowed_anywhere` and
    `ResourceFilter.may_see`."""
    names = _names(permission, narrow)
    for statement in statements:
        if statement.effect != "allow":
            continue
        if not any(
            matches_permission(pattern, name, "allow")
            for pattern in statement.permissions
            for name in names
        ):
            continue
        for pattern in statement.resources:
            candidate = intersect(pattern, within)
            if candidate is None:
                continue
            covered = any(
                deny.effect == "deny"
                and any(
                    matches_permission(one, name, "deny")
                    for one in deny.permissions
                    for name in names
                )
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
    ceiling: Sequence[Statement] | None = None

    def allows(self, resource: str) -> bool:
        """Whether the caller may read `resource` itself."""
        if self.unrestricted:
            return True
        if not _decision(self.statements, self.permission, None, resource).allowed:
            return False
        return (
            self.ceiling is None or _decision(self.ceiling, self.permission, None, resource).allowed
        )

    def may_see(self, resource: str) -> bool:
        """Whether the caller may see `resource` itself or anything under it in a list."""
        if self.allows(resource):
            return True
        if not _has_allowed(self.statements, self.permission, resource):
            return False
        return self.ceiling is None or _has_allowed(self.ceiling, self.permission, resource)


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
    where = workspace if workspace is not None else principal.workspace
    statements = await statements_for(
        principal,
        where,
        hub=hub,
        db=db,
        registry=registry,
        now=now,
    )
    ceiling = await ceiling_for(
        principal,
        where,
        hub=hub,
        db=db,
        registry=registry,
        now=now,
    )
    return ResourceFilter(statements, permission, ceiling=ceiling)


async def ceiling_for(
    principal: Principal,
    workspace: str | None,
    *,
    hub: DBManager | None,
    db: DBManager | None,
    registry: PluginRegistry | None = None,
    now: datetime | None = None,
) -> tuple[Statement, ...] | None:
    """The ceiling an agent or automation is held under (57.4): its owner's statements now, or
    None when the caller has no owner (or is not an agent or automation)."""
    cache = _CALL_CACHE.get()
    key = _cache_key(principal, workspace, hub, db, registry, now)
    if cache is not None:
        hit, cached = cache.get_ceiling(key)
        if hit:
            return cached
    found_ceiling: tuple[Statement, ...] | None
    if principal.read_only_project is not None:
        if principal.on_behalf_of is None:
            found_ceiling = ()
        else:
            owner = principal.on_behalf_of
            if owner.kind is PrincipalKind.USER and hub is not None:
                found = await hub.list_records(
                    User, RecordQuery(where={"handle": owner.name}, limit=1)
                )
                if not found or found[0].status is not UserStatus.ACTIVE:
                    found_ceiling = ()
                else:
                    found_ceiling = await statements_for(
                        owner, workspace, hub=hub, db=db, registry=registry, now=now
                    )
            else:
                found_ceiling = await statements_for(
                    owner, workspace, hub=hub, db=db, registry=registry, now=now
                )
    elif (
        principal.kind not in (PrincipalKind.AGENT, PrincipalKind.SYSTEM)
        or principal.on_behalf_of is None
    ):
        found_ceiling = None
    else:
        owner = principal.on_behalf_of
        if owner.kind is PrincipalKind.USER and hub is not None:
            # (32.8: an owner who is disabled or gone is refused, also mid-task.)
            found = await hub.list_records(User, RecordQuery(where={"handle": owner.name}, limit=1))
            if not found or found[0].status is not UserStatus.ACTIVE:
                found_ceiling = ()
            else:
                found_ceiling = await statements_for(
                    principal.on_behalf_of,
                    workspace,
                    hub=hub,
                    db=db,
                    registry=registry,
                    now=now,
                )
        else:
            found_ceiling = await statements_for(
                principal.on_behalf_of,
                workspace,
                hub=hub,
                db=db,
                registry=registry,
                now=now,
            )
    if cache is not None:
        cache.put_ceiling(key, found_ceiling)
    return found_ceiling


async def readable_for(service: PermissionService, permission: str) -> ResourceFilter:
    """`readable` for the current caller and `service`."""
    return await readable(current_principal.get(), permission, service=service)


def allowed_anywhere(
    statements: Sequence[Statement],
    permission: str,
    ceiling: Sequence[Statement] | None = None,
    narrow: str | None = None,
) -> bool:
    """Whether `statements` (and the ceiling, when there is one) allow `permission` somewhere in
    the workspace: on the workspace, a project, a feature, a host or an agent (the check before
    a request is validated, so a stranger learns nothing from it)."""
    if not _has_allowed(statements, permission, WORKSPACE, narrow):
        return False
    return ceiling is None or _has_allowed(ceiling, permission, WORKSPACE, None)


def needs_permission_check(who: Principal | None) -> bool:
    """Whether `who` is held to the policy for an operation: udl's own Python (None) and a chat
    without a person behind it pass; every other caller is checked. An agent always is, by its
    own statements and its owner's ceiling: without a role it has none and may do nothing. An
    unknown kind gets nothing from `statements_for`."""
    if who is None:
        return False
    if who.read_only_project is not None:
        return True
    return not (who.kind is PrincipalKind.CHAT and who.on_behalf_of is None)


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
    service: PermissionService,
    permission: str,
    resource: str | Sequence[str] | Touches,
    *,
    narrow: str | None = None,
) -> None:
    """Refuse the current caller unless `statements_for` allows `permission` on every `on`
    resource named (one resource, or several that must all be allowed) and no `beside` resource
    is denied."""
    who = current_principal.get()
    if who is None or not needs_permission_check(who):
        return
    if not who.is_agent:
        narrow = None
    statements = await statements_for(
        who,
        service.workspace,
        hub=service.hub_db,
        db=service.db,
        registry=service.registry,
    )
    ceiling = await ceiling_for(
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
    if isinstance(resource, str) and resource == ANYWHERE:
        own_ok = allowed_anywhere(statements, permission, narrow=narrow)
        ceiling_ok = ceiling is None or allowed_anywhere(ceiling, permission)
    else:
        own_ok = touches is not None and permitted(statements, permission, touches, narrow=narrow)
        ceiling_ok = ceiling is None or (
            touches is not None and permitted(ceiling, permission, touches)
        )
    if not own_ok:
        if who.is_agent:
            raise NotAllowed(
                f"agent `{who.name}` may not use {permission}",
                hint="An agent's access roles decide which operations it may call.",
            )
        raise NotAllowed(
            f"{permission} is needed here",
            hint="Ask a workspace owner or admin for access.",
        )
    if not ceiling_ok:
        raise owner_refusal(who, permission, statements)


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
    ceiling = await ceiling_for(
        who,
        service.workspace,
        hub=service.hub_db,
        db=service.db,
        registry=service.registry,
    )
    if not allowed_anywhere(statements, permission):
        if who.is_agent:
            raise NotAllowed(
                f"agent `{who.name}` may not use {permission}",
                hint="An agent's access roles decide which operations it may call.",
            )
        raise NotAllowed(
            f"{permission} is needed here",
            hint="Ask a workspace owner or admin for access.",
        )
    if ceiling is not None and not allowed_anywhere(ceiling, permission):
        raise owner_refusal(who, permission, statements)
