"""What is off is never found: a marker can only reach a file, the log or the pending
queue through the audit log, and only when its detail or kind is on."""

# System Imports
import asyncio
import base64
import json
import logging
import zlib
from pathlib import Path

# Package Imports
import pytest
from pydantic import BaseModel

# Local Imports
from support.api import client_for as api_client_for
from support.cli import CLI
from support.interfaces import Harness
from support.mcp import client_for as mcp_client_for
from udl.audit.context import RequestOrigin, current_origin
from udl.audit.log import AuditLog
from udl.config import DBConnectionConfig
from udl.core.operations import Caller, Operation, OperationHints, current_caller
from udl.core.service import UDLService
from udl.errors import NotAllowed
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.apps.base import AppPlugin, AppSettings
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import APPS


class TextRequest(BaseModel):
    text: str


class TextAnswer(BaseModel):
    text: str


class MarkerApp(AppPlugin[AppSettings]):
    name = "marker"
    title = "Marker"
    summary = "A test app that stores nothing."

    @classmethod
    def operations(cls) -> list[Operation]:
        return [
            cls.operation(
                "peek",
                title="Read and reverse",
                hints=OperationHints(read_only=True),
            ),
            cls.operation("poke", title="Change and reverse"),
            cls.operation(
                "sensitive",
                title="Sensitive read",
                hints=OperationHints(read_only=True, sensitive=True),
            ),
        ]

    async def peek(self, request: TextRequest) -> TextAnswer:
        """Read and reverse."""
        return TextAnswer(text=request.text[::-1])

    async def poke(self, request: TextRequest) -> TextAnswer:
        """Change and reverse."""
        if request.text.startswith("refuse"):
            raise NotAllowed("refused for the test")
        return TextAnswer(text=request.text[::-1])

    async def sensitive(self, request: TextRequest) -> TextAnswer:
        """Sensitive read."""
        return TextAnswer(text=request.text[::-1])


DETAILS = ("request", "ai_contents", "address", "program", "credential", "links")


def _harness(tmp_path: Path, audit: dict[str, object]) -> tuple[Harness, Path]:
    db_path = tmp_path / "workspace.db"
    harness = Harness(
        tmp_path,
        databases=(SQLitePlugin,),
        connections=[
            DBConnectionConfig(
                name="local", plugin="sqlite", url=f"sqlite:///{db_path}", primary=True
            )
        ],
        audit=audit,
    )
    harness.registry.register(APPS, MarkerApp)
    return harness, db_path


def _no_marker_in_files(root: Path, marker: str) -> None:
    for file in root.rglob("*"):
        if file.is_file():
            assert marker.encode() not in file.read_bytes(), file


async def _found(
    service: UDLService, tmp_path: Path, marker: str, caplog: pytest.LogCaptureFixture
) -> bool:
    from udl.audit.models import AuditContent
    from udl.db.records import RecordQuery

    decoded = False
    for content in await service.db.list_records(AuditContent, RecordQuery()):
        try:
            raw = zlib.decompress(base64.b64decode(content.body))
        except ValueError, zlib.error:
            continue
        if marker.encode() in raw:
            decoded = True
    await service.close()
    files_have = False

    def scan() -> bool:
        for file in tmp_path.rglob("*"):
            if file.is_file() and marker.encode() in file.read_bytes():
                return True
        return False

    files_have = await asyncio.to_thread(scan)
    pending = repr(service.audit_state.pending) + repr(service.audit_state.pending_contents)
    return decoded or files_have or marker in caplog.text or marker in pending


async def _run(
    service: UDLService,
    *,
    op: str,
    text: str,
    who: Principal,
    origin: RequestOrigin | None = None,
    via_caller: Caller = Caller.API,
) -> None:
    token = current_principal.set(who)
    origin_token = current_origin.set(origin) if origin is not None else None
    caller_token = current_caller.set(via_caller)
    try:
        await service.call(op, {"text": text})
    except NotAllowed:
        pass
    finally:
        current_caller.reset(caller_token)
        if origin_token is not None:
            current_origin.reset(origin_token)
        current_principal.reset(token)


@pytest.mark.parametrize("detail", DETAILS)
@pytest.mark.parametrize("on", [True, False])
async def test_each_detail_is_found_when_on_and_never_when_off(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    detail: str,
    on: bool,
) -> None:
    marker = f"MARKER-DETAIL-{detail}-{'on' if on else 'off'}"
    details: dict[str, bool] = dict.fromkeys(DETAILS, False)
    details[detail] = on
    harness, _ = _harness(
        tmp_path, {"enabled": True, "details": details, "record": {"reads": False}}
    )
    service = harness.service()
    await service.start()
    who = Principal(
        kind=PrincipalKind.OWNER,
        name="owner",
        credential=marker,
        via=Caller.MCP if detail == "ai_contents" else None,
    )
    origin = RequestOrigin(address=marker, user_agent=marker, request_id=marker)
    text = marker[::-1] if detail == "ai_contents" else marker
    with caplog.at_level(logging.DEBUG):
        await _run(
            service,
            op="marker_poke",
            text=text,
            who=who,
            origin=origin,
            via_caller=Caller.MCP if detail == "ai_contents" else Caller.API,
        )
    found = await _found(service, tmp_path, marker, caplog)
    assert found is on


@pytest.mark.parametrize(
    ("kind", "op", "who_kind", "caller", "on"),
    [
        ("changes", "marker_poke", PrincipalKind.OWNER, Caller.API, True),
        ("changes", "marker_poke", PrincipalKind.OWNER, Caller.API, False),
        ("automations", "marker_poke", PrincipalKind.SYSTEM, Caller.API, True),
        ("automations", "marker_poke", PrincipalKind.SYSTEM, Caller.API, False),
        ("ai_changes", "marker_poke", PrincipalKind.AGENT, Caller.MCP, True),
        ("ai_changes", "marker_poke", PrincipalKind.AGENT, Caller.MCP, False),
        ("reads", "marker_peek", PrincipalKind.OWNER, Caller.API, True),
        ("reads", "marker_peek", PrincipalKind.OWNER, Caller.API, False),
        ("ai_reads", "marker_peek", PrincipalKind.AGENT, Caller.MCP, True),
        ("ai_reads", "marker_peek", PrincipalKind.AGENT, Caller.MCP, False),
        ("sensitive_reads", "marker_sensitive", PrincipalKind.OWNER, Caller.API, True),
        ("sensitive_reads", "marker_sensitive", PrincipalKind.OWNER, Caller.API, False),
        ("refused", "marker_poke", PrincipalKind.OWNER, Caller.API, True),
        ("refused", "marker_poke", PrincipalKind.OWNER, Caller.API, False),
    ],
)
async def test_each_kind_is_found_only_when_on(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    kind: str,
    op: str,
    who_kind: PrincipalKind,
    caller: Caller,
    on: bool,
) -> None:
    marker = f"MARKER-KIND-{kind}-{'on' if on else 'off'}"
    harness, _ = _harness(tmp_path, {"enabled": True, "record": {kind: on}})
    service = harness.service()
    await service.start()
    who = Principal(kind=who_kind, name="owner")
    origin = RequestOrigin(address="127.0.0.1", user_agent="ua", request_id="rid")
    text = f"refuse-{marker}" if kind == "refused" else marker
    with caplog.at_level(logging.DEBUG):
        await _run(service, op=op, text=text, who=who, origin=origin, via_caller=caller)
    found = await _found(service, tmp_path, marker, caplog)
    assert found is on


@pytest.mark.parametrize("kind", ["streams", "sign_ins"])
@pytest.mark.parametrize("on", [True, False])
async def test_streams_and_sign_ins_are_found_only_when_on(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, kind: str, on: bool
) -> None:
    marker = f"MARKER-KIND-{kind}-{'on' if on else 'off'}"
    harness, _ = _harness(tmp_path, {"enabled": True, "record": {kind: on}})
    service = harness.service()
    await service.start()
    who = Principal(kind=PrincipalKind.OWNER, name="owner")
    token = current_principal.set(who)
    try:
        with caplog.at_level(logging.DEBUG):
            if kind == "streams":
                from udl.audit.operations import StreamAuditRequest

                request = StreamAuditRequest(stream=marker, permission="events.read")
                await service.audit_stream(True, request)
                await service.audit_stream(False, request)
            else:
                from udl.audit.writer import audit_mcp_connected

                await audit_mcp_connected(
                    state=service.audit_state,
                    db=service.db,
                    log_name=service.audit_log,
                    audit=service.settings.audit,
                    enabled=True,
                    clock=service.clock,
                    who=who,
                    client={"name": marker},
                    secret_store=service.secrets,
                )
    finally:
        current_principal.reset(token)
    found = await _found(service, tmp_path, marker, caplog)
    assert found is on


@pytest.mark.parametrize(
    "detail", ["request", "ai_contents", "address", "program", "credential", "links"]
)
@pytest.mark.parametrize("on", [True, False])
async def test_mcp_connected_follows_each_detail(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, detail: str, on: bool
) -> None:
    marker = f"MARKER-MCP-{detail}-{'on' if on else 'off'}"
    details: dict[str, bool] = dict.fromkeys(DETAILS, False)
    details[detail] = on
    harness, _ = _harness(tmp_path, {"enabled": True, "details": details})
    service = harness.service()
    await service.start()
    who = Principal(kind=PrincipalKind.OWNER, name="owner", credential=marker)
    origin = RequestOrigin(address=marker, user_agent=marker, request_id=marker)
    token = current_principal.set(who)
    origin_token = current_origin.set(origin)
    try:
        with caplog.at_level(logging.DEBUG):
            from udl.audit.writer import audit_mcp_connected

            await audit_mcp_connected(
                state=service.audit_state,
                db=service.db,
                log_name=service.audit_log,
                audit=service.settings.audit,
                enabled=True,
                clock=service.clock,
                who=who,
                client={"name": marker},
                secret_store=service.secrets,
            )
    finally:
        current_origin.reset(origin_token)
        current_principal.reset(token)
    found = await _found(service, tmp_path, marker, caplog)
    assert found is on


@pytest.mark.parametrize("interface", ["api", "cli", "mcp"])
@pytest.mark.parametrize("on", [True, False])
async def test_request_detail_through_api_cli_and_mcp(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, interface: str, on: bool
) -> None:
    marker = f"MARKER-IFACE-{interface}-{'on' if on else 'off'}"
    details: dict[str, bool] = dict.fromkeys(DETAILS, False)
    details["request"] = on
    harness, _ = _harness(tmp_path, {"enabled": True, "details": details})
    with caplog.at_level(logging.DEBUG):
        if interface == "api":
            async with api_client_for(harness) as client:
                response = await client.post("/plugins/marker/poke", json={"text": marker})
                assert response.status_code == 200, response.text
        elif interface == "mcp":
            async with mcp_client_for(harness) as client:
                answer = await client.call_tool("marker_poke", {"text": marker})
                assert not answer.is_error
        else:
            config = tmp_path / "config.toml"
            config.write_text(
                "[audit]\nenabled = true\n[audit.details]\nrequest = "
                + ("true" if on else "false")
                + "\nai_contents = false\naddress = false\nprogram = false\n"
                "credential = false\nlinks = false\n"
            )
            result = await asyncio.to_thread(
                CLI(harness), "--config", config, "marker", "poke", "--text", marker, "--json"
            )
            assert result.exit_code == 0, result.output
            assert json.loads(result.stdout)["text"] == marker[::-1]
    found = False

    def scan() -> bool:
        for file in tmp_path.rglob("*"):
            if file.is_file() and marker.encode() in file.read_bytes():
                return True
        return False

    found = await asyncio.to_thread(scan) or marker in caplog.text
    assert found is on


async def test_two_services_open_at_once_share_the_choice(tmp_path: Path) -> None:
    marker_before = "MARKER-33.11-two-open-before"
    marker_after = "MARKER-33.11-two-open-after"
    db_path = tmp_path / "shared.db"
    harness_a = Harness(
        tmp_path,
        databases=(SQLitePlugin,),
        connections=[
            DBConnectionConfig(
                name="local", plugin="sqlite", url=f"sqlite:///{db_path}", primary=True
            )
        ],
        audit={"enabled": True},
    )
    harness_a.registry.register(APPS, MarkerApp)
    harness_b = Harness(
        tmp_path,
        databases=(SQLitePlugin,),
        connections=[
            DBConnectionConfig(
                name="local", plugin="sqlite", url=f"sqlite:///{db_path}", primary=True
            )
        ],
        audit={"enabled": True},
    )
    harness_b.registry.register(APPS, MarkerApp)
    first, second = harness_a.service(), harness_b.service()
    await first.start()
    await second.start()
    try:
        owner = Principal(kind=PrincipalKind.OWNER, name="owner")
        token = current_principal.set(owner)
        try:
            from udl.audit.operations import audit_operations

            for op in audit_operations(
                type(first).audit_status,
                type(first).set_audit_enabled,
                type(first).get_audit_entry,
                type(first).set_audit_choices,
            ):
                if op.name not in first.operations:
                    first.operations.add(op)
            await _run(
                second,
                op="marker_poke",
                text=marker_before,
                who=owner,
                origin=RequestOrigin(address="127.0.0.1", user_agent="ua", request_id="rid"),
            )
            before_entries = await AuditLog(second.db, second.audit_log).entries()
            assert any(marker_before in str(entry.request) for entry in before_entries)
            await first.call("set_audit_choices", {"request": False})
            await _run(
                second,
                op="marker_poke",
                text=marker_after,
                who=owner,
                origin=RequestOrigin(address="127.0.0.1", user_agent="ua", request_id="rid"),
            )
        finally:
            current_principal.reset(token)
        entries = await AuditLog(second.db, second.audit_log).entries()
        assert all(marker_after not in str(entry.request) for entry in entries)
        await asyncio.to_thread(_no_marker_in_files, tmp_path, marker_after)
    finally:
        await first.close()
        await second.close()


async def test_somebody_without_the_permission_neither_sees_nor_changes_choices(
    tmp_path: Path,
) -> None:
    harness, _ = _harness(tmp_path, {"enabled": True})
    service = harness.service()
    await service.start()
    try:
        from udl.audit.operations import audit_operations

        for op in audit_operations(
            type(service).audit_status,
            type(service).set_audit_enabled,
            type(service).get_audit_entry,
            type(service).set_audit_choices,
        ):
            if op.name not in service.operations:
                service.operations.add(op)
        token = current_principal.set(Principal(kind=PrincipalKind.USER, name="guest"))
        try:
            with pytest.raises(NotAllowed):
                await service.call("set_audit_choices", {"request": False})
            with pytest.raises(NotAllowed):
                await service.call("get_audit_status", {})
        finally:
            current_principal.reset(token)
    finally:
        await service.close()
