"""The resource hierarchy and the simple resource-pattern grammar (57.2 / 57.3)."""

from itertools import product

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import TypeAdapter, ValidationError

from udl.people.resources import (
    ResourcePattern,
    covers,
    intersect,
    matches,
    overlaps,
    parents,
)


def test_the_simple_grammar_matches_its_forms() -> None:
    assert matches("project:udl", "project:udl")
    assert matches("project:u*", "project:udl")
    assert not matches("project:u*", "project:other")
    assert matches("workspace", "project:udl")
    assert matches("workspace", "feature:udl/42/42.1")
    assert matches("workspace", "agent:bot")
    assert not matches("workspace", "hub")
    assert not matches("*", "hub")
    assert matches("hub", "hub")
    assert matches("feature:udl/42", "feature:udl/42/42.1")
    assert not matches("feature:udl/42/42.1", "feature:udl/42")
    assert matches("feature:udl/*", "feature:udl/42/42.1")
    assert matches("feature:udl/4*", "feature:udl/42")


def test_parents() -> None:
    assert parents("feature:udl/42/42.1") == (
        "feature:udl/42",
        "project:udl",
        "workspace",
    )
    assert parents("project:udl") == ("workspace",)
    assert parents("agent:bot") == ("workspace",)
    assert parents("hub") == ()


# A small world for the exhaustive comparison: every kind's resources with a couple of names.
_P = ["a", "b", "ab", "ba"]
_F = ["a", "b", "ab"]
_T = ["a", "b"]
_WORLD = (
    ["hub", "workspace"]
    + [f"project:{p}" for p in _P]
    + [f"feature:{p}/{f}" for p in _P for f in _F]
    + [f"feature:{p}/{f}/{t}" for p in _P for f in _F for t in _T]
    + [f"{kind}:{name}" for kind in ("agent", "host", "account") for name in ("a", "ab", "b")]
)
_SEG = ["a", "b", "a*", "*", "ab", "ab*", "b*"]
_PATTERNS = (
    ["*", "hub", "workspace"]
    + [f"project:{s}" for s in _SEG]
    + [f"feature:{s}/{t}" for s in _SEG for t in _SEG]
    + [f"feature:{s}/{t}/{u}" for s in _SEG for t in _SEG for u in ("a", "*", "a*")]
    + [f"{kind}:{s}" for kind in ("agent", "host") for s in _SEG]
)


def test_every_pattern_against_every_pattern_over_a_small_world() -> None:
    matched = {
        pattern: frozenset(resource for resource in _WORLD if matches(pattern, resource))
        for pattern in _PATTERNS
    }
    for first, second in product(_PATTERNS, repeat=2):
        first_set, second_set = matched[first], matched[second]
        # (The small world has only one name for `ab*`, so covers may be stricter than set
        # inclusion here; it must never be wider.)
        if covers(first, second):
            assert first_set >= second_set, (first, second)
        assert overlaps(first, second) == bool(first_set & second_set), (first, second)
        result = intersect(first, second)
        if first_set & second_set:
            assert result is not None, (first, second)
            assert matched[result] == first_set & second_set, (first, second, result)
        else:
            assert result is None, (first, second, result)


_SEGMENT = st.one_of(
    st.sampled_from(["a", "b", "ab"]),
    st.sampled_from(["a*", "b*", "ab*", "*"]),
)
_KIND = st.sampled_from(["project", "feature", "agent", "host", "account"])


def _project(s: str) -> str:
    return f"project:{s}"


def _feature(a: str, b: str) -> str:
    return f"feature:{a}/{b}"


def _task(a: str, b: str, c: str) -> str:
    return f"feature:{a}/{b}/{c}"


def _other(k: str, s: str) -> str:
    return f"{k}:{s}"


_PATTERN = st.one_of(
    st.sampled_from(["*", "workspace", "hub"]),
    st.builds(_project, _SEGMENT),
    st.builds(_feature, _SEGMENT, _SEGMENT),
    st.builds(_task, _SEGMENT, _SEGMENT, _SEGMENT),
    st.builds(_other, _KIND, _SEGMENT),
)


@given(_PATTERN, _PATTERN)
@settings(max_examples=100)
def test_covers_and_overlap_properties(first: str, second: str) -> None:
    if covers(first, second):
        assert overlaps(first, second)
    assert overlaps(first, second) == overlaps(second, first)
    result = intersect(first, second)
    if overlaps(first, second):
        assert result is not None
        assert covers(first, result)
        assert covers(second, result)
        assert covers(result, first) or covers(first, result)
    else:
        assert result is None


def test_resource_pattern_refuses_bad_forms() -> None:
    for bad in (
        "",
        "project",
        "project:",
        "project:a/b",
        "feature:a",
        "feature:a/b/c/d",
        "project:a?b",
        "project:[ab]",
        "project:*a",
        "project:a*b",
        "project:a**",
        "workspace:x",
        "hub:x",
    ):
        with pytest.raises(ValidationError):
            TypeAdapter(ResourcePattern).validate_python(bad)
    for good in (
        "*",
        "workspace",
        "hub",
        "project:udl",
        "project:ud*",
        "feature:udl/42",
        "feature:udl/42/42.1",
        "feature:udl/4*/42*",
        "agent:bot",
        "account:github:work",
        "host:*",
    ):
        assert TypeAdapter(ResourcePattern).validate_python(good) == good


def test_no_kind_name_type_allows_a_star_or_a_slash() -> None:
    from pydantic import TypeAdapter

    from udl.automations.schedules import ScheduleName
    from udl.db.records import Name
    from udl.hosts.shell import HostName
    from udl.people.records import GroupName, RoleName
    from udl.plugins.apps.orch.models import GitHubAccount, Key
    from udl.plugins.integrations.base import AccountName

    adapters: list[TypeAdapter[str]] = [
        TypeAdapter(Name),
        TypeAdapter(Key),
        TypeAdapter(HostName),
        TypeAdapter(GitHubAccount),
        TypeAdapter(GroupName),
        TypeAdapter(RoleName),
        TypeAdapter(ScheduleName),
        TypeAdapter(AccountName),
    ]
    for adapter in adapters:
        for bad in ("a*b", "a/b", "*", "a*", "a/", "/a"):
            with pytest.raises(ValidationError):
                adapter.validate_python(bad)
