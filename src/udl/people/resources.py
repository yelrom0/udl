"""
---------------
- resources.py -
---------------

The resource hierarchy and the simple resource-pattern grammar (57.2 / 57.3), pure.

A pattern is `*`, `workspace`, `hub` or `<kind>:<segments>`: `project:P`, `feature:P/F`,
`feature:P/F/T`, or another kind with one segment. A segment is a name, or the beginning of a
name with one `*` at its end (`42*`, `*`). A `*` never crosses a `/`: no `?`, no `[...]`, and no
`*` in front.
"""

# System Imports
import re
from typing import Annotated, Final

# Package Imports
from pydantic import AfterValidator

HUB: Final = "hub"
WORKSPACE: Final = "workspace"
EVERY: Final = "*"

__all__ = [
    "EVERY",
    "HUB",
    "WORKSPACE",
    "ResourcePattern",
    "covers",
    "intersect",
    "matches",
    "overlaps",
    "parents",
    "validate_resource_pattern",
]

_KIND_RE: Final = re.compile(r"^[a-z][a-z0-9_-]*$")
_SEGMENT_RE: Final = re.compile(r"^(?:[A-Za-z0-9][A-Za-z0-9_.:@-]*\*?|\*)$")
_FORMS: Final = (
    "A resource pattern is *, workspace, hub or <kind>:<segments>: project:P, "
    "feature:P/F, feature:P/F/T, sign_in:H/R/N, or another kind with one segment; a segment is a "
    "name or a name's beginning with one * at its end (no ?, no [...], no * in front, and * never "
    "crosses /)"
)


def validate_resource_pattern(value: str) -> str:
    """Check a resource pattern against the simple grammar and return it unchanged."""
    if value in (EVERY, WORKSPACE, HUB):
        return value
    kind, separator, body = value.partition(":")
    if not separator or not _KIND_RE.fullmatch(kind) or kind in (HUB, WORKSPACE):
        raise ValueError(_FORMS)
    segments = body.split("/")
    if kind == "project":
        counts = (1,)
    elif kind == "feature":
        counts = (2, 3)
    elif kind == "sign_in":
        counts = (3,)
    else:
        counts = (1,)
    if len(segments) not in counts:
        raise ValueError(_FORMS)
    if any(not _SEGMENT_RE.fullmatch(segment) for segment in segments):
        raise ValueError(_FORMS)
    return value


ResourcePattern = Annotated[str, AfterValidator(validate_resource_pattern)]
"""A validated resource pattern."""


def _parse(pattern: str) -> tuple[str, ...]:
    if pattern == HUB:
        return ("hub",)
    if pattern in (EVERY, WORKSPACE):
        return ()
    kind, _, body = pattern.partition(":")
    segments = tuple(body.split("/"))
    return ("tree" if kind in ("project", "feature") else kind, *segments)


def _segment_covers(saver: str, given: str) -> bool:
    if saver.endswith("*"):
        return given.rstrip("*").startswith(saver[:-1])
    return saver == given


def _segment_both(first: str, second: str) -> str | None:
    if _segment_covers(first, second):
        return second
    if _segment_covers(second, first):
        return first
    return None


def covers(saver: str, given: str) -> bool:
    """Whether every resource `given` matches is also matched by `saver`."""
    first, second = _parse(saver), _parse(given)
    if ("hub",) in (first, second):
        return first == second
    return len(first) <= len(second) and all(
        x == y if index == 0 else _segment_covers(x, y)
        for index, (x, y) in enumerate(zip(first, second, strict=False))
    )


def matches(pattern: str, resource: str) -> bool:
    """Whether `pattern` matches the concrete `resource`."""
    return covers(pattern, resource)


def intersect(first: str, second: str) -> str | None:
    """A resource pattern matching exactly where both `first` and `second` match, or None."""
    first_path, second_path = _parse(first), _parse(second)
    if ("hub",) in (first_path, second_path):
        return first if first_path == second_path else None
    if len(first_path) >= len(second_path):
        longer, shorter, name = first_path, second_path, first
    else:
        longer, shorter, name = second_path, first_path, second
    if not shorter:
        return name
    if longer[0] != shorter[0]:
        return None
    segments: list[str] = []
    for one, other in zip(longer[1:], shorter[1:], strict=False):
        both = _segment_both(one, other)
        if both is None:
            return None
        segments.append(both)
    kind = name.partition(":")[0]
    tail = longer[len(shorter) :]
    return f"{kind}:" + "/".join([*segments, *tail])


def overlaps(first: str, second: str) -> bool:
    """Whether two patterns match at least one common resource."""
    return intersect(first, second) is not None


def parents(resource: str) -> tuple[str, ...]:
    """The ancestors of a concrete resource, nearest first: a task's feature, its project,
    `workspace`; `workspace` for every other non-hub resource; none for `hub`."""
    if resource == HUB:
        return ()
    if resource == WORKSPACE:
        return ()
    path = _parse(resource)
    if path[0] == "tree":
        segments = path[1:]
        if len(segments) == 1:
            return (WORKSPACE,)
        if len(segments) == 2:
            return (f"project:{segments[0]}", WORKSPACE)
        if len(segments) >= 3:
            return (f"feature:{segments[0]}/{segments[1]}", f"project:{segments[0]}", WORKSPACE)
    return (WORKSPACE,)
