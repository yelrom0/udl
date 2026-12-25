"""The AI setup prompt and steps (65.3)."""

from __future__ import annotations

from pathlib import Path

from udl.people.ai_setup import MCP_NAME, WHAT_IS_UDL, read_operation, setup_for

ROOT = Path(__file__).resolve().parents[3]
PEOPLE = ROOT / "docs" / "people.md"


def test_a_hub_setup_names_its_workspace_address_and_check_operation() -> None:
    setup = setup_for(base_url="https://hub.example.com/", workspace="default", hub=True)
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
        "codex",
        "opencode",
        "other",
        "another-computer",
    ]
    for program in setup.programs:
        assert program.steps
        for step in program.steps:
            assert step in setup.text
        if program.note is not None:
            assert program.note in setup.text


def test_a_standalone_setup_uses_udl_mcp_and_get_status() -> None:
    setup = setup_for(base_url=None, workspace="default", hub=False)
    assert setup.address == "udl mcp"
    assert setup.check_operation == "get_status"
    assert setup.hub is False
    assert "`udl mcp`" in setup.text
    assert "`get_status`" in setup.text
    assert "no key needed" in setup.text
    assert "claude mcp add udl -- udl mcp" in setup.text
    assert "codex mcp add udl -- udl mcp" in setup.text
    assert "opencode mcp add udl -- udl mcp" in setup.text
    assert "not reachable" not in setup.text
    assert "reachable only on this machine" in setup.text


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
        "password",
        "Alice Example",
        "alice@example.com",
        "token",
        "Authorization",
        "Bearer",
    ):
        assert secret not in text
    assert "@" not in text
    assert "key" not in text.lower()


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
                assert step in guide, f"docs/people.md is missing {program.name}: {step}"
        assert setup.address in guide or setup.address == "udl mcp"
    assert "udl setup" in guide
