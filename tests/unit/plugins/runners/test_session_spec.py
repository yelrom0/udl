"""
-----------------------
- test_session_spec.py -
-----------------------

A session's folder (27.8's fix): the runner writes its files under `f"{spec.cwd}/.udl"`, so a
session given no folder wrote them at the filesystem's root — `mkdir: cannot create directory
'/.udl'`, every tick, for a manager's or merger's standing task (which has no worktree). The
spec every runner takes refuses a folder that is not an absolute path, so a `""` (or a relative
one) can never reach a runner at all.
"""

# Package Imports
import pytest
from pydantic import ValidationError

# Local Imports
from udl.plugins.runners.base import SessionSpec


def test_a_session_with_no_folder_is_refused() -> None:
    with pytest.raises(ValidationError, match="absolute path"):
        SessionSpec(cwd="")


@pytest.mark.parametrize("cwd", ["work/F-1.1", "./work", "../work", "~/.local/share/udl"])
def test_a_relative_folder_is_refused(cwd: str) -> None:
    with pytest.raises(ValidationError, match="absolute path"):
        SessionSpec(cwd=cwd)


def test_an_absolute_folder_is_taken() -> None:
    assert SessionSpec(cwd="/work/F-1.1").cwd == "/work/F-1.1"
