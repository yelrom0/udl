"""Generated over the registry: every change is recorded, and reads only when asked."""

# System Imports
from pathlib import Path

import pytest

# Package Imports
from pydantic import BaseModel

# Local Imports
from support.interfaces import Harness
from udl.audit.log import AuditLog
from udl.audit.models import AuditEntry, AuditOutcome
from udl.core.operations import Operation
from udl.core.service import UDLService
from udl.errors import NotAllowed
from udl.hub.config import HubSettings
from udl.hub.operations import HubOperations, hub_operations
from udl.hub.services import WorkspaceServices
from udl.plugins.apps.orch.plugin import Orch


class Dummy(BaseModel):
    """A response for the stubbed operation."""


async def _entries(service: UDLService) -> list[AuditEntry]:
    return list(await AuditLog(service.db, "hub").entries())


async def test_every_operation_that_changes_something_writes_one_audit_entry(
    tmp_path: Path,
) -> None:
    harness = Harness(tmp_path)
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
                assert after[-1].action == op.name
                assert after[-1].outcome is AuditOutcome.OK
                object.__setattr__(op, "method", refuse)
                before = len(after)
                with pytest.raises(NotAllowed):
                    await service.call(op.name, op.request.model_construct())
                after = await _entries(service)
                assert len(after) == before + 1
                assert after[-1].action == op.name
                assert after[-1].outcome is AuditOutcome.REFUSED
            finally:
                object.__setattr__(op, "method", original)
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
    harness = Harness(tmp_path, audit={"reads": True})
    service = harness.service()
    await service.start()
    try:
        op = service.operations.get("get_config")
        await service.call(op.name, {})
        entries = await _entries(service)
        assert [entry.action for entry in entries] == [op.name]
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
                assert after[-1].action == op.name
                assert after[-1].outcome is AuditOutcome.OK
                object.__setattr__(op, "method", refuse)
                before = len(after)
                with pytest.raises(NotAllowed):
                    await ops.call(op.name, op.request.model_construct())
                after = await AuditLog(services.hub, "hub").entries()
                assert len(after) == before + 1
                assert after[-1].action == op.name
                assert after[-1].outcome is AuditOutcome.REFUSED
            finally:
                object.__setattr__(op, "method", original)
