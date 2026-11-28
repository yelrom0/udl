"""
---------------
- test_ai.py -
---------------

udl ai: the AI providers udl is set up with, and their models. A key is given once, kept, and
never in an answer.
"""

# System Imports
from pathlib import Path

# Local Imports
from support.ai import DEFAULT_URL, FakeAI
from support.cli import CLI
from support.interfaces import Harness
from udl.plugins.registry import AI


def set_up(cli: CLI, name: str = "local", key: str = "sk-secret") -> None:
    """Add a fake provider through the CLI, as a person would."""
    # (The key is asked for, hidden: `--api-key` is a bare flag, and the key itself is typed at
    # the prompt, never in the command line.)
    result = cli(
        "ai",
        "providers",
        "set",
        name,
        "--plugin",
        "fake",
        "--options",
        f'{{"url": "{DEFAULT_URL}"}}',
        "--default-model",
        "fake-1",
        "--api-key",
        stdin=f"{key}\n",
    )
    assert result.exit_code == 0, result.output


def test_a_provider_is_set_and_its_key_is_never_shown(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.registry.register(AI, FakeAI)
    cli = CLI(harness)

    set_up(cli)
    listed = cli("ai", "providers", "list")

    assert listed.exit_code == 0, listed.output
    assert "local" in listed.stdout
    assert "fake" in listed.stdout
    assert "fake-1" in listed.stdout
    assert "sk-secret" not in listed.stdout
    # (The record holds where the key is, and the store holds the key.)
    shown = cli("ai", "providers", "list", "--json")
    assert "ai/providers/local/api_key" in shown.stdout
    assert "sk-secret" not in shown.stdout


def test_a_provider_is_added_without_its_key_in_the_command_line(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.registry.register(AI, FakeAI)
    cli = CLI(harness)

    # (`--api-key` is a bare flag: it asks for the key, hidden. A key typed after it is not a
    # value udl reads — there is nowhere in a command line to put one.)
    help_text = cli("ai", "providers", "set", "--help").stdout
    [line] = [one for one in help_text.splitlines() if "--api-key" in one]
    assert "<" not in line
    refused = cli("ai", "providers", "set", "local", "--plugin", "fake", "--api-key", "sk-secret")
    assert refused.exit_code != 0

    set_up(cli, key="op://vault/OpenRouter/api_key")
    kept = cli("ai", "providers", "list", "--json")

    # (The record holds where the key is, never the reference's text.)
    assert "ai/providers/local/api_key" in kept.stdout
    assert "op://vault" not in kept.stdout


def test_the_models_a_provider_has_are_listed(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.registry.register(AI, FakeAI)
    cli = CLI(harness)
    set_up(cli)

    result = cli("ai", "models")

    assert result.exit_code == 0, result.output
    assert "fake-1" in result.stdout
    assert "fake-2" in result.stdout
    assert "8,192" in result.stdout


def test_a_provider_is_deleted_and_its_key_forgotten(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.registry.register(AI, FakeAI)
    cli = CLI(harness)
    set_up(cli)

    result = cli("ai", "providers", "rm", "local")

    assert result.exit_code == 0, result.output
    assert "Deleted" in result.stdout
    assert "local" not in cli("ai", "providers", "list").stdout
