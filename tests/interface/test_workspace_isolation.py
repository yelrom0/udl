"""
-----------------------------
- test_workspace_isolation.py -
-----------------------------

The isolation proof (31.8): a record stored in workspace `a` is never seen, named or changed in
workspace `b`, over every database plugin and every operation the service offers.
"""

# System Imports
import inspect
import re
import uuid
from collections.abc import Iterator
from datetime import date
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

# Package Imports
import pytest
from pydantic import BaseModel
from pymongo import MongoClient
from sqlalchemy.exc import DBAPIError

# Local Imports
from support.apps import FakeApp
from support.clock import FakeClock
from support.databases import PLUGINS, connection_for
from support.engine import registry, settings
from support.records import Tally
from udl.config import AISettings, AutomationsSettings, Settings
from udl.core.jobs import InstanceLock
from udl.core.models import Deleted
from udl.core.operations import Operation
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.models import (
    DownloadQuery,
    DownloadRecord,
    Site,
    SiteQuery,
    Strategy,
    StrategySource,
)
from udl.db.records import RECORD_KINDS, Record, RecordQuery, RecordScope, record_kinds
from udl.errors import UDLError
from udl.hosts.shell import Host
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.hub.services import WorkspaceServices
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import OwnerKind
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import AgentSession, Project, ProjectRecords, Task
from udl.plugins.databases.postgres import PostgresPlugin
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import APPS

WORKSPACE_NAMES = ("a", "b")

# The operations allowed to refuse, with the error classes they may raise and why. Anything
# else that refuses fails the proof: an unexpected refusal would hide a broken call.
ALLOWED_REFUSALS: dict[str, tuple[set[str], str]] = {
    "check_account": (
        {"DoesNotExist", "ConfigError"},
        "the gmail integration is not in this registry, and a check names one account",
    ),
    "check_host": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "export_chain": ({"DoesNotExist"}, "a site without a learned chain has nothing to export"),
    "fetch_pages": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "get_account": (
        {"DoesNotExist", "ConfigError"},
        "names one account; only an account record's request matches one",
    ),
    "get_action": ({"DoesNotExist"}, "names one action; other records' requests name none"),
    "get_download": ({"DoesNotExist"}, "names one download; other records' requests name none"),
    "get_event": ({"DoesNotExist"}, "names one event; other records' requests name none"),
    "get_fetch": ({"DoesNotExist"}, "names one fetch; other records' requests name none"),
    "get_fetched_page": (
        {"DoesNotExist"},
        "names one fetched page; other records' requests name none",
    ),
    "get_group": (
        {"DoesNotExist"},
        "names one group; workspace b has none",
    ),
    "get_plugin_settings": (
        {"DoesNotExist"},
        "names one plugin with settings; other records' requests name none",
    ),
    "get_run": ({"DoesNotExist"}, "names one run; other records' requests name none"),
    "get_schedule": ({"DoesNotExist"}, "names one schedule; other records' requests name none"),
    "get_site": ({"DoesNotExist"}, "names one site; other records' requests name none"),
    "get_subscription": (
        {"DoesNotExist"},
        "names one subscription; other records' requests name none",
    ),
    "list_ai_models": (
        {"DoesNotExist"},
        "a provider record names a provider plugin this registry does not have",
    ),
    "list_cookies": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "list_events": (
        {"DoesNotExist"},
        "a filter names an account; the gmail integration is not in this registry",
    ),
    "list_hosts": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "list_scripts": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "orch_chat_get": (
        {"DoesNotExist"},
        "names one chat; other records' requests name none",
    ),
    "orch_estimate": (
        {"DoesNotExist"},
        "names one task; workspace b has its own project but no tasks",
    ),
    "orch_get_agent": (
        {"DoesNotExist"},
        "names one agent; other records' requests name none",
    ),
    "orch_get_feature": (
        {"DoesNotExist"},
        "names one feature; workspace b has its own project but no features",
    ),
    "orch_get_gate": (
        {"DoesNotExist"},
        "names one gate job; other records' requests name none",
    ),
    "orch_get_question": (
        {"DoesNotExist"},
        "names one question; workspace b has its own project but no questions",
    ),
    "orch_get_task": (
        {"DoesNotExist"},
        "names one task; workspace b has its own project but no tasks",
    ),
    "orch_get_project": (
        {"DoesNotExist"},
        "names one project; other records' requests name none",
    ),
    "orch_get_session": (
        {"DoesNotExist"},
        "names one session; other records' requests name none",
    ),
    "orch_host_health": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "orch_list_runners": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "orch_list_sign_ins": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "orch_pr_status": (
        {"DoesNotExist"},
        "names one task; GitHub is not a plugin here and workspace b has no tasks",
    ),
    "orch_readiness": (
        {"DoesNotExist"},
        "names one task; GitHub is not a plugin here and workspace b has no tasks",
    ),
    "probe_url": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "suggest_chain": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "test_chain": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "test_subscription": (
        {"DoesNotExist", "ConfigError"},
        "names one subscription; a test needs the gmail integration for its events",
    ),
    "delete_ai_provider": (
        {"DoesNotExist"},
        "workspace b has no such AI provider to delete",
    ),
    "delete_group": (
        {"DoesNotExist"},
        "names one group; workspace b has none",
    ),
    "delete_cookies": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "delete_host": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "set_host": ({"NotAllowed"}, "local operation, refused in a file-only workspace"),
    "set_account": (
        {"DoesNotExist"},
        "workspace b has no such account to edit; the gmail and github integrations are not here",
    ),
    "set_action": (
        {"PluginError"},
        "the script and ollama action plugins are not in this registry",
    ),
    "set_ai_provider": (
        {"ConfigError"},
        "the provider plugin named is not in this registry",
    ),
    "set_plugin_settings": (
        {"DoesNotExist"},
        "only a registered plugin with settings has settings to change",
    ),
    "set_subscription": (
        {"ConfigError"},
        "workspace b has no such action for the subscription to name",
    ),
}

# delete_* operations in workspace b that may answer Deleted(deleted=True) because they delete
# b's own record created during the write loop, not workspace a's. Each needs a reason.
ALLOWED_DELETIONS: dict[str, str] = {
    "delete_site": "set_site earlier in the loop stores b's own site with the same key",
}

# The record kinds no read-only operation shows, each with the reason. A new kind must be
# proven or listed here.
UNPROVEN: dict[str, str] = {
    "fake_tick": "the test app's record; FakeApp has no operation that reads records",
    "test_note": "a test-support record; no operation reads support records",
    "test_scratch": "a test-support record; no operation reads support records",
    "test_tally": "a test-support record; no operation reads support records",
    "fetch_site": "the ladder's learned rung per site; only fetch_pages/retry_fetch read it",
    "host": "listed only by list_hosts, a local operation refused in a file-only workspace",
    "lease": "the runtime's automations lease; no operation returns it",
    "orch_agent_token": "tokens are stored hashed and never listed or returned",
    "orch_chat_token": "tokens are stored hashed and never listed or returned",
    "orch_counter": "internal key counters; no operation returns them",
    "orch_name_rewrite": "the names rewrite's mark; internal to the rewrite, never returned",
    "orch_model_outage": "model outage records; internal to fallback, never listed by an operation",
    "orch_mention_run": "mention runs are shown with their note's runs; no separate list operation",
    "orch_mention_token": "mention tokens are stored hashed and never listed or returned",
    "orch_project_member": (
        "project membership records; read by grants, no read-only operation lists them"
    ),
    "orch_review": "only read while assessing a pull (readiness/pr_status need GitHub)",
    "orch_state_change": "task move history; written by moves, no read-only operation lists it",
    "orch_usage_alert": "usage alert state; internal to usage, no read-only operation lists it",
    "orch_wait": "the dispatcher's internal wait records; no read-only operation lists them",
    "plugin_settings": "only read for a registered plugin with settings; gmail is not here",
    "plugin_state": "an integration watcher's state; no read-only operation returns it",
    "remote_hub": "the node's logged-in hubs; local to the node, never a workspace record",
    "sign_in": "listed only by orch_list_sign_ins, a local operation refused in a file-only "
    "workspace",
    "ui_preference": "the owner's own menu; read by /session/preferences, not by an operation",
    "web_pairing": "one-time pairing codes are never listed; only their hashes are kept",
    "audit_entry": "read only by the audit log's own operations (list_audit, get_audit_entry)",
    "audit_content": "stored for the audit log's verification; no read-only operation lists it",
    "audit_checkpoint": "written by the audit log's checkpointing; never listed by an operation",
    "audit_genesis": "the audit log's genesis hash; internal to the chain, never returned",
    "audit_log_keys": (
        "public keys kept beside an exported or imported log; read only when the log is verified"
    ),
}

MARK_FIELDS = (
    "name",
    "title",
    "text",
    "description",
    "summary",
    "message",
    "label",
    "host",
    "reasons",
    "detail",
    "last_text",
    "subject",
    "by",
    "agent",
)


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
        self.plugins.register(APPS, Orch)
        self.plugins.register(APPS, FakeApp)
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


ROOT = Path(__file__).resolve().parents[2]
UDL_KIND_ROOTS = (ROOT / "src" / "udl", ROOT / "tests" / "support")


def _udl_record_kinds() -> list[type[Record]]:
    """The record kinds of udl, its plugins and tests/support, never one another test made."""
    found: list[type[Record]] = []
    for kind in record_kinds():
        module = inspect.getmodule(kind)
        source = getattr(module, "__file__", None) if module is not None else None
        if source is None:
            continue
        path = Path(source).resolve()
        if any(path.is_relative_to(root) for root in UDL_KIND_ROOTS):
            found.append(kind)
    return found


def _mark(record: Record) -> Record:
    """`record` with unique text in every field a response could show, so it cannot match by
    coincidence. Fields that name the record to other records (keys, project names) stay."""
    kind = type(record).__name__
    updates: dict[str, Any] = {}
    for field in MARK_FIELDS:
        if field not in type(record).model_fields:
            continue
        value = getattr(record, field)
        if not isinstance(value, str) or isinstance(value, Enum):
            continue
        if kind == "Project" and field == "name":
            continue
        updates[field] = f"iso-{kind.lower()}-{field}"
    if kind == "Link":
        updates["url"] = "https://github.com/iso-link/udl/pull/33"
    if kind == "PluginSettings":
        updates["values"] = {"marker": "iso-pluginsettings-values"}
    return record.model_copy(update=updates) if updates else record


def _record_examples() -> list[Record]:
    """Every non-hub record example, marked and linked so read-only operations can find it."""
    records: dict[str, Record] = {}
    for kind in _udl_record_kinds():
        if kind.scope is RecordScope.HUB:
            continue
        if not (kind.__module__.startswith(("udl.", "support."))):
            continue
        if hasattr(kind, "example"):
            records[kind.kind] = _mark(kind.example())
    if "orch_session_event" in records and "orch_agent_session" in records:
        session = records["orch_agent_session"]
        event = records["orch_session_event"]
        if isinstance(session, AgentSession):
            records["orch_session_event"] = event.model_copy(
                update={"session": session.id, "agent": session.agent}
            )
    if "orch_message" in records and "orch_question" in records:
        message = records["orch_message"]
        records["orch_message"] = message.model_copy(
            update={"question": records["orch_question"].id}
        )
    if "orch_note" in records and "orch_task" in records:
        note = records["orch_note"]
        records["orch_note"] = note.model_copy(
            update={"owner": records["orch_task"].id, "owner_kind": OwnerKind.TASK}
        )
    if "orch_chat_permission" in records and "orch_chat" in records:
        permission = records["orch_chat_permission"]
        records["orch_chat_permission"] = permission.model_copy(
            update={"chat": records["orch_chat"].id, "message": "iso-chatpermission-message"}
        )
    if "fetch_item" in records and "fetch_batch" in records:
        item = records["fetch_item"]
        records["fetch_item"] = item.model_copy(update={"batch_id": records["fetch_batch"].id})
    if "orch_review" in records and "orch_task" in records:
        review = records["orch_review"]
        task = records["orch_task"]
        if isinstance(task, Task):
            records["orch_review"] = review.model_copy(update={"task": task.key})
    if "orch_state_change" in records and "orch_task" in records:
        change = records["orch_state_change"]
        records["orch_state_change"] = change.model_copy(update={"task": records["orch_task"].id})
    if "orch_wait" in records and "orch_task" in records:
        wait = records["orch_wait"]
        records["orch_wait"] = wait.model_copy(update={"task": records["orch_task"].id})
    return list(records.values())


def _markers(record: Record) -> set[str]:
    """The unique strings that identify `record` (its id and every `iso-` value in it)."""
    dumped = record.model_dump_json()
    markers = set(re.findall(r"iso-[a-z0-9_.:-]+", dumped))
    markers.add(str(record.id))
    return markers


def _placeholder(name: str, annotation: object) -> object:
    """A minimal valid value for a required request field.

    The table below is the whole set of required request fields the proof knows how to fill; a
    new required field fails here (with its name and type) until its placeholder is added."""
    if annotation is uuid.UUID:
        return uuid.uuid4()
    if annotation is Host:
        return Host.example()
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
    if name == "key":
        return "26.2"
    if name == "task":
        return "26.2"
    if name in {"name", "account", "agent", "provider"}:
        return "isolated-placeholder"
    if name == "project":
        return "udl"
    if name == "kind":
        return "task"
    if annotation is date:
        return date(2026, 1, 2)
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


def _request(op: Operation, overrides: dict[str, object] | None = None) -> BaseModel:
    values: dict[str, object] = {}
    for field_name, info in op.request.model_fields.items():
        if info.is_required():
            values[field_name] = _placeholder(field_name, info.annotation)
    if op.name == "set_schedule":
        # (A schedule needs a cron expression, and the request leaves it optional.)
        values.setdefault("cron", "* * * * *")
    if overrides:
        for key, value in overrides.items():
            info = op.request.model_fields.get(key)
            if info is None or value is None:
                continue
            if info.annotation is Host and isinstance(value, str):
                values[key] = Host.example().model_copy(update={"name": value})
            else:
                values[key] = value
    return op.request.model_validate(values)


def _text(response: object) -> str:
    if isinstance(response, BaseModel):
        return response.model_dump_json()
    return str(response)


def _identifiers(record: Record | Site | Strategy | DownloadRecord) -> dict[str, object]:
    """The values a request can use to name this record, by request field name."""
    found: dict[str, object] = {}
    data = record.model_dump()
    if "id" in data:
        found["id"] = data["id"]
    if isinstance(data.get("name"), str):
        found["name"] = data["name"]
    for field_name in ("site", "host", "plugin", "key", "project"):
        value = data.get(field_name)
        if isinstance(value, str) and value:
            found[field_name] = value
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
    if kind == "AIProviderConnection" and isinstance(data.get("name"), str):
        found["provider"] = data["name"]
    if kind == "PluginSettings" and isinstance(data.get("plugin"), str):
        found["name"] = data["plugin"]
    if kind == "AgentSession":
        found["session"] = data["id"]
    if kind == "GateJob":
        found["job"] = data["id"]
    if kind == "Chat":
        found["chat"] = data["id"]
    if kind == "ChatPermission":
        found["chat"] = data["chat"]
    if kind in {"Strategy", "DownloadRecord"} and isinstance(data.get("site_key"), str):
        found["site"] = data["site_key"]
    return found


async def _store_in_a(
    a: UDLService, records: list[Record]
) -> tuple[Site, Strategy, DownloadRecord]:
    """Store every record and a site, strategy and download in workspace `a`."""
    for record in records:
        await a.db.upsert_record(record)
    site = Site(key="iso-site.example", name="iso-site-name")
    await a.db.upsert_site(site)
    strategy = Strategy(
        site_key=site.key,
        tool="http",
        options={"marker": "iso-strategy-options"},
        source=StrategySource.MANUAL,
    )
    await a.db.upsert_strategy(strategy)
    download = DownloadRecord(
        url="https://iso-download.example/file", site_key=site.key, tool="http"
    )
    await a.db.add_download(download)
    return site, strategy, download


async def _snapshot(
    a: UDLService,
    records: list[Record],
    site: Site,
    strategy: Strategy,
    download: DownloadRecord,
) -> dict[str, str]:
    """Every record `a` holds, as JSON, so a write in `b` that touched `a` shows."""
    found: dict[str, str] = {}
    for kind in _udl_record_kinds():
        if kind.scope is RecordScope.HUB or not hasattr(kind, "example"):
            continue
        if not kind.__module__.startswith(("udl.", "support.")):
            continue
        rows = await a.db.list_records(kind, RecordQuery())
        found[f"kind:{kind.kind}"] = "|".join(sorted(row.model_dump_json() for row in rows))
        assert found[f"kind:{kind.kind}"], f"workspace a's snapshot of {kind.kind} is empty"
    found["sites"] = "|".join(
        sorted(row.model_dump_json() for row in await a.db.list_sites(SiteQuery()))
    )
    found["strategies"] = "|".join(
        sorted(row.model_dump_json() for row in await a.db.strategies_for(site.key))
    )
    found["downloads"] = "|".join(
        sorted(row.model_dump_json() for row in await a.db.list_downloads(DownloadQuery()))
    )
    assert str(site.id) in found["sites"]
    assert str(strategy.id) in found["strategies"]
    assert str(download.id) in found["downloads"]
    return found


async def _prove(
    a: UDLService,
    b: UDLService,
    records: list[Record],
    site: Site,
    strategy: Strategy,
    download: DownloadRecord,
    *,
    check_database: bool = True,
) -> None:
    """Prove `b` sees, names and changes none of `a`'s records."""
    # 1. At the database: none of `a`'s records is in `b` (by id), and neither are its sites,
    # strategies or downloads. (b has a project of its own with the same name, hence ids.)
    if check_database:
        for kind in _udl_record_kinds():
            if kind.scope is RecordScope.HUB or not hasattr(kind, "example"):
                continue
            if not kind.__module__.startswith(("udl.", "support.")):
                continue
            a_ids = {row.id for row in await a.db.list_records(kind, RecordQuery())}
            b_ids = {row.id for row in await b.db.list_records(kind, RecordQuery())}
            assert not (a_ids & b_ids), (
                f"workspace b's database lists {kind.kind} records stored in workspace a"
            )
        for record in records:
            assert await b.db.get_record(type(record), record.id) is None, (
                f"workspace b's database has workspace a's {type(record).__name__} by id"
            )
        assert await b.db.get_site(site.key) is None
        assert await b.db.list_sites(SiteQuery()) == []
        assert await b.db.strategies_for(site.key) == []
        assert await b.db.get_download(download.id) is None
        assert await b.db.list_downloads(DownloadQuery()) == []

    markers_by_kind = {record.kind: _markers(record) for record in records}
    all_markers: set[str] = {marker for marks in markers_by_kind.values() for marker in marks}
    proven: set[str] = set()
    errors: dict[str, list[tuple[str, str, str]]] = {}

    read_only = sorted(
        (op for op in a.operations if op.hints.read_only), key=lambda item: item.name
    )
    for op in read_only:
        for record in records:
            identifiers = _identifiers(record)
            overrides = {
                key: value for key, value in identifiers.items() if key in op.request.model_fields
            }
            request = _request(op, overrides)
            request_text = _text(request)
            for label, service in (("a", a), ("b", b)):
                try:
                    response = await op.method(service, request)
                except UDLError as e:
                    errors.setdefault(op.name, []).append((label, type(e).__name__, str(e)))
                    if label == "b":
                        leaked = sorted(
                            marker
                            for marker in all_markers
                            if marker not in request_text and marker in str(e)
                        )
                        if leaked:
                            raise AssertionError(
                                f"workspace b's {op.name} error mentions workspace a's "
                                f"{leaked}: {e}"
                            ) from None
                    continue
                text = _text(response)
                if label == "a":
                    for kind, marks in markers_by_kind.items():
                        if any(mark not in request_text and mark in text for mark in marks):
                            proven.add(kind)
                else:
                    for kind, marks in markers_by_kind.items():
                        leaked = sorted(
                            mark for mark in marks if mark not in request_text and mark in text
                        )
                        assert not leaked, (
                            f"workspace b's {op.name} response mentions workspace a's "
                            f"{kind} {leaked}: {text}"
                        )

    # 2. Every refusal is an explicit, expected one.
    problems: list[str] = []
    for op_name, found in sorted(errors.items()):
        allowed = ALLOWED_REFUSALS.get(op_name)
        if allowed is None:
            problems.append(f"{op_name}: refused unexpectedly: {found[:4]}")
            continue
        allowed_names, _ = allowed
        bad = [item for item in found if item[1] not in allowed_names]
        if bad:
            problems.append(f"{op_name}: refused with an unexpected error: {bad[:4]}")
    if problems:
        raise AssertionError("\n".join(problems))

    # 3. Every kind is proven by a call in `a` or explicitly listed with its reason.
    missing = sorted(set(markers_by_kind) - proven)
    expected = sorted(UNPROVEN)
    assert missing == expected, (
        f"unproven record kinds are {missing}; expected the explicit list {expected}.\n"
        "A kind proven by no read-only operation must be listed in UNPROVEN with its reason."
    )
    for kind in missing:
        assert UNPROVEN[kind].strip(), f"unproven kind {kind} has no reason"

    # 4. Every set_* and delete_* naming a's records in `b` leaves `a` exactly as it was.
    before = await _snapshot(a, records, site, strategy, download)
    writes = sorted(
        (op for op in b.operations if op.name.startswith(("set_", "delete_"))),
        key=lambda item: item.name,
    )
    write_errors: dict[str, list[tuple[str, str, str]]] = {}
    wrong_deletions: set[str] = set()
    for record in [*records, site, strategy, download]:
        identifiers = _identifiers(record)
        for op in writes:
            overrides = {
                key: value for key, value in identifiers.items() if key in op.request.model_fields
            }
            if not overrides:
                continue
            request = _request(op, overrides)
            request_text = _text(request)
            try:
                response = await op.method(b, request)
            except UDLError as e:
                write_errors.setdefault(op.name, []).append(("b", type(e).__name__, str(e)))
                leaked = sorted(
                    marker
                    for marker in all_markers
                    if marker not in request_text and marker in str(e)
                )
                if leaked:
                    raise AssertionError(
                        f"workspace b's {op.name} error mentions workspace a's {leaked}: {e}"
                    ) from None
                continue
            if (
                isinstance(response, Deleted)
                and response.deleted
                and op.name not in ALLOWED_DELETIONS
            ):
                wrong_deletions.add(op.name)
            text = _text(response)
            for kind, marks in markers_by_kind.items():
                leaked = sorted(mark for mark in marks if mark not in request_text and mark in text)
                assert not leaked, (
                    f"workspace b's {op.name} response mentions workspace a's {kind} "
                    f"{leaked}: {text}"
                )
    write_problems: list[str] = []
    for op_name, found in sorted(write_errors.items()):
        allowed = ALLOWED_REFUSALS.get(op_name)
        if allowed is None:
            write_problems.append(f"{op_name}: refused unexpectedly: {found[:4]}")
            continue
        allowed_names, _ = allowed
        bad = [item for item in found if item[1] not in allowed_names]
        if bad:
            write_problems.append(f"{op_name}: refused with an unexpected error: {bad[:4]}")
    if write_problems:
        raise AssertionError("\n".join(write_problems))
    assert not wrong_deletions, (
        f"workspace b's delete_* reported deleting data: {sorted(wrong_deletions)}; "
        "if it deletes b's own record, list it in ALLOWED_DELETIONS with its reason"
    )
    after = await _snapshot(a, records, site, strategy, download)
    assert after == before, "a set_* or delete_* call in workspace b changed workspace a's data"


async def test_a_record_in_one_workspace_is_invisible_and_untouchable_in_another(
    workspace_db: tuple[str, str], tmp_path: Path
) -> None:
    plugin, template = workspace_db
    services = await IsolationHub(tmp_path, plugin, template).open()
    try:
        a = await services.get("a")
        b = await services.get("b")
        await ProjectRecords(AppRecords(b.db)).save_project(Project(name="udl", title="udl"))
        records = _record_examples()
        site, strategy, download = await _store_in_a(a, records)
        await _prove(a, b, records, site, strategy, download)
    finally:
        await services.close_all()
        await services.hub.close()


class _LeakyDB:
    """`b`'s database manager, except one record kind is answered from `a`'s database."""

    def __init__(
        self, own: DBManager, other: DBManager, kind: type[Record], *, include_get: bool = True
    ) -> None:
        self._own = own
        self._other = other
        self._kind = kind
        self._include_get = include_get

    async def list_records(self, kind: type[Record], query: RecordQuery) -> list[Record]:
        # (A lookup by key is a get, not a list: leak only the listing.)
        if kind is self._kind and "key" not in query.where:
            return await self._other.list_records(kind, query)
        return await self._own.list_records(kind, query)

    async def get_record(self, kind: type[Record], record_id: uuid.UUID) -> Record | None:
        if kind is self._kind and self._include_get:
            return await self._other.get_record(kind, record_id)
        return await self._own.get_record(kind, record_id)

    def __getattr__(self, name: str) -> object:
        return getattr(self._own, name)


async def test_the_isolation_proof_notices_a_leaked_orchestrator_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    template = f"sqlite:///{tmp_path}/workspaces/{{workspace}}.db"
    services = await IsolationHub(tmp_path, "sqlite", template).open()
    try:
        a = await services.get("a")
        b = await services.get("b")
        await ProjectRecords(AppRecords(b.db)).save_project(Project(name="udl", title="udl"))
        records = _record_examples()
        site, strategy, download = await _store_in_a(a, records)
        monkeypatch.setattr(b, "db", _LeakyDB(b.db, a.db, Task))
        with pytest.raises(AssertionError, match=r"Task|orch_task|workspace b"):
            await _prove(a, b, records, site, strategy, download)
    finally:
        await services.close_all()
        await services.hub.close()


async def test_the_operation_check_notices_a_leaked_orchestrator_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With step 1 (the database check) left out, the operations' own check catches the leak."""
    template = f"sqlite:///{tmp_path}/workspaces/{{workspace}}.db"
    services = await IsolationHub(tmp_path, "sqlite", template).open()
    try:
        a = await services.get("a")
        b = await services.get("b")
        await ProjectRecords(AppRecords(b.db)).save_project(Project(name="udl", title="udl"))
        records = _record_examples()
        site, strategy, download = await _store_in_a(a, records)
        monkeypatch.setattr(b, "db", _LeakyDB(b.db, a.db, Task, include_get=False))
        with pytest.raises(AssertionError, match="orch_list_tasks"):
            await _prove(a, b, records, site, strategy, download, check_database=False)
    finally:
        await services.close_all()
        await services.hub.close()


def test_a_record_class_made_in_another_test_changes_nothing() -> None:
    """(63.9: a record kind another test made, still referenced, is not udl's own and must not
    enter the isolation proof.)"""

    class TestMadeElsewhere(Record):
        kind = "test_made_elsewhere_iso"

        @classmethod
        def example(cls) -> TestMadeElsewhere:
            return cls()

    try:
        assert TestMadeElsewhere in record_kinds()
        assert TestMadeElsewhere not in _udl_record_kinds()
        assert all(type(one) is not TestMadeElsewhere for one in _record_examples())
    finally:
        RECORD_KINDS.pop("test_made_elsewhere_iso", None)


def test_a_new_kind_of_udls_own_without_a_proof_is_still_found() -> None:
    """(A new record kind in udl's own code, with no proof, is still part of the isolation
    proof's kinds.)"""

    class TestNewKind(Record):
        kind = "test_new_udl_kind_iso"

        @classmethod
        def example(cls) -> TestNewKind:
            return cls()

    try:
        TestNewKind.__module__ = "udl.plugins.apps.orch.records"
        assert TestNewKind in _udl_record_kinds()
    finally:
        RECORD_KINDS.pop("test_new_udl_kind_iso", None)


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
