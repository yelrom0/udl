"""Generated over the registry: every change is recorded, and reads only when asked."""

# System Imports
from collections.abc import Mapping
from pathlib import Path
from uuid import UUID

import pytest

# Package Imports
from pydantic import BaseModel

# Local Imports
from support.interfaces import Harness
from udl.audit.keys import AuditSigningKeys
from udl.audit.log import AuditLog
from udl.audit.models import AuditEntry, AuditOutcome, AuditSwitch
from udl.core.operations import Operation
from udl.core.service import UDLService
from udl.db.records import Record, RecordQuery
from udl.errors import DatabaseError, NotAllowed
from udl.hub.config import HubSettings
from udl.hub.operations import HubOperations, hub_operations
from udl.hub.services import WorkspaceServices
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.registry import APPS


class Dummy(BaseModel):
    """A response for the stubbed operation."""


async def _entries(service: UDLService) -> list[AuditEntry]:
    return list(await AuditLog(service.db, "hub").entries())


async def test_every_operation_that_changes_something_writes_one_audit_entry(
    tmp_path: Path,
) -> None:
    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:
        audited = [op for op in service.operations if not op.hints.read_only or op.hints.sensitive]
        for op in audited:
            original = op.method
            called = False

            async def stub(_service: UDLService, request: BaseModel) -> BaseModel:
                nonlocal called
                called = True
                return Dummy()

            async def refuse(_service: UDLService, request: BaseModel) -> BaseModel:
                raise NotAllowed("refused for the test")

            object.__setattr__(op, "method", stub)
            try:
                before = len(await _entries(service))
                await service.call(op.name, op.request.model_construct())
                after = await _entries(service)
                assert called, f"{op.name} did not reach its method"
                assert len(after) == before + 1, f"{op.name} wrote {len(after) - before} entries"
                assert after[-1].action == (
                    "audit.choices_changed" if op.name == "set_audit_choices" else op.name
                )
                assert after[-1].outcome is AuditOutcome.OK
                object.__setattr__(op, "method", refuse)
                before = len(after)
                with pytest.raises(NotAllowed):
                    await service.call(op.name, op.request.model_construct())
                after = await _entries(service)
                assert len(after) == before + 1
                assert after[-1].action == (
                    "audit.choices_changed" if op.name == "set_audit_choices" else op.name
                )
                assert after[-1].outcome is AuditOutcome.REFUSED
            finally:
                object.__setattr__(op, "method", original)
    finally:
        await service.close()


async def test_a_browser_only_operation_called_with_a_token_leaves_a_refused_entry(
    tmp_path: Path,
) -> None:
    from udl.people.principals import Principal, PrincipalKind, current_principal
    from udl.plugins.integrations.github.plugin import GitHubIntegration
    from udl.plugins.registry import INTEGRATIONS

    harness = Harness(tmp_path, audit={"enabled": True})
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    service = harness.service()
    await service.start()
    try:
        who = Principal(
            kind=PrincipalKind.USER,
            name="alice",
            scopes=frozenset({"read", "write", "admin"}),
        )
        token = current_principal.set(who)
        try:
            with pytest.raises(NotAllowed, match="is done in a browser"):
                await service.call("github_make_signing_key", {})
        finally:
            current_principal.reset(token)
        entries = [
            entry for entry in await _entries(service) if entry.action == "github_make_signing_key"
        ]
        assert len(entries) == 1
        assert entries[0].outcome is AuditOutcome.REFUSED
    finally:
        await service.close()


async def test_reads_are_recorded_only_when_the_setting_says_so(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:
        op: Operation = service.operations.get("get_config")
        await service.call(op.name, {})
        assert await _entries(service) == []
    finally:
        await service.close()


async def test_reads_setting_records_ordinary_reads(tmp_path: Path) -> None:
    harness = Harness(tmp_path, audit={"enabled": True, "reads": True})
    service = harness.service()
    await service.start()
    try:
        op = service.operations.get("get_config")
        await service.call(op.name, {})
        entries = await _entries(service)
        assert [entry.action for entry in entries] == ["audit.turned_on", op.name]
    finally:
        await service.close()


def test_the_reads_that_must_be_recorded_are_sensitive(tmp_path: Path) -> None:
    service = Harness(tmp_path).service()
    every: list[Operation] = [
        *service.operations,
        *hub_operations().values(),
        *Orch.operations(),
    ]
    sensitive = {op.name for op in every if op.hints.sensitive}
    assert sensitive >= {"export_chain", "get_session", "export_workspace", "list_tokens"}
    assert "get_config" not in sensitive
    assert "get_workspace" not in sensitive


async def test_every_hub_operation_that_changes_something_writes_one_audit_entry(
    tmp_path: Path,
) -> None:
    hub = HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
        }
    )
    harness = Harness(tmp_path, hub=hub)
    services = WorkspaceServices(
        harness.settings,
        registry=harness.registry,
        clock=harness.clock,
        make_service=harness.service,
    )
    async with services:
        await services.hub.upsert_record(AuditSwitch(id=UUID(int=0), key="global", enabled=True))
        ops = HubOperations(services)
        audited = [
            op for op in hub_operations().values() if not op.hints.read_only or op.hints.sensitive
        ]
        for op in audited:
            original = op.method
            called = False

            async def stub(_ops: HubOperations, request: BaseModel) -> BaseModel:
                nonlocal called
                called = True
                return Dummy()

            async def refuse(_ops: HubOperations, request: BaseModel) -> BaseModel:
                raise NotAllowed("refused for the test")

            object.__setattr__(op, "method", stub)
            try:
                before = len(await AuditLog(services.hub, "hub").entries())
                await ops.call(op.name, op.request.model_construct())
                after = await AuditLog(services.hub, "hub").entries()
                assert called, f"{op.name} did not reach its method"
                assert len(after) == before + 1, f"{op.name} wrote {len(after) - before} entries"
                assert after[-1].action == (
                    "audit.choices_changed" if op.name == "set_audit_choices" else op.name
                )
                assert after[-1].outcome is AuditOutcome.OK
                object.__setattr__(op, "method", refuse)
                before = len(after)
                with pytest.raises(NotAllowed):
                    await ops.call(op.name, op.request.model_construct())
                after = await AuditLog(services.hub, "hub").entries()
                assert len(after) == before + 1
                assert after[-1].action == (
                    "audit.choices_changed" if op.name == "set_audit_choices" else op.name
                )
                assert after[-1].outcome is AuditOutcome.REFUSED
            finally:
                object.__setattr__(op, "method", original)


async def test_audit_target_is_the_operations_own_key(tmp_path: Path) -> None:
    from udl.audit.writer import audit_target

    harness = Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:
        from udl.plugins.apps.orch.plugin import Orch

        op = next(one for one in Orch.operations() if one.name.endswith("set_task"))
        task = await audit_target(
            op,
            op.request.model_construct(project="udl", key="22.4"),
            service=service,
            workspace="default",
        )
        assert (task.kind, task.key) == ("task", "udl/22.4")
        assert task.url == "udl:task/udl/22.4"
    finally:
        await service.close()

    hub = HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
        }
    )
    harness = Harness(tmp_path, hub=hub)
    services = WorkspaceServices(
        harness.settings,
        registry=harness.registry,
        clock=harness.clock,
        make_service=harness.service,
    )
    async with services:
        ops = hub_operations()
        reset = await audit_target(
            ops["reset_sign_in"],
            ops["reset_sign_in"].request.model_construct(user="alice"),
            workspace=None,
        )
        assert (reset.kind, reset.key) == ("user", "alice")
        invited = await audit_target(
            ops["invite_user"],
            ops["invite_user"].request.model_construct(workspace="beta"),
            workspace=None,
        )
        assert (invited.kind, invited.key) == ("workspace", "beta")


async def test_every_orch_operation_with_a_key_or_task_names_the_project_in_its_target(
    tmp_path: Path,
) -> None:
    from udl.audit.writer import audit_target
    from udl.plugins.apps.base import AppRecords
    from udl.plugins.apps.orch.records import (
        Feature,
        FeatureRecords,
        Project,
        ProjectRecords,
        Task,
        TaskRecords,
    )

    harness = Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:
        records = AppRecords(service.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await FeatureRecords(records).save_feature(
            Feature(project="udl", key="26", title="Work tracking", order=26)
        )
        await TaskRecords(records).save_task(
            Task(project="udl", feature="26", key="26.1", title="A task")
        )
        checked: list[str] = []
        for op in Orch.operations():
            fields = set(op.request.model_fields)
            if "key" in fields:
                kwargs: dict[str, object] = {"key": "26.1"}
            elif "task" in fields:
                kwargs = {"task": "26.1"}
            else:
                continue
            if op.name == "list_tests":
                kwargs["project"] = "udl"
            if op.name == "locate":
                continue  # (it looks across projects, so it has no project to name)
            request = op.request.model_construct(None, **kwargs)
            target = await audit_target(op, request, service=service, workspace="default")
            assert "udl" in target.key, (op.name, target)
            checked.append(op.name)
        assert "get_task" in checked
        assert "get_feature" in checked
    finally:
        await service.close()


_KEY_FIELDS: tuple[str, ...] = (
    "key",
    "task",
    "user",
    "workspace",
    "name",
    "host",
    "site",
    "account",
    "provider",
    "agent",
    "chat",
    "session_id",
    "token_id",
    "grant_id",
    "client_id",
    "invite_id",
    "id",
)


@pytest.mark.parametrize("where", ["service", "hub"])
async def test_every_changing_operation_that_takes_a_key_names_it(
    tmp_path: Path, where: str
) -> None:
    from udl.audit.writer import audit_target

    harness = Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:
        if where == "service":
            ops = [op for op in service.operations if not op.hints.read_only or op.hints.sensitive]
            for op in ops:
                fields = set(op.request.model_fields)
                field_name = next((one for one in _KEY_FIELDS if one in fields), None)
                if field_name is None:
                    continue
                kwargs: dict[str, object] = {field_name: "MARKER"}
                if "project" in fields:
                    kwargs["project"] = "udl"
                request = op.request.model_construct(None, **kwargs)
                target = await audit_target(op, request, service=service, workspace="default")
                assert target.kind != "operation", (op.name, target)
                assert "MARKER" in target.key, (op.name, target)
        else:
            hub = HubSettings.model_validate(
                {
                    "enabled": True,
                    "db": [
                        {"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}
                    ],
                    "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
                }
            )
            hub_harness = Harness(tmp_path, hub=hub)
            services = WorkspaceServices(
                hub_harness.settings,
                registry=hub_harness.registry,
                clock=hub_harness.clock,
                make_service=hub_harness.service,
            )
            async with services:
                for op in hub_operations().values():
                    if op.hints.read_only and not op.hints.sensitive:
                        continue
                    fields = set(op.request.model_fields)
                    field_name = next((one for one in _KEY_FIELDS if one in fields), None)
                    if field_name is None:
                        continue
                    kwargs = {field_name: "MARKER"}
                    if "project" in fields:
                        kwargs["project"] = "udl"
                    request = op.request.model_construct(None, **kwargs)
                    target = await audit_target(op, request, workspace=None)
                    assert target.kind != "operation", (op.name, target)
                    assert "MARKER" in target.key, (op.name, target)
    finally:
        await service.close()


async def test_switched_off_no_operation_writes_an_entry(tmp_path: Path) -> None:
    harness = Harness(tmp_path, audit={"enabled": False})
    service = harness.service()
    await service.start()
    try:
        for op in service.operations:
            original = op.method

            async def stub(_service: UDLService, request: BaseModel) -> BaseModel:
                return Dummy()

            object.__setattr__(op, "method", stub)
            try:
                await service.call(op.name, op.request.model_construct())
            finally:
                object.__setattr__(op, "method", original)
        assert await _entries(service) == []
    finally:
        await service.close()


async def test_switched_off_a_broken_log_does_not_stop_operations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path, audit={"enabled": False})
    service = harness.service()
    await service.start()
    try:

        async def broken(*args: object, **kwargs: object) -> None:
            raise RuntimeError("log is down")

        monkeypatch.setattr(AuditLog, "append", broken)
        await service.call("get_config", {})
    finally:
        await service.close()


async def test_a_failing_hub_key_read_keeps_the_result_and_blocks_the_next_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:
        service.hub_db = service.db
        service.audit_keys_db = service.db
        op = service.operations.get("emit_event")
        original_method = op.method
        original_list = service.db.list_records
        fail = True

        async def stub(_service: UDLService, request: BaseModel) -> BaseModel:
            return Dummy()

        async def flaky(kind: type[Record], query: RecordQuery) -> list[Record]:
            if fail and kind is AuditSigningKeys:
                raise DatabaseError("hub database is down")
            return await original_list(kind, query)

        object.__setattr__(op, "method", stub)
        monkeypatch.setattr(service.db, "list_records", flaky)
        try:
            before = [entry.action for entry in await _entries(service)]
            result = await service.call(op.name, op.request.model_construct())
            assert isinstance(result, Dummy)
            with pytest.raises(DatabaseError, match="changes are refused"):
                await service.call(op.name, op.request.model_construct())
            assert [entry.action for entry in await _entries(service)] == before

            fail = False
            await service.call(op.name, op.request.model_construct())
            actions = [entry.action for entry in await _entries(service)]
            assert actions == [*before, op.name, op.name]
        finally:
            object.__setattr__(op, "method", original_method)
    finally:
        await service.close()


async def test_a_failing_hub_key_in_audit_stream_keeps_the_stream_and_writes_it_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.audit.operations import StreamAuditRequest

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:
        service.hub_db = service.db
        service.audit_keys_db = service.db
        op = service.operations.get("emit_event")
        original_method = op.method
        original_list = service.db.list_records
        fail = True

        async def stub(_service: UDLService, request: BaseModel) -> BaseModel:
            return Dummy()

        async def flaky(kind: type[Record], query: RecordQuery) -> list[Record]:
            if fail and kind is AuditSigningKeys:
                raise DatabaseError("hub database is down")
            return await original_list(kind, query)

        object.__setattr__(op, "method", stub)
        monkeypatch.setattr(service.db, "list_records", flaky)
        try:
            assert await service.audit_stream(
                True, StreamAuditRequest(stream="/x", permission="events.read")
            )
            fail = False
            await service.call(op.name, op.request.model_construct())
            actions = [entry.action for entry in await _entries(service)]
            assert actions[-2:] == ["stream.opened", op.name]
        finally:
            object.__setattr__(op, "method", original_method)
    finally:
        await service.close()


async def test_a_target_or_correlation_that_cannot_be_read_is_left_out_of_the_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.audit import writer

    harness = Harness(tmp_path, audit={"enabled": True, "reads": True})
    service = harness.service()
    await service.start()
    try:

        async def broken(*args: object, **kwargs: object) -> None:
            raise DatabaseError("cannot read it")

        monkeypatch.setattr(writer, "audit_target", broken)
        monkeypatch.setattr(writer, "_correlation", broken)
        await service.call("get_config", {})
        entries = await _entries(service)
        assert entries[-1].action == "get_config"
        assert entries[-1].target is None
        assert entries[-1].correlation is None
    finally:
        await service.close()


def test_an_old_config_without_audit_defaults_to_off(tmp_path: Path) -> None:
    from udl.config import Settings

    settings = Settings.model_validate({})
    assert settings.audit.enabled is None


async def test_a_second_service_follows_the_switch(tmp_path: Path) -> None:
    from udl.people.operations import SetAuditEnabledRequest
    from udl.people.principals import OWNER, Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path)
    first = harness.service()
    await first.start()
    second = harness.service()
    await second.start()
    try:
        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name=OWNER.name))
        try:
            await first.set_audit_enabled(SetAuditEnabledRequest(enabled=True))
        finally:
            current_principal.reset(token)
        from udl.people.operations import GetAuditStatusRequest

        status = await second.audit_status(GetAuditStatusRequest())
        assert getattr(status, "enabled", None) is True
    finally:
        await second.close()
        await first.close()


async def test_a_single_udl_switches_the_audit_log_as_its_owner(tmp_path: Path) -> None:
    import httpx

    from udl.interfaces.api.app import create_app
    from udl.plugins.databases.sqlite import SQLitePlugin
    from udl.plugins.registry import DATABASES

    harness = Harness(tmp_path, api={"api_key": "s3cret"})
    harness.registry.register(DATABASES, SQLitePlugin)
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost:8765") as client,
    ):
        owner = {"X-API-Key": "s3cret"}
        off = await client.get("/hub/audit", headers=owner)
        assert off.status_code == 200, off.text
        assert off.json()["enabled"] is False
        turned_on = await client.post("/hub/audit", json={"enabled": True}, headers=owner)
        assert turned_on.status_code == 200, turned_on.text
        assert turned_on.json()["enabled"] is True
        turned_off = await client.post("/hub/audit", json={"enabled": False}, headers=owner)
        assert turned_off.status_code == 200, turned_off.text
        assert (await client.post("/hub/audit", json={"enabled": True})).status_code == 401
        listed = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={
                **owner,
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
        )
        if listed.status_code == 200 and listed.text.startswith("{"):
            names = [tool["name"] for tool in listed.json()["result"]["tools"]]
            assert "set_audit_enabled" not in names


async def test_a_hub_publishes_its_audit_keys_at_well_known(tmp_path: Path) -> None:
    import httpx

    from udl.interfaces.api.app import create_app
    from udl.plugins.databases.sqlite import SQLitePlugin
    from udl.plugins.registry import DATABASES

    harness = Harness(tmp_path, api={"api_key": "s3cret"}, audit={"enabled": True})
    harness.registry.register(DATABASES, SQLitePlugin)
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost:8765") as client,
    ):
        published = await client.get("/.well-known/udl-audit-keys.json")
        assert published.status_code == 200, published.text
        body = published.json()
        assert body["current"]
        assert [key["key"] for key in body["keys"]] == [body["current"]]
        again = await client.get("/.well-known/udl-audit-keys.json")
        assert again.json()["current"] == body["current"]


async def test_a_checkpoint_is_signed_when_the_log_reaches_its_interval(tmp_path: Path) -> None:
    from udl.audit.chain import AuditCheckpoint, verify_checkpoint
    from udl.audit.keys import load_signing_key

    harness = Harness(tmp_path, audit={"enabled": True, "reads": True})
    service = harness.service()
    await service.start()
    try:
        for _ in range(2):
            await service.call("get_config", {})
        checkpoints = await service.db.list_records(AuditCheckpoint, RecordQuery())
        assert checkpoints
        key = await load_signing_key(service.secrets)
        assert all(verify_checkpoint(key.public_key(), one) for one in checkpoints)
    finally:
        await service.close()


async def test_a_stream_writes_one_entry_when_it_opens_and_one_when_it_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections.abc import AsyncGenerator
    from types import SimpleNamespace
    from typing import Any

    from fastapi.sse import ServerSentEvent

    from udl.interfaces import streams
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()

    async def authenticate(_request: object) -> None:
        current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))

    async def require(_service: object, _permission: str, _resource: str) -> None:
        return None

    monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
    monkeypatch.setattr(streams, "require_permission", require)
    request: Any = SimpleNamespace(url=SimpleNamespace(path="/events/stream"))

    async def source() -> AsyncGenerator[ServerSentEvent]:
        yield ServerSentEvent(event="event", data="one")
        yield ServerSentEvent(event="event", data="two")

    try:
        items: list[ServerSentEvent] = [
            one async for one in streams.guarded_stream(request, service, "events.read", source())
        ]
        entries = await AuditLog(service.db, "hub").entries()
        stream_entries = [one for one in entries if one.action.startswith("stream.")]
        assert [one.action for one in stream_entries] == ["stream.opened", "stream.closed"]
        opened, closed = stream_entries
        assert opened.request["stream"] == "/events/stream"
        assert closed.request["items"] == 2
        assert closed.request["digest"] == streams.stream_digest(items)
    finally:
        await service.close()


async def test_a_stream_closing_after_its_service_closed_still_writes_its_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging
    from collections.abc import AsyncGenerator
    from types import SimpleNamespace
    from typing import Any

    from fastapi.sse import ServerSentEvent

    from udl.interfaces import streams
    from udl.people.principals import Principal, PrincipalKind, current_principal

    caplog.set_level(logging.WARNING, logger="udl.audit.writer")
    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()

    async def authenticate(_request: object) -> None:
        current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))

    async def require(_service: object, _permission: str, _resource: str) -> None:
        return None

    monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
    monkeypatch.setattr(streams, "require_permission", require)
    request: Any = SimpleNamespace(url=SimpleNamespace(path="/events/stream"))

    async def source() -> AsyncGenerator[ServerSentEvent]:
        yield ServerSentEvent(event="event", data="one")

    stream = streams.guarded_stream(request, service, "events.read", source())
    closed = False
    try:
        first = await anext(stream)
        assert first.data == "one"
        await service.close()
        closed = True
        with pytest.raises(StopAsyncIteration):
            await anext(stream)
        assert "Could not write the audit entry for stream.closed" not in caplog.text
        await service.db.connect()
        try:
            entries = await AuditLog(service.db, "hub").entries()
        finally:
            await service.db.close()
        stream_entries = [one for one in entries if one.action.startswith("stream.")]
        assert [one.action for one in stream_entries] == ["stream.opened", "stream.closed"]
        assert stream_entries[-1].request["items"] == 1
    finally:
        await stream.aclose()
        if not closed:
            await service.close()


async def test_ten_streams_closing_at_once_on_a_closed_service_all_write_and_close_after(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import asyncio
    import logging
    from collections.abc import AsyncGenerator
    from types import SimpleNamespace
    from typing import Any

    from fastapi.sse import ServerSentEvent

    from udl.audit.chain import verify_database
    from udl.interfaces import streams
    from udl.people.principals import Principal, PrincipalKind, current_principal

    caplog.set_level(logging.WARNING, logger="udl.audit.writer")
    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()

    async def authenticate(_request: object) -> None:
        current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))

    async def require(_service: object, _permission: str, _resource: str) -> None:
        return None

    monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
    monkeypatch.setattr(streams, "require_permission", require)
    request: Any = SimpleNamespace(url=SimpleNamespace(path="/events/stream"))

    def make_stream() -> AsyncGenerator[ServerSentEvent]:
        async def source() -> AsyncGenerator[ServerSentEvent]:
            yield ServerSentEvent(event="event", data="one")

        return streams.guarded_stream(request, service, "events.read", source())

    arrived = 0
    all_here = asyncio.Event()
    real_append = AuditLog.append

    async def gated_append(self: AuditLog, entry: AuditEntry) -> AuditEntry:
        nonlocal arrived
        mine = arrived
        arrived += 1
        if arrived == 10:
            all_here.set()
        await asyncio.wait_for(all_here.wait(), timeout=2)
        if mine != 0:
            await asyncio.sleep(0.05)
        return await real_append(self, entry)

    opened = [make_stream() for _ in range(10)]
    closed = False
    try:
        await asyncio.gather(*(anext(stream) for stream in opened))
        await service.close()
        closed = True
        monkeypatch.setattr(AuditLog, "append", gated_append)

        async def finish(stream: AsyncGenerator[ServerSentEvent]) -> None:
            with pytest.raises(StopAsyncIteration):
                await anext(stream)

        await asyncio.gather(*(finish(stream) for stream in opened))
        assert "Could not write the audit entry for stream.closed" not in caplog.text
        assert not service.db.is_connected(service.db.primary)
        await service.db.connect()
        try:
            entries = await AuditLog(service.db, "hub").entries()
            report = await verify_database(service.db, "hub")
        finally:
            await service.db.close()
        stream_entries = [one for one in entries if one.action.startswith("stream.")]
        assert [one.action for one in stream_entries].count("stream.opened") == 10
        assert [one.action for one in stream_entries].count("stream.closed") == 10
        assert report.ok
    finally:
        for stream in opened:
            await stream.aclose()
        if not closed:
            await service.close()


async def test_a_closing_stream_leaves_the_database_open_when_the_service_reconnected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from collections.abc import AsyncGenerator
    from types import SimpleNamespace
    from typing import Any

    from fastapi.sse import ServerSentEvent

    from udl.interfaces import streams
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()

    async def authenticate(_request: object) -> None:
        current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))

    async def require(_service: object, _permission: str, _resource: str) -> None:
        return None

    monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
    monkeypatch.setattr(streams, "require_permission", require)
    request: Any = SimpleNamespace(url=SimpleNamespace(path="/events/stream"))

    async def source() -> AsyncGenerator[ServerSentEvent]:
        yield ServerSentEvent(event="event", data="one")

    stream = streams.guarded_stream(request, service, "events.read", source())
    await anext(stream)
    await service.close()

    entered = asyncio.Event()
    release = asyncio.Event()
    real_append = AuditLog.append

    async def gated_append(self: AuditLog, entry: AuditEntry) -> AuditEntry:
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=2)
        return await real_append(self, entry)

    monkeypatch.setattr(AuditLog, "append", gated_append)
    closing = asyncio.create_task(anext(stream))
    reconnected = False
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        await service.start()
        reconnected = True
        release.set()
        with pytest.raises(StopAsyncIteration):
            await closing
        assert service.db.is_connected(service.db.primary)
    finally:
        release.set()
        if not closing.done():
            closing.cancel()
            with pytest.raises((StopAsyncIteration, asyncio.CancelledError)):
                await closing
        await stream.aclose()
        if reconnected:
            await service.close()


async def test_a_real_stream_with_ai_contents_off_writes_no_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections.abc import AsyncGenerator
    from types import SimpleNamespace
    from typing import Any

    from fastapi.sse import ServerSentEvent

    from udl.interfaces import streams
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True, "details": {"ai_contents": False}})
    service = harness.service()
    await service.start()

    async def authenticate(_request: object) -> None:
        current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))

    async def require(_service: object, _permission: str, _resource: str) -> None:
        return None

    monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
    monkeypatch.setattr(streams, "require_permission", require)
    request: Any = SimpleNamespace(url=SimpleNamespace(path="/events/stream"))

    async def source() -> AsyncGenerator[ServerSentEvent]:
        yield ServerSentEvent(event="event", data="MARKER-STREAM-DIGEST-OFF")

    try:
        items: list[ServerSentEvent] = [
            one async for one in streams.guarded_stream(request, service, "events.read", source())
        ]
        assert len(items) == 1
        entries = await AuditLog(service.db, "hub").entries()
        stream_entries = [one for one in entries if one.action.startswith("stream.")]
        assert [one.action for one in stream_entries] == ["stream.opened", "stream.closed"]
        assert stream_entries[1].request["digest"] == ""
    finally:
        await service.close()


@pytest.mark.parametrize("caller", ["agent", "oauth"])
async def test_every_operation_an_ai_calls_records_what_was_asked_and_answered(
    tmp_path: Path, caller: str
) -> None:
    from udl.audit.contents import content_digest, load_content
    from udl.audit.models import DecidedBy
    from udl.audit.redact import redact
    from udl.core.operations import Caller
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    if caller == "agent":
        who = Principal(kind=PrincipalKind.AGENT, name="bot")
    else:
        who = Principal(kind=PrincipalKind.USER, name="alice", via=Caller.MCP)
    token = current_principal.set(who)
    try:
        for op in list(service.operations):
            original = op.method

            async def stub(_service: UDLService, request: BaseModel) -> BaseModel:
                return Dummy()

            object.__setattr__(op, "method", stub)
            try:
                before = len(await _entries(service))
                request = op.request.model_construct()
                try:
                    result: BaseModel | None = await service.call(op.name, request)
                    error: BaseException | None = None
                except BaseException as caught:  # noqa: BLE001
                    result = None
                    error = caught
                after = await _entries(service)
                assert len(after) == before + 1, f"{op.name} wrote {len(after) - before} entries"
                entry = after[-1]
                assert entry.action == (
                    "audit.choices_changed" if op.name == "set_audit_choices" else op.name
                )
                if error is None:
                    assert entry.outcome is AuditOutcome.OK
                    assert result is not None
                    answered = await load_content(service.db, "hub", entry.answered)
                    assert answered == redact(result)
                else:
                    assert entry.outcome in (AuditOutcome.REFUSED, AuditOutcome.FAILED)
                    answered = await load_content(service.db, "hub", entry.answered)
                    assert answered is not None
                asked = await load_content(service.db, "hub", entry.asked)
                assert content_digest(asked) == entry.asked
                assert asked == redact(request)
                assert entry.by is DecidedBy.AI
            finally:
                object.__setattr__(op, "method", original)
    finally:
        current_principal.reset(token)
        await service.close()


async def test_a_stream_does_not_digest_its_items_while_the_log_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections.abc import AsyncGenerator
    from types import SimpleNamespace
    from typing import Any

    from udl.interfaces import streams
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path)
    service = harness.service()
    await service.start()

    async def authenticate(_request: object) -> None:
        current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))

    async def require(_service: object, _permission: str, _resource: str) -> None:
        return None

    monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
    monkeypatch.setattr(streams, "require_permission", require)

    def refuse_jcs(_value: object) -> bytes:
        raise AssertionError("a stream item was digested while the log is off")

    monkeypatch.setattr(streams, "jcs", refuse_jcs)
    request: Any = SimpleNamespace(url=SimpleNamespace(path="/events/stream"))

    async def source() -> AsyncGenerator[dict[str, str]]:
        yield {"note": "one"}
        yield {"note": "two"}

    try:
        items = [
            one async for one in streams.guarded_stream(request, service, "events.read", source())
        ]
        assert items == [{"note": "one"}, {"note": "two"}]
        assert await AuditLog(service.db, "hub").entries() == []
    finally:
        await service.close()


async def test_a_stream_item_jcs_cannot_encode_never_ends_the_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections.abc import AsyncGenerator
    from types import SimpleNamespace
    from typing import Any

    from udl.interfaces import streams
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()

    async def authenticate(_request: object) -> None:
        current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))

    async def require(_service: object, _permission: str, _resource: str) -> None:
        return None

    monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
    monkeypatch.setattr(streams, "require_permission", require)
    request: Any = SimpleNamespace(url=SimpleNamespace(path="/events/stream"))

    async def source() -> AsyncGenerator[dict[str, str]]:
        yield {"note": "\ud800"}
        yield {"note": "ok"}

    try:
        items = [
            one async for one in streams.guarded_stream(request, service, "events.read", source())
        ]
        assert items == [{"note": "\ud800"}, {"note": "ok"}]
        entries = await AuditLog(service.db, "hub").entries()
        assert [one.action for one in entries if one.action.startswith("stream.")] == [
            "stream.opened",
            "stream.closed",
        ]
    finally:
        await service.close()


async def test_an_mcp_stream_whose_access_ends_writes_what_was_sent_until_then(
    tmp_path: Path,
) -> None:
    import asyncio
    from typing import Any

    from starlette.types import Message, Receive, Scope, Send

    from udl.errors import Unauthorized
    from udl.interfaces import streams
    from udl.interfaces.streams import McpAccessStream
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    started = asyncio.Event()
    trigger = asyncio.Event()
    finished = asyncio.Event()

    async def inner(_scope: Scope, _receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"one", "more_body": True})
        started.set()
        await trigger.wait()
        await send({"type": "http.response.body", "body": b"two", "more_body": True})

    calls = 0

    async def recheck(_watcher: Any) -> Principal | Unauthorized:
        nonlocal calls
        calls += 1
        if calls == 1:
            return Principal(kind=PrincipalKind.USER, name="alice", credential="tok")
        return Unauthorized("This credential is no longer valid")

    async def refuse(_error: Unauthorized | NotAllowed) -> None:
        return None

    async def receive() -> Message:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body" and not message.get("more_body", False):
            finished.set()

    async def service_for() -> UDLService:
        return service

    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8765),
    }
    who = Principal(kind=PrincipalKind.USER, name="alice", credential="tok")
    token = current_principal.set(who)
    try:
        stream = McpAccessStream(
            inner,
            scope,
            receive,
            "GET",
            send,
            recheck,
            refuse,
            lambda: None,
            service_for=service_for,
        )
        serving = asyncio.create_task(stream.run())
        await asyncio.wait_for(started.wait(), 2)
        stream.watcher.changed = True
        trigger.set()
        await asyncio.wait_for(serving, 2)
    finally:
        current_principal.reset(token)
    assert finished.is_set()
    entries = await AuditLog(service.db, service.audit_log).entries()
    stream_entries = [one for one in entries if one.action.startswith("stream.")]
    assert [one.action for one in stream_entries] == ["stream.opened", "stream.closed"]
    _opened, closed = stream_entries
    assert closed.request["stream"] == "/mcp"
    assert closed.request["items"] == 1
    assert closed.request["digest"] == streams.stream_digest(["one"])
    await service.close()


async def _turn_audit_on(service: UDLService) -> None:
    from udl.people.operations import SetAuditEnabledRequest
    from udl.people.principals import OWNER, Principal, PrincipalKind, current_principal

    token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name=OWNER.name))
    try:
        await service.set_audit_enabled(SetAuditEnabledRequest(enabled=True))
    finally:
        current_principal.reset(token)


@pytest.mark.parametrize("how", ["config", "switch"])
@pytest.mark.parametrize("who_kind", ["person", "agent"])
@pytest.mark.parametrize("cancel", ["scope", "task"])
async def test_a_cancelled_call_that_changed_something_still_writes_its_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    who_kind: str,
    cancel: str,
) -> None:
    import asyncio

    import anyio

    from udl.audit import writer
    from udl.audit.models import AuditTarget
    from udl.core.contracts import PermissionService
    from udl.people.principals import OWNER, Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True}) if how == "config" else Harness(tmp_path)
    harness.registry.register(APPS, Orch)
    service = harness.service()
    await service.start()
    try:
        if how == "switch":
            await _turn_audit_on(service)
        if who_kind == "person":
            who = Principal(kind=PrincipalKind.OWNER, name=OWNER.name)
        else:
            who = Principal(
                kind=PrincipalKind.AGENT, name="bot", role="implementer", credential="tok"
            )
            await service.call("orch_set_project", {"name": "demo", "title": "Demo"})
            await service.call(
                "orch_set_feature", {"project": "demo", "key": "F-1", "title": "Feature"}
            )
            await service.call(
                "orch_set_task",
                {"project": "demo", "key": "F-1.1", "feature": "F-1", "title": "Task"},
            )
        started = anyio.Event()
        release = anyio.Event()
        original = writer.audit_target

        async def hold(
            op: Operation,
            request: BaseModel | Mapping[str, object] | None,
            *,
            service: PermissionService | None = None,
            workspace: str | None = None,
        ) -> AuditTarget:
            started.set()
            await release.wait()
            return await original(op, request, service=service, workspace=workspace)

        monkeypatch.setattr(writer, "audit_target", hold)
        token = current_principal.set(who)
        try:

            async def run_call() -> None:
                if who_kind == "agent":
                    await service.call(
                        "orch_add_note",
                        {
                            "project": "demo",
                            "owner_kind": "task",
                            "owner": "F-1.1",
                            "text": "cancelled note",
                        },
                    )
                else:
                    await service.call("emit_event", {"type": "custom.cancelled", "data": {}})

            if cancel == "task":
                task = asyncio.create_task(run_call())
                await started.wait()
                task.cancel()
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                with anyio.fail_after(10):
                    async with anyio.create_task_group() as tg:

                        async def call() -> None:
                            try:
                                await run_call()
                            except BaseException:
                                raise

                        tg.start_soon(call)
                        await started.wait()
                        tg.cancel_scope.cancel()
                        release.set()
        finally:
            current_principal.reset(token)
        entries = await _entries(service)
        if who_kind == "agent":
            note_entries = [one for one in entries if one.action == "orch_add_note"]
            assert [one.outcome for one in note_entries] == [AuditOutcome.OK]
            from udl.plugins.apps.orch.models import TaskInfo

            found = await service.call("orch_get_task", {"project": "demo", "key": "F-1.1"})
            assert isinstance(found, TaskInfo)
            assert [note.text for note in found.notes] == ["cancelled note"]
        else:
            assert [one.action for one in entries if one.action == "emit_event"] == ["emit_event"]
    finally:
        await service.close()


async def test_a_refused_call_cancelled_in_a_scope_still_raises_and_records_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import anyio

    from udl.audit import writer
    from udl.audit.models import AuditTarget
    from udl.core.contracts import PermissionService
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:
        who = Principal(kind=PrincipalKind.AGENT, name="bot", credential="tok")
        started = anyio.Event()
        release = anyio.Event()
        original = writer.audit_target

        async def hold(
            op: Operation,
            request: BaseModel | Mapping[str, object] | None,
            *,
            service: PermissionService | None = None,
            workspace: str | None = None,
        ) -> AuditTarget:
            started.set()
            await release.wait()
            return await original(op, request, service=service, workspace=workspace)

        monkeypatch.setattr(writer, "audit_target", hold)
        caught: list[BaseException] = []
        token = current_principal.set(who)
        try:
            with anyio.fail_after(10):
                async with anyio.create_task_group() as tg:

                    async def call() -> None:
                        try:
                            await service.call("emit_event", {"type": "custom.refused", "data": {}})
                        except NotAllowed as error:
                            caught.append(error)

                    tg.start_soon(call)
                    await started.wait()
                    tg.cancel_scope.cancel()
                    release.set()
        finally:
            current_principal.reset(token)
        assert len(caught) == 1
        assert isinstance(caught[0], NotAllowed)
        entries = await _entries(service)
        refused = [one for one in entries if one.action == "emit_event"]
        assert [one.outcome for one in refused] == [AuditOutcome.REFUSED]
    finally:
        await service.close()


@pytest.mark.parametrize("how", ["config", "switch"])
@pytest.mark.parametrize("end", ["cancel_scope", "task_cancel", "revoked"])
async def test_a_stream_still_writes_its_closing_entry_when_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, end: str
) -> None:
    import asyncio
    from collections.abc import AsyncGenerator
    from types import SimpleNamespace
    from typing import Any

    import anyio

    from udl.errors import NotAllowed
    from udl.interfaces import streams
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True}) if how == "config" else Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:
        if how == "switch":
            await _turn_audit_on(service)
        who = Principal(kind=PrincipalKind.USER, name="alice", credential="tok")
        revoked = False

        async def authenticate(_request: object) -> None:
            current_principal.set(who)

        async def require(_service: object, _permission: str, _resource: str) -> None:
            if revoked:
                raise NotAllowed("credential revoked")

        monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
        monkeypatch.setattr(streams, "require_permission", require)
        request: Any = SimpleNamespace(url=SimpleNamespace(path="/events/stream"))
        release = anyio.Event()

        async def source() -> AsyncGenerator[str]:
            yield "one"
            await release.wait()

        token = current_principal.set(who)
        try:
            stream = streams.guarded_stream(request, service, "events.read", source())
            first = await anext(stream)
            assert first == "one"
            if end == "revoked":
                revoked = True
                from udl.people.access_changes import notify_access_changed

                notify_access_changed(credential="tok")
                with pytest.raises(StopAsyncIteration):
                    await anext(stream)
            elif end == "task_cancel":
                import contextlib

                async def consume() -> None:
                    with contextlib.suppress(StopAsyncIteration):
                        await anext(stream)

                task = asyncio.create_task(consume())
                await asyncio.sleep(0)
                task.cancel()
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                import contextlib

                import anyio.lowlevel

                async def consume_scope() -> None:
                    with anyio.fail_after(10):
                        async with anyio.create_task_group() as tg:

                            async def take() -> None:
                                with contextlib.suppress(StopAsyncIteration):
                                    await anext(stream)

                            tg.start_soon(take)
                            await anyio.lowlevel.checkpoint()
                            tg.cancel_scope.cancel()
                            release.set()

                await consume_scope()
        finally:
            current_principal.reset(token)
        entries = await AuditLog(service.db, service.audit_log).entries()
        stream_entries = [one for one in entries if one.action.startswith("stream.")]
        assert [one.action for one in stream_entries] == ["stream.opened", "stream.closed"]
        assert stream_entries[1].request["items"] == 1
    finally:
        await service.close()


async def test_a_stream_turned_on_while_open_writes_no_closing_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections.abc import AsyncGenerator
    from types import SimpleNamespace
    from typing import Any

    from udl.interfaces import streams
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:

        async def authenticate(_request: object) -> None:
            current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))

        async def require(_service: object, _permission: str, _resource: str) -> None:
            return None

        monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
        monkeypatch.setattr(streams, "require_permission", require)
        request: Any = SimpleNamespace(url=SimpleNamespace(path="/events/stream"))

        async def source() -> AsyncGenerator[str]:
            yield "one"
            yield "two"

        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            stream = streams.guarded_stream(request, service, "events.read", source())
            assert await anext(stream) == "one"
            await _turn_audit_on(service)
            rest = [one async for one in stream]
            assert rest == ["two"]
        finally:
            current_principal.reset(token)
        entries = await AuditLog(service.db, service.audit_log).entries()
        assert [one.action for one in entries] == ["audit.turned_on"]
    finally:
        await service.close()


async def test_a_stream_close_that_hangs_still_writes_its_closing_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from collections.abc import AsyncGenerator
    from types import SimpleNamespace
    from typing import Any

    from udl.interfaces import streams
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:

        async def authenticate(_request: object) -> None:
            current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))

        async def require(_service: object, _permission: str, _resource: str) -> None:
            return None

        monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
        monkeypatch.setattr(streams, "require_permission", require)
        monkeypatch.setattr(streams, "AUDIT_WRITE_SECONDS", 0.05)
        request: Any = SimpleNamespace(url=SimpleNamespace(path="/events/stream"))
        hang = asyncio.Event()

        async def source() -> AsyncGenerator[str]:
            try:
                yield "one"
                yield "two"
            finally:
                await hang.wait()

        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            stream = streams.guarded_stream(request, service, "events.read", source())
            assert await anext(stream) == "one"
            assert await anext(stream) == "two"
            started = asyncio.get_running_loop().time()
            await stream.aclose()
            assert asyncio.get_running_loop().time() - started < 2
        finally:
            current_principal.reset(token)
        entries = await AuditLog(service.db, service.audit_log).entries()
        stream_entries = [one for one in entries if one.action.startswith("stream.")]
        assert [one.action for one in stream_entries] == ["stream.opened", "stream.closed"]
        assert stream_entries[1].request["items"] == 1
    finally:
        await service.close()


async def test_a_client_leaving_while_the_opening_entry_is_written_still_closes_the_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from collections.abc import AsyncGenerator
    from types import SimpleNamespace
    from typing import Any

    from udl.interfaces import streams
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:

        async def authenticate(_request: object) -> None:
            current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))

        async def require(_service: object, _permission: str, _resource: str) -> None:
            return None

        monkeypatch.setattr(streams, "_authenticate_stream", authenticate)
        monkeypatch.setattr(streams, "require_permission", require)
        request: Any = SimpleNamespace(url=SimpleNamespace(path="/events/stream"))
        started = asyncio.Event()
        release = asyncio.Event()
        original = AuditLog.append

        async def hold(self: AuditLog, entry: AuditEntry) -> AuditEntry:
            if entry.action == "stream.opened":
                started.set()
                await release.wait()
            return await original(self, entry)

        monkeypatch.setattr(AuditLog, "append", hold)

        async def source() -> AsyncGenerator[str]:
            yield "one"
            await asyncio.Event().wait()

        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            stream = streams.guarded_stream(request, service, "events.read", source())
            task = asyncio.create_task(anext(stream))
            await started.wait()
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            current_principal.reset(token)
        entries = await AuditLog(service.db, service.audit_log).entries()
        stream_entries = [one for one in entries if one.action.startswith("stream.")]
        assert [one.action for one in stream_entries] == ["stream.opened", "stream.closed"]
    finally:
        await service.close()


async def test_a_client_leaving_while_an_mcp_streams_opening_entry_is_written_still_closes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from typing import Any

    from starlette.types import Message, Receive, Scope, Send

    from udl.interfaces.streams import McpAccessStream
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:
        started = asyncio.Event()
        release = asyncio.Event()
        original = AuditLog.append

        async def hold(self: AuditLog, entry: AuditEntry) -> AuditEntry:
            if entry.action == "stream.opened":
                started.set()
                await release.wait()
            return await original(self, entry)

        monkeypatch.setattr(AuditLog, "append", hold)

        async def inner(_scope: Scope, _receive: Receive, send: Send) -> None:
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"one", "more_body": False})

        async def recheck(_watcher: Any) -> Principal:
            return Principal(kind=PrincipalKind.USER, name="alice", credential="tok")

        async def refuse(_error: object) -> None:
            return None

        async def receive() -> Message:
            await asyncio.Event().wait()
            return {"type": "http.disconnect"}

        async def send(_message: Message) -> None:
            return None

        async def service_for() -> UDLService:
            return service

        scope: Scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 8765),
        }
        token = current_principal.set(
            Principal(kind=PrincipalKind.USER, name="alice", credential="tok")
        )
        try:
            stream = McpAccessStream(
                inner,
                scope,
                receive,
                "GET",
                send,
                recheck,
                refuse,
                lambda: None,
                service_for=service_for,
            )
            task = asyncio.create_task(stream.run())
            await started.wait()
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            current_principal.reset(token)
        entries = await AuditLog(service.db, service.audit_log).entries()
        stream_entries = [one for one in entries if one.action.startswith("stream.")]
        assert [one.action for one in stream_entries] == ["stream.opened", "stream.closed"]
    finally:
        await service.close()


@pytest.mark.parametrize("how", ["config", "switch"])
@pytest.mark.parametrize("end", ["cancel_scope", "task_cancel", "revoked"])
async def test_an_mcp_stream_still_writes_its_closing_entry_when_cancelled(
    tmp_path: Path, how: str, end: str
) -> None:
    import asyncio
    from typing import Any

    import anyio
    from starlette.types import Message, Receive, Scope, Send

    from udl.errors import Unauthorized
    from udl.interfaces.streams import McpAccessStream
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True}) if how == "config" else Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:
        if how == "switch":
            await _turn_audit_on(service)
        started = asyncio.Event()
        trigger = asyncio.Event()
        written = asyncio.Event()

        async def inner(_scope: Scope, _receive: Receive, send: Send) -> None:
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"one", "more_body": True})
            started.set()
            await trigger.wait()
            await send({"type": "http.response.body", "body": b"two", "more_body": True})

        calls = 0

        async def recheck(_watcher: Any) -> Principal | Unauthorized | NotAllowed:
            nonlocal calls
            calls += 1
            if calls == 1:
                return Principal(kind=PrincipalKind.USER, name="alice", credential="tok")
            return Unauthorized("This credential is no longer valid")

        async def refuse(_error: Unauthorized | NotAllowed) -> None:
            return None

        async def receive() -> Message:
            await asyncio.Event().wait()
            return {"type": "http.disconnect"}

        async def send(message: Message) -> None:
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                written.set()

        async def service_for() -> UDLService:
            return service

        scope: Scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 8765),
        }
        who = Principal(kind=PrincipalKind.USER, name="alice", credential="tok")
        token = current_principal.set(who)
        try:
            stream = McpAccessStream(
                inner,
                scope,
                receive,
                "GET",
                send,
                recheck,
                refuse,
                lambda: None,
                service_for=service_for,
            )
            if end == "revoked":
                serving = asyncio.create_task(stream.run())
                await asyncio.wait_for(started.wait(), 2)
                stream.watcher.changed = True
                trigger.set()
                await asyncio.wait_for(serving, 2)
            elif end == "task_cancel":
                serving = asyncio.create_task(stream.run())
                await asyncio.wait_for(started.wait(), 2)
                serving.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await serving
            else:

                async def scope_run() -> None:
                    with anyio.fail_after(10):
                        async with anyio.create_task_group() as tg:

                            async def take() -> None:
                                await stream.run()

                            tg.start_soon(take)
                            await asyncio.wait_for(started.wait(), 2)
                            tg.cancel_scope.cancel()

                await scope_run()
        finally:
            current_principal.reset(token)
        entries = await AuditLog(service.db, service.audit_log).entries()
        stream_entries = [one for one in entries if one.action.startswith("stream.")]
        assert [one.action for one in stream_entries] == ["stream.opened", "stream.closed"]
        assert stream_entries[1].request["items"] == 1
    finally:
        await service.close()
