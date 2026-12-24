"""Found tests over the API, the CLI and MCP (63.8)."""

# System Imports
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr

# Local Imports
from support.api import client_for
from support.cli import CLI
from support.interfaces import Harness
from support.mcp import client_for as mcp_client_for
from support.runners import SharedRunner
from udl.config import APISettings
from udl.people.principals import current_principal
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    FoundTest,
    FoundTestRecords,
    Task,
    TaskRecords,
)
from udl.plugins.apps.orch.tokens import OrchTokens, issue_token
from udl.plugins.registry import APPS, RUNNERS

API_KEY = "s3cret"
_OTHER_TOKENS: dict[int, str] = {}


@pytest.fixture
async def harness(tmp_path: Path) -> Harness:
    found = Harness(tmp_path, api=APISettings(api_key=SecretStr(API_KEY)))
    found.registry.register(APPS, Orch)
    found.registry.register(RUNNERS, SharedRunner)
    async with found.service() as service:
        await service.call("orch_set_project", {"name": "udl", "title": "udl"})
        await service.call("orch_set_feature", {"key": "F", "title": "Feature"})
        records = AppRecords(service.db)
        await AgentRecords(records).save_agent(
            Agent(name="fake-a", title="Fake A", runner="shared")
        )
        await AgentRecords(records).save_agent(
            Agent(name="fake-b", title="Fake B", runner="shared")
        )
        await TaskRecords(records).save_task(
            Task(project="udl", feature="F", key="F-1.1", title="One", assignee="fake-a")
        )
        await TaskRecords(records).save_task(
            Task(project="udl", feature="F", key="F-1.2", title="Two", assignee="fake-b")
        )
        await FoundTestRecords(records).save(
            FoundTest(
                host="local",
                agent="fake-a",
                project="udl",
                task="F-1.1",
                name="unit",
                command="pytest -q",
                argv=["pytest", "-q"],
                first_seen=datetime.now(UTC),
                pids=[999999],
                starts=[1],
                worktree=str(tmp_path),
                unit="udl-session-fake-a-1",
                uid=0,
            )
        )
        task = await TaskRecords(records).task("udl", "F-1.1")
        assert task is not None
        other = await issue_token(service, "fake-b")
        _OTHER_TOKENS[id(found)] = other
    return found


async def test_the_api_lists_and_stops_a_found_test_and_refuses_another_agent(
    harness: Harness,
) -> None:
    async with client_for(harness) as client:
        listed = await client.post(
            "/plugins/orch/list_tests",
            headers={"X-API-Key": API_KEY},
            json={"project": "udl"},
        )
        assert listed.status_code == 200, listed.text
        assert [row["task"] for row in listed.json()["items"]] == ["F-1.1"]
        test_id = listed.json()["items"][0]["id"]
        refused = await client.post(
            "/plugins/orch/stop_test",
            headers={"X-API-Key": _OTHER_TOKENS[id(harness)]},
            json={"test": test_id},
        )
        assert refused.status_code == 403, refused.text
        stopped = await client.post(
            "/plugins/orch/stop_test",
            headers={"X-API-Key": API_KEY},
            json={"test": test_id},
        )
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["ended"] is False


async def test_mcp_offers_list_and_stop_found_test_and_refuses_another_agent(
    harness: Harness,
) -> None:
    async with mcp_client_for(harness) as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}
        assert {"orch_list_tests", "orch_stop_test"} <= tools
        listed = await client.call_tool("orch_list_tests", {"project": "udl"})
        assert "F-1.1" in str(listed)
        test_id = str(listed.structured_content["items"][0]["id"])
        async with harness.service() as service:
            token = current_principal.set(
                await OrchTokens(AppRecords(service.db)).principal_for(_OTHER_TOKENS[id(harness)])
            )
            try:
                refused = await client.call_tool("orch_stop_test", {"test": test_id})
            finally:
                current_principal.reset(token)
        assert "not yours" in str(refused).lower() or "refused" in str(refused).lower()


def test_the_cli_lists_and_stops_a_found_test(harness: Harness) -> None:
    import json

    cli = CLI(harness)
    listed = cli("orch", "tests", "list", "--project", "udl", "--json")
    assert listed.exit_code == 0, listed.output
    assert "F-1.1" in listed.output
    test_id = json.loads(listed.output)["items"][0]["id"]
    stopped = cli("orch", "tests", "stop", test_id, "--json")
    assert stopped.exit_code == 0, stopped.output
    assert '"ended": false' in stopped.output
