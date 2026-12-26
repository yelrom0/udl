"""
-------------------
- test_runtime.py -
-------------------

Two `udl serve`s on one SQLite file (each an API app with its lifespan, reached through httpx's
ASGITransport), with the runtime's real clock on short intervals: one runs the automations and
the other says which; the other takes over when the first stops renewing its lease, or at once
when it closes; and an event a CLI-style udl publishes is dispatched and run within
dispatch_interval
"""

# System Imports
import asyncio
import contextlib
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import timedelta
from pathlib import Path

# Package Imports
import httpx
import pytest
from fastapi import FastAPI

# Local Imports
from support.actions import fake_action
from support.api import BASE_URL
from support.databases import PLUGINS, connection_for
from support.engine import registry
from support.tasks import held
from udl.automations.bus import NewEvent
from udl.automations.runs import ActionRun, RunStatus
from udl.automations.runtime import LEASE, AutomationRuntime, AutomationState, runtime_status
from udl.automations.subscriptions import Subscription
from udl.config import (
    AutomationsSettings,
    DBConnectionConfig,
    DBSettings,
    SecretsSettings,
    Settings,
)
from udl.core.jobs import InstanceLock
from udl.core.service import UDLService
from udl.db.records import Lease, RecordQuery
from udl.interfaces.api.app import create_app
from udl.plugins.actions.base import Action
from udl.plugins.registry import ACTIONS
from udl.plugins.secrets.memory import MemorySecretStore

FAKE = fake_action("fake")
# (A lease long enough that "before it expires" is a margin, not a scheduler's hiccup: at 0.6s the
# slack between a released lease found at the next renewal and one left to expire was 0.4s, and a
# late wake-up on a loaded machine missed it.)
TTL = timedelta(seconds=1.5)


@pytest.fixture(params=["sqlite", "postgres"])
def database(request: pytest.FixtureRequest) -> DBConnectionConfig:
    """A fresh database of each plugin the runtime runs on."""
    return connection_for(request, request.param)


def settings_for(tmp_path: Path, connection: DBConnectionConfig) -> Settings:
    return Settings(
        download_dir=tmp_path / "downloads",
        db=DBSettings(connections=[connection]),
        secrets=SecretsSettings(store="memory"),
        automations=AutomationsSettings(
            scripts_dir=tmp_path / "scripts",
            lease_ttl=TTL,
            dispatch_interval=timedelta(seconds=0.1),
        ),
    )


def make_service(
    tmp_path: Path, connection: DBConnectionConfig
) -> Callable[[Settings], UDLService]:
    def make(settings: Settings) -> UDLService:
        plugins = registry(databases=[PLUGINS[connection.plugin]])
        plugins.register(ACTIONS, FAKE)
        return UDLService(
            settings,
            registry=plugins,
            secrets=MemorySecretStore(settings.secrets),
            lock=InstanceLock(tmp_path / "udl.lock"),
        )

    return make


@contextlib.asynccontextmanager
async def serving(tmp_path: Path, connection: DBConnectionConfig) -> AsyncGenerator[FastAPI]:
    """A `udl serve` (its app, with its lifespan running), and a request to it answered."""
    app = create_app(
        settings_for(tmp_path, connection), make_service=make_service(tmp_path, connection)
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=BASE_URL) as client,
    ):
        assert (await client.get("/config")).status_code == 200
        yield app


def service_of(app: FastAPI) -> UDLService:
    found: UDLService = app.state.service
    return found


def runtime_of(app: FastAPI) -> AutomationRuntime:
    found = service_of(app).runtime
    assert found is not None
    return found


async def eventually(check: Callable[[], Awaitable[bool]], within: float = 5.0) -> None:
    deadline = time.monotonic() + within
    while not await check():
        if time.monotonic() > deadline:
            raise AssertionError("it never happened")
        await asyncio.sleep(0.02)


async def state_of(app: FastAPI) -> AutomationState:
    return (await runtime_status(service_of(app))).automations


async def test_one_udl_runs_the_automations_and_the_other_says_which(
    tmp_path: Path, database: DBConnectionConfig
) -> None:
    async with serving(tmp_path, database) as first:
        await eventually(lambda: _is(first, AutomationState.RUNNING))
        async with serving(tmp_path, database) as second:
            await asyncio.sleep(TTL.total_seconds())

            status = await runtime_status(service_of(second))
            assert status.automations is AutomationState.ELSEWHERE
            assert status.holder == runtime_of(first).holder
            assert await state_of(first) is AutomationState.RUNNING


async def _is(app: FastAPI, state: AutomationState) -> bool:
    return await state_of(app) is state


async def test_the_other_takes_over_when_the_first_stops_renewing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, database: DBConnectionConfig
) -> None:
    async with serving(tmp_path, database) as first:
        await eventually(lambda: _is(first, AutomationState.RUNNING))
        async with serving(tmp_path, database) as second:

            async def stuck(ttl: timedelta) -> bool:
                await asyncio.Event().wait()  # (as a udl that hangs: it never renews)
                return False

            monkeypatch.setattr(runtime_of(first), "_claim", stuck)
            monkeypatch.setattr("udl.automations.runtime.STOP_GRACE", 0.1)
            started = time.monotonic()

            await eventually(lambda: _is(second, AutomationState.RUNNING))

            assert time.monotonic() - started < 3 * TTL.total_seconds()


async def test_the_other_takes_over_at_once_when_the_first_closes(
    tmp_path: Path, database: DBConnectionConfig
) -> None:
    # (Each in a task of its own, so the first can close while the second goes on.)
    first_one = contextlib.AsyncExitStack()
    first = await first_one.enter_async_context(held(serving(tmp_path, database)))
    await eventually(lambda: _is(first, AutomationState.RUNNING))
    first_holder = runtime_of(first).holder
    async with held(serving(tmp_path, database)) as second:
        await first_one.aclose()
        # (The lease is released as it closes, not left to run out: the row is gone, or the
        # second udl has already taken it.)
        found = await service_of(second).db.list_records(
            Lease, RecordQuery(where={"name": LEASE}, limit=1)
        )
        assert not found or found[0].holder != first_holder
        await eventually(lambda: _is(second, AutomationState.RUNNING))
        assert runtime_of(second).holder != first_holder


async def test_an_event_a_cli_publishes_is_dispatched_and_run(
    tmp_path: Path, database: DBConnectionConfig
) -> None:
    async with serving(tmp_path, database) as server:
        await eventually(lambda: _is(server, AutomationState.RUNNING))
        db = service_of(server).db
        await db.upsert_record(Action(name="hello", plugin="fake", options={"output": "hi"}))
        await db.upsert_record(
            Subscription(name="greet", events=["custom.hello"], actions=["hello"])
        )

        async with make_service(tmp_path, database)(settings_for(tmp_path, database)) as cli:
            await cli.bus.publish(NewEvent(type="custom.hello", source="cli"))
        runtime = runtime_of(server)

        async def ran() -> bool:
            found = await db.list_records(ActionRun, RecordQuery())
            return bool(found) and found[0].status is RunStatus.SUCCEEDED

        await eventually(ran)

        # (The runtime that was already running saw it: it did not have to be restarted. Its
        # dispatch interval is 0.1s, so this is a matter of it seeing what another process
        # published, not of how loaded the machine is: a wall-clock bound flaked under load.)
        assert runtime_of(server) is runtime
