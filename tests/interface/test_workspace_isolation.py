"""
-----------------------------
- test_workspace_isolation.py -
-----------------------------

The isolation proof (31.8): a record stored in workspace `a` is never seen, named or changed in
workspace `b`, over every database plugin and every operation the service offers.
"""

# System Imports
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

# Package Imports
import pytest
from pydantic import BaseModel, ValidationError
from pymongo import MongoClient
from sqlalchemy.exc import DBAPIError

# Local Imports
from support.clock import FakeClock
from support.databases import PLUGINS, connection_for
from support.engine import registry, settings
from support.records import Tally
from udl.config import AISettings, AutomationsSettings, Settings
from udl.core.jobs import InstanceLock
from udl.core.operations import Operation
from udl.core.service import UDLService
from udl.db.models import Site
from udl.db.records import Record, RecordQuery, RecordScope, record_kinds
from udl.errors import DoesNotExist, NotAllowed, UDLError
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.hub.services import WorkspaceServices
from udl.plugins.databases.postgres import PostgresPlugin
from udl.plugins.databases.sqlite import SQLitePlugin

WORKSPACE_NAMES = ("a", "b")


def _workspace_db(
    request: pytest.FixtureRequest, plugin: str
) -> tuple[str, MongoClient[dict[str, Any]] | None]:
    """The URL template for one workspace's database, and a Mongo client to clean it up."""
    if plugin == "sqlite":
        return f"sqlite:///{request.getfixturevalue('tmp_path')}/workspaces/{{workspace}}.db", None
    if plugin == "postgres":
        base = connection_for(request, plugin).url
        return f"{base}?udl_schema=ws_{{workspace}}", None
    base = connection_for(request, plugin).url
    parts = urlsplit(base)
    database = parts.path.lstrip("/")
    template = urlunsplit(parts._replace(path=f"/{database}_{{workspace}}"))
    client: MongoClient[dict[str, Any]] = MongoClient(base)
    return template, client


@pytest.fixture(params=sorted({"sqlite", "postgres", "mongodb"}))
def workspace_db(
    request: pytest.FixtureRequest,
) -> Iterator[tuple[str, str]]:
    """A fresh template for workspace databases, of each plugin that can isolate workspaces."""
    plugin: str = request.param
    template, client = _workspace_db(request, plugin)
    yield plugin, template
    if client is not None:
        try:
            base = urlsplit(template).path.lstrip("/").removesuffix("_{workspace}")
            for name in WORKSPACE_NAMES:
                client.drop_database(f"{base}_{name}")
        finally:
            client.close()


class IsolationHub:
    """A hub with two workspaces on the same database plugin."""

    def __init__(self, tmp_path: Path, plugin: str, template: str) -> None:
        self.tmp_path = tmp_path
        self.clock = FakeClock()
        self.calls = 0
        databases = [SQLitePlugin] if plugin == "sqlite" else [SQLitePlugin, PLUGINS[plugin]]
        self.plugins = registry(databases=databases)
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
                "workspace_db": template,
                "max_active_runtimes": 10,
            }
        )
        self.settings = settings(
            tmp_path,
            hub=hub,
            automations=AutomationsSettings(
                enabled=False, scripts_dir=tmp_path / "scripts", timezone="UTC"
            ),
            ai=AISettings(detect_ollama=False),
        )

    def make_service(self, config: Settings) -> UDLService:
        self.calls += 1
        return UDLService(
            config,
            registry=self.plugins,
            clock=self.clock,
            lock=InstanceLock(self.tmp_path / f"lock-{self.calls}"),
            progress_interval=0,
        )

    async def open(self) -> WorkspaceServices:
        services = WorkspaceServices(
            self.settings,
            registry=self.plugins,
            clock=self.clock,
            make_service=self.make_service,
        )
        await services.hub.connect()
        for name in WORKSPACE_NAMES:
            await services.hub.upsert_record(Workspace(name=name))
        return services


def _marked(record: Record) -> Record:
    """The record with a unique name (so a response cannot contain its name by coincidence)."""
    if isinstance(getattr(record, "name", None), str):
        return record.model_copy(update={"name": f"isolated-{type(record).__name__}"})
    return record


def _record_examples() -> list[Record]:
    found: list[Record] = []
    for kind in record_kinds():
        if kind.scope is RecordScope.HUB:
            continue
        if hasattr(kind, "example"):
            found.append(_marked(kind.example()))
    return found


def _placeholder(name: str, annotation: Any) -> Any:
    """A minimal valid value for a required request field."""
    if annotation is uuid.UUID or str(annotation) == "<class 'uuid.UUID'>":
        return uuid.uuid4()
    if name == "url":
        return "http://127.0.0.1:9/"
    if name == "urls":
        return ["http://127.0.0.1:9/"]
    if name == "site":
        return "example.com"
    if name == "chain":
        return "video@src"
    if name == "spec":
        return "* * * * *"
    if name == "host":
        return "local"
    if name in {"name", "account", "project", "task", "agent", "provider"}:
        return "isolated-placeholder"
    if name == "events":
        return ["custom.probe"]
    if name == "actions":
        return ["isolated-action"]
    if name == "plugin":
        return "script"
    if name == "tool":
        return "http"
    if annotation is str:
        return "isolated-placeholder"
    raise AssertionError(f"no placeholder for required field {name!r} of {annotation!r}")


def _request(op: Operation, overrides: dict[str, Any] | None = None) -> BaseModel:
    values: dict[str, Any] = {}
    for field_name, info in op.request.model_fields.items():
        if info.is_required():
            values[field_name] = _placeholder(field_name, info.annotation)
    if op.name == "set_schedule":
        values.setdefault("cron", "* * * * *")
    if overrides:
        for key, value in overrides.items():
            if key in op.request.model_fields and value is not None:
                values[key] = value
    return op.request.model_validate(values)


def _text(response: object) -> str:
    if isinstance(response, BaseModel):
        return response.model_dump_json()
    return str(response)


def _identifiers(record: Record) -> dict[str, Any]:
    """The values a request can use to name this record, by request field name."""
    found: dict[str, Any] = {}
    data = record.model_dump()
    if "id" in data:
        found["id"] = data["id"]
    if isinstance(data.get("name"), str):
        found["name"] = data["name"]
    for field_name in ("site", "host", "account", "plugin", "key"):
        if isinstance(data.get(field_name), str):
            found[field_name] = data[field_name]
    kind = type(record).__name__
    if kind == "Site" and isinstance(data.get("key"), str):
        found["site"] = data["key"]
    if kind == "Account" and isinstance(data.get("name"), str):
        integration = data.get("integration")
        found["account"] = (
            f"{integration}:{data['name']}" if isinstance(integration, str) else data["name"]
        )
    if kind == "Host" and isinstance(data.get("name"), str):
        found["host"] = data["name"]
    if kind == "AIProvider" and isinstance(data.get("name"), str):
        found["provider"] = data["name"]
    if kind == "PluginSettings" and isinstance(data.get("plugin"), str):
        found["name"] = data["plugin"]
    return found


async def test_a_record_in_one_workspace_is_invisible_and_untouchable_in_another(
    workspace_db: tuple[str, str], tmp_path: Path
) -> None:
    plugin, template = workspace_db
    services = await IsolationHub(tmp_path, plugin, template).open()
    try:
        a = await services.get("a")
        b = await services.get("b")

        records = _record_examples()
        for record in records:
            await a.db.upsert_record(record)
        site = Site(key="isolated-a.example", name="Isolated Site A")
        await a.db.upsert_site(site)

        names_and_ids: list[str] = []
        for record in records:
            names_and_ids.append(str(record.id))
            name = getattr(record, "name", None)
            if isinstance(name, str):
                names_and_ids.append(name)
        names_and_ids.extend([site.key, site.name or "", str(site.id)])

        read_only = [op for op in b.operations if op.hints.read_only]
        for op in read_only:
            request = _request(op)
            try:
                response = await op.method(b, request)
            except UDLError:
                continue
            text = _text(response)
            for marker in names_and_ids:
                assert marker not in text, (
                    f"workspace b's {op.name} response mentions workspace a's {marker!r}: {text}"
                )

        # Every get_ naming a record in b is DoesNotExist; deletes remove nothing.
        for record in records:
            identifiers = _identifiers(record)
            if not identifiers:
                continue
            for op in sorted(b.operations, key=lambda item: item.name):
                if not op.name.startswith(("get_", "delete_")):
                    continue
                overrides = {
                    key: value
                    for key, value in identifiers.items()
                    if key in op.request.model_fields
                }
                if not overrides:
                    continue
                request = _request(op, overrides)
                if op.name.startswith("get_"):
                    with pytest.raises(DoesNotExist):
                        await op.method(b, request)
                else:
                    try:
                        response = await op.method(b, request)
                    except DoesNotExist, NotAllowed:
                        continue
                    assert not getattr(response, "deleted", False), (
                        f"workspace b's {op.name} deleted something from workspace a"
                    )

        # A set_ naming a record in b never returns a's record.
        for record in records:
            identifiers = _identifiers(record)
            if not identifiers:
                continue
            for op in sorted(b.operations, key=lambda item: item.name):
                if not op.name.startswith("set_"):
                    continue
                overrides = {
                    key: value
                    for key, value in identifiers.items()
                    if key in op.request.model_fields
                }
                if not overrides:
                    continue
                try:
                    request = _request(op, overrides)
                except ValidationError:
                    continue
                try:
                    response = await op.method(b, request)
                except UDLError:
                    continue
                assert str(record.id) not in _text(response)
    finally:
        await services.close_all()
        await services.hub.close()


async def test_postgres_connections_with_a_failed_first_transaction_keep_workspaces_apart(
    tmp_path: Path, postgres_url: str
) -> None:
    template = f"{postgres_url}?udl_schema=ws_{{workspace}}"
    services = await IsolationHub(tmp_path, "postgres", template).open()
    try:
        a = await services.get("a")
        b = await services.get("b")
        a_db = a.db.database(a.db.primary)
        b_db = b.db.database(b.db.primary)
        assert isinstance(a_db, PostgresPlugin)
        assert isinstance(b_db, PostgresPlugin)
        connections = {
            "a": [await a_db.engine.connect() for _ in range(3)],
            "b": [await b_db.engine.connect() for _ in range(3)],
        }
        try:
            for each in connections.values():
                for conn in each:
                    with pytest.raises(DBAPIError):
                        await conn.exec_driver_sql("SELECT 1 / 0")
                    await conn.rollback()
            for name, schema in (("a", "ws_a"), ("b", "ws_b")):
                for conn in connections[name]:
                    path = (await conn.exec_driver_sql("SHOW search_path")).scalar_one()
                    assert path == schema
            stored = await a.db.upsert_record(Tally(name="only-a"))
            assert await b.db.list_records(Tally, RecordQuery()) == []
            assert await a.db.list_records(Tally, RecordQuery()) == [stored]
        finally:
            for each in connections.values():
                for conn in each:
                    await conn.close()
    finally:
        await services.close_all()
        await services.hub.close()
