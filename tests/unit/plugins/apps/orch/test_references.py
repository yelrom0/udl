"""
------------------------------
- test_references.py -
------------------------------

What a reference in a text is (45.22): a task, feature, question or action key, a GitHub
address, a bare `#254`, a commit sha, a branch or a file path, and a spec or text made plain
for a preview.
"""

# Package Imports
import pytest
from pydantic import ValidationError

# Local Imports
from udl.plugins.apps.orch.models import ReferencesRequest, Totals
from udl.plugins.apps.orch.references import (
    GitHubAddress,
    canonical_udl,
    github_address,
    parse_branch,
    parse_commit,
    parse_file,
    parse_key,
    parse_number,
    plain_summary,
    progress_words,
)


@pytest.mark.parametrize(
    ("given", "want"),
    [
        ("https://github.com/yelrom0/udl/pull/254", GitHubAddress("pull", "yelrom0/udl", 254)),
        (
            "https://www.github.com/yelrom0/udl/pull/254/files",
            GitHubAddress("pull", "yelrom0/udl", 254),
        ),
        ("https://github.com/yelrom0/udl/issues/12", GitHubAddress("issue", "yelrom0/udl", 12)),
        (
            "https://github.com/yelrom0/udl/commit/0edfd354",
            GitHubAddress("commit", "yelrom0/udl", sha="0edfd354"),
        ),
        (
            "https://github.com/yelrom0/udl/tree/feat/45.22-text-links",
            GitHubAddress("branch", "yelrom0/udl", rest="feat/45.22-text-links"),
        ),
        (
            "https://github.com/yelrom0/udl/blob/main/src/udl/hub/app.py#L40-L52",
            GitHubAddress(
                "file", "yelrom0/udl", rest="main/src/udl/hub/app.py", fragment="L40-L52"
            ),
        ),
    ],
)
def test_a_github_address_names_what_part_of_github_it_is(given: str, want: GitHubAddress) -> None:
    assert github_address(given) == want


@pytest.mark.parametrize(
    "given",
    [
        "https://example.com/yelrom0/udl/pull/254",
        "https://api.github.com/yelrom0/udl/pull/254",
        "https://github.com/yelrom0/udl",
        "https://github.com/yelrom0/udl/pull",
        "not a url",
        "udl:task/udl/45.22",
    ],
)
def test_something_that_is_not_a_github_address_is_none(given: str) -> None:
    assert github_address(given) is None


def test_a_github_address_has_a_canonical_form() -> None:
    def canonical_of(text: str) -> str:
        found = github_address(text)
        assert found is not None
        return found.canonical

    assert canonical_of("https://github.com/yelrom0/udl/pull/254") == (
        "https://github.com/yelrom0/udl/pull/254"
    )
    assert canonical_of("https://github.com/yelrom0/udl/issues/12") == (
        "https://github.com/yelrom0/udl/issues/12"
    )
    assert canonical_of("https://github.com/yelrom0/udl/commit/0edfd354") == (
        "https://github.com/yelrom0/udl/commit/0edfd354"
    )
    assert canonical_of("https://github.com/yelrom0/udl/tree/feat/x") == (
        "https://github.com/yelrom0/udl/tree/feat/x"
    )
    assert canonical_of("https://github.com/yelrom0/udl/blob/main/a.py") == (
        "https://github.com/yelrom0/udl/blob/main/a.py"
    )


@pytest.mark.parametrize(
    ("given", "want"),
    [
        ("udl:task/udl/45.22", ("task", "udl", "45.22")),
        ("udl:feature/udl/45", ("feature", "udl", "45")),
        ("udl:question/udl/Q-2", ("question", "udl", "Q-2")),
        ("udl:action/udl/A-3", ("action", "udl", "A-3")),
        ("udl:agent/deepseek-a", ("agent", "", "deepseek-a")),
        ("udl:task/45.22", None),
        ("udl:nope/udl/x", None),
        ("https://github.com/a/b/pull/1", None),
    ],
)
def test_a_udl_url_names_a_kind_a_project_and_a_key(
    given: str, want: tuple[str, str, str] | None
) -> None:
    assert canonical_udl(given) == want


@pytest.mark.parametrize(
    ("given", "want"),
    [
        ("45.22", ("task", "45.22")),
        ("F-1.1", ("task", "F-1.1")),
        ("45", ("feature", "45")),
        ("F-1", ("feature", "F-1")),
        ("Q-2", ("question", "Q-2")),
        ("A-3", ("action", "A-3")),
        ("#254", None),
        ("udl:task/udl/45.22", None),
        ("Q-", None),
        ("45.22.1", None),
        ("not a key", None),
    ],
)
def test_a_bare_key_names_a_kind_and_its_key(given: str, want: tuple[str, str] | None) -> None:
    assert parse_key(given) == want


@pytest.mark.parametrize(
    ("given", "want"),
    [("#254", 254), (" #7 ", 7), ("#", None), ("#254a", None), ("254", None), ("##2", None)],
)
def test_a_bare_number_is_a_hash_and_its_digits(given: str, want: int | None) -> None:
    assert parse_number(given) == want


@pytest.mark.parametrize(
    ("given", "want"),
    [
        ("src/udl/hub/app.py", ("src/udl/hub/app.py", "")),
        ("src/udl/hub/app.py:40", ("src/udl/hub/app.py", "L40")),
        ("src/udl/hub/app.py:40-52", ("src/udl/hub/app.py", "L40-L52")),
        ("src/udl/hub/app.py#L40", ("src/udl/hub/app.py", "L40")),
        ("src/udl/hub/app.py#L40-L52", ("src/udl/hub/app.py", "L40-L52")),
        ("web/plugins/orch/src/model.ts", ("web/plugins/orch/src/model.ts", "")),
        ("src/udl/hub/app.py:0", None),
        ("src/udl/hub/app.py:52-40", None),
        ("/src/udl/hub/app.py", None),
        ("https://example.com/a/b.py", None),
        ("#254", None),
        ("udl:task/udl/45.22", None),
        ("Makefile", None),
        ("src/udl/hub/app.py:abc", None),
    ],
)
def test_a_file_path_keeps_its_lines(given: str, want: tuple[str, str] | None) -> None:
    found = parse_file(given)
    if want is None:
        assert found is None
    else:
        assert found is not None
        assert (found.path, found.fragment) == want


@pytest.mark.parametrize(
    ("given", "want"),
    [
        ("0edfd354", "0edfd354"),
        ("a1b2c3d", "a1b2c3d"),
        ("0edfd354a1b2c3d4e5f60718293a4b5c6d7e8f90", "0edfd354a1b2c3d4e5f60718293a4b5c6d7e8f90"),
        ("1234567", None),
        ("deadbee", None),
        ("abcdef", None),
        ("0edfd354abc", "0edfd354abc"),
        ("zzzz1234", None),
        ("0edfd354x", None),
    ],
)
def test_a_commit_is_hex_with_a_letter_and_a_digit(given: str, want: str | None) -> None:
    assert parse_commit(given) == want


@pytest.mark.parametrize(
    ("given", "want"),
    [
        ("feat/45.22-text-links", "feat/45.22-text-links"),
        ("fix/63.14-gate-pipes", "fix/63.14-gate-pipes"),
        ("docs/a/b", "docs/a/b"),
        ("feat/", None),
        ("feat/a b", None),
        ("src/udl/hub/app.py", None),
        ("main", None),
        ("https://github.com/a/b/tree/feat/x", None),
    ],
)
def test_a_branch_is_a_prefixed_name(given: str, want: str | None) -> None:
    assert parse_branch(given) == want


def test_a_spec_becomes_plain_text_for_a_preview() -> None:
    spec = """# Heading

> A quote with **bold**, *italic*, `code` and a [link](https://example.com).

- one
- two

```python
print("hidden?")
```

<script>evil()</script>
"""
    found = plain_summary(spec)

    assert found is not None
    assert "Heading" in found
    assert "A quote with bold, italic, code and a link." in found
    assert "one two" in found
    assert "print" not in found
    assert "evil" not in found
    assert "<" not in found
    assert "\n" not in found


def test_a_summary_is_cut_at_its_limit_and_has_nothing_when_empty() -> None:
    assert plain_summary("x" * 500, 200) == "x" * 200
    assert plain_summary("   \n\n  ") is None
    assert plain_summary(None) is None


@pytest.mark.parametrize(
    ("totals", "want"),
    [
        (Totals(tasks=0), "No tasks yet"),
        (Totals(tasks=2, points=5, points_merged=2), "2 of 5 points"),
        (Totals(tasks=2, tasks_merged=1, unsized=2), "1 of 2 tasks"),
        (
            Totals(tasks=3, tasks_merged=1, unsized=1, points=2, points_merged=2),
            "1 of 3 tasks · 1 without a size",
        ),
    ],
)
def test_a_feature_s_progress_is_said_in_45_19_s_words(totals: Totals, want: str) -> None:
    assert progress_words(totals) == want


def test_a_summary_has_no_control_or_direction_characters() -> None:
    assert plain_summary("hello\x00\u202e world") == "hello world"
    assert plain_summary("a\nb") == "a b"


def test_a_references_request_takes_at_most_200_short_refs() -> None:
    assert len(ReferencesRequest(project="udl", refs=["F-1.1"] * 200).refs) == 200
    with pytest.raises(ValidationError):
        ReferencesRequest(project="udl", refs=["F-1.1"] * 201)
    with pytest.raises(ValidationError):
        ReferencesRequest(project="udl", refs=["x" * 501])
