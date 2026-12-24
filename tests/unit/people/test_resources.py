"""
--------------------------
- test_resources.py -
--------------------------

The pure resource hierarchy (57.3): parents, matching, covering, overlapping and intersection.
"""

# System Imports
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

# Local Imports
from udl.people.resources import covers, intersect, matches, overlaps, parents

_SAMPLE_RESOURCES = (
    "hub",
    "workspace",
    "project:udl",
    "project:other",
    "project:secret",
    "feature:udl/42",
    "feature:udl/42/42.1",
    "feature:other/7",
    "agent:claude",
    "host:local",
    "account:github:work",
    "schedule:nightly",
    "action:merge",
)

_PATTERNS = st.sampled_from(
    [
        "hub",
        "workspace",
        "*",
        "project:udl",
        "project:other",
        "project:secret",
        "project:u*",
        "project:ud*",
        "project:*",
        "feature:udl/42",
        "feature:udl/42/42.1",
        "feature:udl/4*",
        "feature:udl/*",
        "feature:*",
        "agent:*",
        "agent:claude",
        "host:local",
        "host:*",
        "account:github:*",
        "account:*",
        "schedule:*",
        "action:*",
    ]
)


def test_parents_table() -> None:
    assert parents("hub") == ()
    assert parents("workspace") == ()
    assert parents("project:udl") == ("workspace",)
    assert parents("feature:udl/42") == ("project:udl", "workspace")
    assert parents("feature:udl/42/42.1") == (
        "feature:udl/42",
        "project:udl",
        "workspace",
    )
    for resource in ("agent:claude", "host:local", "account:github:work", "schedule:nightly"):
        assert parents(resource) == ("workspace",)


@pytest.mark.parametrize(
    ("pattern", "resource", "expected"),
    [
        ("workspace", "host:local", True),
        ("workspace", "account:github:work", True),
        ("workspace", "agent:claude", True),
        ("workspace", "schedule:nightly", True),
        ("workspace", "feature:udl/42/42.1", True),
        ("workspace", "hub", False),
        ("*", "hub", False),
        ("*", "host:local", True),
        ("hub", "hub", True),
        ("hub", "workspace", False),
        ("project:udl", "feature:udl/42", True),
        ("project:udl", "feature:udl/42/42.1", True),
        ("project:*", "feature:udl/42", True),
        ("feature:udl/42", "feature:udl/42/42.1", True),
        ("feature:udl/42/42.1", "feature:udl/42", False),
        ("feature:udl/42", "project:udl", False),
        ("feature:udl/42", "feature:other/7", False),
        ("host:local", "host:other", False),
    ],
)
def test_matches_follows_the_hierarchy(pattern: str, resource: str, expected: bool) -> None:
    assert matches(pattern, resource) is expected


@pytest.mark.parametrize(
    ("saver", "given", "expected"),
    [
        ("workspace", "project:*", True),
        ("workspace", "feature:udl/42", True),
        ("workspace", "host:*", True),
        ("workspace", "hub", False),
        ("*", "host:*", True),
        ("*", "hub", False),
        ("project:*", "project:udl", True),
        ("project:u*", "project:ud*", True),
        ("project:ud*", "project:u*", False),
        ("project:*", "feature:udl/42", True),
        ("project:*", "feature:*", True),
        ("project:udl", "feature:udl/42", True),
        ("feature:udl/42", "feature:udl/42/42.1", True),
        ("feature:udl/42/42.1", "feature:udl/42", False),
        ("host:*", "host:local", True),
        ("host:local", "host:*", False),
    ],
)
def test_covers(saver: str, given: str, expected: bool) -> None:
    assert covers(saver, given) is expected


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("workspace", "project:*", True),
        ("project:*", "workspace", True),
        ("workspace", "host:*", True),
        ("host:*", "workspace", True),
        ("workspace", "hub", False),
        ("hub", "hub", True),
        ("project:*", "feature:udl/42", True),
        ("project:u*", "project:ud*", True),
        ("host:*", "host:local", True),
        ("host:*", "account:*", False),
        ("feature:udl/4*", "feature:udl/42*", True),
        ("feature:udl/42", "feature:udl/42/42.1", True),
    ],
)
def test_overlaps(first: str, second: str, expected: bool) -> None:
    assert overlaps(first, second) is expected


def test_intersect_names_the_overlap_or_none() -> None:
    assert intersect("workspace", "host:local") == "host:local"
    assert intersect("project:*", "project:udl") == "project:udl"
    assert intersect("project:u*", "project:ud*") == "project:ud*"
    assert intersect("project:*", "feature:udl/42") == "feature:udl/42"
    assert intersect("project:udl", "feature:*") == "feature:udl/*"
    assert intersect("host:*", "host:local") == "host:local"
    assert intersect("host:*", "account:*") is None
    assert intersect("hub", "workspace") is None


@given(first=_PATTERNS, second=_PATTERNS)
@settings(max_examples=200)
def test_covering_means_every_matched_resource_is_matched(first: str, second: str) -> None:
    if covers(first, second):
        for resource in _SAMPLE_RESOURCES:
            if matches(second, resource):
                assert matches(first, resource), (first, second, resource)


@given(first=_PATTERNS, second=_PATTERNS)
@settings(max_examples=200)
def test_two_patterns_that_share_a_resource_overlap(first: str, second: str) -> None:
    if any(
        matches(first, resource) and matches(second, resource) for resource in _SAMPLE_RESOURCES
    ):
        assert overlaps(first, second), (first, second)


@given(first=_PATTERNS, second=_PATTERNS)
@settings(max_examples=200)
def test_an_intersection_matches_only_what_both_match(first: str, second: str) -> None:
    overlap = intersect(first, second)
    if overlap is not None:
        for resource in _SAMPLE_RESOURCES:
            if matches(overlap, resource):
                assert matches(first, resource), (first, second, overlap, resource)
                assert matches(second, resource), (first, second, overlap, resource)
