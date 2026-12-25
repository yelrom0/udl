"""Guards are admin-only over the API, MCP and the CLI: an agent's token changes nothing (62.4)."""

# System Imports
import json
from pathlib import Path

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.api import client_for
from support.cli import CLI
from support.interfaces import Harness
from support.mcp import client_for as mcp_client_for
from udl.config import APISettings
from udl.interfaces.cli import common as cli_common
from udl.people.principals import Principal, current_principal
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import Guards
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import Agent, AgentRecords
from udl.plugins.apps.orch.tokens import OrchTokens, issue_token
from udl.plugins.registry import APPS

API_KEY = "s3cret"
_TOKENS: dict[int, str] = {}
_PRINCIPALS: dict[int, Principal] = {}


@pytest.fixture
async def harness(tmp_path: Path) -> Harness:
    found = Harness(tmp_path, api=APISettings(api_key=SecretStr(API_KEY)))
    found.registry.register(APPS, Orch)
    async with found.service() as service:
        await service.call("orch_set_project", {"name": "udl", "title": "udl"})
        await service.call(
            "orch_set_repo",
            {"project": "udl", "name": "r", "github": "a/b", "account": "github:work"},
        )
        records = AppRecords(service.db)
        await AgentRecords(records).save_agent(
            Agent(name="fake-a", title="Fake A", runner="shared")
        )
        _TOKENS[id(found)] = await issue_token(service, "fake-a")
        principal = await OrchTokens(AppRecords(service.db)).principal_for(_TOKENS[id(found)])
        assert principal is not None
        _PRINCIPALS[id(found)] = principal
    return found


async def _guards(harness: Harness) -> dict[str, object]:
    async with harness.service() as service:
        found = await service.call("orch_list_guards", {"project": "udl", "repo": "r"})
        assert isinstance(found, Guards)
        return dict(found.guards)


async def test_the_api_refuses_an_agents_token_for_guard_changes(harness: Harness) -> None:
    token = _TOKENS[id(harness)]
    async with client_for(harness) as client:
        set_answer = await client.post(
            "/plugins/orch/set_guard",
            headers={"X-API-Key": token},
            json={
                "project": "udl",
                "repo": "r",
                "name": "format",
                "guard": {"command": ["true"]},
            },
        )
        assert set_answer.status_code == 403, set_answer.text
        remove_answer = await client.post(
            "/plugins/orch/remove_guard",
            headers={"X-API-Key": token},
            json={"project": "udl", "repo": "r", "name": "gate"},
        )
        assert remove_answer.status_code == 403, remove_answer.text
    assert set(await _guards(harness)) == {"gate"}


async def test_mcp_refuses_an_agent_for_guard_changes(harness: Harness) -> None:
    async with mcp_client_for(harness) as client:
        async with harness.service() as service:
            token = current_principal.set(
                await OrchTokens(AppRecords(service.db)).principal_for(_TOKENS[id(harness)])
            )
            try:
                set_answer = await client.call_tool(
                    "orch_set_guard",
                    {
                        "project": "udl",
                        "repo": "r",
                        "name": "format",
                        "guard": {"command": ["true"]},
                    },
                )
                remove_answer = await client.call_tool(
                    "orch_remove_guard", {"project": "udl", "repo": "r", "name": "gate"}
                )
            finally:
                current_principal.reset(token)
        assert set_answer.is_error
        assert "may call" in str(set_answer).lower()
        assert remove_answer.is_error
        assert "may call" in str(remove_answer).lower()
    assert set(await _guards(harness)) == {"gate"}


def test_the_cli_refuses_an_agent_for_guard_changes(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = _PRINCIPALS[id(harness)]

    def as_agent(**_: object) -> Principal:
        return agent

    monkeypatch.setattr(cli_common, "Principal", as_agent)
    cli = CLI(harness)
    set_result = cli(
        "orch",
        "guards",
        "set",
        "--project",
        "udl",
        "--repo",
        "r",
        "--name",
        "format",
        "--guard",
        json.dumps({"command": ["true"]}),
        "--json",
    )
    remove_result = cli(
        "orch",
        "guards",
        "remove",
        "--project",
        "udl",
        "--repo",
        "r",
        "--name",
        "gate",
        "--json",
    )
    assert set_result.exit_code != 0
    assert remove_result.exit_code != 0
