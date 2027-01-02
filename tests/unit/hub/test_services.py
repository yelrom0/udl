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
import contextlib
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from support.engine import registry, settings
from support.threads import aiosqlite_workers
from udl.automations.events import EventRecord
from udl.automations.models import SetActionRequest, SetScheduleRequest
from udl.automations.runtime import (
    AutomationRuntime,
    AutomationState,
    RuntimeStatus,
    WorkspaceRuntimeStatus,
    runtime_status,
)
from udl.automations.schedules import EverySpec, Schedule
from udl.config import AutomationsSettings, DBConnectionConfig, DBSettings, Settings, data_dir
from udl.core.models import JobRequest
from udl.core.service import UDLService
from udl.db.models import DownloadRecord, JobStatus
from udl.db.records import Lease, Record, RecordQuery
from udl.errors import DatabaseError, DoesNotExist, ErrorCode, NotAllowed
from udl.hub.config import HubSettings, WorkspaceSettings, workspace_url
from udl.hub.manager import workspace_manager
from udl.hub.operations import HubOperations, HubStatusRequest
from udl.hub.records import Workspace, WorkspaceStatus
from udl.hub.services import WorkspaceRuntimes, WorkspaceServices, workspace_profile_dir
from udl.plugins.actions.base import ActionPlugin
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import ACTIONS, DATABASES, PluginRegistry

MINUTE = timedelta(minutes=1)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def plugins(*actions: type[ActionPlugin[Any]]) -> PluginRegistry:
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
        if inspect.isawaitable(found):
            found = await found
        if found:
            return
        await clock.advance(step)
        await asyncio.sleep(0.005)
    raise AssertionError("it never happened")


async def eventually(
    check: Callable[[], Awaitable[object] | object], *, limit: float = 5.0
) -> None:
    """Wait for `check` without moving the fake clock (so a lease cannot expire while waiting)."""
    deadline = time.monotonic() + limit
    while True:
        found = check()
        if inspect.isawaitable(found):
            found = await found
        if found:
            return
        if time.monotonic() >= deadline:
            raise AssertionError("it never happened")
        await asyncio.sleep(0.005)


def fire_events(service: UDLService) -> Callable[[], Awaitable[list[EventRecord]]]:
    async def check() -> list[EventRecord]:
        return await service.db.list_records(
            EventRecord, RecordQuery(where={"type": "schedule.fired"})
        )

    return check


async def has_event(service: UDLService) -> bool:
    return bool(await fire_events(service)())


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
    assert workspace.node_db is False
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


def test_a_workspace_db_refuses_a_url_with_a_password() -> None:
    with pytest.raises(ValueError, match=r"workspace_db.*environment"):
        Workspace(
            name="a",
            db=[
                DBConnectionConfig(
                    name="ws",
                    plugin="postgres",
                    url="postgresql://udl:secret@db/udl",
                    primary=True,
                )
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


async def test_a_node_db_workspace_uses_the_nodes_current_connections_each_start(
    tmp_path: Path, clock: FakeClock
) -> None:
    found = plugins()
    first = settings_for(tmp_path, hub_settings(tmp_path))
    services = WorkspaceServices(first, found, clock=clock)
    await seed_workspaces(services, Workspace(name="a", node_db=True))
    try:
        service = await services.get("a")
        assert service.settings.db is first.db
        assert service.settings.db.connections == first.db.connections
    finally:
        await services.close_all()
        await services.hub.close()
    changed = first.model_copy(
        update={
            "db": first.db.model_copy(
                update={
                    "connections": [
                        DBConnectionConfig(
                            name="local",
                            plugin="sqlite",
                            url=f"sqlite:///{tmp_path / 'new.db'}",
                            primary=True,
                        )
                    ]
                }
            )
        }
    )
    again = WorkspaceServices(changed, found, clock=clock)
    try:
        service = await again.get("a")
        assert service.settings.db.connections == changed.db.connections
    finally:
        await again.close_all()
        await again.hub.close()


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


async def test_a_cancelled_checkpoint_task_does_not_stop_close_all_from_closing(
    tmp_path: Path, clock: FakeClock
) -> None:
    """(The hub's checkpoint loop ending cancelled is not a reason to leave a workspace open,
    and close_all does not raise its CancelledError.)"""
    services = WorkspaceServices(
        settings_for(tmp_path, hub_settings(tmp_path)), plugins(), clock=clock
    )
    await seed_workspaces(services, Workspace(name="a"))
    try:
        await services.get("a")
        task = asyncio.create_task(asyncio.sleep(60))
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        services._checkpoint_task = task  # pyright: ignore[reportPrivateUsage]
        await services.close_all()
        assert services._services == {}  # pyright: ignore[reportPrivateUsage]
    finally:
        await services.hub.close()


async def test_a_cancel_of_close_all_still_closes_every_workspace_and_comes_out(
    tmp_path: Path, clock: FakeClock
) -> None:
    """(A cancel of close_all itself is not swallowed by the checkpoint task it was passed to:
    every workspace is still closed and the cancel comes out.)"""
    services = WorkspaceServices(
        settings_for(tmp_path, hub_settings(tmp_path)), plugins(), clock=clock
    )
    await seed_workspaces(services, Workspace(name="a"))
    try:
        await services.get("a")
        services._checkpoint_task = asyncio.create_task(  # pyright: ignore[reportPrivateUsage]
            asyncio.sleep(60)
        )
        closing = asyncio.create_task(services.close_all())
        for _ in range(5):
            await asyncio.sleep(0)
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing
        assert services._services == {}  # pyright: ignore[reportPrivateUsage]
    finally:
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
            await until(lambda: has_event(a), clock)
            await until(lambda: has_event(b), clock)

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
            manager = workspace_manager(hub, "b", services.registry, clock=clock)
            await manager.connect()
            try:
                leases = await manager.list_records(
                    Lease, RecordQuery(where={"name": "automations"})
                )
            finally:
                await manager.close()
            assert leases == []
            a_leases = await a.db.list_records(Lease, RecordQuery(where={"name": "automations"}))
            assert len(a_leases) == 1

            await services.hub.upsert_record(
                record[0].model_copy(update={"status": WorkspaceStatus.ACTIVE})
            )
            await until(lambda: _active(runtimes, "b"), clock)
            resumed = await services.get("b")
            assert resumed is not b
    finally:
        await services.close_all()
        await services.hub.close()


def _active(runtimes: WorkspaceRuntimes, name: str) -> bool:
    runtime = runtimes.runtime(name)
    return runtime is not None and runtime.active


async def test_a_hanging_workspace_does_not_hold_up_entering_or_the_others(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.actions import fake_action

    found = plugins(fake_action("fake"))
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a"), Workspace(name="b"))
    b = await services.get("b")
    await add_tick(b, "b")
    hung = asyncio.Event()
    original = services.has_work

    async def has_work(workspace: Workspace) -> bool:
        if workspace.name == "a":
            await hung.wait()
        return await original(workspace)

    monkeypatch.setattr(services, "has_work", has_work)
    runtimes = WorkspaceRuntimes(services)
    try:
        await asyncio.wait_for(runtimes.__aenter__(), timeout=2)
        await until(lambda: _active(runtimes, "b"), clock)
    finally:
        hung.set()
        await runtimes.__aexit__(None, None, None)
        await services.close_all()
        await services.hub.close()


async def test_the_runtimes_clean_up_old_hub_records(tmp_path: Path, clock: FakeClock) -> None:
    from uuid import uuid4

    from udl.people.records import AccessNotice, AccessNoticeKind

    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a", status=WorkspaceStatus.SUSPENDED))
    notice = AccessNotice(
        user_id=uuid4(),
        what=AccessNoticeKind.MEMBER_ADDED,
        workspace="a",
        by="owner",
        at=clock.now(),
    )
    await services.hub.upsert_record(notice)
    await clock.advance(timedelta(days=400))
    runtimes = WorkspaceRuntimes(services)
    try:
        await runtimes.reconcile()
        assert await services.hub.list_records(AccessNotice, RecordQuery()) == []
    finally:
        await services.close_all()
        await services.hub.close()


async def test_the_runtimes_clean_up_hub_records_at_most_once_an_hour(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a", status=WorkspaceStatus.SUSPENDED))
    calls: list[datetime | None] = []
    original = services.clean_up

    async def counted(*, now: datetime | None = None) -> None:
        calls.append(now)
        await original(now=now)

    monkeypatch.setattr(services, "clean_up", counted)
    runtimes = WorkspaceRuntimes(services)
    try:
        await runtimes.reconcile()
        assert len(calls) == 1
        await clock.advance(timedelta(minutes=59))
        await runtimes.reconcile()
        assert len(calls) == 1
        await clock.advance(timedelta(minutes=2))
        await runtimes.reconcile()
        assert len(calls) == 2
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_failing_clean_up_is_logged_and_does_not_stop_reconcile(
    tmp_path: Path,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a", status=WorkspaceStatus.SUSPENDED))

    async def failing(*, now: datetime | None = None) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(services, "clean_up", failing)
    runtimes = WorkspaceRuntimes(services)
    try:
        with caplog.at_level(logging.ERROR):
            await runtimes.reconcile()
        assert "disk full" in caplog.text
        assert await services.workspaces() != []
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_hanging_workspace_times_out_and_a_later_suspension_still_applies(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a"), Workspace(name="b"))
    await services.get("b")
    hung = asyncio.Event()
    original = services.has_work

    async def has_work(workspace: Workspace) -> bool:
        if workspace.name == "a":
            await hung.wait()
        return await original(workspace)

    monkeypatch.setattr(services, "has_work", has_work)
    runtimes = WorkspaceRuntimes(services, workspace_timeout=0.5)
    try:
        await asyncio.wait_for(runtimes.__aenter__(), timeout=2)
        await until(lambda: _active(runtimes, "b"), clock)
        assert runtimes.runtime("a") is None
        record = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "b"}, limit=1)
        )
        await services.hub.upsert_record(
            record[0].model_copy(update={"status": WorkspaceStatus.SUSPENDED})
        )
        await until(lambda: runtimes.runtime("b") is None, clock)
        await asyncio.wait_for(runtimes.__aexit__(None, None, None), timeout=1)
    finally:
        await services.close_all()
        await services.hub.close()


async def test_stopping_cancels_a_reconcile_that_hangs(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a"))
    runtimes = WorkspaceRuntimes(services, workspace_timeout=60)
    monkeypatch.setattr("udl.hub.services.STOP_GRACE", timedelta(milliseconds=50))
    entered = asyncio.Event()
    hung = asyncio.Event()

    async def reconcile() -> None:
        entered.set()
        await hung.wait()

    monkeypatch.setattr(runtimes, "reconcile", reconcile)
    try:
        await asyncio.wait_for(runtimes.__aenter__(), timeout=2)
        await asyncio.wait_for(entered.wait(), timeout=2)
        await asyncio.wait_for(runtimes.__aexit__(None, None, None), timeout=1)
    finally:
        await services.close_all()
        await services.hub.close()


def _runtime_tasks() -> list[str]:
    """The workspaces whose automations run now, one entry for each runtime."""
    names = [task.get_name() for task in asyncio.all_tasks()]
    return sorted(name for name in names if name.startswith("udl workspace "))


async def test_two_passes_at_once_start_each_workspace_once(
    tmp_path: Path, clock: FakeClock
) -> None:
    """45.58: each pass started the workspace, and the first of the two was never stopped."""
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), plugins(), clock=clock)
    await seed_workspaces(services, Workspace(name="a"), Workspace(name="b"))
    runtimes = WorkspaceRuntimes(services)
    try:
        await asyncio.gather(runtimes.reconcile(), runtimes.reconcile(), runtimes.reconcile())
        assert _runtime_tasks() == ["udl workspace a runtime", "udl workspace b runtime"]
        await asyncio.gather(runtimes.stop("a"), runtimes.stop("a"))
        assert _runtime_tasks() == ["udl workspace b runtime"]
        await runtimes.stop("b")
        assert _runtime_tasks() == []
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_stop_during_a_start_leaves_nothing_running(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), plugins(), clock=clock)
    await seed_workspaces(services, Workspace(name="a"))
    runtimes = WorkspaceRuntimes(services)
    asked = asyncio.Event()
    go_on = asyncio.Event()
    get = services.get

    async def slow(name: str) -> UDLService:
        asked.set()
        await go_on.wait()
        return await get(name)

    monkeypatch.setattr(services, "get", slow)
    try:
        starting = asyncio.create_task(runtimes.reconcile())
        await asyncio.wait_for(asked.wait(), timeout=5)
        stopping = asyncio.create_task(runtimes.stop("a"))
        await asyncio.sleep(0)
        go_on.set()
        await asyncio.gather(starting, stopping)
        assert _runtime_tasks() == []
        assert runtimes.runtimes == {}
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_stop_that_takes_too_long_ends_the_runtime(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), plugins(), clock=clock)
    await seed_workspaces(services, Workspace(name="a"))
    runtimes = WorkspaceRuntimes(services)
    leave = AutomationRuntime.__aexit__

    async def slow(
        self: AutomationRuntime,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            await asyncio.sleep(60)
        finally:
            await leave(self, exc_type, exc, tb)

    try:
        await runtimes.reconcile()
        monkeypatch.setattr(AutomationRuntime, "__aexit__", slow)
        runtimes.workspace_timeout = 0.05
        await asyncio.wait_for(runtimes.stop("a"), timeout=5)
        assert _runtime_tasks() == []
        assert runtimes.runtimes == {}
    finally:
        await services.close_all()
        await services.hub.close()


async def test_stopping_runtimes_stops_them_side_by_side(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    runtimes = WorkspaceRuntimes(services, workspace_timeout=1)
    tasks = {
        "a": asyncio.create_task(asyncio.sleep(60)),
        "b": asyncio.create_task(asyncio.sleep(60)),
    }
    monkeypatch.setattr(runtimes, "_tasks", tasks)
    started: set[str] = set()
    both = asyncio.Event()

    async def slow_stop(name: str) -> None:
        started.add(name)
        if len(started) == 2:
            both.set()
        await both.wait()

    monkeypatch.setattr(runtimes, "_stop_runtime", slow_stop)
    try:
        start = time.monotonic()
        await asyncio.wait_for(runtimes._stop_all(), timeout=0.5)  # pyright: ignore[reportPrivateUsage]
        assert time.monotonic() - start < 0.5
        assert started == {"a", "b"}
    finally:
        for task in tasks.values():
            task.cancel()
        await services.close_all()
        await services.hub.close()


async def test_status_report_times_out_a_hanging_hub_database(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(
        settings_for(tmp_path, hub), found, clock=clock, workspace_timeout=0.5
    )
    hung = asyncio.Event()

    async def hang(*args: object, **kwargs: object) -> list[object]:
        await hung.wait()
        return []

    monkeypatch.setattr(services.hub, "list_records", hang)
    try:
        statuses, error = await asyncio.wait_for(services.status_report(), timeout=1)
        assert statuses == []
        assert error is not None
        assert "timed out" in error
    finally:
        hung.set()
        await services.close_all()
        await services.hub.close()


async def test_statuses_time_out_a_hanging_hub_database(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(
        settings_for(tmp_path, hub), found, clock=clock, workspace_timeout=0.5
    )
    await seed_workspaces(services, Workspace(name="a"))
    hung = asyncio.Event()

    async def hang(*args: object, **kwargs: object) -> list[object]:
        await hung.wait()
        return []

    monkeypatch.setattr(services.hub, "list_records", hang)
    try:
        statuses, error = await asyncio.wait_for(services.status_report(), timeout=1)
        assert statuses == []
        assert error is not None
    finally:
        hung.set()
        await services.close_all()
        await services.hub.close()


async def test_status_report_reads_the_hub_database_once(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a"))
    calls: list[type[Record]] = []
    original = services.hub.list_records

    async def counted(kind: type[Record], query: RecordQuery) -> list[Record]:
        calls.append(kind)
        return await original(kind, query)

    monkeypatch.setattr(services.hub, "list_records", counted)
    try:
        statuses, error = await services.status_report()
        assert [status.name for status in statuses] == ["a"]
        assert error is None
        assert len(calls) == 1
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_node_db_workspace_keeps_the_nodes_lock(tmp_path: Path, clock: FakeClock) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    node = DBConnectionConfig(
        name="local", plugin="sqlite", url=f"sqlite:///{tmp_path / 'node.db'}", primary=True
    )
    config = settings_for(tmp_path, hub).model_copy(update={"db": DBSettings(connections=[node])})
    services = WorkspaceServices(config, found, clock=clock)
    await seed_workspaces(services, Workspace(name="default", node_db=True))
    hub_service = UDLService(config, registry=found, clock=clock)
    await hub_service.start()
    try:
        default = await services.get("default")
        assert default.workspace == "default"
        assert default._lock.path == data_dir() / "udl.lock"  # pyright: ignore[reportPrivateUsage]
        record = DownloadRecord(
            url="https://example.com/a", site_key="example.com", status=JobStatus.RUNNING
        )
        await default.db.add_download(record)
        await services.close("default")
        again = await services.get("default")
        job = await again.get_download(JobRequest(id=record.id))
        assert job.status is JobStatus.RUNNING
    finally:
        await services.close_all()
        await services.hub.close()
        await hub_service.close()


async def test_statuses_time_out_a_hanging_workspace_and_report_the_others(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(
        settings_for(tmp_path, hub), found, clock=clock, workspace_timeout=0.5
    )
    _, answering = await seed_workspaces(services, Workspace(name="a"), Workspace(name="b"))
    hung = asyncio.Event()
    original = services.status_of
    # (Its database is made before the clock runs: on a busy machine that alone can take longer
    # than the limit, which is for the workspace that hangs.)
    await original(answering)

    async def status(workspace: Workspace) -> WorkspaceRuntimeStatus:
        if workspace.name == "a":
            await hung.wait()
        return await original(workspace)

    monkeypatch.setattr(services, "status_of", status)
    try:
        statuses, error = await asyncio.wait_for(services.status_report(), timeout=1)
        assert error is None
        assert [found.name for found in statuses] == ["a", "b"]
        assert statuses[0].error is not None
        assert statuses[1].error is None
    finally:
        await services.close_all()
        await services.hub.close()


async def test_get_hub_status_reports_a_hub_database_that_fails(
    tmp_path: Path, clock: FakeClock
) -> None:
    found = plugins()
    broken = tmp_path / "not-a-file"
    broken.mkdir()
    hub = HubSettings.model_validate(
        {
            "enabled": True,
            "db": [
                {
                    "name": "hub",
                    "plugin": "sqlite",
                    "url": f"sqlite:///{broken}",
                    "primary": True,
                }
            ],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
        }
    )
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    try:
        status = await HubOperations(services).get_hub_status(HubStatusRequest())
    finally:
        await services.close_all()
        await services.hub.close()

    assert status.hub_error is not None
    assert "password" not in status.hub_error.lower()
    assert status.workspaces == []


async def test_get_hub_status_reuses_its_workspace_services(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a"))
    made = 0
    real_init = WorkspaceServices.__init__

    def counting_init(self: WorkspaceServices, *args: Any, **kwargs: Any) -> None:
        nonlocal made
        made += 1
        real_init(self, *args, **kwargs)

    try:
        monkeypatch.setattr(WorkspaceServices, "__init__", counting_init)
        status = await HubOperations(services).get_hub_status(HubStatusRequest())
    finally:
        await services.close_all()
        await services.hub.close()

    assert made == 0
    assert [one.name for one in status.workspaces] == ["a"]


async def test_status_report_with_a_broken_hub_database_leaves_no_aiosqlite_worker(
    tmp_path: Path, clock: FakeClock
) -> None:
    found = plugins()
    broken = tmp_path / "not-a-file"
    broken.mkdir()
    hub = HubSettings.model_validate(
        {
            "enabled": True,
            "db": [
                {
                    "name": "hub",
                    "plugin": "sqlite",
                    "url": f"sqlite:///{broken}",
                    "primary": True,
                }
            ],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
        }
    )
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    before = aiosqlite_workers()
    try:
        statuses, error = await services.status_report()
        assert statuses == []
        assert error is not None
        assert aiosqlite_workers() == before
    finally:
        await services.close_all()
        await services.hub.close()


@pytest.mark.parametrize(
    ("url", "hidden", "secret"),
    [
        ("postgresql://udl:p@ss@db/udl", "postgresql://udl:***@db/udl", "p@ss"),
        ("postgresql://u:SEC/RET@h/db", "postgresql://u:***@h/db", "SEC/RET"),
        ("postgresql://u:SEC/R@T@h/db?x=1", "postgresql://u:***@h/db?x=1", "SEC/R@T"),
        ("redis://:SECRET@h/0", "redis://:***@h/0", "SECRET"),
    ],
)
async def test_an_unexpected_error_hides_a_password(
    tmp_path: Path,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    url: str,
    hidden: str,
    secret: str,
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a", status=WorkspaceStatus.SUSPENDED))

    async def bad_close(name: str) -> None:
        raise RuntimeError(f"could not close {url}")

    monkeypatch.setattr(services, "close", bad_close)
    runtimes = WorkspaceRuntimes(services)
    try:
        with caplog.at_level(logging.ERROR):
            await runtimes.reconcile()
        assert hidden in caplog.text
        assert secret not in caplog.text
    finally:
        await services.close_all()
        await services.hub.close()


async def test_an_unexpected_error_hides_a_password_in_its_cause(
    tmp_path: Path,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a", status=WorkspaceStatus.SUSPENDED))

    async def bad_close(name: str) -> None:
        try:
            raise RuntimeError("inner postgresql://udl:s3cr3t-pw@db/udl")
        except RuntimeError as e:
            raise ValueError("outer failure") from e

    monkeypatch.setattr(services, "close", bad_close)
    runtimes = WorkspaceRuntimes(services)
    try:
        with caplog.at_level(logging.ERROR):
            await runtimes.reconcile()
        assert "postgresql://udl:***@db/udl" in caplog.text
        assert "s3cr3t-pw" not in caplog.text
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_udl_error_is_logged_cleaned_without_a_traceback(
    tmp_path: Path,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a", status=WorkspaceStatus.SUSPENDED))

    async def bad_close(name: str) -> None:
        raise DatabaseError("could not close postgresql://udl:secret@db/udl")

    monkeypatch.setattr(services, "close", bad_close)
    runtimes = WorkspaceRuntimes(services)
    try:
        with caplog.at_level(logging.ERROR):
            await runtimes.reconcile()
        [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
        said = record.getMessage()
        assert "DatabaseError" in said
        assert "postgresql://udl:***@db/udl" in said
        assert "secret" not in caplog.text
        assert record.exc_info is None
        assert "Traceback" not in caplog.text
    finally:
        await services.close_all()
        await services.hub.close()


async def test_an_unexpected_workspace_error_keeps_its_traceback(
    tmp_path: Path,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a", status=WorkspaceStatus.SUSPENDED))

    async def bad_close(name: str) -> None:
        raise RuntimeError("a bug in udl")

    monkeypatch.setattr(services, "close", bad_close)
    runtimes = WorkspaceRuntimes(services)
    try:
        with caplog.at_level(logging.ERROR):
            await runtimes.reconcile()
        [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert record.exc_info is not None
        assert "a bug in udl" in caplog.text
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_broken_workspace_does_not_stop_the_others_and_returns(
    tmp_path: Path, clock: FakeClock
) -> None:
    from support.actions import fake_action

    found = plugins(fake_action("fake"))
    hub = hub_settings(tmp_path)
    broken = tmp_path / "not-a-file"
    broken.mkdir()
    bad = DBConnectionConfig(name="ws", plugin="sqlite", url=f"sqlite:///{broken}", primary=True)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a", db=[bad]), Workspace(name="b"))
    b = await services.get("b")
    await add_tick(b, "b")
    try:
        async with WorkspaceRuntimes(services) as runtimes:
            await until(lambda: b.runtime is not None and b.runtime.active, clock)
            await until(lambda: has_event(b), clock)
            assert runtimes.runtime("a") is None

            broken.rmdir()
            await until(lambda: _active(runtimes, "a"), clock)
            assert runtimes.runtime("b") is b.runtime
    finally:
        await services.close_all()
        await services.hub.close()


async def test_closing_while_a_service_is_being_built_closes_it_afterwards(
    tmp_path: Path, clock: FakeClock
) -> None:
    found = plugins()
    started = asyncio.Event()
    release = asyncio.Event()
    made: list[str] = []

    class SlowService(UDLService):
        async def start(self) -> None:
            if self.workspace == "a" and not started.is_set():
                started.set()
                await release.wait()
            await super().start()

    def make(config: Settings) -> UDLService:
        made.append(config.db.connections[0].url)
        return SlowService(config, registry=found, clock=clock)

    services = WorkspaceServices(
        settings_for(tmp_path, hub_settings(tmp_path)),
        found,
        clock=clock,
        make_service=make,
    )
    await seed_workspaces(services, Workspace(name="a"))
    try:
        building = asyncio.create_task(services.get("a"))
        await asyncio.wait_for(started.wait(), timeout=2)
        closing = asyncio.create_task(services.close("a"))
        await asyncio.sleep(0)
        assert not closing.done()
        release.set()
        first = await building
        await closing
        again = await services.get("a")
        assert again is not first
        assert len(made) == 2
    finally:
        release.set()
        await services.close_all()
        await services.hub.close()


async def test_close_all_logs_a_close_that_fails(
    tmp_path: Path,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    found = plugins()
    services = WorkspaceServices(settings_for(tmp_path, hub_settings(tmp_path)), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a"))
    try:
        a = await services.get("a")

        original_close = a.close

        async def bad_close() -> None:
            await original_close()
            raise RuntimeError("close failed")

        monkeypatch.setattr(a, "close", bad_close)
        await services.close_all()
        assert "Closing workspace 'a' failed" in caplog.text
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_slow_workspace_does_not_block_another_and_is_built_once(
    tmp_path: Path, clock: FakeClock
) -> None:
    found = plugins()
    started = asyncio.Event()
    release = asyncio.Event()
    made: list[str] = []

    class SlowService(UDLService):
        async def start(self) -> None:
            if self.workspace == "a":
                started.set()
                await release.wait()
            await super().start()

    def make(config: Settings) -> UDLService:
        made.append(config.db.connections[0].url)
        return SlowService(config, registry=found, clock=clock)

    services = WorkspaceServices(
        settings_for(tmp_path, hub_settings(tmp_path)),
        found,
        clock=clock,
        make_service=make,
    )
    await seed_workspaces(services, Workspace(name="a"), Workspace(name="b"))
    try:
        first = asyncio.create_task(services.get("a"))
        second = asyncio.create_task(services.get("a"))
        await asyncio.wait_for(started.wait(), timeout=2)
        b = await asyncio.wait_for(services.get("b"), timeout=2)
        assert b.workspace == "b"
        assert not first.done()
        assert not second.done()
        release.set()
        a_one, a_two = await asyncio.gather(first, second)
        assert a_one is a_two
        assert sum(1 for url in made if url.endswith("/a.db")) == 1
    finally:
        release.set()
        await services.close_all()
        await services.hub.close()


async def test_workspace_locks_let_each_recover_its_interrupted_downloads(
    tmp_path: Path, clock: FakeClock
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    config = settings_for(tmp_path, hub)
    services = WorkspaceServices(config, found, clock=clock)
    await seed_workspaces(services, Workspace(name="a"), Workspace(name="b"))
    a = await services.get("a")
    b = await services.get("b")
    a_record = DownloadRecord(
        url="https://example.com/a", site_key="example.com", status=JobStatus.RUNNING
    )
    b_record = DownloadRecord(
        url="https://example.com/b", site_key="example.com", status=JobStatus.RUNNING
    )
    await a.db.add_download(a_record)
    await b.db.add_download(b_record)
    await services.close_all()
    await services.hub.close()

    hub_service = UDLService(config, registry=found, clock=clock)
    await hub_service.start()
    restarted = WorkspaceServices(config, found, clock=clock)
    try:
        a_again = await restarted.get("a")
        b_again = await restarted.get("b")
        for service, record in ((a_again, a_record), (b_again, b_record)):
            job = await service.get_download(JobRequest(id=record.id))
            assert job.status is JobStatus.FAILED
            assert job.error is not None
            assert job.error.code is ErrorCode.INTERRUPTED
    finally:
        await restarted.close_all()
        await restarted.hub.close()
        await hub_service.close()


async def test_the_status_reports_a_failing_workspace_and_the_others(
    tmp_path: Path, clock: FakeClock
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path)
    broken = tmp_path / "not-a-file"
    broken.mkdir()
    bad = DBConnectionConfig(name="ws", plugin="sqlite", url=f"sqlite:///{broken}", primary=True)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a", db=[bad]), Workspace(name="b"))
    try:
        statuses, error = await services.status_report()
        assert error is None
        assert [status.name for status in statuses] == ["a", "b"]
        a_status, b_status = statuses
        assert a_status.error is not None
        assert b_status.error is None
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_disabled_schedule_is_not_work(tmp_path: Path, clock: FakeClock) -> None:
    from support.actions import fake_action

    found = plugins(fake_action("fake"))
    hub = hub_settings(tmp_path, max_active=1)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a"), Workspace(name="b"))
    a = await services.get("a")
    b = await services.get("b")
    await b.db.upsert_record(
        Schedule(name="off", spec=EverySpec(every=timedelta(minutes=1)), enabled=False)
    )
    try:
        async with WorkspaceRuntimes(services):
            await until(lambda: a.runtime is not None and a.runtime.active, clock)
            await clock.advance(timedelta(seconds=10))
            assert b.runtime is None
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
            await until(lambda: has_event(c), clock)
            assert b.runtime is None
    finally:
        await services.close_all()
        await services.hub.close()


async def test_an_idle_workspace_past_the_limit_is_checked_less_often(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.actions import fake_action

    found = plugins(fake_action("fake"))
    hub = hub_settings(tmp_path, max_active=1)
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a"), Workspace(name="b"))
    a = await services.get("a")
    await add_tick(a, "a")
    checked: list[str] = []
    original = services.has_work

    async def has_work(workspace: Workspace) -> bool:
        checked.append(workspace.name)
        return await original(workspace)

    monkeypatch.setattr(services, "has_work", has_work)
    try:
        async with WorkspaceRuntimes(services):
            await until(lambda: a.runtime is not None and a.runtime.active, clock)
            for _ in range(4):
                await clock.advance(timedelta(seconds=5))
                await asyncio.sleep(0.01)
            assert checked.count("b") <= 1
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
            await eventually(lambda: runtimes.runtime("a") is not None)
            await eventually(lambda: runtimes.runtime("b") is not None)

            def active(name: str) -> bool:
                runtime = runtimes.runtime(name)
                return runtime is not None and runtime.active

            await eventually(lambda: active("a"))
            await eventually(lambda: active("b"))

            statuses, error = await runtimes.status_report()
            assert error is None

            assert [status.name for status in statuses] == ["a", "b"]
            assert all(status.automations is AutomationState.RUNNING for status in statuses)
            assert statuses[0].holder != statuses[1].holder
            assert all(isinstance(status, WorkspaceRuntimeStatus) for status in statuses)

            standalone_services = WorkspaceServices(
                services.settings, services.registry, clock=clock
            )
            try:
                standalone, standalone_error = await standalone_services.status_report()
            finally:
                await standalone_services.close_all()
                await standalone_services.hub.close()
            assert standalone_error is None
            assert [status.name for status in standalone] == ["a", "b"]
            assert all(status.automations is AutomationState.ELSEWHERE for status in standalone)

            a_status = await runtime_status(await services.get("a"))
            assert a_status.automations is AutomationState.RUNNING
            assert isinstance(a_status, RuntimeStatus)
    finally:
        await services.close_all()
        await services.hub.close()


async def test_each_workspace_gets_its_own_browser_profile(
    tmp_path: Path, clock: FakeClock
) -> None:
    found = plugins()
    hub = hub_settings(tmp_path).model_copy(
        update={
            "workspaces": {
                "a": WorkspaceSettings(local=True),
                "b": WorkspaceSettings(local=True),
            }
        }
    )
    services = WorkspaceServices(settings_for(tmp_path, hub), found, clock=clock)
    await seed_workspaces(services, Workspace(name="a"), Workspace(name="b"))
    try:
        a = await services.get("a")
        b = await services.get("b")
        node_profile = services.settings.browser.profile_dir
        assert a.settings.browser.profile_dir == workspace_profile_dir(node_profile, "a")
        assert b.settings.browser.profile_dir == workspace_profile_dir(node_profile, "b")
        assert a.settings.browser.profile_dir != b.settings.browser.profile_dir
        assert node_profile not in (a.settings.browser.profile_dir, b.settings.browser.profile_dir)
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_node_db_workspace_keeps_the_nodes_browser_profile(
    tmp_path: Path, clock: FakeClock
) -> None:
    found = plugins()
    services = WorkspaceServices(settings_for(tmp_path, hub_settings(tmp_path)), found, clock=clock)
    await seed_workspaces(services, Workspace(name="default", node_db=True))
    try:
        default = await services.get("default")
        assert default.settings.browser.profile_dir == services.settings.browser.profile_dir
    finally:
        await services.close_all()
        await services.hub.close()
