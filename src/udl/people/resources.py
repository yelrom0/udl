"""
---------------
- resources.py -
---------------

The resource hierarchy (57.3), pure: a resource's parents, and how resource patterns match,
cover, overlap and intersect. `workspace` is the parent of every resource except `hub`;
`feature:<project>/<feature>` sits in `project:<project>`, and a task sits in its feature.
"""

# System Imports
from fnmatch import fnmatchcase
from typing import Final

HUB: Final = "hub"
WORKSPACE: Final = "workspace"
EVERY: Final = "*"

__all__ = [
    "EVERY",
    "HUB",
    "WORKSPACE",
    "covers",
    "intersect",
    "matches",
    "overlaps",
    "parents",
]


def _has_glob(pattern: str) -> bool:
    return any(character in pattern for character in "*?[")


def _simple_prefix(pattern: str) -> str | None:
    """The prefix of a simple trailing-`*` glob (`project:u*` -> `project:u`), or None."""
    if pattern == EVERY:
        return ""
    if pattern.endswith("*") and not _has_glob(pattern[:-1]):
        return pattern[:-1]
    return None


def parents(resource: str) -> tuple[str, ...]:
    """The ancestors of `resource`, nearest first: a task's feature, its project, `workspace`;
    `workspace` for everything else except `hub`, which has none."""
    if resource in (HUB, WORKSPACE):
        return ()
    if resource.startswith("project:"):
        return (WORKSPACE,)
    if resource.startswith("feature:"):
        body = resource[len("feature:") :]
        parts = body.split("/")
        ancestors: list[str] = []
        if len(parts) >= 3:
            ancestors.append(f"feature:{parts[0]}/{parts[1]}")
        if len(parts) >= 2:
            ancestors.append(f"project:{parts[0]}")
        ancestors.append(WORKSPACE)
        return tuple(ancestors)
    return (WORKSPACE,)


def matches(pattern: str, resource: str) -> bool:
    """Whether a statement on `pattern` covers the concrete `resource`.

    A statement on a parent covers its children; one on a child says nothing about the parent.
    `hub` is covered only by a statement naming `hub` itself (`*` never reaches it)."""
    if resource == HUB:
        return pattern == HUB
    if pattern == HUB:
        return False
    if pattern == EVERY:
        return True
    if fnmatchcase(resource, pattern):
        return True
    return any(fnmatchcase(ancestor, pattern) for ancestor in parents(resource))


def _pattern_covers(saver: str, given: str) -> bool:
    """Whether every string `given` matches is also matched by `saver` (plain fnmatch patterns,
    no hierarchy)."""
    if saver == EVERY:
        return True
    if given == EVERY:
        return saver == EVERY
    if not _has_glob(given):
        return fnmatchcase(given, saver)
    if not _has_glob(saver):
        return False
    if saver == given:
        return True
    saver_prefix = _simple_prefix(saver)
    given_prefix = _simple_prefix(given)
    if saver_prefix is not None and given_prefix is not None:
        return given_prefix.startswith(saver_prefix)
    return False


def _feature_parts(pattern: str) -> tuple[str, str | None]:
    """A feature pattern's project part and feature part (None when it has no slash)."""
    rest = pattern[len("feature:") :]
    if "/" in rest:
        project, feature = rest.split("/", 1)
        return project, feature
    return rest, None


def _project_covers_feature(project_pattern: str, feature_pattern: str) -> bool:
    project_part, _ = _feature_parts(feature_pattern)
    return _pattern_covers(project_pattern, project_part)


def _feature_covers(saver: str, given: str) -> bool:
    if saver == "feature:*":
        return True
    if _pattern_covers(saver, given):
        return True
    saver_prefix = _simple_prefix(saver)
    given_prefix = _simple_prefix(given)
    if saver_prefix is not None and given_prefix is not None:
        return given_prefix.startswith(saver_prefix)
    return False


def covers(saver: str, given: str) -> bool:
    """Whether every resource `given` matches is also matched by `saver` (a parent covers its
    children; a child never covers its parent)."""
    if given == HUB:
        return saver == HUB
    if saver == HUB:
        return False
    if given in (EVERY, WORKSPACE):
        return saver in (EVERY, WORKSPACE)
    if saver in (EVERY, WORKSPACE):
        return True
    if saver == given:
        return True
    if not _has_glob(given):
        return matches(saver, given)
    if not _has_glob(saver):
        return False
    if saver.startswith("project:") and given.startswith("feature:"):
        return _project_covers_feature(saver[len("project:") :], given)
    if saver.startswith("feature:") and given.startswith("feature:"):
        return _feature_covers(saver, given)
    return _pattern_covers(saver, given)


def _feature_pattern_matches_project(project: str, pattern: str) -> bool:
    project_part, _ = _feature_parts(pattern)
    return fnmatchcase(project, project_part)


def _feature_pattern_for_project(project: str, pattern: str) -> str | None:
    """A pattern matching `pattern`'s resources whose project is `project`, or None."""
    rest = pattern[len("feature:") :]
    if "/" in rest:
        project_part, feature_part = rest.split("/", 1)
        if not fnmatchcase(project, project_part):
            return None
        if _has_glob(project_part):
            return f"feature:{project}/{feature_part}"
        return pattern if project_part == project else None
    project_part = rest
    if not fnmatchcase(project, project_part):
        return None
    return f"feature:{project}/*"


def _intersect_exact(exact: str, pattern: str) -> str | None:
    """`exact` intersected with `pattern` (one of them has no glob), or None."""
    if matches(pattern, exact):
        return exact
    if exact.startswith("project:") and pattern.startswith("feature:"):
        return _feature_pattern_for_project(exact[len("project:") :], pattern)
    if exact.startswith("feature:") and pattern.startswith("feature:"):
        if pattern.startswith(exact + "/"):
            return pattern
        exact_project, exact_feature = _feature_parts(exact)
        pattern_project, pattern_feature = _feature_parts(pattern)
        if (
            exact_feature is not None
            and pattern_feature is not None
            and fnmatchcase(exact_project, pattern_project)
            and fnmatchcase(exact_feature, pattern_feature)
        ):
            return pattern
    return None


def intersect(first: str, second: str) -> str | None:
    """A resource pattern matching only where both `first` and `second` match, or None when the
    overlap is nowhere or cannot be named."""
    if first == HUB or second == HUB:
        return HUB if first == HUB and second == HUB else None
    if first == EVERY:
        return second
    if second == EVERY:
        return first
    if first == WORKSPACE:
        return second
    if second == WORKSPACE:
        return first
    if first == second:
        return first
    first_glob = _has_glob(first)
    second_glob = _has_glob(second)
    if not first_glob and not second_glob:
        return None
    if not first_glob:
        return _intersect_exact(first, second)
    if not second_glob:
        return _intersect_exact(second, first)
    if covers(first, second):
        return second
    if covers(second, first):
        return first
    if first.startswith("project:") and second.startswith("feature:"):
        first_prefix = _simple_prefix(first)
        project_pattern = first_prefix[len("project:") :] if first_prefix is not None else None
        project_part, feature_part = _feature_parts(second)
        if (
            project_pattern is not None
            and project_part
            and feature_part is not None
            and project_part.startswith(project_pattern)
            and _has_glob(project_part)
        ):
            return f"feature:{project_part}/{feature_part}"
        return None
    if second.startswith("project:") and first.startswith("feature:"):
        return intersect(second, first)
    return None


def _project_prefix_overlaps_feature(project_prefix: str, feature_pattern: str) -> bool:
    project_part, _ = _feature_parts(feature_pattern)
    project_prefix = project_prefix.rstrip("*")
    feature_prefix = project_part.rstrip("*")
    if not project_prefix or not feature_prefix:
        return True
    return feature_prefix.startswith(project_prefix) or project_prefix.startswith(feature_prefix)


def _feature_prefix_overlaps(first: str, second: str) -> bool:
    first_prefix = _simple_prefix(first)
    second_prefix = _simple_prefix(second)
    if first_prefix is None or second_prefix is None:
        return False
    if not first_prefix or not second_prefix:
        return True
    return first_prefix.startswith(second_prefix) or second_prefix.startswith(first_prefix)


def _feature_pattern_touches_feature(pattern: str, feature: str) -> bool:
    if pattern.startswith(feature + "/"):
        return True
    pattern_prefix = _simple_prefix(pattern)
    if pattern_prefix is not None:
        return (feature + "/").startswith(pattern_prefix) or pattern_prefix.startswith(
            feature + "/"
        )
    pattern_project, pattern_feature = _feature_parts(pattern)
    exact_project, exact_feature = _feature_parts(feature)
    if not fnmatchcase(exact_project, pattern_project):
        return False
    if pattern_feature is None or exact_feature is None:
        return True
    return fnmatchcase(exact_feature, pattern_feature) or fnmatchcase(
        exact_feature + "/x", pattern_feature
    )


def overlaps(first: str, second: str) -> bool:
    """Whether two resource patterns match at least one common resource."""
    if first == HUB or second == HUB:
        return first == HUB and second == HUB
    if first in (EVERY, WORKSPACE) or second in (EVERY, WORKSPACE):
        return True
    if intersect(first, second) is not None:
        return True
    if first == second:
        return True
    first_glob = _has_glob(first)
    second_glob = _has_glob(second)
    if not first_glob or not second_glob:
        exact, pattern = (first, second) if not first_glob else (second, first)
        if matches(pattern, exact):
            return True
        if exact.startswith("project:") and pattern.startswith("feature:"):
            return _feature_pattern_matches_project(exact[len("project:") :], pattern)
        if exact.startswith("feature:") and pattern.startswith("feature:"):
            return _feature_pattern_touches_feature(pattern, exact)
        return False
    first_prefix = _simple_prefix(first)
    second_prefix = _simple_prefix(second)
    if first_prefix is not None and second_prefix is not None:
        if first_prefix.startswith(second_prefix) or second_prefix.startswith(first_prefix):
            return True
        if first.startswith("project:") and second.startswith("feature:"):
            return _project_prefix_overlaps_feature(first_prefix[len("project:") :], second)
        if second.startswith("project:") and first.startswith("feature:"):
            return _project_prefix_overlaps_feature(second_prefix[len("project:") :], first)
        if first.startswith("feature:") and second.startswith("feature:"):
            return _feature_prefix_overlaps(first, second)
        return False
    return False
