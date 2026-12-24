"""
-----------
- roles.py -
-----------

A workspace's own roles, role bindings and access rules (57.2): the records behind
`Roles`, and the check that nobody gives what they do not have.
"""

# System Imports
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Final
from uuid import UUID, uuid4

# Package Imports
from pydantic import ValidationError

# Local Imports
from udl.core.contracts import PermissionService
from udl.core.operations import OperationRegistry
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import ConfigError, DoesNotExist, NotAllowed
from udl.people.grants import statements_for
from udl.people.permissions import (
    BUILT_IN_ROLES,
    catalogue,
    validate_role_statements,
)
from udl.people.policy import EVERY, WORKSPACE, Statement, matches_permission
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import (
    AccessRule,
    CustomRole,
    Group,
    Membership,
    Role,
    RoleBinding,
    RoleName,
    RoleSubject,
)

if TYPE_CHECKING:
    from udl.automations.bus import EventBus

__all__ = [
    "RoleView",
    "Roles",
    "effective_allows",
    "ensure_may_give",
    "publish_access_changed",
]

_HUB: Final = "hub"
_BUILT_IN_ORDER: Final = ("owner", "admin", "member", "guest")
_BUILT_IN_TITLES: Final[Mapping[str, str]] = {
    "owner": "Owner",
    "admin": "Admin",
    "member": "Member",
    "guest": "Guest",
}
_BUILT_IN_DESCRIPTIONS: Final[Mapping[str, str]] = {
    "owner": "Everything in the workspace, including managing its people.",
    "admin": "Everything in the workspace except owning it.",
    "member": "Use the workspace's work: read and change its contents.",
    "guest": "Read only, and use what is shared with them.",
}


@dataclass(frozen=True)
class RoleView:
    """A role as the API shows it."""

    name: str
    title: str
    description: str
    built_in: bool
    statements: list[Statement]


def _has_glob(pattern: str) -> bool:
    return any(character in pattern for character in "*?[")


def _resource_matches(pattern: str, resource: str) -> bool:
    """Whether a resource pattern matches a concrete resource (as the policy engine does)."""
    if resource == _HUB:
        return pattern == _HUB
    if pattern == EVERY:
        return True
    if resource == WORKSPACE:
        return fnmatchcase(WORKSPACE, pattern)
    if resource.startswith("project:"):
        return pattern == WORKSPACE or fnmatchcase(resource, pattern)
    return fnmatchcase(resource, pattern)


def _prefix(pattern: str) -> str:
    for index, character in enumerate(pattern):
        if character in "*?[":
            return pattern[:index]
    return pattern


def _covers_resource(saver: str, given: str) -> bool:
    """Whether every resource `given` matches is also matched by `saver` (the saver's own allow
    covers the resource pattern being given as a whole)."""
    if given == _HUB:
        return saver == _HUB
    if saver == _HUB:
        return False
    if saver == EVERY:
        return True
    if given == EVERY:
        return False
    if given == WORKSPACE:
        return saver == WORKSPACE
    if saver == WORKSPACE:
        return given.startswith("project:")
    if not _has_glob(given):
        return _resource_matches(saver, given)
    if not _has_glob(saver):
        return False
    if saver == given:
        return True
    if _has_glob(saver[:-1]) or not saver.endswith("*"):
        return False
    # (saver is a simple prefix glob: it covers `given` when everything `given` can match starts
    # with saver's prefix.)
    return given.startswith(saver[:-1])


def _resource_overlap(first: str, second: str) -> bool:
    """Whether two resource patterns match at least one common resource."""
    if first == _HUB or second == _HUB:
        return first == _HUB and second == _HUB
    if first == EVERY or second == EVERY:
        return True
    first_glob = _has_glob(first)
    second_glob = _has_glob(second)
    if not first_glob and not second_glob:
        if first == second:
            return True
        if first == WORKSPACE:
            return second.startswith("project:")
        if second == WORKSPACE:
            return first.startswith("project:")
        return False
    if not first_glob:
        return _resource_matches(second, first)
    if not second_glob:
        return _resource_matches(first, second)
    if first == WORKSPACE:
        return (
            second == WORKSPACE
            or second.startswith("project:")
            or _resource_matches(second, "workspace")
            or _resource_matches(second, "project:x")
        )
    if second == WORKSPACE:
        return (
            first == WORKSPACE
            or first.startswith("project:")
            or _resource_matches(first, "workspace")
            or _resource_matches(first, "project:x")
        )
    first_prefix = _prefix(first)
    second_prefix = _prefix(second)
    if first_prefix and second_prefix:
        return first_prefix.startswith(second_prefix) or second_prefix.startswith(first_prefix)
    return True


def _allowed_denies(statements: Sequence[Statement], name: str, given: str) -> bool:
    """Whether the saver's statements cover `name` on `given` with an allow and no deny touches
    it."""
    covered = any(
        statement.effect == "allow"
        and any(matches_permission(pattern, name, "allow") for pattern in statement.permissions)
        and any(_covers_resource(resource, given) for resource in statement.resources)
        for statement in statements
    )
    if not covered:
        return False
    touched = any(
        statement.effect == "deny"
        and any(matches_permission(pattern, name, "deny") for pattern in statement.permissions)
        and any(_resource_overlap(resource, given) for resource in statement.resources)
        for statement in statements
    )
    return not touched


async def _is_owner(service: PermissionService, who: Principal, workspace: str) -> bool:
    if who.kind is PrincipalKind.OWNER:
        return True
    if who.kind is not PrincipalKind.USER:
        return False
    db = service.hub_db or service.db
    found = await db.list_records(
        Membership,
        RecordQuery(where={"user": who.name, "workspace": workspace}, limit=1),
    )
    return bool(found) and found[0].role is Role.OWNER


async def ensure_may_give(
    service: PermissionService,
    permissions: Mapping[str, object],
    allows: Sequence[Statement],
) -> None:
    """Refuse unless the current caller may give every allow statement in `allows`.

    A workspace's owner may give anything in the workspace (never on the hub, which the records
    refuse). Anyone else may give only permissions they hold themselves, on resources their own
    allows cover as a whole and none of their denies touch; patterns are compared, never sampled.
    An agent or chat may not change roles, bindings or rules at all."""
    who = current_principal.get()
    if who is None:
        return
    if who.kind in (PrincipalKind.AGENT, PrincipalKind.CHAT):
        raise NotAllowed(
            "Only a person may change roles, bindings or access rules",
            hint="Ask a person with people.admin to do it.",
        )
    workspace = service.workspace or "default"
    if await _is_owner(service, who, workspace):
        return
    wanted = [statement for statement in allows if statement.effect == "allow"]
    if not wanted:
        return
    saver = await statements_for(
        who,
        workspace,
        hub=service.hub_db,
        db=service.db,
        registry=service.registry,
    )
    names = sorted(permissions)
    for statement in wanted:
        matched = [
            name
            for name in names
            if any(matches_permission(pattern, name, "allow") for pattern in statement.permissions)
        ]
        for name in matched:
            for resource in statement.resources:
                if resource == _HUB or not _allowed_denies(saver, name, resource):
                    raise NotAllowed(
                        f"You cannot give {name}: you do not have it yourself",
                        hint="An owner may give any permission; others only what they hold.",
                    )


def _intersect_allow(pattern: str, resource: str) -> str | None:
    """A resource pattern matching where both `pattern` and `resource` match; None when the
    overlap cannot be named (for an allow that is safe: it is dropped)."""
    if pattern == _HUB or resource == _HUB:
        return _HUB if pattern == _HUB and resource == _HUB else None
    if resource in (WORKSPACE, EVERY):
        return pattern
    if pattern in (EVERY, WORKSPACE):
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


def effective_allows(statements: Sequence[Statement], resource: str) -> list[Statement]:
    """The allow statements `resource` limits to what it covers (for the giving check of a
    binding)."""
    effective: list[Statement] = []
    for statement in statements:
        if statement.effect != "allow":
            continue
        if resource == WORKSPACE and all(pattern != _HUB for pattern in statement.resources):
            effective.append(statement)
            continue
        kept: list[str] = []
        for pattern in statement.resources:
            intersected = _intersect_allow(pattern, resource)
            if intersected is not None and intersected not in kept:
                kept.append(intersected)
        if kept:
            limited = tuple(kept)
            effective.append(
                statement
                if limited == statement.resources
                else statement.model_copy(update={"resources": limited})
            )
    return effective


class Roles:
    """A workspace's own roles, role bindings and access rules (in the hub's database, or the
    standalone database when there is no hub)."""

    def __init__(
        self,
        db: DBManager,
        *,
        workspace: str,
        hub: bool,
        agent_exists: Callable[[str], Awaitable[bool]],
        operations: OperationRegistry,
        owner: str = "owner",
    ) -> None:
        self._db = db
        self._workspace = workspace
        self._hub = hub
        self._agent_exists = agent_exists
        self._operations = operations
        self._owner = owner

    async def list_roles(self) -> list[RoleView]:
        """The built-in roles, then the workspace's own, by name."""
        views = [
            RoleView(
                name=name,
                title=_BUILT_IN_TITLES.get(name, name),
                description=_BUILT_IN_DESCRIPTIONS.get(name, ""),
                built_in=True,
                statements=list(BUILT_IN_ROLES[name]),
            )
            for name in _BUILT_IN_ORDER
        ]
        custom = await self._db.list_records(
            CustomRole, RecordQuery(where={"workspace": self._workspace})
        )
        views.extend(
            RoleView(
                name=role.name,
                title=role.title,
                description=role.description,
                built_in=False,
                statements=list(role.statements),
            )
            for role in sorted(custom, key=lambda one: one.name)
        )
        return views

    async def find_custom(self, name: str) -> CustomRole | None:
        found = await self._db.list_records(
            CustomRole,
            RecordQuery(where={"workspace": self._workspace, "name": name}, limit=1),
        )
        return found[0] if found else None

    async def get_role_statements(self, name: str) -> list[Statement]:
        if name in BUILT_IN_ROLES:
            return list(BUILT_IN_ROLES[name])
        role = await self.find_custom(name)
        if role is None:
            raise DoesNotExist(f"No role called {name!r} in workspace {self._workspace!r}")
        return list(role.statements)

    def validate_statements(self, statements: Sequence[Statement]) -> None:
        validate_role_statements(statements, self._operations)

    async def save_role(
        self,
        name: str,
        *,
        title: str | None,
        description: str | None,
        statements: list[Statement],
    ) -> CustomRole:
        existing = await self.find_custom(name)
        wanted_title = title if title is not None else (existing.title if existing else "")
        wanted_description = (
            description if description is not None else (existing.description if existing else "")
        )
        try:
            if existing is None:
                record = CustomRole(
                    workspace=self._workspace,
                    name=name,
                    title=wanted_title,
                    description=wanted_description,
                    statements=statements,
                )
            else:
                record = existing.model_copy(
                    update={
                        "title": wanted_title,
                        "description": wanted_description,
                        "statements": statements,
                    }
                )
        except ValidationError as error:
            raise ConfigError(str(error)) from error
        return await self._db.upsert_record(record)

    async def delete_role(self, name: str) -> bool:
        if name in BUILT_IN_ROLES:
            raise NotAllowed(
                f"{name!r} is a built-in role and cannot be deleted",
                hint="Change or unbind it instead.",
            )
        existing = await self.find_custom(name)
        if existing is None:
            return False
        bindings = await self.list_bindings(role=name)
        if bindings:
            named = ", ".join(sorted({binding.subject for binding in bindings}))
            raise NotAllowed(
                f"The role {name!r} is still bound to {named}",
                hint="Unbind the role before deleting it.",
            )
        return await self._db.delete_record(CustomRole, existing.id)

    async def _check_subject(self, subject: str) -> None:
        kind, _, name = subject.partition(":")
        if kind == "group":
            found = await self._db.list_records(
                Group,
                RecordQuery(where={"workspace": self._workspace, "name": name}, limit=1),
            )
            if not found:
                raise NotAllowed(
                    f"There is no group called {name!r} in workspace {self._workspace!r}",
                    hint="Make the group before naming it.",
                )
            return
        if kind == "agent":
            if not await self._agent_exists(name):
                raise NotAllowed(
                    f"There is no agent called {name!r}",
                    hint="Make the agent before naming it.",
                )
            return
        if kind == "user":
            if self._hub:
                found = await self._db.list_records(
                    Membership,
                    RecordQuery(where={"user": name, "workspace": self._workspace}, limit=1),
                )
                if not found:
                    raise NotAllowed(
                        f"{name!r} is not a member of workspace {self._workspace!r}",
                        hint="Invite them to the workspace before naming them.",
                    )
            elif name != self._owner:
                raise NotAllowed(
                    f"{name!r} is not a member of workspace {self._workspace!r}",
                    hint="Invite them to the workspace before naming them.",
                )
            return
        raise NotAllowed(f"{subject!r} does not name a person, agent or group")

    async def _find_binding(self, subject: str, role: str, resource: str) -> RoleBinding | None:
        found = await self._db.list_records(
            RoleBinding,
            RecordQuery(
                where={
                    "workspace": self._workspace,
                    "subject": subject,
                    "role": role,
                    "resource": resource,
                },
                limit=1,
            ),
        )
        return found[0] if found else None

    async def bind_role(
        self,
        subject: RoleSubject,
        role: RoleName,
        resource: str,
        *,
        expires_at: datetime | None,
        created_by: str,
    ) -> RoleBinding:
        await self.get_role_statements(role)
        await self._check_subject(subject)
        existing = await self._find_binding(subject, role, resource)
        try:
            if existing is None:
                record = RoleBinding(
                    workspace=self._workspace,
                    subject=subject,
                    role=role,
                    resource=resource,
                    expires_at=expires_at,
                    created_by=created_by,
                )
            else:
                record = existing.model_copy(
                    update={"expires_at": expires_at, "created_by": created_by}
                )
        except ValidationError as error:
            raise ConfigError(str(error)) from error
        return await self._db.upsert_record(record)

    async def unbind_role(self, subject: str, role: str, resource: str) -> bool:
        existing = await self._find_binding(subject, role, resource)
        if existing is None:
            return False
        return await self._db.delete_record(RoleBinding, existing.id)

    async def list_bindings(
        self,
        *,
        subject: str | None = None,
        role: str | None = None,
        resource: str | None = None,
    ) -> list[RoleBinding]:
        where: dict[str, object] = {"workspace": self._workspace}
        if subject is not None:
            where["subject"] = subject
        if role is not None:
            where["role"] = role
        if resource is not None:
            where["resource"] = resource
        found = await self._db.list_records(RoleBinding, RecordQuery(where=where))
        return sorted(found, key=lambda one: (one.subject, one.role, one.resource))

    async def bindings_for_group(self, group: str) -> list[RoleBinding]:
        return await self.list_bindings(subject=f"group:{group}")

    async def delete_binding(self, binding: RoleBinding) -> bool:
        return await self._db.delete_record(RoleBinding, binding.id)

    async def set_access_rule(
        self,
        subject: RoleSubject,
        statement: Statement,
        *,
        reason: str,
        expires_at: datetime | None,
        created_by: str,
    ) -> AccessRule:
        await self._check_subject(subject)
        try:
            record = AccessRule(
                workspace=self._workspace,
                subject=subject,
                statement=statement,
                reason=reason,
                expires_at=expires_at,
                created_by=created_by,
            )
        except ValidationError as error:
            raise ConfigError(str(error)) from error
        return await self._db.upsert_record(record)

    async def delete_access_rule(self, rule_id: UUID) -> AccessRule | None:
        found = await self._db.get_record(AccessRule, rule_id)
        if found is None or found.workspace != self._workspace:
            return None
        if not await self._db.delete_record(AccessRule, rule_id):
            return None
        return found


def catalogue_names(operations: OperationRegistry) -> list[str]:
    """Every permission in the catalogue, sorted (a helper for callers that only have the
    operation registry)."""
    return sorted(catalogue(operations))


async def publish_access_changed(
    bus: EventBus,
    workspace: str,
    who: str,
    whom: str,
    what: str,
) -> None:
    """Publish `people.access.changed` for `workspace`, names only."""
    from udl.automations.bus import NewEvent
    from udl.automations.events import AccessChangedData

    data = AccessChangedData(workspace=workspace, who=who, whom=whom, what=what)
    await bus.publish(
        NewEvent(
            type="people.access.changed",
            data=data.model_dump(mode="json"),
            dedupe_key=uuid4().hex,
        )
    )
