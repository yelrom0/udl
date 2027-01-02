"""
-------------------
- test_missing.py -
-------------------

Whether a harness's program is on its host (45.64): asked before a chat is started there, so it
has to be quick (no sign-in, no doctor) and say which program is missing.
"""

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from support.harnesses import ScriptedShell
from udl.errors import PluginFailed
from udl.plugins.runners.base import AnAgentRunner
from udl.plugins.runners.claude_code import ClaudeCode, ClaudeCodeOptions
from udl.plugins.runners.codex import Codex, CodexOptions
from udl.plugins.runners.command import CommandRunner, CommandRunnerOptions
from udl.plugins.runners.opencode import OpenCode, OpenCodeOptions


def made(shell: ScriptedShell) -> dict[str, AnAgentRunner]:
    clock = FakeClock()
    return {
        "claude": ClaudeCode(ClaudeCodeOptions(), shell=shell, clock=clock),
        "codex": Codex(CodexOptions(), shell=shell, clock=clock),
        "opencode": OpenCode(OpenCodeOptions(), shell=shell, clock=clock),
        "my-agent": CommandRunner(
            CommandRunnerOptions(argv=["my-agent"]), shell=shell, clock=clock
        ),
    }


@pytest.mark.parametrize("program", ["claude", "codex", "opencode", "my-agent"])
async def test_a_program_that_is_not_there_is_named(program: str) -> None:
    shell = ScriptedShell()

    assert await made(shell)[program].missing() == program
    assert shell.runs == [["sh", "-c", f"command -v {program}"]], "nothing slower is asked"


@pytest.mark.parametrize("program", ["claude", "codex", "opencode", "my-agent"])
async def test_a_program_that_is_there_is_not_missing(program: str) -> None:
    shell = ScriptedShell()
    shell.answer(["sh", "-c", f"command -v {program}"], f"/usr/bin/{program}")

    assert await made(shell)[program].missing() is None


@pytest.mark.parametrize("code", [1, 127])
async def test_a_shell_says_in_two_ways_that_a_program_is_not_there(code: int) -> None:
    shell = ScriptedShell()
    shell.answer(["sh", "-c", "command -v claude"], code=code)

    assert await made(shell)["claude"].missing() == "claude"


async def test_a_host_that_cannot_be_reached_says_nothing_about_the_program() -> None:
    """ssh's own 255: the program may well be there, and "install it" would be wrong advice."""
    shell = ScriptedShell()
    shell.answer(
        ["sh", "-c", "command -v claude"], "ssh: connect to host studio: timed out", code=255
    )

    with pytest.raises(PluginFailed) as refused:
        await made(shell)["claude"].missing()

    assert "ssh: connect to host studio: timed out" in refused.value.message


async def test_the_program_of_the_settings_is_asked_for() -> None:
    shell = ScriptedShell()
    options = ClaudeCodeOptions(cli=["/opt/my tools/claude", "--verbose"])

    found = await ClaudeCode(options, shell=shell, clock=FakeClock()).missing()

    assert found == "/opt/my tools/claude"
    assert shell.runs == [["sh", "-c", "command -v '/opt/my tools/claude'"]]


async def test_a_command_without_a_program_says_so() -> None:
    runner = CommandRunner(CommandRunnerOptions(), shell=ScriptedShell(), clock=FakeClock())

    assert await runner.missing() == "command"
