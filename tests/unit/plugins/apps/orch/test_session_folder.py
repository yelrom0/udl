"""
-----------------------
- test_session_folder.py -
-----------------------

The folder a session with no worktree works in (27.8's fix), on another host: made through that
host's shell, so the folder is the one that host's udl would use — and a shell that answers
nothing absolute is a ConfigError with a hint, never a session started in a folder that is not
one.
"""

# Package Imports
import pytest

# Local Imports
from support.harnesses import ScriptedShell
from udl.config import data_dir
from udl.errors import ConfigError
from udl.hosts import Host, HostTransport
from udl.plugins.apps.orch.workspace import session_folder


def elsewhere() -> Host:
    """A host reached over SSH: its shell is the only way to make a folder there."""
    return Host(name="vault", transport=HostTransport.SSH, ssh="vault", work_dir="/w")


async def test_a_session_on_another_host_is_given_its_folder_there() -> None:
    """(The shell is asked to make it, with the agent as `$1`, and what it prints is the folder
    the session gets.)"""
    shell = ScriptedShell(host=elsewhere())
    shell.answer(
        [
            "sh",
            "-lc",
            'folder="${XDG_DATA_HOME:-$HOME/.local/share}/udl/sessions/$1"'
            ' && mkdir -p "$folder" && printf %s "$folder"',
            "sh",
            "ernie-c",
        ],
        stdout="/home/vault/.local/share/udl/sessions/ernie-c\n",
    )

    assert await session_folder("ernie-c", host=elsewhere(), shell=shell) == (
        "/home/vault/.local/share/udl/sessions/ernie-c"
    )
    assert shell.runs[0][3:] == ["sh", "ernie-c"], "the agent is the shell's $1, unquoted"
    assert "mkdir -p" in shell.runs[0][2], "the folder is made before the session starts"


async def test_a_greeting_before_the_folder_is_not_the_folder() -> None:
    """(A login shell may say something before the folder — a greeting, a warning. The folder is
    what it prints last, and a line before it is not part of the path.)"""
    shell = ScriptedShell(host=elsewhere())
    shell.answer(
        [
            "sh",
            "-lc",
            'folder="${XDG_DATA_HOME:-$HOME/.local/share}/udl/sessions/$1"'
            ' && mkdir -p "$folder" && printf %s "$folder"',
            "sh",
            "ernie-c",
        ],
        stdout="Welcome to vault\n/home/vault/.local/share/udl/sessions/ernie-c",
    )

    assert await session_folder("ernie-c", host=elsewhere(), shell=shell) == (
        "/home/vault/.local/share/udl/sessions/ernie-c"
    )


async def test_a_shell_that_prints_no_absolute_path_is_refused() -> None:
    """(A login shell may say something before the folder — a greeting, a warning: the folder is
    its last line, and anything else is a host udl cannot work on.)"""
    shell = ScriptedShell(host=elsewhere())
    shell.answer(
        [
            "sh",
            "-lc",
            'folder="${XDG_DATA_HOME:-$HOME/.local/share}/udl/sessions/$1"'
            ' && mkdir -p "$folder" && printf %s "$folder"',
            "sh",
            "ernie-c",
        ],
        stdout="Welcome to vault\ncannot create directory '/.udl'\n",
    )

    with pytest.raises(ConfigError, match="no folder to work in") as refused:
        await session_folder("ernie-c", host=elsewhere(), shell=shell)
    assert refused.value.hint is not None
    assert "HOME" in refused.value.hint


async def test_a_session_on_this_machine_works_in_udl_s_own_folder() -> None:
    """(No shell at all: this machine's folder is udl's own data dir, and it is made.)"""
    shell = ScriptedShell(host=Host.local("/w"))
    folder = await session_folder("ernie-c", host=Host.local("/w"), shell=shell)

    assert folder == str(data_dir() / "sessions" / "ernie-c")
    assert shell.runs == [], "this machine needs no shell to know its own folder"
