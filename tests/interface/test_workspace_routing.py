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

# Local Imports
from pydantic import SecretStr
from typer.testing import CliRunner

from support.api import BASE_URL
from support.clock import FakeClock
from support.engine import registry, settings
from udl.automations.models import SetScheduleRequest
from udl.config import APISettings, AutomationsSettings, Settings
from udl.core.jobs import InstanceLock
from udl.core.service import UDLService
from udl.errors import ErrorCode
from udl.hub.config import HubSettings
from udl.hub.records import Workspace, WorkspaceStatus
from udl.hub.services import WorkspaceServices
from udl.interfaces.api.app import create_app
from udl.interfaces.cli.app import app as cli_app
from udl.interfaces.cli.commands import browser
from udl.people.permissions import BUILT_IN_ROLES
from udl.people.policy import Statement
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.records import Agent as AgentRecord
from udl.plugins.apps.orch.records import AgentRecords
from udl.plugins.apps.orch.tokens import issue_token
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


def hub_config(tmp_path: Path, *, api_key: str | None = None) -> Settings:
    fields: dict[str, Any] = {
        "hub": hub_settings(tmp_path),
        "automations": AutomationsSettings(
            enabled=False, scripts_dir=tmp_path / "scripts", timezone="UTC"
        ),
    }
    if api_key is not None:
        fields["api"] = APISettings(api_key=SecretStr(api_key))
    return settings(tmp_path, **fields)


def plugins() -> PluginRegistry:
    found = registry()
    found.register(DATABASES, SQLitePlugin)
    return found


class Hub:
    """A hub with seeded workspaces and a service factory for each."""

    def __init__(self, tmp_path: Path, *, api_key: str | None = None) -> None:
        self.tmp_path = tmp_path
        self.clock = FakeClock()
        self.registry = plugins()
        self.settings = hub_config(tmp_path, api_key=api_key)
        self.api_key = api_key
        self.calls = 0
        self.app: Any = None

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
        self.app = made
        transport = httpx.ASGITransport(app=made)
        async with (
            made.router.lifespan_context(made),
            httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
        ):
            if self.api_key is not None:
                client.headers["X-API-Key"] = self.api_key
            yield client


@pytest.fixture
async def hub(tmp_path: Path) -> Hub:
    found = Hub(tmp_path, api_key="s3cret")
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


def mcp_headers(api_key: str | None = None) -> dict[str, str]:
    return {**MCP_HEADERS, **({"X-API-Key": api_key} if api_key else {})}


async def mcp_session(
    client: httpx.AsyncClient, path: str, api_key: str | None = None
) -> dict[str, str]:
    started = await client.post(path, json=INITIALIZE, headers=mcp_headers(api_key))
    assert started.status_code == 200, started.text
    session = {"mcp-session-id": started.headers.get("mcp-session-id", "")}
    await client.post(
        path,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers={**mcp_headers(api_key), **session},
    )
    return session


async def mcp_call(
    client: httpx.AsyncClient,
    path: str,
    session: dict[str, str],
    name: str,
    api_key: str | None = None,
) -> dict[str, Any]:
    response = await client.post(
        path,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": name, "arguments": {}},
        },
        headers={**mcp_headers(api_key), **session},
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


async def test_mcp_answers_a_suspended_workspace(hub: Hub) -> None:
    async with hub.client() as client:
        session = await mcp_session(client, "/w/off/mcp")
        answer = await mcp_call(client, "/w/off/mcp", session, "list_schedules")

    assert answer["result"]["isError"] is True
    assert "not_allowed" in answer["result"]["content"][0]["text"]


def test_the_cli_answers_an_unknown_or_suspended_workspace(hub: Hub) -> None:
    config = write_config(hub.tmp_path)
    runner = CliRunner()

    unknown = runner.invoke(
        cli_app,
        ["--config", str(config), "-W", "nope", "schedules", "list", "--json"],
        obj=hub.make_service,
        env={"COLUMNS": "200"},
    )
    suspended = runner.invoke(
        cli_app,
        ["--config", str(config), "-W", "off", "schedules", "list", "--json"],
        obj=hub.make_service,
        env={"COLUMNS": "200"},
    )

    assert unknown.exit_code == 1
    assert "No workspace called 'nope'" in unknown.output
    assert suspended.exit_code == 1
    assert "suspended" in suspended.output


async def test_a_made_up_agent_token_is_refused_without_starting_unknown_or_suspended(
    hub: Hub,
) -> None:
    async with hub.client() as client:
        before = hub.calls
        for workspace in ("nope", "off"):
            refused = await client.get(
                "/schedules",
                headers={"X-UDL-Workspace": workspace, "X-API-Key": "udl_agent_made_up"},
            )
            assert refused.status_code == 401
        assert hub.calls == before
        assert "off" not in hub.app.state.workspace_services._services
        assert "nope" not in hub.app.state.workspace_services._services
        active = await client.get(
            "/schedules",
            headers={"X-UDL-Workspace": "a", "X-API-Key": "udl_agent_made_up"},
        )
        assert active.status_code == 401


def test_the_cli_refuses_a_workspace_for_serve(hub: Hub) -> None:
    config = write_config(hub.tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        cli_app,
        ["--config", str(config), "-W", "b", "serve"],
        obj=hub.make_service,
        env={"COLUMNS": "200"},
    )
    assert result.exit_code == 2
    assert "serves every workspace" in result.output


def test_a_standalone_udl_refuses_another_workspace_on_the_cli(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        "[[db.connections]]\n"
        'name = "local"\n'
        'plugin = "sqlite"\n'
        f'url = "sqlite:///{tmp_path / "udl.db"}"\n'
        "primary = true\n"
    )
    runner = CliRunner()
    result = runner.invoke(
        cli_app,
        ["--config", str(config), "-W", "acme", "schedules", "list", "--json"],
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == 2
    assert "isn't a hub" in result.output


async def test_a_standalone_udl_refuses_another_workspace_on_the_api(tmp_path: Path) -> None:
    found = settings(tmp_path, automations=AutomationsSettings(enabled=False))
    app = create_app(found)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        refused = await client.get("/schedules", headers={"X-UDL-Workspace": "acme"})
        allowed = await client.get("/schedules")

    assert refused.status_code == 404
    assert refused.json()["code"] == ErrorCode.DOES_NOT_EXIST
    assert allowed.status_code == 200


async def test_a_standalone_udl_refuses_another_workspace_on_mcp(tmp_path: Path) -> None:
    found = settings(tmp_path, automations=AutomationsSettings(enabled=False))
    app = create_app(found)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        refused = await client.post("/w/acme/mcp", json=INITIALIZE, headers=MCP_HEADERS)

    assert refused.status_code == 404
    assert refused.json()["code"] == ErrorCode.DOES_NOT_EXIST


async def test_an_agent_token_reaches_only_its_own_workspace_over_the_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        BUILT_IN_ROLES,
        "agent-worker",
        (Statement(effect="allow", permissions=("automations.read",)),),
    )
    hub = Hub(tmp_path, api_key="s3cret")
    await hub.seed()
    async with hub.client() as client:
        services = hub.app.state.workspace_services
        assert services is not None

        async def issue(workspace: str, agent: str) -> str:
            service = await services.get(workspace)
            agents = AgentRecords(AppRecords(service.db))
            await agents.save_agent(
                AgentRecord.model_validate({"name": agent, "title": agent, "runner": "fake"})
            )
            return await issue_token(service, agent)

        a_token = await issue("a", "agent-a")
        default_token = await issue("default", "agent-default")

        async def names(key: str, workspace: str | None = None) -> httpx.Response:
            headers = {"X-API-Key": key}
            if workspace is not None:
                headers["X-UDL-Workspace"] = workspace
            return await client.get("/schedules", headers=headers)

        for workspace, expected in (("a", "job-a"), ("b", "job-b"), ("default", "job-default")):
            answer = await names("s3cret", workspace)
            assert answer.status_code == 200, answer.text
            assert [one["name"] for one in answer.json()["schedules"]] == [expected]
        assert (await names("s3cret")).status_code == 200

        a_in_a = await names(a_token, "a")
        assert a_in_a.status_code == 200, a_in_a.text
        assert [one["name"] for one in a_in_a.json()["schedules"]] == ["job-a"]
        for workspace in ("b", "default", "nope", None):
            refused = await names(a_token, workspace)
            assert refused.status_code == 401, (workspace, refused.text)

        default_in_default = await names(default_token)
        assert default_in_default.status_code == 200, default_in_default.text
        assert [one["name"] for one in default_in_default.json()["schedules"]] == ["job-default"]
        for workspace in ("a", "b"):
            refused = await names(default_token, workspace)
            assert refused.status_code == 401, (workspace, refused.text)

        before = hub.calls
        client.headers.pop("X-API-Key", None)
        assert (await client.get("/schedules")).status_code == 401
        client.headers["X-API-Key"] = "s3cret"
        assert (await names("wrong")).status_code == 401
        assert hub.calls == before


async def test_an_agent_token_reaches_only_its_own_workspace_over_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        BUILT_IN_ROLES,
        "agent-worker",
        (Statement(effect="allow", permissions=("automations.read",)),),
    )
    hub = Hub(tmp_path, api_key="s3cret")
    await hub.seed()
    async with hub.client() as client:
        services = hub.app.state.workspace_services
        assert services is not None

        async def issue(workspace: str, agent: str) -> str:
            service = await services.get(workspace)
            agents = AgentRecords(AppRecords(service.db))
            await agents.save_agent(
                AgentRecord.model_validate({"name": agent, "title": agent, "runner": "fake"})
            )
            return await issue_token(service, agent)

        a_token = await issue("a", "agent-a")
        default_token = await issue("default", "agent-default")

        async def schedules(path: str, key: str) -> list[str] | int:
            started = await client.post(path, json=INITIALIZE, headers=mcp_headers(key))
            if started.status_code != 200:
                return started.status_code
            session = {"mcp-session-id": started.headers.get("mcp-session-id", "")}
            await client.post(
                path,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers={**mcp_headers(key), **session},
            )
            answer = await mcp_call(client, path, session, "list_schedules", key)
            return [one["name"] for one in answer["result"]["structuredContent"]["schedules"]]

        for workspace, expected in (("a", "job-a"), ("b", "job-b"), ("default", "job-default")):
            assert await schedules(f"/w/{workspace}/mcp", "s3cret") == [expected]
        assert await schedules("/mcp", "s3cret") == ["job-default"]

        assert await schedules("/w/a/mcp", a_token) == ["job-a"]
        for path in ("/w/b/mcp", "/mcp", "/w/nope/mcp"):
            assert await schedules(path, a_token) == 401
        assert await schedules("/mcp", default_token) == ["job-default"]
        for path in ("/w/a/mcp", "/w/b/mcp"):
            assert await schedules(path, default_token) == 401


def fake_browser_login(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Path]]:
    calls: list[tuple[str, Path]] = []

    async def login(
        url: str, *, profile_dir: Path, headless: bool = False, until: object = None
    ) -> list[object]:
        calls.append((url, profile_dir))
        return []

    monkeypatch.setattr(browser, "browser_login", login)
    return calls


def test_browser_login_on_a_hub_uses_the_workspace_s_profile(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = fake_browser_login(monkeypatch)
    profile = hub.tmp_path / "profile"
    config = write_config(hub.tmp_path)
    config.write_text(config.read_text() + f'\n[browser]\nprofile_dir = "{profile}"\n')
    result = CliRunner().invoke(
        cli_app,
        ["--config", str(config), "-W", "a", "browser", "login", "example.com"],
        obj=hub.make_service,
        env={"COLUMNS": "200"},
    )
    assert result.exit_code == 0, result.output
    assert calls == [("https://example.com/", profile.parent / "workspaces" / "a" / "profile")]


@pytest.mark.parametrize("workspace", ["nope", "../x"])
def test_browser_login_asks_the_hub_for_the_workspace(
    hub: Hub, monkeypatch: pytest.MonkeyPatch, workspace: str
) -> None:
    calls = fake_browser_login(monkeypatch)
    config = write_config(hub.tmp_path)
    result = CliRunner().invoke(
        cli_app,
        ["--config", str(config), "-W", workspace, "browser", "login", "example.com"],
        obj=hub.make_service,
        env={"COLUMNS": "200"},
    )
    assert result.exit_code == 1
    assert f"No workspace called '{workspace}'" in result.output
    assert calls == []


def test_browser_login_refuses_another_workspace_on_a_standalone_udl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = fake_browser_login(monkeypatch)
    config = tmp_path / "config.toml"
    config.write_text(
        "[[db.connections]]\n"
        'name = "local"\n'
        'plugin = "sqlite"\n'
        f'url = "sqlite:///{tmp_path / "udl.db"}"\n'
        "primary = true\n"
    )
    result = CliRunner().invoke(
        cli_app,
        ["--config", str(config), "-W", "acme", "browser", "login", "example.com"],
        env={"COLUMNS": "200"},
    )
    assert result.exit_code == 2
    assert "isn't a hub" in result.output
    assert calls == []
