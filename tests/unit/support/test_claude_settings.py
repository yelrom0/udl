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
from support.claude_settings import allows, runs_without_asking, user_settings


def said(allow: list[JsonValue]) -> dict[str, JsonValue]:
    """A settings document with `permissions.allow` as given."""
    return {"permissions": {"allow": allow}}


@pytest.mark.parametrize(
    ("command", "allow", "expected"),
    [
        ("ls", [], False),
        ("ls", ["Bash"], True),
        ("ls", ["Bash(*)"], True),
        ("ls", ["Bash(ls)"], True),
        ("ls", ["Bash(ls: *)"], True),
        ("ls", ["Bash(ls:*)"], True),
        ("ls", ["Bash(l*)"], True),
        ("ls", ["Bash(ls -la)"], False),
        ("ls", ["Bash(git status)"], False),
        ("ls", ["Read(~/x)"], False),
        ("ls", [3], False),
        ("touch", [], False),
        ("touch", ["Bash"], True),
        ("touch", ["Bash(touch:*)"], True),
        ("touch", ["Bash(t*)"], True),
        ("touch", ["Bash(ls)"], False),
        ("touch", ["Bash(l*)"], False),
        ("touch", ["Write"], False),
    ],
)
def test_what_lets_a_command_run_without_asking(
    command: str, allow: list[JsonValue], expected: bool
) -> None:
    assert runs_without_asking(said(allow), command) is expected


def test_a_settings_document_that_is_not_one() -> None:
    """(No file, bad JSON, no `permissions`, `allow` not a list: nothing is allowed.)"""
    assert runs_without_asking(None, "ls") is False
    assert runs_without_asking("nope", "ls") is False
    assert runs_without_asking({}, "ls") is False
    assert runs_without_asking({"permissions": None}, "ls") is False
    assert runs_without_asking({"permissions": {"allow": None}}, "ls") is False
    assert runs_without_asking({"permissions": {"allow": "Bash"}}, "ls") is False
    assert allows(None, "ls") is False


def test_the_settings_files_are_merged(tmp_path: Path) -> None:
    """(Claude Code merges the allow rules: a local file does not hide the main one's.)"""
    (tmp_path / "settings.json").write_text(json.dumps(said(["Bash(ls)"])))
    (tmp_path / "settings.local.json").write_text(json.dumps(said([])))
    assert runs_without_asking(user_settings(tmp_path), "ls") is True

    (tmp_path / "settings.json").write_text(json.dumps(said([])))
    (tmp_path / "settings.local.json").write_text(json.dumps(said(["Bash(ls)"])))
    assert runs_without_asking(user_settings(tmp_path), "ls") is True

    (tmp_path / "settings.local.json").write_text(json.dumps(said(["Bash(git)"])))
    assert runs_without_asking(user_settings(tmp_path), "ls") is False


def test_a_settings_file_that_is_not_json(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_text("{not json")
    assert user_settings(tmp_path) is None
