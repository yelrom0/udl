"""
--------------------------------------
- test_reports_operations.py -
--------------------------------------

The supervisor's reports as operations (45.33): `orch_report`, `orch_reports` and
`orch_delete_report`, with their rights, pages, projects and event.
"""

# System Imports
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.automations.events import EventRecord
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import Membership, ProjectRole, Role, User, UserStatus
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import (
    AgentReportInfo,
    Reports,
)
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    AgentSession,
    Project,
    ProjectMember,
    ProjectRecords,
    ReportRecords,
)


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "workspaces": {"acme": {"local": True}},
        }
    )


@pytest.fixture
async def hub_service(tmp_path: Path) -> AsyncIterator[tuple[UDLService, DBManager]]:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(
            settings(tmp_path, hub=hub_settings()),
            registry=registry,
            workspace="acme",
            hub_db=hub,
        ) as service,
    ):
        records = AppRecords(service.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await ProjectRecords(records).save_project(Project(name="other", title="Other"))
        yield service, hub


async def _active_user(hub: DBManager, handle: str, role: Role) -> None:
    await hub.upsert_record(
        User(
            handle=handle,
            display_name=handle.title(),
            email=f"{handle}@example.com",
            status=UserStatus.ACTIVE,
        )
    )
    await hub.upsert_record(Membership(user=handle, workspace="acme", role=role))


async def _write(service: UDLService, **request: Any) -> AgentReportInfo:
    found = await service.call("orch_report", request)
    assert isinstance(found, AgentReportInfo)
    return found


async def test_orch_report_writes_a_report_and_publishes_without_its_text(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _ = hub_service

    made = await _write(service, project="udl", text="## All quiet\n\nNothing waits.")

    assert (made.project, made.author, made.text) == (
        "udl",
        "user:owner",
        "## All quiet\n\nNothing waits.",
    )
    assert made.at is not None
    events = await service.db.list_records(
        EventRecord, RecordQuery(where={"type": "orch.report.written"})
    )
    assert len(events) == 1
    assert events[0].data == {"project": "udl", "author": "user:owner", "id": str(made.id)}
    assert "All quiet" not in str(events[0].data)


async def test_orch_reports_are_newest_first_in_pages(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _ = hub_service
    when = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    for number in range(3):
        await _write(
            service,
            project="udl",
            text=f"Report {number}.",
            period_from=when + timedelta(minutes=number),
            period_to=when + timedelta(minutes=number + 1),
        )

    first = await service.call("orch_reports", {"project": "udl", "limit": 2})
    second = await service.call("orch_reports", {"project": "udl", "limit": 2, "offset": 2})

    assert isinstance(first, Reports)
    assert isinstance(second, Reports)
    assert first.total == 3
    assert [one.text for one in first.reports] == ["Report 2.", "Report 1."]
    assert [one.text for one in second.reports] == ["Report 0."]
    assert second.total == 3


async def test_reports_cover_every_project_the_caller_may_read(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _write(service, project="udl", text="udl's report.")
    await _write(service, project="other", text="other's report.")

    everything = await service.call("orch_reports", {})
    assert isinstance(everything, Reports)
    assert {one.project for one in everything.reports} == {"udl", "other"}
    assert everything.total == 2

    await _active_user(hub, "guest", Role.GUEST)
    await AppRecords(service.db).save(
        ProjectMember(project="udl", user="guest", role=ProjectRole.GUEST)
    )
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="guest"))
    try:
        listed = await service.call("orch_reports", {})
        assert isinstance(listed, Reports)
        assert [one.project for one in listed.reports] == ["udl"]
        assert listed.total == 1
    finally:
        current_principal.reset(token)


async def test_a_guest_may_not_write_a_report(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await _active_user(hub, "guest", Role.GUEST)
    await AppRecords(service.db).save(
        ProjectMember(project="udl", user="guest", role=ProjectRole.GUEST)
    )
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="guest"))
    try:
        with pytest.raises(NotAllowed):
            await service.call("orch_report", {"project": "udl", "text": "Not mine to write."})
    finally:
        current_principal.reset(token)


async def test_a_supervisor_writes_as_itself_and_a_worker_may_not(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _ = hub_service
    supervisor = Principal(kind=PrincipalKind.AGENT, name="boss", roles=("agent-supervisor",))
    token = current_principal.set(supervisor)
    try:
        made = await _write(service, project="udl", text="Supervisor's summary.")
        assert (made.author, made.agent) == ("boss", "boss")
    finally:
        current_principal.reset(token)

    worker = Principal(kind=PrincipalKind.AGENT, name="worker", roles=("agent-worker",))
    token = current_principal.set(worker)
    try:
        with pytest.raises(NotAllowed):
            await service.call("orch_report", {"project": "udl", "text": "Not my place."})
    finally:
        current_principal.reset(token)


async def test_an_agent_report_keeps_its_session_when_it_has_one(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _ = hub_service
    records = AppRecords(service.db)
    session = await records.save(
        AgentSession(
            agent="boss",
            project="udl",
            ref={"runner": "fake", "id": "one", "cwd": "/work", "host": "local"},
        )
    )
    supervisor = Principal(kind=PrincipalKind.AGENT, name="boss", roles=("agent-supervisor",))
    token = current_principal.set(supervisor)
    try:
        made = await _write(service, project="udl", text="With a session.")
    finally:
        current_principal.reset(token)

    assert made.session == session.id


async def test_a_read_only_token_may_list_but_not_write_or_delete(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    made = await _write(service, project="udl", text="Written by the owner.")
    await _active_user(hub, "reader", Role.MEMBER)
    reader = Principal(
        kind=PrincipalKind.USER,
        name="reader",
        scopes=frozenset({"read"}),
    )
    token = current_principal.set(reader)
    try:
        listed = await service.call("orch_reports", {"project": "udl"})
        assert isinstance(listed, Reports)
        assert [one.id for one in listed.reports] == [made.id]
        with pytest.raises(NotAllowed):
            await service.call("orch_report", {"project": "udl", "text": "No."})
        with pytest.raises(NotAllowed):
            await service.call("orch_delete_report", {"id": str(made.id)})
    finally:
        current_principal.reset(token)


async def test_the_author_or_a_project_writer_deletes_and_nobody_else(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    supervisor = Principal(kind=PrincipalKind.AGENT, name="boss", roles=("agent-supervisor",))
    token = current_principal.set(supervisor)
    try:
        made = await _write(service, project="udl", text="Mine to delete.")
    finally:
        current_principal.reset(token)

    await _active_user(hub, "guest", Role.GUEST)
    await AppRecords(service.db).save(
        ProjectMember(project="udl", user="guest", role=ProjectRole.GUEST)
    )
    guest = Principal(kind=PrincipalKind.USER, name="guest")
    token = current_principal.set(guest)
    try:
        with pytest.raises(NotAllowed):
            await service.call("orch_delete_report", {"id": str(made.id)})
    finally:
        current_principal.reset(token)

    await _active_user(hub, "writer", Role.GUEST)
    await AppRecords(service.db).save(
        ProjectMember(project="udl", user="writer", role=ProjectRole.CONTRIBUTOR)
    )
    writer = Principal(kind=PrincipalKind.USER, name="writer")
    token = current_principal.set(writer)
    try:
        await service.call("orch_delete_report", {"id": str(made.id)})
    finally:
        current_principal.reset(token)

    assert await ReportRecords(AppRecords(service.db)).get(made.id) is None


async def test_the_author_deletes_its_own_report(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _ = hub_service
    supervisor = Principal(kind=PrincipalKind.AGENT, name="boss", roles=("agent-supervisor",))
    token = current_principal.set(supervisor)
    try:
        made = await _write(service, project="udl", text="Mine.")
        await service.call("orch_delete_report", {"id": str(made.id)})
    finally:
        current_principal.reset(token)

    assert await ReportRecords(AppRecords(service.db)).get(made.id) is None


def test_the_report_operations_are_offered_with_their_cli_and_rights() -> None:
    offered = {op.name: op for op in Orch.operations()}

    report = offered["report"]
    assert report.cli is not None
    assert report.cli.path == ("orch", "report")
    reports = offered["reports"]
    assert reports.cli is not None
    assert reports.cli.path == ("orch", "reports")
    assert reports.hints.read_only is True
    assert offered["delete_report"].hints.destructive is True
