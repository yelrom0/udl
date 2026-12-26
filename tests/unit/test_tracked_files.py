"""
------------------------
- test_tracked_files.py -
------------------------

No tracked file may be one that `.gitignore` names: a file added with `git add -f` stays tracked
after its folder is ignored, and pnpm's run-state files slipped in that way.
"""

# System Imports
import subprocess
from pathlib import Path

# Package Imports
import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_no_tracked_file_is_ignored() -> None:
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--ignored", "--exclude-standard"],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout == "", f"tracked files that .gitignore names:\n{result.stdout}"
