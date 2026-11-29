"""
------------------------------
- test_claude_settings.py -
------------------------------

What the person's own Claude settings already allow (`tests/support/claude_settings.py`): the
smoke test skips when `ls` would run without a prompt, so these rules decide whether it runs at
all. Written first: each case is a settings document, and the answer is whether `ls` is allowed.
"""

# System Imports
import json
from pathlib import Path

# Package Imports
import pytest
from pydantic import JsonValue

# Local Imports
from support.claude_settings import allows_ls, ls_is_allowed, user_settings


def said(allow: list[JsonValue]) -> dict[str, JsonValue]:
    """A settings document with `permissions.allow` as given."""
    return {"permissions": {"allow": allow}}


@pytest.mark.parametrize(
    ("allow", "expected"),
    [
        ([], False),
        (["Bash"], True),
        (["Bash(*)"], True),
        (["Bash(ls)"], True),
        (["Bash(ls: *)"], True),
        (["Bash(ls:*)"], True),
        (["Bash(l*)"], True),
        (["Bash(ls -la)"], False),
        (["Bash(git status)"], False),
        (["Read(~/x)"], False),
        ([3], False),
    ],
)
def test_what_lets_ls_run_without_asking(allow: list[JsonValue], expected: bool) -> None:
    assert ls_is_allowed(said(allow)) is expected


def test_a_settings_document_that_is_not_one() -> None:
    """(No file, bad JSON, no `permissions`, `allow` not a list: nothing is allowed.)"""
    assert ls_is_allowed(None) is False
    assert ls_is_allowed("nope") is False
    assert ls_is_allowed({}) is False
    assert ls_is_allowed({"permissions": None}) is False
    assert ls_is_allowed({"permissions": {"allow": None}}) is False
    assert ls_is_allowed({"permissions": {"allow": "Bash"}}) is False
    assert allows_ls(None) is False


def test_the_settings_files_are_merged(tmp_path: Path) -> None:
    """(Claude Code merges the allow rules: a local file does not hide the main one's.)"""
    (tmp_path / "settings.json").write_text(json.dumps(said(["Bash(ls)"])))
    (tmp_path / "settings.local.json").write_text(json.dumps(said([])))
    assert ls_is_allowed(user_settings(tmp_path)) is True

    (tmp_path / "settings.json").write_text(json.dumps(said([])))
    (tmp_path / "settings.local.json").write_text(json.dumps(said(["Bash(ls)"])))
    assert ls_is_allowed(user_settings(tmp_path)) is True

    (tmp_path / "settings.local.json").write_text(json.dumps(said(["Bash(git)"])))
    assert ls_is_allowed(user_settings(tmp_path)) is False


def test_a_settings_file_that_is_not_json(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_text("{not json")
    assert user_settings(tmp_path) is None
