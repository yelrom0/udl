"""`udl setup`: the prompt and steps that connect an AI program (65.3)."""

from __future__ import annotations

import json

import pytest

from support.cli import CLI
from support.interfaces import Harness
from udl.people.ai_setup import NO_PUBLIC_ADDRESS, setup_for


@pytest.fixture
def cli(harness: Harness) -> CLI:
    return CLI(harness)


def test_setup_prints_the_prompt_and_its_steps_as_json(cli: CLI) -> None:
    result = cli("setup", "--json")
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["text"].startswith("You are connecting an AI program to udl.")
    assert body["available"] is True
    assert body["hub"] is False
    assert body["check_operation"] == "get_status"
    assert body["address"] == "udl mcp"
    assert "claude mcp add udl -- udl mcp" in body["text"]
    assert [program["key"] for program in body["programs"]] == [
        "claude-code",
        "codex",
        "opencode",
        "gemini",
        "other",
        "no-mcp",
    ]
    for program in body["programs"]:
        assert program["name"]
        for step in program["steps"]:
            assert step["command"] is not None or step["text"] is not None
            if step["command"] is not None:
                assert step["command"] in body["text"]
            if step["text"] is not None:
                assert step["text"] in body["text"]
    for secret in ("udl_pat_", "Authorization", "Bearer", "@"):
        assert secret not in body["text"]


def test_setup_prints_the_prompt_as_text(cli: CLI) -> None:
    result = cli("setup")
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("You are connecting an AI program to udl.")
    assert "udl is a tool and hub" in result.stdout
    assert "`get_status`" in result.stdout


def test_setup_without_a_public_address_prints_one_sentence_and_no_steps() -> None:
    setup = setup_for(base_url=None, workspace="default", hub=True)
    assert setup.available is False
    assert setup.text == NO_PUBLIC_ADDRESS
    assert setup.programs == []
