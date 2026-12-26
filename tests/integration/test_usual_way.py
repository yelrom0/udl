"""
---------------------------
- test_usual_way.py -
---------------------------

Which way an account is connected when nobody names one: a connected account's own on
`--reconnect`, and on the command line the first that needs no signed-in browser (62.1).
"""

# System Imports
import asyncio
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

# Package Imports
import pytest

# Local Imports
from support.cli import CLI
from support.github import BASE, FakeGitHub
from support.interfaces import Harness
from udl.integrations.accounts import usual_way
from udl.integrations.models import ConnectAccountRequest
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


def test_an_app_account_keeps_its_own_way_and_says_where_it_is_connected_again(
    tmp_path: Path,
) -> None:
    harness = Harness(tmp_path)
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    fake = FakeGitHub(token=TOKEN)
    harness.http = fake.http()

    async def connect() -> None:
        async with harness.service() as service:
            service.accounts.callback_url = "http://127.0.0.1:8765/accounts/callback"
            started = await service.connect_account(
                ConnectAccountRequest(
                    integration="github",
                    name="udl-app",
                    method=ConnectMethod.APP,
                    options={"api_url": BASE},
                )
            )
            assert started.authorization_url is not None
            assert started.manifest is not None
            state = parse_qs(urlsplit(started.authorization_url).query)["state"][0]
            fake.manifest("code-1", started.manifest)
            await service.accounts.complete({"code": "code-1", "state": state})

    asyncio.run(connect())
    cli = CLI(harness)

    result = cli("accounts", "add", "github", "udl-app", "--reconnect", stdin=f"{TOKEN}\n")

    # (It isn't asked for a token, which would make a token account of it.)
    assert result.exit_code == 2, result.output
    assert "udl serve" in result.output
    shown = json.loads(cli("accounts", "show", "github:udl-app", "--json").stdout)
    assert (shown["method"], shown["status"]) == ("app", "connected")
