"""Origin and correlation context: CLI has no origin, automation and chat name their call."""

# System Imports
import contextlib
from pathlib import Path
from uuid import UUID, uuid4

# Package Imports
# Local Imports
from support.interfaces import Harness
from udl.audit.context import RequestOrigin, current_correlation, current_origin
from udl.audit.log import AuditLog
from udl.core.operations import Caller, current_caller
from udl.errors import UDLError
from udl.people.principals import Principal, PrincipalKind, current_principal


async def test_cli_call_has_no_origin_and_names_its_caller(tmp_path: Path) -> None:
    harness = Harness(tmp_path, audit={"enabled": True, "reads": True})
    service = harness.service()
    await service.start()
    try:
        caller = current_caller.set(Caller.CLI)
        try:
            await service.call("get_config", {})
        finally:
            current_caller.reset(caller)
        entry = (await AuditLog(service.db, "hub").entries())[-1]
        assert entry.origin.address is None
        assert entry.origin.user_agent is None
        assert entry.origin.request_id is None
        assert entry.via.value == "cli"
    finally:
        await service.close()


async def test_the_correlation_comes_from_the_context_and_a_chat(tmp_path: Path) -> None:
    harness = Harness(tmp_path, audit={"enabled": True, "reads": True})
    service = harness.service()
    await service.start()
    try:
        token = current_correlation.set("run-42")
        try:
            await service.call("get_config", {})
        finally:
            current_correlation.reset(token)
        entry = (await AuditLog(service.db, "hub").entries())[-1]
        assert entry.correlation == "run-42"

        chat = uuid4()
        principal = current_principal.set(
            Principal(kind=PrincipalKind.CHAT, name="chat-1", chat=chat)
        )
        try:
            with contextlib.suppress(UDLError):
                await service.call("get_config", {})
        finally:
            current_principal.reset(principal)
        entry = (await AuditLog(service.db, "hub").entries())[-1]
        assert entry.correlation == f"chat:{chat}"
    finally:
        await service.close()


async def test_an_agent_call_names_its_open_session(tmp_path: Path) -> None:
    from udl.db.records import record_kind
    from udl.plugins.apps.orch.records import AgentSession
    from udl.plugins.runners.base import SessionRef

    harness = Harness(tmp_path, audit={"enabled": True, "reads": True})
    service = harness.service()
    await service.start()
    try:
        assert record_kind("orch_agent_session") is AgentSession
        session = AgentSession(
            agent="bot",
            ref=SessionRef(runner="opencode", id="ses_1", cwd="/work", host="local"),
        )
        await service.db.upsert_record(session)
        principal = current_principal.set(
            Principal(kind=PrincipalKind.AGENT, name="bot", role="implementer")
        )
        try:
            with contextlib.suppress(UDLError):
                await service.call("get_config", {})
        finally:
            current_principal.reset(principal)
        entry = (await AuditLog(service.db, "hub").entries())[-1]
        assert entry.correlation == f"session:{session.id}"
    finally:
        await service.close()


def test_request_origin_defaults_are_empty() -> None:
    origin = RequestOrigin()
    assert (origin.address, origin.user_agent, origin.request_id) == (None, None, None)
    assert current_origin.get() is None
    assert current_correlation.get() is None
    assert UUID(int=0) != uuid4()
