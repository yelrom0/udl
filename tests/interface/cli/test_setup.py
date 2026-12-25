"""`udl setup`: the prompt and steps that connect an AI program (65.3)."""

from __future__ import annotations

import json

from support.cli import CLI


def test_setup_prints_the_prompt_and_its_steps_as_json(cli: CLI) -> None:
    result = cli("setup", "--json")
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["text"].startswith("You are connecting an AI program to udl.")
    assert body["hub"] is cli.remote
    assert body["check_operation"] == ("get_me" if cli.remote else "get_status")
    if cli.remote:
        assert body["address"] == "http://127.0.0.1:8765/w/default/mcp"
        assert (
            "claude mcp add --transport http udl http://127.0.0.1:8765/w/default/mcp"
            in body["text"]
        )
        assert [program["key"] for program in body["programs"]] == [
            "claude-code",
            "codex",
            "opencode",
            "other",
            "another-computer",
        ]
    else:
        assert body["address"] == "udl mcp"
        assert "claude mcp add udl -- udl mcp" in body["text"]
        assert [program["key"] for program in body["programs"]] == [
            "claude-code",
            "codex",
            "opencode",
            "other",
        ]
    for program in body["programs"]:
        assert program["name"]
        assert program["steps"]
        for step in program["steps"]:
            assert step in body["text"]
    for secret in ("udl_pat_", "Authorization", "Bearer", "@"):
        assert secret not in body["text"]


def test_setup_prints_the_prompt_as_text(cli: CLI) -> None:
    result = cli("setup")
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("You are connecting an AI program to udl.")
    assert "udl is a tool and hub" in result.stdout
    assert "`get_me`" in result.stdout if cli.remote else "`get_status`" in result.stdout
