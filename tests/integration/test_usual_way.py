"""
---------------------------
- test_usual_way.py -
---------------------------

Which way an account is connected when nobody names one: a connected account's own on
`--reconnect`, and on the command line the first that needs no signed-in browser (62.1).
"""

# System Imports
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.cli import CLI
from support.github import BASE, FakeGitHub
from support.interfaces import Harness
from udl.integrations.accounts import usual_way
from udl.plugins.integrations.base import Account, ConnectMethod
from udl.plugins.integrations.github.plugin import GitHubIntegration
from udl.plugins.registry import INTEGRATIONS

TOKEN: str = "token-1"  # noqa: S105
REPOS: tuple[str, ...] = ("-O", 'repos=["acme/widgets"]', "-O", f"api_url={BASE}")


@pytest.fixture
def cli(tmp_path: Path) -> CLI:
    harness = Harness(tmp_path)
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    harness.http = FakeGitHub(token=TOKEN).http()
    return CLI(harness)


def test_github_asks_for_the_token_when_no_way_is_given(cli: CLI) -> None:
    result = cli("accounts", "add", "github", "work", *REPOS, stdin=f"{TOKEN}\n")

    assert result.exit_code == 0, result.output
    assert "github:work" in result.stdout


def test_a_token_account_is_connected_again_with_a_token(cli: CLI) -> None:
    first = cli(
        "accounts",
        "add",
        "github",
        "work",
        *REPOS,
        "--tokens-stdin",
        stdin=f'{{"token": "{TOKEN}"}}',
    )
    assert first.exit_code == 0, first.output

    # (as udl's own hint says it: `udl accounts add github <name> --reconnect`)
    result = cli("accounts", "add", "github", "work", "--reconnect", stdin=f"{TOKEN}\n")

    assert result.exit_code == 0, result.output
    assert "github:work" in result.stdout


def test_an_account_never_connected_has_no_way_of_its_own_yet() -> None:
    never = Account(
        integration="github", name="udl-app", method=ConnectMethod.APP, connected_at=None
    )

    assert usual_way(GitHubIntegration, tokens=False, existing=never) is ConnectMethod.TOKENS
