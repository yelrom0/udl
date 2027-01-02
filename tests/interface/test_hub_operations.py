"""
----------------------------
- test_hub_operations.py -
----------------------------

The hub's workspace operations (31.7): list, show, create, suspend, resume, delete, export
and import, through the hub-level registry and its interfaces.
"""

# System Imports
import asyncio
import hashlib
import json
import os
import stat
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

# Package Imports
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from typer.testing import CliRunner

# Local Imports
from support.api import BASE_URL
from support.clock import FakeClock
from support.engine import registry, settings
from udl.audit.log import AuditLog
from udl.audit.models import AuditEntry, AuditOutcome, AuditSwitch, AuditVia, DecidedBy
from udl.automations.events import EventRecord
from udl.automations.models import SetScheduleRequest
from udl.automations.runtime import AutomationState
from udl.config import (
    APISettings,
    AutomationsSettings,
    DBConnectionConfig,
    DBSettings,
    Settings,
    data_dir,
)
from udl.core.jobs import InstanceLock
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.models import DownloadRecord, Site
from udl.db.records import Record, RecordQuery, RecordScope, record_kinds
from udl.errors import AlreadyExists, ConfigError, DatabaseError, DoesNotExist, NotAllowed
from udl.hub import operations as hub_operations_module
from udl.hub.config import HubSettings
from udl.hub.operations import (
    CreateWorkspaceRequest,
    DeleteWorkspaceRequest,
    ExportWorkspaceRequest,
    HubOperations,
    HubStatusRequest,
    ImportWorkspaceRequest,
    ListWorkspacesRequest,
    WorkspaceRequest,
    hub_operations,
)
from udl.hub.records import Workspace, WorkspaceStatus
from udl.hub.services import WorkspaceRuntimes, WorkspaceServices
from udl.interfaces.api.app import create_app
from udl.interfaces.cli.app import app as cli_app
from udl.people.memberships import Memberships
from udl.people.oauth_server import AuthorizationRequest, OAuthServer
from udl.people.operations import DeleteOAuthClientRequest
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import (
    AccessToken,
    Invite,
    Membership,
    OAuthClient,
    OAuthClientSource,
    OAuthGrant,
    Role,
    User,
    UserStatus,
)
from udl.people.tokens import AccessTokens
from udl.plugins.databases.base import DatabasePlugin
from udl.plugins.databases.memory import MemoryDatabase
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


def hub_config(
    tmp_path: Path,
    *,
    api_key: str | None = None,
    automations_enabled: bool = False,
    public_url: str | None = None,
) -> Settings:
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
            **({"public_url": public_url} if public_url is not None else {}),
        }
    )
    fields: dict[str, Any] = {
        "hub": hub,
        "automations": AutomationsSettings(
            enabled=automations_enabled, scripts_dir=tmp_path / "scripts", timezone="UTC"
        ),
    }
    if api_key is not None:
        fields["api"] = APISettings(api_key=SecretStr(api_key))
    return settings(tmp_path, **fields)


class Hub:
    def __init__(
        self,
        tmp_path: Path,
        *,
        api_key: str | None = None,
        automations_enabled: bool = False,
        public_url: str | None = None,
    ) -> None:
        self.tmp_path = tmp_path
        self.clock = FakeClock()
        self.registry = plugins()
        self.settings = hub_config(
            tmp_path,
            api_key=api_key,
            automations_enabled=automations_enabled,
            public_url=public_url,
        )
        self.calls = 0
        self.app: FastAPI | None = None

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
        self.app = made
        transport = httpx.ASGITransport(app=made)
        async with (
            made.router.lifespan_context(made),
            httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
        ):
            if self.settings.api.api_key is not None:
                client.headers["X-API-Key"] = self.settings.api.api_key.get_secret_value()
            yield client


async def wait_until(check: Callable[[], bool], *, limit: float = 10.0) -> None:
    deadline = time.monotonic() + limit
    while not check():
        if time.monotonic() >= deadline:
            raise AssertionError("the condition never became true")
        await asyncio.sleep(0.01)


@pytest.fixture
async def hub(tmp_path: Path) -> Hub:
    found = Hub(tmp_path, api_key="s3cret")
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
            if kind.scope is RecordScope.HUB or kind.kind.startswith("audit_"):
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


async def test_a_hub_workspace_writes_to_a_log_named_by_its_id(tmp_path: Path) -> None:
    from pydantic import ValidationError

    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        await services.hub.upsert_record(AuditSwitch(id=UUID(int=0), key="global", enabled=True))
        workspace = (
            await services.hub.list_records(Workspace, RecordQuery(where={"name": "a"}, limit=1))
        )[0]
        service = await services.get("a")
        with pytest.raises(ValidationError):
            await service.call("download", {"urls": []})
        entries = await AuditLog(service.db, str(workspace.id)).entries()
        assert [entry.action for entry in entries] == ["download"]
        assert entries[0].outcome is AuditOutcome.REFUSED
        assert await AuditLog(service.db, "a").entries() == []
        await service.close()


async def test_a_hub_operation_whose_audit_cannot_be_written_refuses_changes_until_it_can(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        await services.hub.upsert_record(AuditSwitch(id=UUID(int=0), key="global", enabled=True))
        ops = HubOperations(services)
        original = AuditLog.append
        fail = True

        async def failing(self: AuditLog, entry: AuditEntry) -> AuditEntry:
            if fail:
                raise DatabaseError("audit storage is down")
            return await original(self, entry)

        monkeypatch.setattr(AuditLog, "append", failing)
        created = await ops.call("create_workspace", CreateWorkspaceRequest(name="audited"))
        assert isinstance(created, Workspace)
        with pytest.raises(DatabaseError, match="audit log cannot be written"):
            await ops.call("create_workspace", CreateWorkspaceRequest(name="second"))

        fail = False
        second = await ops.call("create_workspace", CreateWorkspaceRequest(name="second"))
        assert isinstance(second, Workspace)
        entries = await AuditLog(services.hub, "hub").entries()
        assert [entry.action for entry in entries] == ["create_workspace", "create_workspace"]


async def test_a_hub_call_whose_audit_raises_an_unexpected_error_keeps_its_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.audit import writer

    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        await services.hub.upsert_record(AuditSwitch(id=UUID(int=0), key="global", enabled=True))
        ops = HubOperations(services)

        async def boom(*args: object, **kwargs: object) -> None:
            raise RuntimeError("audit exploded")

        monkeypatch.setattr(writer, "audit_call", boom)
        created = await ops.call("create_workspace", CreateWorkspaceRequest(name="kept"))
        assert isinstance(created, Workspace)
        assert services.audit_state.blocked == "audit exploded"


async def test_a_failed_entry_build_keeps_a_small_pending_entry_and_blocks_until_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        await services.hub.upsert_record(AuditSwitch(id=UUID(int=0), key="global", enabled=True))
        ops = HubOperations(services)
        from udl.audit.redact import redact as original

        def explode(*args: object, **kwargs: object) -> object:
            raise RuntimeError("audit exploded")

        monkeypatch.setattr("udl.audit.writer.redact", explode)
        created = await ops.call("create_workspace", CreateWorkspaceRequest(name="kept"))
        assert isinstance(created, Workspace)
        assert services.audit_state.blocked == "audit exploded"
        assert len(services.audit_state.pending) == 1
        monkeypatch.setattr("udl.audit.writer.redact", original)
        third = await ops.call("create_workspace", CreateWorkspaceRequest(name="second"))
        assert isinstance(third, Workspace)
        entries = await AuditLog(services.hub, "hub").entries()
        assert [entry.action for entry in entries] == ["create_workspace", "create_workspace"]
        assert (
            entries[0].request.get("left_out")
            == "the entry could not be built; the request and the credential are not recorded"
        )
        assert entries[0].outcome is AuditOutcome.OK
        assert entries[0].error is None


async def test_a_write_that_runs_out_of_time_keeps_a_small_pending_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        await services.hub.upsert_record(AuditSwitch(id=UUID(int=0), key="global", enabled=True))
        ops = HubOperations(services)
        original = AuditLog.append

        async def hangs(self: AuditLog, entry: AuditEntry) -> AuditEntry:
            await asyncio.sleep(30)
            return await original(self, entry)

        monkeypatch.setattr(AuditLog, "append", hangs)
        monkeypatch.setattr("udl.audit.writer.AUDIT_WRITE_SECONDS", 0.01)
        created = await ops.call("create_workspace", CreateWorkspaceRequest(name="timed"))
        assert isinstance(created, Workspace)
        assert services.audit_state.blocked is not None
        assert len(services.audit_state.pending) == 1
        assert services.audit_state.pending[0].request.get("left_out") is not None
        with pytest.raises(DatabaseError, match="audit log cannot be written"):
            await ops.call("create_workspace", CreateWorkspaceRequest(name="second"))
        monkeypatch.setattr(AuditLog, "append", original)
        monkeypatch.setattr("udl.audit.writer.AUDIT_WRITE_SECONDS", 5.0)
        second = await ops.call("create_workspace", CreateWorkspaceRequest(name="second"))
        assert isinstance(second, Workspace)
        entries = await AuditLog(services.hub, "hub").entries()
        assert [entry.action for entry in entries] == ["create_workspace", "create_workspace"]
        assert entries[0].outcome is AuditOutcome.OK
        assert (
            entries[0].request.get("left_out") == "the entry could not be written in time; "
            "the request and the credential are not recorded"
        )


async def test_a_cancelled_call_whose_write_runs_out_of_time_still_keeps_the_small_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        await services.hub.upsert_record(AuditSwitch(id=UUID(int=0), key="global", enabled=True))
        ops = HubOperations(services)
        original = AuditLog.append
        started = asyncio.Event()

        async def hangs(self: AuditLog, entry: AuditEntry) -> AuditEntry:
            started.set()
            await asyncio.sleep(30)
            return await original(self, entry)

        monkeypatch.setattr(AuditLog, "append", hangs)
        monkeypatch.setattr("udl.audit.writer.AUDIT_WRITE_SECONDS", 0.05)
        task = asyncio.create_task(
            ops.call("create_workspace", CreateWorkspaceRequest(name="timed-out"))
        )
        await asyncio.wait_for(started.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
        assert len(services.audit_state.pending) == 1
        monkeypatch.setattr(AuditLog, "append", original)
        monkeypatch.setattr("udl.audit.writer.AUDIT_WRITE_SECONDS", 5.0)
        await ops.call("create_workspace", CreateWorkspaceRequest(name="after"))
        entries = await AuditLog(services.hub, "hub").entries()
        assert [entry.action for entry in entries] == ["create_workspace", "create_workspace"]
        assert (
            entries[0].request.get("left_out") == "the entry could not be written in time; "
            "the request and the credential are not recorded"
        )


@pytest.mark.parametrize("times", [1, 2])
async def test_a_plain_task_cancellation_still_writes_the_hub_audit_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, times: int
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        await services.hub.upsert_record(AuditSwitch(id=UUID(int=0), key="global", enabled=True))
        ops = HubOperations(services)
        original = AuditLog.append
        started = asyncio.Event()
        release = asyncio.Event()

        async def hold(self: AuditLog, entry: AuditEntry) -> AuditEntry:
            started.set()
            await release.wait()
            return await original(self, entry)

        monkeypatch.setattr(AuditLog, "append", hold)
        task = asyncio.create_task(
            ops.call("create_workspace", CreateWorkspaceRequest(name="cancelled"))
        )
        await asyncio.wait_for(started.wait(), timeout=5)
        for _ in range(times):
            task.cancel()
            await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
        entries = await AuditLog(services.hub, "hub").entries()
        assert [entry.action for entry in entries] == ["create_workspace"]


async def test_deleting_a_workspace_moves_its_log_and_a_new_one_starts_its_own(
    tmp_path: Path,
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        workspace = (
            await services.hub.list_records(Workspace, RecordQuery(where={"name": "a"}, limit=1))
        )[0]
        service = await services.get("a")
        entry = await AuditLog(service.db, str(workspace.id)).append(
            AuditEntry(
                log=str(workspace.id),
                at=hub.clock.now(),
                actor="user:alice",
                via=AuditVia.API,
                action="download",
                outcome=AuditOutcome.OK,
                by=DecidedBy.HUMAN,
            )
        )
        await service.close()

        await ops.delete_workspace(DeleteWorkspaceRequest(name="a", confirm="a"))
        moved = await AuditLog(services.hub, str(workspace.id)).entries()
        assert [one.id for one in moved] == [entry.id]
        assert moved[0].hash == entry.hash

        new = await ops.create_workspace(CreateWorkspaceRequest(name="a"))
        fresh = await services.get("a")
        assert await AuditLog(fresh.db, str(new.id)).entries() == []
        await fresh.close()


async def test_a_workspace_with_a_broken_log_is_not_deleted(tmp_path: Path) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        workspace = (
            await services.hub.list_records(Workspace, RecordQuery(where={"name": "a"}, limit=1))
        )[0]
        service = await services.get("a")
        await AuditLog(service.db, str(workspace.id)).append(
            AuditEntry(
                log=str(workspace.id),
                at=hub.clock.now(),
                actor="user:alice",
                via=AuditVia.API,
                action="download",
                outcome=AuditOutcome.OK,
                by=DecidedBy.HUMAN,
            )
        )
        # (Broken below the trigger: the append-only trigger refuses an update, so it is
        # dropped for the tampering.)
        import sqlalchemy as sa

        from udl.plugins.databases.sqlalchemy import SQLAlchemyDatabase

        plugin = service.db.database(service.db.primary)
        assert isinstance(plugin, SQLAlchemyDatabase)
        async with plugin.engine.begin() as conn:
            await conn.execute(sa.text("DROP TRIGGER udl_record_audit_entry_append_only"))
            await conn.execute(
                sa.text(
                    "UPDATE record_audit_entry "
                    "SET data = json_set(data, '$.action', 'changed') WHERE seq = 1"
                )
            )
        await service.close()

        with pytest.raises(DatabaseError):
            await ops.delete_workspace(DeleteWorkspaceRequest(name="a", confirm="a"))
        still = await services.hub.list_records(Workspace, RecordQuery(where={"name": "a"}))
        assert still
        assert (tmp_path / "workspaces" / "a.db").exists()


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


async def test_the_hub_rule_refuses_agent_and_chat_tokens(hub: Hub) -> None:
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
                    await ops.call("list_workspaces", request)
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


async def test_the_api_exports_and_imports_a_workspace(hub: Hub) -> None:
    exports = data_dir() / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    file = exports / "acme.db"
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
    node_connection = DBConnectionConfig(
        name="node",
        plugin="sqlite",
        url=f"sqlite:///{tmp_path / 'node.db'}",
        primary=True,
    )
    hub.settings = hub.settings.model_copy(update={"db": DBSettings(connections=[node_connection])})
    async with await hub.services() as services:
        ops = HubOperations(services)
        await services.hub.upsert_record(Workspace(name="node-user", db=[node_connection]))
        other_url = f"sqlite:///{tmp_path / 'shared.db'}"
        await services.hub.upsert_record(
            Workspace(
                name="owner",
                db=[
                    DBConnectionConfig(name="shared", plugin="sqlite", url=other_url, primary=True)
                ],
            )
        )
        await services.hub.upsert_record(
            Workspace(
                name="other-user",
                db=[
                    DBConnectionConfig(name="shared", plugin="sqlite", url=other_url, primary=True)
                ],
            )
        )
        for name in ("node-user", "owner", "other-user"):
            with pytest.raises(NotAllowed):
                await ops.delete_workspace(DeleteWorkspaceRequest(name=name, confirm=name))


def test_storage_identity_normalizes_hosts_ports_and_schemas() -> None:
    from udl.hub.operations import _storage_conflicts, _storage_key  # pyright: ignore[reportPrivateUsage]

    local = _storage_key("postgresql://u@localhost/udl")
    loopback = _storage_key("postgresql://u@127.0.0.1:5432/udl")
    ipv6 = _storage_key("postgresql://u@[::1]:5432/udl")
    no_host = _storage_key("postgresql:///udl")
    assert local == loopback == ipv6 == no_host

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
        assert found
        assert found[0].status is WorkspaceStatus.ACTIVE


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
        assert found
        assert found[0].status is WorkspaceStatus.DELETING


async def test_deleting_and_recreating_a_workspace_forgets_its_people_and_access(
    tmp_path: Path,
) -> None:
    from udl.interfaces.web.sessions import SESSION_COOKIE_HTTPS

    hub = Hub(tmp_path, api_key="s3cret", public_url="https://hub.example")
    await hub.seed()
    async with hub.client() as client:
        client.headers.pop("X-API-Key", None)
        owner = {"X-API-Key": "s3cret"}
        created = await client.post("/hub/workspaces", json={"name": "acme"}, headers=owner)
        assert created.status_code == 201, created.text
        app = hub.app
        assert app is not None
        db = app.state.workspace_services.hub
        tokens = AccessTokens(db, clock=hub.clock)
        old: list[tuple[str, Role, str, str]] = []
        for handle, role in (
            ("old-owner", Role.OWNER),
            ("old-member", Role.MEMBER),
            ("old-guest", Role.GUEST),
        ):
            user = await db.upsert_record(
                User(
                    handle=handle,
                    display_name=handle,
                    email=f"{handle}@example.com",
                    status=UserStatus.ACTIVE,
                    default_workspace="acme",
                )
            )
            await db.upsert_record(Membership(user=handle, workspace="acme", role=role))
            issued = await tokens.issue(handle, f"{handle}-all", scopes=["read"])
            session = await app.state.person_sessions.sign_in(user, signed_in_with="password")
            old.append((handle, role, issued.token, session))
        bob = await db.upsert_record(
            User(
                handle="bob",
                display_name="Bob",
                email="bob@example.com",
                status=UserStatus.ACTIVE,
                default_workspace="a",
            )
        )
        await db.upsert_record(Membership(user="bob", workspace="a", role=Role.MEMBER))
        invite_token = "old-invite-token"  # noqa: S105
        await db.upsert_record(
            Invite(
                workspace="acme",
                role=Role.MEMBER,
                email="new@example.com",
                token_hash=hashlib.sha256(invite_token.encode()).hexdigest(),
                created_by="old-owner",
            )
        )
        kept_invite = await db.upsert_record(
            Invite(
                workspace="a",
                role=Role.MEMBER,
                email="kept@example.com",
                token_hash=hashlib.sha256(b"kept-invite-token").hexdigest(),
                created_by="bob",
            )
        )
        now = hub.clock.now()
        refresh = "old-refresh-token"
        await db.upsert_record(
            OAuthGrant(
                user_id=bob.id,
                client_id="https://client.example/oauth/client.json",
                workspace="acme",
                scopes=["read"],
                resource="https://hub.example/w/acme/mcp",
                access_hash=hashlib.sha256(b"old-access").hexdigest(),
                access_expires_at=now + timedelta(hours=1),
                refresh_hash=hashlib.sha256(refresh.encode()).hexdigest(),
                refresh_expires_at=now + timedelta(days=30),
                family_hash=hashlib.sha256(b"old-family").hexdigest(),
            )
        )
        only = await tokens.issue("old-owner", "only-acme", scopes=["read"], workspaces=["acme"])
        two = await tokens.issue(
            "old-owner", "two-workspaces", scopes=["read"], workspaces=["acme", "a"]
        )
        every = await tokens.issue("old-owner", "every-workspace", scopes=["read"])
        narrowed_id = only.access_token.id
        two_id = two.access_token.id
        every_id = every.access_token.id
        assert only.token
        assert two.token
        assert every.token

        deleted = await client.delete(
            "/hub/workspaces/acme", params={"confirm": "acme"}, headers=owner
        )
        assert deleted.status_code == 200, deleted.text
        recreated = await client.post("/hub/workspaces", json={"name": "acme"}, headers=owner)
        assert recreated.status_code == 201, recreated.text

        for handle, _role, token, session in old:
            api = await client.get(
                "/sites",
                headers={"Authorization": f"Bearer {token}", "X-UDL-Workspace": "acme"},
            )
            assert api.status_code == 404, (handle, api.text)
            mcp = await client.post(
                "/w/acme/mcp",
                json=INITIALIZE,
                headers={
                    **MCP_HEADERS,
                    "Authorization": f"Bearer {token}",
                },
            )
            assert mcp.status_code == 403, (handle, mcp.text)
            account = await client.get(
                "/auth/account", headers={"Cookie": f"{SESSION_COOKIE_HTTPS}={session}"}
            )
            assert account.status_code == 200, account.text
            body = account.json()
            assert all(item["workspace"] != "acme" for item in body["memberships"])
            assert body["user"]["default_workspace"] is None

        assert (
            await client.post("/auth/invite/lookup", json={"token": invite_token})
        ).status_code == 404
        refreshed = await client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": "https://client.example/oauth/client.json",
            },
        )
        assert refreshed.status_code == 400, refreshed.text
        assert await db.get_record(AccessToken, narrowed_id) is None
        kept_two = await db.get_record(AccessToken, two_id)
        assert kept_two is not None
        assert kept_two.workspaces == ["a"]
        kept_every = await db.get_record(AccessToken, every_id)
        assert kept_every is not None
        assert kept_every.workspaces is None
        assert await db.list_records(Membership, RecordQuery(where={"user": "bob"})) != []
        assert await db.list_records(Invite, RecordQuery(where={"workspace": "a"})) == [kept_invite]


async def test_a_failure_after_forgetting_leaves_it_deleting_and_a_second_delete_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(tmp_path, api_key="s3cret")
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        await services.hub.upsert_record(
            User(handle="alice", display_name="Alice", status=UserStatus.ACTIVE)
        )
        await services.hub.upsert_record(Membership(user="alice", workspace="a", role=Role.OWNER))
        await services.hub.upsert_record(
            Invite(
                workspace="a",
                role=Role.MEMBER,
                email="old@example.com",
                token_hash=hashlib.sha256(b"old-invite").hexdigest(),
                created_by="alice",
            )
        )
        original = SQLitePlugin.drop_storage

        async def refuse(self: SQLitePlugin) -> None:
            raise NotAllowed("The database refused to drop its storage")

        monkeypatch.setattr(SQLitePlugin, "drop_storage", refuse)
        with pytest.raises(NotAllowed):
            await ops.delete_workspace(DeleteWorkspaceRequest(name="a", confirm="a"))
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "a"}, limit=1)
        )
        assert found
        assert found[0].status is WorkspaceStatus.DELETING
        assert (
            await services.hub.list_records(Membership, RecordQuery(where={"workspace": "a"})) == []
        )
        assert await services.hub.list_records(Invite, RecordQuery(where={"workspace": "a"})) == []
        monkeypatch.setattr(SQLitePlugin, "drop_storage", original)
        await ops.delete_workspace(DeleteWorkspaceRequest(name="a", confirm="a"))
        assert await services.hub.list_records(Workspace, RecordQuery(where={"name": "a"})) == []


async def _write_leftovers(db: DBManager, clock: FakeClock, workspace: str) -> tuple[UUID, UUID]:
    handle = f"{workspace}-alice"
    user = await db.upsert_record(
        User(
            handle=handle,
            display_name="Alice",
            email=f"{handle}@example.com",
            status=UserStatus.ACTIVE,
            default_workspace=workspace,
        )
    )
    await db.upsert_record(Membership(user=handle, workspace=workspace, role=Role.OWNER))
    await db.upsert_record(
        Invite(
            workspace=workspace,
            role=Role.MEMBER,
            email=f"{handle}@example.com",
            token_hash=hashlib.sha256(f"invite-{workspace}".encode()).hexdigest(),
            created_by=handle,
        )
    )
    now = clock.now()
    await db.upsert_record(
        OAuthGrant(
            user_id=user.id,
            client_id="https://client.example/oauth/client.json",
            workspace=workspace,
            scopes=["read"],
            resource=f"https://hub.example/w/{workspace}/mcp",
            access_hash=hashlib.sha256(f"access-{workspace}".encode()).hexdigest(),
            access_expires_at=now + timedelta(hours=1),
            refresh_hash=hashlib.sha256(f"refresh-{workspace}".encode()).hexdigest(),
            refresh_expires_at=now + timedelta(days=30),
            family_hash=hashlib.sha256(f"family-{workspace}".encode()).hexdigest(),
        )
    )
    tokens = AccessTokens(db, clock=clock)
    only = await tokens.issue(handle, "only", scopes=["read"], workspaces=[workspace])
    two = await tokens.issue(handle, "two", scopes=["read"], workspaces=[workspace, "a"])
    return only.access_token.id, two.access_token.id


async def _assert_leftovers_gone(db: DBManager, workspace: str) -> None:
    handle = f"{workspace}-alice"
    assert await db.list_records(Membership, RecordQuery(where={"workspace": workspace})) == []
    assert await db.list_records(Invite, RecordQuery(where={"workspace": workspace})) == []
    assert await db.list_records(OAuthGrant, RecordQuery(where={"workspace": workspace})) == []
    user = next(one for one in await db.list_records(User, RecordQuery()) if one.handle == handle)
    assert user.default_workspace is None


async def test_whoever_creates_a_workspace_is_its_owner(tmp_path: Path) -> None:
    """(45.64) A hub admin could open the workspace they had made, but a program they connected
    was refused: nobody was a member of it."""
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        alice = await services.hub.upsert_record(
            User(
                handle="alice",
                display_name="Alice",
                email="alice@example.com",
                status=UserStatus.ACTIVE,
                hub_admin=True,
            )
        )
        token = current_principal.set(
            Principal(kind=PrincipalKind.USER, name=alice.handle, user_id=alice.id, hub_admin=True)
        )
        try:
            await HubOperations(services).call("create_workspace", CreateWorkspaceRequest(name="b"))
        finally:
            current_principal.reset(token)

        found = await services.hub.list_records(Membership, RecordQuery(where={"workspace": "b"}))
        assert [(one.user, one.role) for one in found] == [("alice", Role.OWNER)]


async def test_a_workspace_made_with_the_server_s_key_has_no_members(tmp_path: Path) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        await HubOperations(services).call("create_workspace", CreateWorkspaceRequest(name="b"))

        found = await services.hub.list_records(Membership, RecordQuery(where={"workspace": "b"}))
        assert found == []


async def test_a_workspace_whose_first_member_cannot_be_saved_is_not_left_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()

    async def failing(*_args: object, **_kwargs: object) -> Membership:
        raise DatabaseError("the hub's database is down")

    monkeypatch.setattr(Memberships, "set", failing)
    async with await hub.services() as services:
        token = current_principal.set(
            Principal(kind=PrincipalKind.USER, name="alice", user_id=UUID(int=1), hub_admin=True)
        )
        try:
            with pytest.raises(DatabaseError, match="is down"):
                await HubOperations(services).call(
                    "create_workspace", CreateWorkspaceRequest(name="b")
                )
        finally:
            current_principal.reset(token)

        found = await services.hub.list_records(Workspace, RecordQuery(where={"name": "b"}))
        assert found == []


async def test_create_workspace_forgets_leftovers_and_leaves_an_existing_name_untouched(
    tmp_path: Path,
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        db = services.hub
        only_id, two_id = await _write_leftovers(db, hub.clock, "reused")
        created = await ops.create_workspace(CreateWorkspaceRequest(name="reused", title="Reused"))
        assert created.status is WorkspaceStatus.ACTIVE
        assert created.title == "Reused"
        await _assert_leftovers_gone(db, "reused")
        assert await db.get_record(AccessToken, only_id) is None
        kept = await db.get_record(AccessToken, two_id)
        assert kept is not None
        assert kept.workspaces == ["a"]

        existing_only, existing_two = await _write_leftovers(db, hub.clock, "a")
        with pytest.raises(AlreadyExists):
            await ops.create_workspace(CreateWorkspaceRequest(name="a", title="Changed"))
        found = await db.list_records(Workspace, RecordQuery(where={"name": "a"}, limit=1))
        assert found
        assert found[0].status is WorkspaceStatus.ACTIVE
        assert found[0].title == ""
        assert await db.list_records(Membership, RecordQuery(where={"workspace": "a"})) != []
        assert await db.list_records(Invite, RecordQuery(where={"workspace": "a"})) != []
        assert await db.list_records(OAuthGrant, RecordQuery(where={"workspace": "a"})) != []
        assert await db.get_record(AccessToken, existing_only) is not None
        assert await db.get_record(AccessToken, existing_two) is not None


async def test_import_workspace_forgets_leftovers_and_a_failed_import_forgets_too(
    tmp_path: Path,
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    file = tmp_path / "export.db"
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"this is not a sqlite database")
    missing = tmp_path / "missing.db"
    async with await hub.services() as services:
        ops = HubOperations(services)
        db = services.hub
        await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        existing_only, existing_two = await _write_leftovers(db, hub.clock, "a")
        with pytest.raises(AlreadyExists):
            await ops.import_workspace(ImportWorkspaceRequest(file=file, name="a"))
        assert await db.list_records(Membership, RecordQuery(where={"workspace": "a"})) != []
        assert await db.list_records(Invite, RecordQuery(where={"workspace": "a"})) != []
        assert await db.get_record(AccessToken, existing_only) is not None
        assert await db.get_record(AccessToken, existing_two) is not None

        only_id, two_id = await _write_leftovers(db, hub.clock, "copy")
        imported = await ops.import_workspace(ImportWorkspaceRequest(file=file, name="copy"))
        assert imported.status is WorkspaceStatus.ACTIVE
        await _assert_leftovers_gone(db, "copy")
        assert await db.get_record(AccessToken, only_id) is None
        kept = await db.get_record(AccessToken, two_id)
        assert kept is not None
        assert kept.workspaces == ["a"]

        bad_only, bad_two = await _write_leftovers(db, hub.clock, "bad")
        with pytest.raises(DatabaseError):
            await ops.import_workspace(ImportWorkspaceRequest(file=bad, name="bad"))
        await _assert_leftovers_gone(db, "bad")
        assert await db.get_record(AccessToken, bad_only) is None
        kept_bad = await db.get_record(AccessToken, bad_two)
        assert kept_bad is not None
        assert kept_bad.workspaces == ["a"]
        assert await db.list_records(Workspace, RecordQuery(where={"name": "bad"}, limit=1)) == []

        missing_only, missing_two = await _write_leftovers(db, hub.clock, "missing")
        with pytest.raises(DoesNotExist):
            await ops.import_workspace(ImportWorkspaceRequest(file=missing, name="missing"))
        assert await db.list_records(Membership, RecordQuery(where={"workspace": "missing"})) != []
        assert await db.list_records(Invite, RecordQuery(where={"workspace": "missing"})) != []
        assert await db.get_record(AccessToken, missing_only) is not None
        assert await db.get_record(AccessToken, missing_two) is not None


async def test_create_workspace_cleans_up_when_forget_fails_and_resume_does_not_wake_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        db = services.hub
        await _write_leftovers(db, hub.clock, "reused")
        real_delete = db.delete_record

        async def fail_delete(kind: Any, record_id: UUID) -> bool:
            if kind is Membership:
                raise DatabaseError("hub write failed during forget")
            return await real_delete(kind, record_id)

        monkeypatch.setattr(db, "delete_record", fail_delete)
        steps: list[str] = []
        real_drop_secrets = ops._drop_secrets  # pyright: ignore[reportPrivateUsage]
        real_drop_databases = ops._drop_databases  # pyright: ignore[reportPrivateUsage]

        async def spy_drop_secrets(name: str) -> None:
            steps.append("secrets")
            await real_drop_secrets(name)

        async def spy_drop_databases(workspace: Workspace) -> None:
            steps.append("databases")
            await real_drop_databases(workspace)

        monkeypatch.setattr(ops, "_drop_secrets", spy_drop_secrets)
        monkeypatch.setattr(ops, "_drop_databases", spy_drop_databases)
        with pytest.raises(DatabaseError, match="hub write failed during forget"):
            await ops.create_workspace(CreateWorkspaceRequest(name="reused", title="Reused"))
        assert steps == []
        found = await db.list_records(Workspace, RecordQuery(where={"name": "reused"}, limit=1))
        assert found
        assert found[0].status is WorkspaceStatus.DELETING
        with pytest.raises(NotAllowed):
            await ops.resume_workspace(WorkspaceRequest(name="reused"))
        monkeypatch.setattr(db, "delete_record", real_delete)
        await ops.delete_workspace(DeleteWorkspaceRequest(name="reused", confirm="reused"))
        assert await db.list_records(Workspace, RecordQuery(where={"name": "reused"})) == []


async def test_create_workspace_cleanup_keeps_another_workspaces_shared_storage_and_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.secrets.base import SecretRef

    hub = Hub(tmp_path)
    shared = f"sqlite:///{tmp_path / 'shared.db'}"
    hub.settings = hub.settings.model_copy(
        update={"hub": hub.settings.hub.model_copy(update={"workspace_db": shared})}
    )
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        db = services.hub
        service = await services.get("a")
        await service.secrets.set(SecretRef("accounts/acme/token"), SecretStr("kept-secret"))
        await service.db.upsert_site(Site(key="kept.example"))
        await _write_leftovers(db, hub.clock, "reused")
        real_delete = db.delete_record

        async def fail_delete(kind: Any, record_id: UUID) -> bool:
            if kind is Membership:
                raise DatabaseError("hub write failed during forget")
            return await real_delete(kind, record_id)

        monkeypatch.setattr(db, "delete_record", fail_delete)
        with pytest.raises(DatabaseError, match="hub write failed during forget"):
            await ops.create_workspace(CreateWorkspaceRequest(name="reused", title="Reused"))
        again = await services.get("a")
        assert await again.db.get_site("kept.example") is not None
        assert await again.secrets.get(SecretRef("accounts/acme/token")) is not None


async def test_import_workspace_cleans_up_when_forget_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    file = tmp_path / "export.db"
    async with await hub.services() as services:
        ops = HubOperations(services)
        db = services.hub
        await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        await _write_leftovers(db, hub.clock, "copy")
        real_delete = db.delete_record

        async def fail_delete(kind: Any, record_id: UUID) -> bool:
            if kind is Membership:
                raise DatabaseError("hub write failed during forget")
            return await real_delete(kind, record_id)

        monkeypatch.setattr(db, "delete_record", fail_delete)
        steps: list[str] = []
        real_drop_secrets = ops._drop_secrets  # pyright: ignore[reportPrivateUsage]
        real_drop_databases = ops._drop_databases  # pyright: ignore[reportPrivateUsage]

        async def spy_drop_secrets(name: str) -> None:
            steps.append("secrets")
            await real_drop_secrets(name)

        async def spy_drop_databases(workspace: Workspace) -> None:
            steps.append("databases")
            await real_drop_databases(workspace)

        monkeypatch.setattr(ops, "_drop_secrets", spy_drop_secrets)
        monkeypatch.setattr(ops, "_drop_databases", spy_drop_databases)
        with pytest.raises(DatabaseError, match="hub write failed during forget"):
            await ops.import_workspace(ImportWorkspaceRequest(file=file, name="copy"))
        assert steps == ["secrets", "databases"]
        found = await db.list_records(Workspace, RecordQuery(where={"name": "copy"}, limit=1))
        assert found
        assert found[0].status is WorkspaceStatus.DELETING
        monkeypatch.setattr(db, "delete_record", real_delete)
        await ops.delete_workspace(DeleteWorkspaceRequest(name="copy", confirm="copy"))
        assert await db.list_records(Workspace, RecordQuery(where={"name": "copy"})) == []


async def test_an_import_failure_before_storing_leaves_a_new_workspace_of_that_name_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(tmp_path)
    await hub.seed()
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"this is not a sqlite database")
    async with await hub.services() as services:
        ops = HubOperations(services)
        db = services.hub
        await db.upsert_record(
            User(
                handle="late-owner",
                display_name="Late Owner",
                email="late@example.com",
                status=UserStatus.ACTIVE,
                default_workspace="late",
            )
        )
        original = ops._shares_the_hubs_database  # pyright: ignore[reportPrivateUsage]

        async def racing_shares(workspace: Workspace) -> bool:
            shared = await original(workspace)
            await db.upsert_record(Workspace(name="late", title="Someone else's"))
            await db.upsert_record(Membership(user="late-owner", workspace="late", role=Role.OWNER))
            return shared or True

        monkeypatch.setattr(ops, "_shares_the_hubs_database", racing_shares)
        with pytest.raises(NotAllowed):
            await ops.import_workspace(ImportWorkspaceRequest(file=bad, name="late"))
        found = await db.list_records(Workspace, RecordQuery(where={"name": "late"}, limit=1))
        assert found
        assert found[0].title == "Someone else's"
        assert found[0].status is WorkspaceStatus.ACTIVE
        assert await db.list_records(Membership, RecordQuery(where={"workspace": "late"})) != []
        owner = next(
            one for one in await db.list_records(User, RecordQuery()) if one.handle == "late-owner"
        )
        assert owner.default_workspace == "late"


async def test_workspace_operations_clear_the_given_oauth_server_memory(tmp_path: Path) -> None:
    hub = Hub(tmp_path, public_url="https://hub.example")
    await hub.seed()
    async with await hub.services() as services:
        server = OAuthServer(services.hub, hub.settings, clock=hub.clock)
        ops = HubOperations(services, oauth_server=lambda: server)
        now = hub.clock.now()

        def request_for(workspace: str) -> UUID:
            request_id = uuid4()
            server._requests[request_id] = AuthorizationRequest(  # pyright: ignore[reportPrivateUsage]
                id=request_id,
                client_id="client",
                client_name="Client",
                redirect_uri="http://localhost/cb",
                state=None,
                code_challenge="challenge",
                resource=f"https://hub.example/w/{workspace}/mcp",
                scopes=("read",),
                expires_at=now + timedelta(minutes=10),
            )
            return request_id

        deleted = request_for("a")
        await ops.delete_workspace(DeleteWorkspaceRequest(name="a", confirm="a"))
        assert deleted not in server._requests  # pyright: ignore[reportPrivateUsage]

        created = request_for("reused")
        await ops.create_workspace(CreateWorkspaceRequest(name="reused"))
        assert created not in server._requests  # pyright: ignore[reportPrivateUsage]

        file = tmp_path / "export.db"
        await ops.export_workspace(ExportWorkspaceRequest(name="default", file=file))
        imported = request_for("copy")
        await ops.import_workspace(ImportWorkspaceRequest(file=file, name="copy"))
        assert imported not in server._requests  # pyright: ignore[reportPrivateUsage]

        bad = tmp_path / "bad.db"
        bad.write_bytes(b"this is not a sqlite database")
        failed = request_for("bad")
        with pytest.raises(DatabaseError):
            await ops.import_workspace(ImportWorkspaceRequest(file=bad, name="bad"))
        assert failed not in server._requests  # pyright: ignore[reportPrivateUsage]


async def test_delete_oauth_client_clears_its_oauth_server_memory(tmp_path: Path) -> None:
    hub = Hub(tmp_path, public_url="https://hub.example")
    await hub.seed()
    async with await hub.services() as services:
        server = OAuthServer(services.hub, hub.settings, clock=hub.clock)
        ops = HubOperations(services, oauth_server=lambda: server)
        await services.hub.upsert_record(
            OAuthClient(
                client_id="gone-client",
                name="Gone",
                redirect_uris=["http://localhost/cb"],
                source=OAuthClientSource.REGISTERED,
            )
        )
        server._client_addresses["gone-client"] = "198.51.100.1"  # pyright: ignore[reportPrivateUsage]
        await ops.delete_oauth_client(DeleteOAuthClientRequest(client_id="gone-client"))
        assert "gone-client" not in server._client_addresses  # pyright: ignore[reportPrivateUsage]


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
        assert found
        assert found[0].status is WorkspaceStatus.ACTIVE


async def test_import_refuses_storage_shared_with_the_hub_or_another_workspace(
    hub: Hub, tmp_path: Path
) -> None:
    file = tmp_path / "export.db"
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
    shared = f"sqlite:///{tmp_path / 'hub.db'}?v={{workspace}}"
    hub.settings = hub.settings.model_copy(
        update={"hub": hub.settings.hub.model_copy(update={"workspace_db": shared})}
    )
    async with await hub.services() as services:
        ops = HubOperations(services)
        with pytest.raises(NotAllowed):
            await ops.import_workspace(ImportWorkspaceRequest(file=file, name="shared"))
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "shared"}, limit=1)
        )
        assert not found


async def test_import_refuses_storage_that_already_holds_data(hub: Hub, tmp_path: Path) -> None:
    file = tmp_path / "export.db"
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
    target = tmp_path / "workspaces" / "taken.db"
    plugin = SQLitePlugin(
        DBConnectionConfig(name="workspace", plugin="sqlite", url=f"sqlite:///{target}")
    )
    async with plugin:
        await plugin.upsert_site(Site(key="kept.example"))
    async with await hub.services() as services:
        ops = HubOperations(services)
        with pytest.raises(NotAllowed):
            await ops.import_workspace(ImportWorkspaceRequest(file=file, name="taken"))
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "taken"}, limit=1)
        )
        assert not found
    async with plugin:
        assert await plugin.get_site("kept.example") is not None


def test_export_workspace_is_not_read_only_or_idempotent() -> None:
    hints = hub_operations()["export_workspace"].hints
    assert hints.admin is True
    assert hints.read_only is False
    assert hints.idempotent is False


async def test_export_writes_0600_files_refuses_an_existing_manifest_and_expands_home(
    hub: Hub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    async with await hub.services() as services:
        ops = HubOperations(services)
        exported = await ops.export_workspace(
            ExportWorkspaceRequest(name="a", file=Path("~/export.db"))
        )
        assert exported.file == tmp_path / "export.db"
        manifest = exported.file.with_name(exported.file.name + ".manifest.json")
        assert stat.S_IMODE(exported.file.stat().st_mode) == 0o600
        assert manifest.is_file()
        assert stat.S_IMODE(manifest.stat().st_mode) == 0o600
        imported = await ops.import_workspace(
            ImportWorkspaceRequest(file=Path("~/export.db"), name="copy")
        )
        assert imported.name == "copy"
        other = tmp_path / "other.db"
        other_manifest = other.with_name(other.name + ".manifest.json")
        other_manifest.write_text("{}")
        with pytest.raises(AlreadyExists):
            await ops.export_workspace(ExportWorkspaceRequest(name="a", file=other))
        assert not other.exists()


async def _mcp_session(client: httpx.AsyncClient, path: str = "/mcp") -> dict[str, str]:
    started = await client.post(path, json=INITIALIZE, headers=MCP_HEADERS)
    assert started.status_code == 200, started.text
    session = {"mcp-session-id": started.headers.get("mcp-session-id", "")}
    await client.post(
        path,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers={**MCP_HEADERS, **session},
    )
    return session


async def _mcp_call(
    client: httpx.AsyncClient,
    session: dict[str, str],
    name: str,
    arguments: dict[str, Any],
    path: str = "/mcp",
) -> Any:
    answer = await client.post(
        path,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        headers={**MCP_HEADERS, **session},
    )
    assert answer.status_code == 200, answer.text
    if "text/event-stream" in answer.headers.get("content-type", ""):
        data = [line for line in answer.text.splitlines() if line.startswith("data:")]
        return json.loads(data[-1].removeprefix("data:").strip())
    return answer.json()


async def test_mcp_hub_tools_need_no_default_workspace_and_never_open_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub(tmp_path, api_key="s3cret")
    opened: list[str] = []

    async def fail_get(self: WorkspaceServices, name: str) -> UDLService:
        opened.append(name)
        raise AssertionError(f"a hub tool opened workspace {name!r}")

    monkeypatch.setattr(WorkspaceServices, "get", fail_get)
    async with hub.client() as client:
        session = await _mcp_session(client)
        created = await _mcp_call(
            client, session, "create_workspace", {"name": "acme", "title": "Acme"}
        )
        assert "result" in created, created
        assert not created["result"].get("isError"), created
    assert opened == []


async def test_mcp_resumes_a_suspended_default_workspace(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with await hub.services() as services:
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "default"}, limit=1)
        )
        assert found
        await services.hub.upsert_record(
            found[0].model_copy(update={"status": WorkspaceStatus.SUSPENDED})
        )
    opened: list[str] = []

    async def fail_get(self: WorkspaceServices, name: str) -> UDLService:
        opened.append(name)
        raise AssertionError(f"a hub tool opened workspace {name!r}")

    monkeypatch.setattr(WorkspaceServices, "get", fail_get)
    async with hub.client() as client:
        session = await _mcp_session(client)
        resumed = await _mcp_call(client, session, "resume_workspace", {"name": "default"})
        assert "result" in resumed, resumed
        assert not resumed["result"].get("isError"), resumed
    assert opened == []


async def test_suspend_marks_the_workspace_before_stopping_its_runtime(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with await hub.services() as services:
        runtimes = WorkspaceRuntimes(services)
        ops = HubOperations(services, runtimes)
        seen: list[WorkspaceStatus] = []

        async def stop(name: str) -> None:
            found = await services.hub.list_records(
                Workspace, RecordQuery(where={"name": name}, limit=1)
            )
            assert found
            seen.append(found[0].status)

        monkeypatch.setattr(runtimes, "stop", stop)
        suspended = await ops.suspend_workspace(WorkspaceRequest(name="a"))
        assert suspended.status is WorkspaceStatus.SUSPENDED
        assert seen == [WorkspaceStatus.SUSPENDED]


async def test_a_cached_service_is_replaced_when_a_workspace_is_recreated(
    hub: Hub, tmp_path: Path
) -> None:
    async with await hub.services() as services:
        old = await services.get("a")
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "a"}, limit=1)
        )
        assert found
        await services.hub.delete_record(Workspace, found[0].id)
        new_url = f"sqlite:///{tmp_path / 'workspaces' / 'new-a.db'}"
        await services.hub.upsert_record(
            Workspace(
                name="a",
                db=[
                    DBConnectionConfig(name="workspace", plugin="sqlite", url=new_url, primary=True)
                ],
            )
        )
        new = await services.get("a")
        assert new is not old
        assert new.settings.db.connections[0].url == new_url


async def test_import_opens_a_copy_of_the_export_file(
    hub: Hub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "export.db"
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        before = file.read_bytes()
        seen: list[str] = []
        original = SQLitePlugin.connect

        async def connect(self: SQLitePlugin) -> None:
            if self.connection.name == "import" and self.url.database is not None:
                seen.append(str(self.url.database))
            await original(self)

        monkeypatch.setattr(SQLitePlugin, "connect", connect)
        await ops.import_workspace(ImportWorkspaceRequest(file=file, name="copy"))
        assert seen
        assert seen[0] != str(file)
        assert file.read_bytes() == before


def test_read_manifest_does_not_hide_unexpected_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.hub.operations import _read_manifest  # pyright: ignore[reportPrivateUsage]

    file = tmp_path / "export.db"
    file.write_bytes(b"")
    sidecar = tmp_path / "export.db.manifest.json"
    sidecar.write_text("{}")

    def explode(self: Path, *args: object, **kwargs: object) -> str:
        raise RuntimeError("bug")

    monkeypatch.setattr(Path, "read_text", explode)
    with pytest.raises(RuntimeError):
        _read_manifest(file)


class StuckDatabase(MemoryDatabase):
    name = "stuck"
    drop_storage = DatabasePlugin.drop_storage


async def test_delete_removes_an_in_memory_sqlite_workspace(hub: Hub) -> None:
    async with await hub.services() as services:
        ops = HubOperations(services)
        await services.hub.upsert_record(
            Workspace(
                name="memory",
                db=[
                    DBConnectionConfig(
                        name="workspace", plugin="sqlite", url="sqlite://", primary=True
                    )
                ],
            )
        )
        await ops.delete_workspace(DeleteWorkspaceRequest(name="memory", confirm="memory"))
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "memory"}, limit=1)
        )
        assert not found


async def test_delete_removes_a_memory_plugin_workspace(tmp_path: Path) -> None:
    hub = Hub(tmp_path)
    hub.registry.register(DATABASES, MemoryDatabase)
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        await services.hub.upsert_record(
            Workspace(
                name="memory",
                db=[
                    DBConnectionConfig(
                        name="workspace", plugin="memory", url="memory://", primary=True
                    )
                ],
            )
        )
        await ops.delete_workspace(DeleteWorkspaceRequest(name="memory", confirm="memory"))
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "memory"}, limit=1)
        )
        assert not found


async def test_delete_refuses_a_plugin_that_cannot_drop_before_marking_or_removing(
    tmp_path: Path,
) -> None:
    from udl.plugins.secrets.base import SecretRef

    hub = Hub(tmp_path)
    hub.registry.register(DATABASES, StuckDatabase)
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        await services.hub.upsert_record(
            Workspace(
                name="stuck",
                db=[
                    DBConnectionConfig(
                        name="workspace", plugin="stuck", url="memory://", primary=True
                    )
                ],
            )
        )
        service = await services.get("stuck")
        await service.secrets.set(SecretRef("accounts/acme/token"), SecretStr("kept-secret"))
        with pytest.raises(NotAllowed):
            await ops.delete_workspace(DeleteWorkspaceRequest(name="stuck", confirm="stuck"))
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "stuck"}, limit=1)
        )
        assert found
        assert found[0].status is WorkspaceStatus.ACTIVE
        assert await service.secrets.get(SecretRef("accounts/acme/token")) is not None


async def test_a_failed_import_whose_cleanup_fails_leaves_the_workspace_deleting(
    hub: Hub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"this is not a sqlite database")
    failing = True
    original_drop = SQLitePlugin.drop_storage

    async def drop(self: SQLitePlugin) -> None:
        if failing:
            raise NotAllowed("cleanup refused", hint="Try again.")
        await original_drop(self)

    monkeypatch.setattr(SQLitePlugin, "drop_storage", drop)
    async with await hub.services() as services:
        ops = HubOperations(services)
        with pytest.raises(DatabaseError):
            await ops.import_workspace(ImportWorkspaceRequest(file=bad, name="bad"))
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "bad"}, limit=1)
        )
        assert found
        assert found[0].status is WorkspaceStatus.DELETING
        failing = False
        await ops.delete_workspace(DeleteWorkspaceRequest(name="bad", confirm="bad"))
        assert not await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "bad"}, limit=1)
        )


async def test_export_workspace_works_while_suspended_and_creates_no_folder_when_refused(
    hub: Hub, tmp_path: Path
) -> None:
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.suspend_workspace(WorkspaceRequest(name="a"))
        file = tmp_path / "suspended" / "export.db"
        exported = await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        assert exported.manifest.workspace == "a"
        assert file.exists()
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "a"}, limit=1)
        )
        assert found
        await services.hub.upsert_record(
            found[0].model_copy(update={"status": WorkspaceStatus.DELETING})
        )
        refused = tmp_path / "deleting" / "export.db"
        with pytest.raises(NotAllowed):
            await ops.export_workspace(ExportWorkspaceRequest(name="a", file=refused))
        assert not refused.parent.exists()


async def test_export_creates_both_files_private_before_copying(
    hub: Hub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "export.db"
    manifest = file.with_name(file.name + ".manifest.json")
    seen: list[tuple[int, int]] = []
    original = hub_operations_module._copy_workspace  # pyright: ignore[reportPrivateUsage]

    async def spy(source: DatabasePlugin, target: DatabasePlugin) -> Any:
        seen.append((stat.S_IMODE(file.stat().st_mode), stat.S_IMODE(manifest.stat().st_mode)))
        return await original(source, target)

    monkeypatch.setattr(hub_operations_module, "_copy_workspace", spy)
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
    assert seen == [(0o600, 0o600)]


async def test_import_refuses_an_existing_workspace_before_probing_its_storage(
    hub: Hub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "export.db"
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        probed: list[Workspace] = []
        original = ops._storage_has_data  # pyright: ignore[reportPrivateUsage]

        async def spy(workspace: Workspace) -> bool:
            probed.append(workspace)
            return await original(workspace)

        monkeypatch.setattr(ops, "_storage_has_data", spy)
        with pytest.raises(AlreadyExists, match="workspace called 'a'"):
            await ops.import_workspace(ImportWorkspaceRequest(file=file, name="a"))
        assert probed == []


async def test_export_counts_repeated_pages_once(
    hub: Hub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with await hub.services() as services:
        service = await services.get("a")
        await service.db.add_download(
            DownloadRecord(url="https://example.com/one", site_key="example.com")
        )
        await service.db.add_download(
            DownloadRecord(url="https://example.com/two", site_key="example.com")
        )
        kind = next(k for k in record_kinds() if k.scope is not RecordScope.HUB)
        await service.db.upsert_record(kind.example())
        source = service.db.database(service.db.primary)
        original_downloads = source.list_downloads
        original_records = source.list_records

        async def repeated_downloads(query: Any) -> Any:
            page = await original_downloads(query)
            if query.offset == 0 and page:
                return [*page, *page]
            return page

        async def repeated_records(kind_arg: Any, query: Any) -> Any:
            page = await original_records(kind_arg, query)
            if kind_arg is kind and query.offset == 0 and page:
                return [*page, *page]
            return page

        monkeypatch.setattr(source, "list_downloads", repeated_downloads)
        monkeypatch.setattr(source, "list_records", repeated_records)
        ops = HubOperations(services)
        exported = await ops.export_workspace(
            ExportWorkspaceRequest(name="a", file=tmp_path / "export.db")
        )
        assert exported.manifest.downloads == 2
        assert exported.manifest.records[kind.kind] == 1


async def test_api_and_mcp_refuse_export_and_import_paths_outside_the_exports_folder(
    hub: Hub, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.db"
    async with hub.client() as client:
        refused = await client.post("/hub/workspaces/a/export", json={"file": str(outside)})
        assert refused.status_code == 403, refused.text
        assert not outside.exists()
        session = await _mcp_session(client)
        answer = await _mcp_call(
            client, session, "export_workspace", {"name": "a", "file": str(outside)}
        )
        assert answer["result"]["isError"] is True
        assert not outside.exists()
        refused_import = await client.post(
            "/hub/workspaces/import", json={"file": str(outside), "name": "copy"}
        )
        assert refused_import.status_code == 403, refused_import.text


async def test_a_failed_export_leaves_no_file_and_raises_the_original_error(
    hub: Hub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "export.db"
    manifest = file.with_name(file.name + ".manifest.json")

    async def fail(source: DatabasePlugin, target: DatabasePlugin) -> Any:
        raise RuntimeError("copy failed halfway")

    monkeypatch.setattr(hub_operations_module, "_copy_workspace", fail)
    async with await hub.services() as services:
        ops = HubOperations(services)
        with pytest.raises(RuntimeError, match="copy failed halfway"):
            await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
    assert not file.exists()
    assert not manifest.exists()


async def test_export_manifest_race_raises_already_exists_and_keeps_the_other_manifest(
    hub: Hub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "export.db"
    manifest = file.with_name(file.name + ".manifest.json")
    real_open = os.open

    def racing_open(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        if Path(os.fsdecode(path)) == file:
            manifest.write_text("other export")
        return fd

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", racing_open)
        async with await hub.services() as services:
            ops = HubOperations(services)
            with pytest.raises(AlreadyExists):
                await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
    assert not file.exists()
    assert manifest.read_text() == "other export"


async def test_exporting_a_suspended_workspace_does_not_start_its_service(
    hub: Hub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.suspend_workspace(WorkspaceRequest(name="a"))

        async def fail_start(self: UDLService) -> None:
            raise AssertionError("export must not start the workspace's service")

        monkeypatch.setattr(UDLService, "start", fail_start)
        file = tmp_path / "export.db"
        exported = await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        assert exported.manifest.workspace == "a"
        assert file.exists()


async def test_exporting_a_suspended_workspace_does_not_run_a_due_schedule(
    hub: Hub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with await hub.services() as services:
        service = await services.get("a")
        await service.set_schedule(SetScheduleRequest(name="tick", cron="* * * * *"))
        ops = HubOperations(services)
        await ops.suspend_workspace(WorkspaceRequest(name="a"))
        file = tmp_path / "export.db"
        await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        await ops.resume_workspace(WorkspaceRequest(name="a"))
        resumed = await services.get("a")
        events = await resumed.db.list_records(EventRecord, RecordQuery())
        assert events == []


def _runtime_active(app: FastAPI | None, name: str) -> bool:
    assert app is not None
    runtimes = app.state.workspace_runtimes
    runtime = runtimes.runtime(name)
    return runtime is not None and runtime.active


async def test_the_hub_status_names_each_workspace_and_its_runtime_through_all_three(
    tmp_path: Path,
) -> None:
    hub = Hub(tmp_path, api_key="s3cret", automations_enabled=True)
    await hub.seed()
    async with await hub.services() as services:
        await services.hub.upsert_record(Workspace(name="acme"))
        await services.hub.upsert_record(Workspace(name="off", status=WorkspaceStatus.SUSPENDED))

    async with hub.client() as client:
        await wait_until(lambda: _runtime_active(hub.app, "default"))
        await wait_until(lambda: _runtime_active(hub.app, "acme"))

        answer = await client.get("/hub/status")
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert body["hub_error"] is None
        assert [one["name"] for one in body["workspaces"]] == ["a", "acme", "default", "off"]
        by_name = {one["name"]: one for one in body["workspaces"]}
        assert by_name["acme"]["automations"] == AutomationState.RUNNING
        assert by_name["default"]["automations"] == AutomationState.RUNNING
        assert by_name["acme"]["status"] == "active"
        assert by_name["off"]["status"] == "suspended"
        assert by_name["off"]["automations"] == AutomationState.STOPPED

        session = await _mcp_session(client)
        mcp_answer = await _mcp_call(client, session, "get_hub_status", {})
        assert not mcp_answer["result"].get("isError"), mcp_answer
        structured = mcp_answer["result"]["structuredContent"]
        assert structured["hub_error"] is None
        assert [one["name"] for one in structured["workspaces"]] == [
            "a",
            "acme",
            "default",
            "off",
        ]
        mcp_by_name = {one["name"]: one for one in structured["workspaces"]}
        assert mcp_by_name["acme"]["automations"] == AutomationState.RUNNING
        assert mcp_by_name["default"]["automations"] == AutomationState.RUNNING
        assert mcp_by_name["off"]["automations"] == AutomationState.STOPPED

        config = write_config(tmp_path)

        def cli_status() -> dict[str, Any]:
            result = CliRunner().invoke(
                cli_app,
                ["--config", str(config), "hub", "status", "--json"],
                obj=hub.make_service,
                env={"COLUMNS": "200"},
            )
            assert result.exit_code == 0, result.output
            return json.loads(result.stdout)

        cli = await asyncio.to_thread(cli_status)
        assert cli["hub_error"] is None
        assert [one["name"] for one in cli["workspaces"]] == ["a", "acme", "default", "off"]
        cli_by_name = {one["name"]: one for one in cli["workspaces"]}
        assert cli_by_name["acme"]["automations"] == AutomationState.ELSEWHERE
        assert cli_by_name["acme"]["holder"]
        assert cli_by_name["default"]["automations"] == AutomationState.ELSEWHERE
        assert cli_by_name["default"]["holder"]
        assert cli_by_name["off"]["automations"] == AutomationState.STOPPED


async def test_the_hub_status_shows_a_broken_workspace_without_stopping_the_others(
    tmp_path: Path,
) -> None:
    hub = Hub(tmp_path, api_key="s3cret", automations_enabled=True)
    await hub.seed()
    broken = tmp_path / "not-a-file"
    broken.mkdir()
    bad = DBConnectionConfig(
        name="workspace", plugin="sqlite", url=f"sqlite:///{broken}", primary=True
    )
    async with await hub.services() as services:
        await services.hub.upsert_record(Workspace(name="broken", db=[bad]))
        await services.hub.upsert_record(Workspace(name="off", status=WorkspaceStatus.SUSPENDED))

    async with hub.client() as client:
        await wait_until(lambda: _runtime_active(hub.app, "default"))
        answer = await client.get("/hub/status")
        assert answer.status_code == 200, answer.text
        body = answer.json()
        by_name = {one["name"]: one for one in body["workspaces"]}
        assert by_name["broken"]["error"] is not None
        assert "password" not in by_name["broken"]["error"].lower()
        assert by_name["default"]["error"] is None
        assert by_name["default"]["automations"] == AutomationState.RUNNING


async def test_the_hub_status_reports_a_hub_database_that_cannot_be_read(tmp_path: Path) -> None:
    hub = Hub(tmp_path)
    (tmp_path / "hub.db").mkdir()
    config = write_config(tmp_path)

    services = WorkspaceServices(
        hub.settings, registry=hub.registry, clock=hub.clock, make_service=hub.make_service
    )
    try:
        status = await HubOperations(services).get_hub_status(HubStatusRequest())
    finally:
        await services.close_all()
        await services.hub.close()
    assert status.hub_error is not None
    assert "password" not in status.hub_error.lower()
    assert status.workspaces == []

    runner = CliRunner()
    hub_result = await asyncio.to_thread(
        runner.invoke,
        cli_app,
        ["--config", str(config), "hub", "status"],
        obj=hub.make_service,
        env={"COLUMNS": "200"},
    )
    status_result = await asyncio.to_thread(
        runner.invoke,
        cli_app,
        ["--config", str(config), "status"],
        obj=hub.make_service,
        env={"COLUMNS": "200"},
    )
    assert hub_result.exit_code == status_result.exit_code == 1
    assert "hub' database failed" in hub_result.output


async def test_get_status_in_a_workspace_names_no_other_workspace(tmp_path: Path) -> None:
    hub = Hub(tmp_path, api_key="s3cret")
    await hub.seed()
    async with await hub.services() as services:
        await services.hub.upsert_record(Workspace(name="acme"))
        await services.hub.upsert_record(Workspace(name="off", status=WorkspaceStatus.SUSPENDED))

    async with hub.client() as client:
        answer = await client.get("/status", headers={"X-UDL-Workspace": "acme"})
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert "workspaces" not in body
        assert "hub_error" not in body
        text = json.dumps(body)
        assert "default" not in text
        assert "off" not in text

        session = await _mcp_session(client, "/w/acme/mcp")
        mcp_answer = await _mcp_call(client, session, "get_status", {}, "/w/acme/mcp")
        assert not mcp_answer["result"].get("isError"), mcp_answer
        structured = mcp_answer["result"]["structuredContent"]
        assert "workspaces" not in structured
        assert "hub_error" not in structured
        assert "default" not in json.dumps(structured)
        assert "off" not in json.dumps(structured)

    config = write_config(tmp_path)

    def cli_status() -> dict[str, Any]:
        result = CliRunner().invoke(
            cli_app,
            ["--config", str(config), "-W", "acme", "status", "--json"],
            obj=hub.make_service,
            env={"COLUMNS": "200"},
        )
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    body = await asyncio.to_thread(cli_status)
    assert "workspaces" not in body
    assert "hub_error" not in body
    assert "default" not in json.dumps(body)
    assert "off" not in json.dumps(body)


async def test_the_hub_rule_refuses_the_hub_status_to_agent_and_chat_tokens(hub: Hub) -> None:
    async with await hub.services() as services:
        ops = HubOperations(services)
        for principal in (
            Principal(kind=PrincipalKind.AGENT, name="a", role="manager"),
            Principal(kind=PrincipalKind.AGENT, name="a", role="implementer"),
            Principal(kind=PrincipalKind.CHAT, name="c"),
        ):
            token = current_principal.set(principal)
            try:
                with pytest.raises(NotAllowed):
                    await ops.call("get_hub_status", HubStatusRequest())
            finally:
                current_principal.reset(token)


def test_the_cli_refuses_hub_status_on_a_standalone_udl(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[db]\n")
    hub = Hub(tmp_path)
    result = CliRunner().invoke(
        cli_app,
        ["--config", str(config), "hub", "status"],
        obj=hub.make_service,
        env={"COLUMNS": "200"},
    )
    assert result.exit_code == 2
    assert "isn't a hub" in result.output


async def test_the_api_refuses_hub_status_on_a_standalone_udl(tmp_path: Path) -> None:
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
        answer = await client.get("/hub/status")
        assert answer.status_code == 404


async def test_audit_is_off_by_default_and_can_be_turned_on_and_off(tmp_path: Path) -> None:
    from udl.people.operations import (
        AuditEnabledChanged,
        AuditStatus,
        GetAuditStatusRequest,
        SetAuditEnabledRequest,
    )

    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        status = await ops.call("get_audit_status", GetAuditStatusRequest())
        assert isinstance(status, AuditStatus)
        assert status.enabled is False
        await ops.call("create_workspace", CreateWorkspaceRequest(name="quiet"))
        assert await AuditLog(services.hub, "hub").entries() == []

        changed = await ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
        assert isinstance(changed, AuditEnabledChanged)
        assert changed.enabled is True
        entries = await AuditLog(services.hub, "hub").entries()
        assert [entry.action for entry in entries] == ["audit.turned_on"]
        await ops.call("create_workspace", CreateWorkspaceRequest(name="heard"))
        assert (await AuditLog(services.hub, "hub").entries())[-1].action == "create_workspace"

        changed = await ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=False))
        assert isinstance(changed, AuditEnabledChanged)
        assert changed.enabled is False
        entries = await AuditLog(services.hub, "hub").entries()
        assert entries[-1].action == "audit.turned_off"
        count = len(entries)
        await ops.call("create_workspace", CreateWorkspaceRequest(name="silent"))
        assert len(await AuditLog(services.hub, "hub").entries()) == count
        await ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
        entries = await AuditLog(services.hub, "hub").entries()
        assert [entry.action for entry in entries[-2:]] == ["audit.turned_off", "audit.turned_on"]
        assert entries[-1].prev_hash == entries[-2].hash


async def test_only_the_owner_and_a_hub_admin_may_switch_the_audit_log(
    tmp_path: Path,
) -> None:
    from udl.people.operations import SetAuditEnabledRequest

    hub = Hub(tmp_path)
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        for principal, allowed in (
            (Principal(kind=PrincipalKind.OWNER, name="owner"), True),
            (Principal(kind=PrincipalKind.AGENT, name="a", role="manager"), False),
            (Principal(kind=PrincipalKind.CHAT, name="c"), False),
        ):
            token = current_principal.set(principal)
            try:
                if allowed:
                    await ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
                    await ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=False))
                else:
                    with pytest.raises(NotAllowed):
                        await ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
            finally:
                current_principal.reset(token)


async def test_a_workspaces_audit_log_uses_the_hubs_signing_key_and_survives_deletion(
    tmp_path: Path,
) -> None:
    from udl.audit.chain import AuditCheckpoint, AuditGenesis, verify_checkpoint, verify_database
    from udl.audit.contents import entry_view
    from udl.audit.keys import AuditSigningKeys, load_signing_key
    from udl.people.operations import SetAuditEnabledRequest

    hub = Hub(tmp_path)
    hub.settings = hub.settings.model_copy(
        update={"audit": hub.settings.audit.model_copy(update={"reads": True})}
    )
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
        hub_keys = await services.hub.list_records(AuditSigningKeys, RecordQuery())
        assert len(hub_keys) == 1
        assert hub_keys[0].id == UUID(int=0)
        workspace = (
            await services.hub.list_records(Workspace, RecordQuery(where={"name": "a"}, limit=1))
        )[0]
        service = await services.get("a")
        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            await service.call("get_config", {})
        finally:
            current_principal.reset(token)
        log_name = str(workspace.id)
        assert await service.db.list_records(AuditSigningKeys, RecordQuery()) == []
        genesis = await service.db.list_records(AuditGenesis, RecordQuery(where={"log": log_name}))
        assert genesis
        assert genesis[0].hub_key == hub_keys[0].current
        checkpoints = await service.db.list_records(AuditCheckpoint, RecordQuery())
        assert checkpoints
        hub_key = await load_signing_key(services.base_store())
        assert all(verify_checkpoint(hub_key.public_key(), one) for one in checkpoints)
        await ops.call("delete_workspace", DeleteWorkspaceRequest(name="a", confirm="a"))
        verification = await verify_database(services.hub, log_name)
        assert verification.ok
        shown = await entry_view(services.hub, log_name, 1)
        assert shown is not None
        assert shown.action == "get_config"


async def test_a_workspaces_genesis_gets_the_hub_key_when_a_call_came_before_the_log_turned_on(
    tmp_path: Path,
) -> None:
    from udl.audit.chain import AuditGenesis
    from udl.audit.keys import AuditSigningKeys
    from udl.people.operations import SetAuditEnabledRequest

    hub = Hub(tmp_path)
    hub.settings = hub.settings.model_copy(
        update={"audit": hub.settings.audit.model_copy(update={"reads": True})}
    )
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        workspace = (
            await services.hub.list_records(Workspace, RecordQuery(where={"name": "a"}, limit=1))
        )[0]
        service = await services.get("a")
        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            await service.call("get_config", {})
            await ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
            await service.call("get_config", {})
        finally:
            current_principal.reset(token)
        log_name = str(workspace.id)
        keys = await services.hub.list_records(AuditSigningKeys, RecordQuery())
        assert len(keys) == 1
        genesis = await service.db.list_records(AuditGenesis, RecordQuery(where={"log": log_name}))
        assert genesis
        assert genesis[0].hub_key == keys[0].current


async def test_verify_on_a_live_workspace_uses_the_hubs_signing_key(tmp_path: Path) -> None:
    from udl.audit.chain import verify_database
    from udl.audit.keys import AuditSigningKeys
    from udl.people.operations import SetAuditEnabledRequest

    hub = Hub(tmp_path)
    hub.settings = hub.settings.model_copy(
        update={"audit": hub.settings.audit.model_copy(update={"reads": True})}
    )
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
        workspace = (
            await services.hub.list_records(Workspace, RecordQuery(where={"name": "a"}, limit=1))
        )[0]
        service = await services.get("a")
        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            await service.call("get_config", {})
        finally:
            current_principal.reset(token)
        assert await service.db.list_records(AuditSigningKeys, RecordQuery()) == []
        report = await verify_database(service.db, str(workspace.id), keys_db=service.audit_keys_db)
        assert report.ok
        assert report.checkpoints == 1


async def test_export_and_import_verify_and_move_a_workspace_audit_log(tmp_path: Path) -> None:
    import sqlite3

    from udl.audit.chain import verify_database
    from udl.people.operations import SetAuditEnabledRequest

    hub = Hub(tmp_path)
    hub.settings = hub.settings.model_copy(
        update={"audit": hub.settings.audit.model_copy(update={"reads": True})}
    )
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
        workspace = (
            await services.hub.list_records(Workspace, RecordQuery(where={"name": "a"}, limit=1))
        )[0]
        service = await services.get("a")
        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            await service.call("get_config", {})
        finally:
            current_principal.reset(token)
        log_name = str(workspace.id)
        from udl.audit.chain import write_checkpoint
        from udl.audit.contents import store_content
        from udl.audit.keys import load_signing_key

        stored = await store_content(service.db, log_name, {"note": "secret answer"})
        await AuditLog(service.db, log_name).append(
            AuditEntry(
                log=log_name,
                actor="agent:a",
                via=AuditVia.MCP,
                action="get_config",
                outcome=AuditOutcome.OK,
                by=DecidedBy.AI,
                asked=stored.digest,
            )
        )
        hub_key = await load_signing_key(services.base_store())
        await write_checkpoint(service.db, log_name, hub_key, hub.clock)
        file = tmp_path / "export.db"
        await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        await ops.import_workspace(ImportWorkspaceRequest(file=file, name="copy"))
        target = await services.get("copy")
        entries = await AuditLog(target.db, log_name).entries()
        assert [entry.action for entry in entries if entry.action == "get_config"]
        report = await verify_database(target.db, log_name, keys_db=services.hub)
        assert report.ok
        assert report.foreign_key is None
        from udl.audit.keys import AuditAcceptedKey

        assert await services.hub.list_records(AuditAcceptedKey, RecordQuery()) == []

        for label, statement in (
            ("entry", "UPDATE record_audit_entry SET data = json_set(data, '$.action', 'x')"),
            ("content", "DELETE FROM record_audit_content"),
            (
                "checkpoint",
                "UPDATE record_audit_checkpoint SET data = json_set(data, '$.signature', 'bad')",
            ),
        ):
            bad = tmp_path / f"bad-{label}.db"
            bad.write_bytes(file.read_bytes())
            conn = sqlite3.connect(bad)
            try:
                for (name,) in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger'"
                ).fetchall():
                    conn.execute(f'DROP TRIGGER "{name}"')
                conn.execute(statement)
                conn.commit()
            finally:
                conn.close()
            with pytest.raises(DatabaseError):
                await ops.import_workspace(ImportWorkspaceRequest(file=bad, name=label))
            found = await services.hub.list_records(Workspace, RecordQuery(where={"name": label}))
            assert not found


async def test_export_and_import_refuse_a_log_whose_checkpoints_were_deleted(
    tmp_path: Path,
) -> None:
    import sqlite3

    from udl.audit.chain import write_checkpoint
    from udl.audit.keys import load_signing_key
    from udl.people.operations import SetAuditEnabledRequest

    hub = Hub(tmp_path)
    hub.settings = hub.settings.model_copy(
        update={"audit": hub.settings.audit.model_copy(update={"reads": True})}
    )
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
        workspace = (
            await services.hub.list_records(Workspace, RecordQuery(where={"name": "a"}, limit=1))
        )[0]
        service = await services.get("a")
        log_name = str(workspace.id)
        log = AuditLog(service.db, log_name)
        for _ in range(2001):
            await log.append(
                AuditEntry(
                    log=log_name,
                    actor="agent:a",
                    via=AuditVia.MCP,
                    action="get_config",
                    outcome=AuditOutcome.OK,
                    by=DecidedBy.AI,
                )
            )
        hub_key = await load_signing_key(services.base_store())
        await write_checkpoint(service.db, log_name, hub_key, hub.clock)
        file = tmp_path / "export.db"
        await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        bad = tmp_path / "bad-checkpoints.db"
        bad.write_bytes(file.read_bytes())
        conn = sqlite3.connect(bad)
        try:
            for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            ).fetchall():
                conn.execute(f'DROP TRIGGER "{name}"')
            conn.execute("DELETE FROM record_audit_checkpoint")
            conn.commit()
        finally:
            conn.close()
        with pytest.raises(DatabaseError, match="no signature for entries"):
            await ops.import_workspace(ImportWorkspaceRequest(file=bad, name="badcheckpoints"))
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "badcheckpoints"})
        )
        assert not found


async def test_import_refuses_a_stranger_key_for_this_hub_s_own_logs(tmp_path: Path) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from udl.audit.keys import AuditAcceptedKey, ensure_keys, public_key_text
    from udl.people.operations import SetAuditEnabledRequest
    from udl.plugins.registry import DATABASES

    main = Hub(tmp_path / "main")
    await main.seed()
    async with await main.services() as services:
        main_a = (
            await services.hub.list_records(Workspace, RecordQuery(where={"name": "a"}, limit=1))
        )[0]
        ops = HubOperations(services)
        other = Hub(tmp_path / "other")
        await other.seed()
        async with await other.services() as other_services:
            other_ops = HubOperations(other_services)
            await other_ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
            other_a = (
                await other_services.hub.list_records(
                    Workspace, RecordQuery(where={"name": "a"}, limit=1)
                )
            )[0]
            await ensure_keys(other_services.hub, other_services.base_store(), other.clock)
            other_service = await other_services.get("a")
            await AuditLog(other_service.db, str(other_a.id)).append(
                AuditEntry(
                    log=str(other_a.id),
                    actor="user:owner",
                    via=AuditVia.API,
                    action="set_config",
                    outcome=AuditOutcome.OK,
                    by=DecidedBy.RULE,
                )
            )
            export = tmp_path / "other-a.db"
            await other_ops.export_workspace(ExportWorkspaceRequest(name="a", file=export))

            foreign = Ed25519PrivateKey.generate()
            foreign_text = public_key_text(foreign.public_key())
            hub_bad = tmp_path / "hub-log.db"
            hub_bad.write_bytes(export.read_bytes())
            plugin = other_services.registry.get(DATABASES, "sqlite")(
                DBConnectionConfig(
                    name="tamper", plugin="sqlite", url=f"sqlite:///{hub_bad}", primary=True
                )
            )
            await plugin.connect()
            try:
                await AuditLog(plugin, "hub", hub_key=foreign_text).append(
                    AuditEntry(
                        log="hub",
                        actor="user:owner",
                        via=AuditVia.API,
                        action="get_config",
                        outcome=AuditOutcome.OK,
                        by=DecidedBy.RULE,
                    )
                )
            finally:
                await plugin.close()
            with pytest.raises(NotAllowed, match="hub"):
                await ops.import_workspace(ImportWorkspaceRequest(file=hub_bad, name="badhub"))
            assert not await services.hub.list_records(
                Workspace, RecordQuery(where={"name": "badhub"})
            )

            await other_services.hub.upsert_record(Workspace(id=main_a.id, name="z"))
            z_service = await other_services.get("z")
            await AuditLog(z_service.db, str(main_a.id)).append(
                AuditEntry(
                    log=str(main_a.id),
                    actor="user:owner",
                    via=AuditVia.API,
                    action="set_config",
                    outcome=AuditOutcome.OK,
                    by=DecidedBy.RULE,
                )
            )
            clash = tmp_path / "workspace-clash.db"
            await other_ops.export_workspace(ExportWorkspaceRequest(name="z", file=clash))
            with pytest.raises(NotAllowed, match=str(main_a.id)):
                await ops.import_workspace(ImportWorkspaceRequest(file=clash, name="badclash"))
            assert not await services.hub.list_records(
                Workspace, RecordQuery(where={"name": "badclash"})
            )

            from udl.audit.chain import AuditGenesis

            victim = await services.hub.upsert_record(Workspace(name="victim"))
            victim_service = await services.get("victim")
            await AuditLog(victim_service.db, str(victim.id)).append(
                AuditEntry(
                    log=str(victim.id),
                    actor="user:owner",
                    via=AuditVia.API,
                    action="set_config",
                    outcome=AuditOutcome.OK,
                    by=DecidedBy.RULE,
                )
            )
            await other_services.hub.upsert_record(Workspace(id=victim.id, name="y"))
            y_service = await other_services.get("y")
            await AuditLog(y_service.db, str(victim.id)).append(
                AuditEntry(
                    log=str(victim.id),
                    actor="user:owner",
                    via=AuditVia.API,
                    action="set_config",
                    outcome=AuditOutcome.OK,
                    by=DecidedBy.RULE,
                )
            )
            deleted_file = tmp_path / "deleted-workspace.db"
            await other_ops.export_workspace(ExportWorkspaceRequest(name="y", file=deleted_file))
            await ops.delete_workspace(DeleteWorkspaceRequest(name="victim", confirm="victim"))
            assert await services.hub.list_records(
                AuditGenesis, RecordQuery(where={"log": str(victim.id)})
            )
            with pytest.raises(NotAllowed, match=str(victim.id)):
                await ops.import_workspace(
                    ImportWorkspaceRequest(file=deleted_file, name="reimported")
                )
            assert not await services.hub.list_records(
                Workspace, RecordQuery(where={"name": "reimported"})
            )
            assert await services.hub.list_records(AuditAcceptedKey, RecordQuery()) == []
            assert other_a.id != main_a.id


async def test_an_import_before_the_first_checkpoint_keeps_both_keys(tmp_path: Path) -> None:
    from udl.audit.keys import AuditAcceptedKey, AuditSigningKeys, ensure_keys
    from udl.people.operations import SetAuditEnabledRequest

    other = Hub(tmp_path / "other")
    await other.seed()
    async with await other.services() as other_services:
        other_ops = HubOperations(other_services)
        await other_ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
        other_a = (
            await other_services.hub.list_records(
                Workspace, RecordQuery(where={"name": "a"}, limit=1)
            )
        )[0]
        await ensure_keys(other_services.hub, other_services.base_store(), other.clock)
        other_service = await other_services.get("a")
        await AuditLog(other_service.db, str(other_a.id)).append(
            AuditEntry(
                log=str(other_a.id),
                actor="user:owner",
                via=AuditVia.API,
                action="set_config",
                outcome=AuditOutcome.OK,
                by=DecidedBy.RULE,
            )
        )
        export = tmp_path / "other-a.db"
        await other_ops.export_workspace(ExportWorkspaceRequest(name="a", file=export))

        main = Hub(tmp_path / "main")
        await main.seed()
        async with await main.services() as main_services:
            main_ops = HubOperations(main_services)
            await main_ops.import_workspace(ImportWorkspaceRequest(file=export, name="copy"))
            accepted = await main_services.hub.list_records(AuditAcceptedKey, RecordQuery())
            assert accepted
            keys = await ensure_keys(main_services.hub, main_services.base_store(), main.clock)
            assert keys.current
            assert await main_services.hub.list_records(AuditSigningKeys, RecordQuery(limit=1))
            assert await main_services.hub.list_records(AuditAcceptedKey, RecordQuery()) == accepted
            await main_ops.delete_workspace(DeleteWorkspaceRequest(name="copy", confirm="copy"))
            await main_ops.import_workspace(ImportWorkspaceRequest(file=export, name="copy"))
            again = await main_services.hub.list_records(AuditAcceptedKey, RecordQuery())
            assert len(again) == len(accepted)


async def test_an_import_and_its_accepted_key_are_recorded_even_with_every_kind_off(
    tmp_path: Path,
) -> None:
    from udl.audit.chain import verify_database
    from udl.audit.keys import AuditAcceptedKey, ensure_keys
    from udl.people.operations import SetAuditChoicesRequest, SetAuditEnabledRequest

    other = Hub(tmp_path / "other")
    await other.seed()
    async with await other.services() as other_services:
        other_ops = HubOperations(other_services)
        await other_ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
        other_a = (
            await other_services.hub.list_records(
                Workspace, RecordQuery(where={"name": "a"}, limit=1)
            )
        )[0]
        await ensure_keys(other_services.hub, other_services.base_store(), other.clock)
        other_service = await other_services.get("a")
        await AuditLog(other_service.db, str(other_a.id)).append(
            AuditEntry(
                log=str(other_a.id),
                actor="user:owner",
                via=AuditVia.API,
                action="set_config",
                outcome=AuditOutcome.OK,
                by=DecidedBy.RULE,
            )
        )
        export = tmp_path / "other-a.db"
        await other_ops.export_workspace(ExportWorkspaceRequest(name="a", file=export))

        main = Hub(tmp_path / "main")
        await main.seed()
        async with await main.services() as main_services:
            main_ops = HubOperations(main_services)
            await main_ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
            await main_ops.call(
                "set_audit_choices",
                SetAuditChoicesRequest(
                    changes=False,
                    automations=False,
                    ai_changes=False,
                    ai_reads=False,
                    reads=False,
                    sensitive_reads=False,
                    refused=False,
                    streams=False,
                    sign_ins=False,
                ),
            )
            before = await AuditLog(main_services.hub, "hub").entries()
            await main_ops.call(
                "import_workspace", ImportWorkspaceRequest(file=export, name="copy")
            )
            entries = await AuditLog(main_services.hub, "hub").entries()
            assert [entry.action for entry in entries[len(before) :]] == ["import_workspace"]
            accepted = await main_services.hub.list_records(AuditAcceptedKey, RecordQuery())
            assert accepted
            count = len(entries)
            await main_ops.call("create_workspace", CreateWorkspaceRequest(name="skipped"))
            assert len(await AuditLog(main_services.hub, "hub").entries()) == count
            report = await verify_database(main_services.hub, "hub", keys_db=main_services.hub)
            assert report.ok is True


async def test_export_and_import_verify_and_move_a_workspace_audit_log_on_postgres(
    tmp_path: Path, postgres_url: str
) -> None:
    from udl.audit.chain import verify_database
    from udl.people.operations import SetAuditEnabledRequest
    from udl.plugins.databases.postgres import PostgresPlugin
    from udl.plugins.registry import DATABASES

    hub = Hub(tmp_path)
    hub.registry.register(DATABASES, PostgresPlugin)
    hub.settings = hub.settings.model_copy(
        update={
            "hub": hub.settings.hub.model_copy(
                update={"workspace_db": f"{postgres_url}?udl_schema=ws_{{workspace}}"}
            ),
            "audit": hub.settings.audit.model_copy(update={"reads": True}),
        }
    )
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
        workspace = (
            await services.hub.list_records(Workspace, RecordQuery(where={"name": "a"}, limit=1))
        )[0]
        service = await services.get("a")
        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            await service.call("get_config", {})
        finally:
            current_principal.reset(token)
        log_name = str(workspace.id)
        file = tmp_path / "export.db"
        await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        await ops.import_workspace(ImportWorkspaceRequest(file=file, name="copy"))
        target = await services.get("copy")
        entries = await AuditLog(target.db, log_name).entries()
        assert [entry.action for entry in entries if entry.action == "get_config"]
        report = await verify_database(target.db, log_name, keys_db=services.hub)
        assert report.ok
        assert report.foreign_key is None


async def test_export_and_import_keep_a_rotated_keys_list_and_verify_on_another_hub(
    tmp_path: Path,
) -> None:
    import sqlite3

    from udl.audit.chain import verify_database
    from udl.audit.keys import SIGNING_KEY_REF, ensure_keys
    from udl.people.operations import SetAuditEnabledRequest

    hub = Hub(tmp_path)
    hub.settings = hub.settings.model_copy(
        update={"audit": hub.settings.audit.model_copy(update={"reads": True})}
    )
    await hub.seed()
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
        workspace = (
            await services.hub.list_records(Workspace, RecordQuery(where={"name": "a"}, limit=1))
        )[0]
        service = await services.get("a")
        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            await service.call("get_config", {})
        finally:
            current_principal.reset(token)
        log_name = str(workspace.id)
        store = services.base_store()
        await store.delete(SIGNING_KEY_REF)
        await hub.clock.advance(timedelta(seconds=10))
        rotated = await ensure_keys(services.hub, store, hub.clock)
        assert len(rotated.keys) >= 2
        await hub.clock.advance(timedelta(hours=2))
        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            await service.call("get_config", {})
        finally:
            current_principal.reset(token)
        file = tmp_path / "export.db"
        await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        await ops.import_workspace(ImportWorkspaceRequest(file=file, name="copy"))
        target = await services.get("copy")
        report = await verify_database(target.db, log_name, keys_db=services.hub)
        assert report.ok
        other = Hub(tmp_path / "other")
        await other.seed()
        async with await other.services() as other_services:
            foreign = await verify_database(target.db, log_name, keys_db=other_services.hub)
            assert not foreign.ok
            assert foreign.foreign_key is not None
            other_ops = HubOperations(other_services)
            await other_ops.import_workspace(ImportWorkspaceRequest(file=file, name="copy"))
            other_target = await other_services.get("copy")
            imported = await verify_database(other_target.db, log_name, keys_db=other_services.hub)
            assert imported.ok
            from udl.audit.keys import AuditAcceptedKey

            accepted_records = await other_services.hub.list_records(
                AuditAcceptedKey, RecordQuery()
            )
            assert accepted_records
            for one in accepted_records:
                await other_services.hub.delete_record(AuditAcceptedKey, one.id)
            without = await verify_database(other_target.db, log_name, keys_db=other_services.hub)
            assert not without.ok
            for one in accepted_records:
                await other_services.hub.upsert_record(one)
            assert (await verify_database(other_target.db, log_name, keys_db=other_services.hub)).ok
            again = tmp_path / "again.db"
            await other_ops.export_workspace(ExportWorkspaceRequest(name="copy", file=again))
            third = Hub(tmp_path / "third")
            await third.seed()
            async with await third.services() as third_services:
                third_ops = HubOperations(third_services)
                await third_ops.import_workspace(ImportWorkspaceRequest(file=again, name="copy"))
                third_target = await third_services.get("copy")
                on_third = await verify_database(
                    third_target.db, log_name, keys_db=third_services.hub
                )
                assert on_third.ok

        bad = tmp_path / "bad-keys.db"
        bad.write_bytes(file.read_bytes())
        conn = sqlite3.connect(bad)
        try:
            for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            ).fetchall():
                conn.execute(f'DROP TRIGGER "{name}"')
            conn.execute(
                "UPDATE record_audit_log_keys SET data = json_set(data, '$.keys[0].key', 'bad')"
            )
            conn.commit()
        finally:
            conn.close()
        with pytest.raises(DatabaseError):
            await ops.import_workspace(ImportWorkspaceRequest(file=bad, name="badkeys"))
