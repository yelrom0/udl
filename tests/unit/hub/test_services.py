"""
-------------------
- test_services.py -
-------------------

Workspaces and the hub's services (31.2): the Workspace record, WorkspaceServices (each
workspace's UDLService, built once and cached, with its own database), and the hub's runtime
supervisor (`udl serve` on a hub): every active workspace runs its own automations under its own
lease; suspending one stops only its runtime; max_active_runtimes limits idle workspaces'
runtimes; and the status reports each workspace's runtime separately.
"""

# System Imports
import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from support.engine import registry, settings
from udl.automations.events import EventRecord
from udl.automations.models import SetActionRequest, SetScheduleRequest
from udl.automations.runtime import (
    AutomationState,
    RuntimeStatus,
    WorkspaceRuntimeStatus,
    runtime_status,
)
from udl.config import AutomationsSettings, DBConnectionConfig, Settings
from udl.core.service import UDLService
from udl.db.records import Lease, RecordQuery
from udl.errors import DoesNotExist, NotAllowed
from udl.hub.config import HubSettings, workspace_url
from udl.hub.records import Workspace, WorkspaceStatus
from udl.hub.services import (
    WorkspaceRuntimes,
    WorkspaceServices,
    workspace_statuses,
)
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import ACTIONS, DATABASES, PluginRegistry

MINUTE = timedelta(minutes=1)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def plugins(*actions: type[object]) -> PluginRegistry:
    found = registry()
    found.register(DATABASES, SQLitePlugin)
    for action in actions:
        found.register(ACTIONS, action)
    return found


def hub_settings(tmp_path: Path, *, max_active: int = 50) -> HubSettings:
    return HubSettings.model_validate(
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
            "max_active_runtimes": max_active,
        }
    )


def settings_for(tmp_path: Path, hub: HubSettings) -> Settings:
    return settings(
        tmp_path,
        hub=hub,
        automations=AutomationsSettings(
            scripts_dir=tmp_path / "scripts",
            lease_ttl=timedelta(seconds=30),
            dispatch_interval=timedelta(seconds=2),
        ),
    )


async def seed_workspaces(services: WorkspaceServices, *workspaces: Workspace) -> list[Workspace]:
    await services.hub.connect()
    for workspace in workspaces:
        await services.hub.upsert_record(workspace)
    return list(workspaces)


async def add_tick(service: UDLService, name: str) -> None:
    await service.set_action(
        SetActionRequest(name=f"act-{name}", plugin="fake", options={"output": name})
    )
    await service.set_schedule(
        SetScheduleRequest(name=f"tick-{name}", cron="* * * * *", actions=[f"act-{name}"])
    )


async def until(
    check: Callable[[], Awaitable[object] | object],
    clock: FakeClock,
    *,
    step: timedelta = timedelta(seconds=1),
) -> None:
    for _ in range(200):
        found = check()
        if await found if inspect_awaitable(found) else found:
            return
        await clock.advance(step)
        await asyncio.sleep(0.005)
    raise AssertionError("it never happened")


def inspect_awaitable(value: object) -> bool:
    return isinstance(value, Awaitable) or hasattr(value, "__await__")


def fire_events(service: UDLService) -> Callable[[], Awaitable[list[EventRecord]]]:
    async def check() -> list[EventRecord]:
        return await service.db.list_records(
            EventRecord, RecordQuery(where={"type": "schedule.fired"})
        )

    return check


# ---------------------------------------------------------------------------------------------
# Workspace record
# ---------------------------------------------------------------------------------------------


def test_a_workspace_name_is_a_slug_that_fits_a_database_and_schema_name() -> None:
    for good in ("a", "b", "acme", "acme-corp", "a1", "1", "a" * 40, "a-b-c"):
        assert Workspace(name=good).name == good
    for bad in ("", "A", "-a", "a-", "a_b", "a" * 41, "a.b", "a b", "acme corp"):
        with pytest.raises(ValueError, match="String should match pattern"):
            Workspace(name=bad)


def test_a_workspace_is_a_hub_record_with_sensible_defaults() -> None:
    workspace = Workspace(name="a")

    assert workspace.scope.value == "hub"
    assert workspace.status is WorkspaceStatus.ACTIVE
    assert workspace.title == ""
    assert workspace.db is None
    assert workspace.created_by is None
    assert Workspace.unique == (("name",),)


def test_a_workspace_can_name_its_own_database_connections() -> None:
    connection = DBConnectionConfig(name="ws", plugin="sqlite", url="sqlite:///a.db", primary=True)
    workspace = Workspace(name="a", db=[connection])

    assert workspace.db == [connection]
    with pytest.raises(ValueError, match="more than one primary connection"):
        Workspace(
            name="a",
            db=[
                DBConnectionConfig(name="x", plugin="sqlite", url="sqlite:///x.db", primary=True),
                DBConnectionConfig(name="y", plugin="sqlite", url="sqlite:///y.db", primary=True),
            ],
        )


# ---------------------------------------------------------------------------------------------
# WorkspaceServices
# ---------------------------------------------------------------------------------------------


async def test_a_service_is_built_once_and_cached(tmp_path: Path, clock: FakeClock) -> None:
    made: list[Settings] = []
    found = plugins()

    def make(config: Settings) -> UDLService:
        made.append(config)
        return UDLService(config, registry=found, clock=clock)

    services = WorkspaceServices(
        settings_for(tmp_path, hub_settings(tmp_path)),
        found,
        clock=clock,
        make_service=make,
    )
    await seed_workspaces(services, Workspace(name="a"))
    try:
        first = await services.get("a")
        second = await services.get("a")

        assert first is second
        assert len(made) == 1
        assert first.workspace == "a"
        assert first.settings.db.connections[0].url == workspace_url(
            hub_settings(tmp_path).workspace_db, "a"
        )
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_workspace_with_its_own_connections_uses_them(
    tmp_path: Path, clock: FakeClock
) -> None:
    found = plugins()
    explicit = DBConnectionConfig(
        name="ws", plugin="sqlite", url=f"sqlite:///{tmp_path / 'explicit.db'}", primary=True
    )
    services = WorkspaceServices(settings_for(tmp_path, hub_settings(tmp_path)), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a", db=[explicit]))
    try:
        service = await services.get("a")

        assert service.settings.db.connections == [explicit]
    finally:
        await services.close_all()
        await services.hub.close()


async def test_an_unknown_workspace_is_does_not_exist(tmp_path: Path, clock: FakeClock) -> None:
    services = WorkspaceServices(
        settings_for(tmp_path, hub_settings(tmp_path)), plugins(), clock=clock
    )
    try:
        with pytest.raises(DoesNotExist, match="missing"):
            await services.get("missing")
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_suspended_workspace_is_not_allowed(tmp_path: Path, clock: FakeClock) -> None:
    services = WorkspaceServices(
        settings_for(tmp_path, hub_settings(tmp_path)), plugins(), clock=clock
    )
    await seed_workspaces(services, Workspace(name="a", status=WorkspaceStatus.SUSPENDED))
    try:
        with pytest.raises(NotAllowed, match="suspended"):
            await services.get("a")
    finally:
        await services.close_all()
        await services.hub.close()


async def test_close_frees_one_service_and_close_all_frees_the_rest(
    tmp_path: Path, clock: FakeClock
) -> None:
    made: list[str] = []
    found = plugins()

    def make(config: Settings) -> UDLService:
        made.append(config.db.connections[0].url)
        return UDLService(config, registry=found, clock=clock)

    services = WorkspaceServices(
        settings_for(tmp_path, hub_settings(tmp_path)),
        found,
        clock=clock,
        make_service=make,
    )
    await seed_workspaces(services, Workspace(name="a"), Workspace(name="b"))
    try:
        a = await services.get("a")
        b = await services.get("b")
        await services.close("a")
        again = await services.get("a")
        assert again is not a
        assert len(made) == 3
        assert (await services.get("b")) is b
        await services.close_all()
        assert len(made) == 3
        fresh = await services.get("b")
        assert fresh is not b
        assert len(made) == 4
    finally:
        await services.close_all()
        await services.hub.close()


# ---------------------------------------------------------------------------------------------
# WorkspaceRuntimes
# ---------------------------------------------------------------------------------------------


async def test_two_workspaces_each_fire_their_own_schedule(
    tmp_path: Path, clock: FakeClock
) -> None:
    from support.actions import fake_action

    found = plugins(fake_action("fake"))
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a"), Workspace(name="b"))
    a = await services.get("a")
    b = await services.get("b")
    await add_tick(a, "a")
    await add_tick(b, "b")
    try:
        async with WorkspaceRuntimes(services) as runtimes:
            await until(lambda: a.runtime is not None and a.runtime.active, clock)
            await until(lambda: b.runtime is not None and b.runtime.active, clock)
            await clock.advance(timedelta(minutes=1, seconds=1))
            await wait_for(fire_events(a), 1)
            await wait_for(fire_events(b), 1)

            a_events = await fire_events(a)()
            b_events = await fire_events(b)()
            assert [event.data["schedule"] for event in a_events] == ["tick-a"]
            assert [event.data["schedule"] for event in b_events] == ["tick-b"]
            assert a.runtime is not None
            assert b.runtime is not None
            assert a.runtime.holder != b.runtime.holder
            assert runtimes.runtime("a") is a.runtime
            assert runtimes.runtime("b") is b.runtime
    finally:
        await services.close_all()
        await services.hub.close()


async def _nonempty(events: Callable[[], Awaitable[list[EventRecord]]]) -> bool:
    return bool(await events())


async def wait_for(
    events: Callable[[], Awaitable[list[EventRecord]]], count: int
) -> list[EventRecord]:
    """Wait (in real time, without moving the FakeClock) until `count` events are stored."""
    deadline = time.monotonic() + 5
    while True:
        found = await events()
        if len(found) >= count:
            return found
        assert time.monotonic() < deadline, "the event was never stored"
        await asyncio.sleep(0.01)


async def test_suspending_a_workspace_stops_only_its_runtime(
    tmp_path: Path, clock: FakeClock
) -> None:
    from support.actions import fake_action

    found = plugins(fake_action("fake"))
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a"), Workspace(name="b"))
    a = await services.get("a")
    b = await services.get("b")
    try:
        async with WorkspaceRuntimes(services) as runtimes:
            await until(lambda: a.runtime is not None and a.runtime.active, clock)
            await until(lambda: b.runtime is not None and b.runtime.active, clock)
            assert b.runtime is not None
            b_runtime = b.runtime
            record = await services.hub.list_records(
                Workspace, RecordQuery(where={"name": "b"}, limit=1)
            )
            await services.hub.upsert_record(
                record[0].model_copy(update={"status": WorkspaceStatus.SUSPENDED})
            )

            await until(lambda: b.runtime is None, clock)
            assert b_runtime.active is False
            assert a.runtime is not None
            assert a.runtime.active
            assert runtimes.runtime("b") is None
            assert runtimes.runtime("a") is a.runtime
            leases = await b.db.list_records(Lease, RecordQuery(where={"name": "automations"}))
            assert leases == []
            a_leases = await a.db.list_records(Lease, RecordQuery(where={"name": "automations"}))
            assert len(a_leases) == 1
    finally:
        await services.close_all()
        await services.hub.close()


async def test_past_max_active_runtimes_an_idle_workspace_waits_for_work(
    tmp_path: Path, clock: FakeClock
) -> None:
    from support.actions import fake_action

    found = plugins(fake_action("fake"))
    hub = hub_settings(tmp_path, max_active=1)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(
        services,
        Workspace(name="a"),
        Workspace(name="b"),
        Workspace(name="c"),
    )
    a = await services.get("a")
    b = await services.get("b")
    c = await services.get("c")
    try:
        async with WorkspaceRuntimes(services):
            await until(lambda: a.runtime is not None and a.runtime.active, clock)
            await clock.advance(timedelta(seconds=10))
            assert b.runtime is None
            assert c.runtime is None

            await add_tick(c, "c")
            await until(lambda: c.runtime is not None and c.runtime.active, clock)
            await clock.advance(timedelta(minutes=1, seconds=1))
            await wait_for(fire_events(c), 1)
            assert b.runtime is None
    finally:
        await services.close_all()
        await services.hub.close()


async def test_the_status_reports_each_workspace_runtime_separately(
    tmp_path: Path, clock: FakeClock
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a"), Workspace(name="b"))
    try:
        async with WorkspaceRuntimes(services) as runtimes:
            await until(lambda: runtimes.runtime("a") is not None, clock)
            await until(lambda: runtimes.runtime("b") is not None, clock)
            await until(
                lambda: runtimes.runtime("a").active if runtimes.runtime("a") else False, clock
            )
            await until(
                lambda: runtimes.runtime("b").active if runtimes.runtime("b") else False, clock
            )

            statuses = await runtimes.statuses()

            assert [status.name for status in statuses] == ["a", "b"]
            assert all(status.automations is AutomationState.RUNNING for status in statuses)
            assert statuses[0].holder != statuses[1].holder
            assert all(isinstance(status, WorkspaceRuntimeStatus) for status in statuses)

            standalone = await workspace_statuses(services.settings, services.registry, clock)
            assert [status.name for status in standalone] == ["a", "b"]
            assert all(status.automations is AutomationState.ELSEWHERE for status in standalone)

            a_status = await runtime_status(await services.get("a"))
            assert a_status.automations is AutomationState.RUNNING
            assert isinstance(a_status, RuntimeStatus)
    finally:
        await services.close_all()
        await services.hub.close()
