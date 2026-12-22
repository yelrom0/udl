"""
-----------------------------
- test_workspace_routing.py -
-----------------------------

Choosing a workspace on a hub (31.6): the API's X-UDL-Workspace header, MCP's
/w/{workspace}/mcp path (and /mcp for the default workspace), and the CLI's --workspace /
-W / $UDL_WORKSPACE each reach the workspace asked for, and an unknown or suspended one is
answered as DoesNotExist / NotAllowed.
"""

# System Imports
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

# Package Imports
import httpx
import pytest
from typer.testing import CliRunner

# Local Imports
from support.api import BASE_URL
from support.clock import FakeClock
from support.engine import registry, settings
from udl.automations.models import SetScheduleRequest
from udl.config import AutomationsSettings, Settings
from udl.core.jobs import InstanceLock
from udl.core.service import UDLService
from udl.errors import ErrorCode
from udl.hub.config import HubSettings
from udl.hub.records import Workspace, WorkspaceStatus
from udl.hub.services import WorkspaceServices
from udl.interfaces.api.app import create_app
from udl.interfaces.cli.app import app as cli_app
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import DATABASES, PluginRegistry

MCP_HEADERS = {"Accept": "application/json, text/event-stream"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


def hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [
                {
                    "name": "hub",
                    "plugin": "sqlite",
                    "url": f"sqlite:///{tmp_path / 'hub.db'}",
                    "primary": True,
                }
            ],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
            "max_active_runtimes": 10,
        }
    )


def hub_config(tmp_path: Path) -> Settings:
    return settings(
        tmp_path,
        hub=hub_settings(tmp_path),
        automations=AutomationsSettings(
            enabled=False, scripts_dir=tmp_path / "scripts", timezone="UTC"
        ),
    )


def plugins() -> PluginRegistry:
    found = registry()
    found.register(DATABASES, SQLitePlugin)
    return found


class Hub:
    """A hub with seeded workspaces and a service factory for each."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.clock = FakeClock()
        self.registry = plugins()
        self.settings = hub_config(tmp_path)
        self.calls = 0

    def make_service(self, config: Settings) -> UDLService:
        self.calls += 1
        return UDLService(
            config,
            registry=self.registry,
            clock=self.clock,
            lock=InstanceLock(self.tmp_path / f"lock-{self.calls}"),
            progress_interval=0,
        )

    async def seed(self) -> None:
        services = WorkspaceServices(
            self.settings,
            registry=self.registry,
            clock=self.clock,
            make_service=self.make_service,
        )
        await services.hub.connect()
        for name in ("default", "a", "b"):
            await services.hub.upsert_record(Workspace(name=name))
        await services.hub.upsert_record(Workspace(name="off", status=WorkspaceStatus.SUSPENDED))
        for name in ("default", "a", "b"):
            service = await services.get(name)
            await service.set_schedule(
                SetScheduleRequest(name=f"job-{name}", cron="* * * * *", actions=[])
            )
            await service.close()
        await services.close_all()
        await services.hub.close()

    @asynccontextmanager
    async def client(self) -> AsyncGenerator[httpx.AsyncClient]:
        made = create_app(self.settings, make_service=self.make_service)
        transport = httpx.ASGITransport(app=made)
        async with (
            made.router.lifespan_context(made),
            httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
        ):
            yield client


@pytest.fixture
async def hub(tmp_path: Path) -> Hub:
    found = Hub(tmp_path)
    await found.seed()
    return found


async def test_the_api_reaches_the_workspace_the_header_names(hub: Hub) -> None:
    async with hub.client() as client:
        a = await client.get("/schedules", headers={"X-UDL-Workspace": "a"})
        b = await client.get("/schedules", headers={"X-UDL-Workspace": "b"})
        default = await client.get("/schedules")

    assert a.status_code == 200, a.text
    assert [one["name"] for one in a.json()["schedules"]] == ["job-a"]
    assert [one["name"] for one in b.json()["schedules"]] == ["job-b"]
    assert [one["name"] for one in default.json()["schedules"]] == ["job-default"]


async def test_the_api_answers_an_unknown_or_suspended_workspace(hub: Hub) -> None:
    async with hub.client() as client:
        missing = await client.get("/schedules", headers={"X-UDL-Workspace": "nope"})
        suspended = await client.get("/schedules", headers={"X-UDL-Workspace": "off"})

    assert missing.status_code == 404
    assert missing.json()["code"] == ErrorCode.DOES_NOT_EXIST
    assert suspended.status_code == 403
    assert suspended.json()["code"] == ErrorCode.NOT_ALLOWED


async def mcp_session(client: httpx.AsyncClient, path: str) -> dict[str, str]:
    started = await client.post(path, json=INITIALIZE, headers=MCP_HEADERS)
    assert started.status_code == 200, started.text
    session = {"mcp-session-id": started.headers.get("mcp-session-id", "")}
    await client.post(
        path,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers={**MCP_HEADERS, **session},
    )
    return session


async def mcp_call(
    client: httpx.AsyncClient, path: str, session: dict[str, str], name: str
) -> dict[str, Any]:
    response = await client.post(
        path,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": name, "arguments": {}},
        },
        headers={**MCP_HEADERS, **session},
    )
    assert response.status_code == 200, response.text
    if "text/event-stream" not in response.headers.get("content-type", ""):
        return response.json()
    for line in response.text.splitlines():
        if line.startswith("data:"):
            return json.loads(line.removeprefix("data:").strip())
    raise AssertionError(response.text)


async def test_mcp_reaches_the_workspace_the_path_names(hub: Hub) -> None:
    async with hub.client() as client:
        a_session = await mcp_session(client, "/w/a/mcp")
        a = await mcp_call(client, "/w/a/mcp", a_session, "list_schedules")
        b_session = await mcp_session(client, "/w/b/mcp")
        b = await mcp_call(client, "/w/b/mcp", b_session, "list_schedules")
        default_session = await mcp_session(client, "/mcp")
        default = await mcp_call(client, "/mcp", default_session, "list_schedules")

    assert [one["name"] for one in a["result"]["structuredContent"]["schedules"]] == ["job-a"]
    assert [one["name"] for one in b["result"]["structuredContent"]["schedules"]] == ["job-b"]
    assert [one["name"] for one in default["result"]["structuredContent"]["schedules"]] == [
        "job-default"
    ]


async def test_mcp_answers_an_unknown_workspace(hub: Hub) -> None:
    async with hub.client() as client:
        session = await mcp_session(client, "/w/nope/mcp")
        answer = await mcp_call(client, "/w/nope/mcp", session, "list_schedules")

    assert answer["result"]["isError"] is True
    assert "does_not_exist" in answer["result"]["content"][0]["text"]


def write_config(tmp_path: Path) -> Path:
    config = tmp_path / "config.toml"
    config.write_text(
        "[hub]\n"
        "enabled = true\n"
        f'workspace_db = "sqlite:///{tmp_path / "workspaces" / "{workspace}.db"}"\n'
        "[[hub.db]]\n"
        'name = "hub"\n'
        'plugin = "sqlite"\n'
        f'url = "sqlite:///{tmp_path / "hub.db"}"\n'
        "primary = true\n"
    )
    return config


def test_the_cli_reaches_the_workspace_the_option_and_environment_name(hub: Hub) -> None:
    config = write_config(hub.tmp_path)
    runner = CliRunner()

    def call(*args: str, env: dict[str, str] | None = None) -> list[str]:
        result = runner.invoke(
            cli_app,
            ["--config", str(config), *args],
            obj=hub.make_service,
            env={"COLUMNS": "200", **(env or {})},
        )
        assert result.exit_code == 0, result.output
        return [one["name"] for one in json.loads(result.stdout)["schedules"]]

    assert call("-W", "a", "schedules", "list", "--json") == ["job-a"]
    assert call("--workspace", "b", "schedules", "list", "--json") == ["job-b"]
    assert call("schedules", "list", "--json", env={"UDL_WORKSPACE": "b"}) == ["job-b"]
    assert call("schedules", "list", "--json") == ["job-default"]
