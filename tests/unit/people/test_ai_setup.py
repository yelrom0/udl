"""The AI setup prompt and steps (65.3)."""

from __future__ import annotations

from pathlib import Path

from udl.people.ai_setup import (
    MCP_NAME,
    NO_PUBLIC_ADDRESS,
    WHAT_IS_UDL,
    AIStep,
    describe_step,
    read_operation,
    setup_for,
)
from udl.people.permissions import connect_refusal_message

ROOT = Path(__file__).resolve().parents[3]
PEOPLE = ROOT / "docs" / "people.md"
HELP = ROOT / "tests" / "fixtures" / "ai-setup"


def test_a_hub_setup_names_its_workspace_address_and_check_operation() -> None:
    setup = setup_for(base_url="https://hub.example.com/", workspace="default", hub=True)
    assert setup.available is True
    assert setup.address == "https://hub.example.com/w/default/mcp"
    assert setup.workspace == "default"
    assert setup.hub is True
    assert setup.check_operation == "get_me"
    assert WHAT_IS_UDL in setup.text
    assert setup.address in setup.text
    assert "Workspace: default" in setup.text
    assert "`get_me`" in setup.text
    assert [program.key for program in setup.programs] == [
        "claude-code",
        "claude-ai",
        "claude-code-app",
        "codex",
        "opencode",
        "gemini",
        "other",
        "no-mcp",
        "another-computer",
    ]
    for program in setup.programs:
        for step in program.steps:
            assert describe_step(step) in setup.text
            assert (step.command is not None) != (step.text is not None) or (
                step.command is not None and step.text is not None
            )
        if program.note is not None:
            assert program.note in setup.text
    assert setup.programs[0].steps
    assert setup.programs[-2].key == "no-mcp"
    assert setup.programs[-2].steps == []
    assert "udl` command" in (setup.programs[-2].note or "")


def test_the_prompt_numbers_what_the_ai_does_and_gives_the_rules() -> None:
    setup = setup_for(base_url="https://hub.example.com", workspace="default", hub=True)
    text = setup.text
    for expected in (
        "Do this, in order:",
        "1. Say in two sentences what udl is.",
        "2. Find out which program you are and whether you run on this computer.",
        "3. Connect this program with its steps below, and no other program.",
        "4. Check the connection by calling the `get_me` tool.",
        "5. Say what now works, or what failed and that Settings → Account goes on by hand.",
        "Change nothing else on this computer.",
        "Never ask for a password, a token or the address from the sign-in page in the chat",
        "the person enters those in the browser or their own terminal.",
    ):
        assert expected in text


def test_another_computer_gives_only_what_differs() -> None:
    setup = setup_for(base_url="https://hub.example.com", workspace="default", hub=True)
    another = next(program for program in setup.programs if program.key == "another-computer")
    assert another.steps == [
        AIStep(command="claude mcp login --no-browser udl"),
        AIStep(command="codex mcp login --no-browser udl"),
        AIStep(command="opencode mcp auth udl", text="Run it where the browser is."),
    ]
    assert "same add commands" in (another.note or "")


def test_a_standalone_setup_uses_udl_mcp_and_get_status() -> None:
    setup = setup_for(base_url=None, workspace="default", hub=False)
    assert setup.available is True
    assert setup.address == "udl mcp"
    assert setup.check_operation == "get_status"
    assert setup.hub is False
    assert "`udl mcp`" in setup.text
    assert "`get_status`" in setup.text
    assert "no key needed" in setup.text
    assert "claude mcp add udl -- udl mcp" in setup.text
    assert "codex mcp add udl -- udl mcp" in setup.text
    assert "opencode mcp add udl -- udl mcp" in setup.text
    assert "gemini mcp add udl udl mcp" in setup.text
    assert [program.key for program in setup.programs] == [
        "claude-code",
        "codex",
        "opencode",
        "gemini",
        "other",
        "no-mcp",
    ]
    assert "not reachable" not in setup.text
    assert "reachable only on this machine" in setup.text


def test_two_workspaces_get_their_own_addresses() -> None:
    first = setup_for(base_url="https://hub.example.com", workspace="default", hub=True)
    second = setup_for(base_url="https://hub.example.com", workspace="other", hub=True)
    assert first.address == "https://hub.example.com/w/default/mcp"
    assert second.address == "https://hub.example.com/w/other/mcp"
    assert "claude mcp add --transport http udl https://hub.example.com/w/other/mcp" in (
        second.text
    )


def test_a_hub_without_a_public_address_shows_one_sentence_and_no_steps() -> None:
    for base_url in (None, "", "http://0.0.0.0:8765", "http://[::]:8765"):
        setup = setup_for(base_url=base_url, workspace="default", hub=True)
        assert setup.available is False
        assert setup.text == NO_PUBLIC_ADDRESS
        assert setup.address == ""
        assert setup.programs == []
        assert "Do this, in order:" not in setup.text


def test_a_person_who_may_not_connect_programs_sees_the_refusal_sentence() -> None:
    setup = setup_for(
        base_url="https://hub.example.com", workspace="default", hub=True, allowed=False
    )
    assert setup.available is False
    assert setup.text == connect_refusal_message("default")
    assert setup.programs == []


def test_the_prompt_never_holds_a_token_key_name_or_email() -> None:
    setup = setup_for(
        base_url="https://hub.example.com",
        workspace="default",
        hub=True,
    )
    text = setup.text
    for secret in (
        "udl_pat_1234567890",
        "s3cret",
        "Alice Example",
        "alice@example.com",
        "Authorization",
        "Bearer",
    ):
        assert secret not in text
    assert "@" not in text


def test_every_program_step_matches_the_recorded_help() -> None:
    """The help fixtures were recorded with a temporary home folder, so nothing from the
    person's own configuration is in them."""
    hub = setup_for(base_url="https://hub.example.com", workspace="default", hub=True)
    local = setup_for(base_url=None, workspace="default", hub=False)
    fixtures = {
        "claude mcp add": (HELP / "claude-mcp-add-help.txt").read_text(encoding="utf-8"),
        "claude mcp login": (HELP / "claude-mcp-login-help.txt").read_text(encoding="utf-8"),
        "codex mcp add": (HELP / "codex-mcp-add-help.txt").read_text(encoding="utf-8"),
        "codex mcp login": (HELP / "codex-mcp-login-help.txt").read_text(encoding="utf-8"),
        "opencode mcp add": (HELP / "opencode-mcp-add-help.txt").read_text(encoding="utf-8"),
        "opencode mcp auth": (HELP / "opencode-mcp-auth-help.txt").read_text(encoding="utf-8"),
    }
    for setup in (hub, local):
        for program in setup.programs:
            for step in program.steps:
                if step.command is None:
                    continue
                for prefix, help_text in fixtures.items():
                    if not step.command.startswith(prefix + " "):
                        continue
                    for word in step.command.split():
                        if word.startswith("--"):
                            assert word in help_text, f"{word} is not in {prefix} --help"
                    assert MCP_NAME in step.command
                    break
    for command in ("claude mcp add", "codex mcp add", "opencode mcp add"):
        assert any(
            step.command is not None and step.command.startswith(command + " ")
            for program in hub.programs
            for step in program.steps
        )
        assert any(
            step.command is not None and step.command.startswith(command + " ")
            for program in local.programs
            for step in program.steps
        )
    for command in ("claude mcp login", "codex mcp login", "opencode mcp auth"):
        assert any(
            step.command is not None and step.command.startswith(command + " ")
            for program in hub.programs
            for step in program.steps
        )
    assert any(
        step.command is not None and "--no-browser" in step.command
        for step in hub.programs[-1].steps
    )


def test_the_read_operation_is_one_function() -> None:
    assert read_operation(hub=True) == "get_me"
    assert read_operation(hub=False) == "get_status"
    assert MCP_NAME == "udl"


def test_the_people_guide_shows_every_step_the_code_shows() -> None:
    guide = PEOPLE.read_text(encoding="utf-8")
    for setup in (
        setup_for(base_url="https://hub.example", workspace="default", hub=True),
        setup_for(base_url=None, workspace="default", hub=False),
    ):
        for program in setup.programs:
            for step in program.steps:
                if step.command is not None:
                    assert step.command in guide, (
                        f"docs/people.md is missing {program.name}: {step.command}"
                    )
                if step.text is not None:
                    assert step.text in guide, (
                        f"docs/people.md is missing {program.name}: {step.text}"
                    )
        assert setup.address in guide or setup.address == "udl mcp"
    assert "udl setup" in guide
    assert NO_PUBLIC_ADDRESS in guide
