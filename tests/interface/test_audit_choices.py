"""Choosing what the audit log records: what is off is never gathered, kept or written."""

# System Imports
import asyncio
import logging
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.interfaces import Harness
from udl.audit.context import RequestOrigin, current_origin
from udl.audit.log import AuditLog
from udl.config import DBConnectionConfig
from udl.core.service import UDLService
from udl.errors import DatabaseError, UDLError
from udl.people.operations import AuditChoicesChanged
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.databases.sqlite import SQLitePlugin


async def test_nothing_of_what_is_off_is_found_in_the_files_the_log_or_the_pending(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = "MARKER-33.11-nothing-of-this"
    db_path = tmp_path / "udl.db"
    harness = Harness(
        tmp_path,
        databases=(SQLitePlugin,),
        connections=[
            DBConnectionConfig(
                name="local", plugin="sqlite", url=f"sqlite:///{db_path}", primary=True
            )
        ],
        audit={
            "enabled": True,
            "details": {
                "request": False,
                "ai_contents": False,
                "address": False,
                "program": False,
                "credential": False,
                "links": False,
                "changed": False,
            },
        },
    )
    service = harness.service()
    await service.start()
    try:
        who = Principal(kind=PrincipalKind.AGENT, name="bot", credential=marker)
        token = current_principal.set(who)
        origin = current_origin.set(
            RequestOrigin(address=marker, user_agent=marker, request_id=marker)
        )
        try:
            with caplog.at_level(logging.DEBUG):
                with pytest.raises(UDLError):
                    await service.call("emit_event", {"type": marker, "data": {"marker": marker}})
                original = AuditLog.append

                async def fail(self: AuditLog, entry: object) -> object:
                    raise DatabaseError("the audit log's database is away")

                monkeypatch.setattr(AuditLog, "append", fail)
                try:
                    with pytest.raises(UDLError):
                        await service.call(
                            "emit_event", {"type": marker, "data": {"marker": marker}}
                        )
                finally:
                    monkeypatch.setattr(AuditLog, "append", original)
        finally:
            current_origin.reset(origin)
            current_principal.reset(token)
        assert marker not in caplog.text
        assert marker not in repr(service.audit_state.pending)
        assert marker not in repr(service.audit_state.pending_contents)
    finally:
        await service.close()

    def scan() -> None:
        for file in tmp_path.rglob("*"):
            if file.is_file():
                assert marker.encode() not in file.read_bytes(), file

    await asyncio.to_thread(scan)


def _register_audit_operations(service: UDLService) -> None:
    from udl.audit.operations import audit_operations

    for op in audit_operations(
        type(service).audit_status,
        type(service).set_audit_enabled,
        type(service).get_audit_entry,
        type(service).set_audit_choices,
    ):
        if op.name not in service.operations:
            service.operations.add(op)


async def test_the_config_file_sets_choices_and_they_cannot_be_changed_from_here(
    tmp_path: Path,
) -> None:
    from udl.errors import ConfigError
    from udl.people.operations import GetAuditStatusRequest

    harness = Harness(
        tmp_path,
        audit={
            "enabled": True,
            "record": {"reads": True, "ai_reads": False},
            "details": {"address": False},
        },
    )
    service = harness.service()
    _register_audit_operations(service)
    await service.start()
    try:
        status = await service.audit_status(GetAuditStatusRequest())
        assert status.choices.reads is True
        assert status.choices.ai_reads is False
        assert status.choices.address is False
        assert set(status.configured_choices) == {"reads", "ai_reads", "address"}
        with pytest.raises(ConfigError, match="address"):
            await service.call("set_audit_choices", {"address": True})
    finally:
        await service.close()


async def test_changing_the_choices_is_its_own_entry_and_the_chain_stays_whole(
    tmp_path: Path,
) -> None:
    from udl.audit.chain import verify_database
    from udl.people.operations import GetAuditStatusRequest

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    _register_audit_operations(service)
    await service.start()
    try:
        changed = await service.call("set_audit_choices", {"set": "least"})
        assert isinstance(changed, AuditChoicesChanged)
        assert changed.recorded is True
        entries = await AuditLog(service.db, service.audit_log).entries()
        assert entries[-1].action == "audit.choices_changed"
        on = entries[-1].request["on"]
        off = entries[-1].request["off"]
        assert isinstance(on, list)
        assert isinstance(off, list)
        assert "changes" not in on
        assert "changes" not in off
        assert "ai_reads" in off
        assert "address" in off
        before = len(entries)
        again = await service.call("set_audit_choices", {"set": "least"})
        assert isinstance(again, AuditChoicesChanged)
        assert again.recorded is False
        assert len(await AuditLog(service.db, service.audit_log).entries()) == before
        status = await service.audit_status(GetAuditStatusRequest())
        assert status.choices.address is False
        assert status.choices.reads is False
        report = await verify_database(
            service.db, service.audit_log, keys_db=service.audit_keys_db or service.db
        )
        assert report.ok is True
    finally:
        await service.close()


async def test_a_kind_turned_off_gets_no_entry(tmp_path: Path) -> None:
    from udl.core.operations import Caller, current_caller

    harness = Harness(tmp_path, audit={"enabled": True, "record": {"changes": False}})
    service = harness.service()
    await service.start()
    try:
        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        caller = current_caller.set(Caller.CLI)
        try:
            await service.call("emit_event", {"type": "custom.off", "data": {"x": 1}})
        finally:
            current_caller.reset(caller)
            current_principal.reset(token)
        entries = await AuditLog(service.db, service.audit_log).entries()
        assert [one for one in entries if one.action == "emit_event"] == []
    finally:
        await service.close()


async def test_ai_contents_off_leaves_asked_and_answered_empty_and_says_why(
    tmp_path: Path,
) -> None:
    from udl.core.operations import Caller, current_caller

    harness = Harness(tmp_path, audit={"enabled": True, "details": {"ai_contents": False}})
    service = harness.service()
    await service.start()
    try:
        who = Principal(kind=PrincipalKind.OWNER, name="owner", credential="tok")
        token = current_principal.set(who)
        caller = current_caller.set(Caller.MCP)
        try:
            await service.call("emit_event", {"type": "custom.agent", "data": {"x": 1}})
        finally:
            current_caller.reset(caller)
            current_principal.reset(token)
        entries = await AuditLog(service.db, service.audit_log).entries()
        entry = [one for one in entries if one.action == "emit_event"][-1]
        assert entry.asked == ""
        assert entry.answered == ""
        assert "ai_contents" in entry.left_out
        assert entry.request["data"] == {"x": 1}
    finally:
        await service.close()
