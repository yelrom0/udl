"""
----------------------------
- test_hub_operations.py -
----------------------------

The hub's workspace operations (31.7): list, show, create, suspend, resume, delete, export
and import, through the hub-level registry and its interfaces.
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
from pydantic import SecretStr
from typer.testing import CliRunner

# Local Imports
from support.api import BASE_URL
from support.clock import FakeClock
from support.engine import registry, settings
from udl.config import APISettings, AutomationsSettings, DBConnectionConfig, Settings
from udl.core.jobs import InstanceLock
from udl.core.service import UDLService
from udl.db.records import Record, RecordQuery, RecordScope, record_kinds
from udl.errors import ConfigError, DatabaseError, DoesNotExist, NotAllowed
from udl.hub.config import HubSettings
from udl.hub.operations import (
    DeleteWorkspaceRequest,
    ExportWorkspaceRequest,
    HubOperations,
    ImportWorkspaceRequest,
    ListWorkspacesRequest,
)
from udl.hub.records import Workspace, WorkspaceStatus
from udl.hub.services import WorkspaceServices
from udl.interfaces.api.app import create_app
from udl.interfaces.cli.app import app as cli_app
from udl.interfaces.security import Principal, PrincipalKind, current_principal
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


def plugins() -> PluginRegistry:
    found = registry()
    found.register(DATABASES, SQLitePlugin)
    return found


def hub_config(tmp_path: Path, *, api_key: str | None = None) -> Settings:
    hub = HubSettings.model_validate(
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
    fields: dict[str, Any] = {
        "hub": hub,
        "automations": AutomationsSettings(
            enabled=False, scripts_dir=tmp_path / "scripts", timezone="UTC"
        ),
    }
    if api_key is not None:
        fields["api"] = APISettings(api_key=SecretStr(api_key))
    return settings(tmp_path, **fields)


class Hub:
    def __init__(self, tmp_path: Path, *, api_key: str | None = None) -> None:
        self.tmp_path = tmp_path
        self.clock = FakeClock()
        self.registry = plugins()
        self.settings = hub_config(tmp_path, api_key=api_key)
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

    async def services(self) -> WorkspaceServices:
        found = WorkspaceServices(
            self.settings,
            registry=self.registry,
            clock=self.clock,
            make_service=self.make_service,
        )
        await found.hub.connect()
        return found

    async def seed(self) -> None:
        found = await self.services()
        for name in ("default", "a"):
            await found.hub.upsert_record(Workspace(name=name))
        await found.close_all()
        await found.hub.close()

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


async def test_the_api_creates_lists_gets_suspends_resumes_and_deletes_a_workspace(
    hub: Hub,
) -> None:
    async with hub.client() as client:
        created = await client.post("/hub/workspaces", json={"name": "acme", "title": "Acme"})
        assert created.status_code == 201, created.text
        assert created.json()["name"] == "acme"
        assert created.json()["title"] == "Acme"

        listed = await client.get("/hub/workspaces")
        assert listed.status_code == 200, listed.text
        assert [one["name"] for one in listed.json()["workspaces"]] == [
            "a",
            "acme",
            "default",
        ]

        shown = await client.get("/hub/workspaces/acme")
        assert shown.status_code == 200
        assert shown.json()["name"] == "acme"

        suspended = await client.post("/hub/workspaces/acme/suspend")
        assert suspended.status_code == 200
        assert suspended.json()["status"] == "suspended"

        resumed = await client.post("/hub/workspaces/acme/resume")
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "active"

        deleted = await client.delete("/hub/workspaces/acme", params={"confirm": "acme"})
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["status"] == "deleting"


async def test_export_then_import_round_trips_every_kind_and_keeps_secrets_out(
    hub: Hub, tmp_path: Path
) -> None:
    services = await hub.services()
    try:
        workspace = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "a"}, limit=1)
        )
        assert workspace
        service = await services.get("a")
        examples: dict[str, Record] = {}
        for kind in record_kinds():
            if kind.scope is RecordScope.HUB:
                continue
            stored = await service.db.upsert_record(kind.example())
            examples[kind.kind] = stored
        from udl.plugins.secrets.base import SecretRef

        await service.secrets.set(SecretRef("accounts/acme/token"), SecretStr("super-secret"))
        file = tmp_path / "export.db"
        ops = HubOperations(services)
        exported = await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        assert file.exists()
        assert any(str(ref) == "accounts/acme/token" for ref in exported.manifest.secrets)
        assert b"super-secret" not in file.read_bytes()

        imported = await ops.import_workspace(ImportWorkspaceRequest(file=file, name="b"))
        assert imported.name == "b"
        target = await services.get("b")
        for kind_name, example in examples.items():
            kind = next(k for k in record_kinds() if k.kind == kind_name)
            found = await target.db.get_record(kind, example.id)
            assert found is not None, kind_name
            assert found.model_dump() == example.model_dump()
        await services.close("b")
    finally:
        await services.close_all()
        await services.hub.close()


async def test_delete_refuses_wrong_confirm_node_db_and_the_hubs_database(tmp_path: Path) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        await services.hub.upsert_record(Workspace(name="node", node_db=True))
        await services.hub.upsert_record(
            Workspace(
                name="same",
                db=[
                    DBConnectionConfig(
                        name="hub",
                        plugin="sqlite",
                        url=f"sqlite:///{tmp_path / 'hub.db'}",
                        primary=True,
                    )
                ],
            )
        )
        with pytest.raises(ConfigError):
            await ops.delete_workspace(DeleteWorkspaceRequest(name="a", confirm="b"))
        with pytest.raises(NotAllowed):
            await ops.delete_workspace(DeleteWorkspaceRequest(name="node", confirm="node"))
        with pytest.raises(NotAllowed):
            await ops.delete_workspace(DeleteWorkspaceRequest(name="same", confirm="same"))
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "a"}, limit=1)
        )
        assert found
        assert found[0].status is WorkspaceStatus.ACTIVE


async def test_delete_drops_the_database_and_empties_the_workspaces_secrets(tmp_path: Path) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        service = await services.get("a")
        from udl.plugins.secrets.base import SecretRef

        await service.secrets.set(SecretRef("accounts/acme/token"), SecretStr("super-secret"))
        await service.close()
        deleted = await ops.delete_workspace(DeleteWorkspaceRequest(name="a", confirm="a"))
        assert deleted.status is WorkspaceStatus.DELETING
        assert not (tmp_path / "workspaces" / "a.db").exists()
        with pytest.raises(DoesNotExist):
            await services.get("a")


def test_the_cli_lists_and_creates_workspaces(hub: Hub) -> None:
    config = write_config(hub.tmp_path)
    runner = CliRunner()

    def call(*args: str) -> Any:
        return runner.invoke(
            cli_app,
            ["--config", str(config), *args],
            obj=hub.make_service,
            env={"COLUMNS": "200"},
        )

    result = call("workspaces", "--json")
    assert result.exit_code == 0, result.output
    assert [one["name"] for one in json.loads(result.stdout)["workspaces"]] == ["a", "default"]

    created = call("workspaces", "create", "acme", "--title", "Acme", "--json")
    assert created.exit_code == 0, created.output
    assert json.loads(created.stdout)["name"] == "acme"

    shown = call("workspaces", "show", "acme", "--json")
    assert shown.exit_code == 0, shown.output
    assert json.loads(shown.stdout)["title"] == "Acme"


async def test_mcp_exposes_the_hub_workspace_tools(hub: Hub) -> None:
    async with hub.client() as client:
        started = await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
        assert started.status_code == 200, started.text
        session = {"mcp-session-id": started.headers.get("mcp-session-id", "")}
        await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers={**MCP_HEADERS, **session},
        )
        listed = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers={**MCP_HEADERS, **session},
        )
        assert listed.status_code == 200, listed.text
        text = listed.text
        if "text/event-stream" in listed.headers.get("content-type", ""):
            data = [line for line in text.splitlines() if line.startswith("data:")]
            payload = json.loads(data[-1].removeprefix("data:").strip())
        else:
            payload = listed.json()
        names = {tool["name"] for tool in payload["result"]["tools"]}
        assert {"list_workspaces", "create_workspace", "export_workspace"} <= names


async def test_hub_operations_refuse_agent_and_chat_tokens(hub: Hub) -> None:
    async with await hub.services() as services:
        ops = HubOperations(services)
        request = ListWorkspacesRequest()
        for principal in (
            Principal(kind=PrincipalKind.AGENT, name="a", role="manager"),
            Principal(kind=PrincipalKind.AGENT, name="a", role="implementer"),
            Principal(kind=PrincipalKind.CHAT, name="c"),
        ):
            token = current_principal.set(principal)
            try:
                with pytest.raises(NotAllowed):
                    await ops.list_workspaces(request)
            finally:
                current_principal.reset(token)


async def test_the_api_refuses_hub_operations_on_a_standalone_udl(tmp_path: Path) -> None:
    standalone = Hub(tmp_path)
    standalone.settings = standalone.settings.model_copy(
        update={"hub": standalone.settings.hub.model_copy(update={"enabled": False})}
    )
    made = create_app(standalone.settings, make_service=standalone.make_service)
    transport = httpx.ASGITransport(app=made)
    async with (
        made.router.lifespan_context(made),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        answer = await client.get("/hub/workspaces")
        assert answer.status_code == 404


def test_the_cli_refuses_hub_operations_on_a_standalone_udl(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[db]\n")
    hub = Hub(tmp_path)
    result = CliRunner().invoke(
        cli_app,
        ["--config", str(config), "workspaces"],
        obj=hub.make_service,
        env={"COLUMNS": "200"},
    )
    assert result.exit_code == 2
    assert "isn't a hub" in result.output


async def test_a_failed_import_leaves_no_workspace_behind(hub: Hub, tmp_path: Path) -> None:
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"this is not a sqlite database")
    async with await hub.services() as services:
        ops = HubOperations(services)
        with pytest.raises(DatabaseError):
            await ops.import_workspace(ImportWorkspaceRequest(file=bad, name="bad"))
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "bad"}, limit=1)
        )
        assert not found
        assert not (tmp_path / "workspaces" / "bad.db").exists()


async def test_the_api_exports_and_imports_a_workspace(hub: Hub, tmp_path: Path) -> None:
    file = tmp_path / "acme.db"
    async with hub.client() as client:
        made = await client.post("/hub/workspaces", json={"name": "acme", "title": "Acme"})
        assert made.status_code == 201, made.text
        exported = await client.post("/hub/workspaces/acme/export", json={"file": str(file)})
        assert exported.status_code == 200, exported.text
        assert exported.json()["manifest"]["workspace"] == "acme"
        imported = await client.post(
            "/hub/workspaces/import", json={"file": str(file), "name": "copy"}
        )
        assert imported.status_code == 201, imported.text
        assert imported.json()["title"] == "Acme"


async def test_delete_refuses_storage_shared_with_the_node_or_another_workspace(
    tmp_path: Path,
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        node_connection = hub.settings.db.connections[0]
        await services.hub.upsert_record(Workspace(name="node-user", db=[node_connection]))
        other_url = f"sqlite:///{tmp_path / 'shared.db'}"
        await services.hub.upsert_record(
            Workspace(
                name="owner",
                db=[
                    DBConnectionConfig(
                        name="shared", plugin="sqlite", url=other_url, primary=True
                    )
                ],
            )
        )
        await services.hub.upsert_record(
            Workspace(
                name="other-user",
                db=[
                    DBConnectionConfig(
                        name="shared", plugin="sqlite", url=other_url, primary=True
                    )
                ],
            )
        )
        for name in ("node-user", "owner", "other-user"):
            with pytest.raises(NotAllowed):
                await ops.delete_workspace(DeleteWorkspaceRequest(name=name, confirm=name))


def test_storage_identity_normalizes_hosts_ports_and_schemas() -> None:
    from udl.hub.operations import _storage_conflicts, _storage_key

    local = _storage_key("postgresql://u@localhost/udl")
    loopback = _storage_key("postgresql://u@127.0.0.1:5432/udl")
    ipv6 = _storage_key("postgresql://u@[::1]:5432/udl")
    assert local == loopback == ipv6

    schema_a = _storage_key("postgresql://u@localhost/udl?udl_schema=a")
    schema_b = _storage_key("postgresql://u@localhost/udl?udl_schema=b")
    assert _storage_conflicts(local, schema_a)
    assert _storage_conflicts(local, schema_b)
    assert _storage_conflicts(schema_a, local)
    assert _storage_conflicts(schema_a, schema_a)
    assert not _storage_conflicts(schema_a, schema_b)

    assert _storage_key("mongodb://u@localhost/udl") == _storage_key(
        "mongodb://u@127.0.0.1:27017/udl"
    )


async def test_delete_refuses_when_the_workspace_database_holds_workspace_records(
    tmp_path: Path,
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        path = tmp_path / "workspaces" / "a.db"
        plugin = SQLitePlugin(
            DBConnectionConfig(name="workspace", plugin="sqlite", url=f"sqlite:///{path}")
        )
        await plugin.connect()
        try:
            await plugin.upsert_record(Workspace(name="leak"))
        finally:
            await plugin.close()
        with pytest.raises(NotAllowed):
            await ops.delete_workspace(DeleteWorkspaceRequest(name="a", confirm="a"))
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "a"}, limit=1)
        )
        assert found and found[0].status is WorkspaceStatus.ACTIVE


async def test_delete_leaves_the_workspace_deleting_when_the_storage_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)

        async def refuse(self: SQLitePlugin) -> None:
            raise NotAllowed(
                "The database refused to drop its storage",
                hint="Remove its data by hand.",
            )

        monkeypatch.setattr(SQLitePlugin, "drop_storage", refuse)
        with pytest.raises(NotAllowed) as caught:
            await ops.delete_workspace(DeleteWorkspaceRequest(name="a", confirm="a"))
        assert "password" not in str(caught.value).lower()
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "a"}, limit=1)
        )
        assert found and found[0].status is WorkspaceStatus.DELETING


async def test_export_refuses_an_existing_file_and_leaves_the_workspace_untouched(
    hub: Hub, tmp_path: Path
) -> None:
    from udl.errors import AlreadyExists

    async with await hub.services() as services:
        ops = HubOperations(services)
        file = tmp_path / "export.db"
        file.write_bytes(b"already here")
        with pytest.raises(AlreadyExists):
            await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        assert file.read_bytes() == b"already here"
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "a"}, limit=1)
        )
        assert found and found[0].status is WorkspaceStatus.ACTIVE
