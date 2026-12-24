"""
-----------
- policy.py -
-----------

The permission policy engine (32.7-engine): statements, evaluation and the resources they are
about. Pure code: no I/O, no service, no database.
"""

# System Imports
from collections.abc import Sequence
from fnmatch import fnmatchcase
from typing import Final, Literal

# Package Imports
from pydantic import BaseModel, ConfigDict

Effect = Literal["allow", "deny"]
WORKSPACE: Final = "workspace"
"""The workspace itself, and the resource for operations that touch no single project."""
EVERY: Final = "*"
"""The wildcard permission or resource."""
ANYWHERE: Final = "anywhere"
"""The resource of a filtered list: the permission may be held on any project or the workspace."""
NAMED_AREAS: Final = frozenset(
    {"decide", "audit", "analytics", "pages", "sessions", "workspace", "hub", "local", "mcp"}
)
"""Permission namespaces that are named permissions rather than operation areas."""


class Statement(BaseModel):
    """One permission statement: an allow or a deny of permissions on resources."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    effect: Effect
    """Whether it allows or denies."""
    permissions: tuple[str, ...]
    """Permission names or globs (e.g. ``*.read``)."""
    resources: tuple[str, ...] = (EVERY,)
    """Resource names or globs (default: every resource)."""


class Decision(BaseModel):
    """What `evaluate` decided, and the statement that decided it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed: bool
    """Whether the permission is allowed."""
    by: Statement | None = None
    """The statement that decided it (a deny, an allow, or None when nothing matched)."""


def _first_part_is_glob(pattern: str) -> bool:
    """Whether the area part of `pattern` is a glob (e.g. `*.read` or `?.write`)."""
    return any(character in pattern.split(".", 1)[0] for character in "*?[")


def _matches_permission(pattern: str, permission: str, effect: Effect) -> bool:
    """Whether `pattern` matches the whole permission name `permission`.

    A wildcard over the area part (`*.read`, `*.write`, `*.admin`) matches the operation areas'
    permissions only, never a named permission. A glob with an explicit named prefix
    (`decide.*`) matches that named area; the full `*` matches everything. A deny matches every
    name its pattern fits, named permissions included: a deny must match widely.
    """
    if not fnmatchcase(permission, pattern):
        return False
    if effect == "deny":
        return True
    return not (
        pattern != EVERY
        and _first_part_is_glob(pattern)
        and permission.split(".", 1)[0] in NAMED_AREAS
    )


def matches_permission(pattern: str, permission: str, effect: Effect) -> bool:
    """Whether a permission pattern matches the whole permission name (public helper)."""
    return _matches_permission(pattern, permission, effect)


def _matches_resource(pattern: str, resource: str) -> bool:
    """Whether a statement on `pattern` covers `resource`.

    A statement on `workspace` or `*` covers every project; one on a project covers only that
    project. The hub is covered only by a statement naming the resource `hub` itself: `*` never
    reaches it. A name with glob characters in it is matched literally as the asked resource.
    """
    if resource == "hub":
        return pattern == "hub"
    if pattern == EVERY:
        return True
    if resource == WORKSPACE:
        return fnmatchcase(WORKSPACE, pattern)
    if resource.startswith("project:"):
        return pattern == WORKSPACE or fnmatchcase(resource, pattern)
    return fnmatchcase(resource, pattern)


def _matches(statement: Statement, permission: str, resource: str) -> bool:
    """Whether `statement` speaks about this permission and resource."""
    # `hub.*` permissions count only on the hub itself: a workspace statement cannot grant them.
    if permission.startswith("hub.") and resource != "hub":
        return False
    return any(
        _matches_permission(pattern, permission, statement.effect)
        for pattern in statement.permissions
    ) and any(_matches_resource(pattern, resource) for pattern in statement.resources)


def _statement_key(statement: Statement) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """A deterministic key for choosing `by`, independent of statement order."""
    return (statement.effect, statement.permissions, statement.resources)


def evaluate(statements: Sequence[Statement], permission: str, resource: str) -> Decision:
    """Evaluate `permission` on `resource` under `statements`.

    Nothing is allowed unless a statement allows it, and a deny always wins. Order never
    matters: `by` is chosen deterministically among matching statements.
    """
    matching = [statement for statement in statements if _matches(statement, permission, resource)]
    denies = [statement for statement in matching if statement.effect == "deny"]
    if denies:
        return Decision(allowed=False, by=min(denies, key=_statement_key))
    allows = [statement for statement in matching if statement.effect == "allow"]
    if allows:
        return Decision(allowed=True, by=min(allows, key=_statement_key))
    return Decision(allowed=False, by=None)
