"""Gate jobs (63.1): the queue, the worker, its records, and the CLI path."""

# System Imports
import asyncio
import contextlib
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

# Package Imports
import pytest
from pydantic import BaseModel

# Local Imports
from support.clock import FakeClock
from support.engine import registry, settings
from support.git import git
from udl.core.operations import OperationHints
from udl.core.service import UDLService
from udl.errors import NotAllowed
from udl.hosts import Host
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.apps.base import AppContext, AppEvents, AppPlugin, AppRecords, AppSettings
from udl.plugins.apps.orch import gate_jobs as gates_module
from udl.plugins.apps.orch import reaper, workspace
from udl.plugins.apps.orch.agents import SessionState
from udl.plugins.apps.orch.dispatcher import Dispatcher, Telling
from udl.plugins.apps.orch.gate_jobs import GateJobs
from udl.plugins.apps.orch.models import (
    BLOCKED,
    CANCELLED,
    IN_PROGRESS,
    GateInfo,
    GatePurpose,
    Gates,
    GateState,
    PushResult,
)
from udl.plugins.apps.orch.models import Principal as Who
from udl.plugins.apps.orch.models import (
    TestCommand as RepoTest,
)
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    AgentSession,
    Feature,
    FeatureRecords,
    GateJob,
    GateJobRecords,
    Project,
    ProjectRecords,
    Repo,
    RepoRecords,
    Task,
    TaskRecords,
)
from udl.plugins.apps.orch.settings import OrchSettings
from udl.plugins.apps.orch.workspace import prepare
from udl.plugins.registry import APPS, PluginRegistry
from udl.plugins.runners.base import SessionRef
from udl.process import ProcessResult

AGENT = "deepseek-b"


class OpenPull(BaseModel):
    repo: str
    head: str
    title: str | None = None
    base: str | None = None
    body: str | None = None


class FakePull(BaseModel):
    repo: str = "yelrom0/udl"
    number: int = 7
    title: str = "It"
    state: str = "open"
    draft: bool = False
    merged: bool = False
    head: str = "feat/F-1.1-it"
    head_sha: str = "abc1234"
    base: str = "main"
    html_url: str = "https://github.com/yelrom0/udl/pull/7"


class FakeGitHub(AppPlugin[AppSettings]):
    name = "github"
    title = "GitHub (fake)"

    def __init__(self, settings_: AppSettings | None = None, **kwargs: object) -> None:
        super().__init__(settings_ or AppSettings(), **kwargs)  # pyright: ignore[reportArgumentType]
        self.opened: list[dict[str, Any]] = []

    @classmethod
    def operations(cls) -> list[Any]:
        return [
            cls.operation("open_pull", title="Open a pull", hints=OperationHints(open_world=True))
        ]

    async def open_pull(self, request: OpenPull) -> FakePull:
        """Record the pull that was asked for and answer a fake pull."""
        asked = request.model_dump()
        self.opened.append(asked)
        return FakePull(title=str(asked.get("title") or "It"))


def orch_registry() -> PluginRegistry:
    plugins = registry()
    plugins.register(APPS, FakeGitHub)
    plugins.register(APPS, Orch)
    return plugins


@pytest.fixture
def home(tmp_path: Path) -> Path:
    (tmp_path / "work").mkdir()
    (tmp_path / "checkout").mkdir()
    bare = tmp_path / "origin.git"
    git("init", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    checkout = tmp_path / "checkout"
    git("init", "-b", "main", cwd=checkout)
    (checkout / "README.md").write_text("udl\n")
    git("add", "README.md", cwd=checkout)
    git("commit", "-m", "the first commit", cwd=checkout)
    git("config", "user.name", "udl", cwd=checkout)
    git("config", "user.email", "udl@example.com", cwd=checkout)
    git("config", "commit.gpgsign", "false", cwd=checkout)
    git("remote", "add", "origin", str(bare), cwd=checkout)
    git("push", "-u", "origin", "main", cwd=checkout)
    return tmp_path


@pytest.fixture
async def service(tmp_path: Path, home: Path) -> AsyncIterator[UDLService]:
    async with UDLService(settings(tmp_path), registry=orch_registry()) as running:
        await running.call(
            "set_plugin_settings",
            {
                "name": "orch",
                "values": {
                    "health": {
                        "memory_min": 1,
                        "swap_max_ratio": 1.0,
                        "disk_min": 1,
                        "btrfs_unallocated_min": 1,
                        "btrfs_metadata_max_ratio": 1.0,
                        "io_pressure_max": 100.0,
                        "on_breach": "tell",
                    }
                },
                "reset": [],
            },
        )
        await running.db.upsert_record(Host.local(str(home / "work")))
        records = AppRecords(running.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await FeatureRecords(records).save_feature(Feature(project="udl", key="F-1", title="It"))
        await RepoRecords(records).save_repo(
            Repo(
                project="udl",
                name="udl",
                github="yelrom0/udl",
                account="github:yelrom0",
                base_branch="main",
                gate=["true"],
                checkouts={"local": str(home / "checkout")},
            )
        )
        await AgentRecords(records).save_agent(
            Agent(name=AGENT, title=AGENT, runner="opencode", host="local")
        )
        task = Task(
            project="udl",
            feature="F-1",
            key="F-1.1",
            title="It",
            repo="udl",
            assignee=AGENT,
        )
        tasks = TaskRecords(records)
        await tasks.save_task(task)
        await tasks.move(task, IN_PROGRESS, by=Who(kind="system", role="start"))
        started = await tasks.task("udl", "F-1.1")
        assert started is not None
        repo = await RepoRecords(records).repo("udl", "udl")
        assert repo is not None
        found = await prepare(
            started,
            repo=repo,
            host=Host.local(str(home / "work")),
            shell=await running.hosts.shell("local"),
        )
        await tasks.save_task(
            started.model_copy(update={"branch": found.branch, "worktree": found.path})
        )
        yield running


@pytest.fixture
def as_agent() -> Iterator[None]:
    token = current_principal.set(
        Principal(kind=PrincipalKind.AGENT, name=AGENT, role="implementer")
    )
    try:
        yield
    finally:
        current_principal.reset(token)


@pytest.fixture
async def worktree(service: UDLService) -> Path:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    assert found.worktree is not None
    path = Path(found.worktree)
    (path / "work.txt").write_text("the work\n")
    git("add", "work.txt", cwd=path)
    git("commit", "-m", "feat: the work", cwd=path)
    return path


async def pushed(service: UDLService, **request: Any) -> Any:
    return await service.call("orch_push", request)


async def set_gate(service: UDLService, gate: list[str]) -> None:
    repos = RepoRecords(AppRecords(service.db))
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    await repos.save_repo(repo.model_copy(update={"gate": gate}))


@pytest.fixture
async def serving(service: UDLService) -> AsyncIterator[None]:
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    app.service = service
    records = AppRecords(service.db)
    ctx = AppContext(
        app=app,
        service=service,
        records=records,
        events=AppEvents(service.bus, "orch", Orch.event_types()),
        secrets=service.secrets,
        clock=app.clock,
        settings=OrchSettings(),
        stop=asyncio.Event(),
    )
    task = asyncio.ensure_future(app.serve(ctx))
    try:
        await asyncio.sleep(0.1)
        yield
    finally:
        ctx.stop.set()
        await asyncio.wait_for(task, timeout=30)


async def _ended(service: UDLService, job_id: Any, states: tuple[GateState, ...]) -> Any:
    records = GateJobRecords(AppRecords(service.db))
    for _ in range(400):
        job = await records.job(job_id)
        if job is not None and job.state in states:
            return job
        await asyncio.sleep(0.02)
    raise AssertionError(f"the gate job did not reach {states}")


def _gates(
    service: UDLService,
    *,
    clock: FakeClock | None = None,
    settings_: OrchSettings | None = None,
    repo_of: Any = None,
    held: Any = None,
    events: Any = None,
) -> GateJobs:
    records = AppRecords(service.db)

    async def default_repo(task: Task) -> Repo:
        repo = await RepoRecords(records).repo("udl", "udl")
        assert repo is not None
        return repo

    return GateJobs(
        records,
        service=service,
        clock=clock or service.clock,
        settings=settings_ or OrchSettings(),
        repo_of=repo_of or default_repo,
        held=held,
        events=events,
    )


def _job(service: UDLService, *, state: GateState = GateState.WAITING, **fields: Any) -> GateJob:
    now = datetime.now(UTC)
    return GateJob(
        id=fields.pop("id", uuid4()),
        project=fields.pop("project", "udl"),
        task=fields.pop("task", "F-1.1"),
        agent=fields.pop("agent", AGENT),
        host=fields.pop("host", "local"),
        purpose=fields.pop("purpose", GatePurpose.PUSH),
        check=fields.pop("check", "gate"),
        sha=fields.pop("sha", "a" * 40),
        origin_sha=fields.pop("origin_sha", "b" * 40),
        state=state,
        title="It",
        body="",
        queued_at=fields.pop("queued_at", now),
        started_at=fields.pop("started_at", None),
        **fields,
    )


# ---------------------------------------------------------------------------------------------
# The queue and the CLI
# ---------------------------------------------------------------------------------------------


async def test_a_push_from_the_cli_while_a_udl_serves_stores_the_job(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    from udl.db.records import Lease as LeaseRecord
    from udl.plugins.apps.orch.models import PushRequest

    script = home / "gate-cli.sh"
    script.write_text("sleep 0.2\n")
    await set_gate(service, ["sh", str(script)])
    # Another udl (the CLI) has no worker, but a live lease says a udl serves.
    other = Orch(OrchSettings(), clock=service.clock, records=AppRecords(service.db))
    other.service = service
    await service.db.upsert_record(
        LeaseRecord(
            name="automations",
            holder="other-udl",
            expires_at=service.clock.now() + timedelta(hours=1),
        )
    )
    token = current_principal.set(
        Principal(kind=PrincipalKind.AGENT, name=AGENT, role="implementer")
    )
    try:
        result = await other.push(
            PushRequest(project="udl", key="F-1.1", title="It", body="", wait=False),
            service=service,
        )
    finally:
        current_principal.reset(token)
    assert result.job is not None
    job = await GateJobRecords(AppRecords(service.db)).job(result.job)
    assert job is not None
    assert job.state is GateState.WAITING


async def test_two_calls_at_once_leave_no_lock_behind(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    check = await workspace.check_push(
        found, repo=repo, shell=await service.hosts.shell("local"), records=AppRecords(service.db)
    )
    kwargs: dict[str, Any] = {
        "project": "udl",
        "task": "F-1.1",
        "agent": AGENT,
        "host": "local",
        "purpose": GatePurpose.PUSH,
        "check": "gate",
        "sha": check.sha,
        "origin_sha": check.origin_sha,
        "title": "It",
        "body": "",
    }
    one, two = await asyncio.gather(gates.submit(**kwargs), gates.submit(**kwargs))
    assert one.id == two.id
    assert gates._locks == {}  # pyright: ignore[reportPrivateUsage]
    assert gates._lock_waiters == {}  # pyright: ignore[reportPrivateUsage]


async def test_submit_updates_an_existing_waiting_job_and_retries_an_ended_head(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    check = await workspace.check_push(
        found, repo=repo, shell=await service.hosts.shell("local"), records=AppRecords(service.db)
    )
    kwargs: dict[str, Any] = {
        "project": "udl",
        "task": "F-1.1",
        "agent": AGENT,
        "host": "local",
        "purpose": GatePurpose.PUSH,
        "check": "gate",
        "sha": check.sha,
        "origin_sha": check.origin_sha,
        "title": "It",
        "body": "",
    }
    first = await gates.submit(**kwargs)
    changed: dict[str, Any] = {**kwargs, "title": "New title", "body": "new body"}
    again = await gates.submit(**changed)
    assert again.id == first.id
    assert again.title == "New title"
    assert again.body == "new body"
    assert again.origin_sha == check.origin_sha
    await gates.stop(first.id, "done")
    retried = await gates.submit(**kwargs)
    assert retried.id != first.id
    assert retried.state is GateState.WAITING
    assert retried.sha == check.sha


async def test_submit_returns_the_job_that_ends_while_it_is_being_swapped(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    check = await workspace.check_push(
        found, repo=repo, shell=await service.hosts.shell("local"), records=AppRecords(service.db)
    )
    kwargs: dict[str, Any] = {
        "project": "udl",
        "task": "F-1.1",
        "agent": AGENT,
        "host": "local",
        "purpose": GatePurpose.PUSH,
        "check": "gate",
        "sha": check.sha,
        "origin_sha": check.origin_sha,
        "title": "It",
        "body": "",
    }
    first = await gates.submit(**kwargs)
    original = gates._records.swap  # pyright: ignore[reportPrivateUsage]
    swapped = {"n": 0}

    async def swap(before: Any, after: Any) -> bool:
        if swapped["n"] == 0 and before.id == first.id and before.state is GateState.WAITING:
            swapped["n"] += 1
            await gates._end(first, state=GateState.FAILED, why="it ended during the call")  # pyright: ignore[reportPrivateUsage]
            return False
        return await original(before, after)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(gates._records, "swap", swap)  # pyright: ignore[reportPrivateUsage]
    try:
        changed: dict[str, Any] = {**kwargs, "title": "New title"}
        ended = await gates.submit(**changed)
    finally:
        monkeypatch.undo()
    assert ended.id == first.id
    assert ended.state is GateState.FAILED


async def test_wait_holds_while_waiting_and_counts_its_limit_from_started_at(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    now = datetime.now(UTC)
    waiting = _job(
        service,
        state=GateState.WAITING,
        queued_at=now - timedelta(minutes=10),
    )
    await GateJobRecords(AppRecords(service.db)).save(waiting)
    started = asyncio.get_running_loop().time()

    async def stop_later() -> None:
        await asyncio.sleep(0.15)
        await gates._end(waiting, state=GateState.STOPPED, why="stopped")  # pyright: ignore[reportPrivateUsage]

    stopper = asyncio.create_task(stop_later())
    found = await gates.wait(waiting.id, within=timedelta(seconds=0.05))
    await stopper
    assert found is not None
    assert found.state is GateState.STOPPED
    assert asyncio.get_running_loop().time() - started >= 0.12

    running = _job(
        service,
        state=GateState.RUNNING,
        queued_at=now - timedelta(minutes=10),
        started_at=now - timedelta(seconds=5),
    )
    await GateJobRecords(AppRecords(service.db)).save(running)
    began = asyncio.get_running_loop().time()
    expired = await gates.wait(running.id, within=timedelta(seconds=1))
    assert expired is not None
    assert expired.state is GateState.RUNNING
    assert asyncio.get_running_loop().time() - began < 0.5


async def test_wait_times_out_and_answers_missing_jobs(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    assert await gates.wait(uuid4(), within=timedelta(seconds=0.05)) is None
    job = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC) - timedelta(seconds=10),
    )
    await GateJobRecords(AppRecords(service.db)).save(job)
    found = await gates.wait(job.id, within=timedelta(seconds=0.05))
    assert found is not None
    assert found.id == job.id

    # Two waiters on one event, both finish and clean up the waiter table.
    waiting = _job(service)
    await GateJobRecords(AppRecords(service.db)).save(waiting)

    async def stop_later() -> None:
        await asyncio.sleep(0.05)
        await gates._end(waiting, state=GateState.STOPPED, why="stop")  # pyright: ignore[reportPrivateUsage]

    stopper = asyncio.create_task(stop_later())
    one, two = await asyncio.gather(
        gates.wait(waiting.id, within=timedelta(seconds=2)),
        gates.wait(waiting.id, within=timedelta(seconds=2)),
    )
    await stopper
    assert one is not None
    assert two is not None
    assert gates._events_by_job == {}  # pyright: ignore[reportPrivateUsage]
    assert gates._waiters == {}  # pyright: ignore[reportPrivateUsage]


async def test_ahead_counts_older_active_jobs_only(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    first = _job(service, queued_at=datetime.now(UTC) - timedelta(seconds=2))
    second = _job(service, queued_at=datetime.now(UTC))
    await GateJobRecords(AppRecords(service.db)).save(first)
    await GateJobRecords(AppRecords(service.db)).save(second)
    assert await gates.ahead(first) == 0
    assert await gates.ahead(second) == 1


async def test_submit_stops_an_older_different_head_and_resolves_duplicates(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: Any
) -> None:
    gates = _gates(service)
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    check = await workspace.check_push(
        found, repo=repo, shell=await service.hosts.shell("local"), records=AppRecords(service.db)
    )
    kwargs: dict[str, Any] = {
        "project": "udl",
        "task": "F-1.1",
        "agent": AGENT,
        "host": "local",
        "purpose": GatePurpose.PUSH,
        "check": "gate",
        "sha": check.sha,
        "origin_sha": check.origin_sha,
        "title": "It",
        "body": "",
    }
    first = await gates.submit(**kwargs)
    changed: dict[str, Any] = {**kwargs, "sha": "c" * 40}
    second = await gates.submit(**changed)
    assert second.id != first.id
    old = await GateJobRecords(AppRecords(service.db)).job(first.id)
    assert old is not None
    assert old.state is GateState.STOPPED

    # A second active job appears as the new one is saved: the older wins, the new is stopped.
    older = _job(service, sha="d" * 40, queued_at=datetime.now(UTC) - timedelta(minutes=5))
    await GateJobRecords(AppRecords(service.db)).save(older)
    original = gates._jobs.active_jobs  # pyright: ignore[reportPrivateUsage]
    calls = {"n": 0}

    async def active_jobs(*, project: str, task: str) -> list[GateJob]:
        calls["n"] += 1
        if calls["n"] == 1:
            return [older, second]
        return await original(project=project, task=task)

    monkeypatch.setattr(gates._jobs, "active_jobs", active_jobs)  # pyright: ignore[reportPrivateUsage]
    changed: dict[str, Any] = {**kwargs, "sha": "e" * 40}
    third = await gates.submit(**changed)
    assert third.id == older.id


async def test_stopping_a_missing_task_and_a_bad_unit_is_safe(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: Any
) -> None:
    gates = _gates(service)
    job = _job(service, task="missing", started_at=datetime.now(UTC))
    await gates._stop_unit_for(job)  # pyright: ignore[reportPrivateUsage]
    job2 = _job(service, started_at=datetime.now(UTC))

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("cannot stop")

    monkeypatch.setattr(workspace, "stop_gate_unit", broken)
    await gates._stop_unit_for(job2)  # pyright: ignore[reportPrivateUsage]


# ---------------------------------------------------------------------------------------------
# The worker
# ---------------------------------------------------------------------------------------------


async def test_held_hosts_and_full_slots_keep_jobs_waiting(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    records = GateJobRecords(AppRecords(service.db))
    first = _job(service, queued_at=datetime.now(UTC) - timedelta(seconds=2))
    second = _job(service, queued_at=datetime.now(UTC))
    await records.save(first)
    await records.save(second)

    async def yes(host: str) -> bool:
        return True

    held = _gates(service, held=yes)
    await held._schedule()  # pyright: ignore[reportPrivateUsage]
    assert held._tasks == {}  # pyright: ignore[reportPrivateUsage]

    async def boom(host: str) -> bool:
        raise RuntimeError("held?")

    broken = _gates(service, held=boom)
    await broken._schedule()  # pyright: ignore[reportPrivateUsage]
    assert len(broken._tasks) == 1  # pyright: ignore[reportPrivateUsage]
    # A second schedule while the first task is in the table does not start it twice.
    await broken._schedule()  # pyright: ignore[reportPrivateUsage]
    assert len(broken._tasks) == 1  # pyright: ignore[reportPrivateUsage]
    for task in broken._tasks.values():  # pyright: ignore[reportPrivateUsage]
        task.cancel()
    await asyncio.gather(*broken._tasks.values(), return_exceptions=True)  # pyright: ignore[reportPrivateUsage]
    # One slot, two waiting jobs: only one runs.
    one_slot = _gates(service, settings_=OrchSettings(gates_per_host=1))
    await one_slot._schedule()  # pyright: ignore[reportPrivateUsage]
    assert len(one_slot._tasks) == 1  # pyright: ignore[reportPrivateUsage]
    for task in one_slot._tasks.values():  # pyright: ignore[reportPrivateUsage]
        task.cancel()
    await asyncio.gather(*one_slot._tasks.values(), return_exceptions=True)  # pyright: ignore[reportPrivateUsage]
    # Two slots: both run.
    two_slots = _gates(service, settings_=OrchSettings(gates_per_host=2))
    await two_slots._schedule()  # pyright: ignore[reportPrivateUsage]
    assert len(two_slots._tasks) == 2  # pyright: ignore[reportPrivateUsage]
    for task in two_slots._tasks.values():  # pyright: ignore[reportPrivateUsage]
        task.cancel()
    await asyncio.gather(*two_slots._tasks.values(), return_exceptions=True)  # pyright: ignore[reportPrivateUsage]


async def test_reap_stops_missing_and_moved_tasks(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    records = GateJobRecords(AppRecords(service.db))
    missing = _job(service, task="missing")
    moved = _job(service, agent="someone-else")
    await records.save(missing)
    await records.save(moved)
    gates = _gates(service)
    assert await gates._reap_changed() is True  # pyright: ignore[reportPrivateUsage]
    one = await records.job(missing.id)
    two = await records.job(moved.id)
    assert one is not None
    assert one.state is GateState.STOPPED
    assert two is not None
    assert two.state is GateState.STOPPED


async def test_forget_ignores_another_task_and_watch_without_events(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    job_id = uuid4()
    other = asyncio.create_task(asyncio.sleep(0))
    gates._tasks[job_id] = other  # pyright: ignore[reportPrivateUsage]
    gates._forget(job_id, asyncio.create_task(asyncio.sleep(0)))  # pyright: ignore[reportPrivateUsage]
    assert job_id in gates._tasks  # pyright: ignore[reportPrivateUsage]
    await other
    gates._forget(job_id, other)  # pyright: ignore[reportPrivateUsage]
    assert job_id not in gates._tasks  # pyright: ignore[reportPrivateUsage]
    await gates._watch_tasks()  # pyright: ignore[reportPrivateUsage]


async def test_watch_tasks_wakes_on_task_change_and_survives_a_broken_bus(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    class Events:
        def __init__(self, *, broken: bool = False) -> None:
            self.broken = broken

        def subscribe(self, pattern: str) -> Any:
            @contextlib.asynccontextmanager
            async def made() -> AsyncGenerator[Any]:
                if self.broken:
                    raise RuntimeError("bus down")

                async def items() -> AsyncIterator[str]:
                    yield "changed"

                yield items()

            return made()

    events = AppEvents(service.bus, "orch", Orch.event_types())
    gates = _gates(service, events=events)
    gate = asyncio.create_task(gates._watch_tasks())  # pyright: ignore[reportPrivateUsage]
    await asyncio.sleep(0.05)
    gate.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await gate

    broken = _gates(service, events=Events(broken=True))
    await broken._watch_tasks()  # pyright: ignore[reportPrivateUsage]

    class WakingEvents(Events):
        def subscribe(self, pattern: str) -> Any:
            @contextlib.asynccontextmanager
            async def made() -> AsyncGenerator[Any]:
                async def items() -> AsyncIterator[str]:
                    await asyncio.sleep(0)
                    yield "changed"
                    await asyncio.sleep(60)

                yield items()

            return made()

    waking = _gates(service, events=WakingEvents())
    watch = asyncio.create_task(waking._watch_tasks())  # pyright: ignore[reportPrivateUsage]
    await asyncio.sleep(0.05)
    watch.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await watch


async def test_run_retries_a_broken_recover_and_scheduling(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: Any
) -> None:
    monkeypatch.setattr(gates_module, "POLL_SECONDS", 0.01)
    gates = _gates(service)
    calls = {"recover": 0, "reap": 0}
    original_recover = gates.recover
    original_reap = gates._reap_changed  # pyright: ignore[reportPrivateUsage]

    async def recover() -> None:
        calls["recover"] += 1
        if calls["recover"] == 1:
            raise RuntimeError("db down")
        await original_recover()

    async def reap() -> bool:
        calls["reap"] += 1
        if calls["reap"] == 1:
            raise RuntimeError("db down")
        return await original_reap()

    gates.recover = recover
    gates._reap_changed = reap  # type: ignore[method-assign]
    stop = asyncio.Event()
    running = asyncio.create_task(gates.run(stop))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(running, timeout=5)
    assert calls["recover"] >= 2
    assert calls["reap"] >= 1


async def test_run_waits_slowly_when_idle_and_stops_cleanly(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    stop = asyncio.Event()
    running = asyncio.create_task(gates.run(stop))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(running, timeout=5)
    # A stop already set ends at once.
    stop2 = asyncio.Event()
    stop2.set()
    await asyncio.wait_for(gates.run(stop2), timeout=5)


# ---------------------------------------------------------------------------------------------
# Running, stopping, masking and the push commit
# ---------------------------------------------------------------------------------------------


async def test_external_stop_cancels_a_running_job(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    script = home / "gate-ext-stop.sh"
    script.write_text("sleep 5\n")
    await set_gate(service, ["sh", str(script)])
    queued = await pushed(service, key="F-1.1", title="It")
    assert queued.job is not None
    records = GateJobRecords(AppRecords(service.db))
    for _ in range(100):
        job = await records.job(queued.job)
        if job is not None and job.state is GateState.RUNNING:
            break
        await asyncio.sleep(0.01)
    # Write STOPPED directly, as a CLI in another process does (no worker call).
    found = await records.job(queued.job)
    assert found is not None
    await AppRecords(service.db).swap(
        found,
        found.model_copy(update={"state": GateState.STOPPED, "why": "cli stop"}),
    )
    # The worker's stop-watch sees the external ending and cancels its own run.
    await asyncio.sleep(1.3)
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    assert app.gate_jobs is not None
    assert queued.job not in app.gate_jobs._tasks  # pyright: ignore[reportPrivateUsage]
    job = await _ended(service, queued.job, (GateState.STOPPED,))
    assert job.why == "cli stop"


async def test_a_gate_that_passes_then_finishes_push_uses_the_tested_commit(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: Any
) -> None:
    gates = _gates(service)
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    check = await workspace.check_push(
        found, repo=repo, shell=await service.hosts.shell("local"), records=AppRecords(service.db)
    )
    job = _job(service, sha=check.sha, origin_sha=check.origin_sha)
    await GateJobRecords(AppRecords(service.db)).save(job)
    original = workspace.worktree_problem
    calls = {"n": 0}

    async def problem(task: Task, *, shell: Any, sha: str) -> str:
        calls["n"] += 1
        said = await original(task, shell=shell, sha=sha)
        if calls["n"] == 2:
            (worktree / "later.txt").write_text("a commit after the check\n")
            git("add", "later.txt", cwd=worktree)
            git("commit", "-m", "later", cwd=worktree)
        return said

    monkeypatch.setattr(workspace, "worktree_problem", problem)
    await gates._execute(job)  # pyright: ignore[reportPrivateUsage]
    ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert ended is not None
    assert ended.state is GateState.PASSED
    assert git("rev-parse", check.branch, cwd=home / "origin.git") == check.sha
    assert git("rev-parse", "HEAD", cwd=worktree) != check.sha


async def test_secrets_in_gate_output_and_stop_reason_are_masked(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    from pydantic import SecretStr

    from udl.plugins.secrets.base import SecretRef

    secret = "a-very-secret-value"  # noqa: S105
    await service.secrets.set(SecretRef.of("test-secret"), SecretStr(secret))
    script = home / "gate-secret.sh"
    script.write_text(f"echo '{secret}'\nexit 3\n")
    await set_gate(service, ["sh", str(script)])
    queued = await pushed(service, key="F-1.1", title="It")
    assert queued.job is not None
    job = await _ended(service, queued.job, (GateState.FAILED,))
    assert secret not in job.output
    assert "***" in job.output
    info = await service.call("orch_get_gate", {"job": str(job.id)})
    assert secret not in getattr(info, "output", "")
    # A masked stop reason in the CLI branch too.
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    saved = app._gates  # pyright: ignore[reportPrivateUsage]
    app._gates = None  # pyright: ignore[reportPrivateUsage]
    try:
        waiting = _job(service)
        await GateJobRecords(AppRecords(service.db)).save(waiting)
        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            stopped = await service.call(
                "orch_stop_gate", {"job": str(waiting.id), "reason": f"it was {secret}"}
            )
        finally:
            current_principal.reset(token)
        assert secret not in getattr(stopped, "why", "")
        assert "***" in getattr(stopped, "why", "")
    finally:
        app._gates = saved  # pyright: ignore[reportPrivateUsage]


async def test_worker_errors_become_failed_jobs_and_event_failures_are_safe(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: Any
) -> None:
    gates = _gates(service)
    job = _job(service, sha="a" * 40, origin_sha="b" * 40)
    await GateJobRecords(AppRecords(service.db)).save(job)

    async def refused(task: Task) -> Repo:
        raise NotAllowed("no repo for you")

    monkeypatch.setattr(gates, "_repo_of", refused)
    await gates._execute(job)  # pyright: ignore[reportPrivateUsage]
    found = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert found is not None
    assert found.state is GateState.FAILED
    assert "no repo for you" in found.why

    # An unexpected exception is caught and the job failed.
    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("unexpected")

    monkeypatch.setattr(gates, "_repo_of", boom)
    job2 = _job(service, sha="c" * 40, origin_sha="d" * 40)
    await GateJobRecords(AppRecords(service.db)).save(job2)
    await gates._execute(job2)  # pyright: ignore[reportPrivateUsage]
    found2 = await GateJobRecords(AppRecords(service.db)).job(job2.id)
    assert found2 is not None
    assert found2.state is GateState.FAILED
    assert "ValueError" in found2.why

    # Emitting an event that fails does not fail the job.
    class BadEvents:
        async def emit(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("event bus down")

    bad = _gates(service, events=BadEvents())
    await bad._emit_started(job)  # pyright: ignore[reportPrivateUsage]
    await bad._emit_ended(job)  # pyright: ignore[reportPrivateUsage]
    await _gates(service)._emit_started(job)  # pyright: ignore[reportPrivateUsage]
    await _gates(service)._emit_ended(job)  # pyright: ignore[reportPrivateUsage]


async def test_execute_handles_missing_job_and_unswappable_job(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: Any
) -> None:
    gates = _gates(service)
    missing = _job(service)
    await gates._execute(missing)  # pyright: ignore[reportPrivateUsage]
    job = _job(service)
    await GateJobRecords(AppRecords(service.db)).save(job)
    original = gates._records.swap  # pyright: ignore[reportPrivateUsage]

    async def never(*args: Any, **kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(gates._records, "swap", never)  # pyright: ignore[reportPrivateUsage]
    await gates._execute(job)  # pyright: ignore[reportPrivateUsage]
    found = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert found is not None
    assert found.state is GateState.WAITING
    monkeypatch.setattr(gates._records, "swap", original)  # pyright: ignore[reportPrivateUsage]


async def test_end_handles_a_missing_record_and_swap_races(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: Any
) -> None:
    gates = _gates(service)
    job = _job(service)
    await GateJobRecords(AppRecords(service.db)).save(job)
    # A record already ended is left as it is.
    stopped = await gates._end(job, state=GateState.STOPPED, why="first")  # pyright: ignore[reportPrivateUsage]
    again = await gates._end(job, state=GateState.FAILED, why="second")  # pyright: ignore[reportPrivateUsage]
    assert stopped.state is GateState.STOPPED
    assert again.state is GateState.STOPPED
    # Swap fails, then fresh record is gone.
    job2 = _job(service)
    await GateJobRecords(AppRecords(service.db)).save(job2)
    original = gates._records.swap  # pyright: ignore[reportPrivateUsage]
    calls = {"n": 0}

    async def gone(*args: Any, **kwargs: Any) -> bool:
        calls["n"] += 1
        await gates._records.delete(GateJob, job2.id)  # pyright: ignore[reportPrivateUsage]
        return False

    monkeypatch.setattr(gates._records, "swap", gone)  # pyright: ignore[reportPrivateUsage]
    ended = await gates._end(job2, state=GateState.PASSED)  # pyright: ignore[reportPrivateUsage]
    assert ended.state is GateState.PASSED
    # Swap fails, fresh record ended by someone else.
    job3 = _job(service)
    await GateJobRecords(AppRecords(service.db)).save(job3)

    async def ended_elsewhere(old: GateJob, new: GateJob) -> bool:
        await gates._jobs.save(  # pyright: ignore[reportPrivateUsage]
            old.model_copy(update={"state": GateState.STOPPED, "why": "someone else"})
        )
        return False

    monkeypatch.setattr(gates._records, "swap", ended_elsewhere)  # pyright: ignore[reportPrivateUsage]
    ended3 = await gates._end(job3, state=GateState.PASSED)  # pyright: ignore[reportPrivateUsage]
    assert ended3.state is GateState.STOPPED
    # Swap keeps failing while the record is still active.
    job4 = _job(service)
    await GateJobRecords(AppRecords(service.db)).save(job4)

    async def never(old: GateJob, new: GateJob) -> bool:
        return False

    monkeypatch.setattr(gates._records, "swap", never)  # pyright: ignore[reportPrivateUsage]
    ended4 = await gates._end(job4, state=GateState.PASSED)  # pyright: ignore[reportPrivateUsage]
    assert ended4.state is GateState.WAITING
    # Missing record.
    job5 = _job(service)
    monkeypatch.setattr(gates._records, "swap", original)  # pyright: ignore[reportPrivateUsage]
    ended5 = await gates._end(job5, state=GateState.PASSED)  # pyright: ignore[reportPrivateUsage]
    assert ended5.id == job5.id


async def test_a_job_that_is_stopped_right_after_its_gate_does_not_push(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: Any
) -> None:
    gates = _gates(service)
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    check = await workspace.check_push(
        found, repo=repo, shell=await service.hosts.shell("local"), records=AppRecords(service.db)
    )
    job = _job(service, sha=check.sha, origin_sha=check.origin_sha)
    await GateJobRecords(AppRecords(service.db)).save(job)
    original = workspace.run_gate

    async def stopped_after(*args: Any, **kwargs: Any) -> Any:
        result = await original(*args, **kwargs)
        current = await GateJobRecords(AppRecords(service.db)).job(job.id)
        assert current is not None
        await AppRecords(service.db).swap(
            current,
            current.model_copy(update={"state": GateState.STOPPED, "why": "stopped"}),
        )
        return result

    monkeypatch.setattr(workspace, "run_gate", stopped_after)
    await gates._execute(job)  # pyright: ignore[reportPrivateUsage]
    ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert ended is not None
    assert ended.state is GateState.STOPPED
    app = await service.apps.get("github")
    assert isinstance(app, FakeGitHub)
    assert app.opened == []


async def test_run_running_voids_when_task_is_gone_and_stops_tasks_on_shutdown(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    # A job whose sha is not the worktree's HEAD is void before running the gate.
    wrong = _job(service, sha="a" * 40, origin_sha="b" * 40)
    await GateJobRecords(AppRecords(service.db)).save(wrong)
    await gates._execute(wrong)  # pyright: ignore[reportPrivateUsage]
    ended_wrong = await GateJobRecords(AppRecords(service.db)).job(wrong.id)
    assert ended_wrong is not None
    assert ended_wrong.state is GateState.VOID
    job = _job(service, task="missing", state=GateState.RUNNING, started_at=datetime.now(UTC))
    await GateJobRecords(AppRecords(service.db)).save(job)
    lane = workspace.GateLane(service.db, host="local", holder="x", clock=service.clock, slots=1)
    await gates._run_running(job, lane, timedelta(minutes=1))  # pyright: ignore[reportPrivateUsage]
    found = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert found is not None
    assert found.state is GateState.VOID

    # Worker shutdown cancels a running task and waits for it.
    stop = asyncio.Event()
    running = asyncio.create_task(gates.run(stop))
    await asyncio.sleep(0.05)
    sleeper = asyncio.create_task(asyncio.sleep(60))
    gates._tasks[uuid4()] = sleeper  # pyright: ignore[reportPrivateUsage]
    stop.set()
    await asyncio.wait_for(running, timeout=5)
    assert sleeper.cancelled()


async def test_two_jobs_on_one_slot_run_in_turn_and_on_two_together(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    records = GateJobRecords(AppRecords(service.db))
    first = _job(service, queued_at=datetime.now(UTC) - timedelta(seconds=2))
    second = _job(service, queued_at=datetime.now(UTC))
    await records.save(first)
    await records.save(second)
    started: list[Any] = []
    releases: dict[Any, asyncio.Event] = {}

    async def hold(job: GateJob) -> None:
        started.append(job.id)
        releases[job.id] = asyncio.Event()
        await releases[job.id].wait()

    one = _gates(service, settings_=OrchSettings(gates_per_host=1))
    one._execute = hold  # type: ignore[method-assign]
    await one._schedule()  # pyright: ignore[reportPrivateUsage]
    await asyncio.sleep(0)
    assert started == [first.id]
    releases[first.id].set()
    await asyncio.gather(*list(one._tasks.values()))  # pyright: ignore[reportPrivateUsage]
    stored = await records.job(first.id)
    assert stored is not None
    await records.save(stored.model_copy(update={"state": GateState.PASSED}))
    one._tasks.clear()  # pyright: ignore[reportPrivateUsage]
    one._task_hosts.clear()  # pyright: ignore[reportPrivateUsage]
    await one._schedule()  # pyright: ignore[reportPrivateUsage]
    await asyncio.sleep(0)
    assert started == [first.id, second.id]
    releases[second.id].set()
    await asyncio.gather(*list(one._tasks.values()))  # pyright: ignore[reportPrivateUsage]
    stored = await records.job(second.id)
    assert stored is not None
    await records.save(stored.model_copy(update={"state": GateState.PASSED}))

    started.clear()
    releases.clear()
    third = _job(service, queued_at=datetime.now(UTC) - timedelta(seconds=2))
    fourth = _job(service, queued_at=datetime.now(UTC))
    await records.save(third)
    await records.save(fourth)
    two = _gates(service, settings_=OrchSettings(gates_per_host=2))
    two._execute = hold  # type: ignore[method-assign]
    await two._schedule()  # pyright: ignore[reportPrivateUsage]
    await asyncio.sleep(0)
    assert set(started) == {third.id, fourth.id}
    for release in releases.values():
        release.set()
    await asyncio.gather(*list(two._tasks.values()))  # pyright: ignore[reportPrivateUsage]


async def test_a_host_that_cannot_be_reached_fails_the_job(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    job = _job(service, host="nowhere", sha="a" * 40, origin_sha="b" * 40)
    await GateJobRecords(AppRecords(service.db)).save(job)
    await gates._execute(job)  # pyright: ignore[reportPrivateUsage]
    ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert ended is not None
    assert ended.state is GateState.FAILED
    assert "No host called 'nowhere'" in ended.why


class _CappedShell:
    """The local shell, with the gate's ending scripted for a time or memory cap."""

    def __init__(self, shell: Any, mode: str) -> None:
        self._shell = shell
        self.host = shell.host
        self.mode = mode

    async def run(self, argv: Any, **kwargs: Any) -> Any:
        if list(argv) == ["systemd-run", "--user", "--scope", "-q", "true"]:
            return ProcessResult(returncode=127, stdout="", stderr="")
        if kwargs.get("limits") is not None:
            if self.mode == "timeout":
                raise TimeoutError
            return ProcessResult(returncode=137, stdout="", stderr="", limits="enforced")
        return await self._shell.run(argv, **kwargs)


async def test_a_gate_that_is_not_installed_fails_the_job(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    await set_gate(service, ["udl-no-such-gate-program-xyz"])
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    check = await workspace.check_push(
        found, repo=repo, shell=await service.hosts.shell("local"), records=AppRecords(service.db)
    )
    gates = _gates(service)
    job = _job(service, sha=check.sha, origin_sha=check.origin_sha)
    await GateJobRecords(AppRecords(service.db)).save(job)
    await gates._execute(job)  # pyright: ignore[reportPrivateUsage]
    ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert ended is not None
    assert ended.state is GateState.FAILED
    assert "not installed" in ended.why


async def test_time_and_memory_caps_fail_the_job_with_their_words(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: Any
) -> None:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    real_shell = await service.hosts.shell("local")
    check = await workspace.check_push(
        found, repo=repo, shell=real_shell, records=AppRecords(service.db)
    )

    for mode, words in (("timeout", "stopped: timeout"), ("memory", "stopped: memory")):
        gates = _gates(
            service,
            settings_=OrchSettings(gate_memory=1024, gate_minutes=1),
        )
        job = _job(service, sha=check.sha, origin_sha=check.origin_sha)
        await GateJobRecords(AppRecords(service.db)).save(job)

        def capped(name: str, m: str = mode) -> Any:
            return _shell(real_shell, m)

        monkeypatch.setattr(service.hosts, "shell", capped)
        await gates._execute(job)  # pyright: ignore[reportPrivateUsage]
        ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
        assert ended is not None
        assert ended.state is GateState.FAILED
        assert words in ended.output


async def _shell(real: Any, mode: str) -> Any:
    return _CappedShell(real, mode)


async def test_a_test_job_over_its_memory_cap_stops_with_memory(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: Any
) -> None:
    repos = RepoRecords(AppRecords(service.db))
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    await repos.save_repo(
        repo.model_copy(update={"tests": {"unit": RepoTest(argv=["true"], minutes=1)}})
    )
    real_shell = await service.hosts.shell("local")
    monkeypatch.setattr(service.hosts, "shell", lambda name: _shell(real_shell, "memory"))
    gates = _gates(service, settings_=OrchSettings(gate_memory=1024, gate_minutes=1))
    job = _job(service, purpose=GatePurpose.TEST, check="unit")
    await GateJobRecords(AppRecords(service.db)).save(job)
    await gates._execute(job)  # pyright: ignore[reportPrivateUsage]
    ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert ended is not None
    assert ended.state is GateState.STOPPED
    assert ended.why == "memory"
    assert "stopped: memory" in ended.output


@pytest.mark.parametrize(("state", "role"), [(CANCELLED, "cancel"), (BLOCKED, "block")])
async def test_a_cancelled_or_blocked_task_stops_its_job(
    service: UDLService, worktree: Path, home: Path, as_agent: None, state: Any, role: Any
) -> None:
    tasks = TaskRecords(AppRecords(service.db))
    task = await tasks.task("udl", "F-1.1")
    assert task is not None
    await tasks.move(task, state, by=Who(kind="system", role=role))
    job = _job(service)
    await GateJobRecords(AppRecords(service.db)).save(job)
    gates = _gates(service)
    await gates._reap_changed()  # pyright: ignore[reportPrivateUsage]
    ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert ended is not None
    assert ended.state is GateState.STOPPED
    assert f"the task is {state}" in ended.why


async def test_dispatcher_gives_no_turn_while_the_job_runs_and_tells_a_failure(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    records = AppRecords(service.db)
    tasks = TaskRecords(records)
    task = await tasks.task("udl", "F-1.1")
    assert task is not None
    session = AgentSession(
        agent=AGENT,
        project="udl",
        task="F-1.1",
        ref=SessionRef(runner="fake", id="ses_1", cwd="/work", host="local"),
        state=SessionState.RUNNING,
    )

    class FakeDispatcher(Dispatcher):
        _records = records
        _service = service

        def __init__(self) -> None:
            pass

        async def _answers(self, task: Task, session: AgentSession, telling: Telling) -> str:
            return await Dispatcher._answers(self, task, session, telling)

        async def _what_changed(
            self, task: Task, session: AgentSession, telling: Telling
        ) -> tuple[str | None, AgentSession, Any, bool]:
            return await Dispatcher._what_changed(self, task, session, telling)

    fake: Any = FakeDispatcher()
    active = _job(service, state=GateState.RUNNING, started_at=datetime.now(UTC))
    active = await GateJobRecords(records).save(active)
    said, _session, waiting, _new = await Dispatcher._what_changed(fake, task, session, Telling())  # pyright: ignore[reportPrivateUsage]
    assert said is None
    assert waiting == "tests"
    prompt, _session, kind, waiting = await Dispatcher._next_prompt(fake, task, session, Telling())  # pyright: ignore[reportPrivateUsage]
    assert prompt is None
    assert kind == "waiting"
    assert waiting == "tests"

    async def answered(*args: Any) -> str:
        return "Your question was answered: yes"

    fake._answers = answered
    prompt, _session, kind, waiting = await Dispatcher._next_prompt(fake, task, session, Telling())  # pyright: ignore[reportPrivateUsage]
    assert prompt is not None
    assert "Your question was answered: yes" in prompt
    assert kind == "changed"
    assert waiting is None

    await AppRecords(service.db).swap(
        active,
        active.model_copy(
            update={
                "state": GateState.FAILED,
                "ended_at": datetime.now(UTC),
                "why": "the gate failed with exit code 2",
                "output": "2 failed",
            }
        ),
    )
    telling = Telling()
    said, _session, waiting, _new = await Dispatcher._what_changed(fake, task, session, telling)  # pyright: ignore[reportPrivateUsage]
    assert said is not None
    assert "its gate job" in said
    assert "failed" in said
    assert "the gate failed with exit code 2" in said
    assert "gate-output" in said
    assert "2 failed" in said
    assert waiting is None
    assert [job.id for job in telling.jobs] == [active.id]


async def test_orch_push_answers_before_the_gate_and_gates_show_gives_the_result_and_pull(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    script = home / "gate-slow.sh"
    script.write_text("sleep 0.8\nexit 0\n")
    await set_gate(service, ["sh", str(script)])
    started = asyncio.get_running_loop().time()
    result = await pushed(service, key="F-1.1", title="It")
    assert asyncio.get_running_loop().time() - started < 0.5
    assert result.job is not None
    assert result.gate is None
    job = await _ended(service, result.job, (GateState.PASSED,))
    assert job.pull
    listed = Gates.model_validate(
        await service.call("orch_gates", {"project": "udl", "task": "F-1.1"})
    )
    assert any(one.id == job.id for one in listed.items)
    shown = GateInfo.model_validate(await service.call("orch_get_gate", {"job": job.id}))
    assert shown.state is GateState.PASSED
    assert shown.pull == job.pull


# ---------------------------------------------------------------------------------------------
# Named checks (63.2)
# ---------------------------------------------------------------------------------------------


async def set_checks(service: UDLService, checks: dict[str, list[str]]) -> None:
    repos = RepoRecords(AppRecords(service.db))
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    await repos.save_repo(repo.model_copy(update={"checks": checks}))


def counting_script(home: Path, name: str, counter: Path, *, code: int = 0) -> list[str]:
    script = home / f"{name}.sh"
    script.write_text(f"echo ran >> {counter}\nexit {code}\n")
    return ["sh", str(script)]


async def test_run_checks_runs_a_named_check_in_the_task_worktree(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    out = home / "check-out.txt"
    script = home / "unit.sh"
    script.write_text(f"pwd > {out}\necho the check ran\nexit 0\n")
    await set_checks(service, {"unit": ["sh", str(script)]})

    result = PushResult.model_validate(
        await service.call("orch_run_checks", {"key": "F-1.1", "check": "unit"})
    )
    assert result.job is not None
    job = await _ended(service, result.job, (GateState.PASSED,))

    assert job.purpose is GatePurpose.CHECKS
    assert job.check == "unit"
    shown = GateInfo.model_validate(await service.call("orch_get_gate", {"job": job.id}))
    assert shown.state is GateState.PASSED
    assert "the check ran" in (shown.output or "")
    assert out.read_text().strip() == str(worktree)


async def test_run_checks_refuses_an_unknown_check_and_names_the_repos_checks(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    await set_checks(
        service,
        {"unit": counting_script(home, "unit", home / "count"), "e2e": ["true"]},
    )

    with pytest.raises(NotAllowed, match=r"unit") as asked:
        await service.call("orch_run_checks", {"key": "F-1.1", "check": "nope"})

    assert "e2e" in str(asked.value)
    assert await GateJobRecords(AppRecords(service.db)).latest("udl", "F-1.1") is None


async def test_a_check_named_gate_is_refused_in_a_repos_settings(service: UDLService) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError) as raised:
        await service.call(
            "orch_set_repo",
            {
                "project": "udl",
                "name": "udl",
                "github": "yelrom0/udl",
                "account": "github:yelrom0",
                "checks": {"gate": ["true"]},
            },
        )

    assert "is taken" in str(raised.value)


async def test_an_agent_cannot_run_checks_on_another_agents_task(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    records = AppRecords(service.db)
    await AgentRecords(records).save_agent(
        Agent(name="other-agent", title="Other", runner="opencode", host="local")
    )
    tasks = TaskRecords(records)
    task = await tasks.task("udl", "F-1.1")
    assert task is not None
    await tasks.save_task(task.model_copy(update={"assignee": "other-agent"}))
    await set_checks(service, {"unit": ["true"]})

    with pytest.raises(NotAllowed, match=r"other-agent") as asked:
        await service.call("orch_run_checks", {"key": "F-1.1", "check": "unit"})

    assert "own task" in (asked.value.hint or "")


async def test_run_checks_refuses_uncommitted_work(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    await set_checks(service, {"unit": ["true"]})
    (worktree / "uncommitted.txt").write_text("not committed\n")

    with pytest.raises(NotAllowed, match=r"uncommitted"):
        await service.call("orch_run_checks", {"key": "F-1.1", "check": "unit"})


async def test_a_push_uses_a_passed_gate_for_the_same_head_and_base(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    counter = home / "count"
    await set_gate(service, counting_script(home, "gate", counter))
    ran = PushResult.model_validate(await service.call("orch_run_checks", {"key": "F-1.1"}))
    assert ran.job is not None
    job = await _ended(service, ran.job, (GateState.PASSED,))

    result = await pushed(service, key="F-1.1", title="It")

    assert result.gate is not None
    assert result.gate.exit_code == 0
    assert result.gate.ended_at == job.ended_at
    assert counter.read_text().splitlines() == ["ran"]


async def test_a_push_runs_the_gate_again_after_a_new_commit(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    counter = home / "count"
    await set_gate(service, counting_script(home, "gate", counter))
    ran = PushResult.model_validate(await service.call("orch_run_checks", {"key": "F-1.1"}))
    assert ran.job is not None
    await _ended(service, ran.job, (GateState.PASSED,))
    (worktree / "more.txt").write_text("more work\n")
    git("add", "more.txt", cwd=worktree)
    git("commit", "-m", "feat: more", cwd=worktree)

    result = await pushed(service, key="F-1.1", title="It")
    assert result.job is not None
    await _ended(service, result.job, (GateState.PASSED,))
    assert counter.read_text().splitlines() == ["ran", "ran"]


async def test_a_push_runs_the_gate_again_after_the_base_moved(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    counter = home / "count"
    await set_gate(service, counting_script(home, "gate", counter))
    ran = PushResult.model_validate(await service.call("orch_run_checks", {"key": "F-1.1"}))
    assert ran.job is not None
    await _ended(service, ran.job, (GateState.PASSED,))
    checkout = home / "checkout"
    (checkout / "base.txt").write_text("moved\n")
    git("add", "base.txt", cwd=checkout)
    git("commit", "-m", "base moved", cwd=checkout)
    git("push", "origin", "main", cwd=checkout)

    result = await pushed(service, key="F-1.1", title="It")
    assert result.job is not None
    await _ended(service, result.job, (GateState.PASSED,))
    assert counter.read_text().splitlines() == ["ran", "ran"]


async def test_a_push_runs_the_gate_again_when_the_passed_gate_was_on_another_host(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    counter = home / "count"
    await set_gate(service, counting_script(home, "gate", counter))
    head = git("rev-parse", "HEAD", cwd=worktree).strip()
    base = git("rev-parse", "origin/main", cwd=worktree).strip()
    now = datetime.now(UTC)
    await GateJobRecords(AppRecords(service.db)).save(
        _job(
            service,
            state=GateState.PASSED,
            host="other-host",
            sha=head,
            base=base,
            purpose=GatePurpose.CHECKS,
            check="gate",
            started_at=now,
            ended_at=now,
            exit_code=0,
            output="ok",
        )
    )

    result = await pushed(service, key="F-1.1", title="It")
    assert result.job is not None
    await _ended(service, result.job, (GateState.PASSED,))
    assert counter.read_text().splitlines() == ["ran"]


async def test_a_push_runs_the_gate_again_after_a_failed_run(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    counter = home / "count"
    await set_gate(service, counting_script(home, "gate", counter, code=1))
    failed = PushResult.model_validate(await service.call("orch_run_checks", {"key": "F-1.1"}))
    assert failed.job is not None
    await _ended(service, failed.job, (GateState.FAILED,))
    await set_gate(service, counting_script(home, "gate-ok", counter, code=0))

    result = await pushed(service, key="F-1.1", title="It")
    assert result.job is not None
    await _ended(service, result.job, (GateState.PASSED,))
    assert counter.read_text().splitlines() == ["ran", "ran"]


async def test_a_waiter_in_another_gate_jobs_keeps_the_run_alive(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gates_module, "POLL_SECONDS", 0.01)
    clock = FakeClock()
    records = GateJobRecords(AppRecords(service.db))
    job = _job(service, state=GateState.RUNNING, started_at=clock.now())
    await records.save(job)
    gates = _gates(service, clock=clock)
    waiter = asyncio.create_task(gates.wait(job.id, within=timedelta(minutes=5)))
    try:
        await asyncio.sleep(0.03)
        first = await records.job(job.id)
        assert first is not None
        assert first.waited_at == clock.now()
        await clock.advance(timedelta(seconds=30))
        await asyncio.sleep(0.05)
        touched = await records.job(job.id)
        assert touched is not None
        assert touched.waited_at == clock.now()
        assert reaper.due(touched, reaper.Measures(), clock.now() + timedelta(seconds=30)) is None
    finally:
        waiter.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiter
    left = await records.job(job.id)
    assert left is not None
    assert reaper.due(left, reaper.Measures(), clock.now() + timedelta(seconds=61)) == "left"


async def test_a_waiter_that_goes_away_ends_the_run_after_a_minute(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gates_module, "POLL_SECONDS", 0.01)
    clock = FakeClock()
    records = GateJobRecords(AppRecords(service.db))
    job = _job(service, state=GateState.RUNNING, started_at=clock.now())
    await records.save(job)
    gates = _gates(service, clock=clock)
    waiter = asyncio.create_task(gates.wait(job.id, within=timedelta(minutes=5)))
    await asyncio.sleep(0.03)
    waiter.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await waiter
    left = await records.job(job.id)
    assert left is not None
    assert left.waited_at == clock.now()
    assert reaper.due(left, reaper.Measures(), clock.now() + timedelta(seconds=59)) is None
    assert reaper.due(left, reaper.Measures(), clock.now() + timedelta(seconds=61)) == "left"


async def set_tests(service: UDLService, tests: dict[str, RepoTest]) -> None:
    repos = RepoRecords(AppRecords(service.db))
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    await repos.save_repo(repo.model_copy(update={"tests": tests}))


async def test_test_arguments_that_look_like_shell_arrive_as_plain_arguments(
    service: UDLService, worktree: Path, as_agent: None
) -> None:
    await set_tests(
        service,
        {"echo": RepoTest(argv=["sh", "-c", 'printf "%s\\n" "$@"', "sh"])},
    )
    sentinel = worktree / "sentinel"
    args = [f"; touch {sentinel}", "$(echo hi)", "line\nbreak"]
    result = PushResult.model_validate(
        await service.call("orch_run_test", {"key": "F-1.1", "test": "echo", "args": args})
    )
    assert result.state is GateState.PASSED
    assert result.gate is not None
    assert result.gate.output == "\n".join(args) + "\n"
    assert not sentinel.exists()


async def test_another_agent_cannot_run_a_test_on_another_agents_task(
    service: UDLService, worktree: Path
) -> None:
    await set_tests(service, {"true": RepoTest(argv=["true"])})
    token = current_principal.set(
        Principal(kind=PrincipalKind.AGENT, name="someone-else", role="implementer")
    )
    try:
        with pytest.raises(NotAllowed, match="not yours to test"):
            await service.call("orch_run_test", {"key": "F-1.1", "test": "true"})
    finally:
        current_principal.reset(token)


@pytest.mark.parametrize("role", ["guest", "viewer"])
async def test_a_guest_and_a_reader_cannot_run_a_test(
    service: UDLService, worktree: Path, role: str
) -> None:
    await set_tests(service, {"true": RepoTest(argv=["true"])})
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="someone", role=role))
    try:
        with pytest.raises(NotAllowed):
            await service.call("orch_run_test", {"key": "F-1.1", "test": "true"})
    finally:
        current_principal.reset(token)


async def test_the_reaper_reports_a_test_udl_did_not_start_without_ending_it(
    service: UDLService, worktree: Path, as_agent: None
) -> None:
    await set_tests(service, {"sleep": RepoTest(argv=["sleep", "60"], minutes=1)})
    process = await asyncio.create_subprocess_exec("sleep", "60", cwd=worktree)
    try:
        await asyncio.sleep(0.2)
        now = datetime.now(UTC) + timedelta(minutes=2)
        found = await reaper.unstarted(service, AppRecords(service.db), now)
        assert [one.pid for one in found] == [process.pid]
        assert found[0].command == "sleep 60"
        assert found[0].task == "F-1.1"
        assert found[0].age > timedelta(minutes=2)
        assert found[0].memory > 0
        assert f"pid {process.pid}" in found[0].describe()
        assert "left alone" in found[0].describe()
        assert process.returncode is None
    finally:
        process.kill()
        await process.wait()
