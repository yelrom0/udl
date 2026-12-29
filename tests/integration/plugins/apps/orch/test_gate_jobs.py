"""Gate jobs (63.1): the queue, the worker, its records, and the CLI path."""

# System Imports
import asyncio
import contextlib
import os
import shutil
import socket
import subprocess
import time
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Iterator,
    Mapping,
    Sequence,
)
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

# Package Imports
import pytest
from pydantic import BaseModel

# Local Imports
from support.clock import FakeClock
from support.engine import registry, settings
from support.gate_jobs import (
    books,
    emit,
    end,
    execute,
    forget,
    next_prompt,
    reap_changed,
    run_running,
    schedule,
    watch_tasks,
    what_changed,
)
from support.git import git
from support.orch import roomy_health
from udl.core.operations import Operation, OperationHints
from udl.core.service import UDLService
from udl.errors import GateCapped, NotAllowed
from udl.hosts import Host
from udl.hosts.shell import HostShell, ResourceLimits
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.apps.base import AppContext, AppEvents, AppPlugin, AppRecords, AppSettings
from udl.plugins.apps.orch import gate_jobs as gates_module
from udl.plugins.apps.orch import job_tmp, reaper, workspace
from udl.plugins.apps.orch.agents import SessionState
from udl.plugins.apps.orch.dispatcher import Dispatcher, Telling
from udl.plugins.apps.orch.gate_jobs import GateJobs
from udl.plugins.apps.orch.guard_runs import GuardResult, GuardState, StepNotRun
from udl.plugins.apps.orch.models import (
    BLOCKED,
    CANCELLED,
    IN_PROGRESS,
    GateInfo,
    GatePurpose,
    GateRun,
    Gates,
    GateState,
    Guard,
    PushResult,
    Role,
    State,
    StopGateRequest,
    TaskInfo,
    WaitKind,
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
    FoundTestRecords,
    GateJob,
    GateJobRecords,
    Project,
    ProjectRecords,
    Repo,
    RepoRecords,
    SessionRecords,
    Task,
    TaskRecords,
)
from udl.plugins.apps.orch.settings import OrchSettings
from udl.plugins.apps.orch.workspace import prepare
from udl.plugins.registry import APPS, PluginRegistry
from udl.plugins.runners.base import SessionRef
from udl.process import CancelToken, ProcessResult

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
        self.opened: list[dict[str, object]] = []

    @classmethod
    def operations(cls) -> list[Operation]:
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
        await roomy_health(running)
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
                guards={"gate": Guard(command=["true"])},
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


async def pushed(service: UDLService, **request: object) -> PushResult:
    answer = await service.call("orch_push", request)
    assert isinstance(answer, PushResult)
    return answer


async def _submitted(
    gates: GateJobs,
    service: UDLService,
    *,
    title: str = "It",
    body: str = "",
    sha: str | None = None,
) -> GateJob:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    check = await workspace.check_push(
        found, repo=repo, shell=await service.hosts.shell("local"), records=AppRecords(service.db)
    )
    return await gates.submit(
        project="udl",
        task="F-1.1",
        agent=AGENT,
        host="local",
        purpose=GatePurpose.PUSH,
        check="gate",
        sha=check.sha if sha is None else sha,
        origin_sha=check.origin_sha,
        title=title,
        body=body,
    )


async def set_gate(service: UDLService, gate: list[str]) -> None:
    repos = RepoRecords(AppRecords(service.db))
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    guards = dict(repo.guards)
    existing = guards.get("gate")
    guards["gate"] = (
        existing.model_copy(update={"command": gate})
        if isinstance(existing, Guard)
        else Guard(command=gate, title="gate", on="push")
    )
    await repos.save_repo(repo.model_copy(update={"guards": guards}))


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


async def _ended(service: UDLService, job_id: UUID, states: tuple[GateState, ...]) -> GateJob:
    records = GateJobRecords(AppRecords(service.db))
    last: GateJob | None = None
    for _ in range(400):
        last = await records.job(job_id)
        if last is not None and last.state in states:
            return last
        await asyncio.sleep(0.02)
    raise AssertionError(f"the gate job did not reach {states}: {last}")


async def _gone(path: Path) -> None:
    """Wait until `path` is gone (the worker removes a job's folder just after its state)."""
    deadline = time.monotonic() + 8
    while path.exists():  # noqa: ASYNC240
        if time.monotonic() >= deadline:
            held = sorted(one.name for one in path.iterdir()) if path.is_dir() else []  # noqa: ASYNC240
            raise AssertionError(f"{path} is still there; it holds: {held}")
        await asyncio.sleep(0.02)


def _gates(
    service: UDLService,
    *,
    clock: FakeClock | None = None,
    settings_: OrchSettings | None = None,
    repo_of: Callable[[Task], Awaitable[Repo]] | None = None,
    held: Callable[[str], Awaitable[bool]] | None = None,
    events: AppEvents | None = None,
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


def _job(
    service: UDLService,
    *,
    state: GateState = GateState.WAITING,
    job_id: UUID | None = None,
    project: str = "udl",
    task: str = "F-1.1",
    agent: str = AGENT,
    host: str = "local",
    sha: str = "a" * 40,
    origin_sha: str = "b" * 40,
    queued_at: datetime | None = None,
    started_at: datetime | None = None,
    base: str = "",
    purpose: GatePurpose = GatePurpose.PUSH,
    check: str = "gate",
    ended_at: datetime | None = None,
    exit_code: int | None = None,
    output: str = "",
) -> GateJob:
    now = datetime.now(UTC)
    return GateJob(
        id=uuid4() if job_id is None else job_id,
        project=project,
        task=task,
        agent=agent,
        host=host,
        purpose=purpose,
        check=check,
        sha=sha,
        origin_sha=origin_sha,
        base=base,
        state=state,
        title="It",
        body="",
        queued_at=now if queued_at is None else queued_at,
        started_at=started_at,
        ended_at=ended_at,
        exit_code=exit_code,
        output=output,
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
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    other = Orch(app.settings, clock=service.clock, records=AppRecords(service.db))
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
    one, two = await asyncio.gather(_submitted(gates, service), _submitted(gates, service))
    assert one.id == two.id
    assert books(gates)[0][0] == {}
    assert books(gates)[0][1] == {}


async def test_submit_updates_an_existing_waiting_job_and_retries_an_ended_head(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    first = await _submitted(gates, service)
    again = await _submitted(gates, service, title="New title", body="new body")
    assert again.id == first.id
    assert again.title == "New title"
    assert again.body == "new body"
    assert again.origin_sha == first.origin_sha
    await gates.stop(first.id, "done")
    retried = await _submitted(gates, service)
    assert retried.id != first.id
    assert retried.state is GateState.WAITING
    assert retried.sha == first.sha


async def test_submit_returns_the_job_that_ends_while_it_is_being_swapped(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    first = await _submitted(gates, service)
    original = AppRecords.swap
    swapped = {"n": 0}

    async def swap(records: AppRecords, before: GateJob, after: GateJob) -> bool:
        if swapped["n"] == 0 and before.id == first.id and before.state is GateState.WAITING:
            swapped["n"] += 1
            await records.save(
                first.model_copy(
                    update={"state": GateState.FAILED, "why": "it ended during the call"}
                )
            )
            return False
        return await original(records, before, after)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(AppRecords, "swap", swap)
    try:
        ended = await _submitted(gates, service, title="New title")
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
        await gates.stop(waiting.id, "stopped")

    stopper = asyncio.create_task(stop_later())
    async with asyncio.timeout(5):
        found = await gates.wait(waiting.id, within=timedelta(seconds=0.5))
    await stopper
    assert found is not None
    assert found.state is GateState.STOPPED
    assert asyncio.get_running_loop().time() - started >= 0.12

    # A waiting job's limit runs from the call itself.
    still_waiting = _job(service, state=GateState.WAITING)
    await GateJobRecords(AppRecords(service.db)).save(still_waiting)
    began_wait = asyncio.get_running_loop().time()
    async with asyncio.timeout(5):
        unanswered = await gates.wait(still_waiting.id, within=timedelta(seconds=0.05))
    assert unanswered is not None
    assert unanswered.state is GateState.WAITING
    assert asyncio.get_running_loop().time() - began_wait < 0.5

    running = _job(
        service,
        state=GateState.RUNNING,
        queued_at=now - timedelta(minutes=10),
        started_at=now - timedelta(seconds=5),
    )
    await GateJobRecords(AppRecords(service.db)).save(running)
    began = asyncio.get_running_loop().time()
    async with asyncio.timeout(5):
        expired = await gates.wait(running.id, within=timedelta(seconds=1))
    assert expired is not None
    assert expired.state is GateState.RUNNING
    assert asyncio.get_running_loop().time() - began < 0.5


async def test_wait_times_out_and_answers_missing_jobs(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    async with asyncio.timeout(5):
        assert await gates.wait(uuid4(), within=timedelta(seconds=0.05)) is None
    job = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC) - timedelta(seconds=10),
    )
    await GateJobRecords(AppRecords(service.db)).save(job)
    async with asyncio.timeout(5):
        found = await gates.wait(job.id, within=timedelta(seconds=0.05))
    assert found is not None
    assert found.id == job.id

    # Two waiters on one event, both finish and clean up the waiter table.
    waiting = _job(service)
    await GateJobRecords(AppRecords(service.db)).save(waiting)

    async def stop_later() -> None:
        await asyncio.sleep(0.05)
        await gates.stop(waiting.id, "stop")

    stopper = asyncio.create_task(stop_later())
    async with asyncio.timeout(5):
        one, two = await asyncio.gather(
            gates.wait(waiting.id, within=timedelta(seconds=2)),
            gates.wait(waiting.id, within=timedelta(seconds=2)),
        )
    await stopper
    assert one is not None
    assert two is not None
    assert books(gates)[1][0] == {}
    assert books(gates)[1][1] == {}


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
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gates = _gates(service)
    first = await _submitted(gates, service)
    second = await _submitted(gates, service, sha="c" * 40)
    assert second.id != first.id
    old = await GateJobRecords(AppRecords(service.db)).job(first.id)
    assert old is not None
    assert old.state is GateState.STOPPED

    # A second active job appears as the new one is saved: the older wins, the new is stopped.
    older = _job(service, sha="d" * 40, queued_at=datetime.now(UTC) - timedelta(minutes=5))
    await GateJobRecords(AppRecords(service.db)).save(older)
    original = GateJobRecords.active_jobs
    calls = {"n": 0}

    async def active_jobs(store: GateJobRecords, *, project: str, task: str) -> list[GateJob]:
        calls["n"] += 1
        if calls["n"] == 1:
            return [older, second]
        return await original(store, project=project, task=task)

    monkeypatch.setattr(GateJobRecords, "active_jobs", active_jobs)
    third = await _submitted(gates, service, sha="e" * 40)
    assert third.id == older.id


async def test_a_stop_that_cannot_end_the_unit_says_so_in_the_job_s_output(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gates = _gates(service)
    job = _job(service, state=GateState.RUNNING, started_at=datetime.now(UTC))
    records = GateJobRecords(AppRecords(service.db))
    await records.save(job)
    said = "the run was not ended: its unit is no longer the same"

    async def not_ended(*args: object, **kwargs: object) -> str:
        return said

    monkeypatch.setattr(workspace, "stop_gate_unit", not_ended)
    stopped = await gates.stop(job.id, "stopped by a person")
    assert stopped is not None
    assert stopped.state is GateState.STOPPED
    assert said in stopped.output


async def test_stopping_a_missing_task_and_a_bad_unit_is_safe(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gates = _gates(service)
    job = _job(service, task="missing", started_at=datetime.now(UTC))
    job2 = _job(service, started_at=datetime.now(UTC))
    records = GateJobRecords(AppRecords(service.db))
    await records.save(job)
    await records.save(job2)
    await gates.stop(job.id, "stop missing task")

    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("cannot stop")

    monkeypatch.setattr(workspace, "stop_gate_unit", broken)
    await gates.stop(job2.id, "stop with broken unit")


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
    await schedule(held)
    assert books(held)[2][0] == {}

    async def boom(host: str) -> bool:
        raise RuntimeError("held?")

    broken = _gates(service, held=boom)
    await schedule(broken)
    assert len(books(broken)[2][0]) == 1
    # A second schedule while the first task is in the table does not start it twice.
    await schedule(broken)
    assert len(books(broken)[2][0]) == 1
    for task in books(broken)[2][0].values():
        task.cancel()
    await asyncio.gather(*books(broken)[2][0].values(), return_exceptions=True)
    # One slot, two waiting jobs: only one runs.
    one_slot = _gates(service, settings_=OrchSettings(gates_per_host=1))
    await schedule(one_slot)
    assert len(books(one_slot)[2][0]) == 1
    for task in books(one_slot)[2][0].values():
        task.cancel()
    await asyncio.gather(*books(one_slot)[2][0].values(), return_exceptions=True)
    # Two slots: both run.
    two_slots = _gates(service, settings_=OrchSettings(gates_per_host=2))
    await schedule(two_slots)
    assert len(books(two_slots)[2][0]) == 2
    for task in books(two_slots)[2][0].values():
        task.cancel()
    await asyncio.gather(*books(two_slots)[2][0].values(), return_exceptions=True)


async def test_reap_stops_missing_and_moved_tasks(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    records = GateJobRecords(AppRecords(service.db))
    missing = _job(service, task="missing")
    moved = _job(service, agent="someone-else")
    await records.save(missing)
    await records.save(moved)
    gates = _gates(service)
    assert await reap_changed(gates) is True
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
    books(gates)[2][0][job_id] = other
    forget(gates, job_id, asyncio.create_task(asyncio.sleep(0)))
    assert job_id in books(gates)[2][0]
    await other
    forget(gates, job_id, other)
    assert job_id not in books(gates)[2][0]
    await watch_tasks(gates)


async def test_watch_tasks_wakes_on_task_change_and_survives_a_broken_bus(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    class Events:
        def __init__(self, *, broken: bool = False) -> None:
            self.broken = broken

        def subscribe(self, pattern: str) -> object:
            @contextlib.asynccontextmanager
            async def made() -> AsyncGenerator[object]:
                if self.broken:
                    raise RuntimeError("bus down")

                async def items() -> AsyncIterator[str]:
                    yield "changed"

                yield items()

            return made()

    events = AppEvents(service.bus, "orch", Orch.event_types())
    gates = _gates(service, events=events)
    gate = asyncio.create_task(watch_tasks(gates))
    await asyncio.sleep(0.05)
    gate.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await gate

    broken = _gates(service, events=Events(broken=True))  # pyright: ignore[reportArgumentType]
    await watch_tasks(broken)

    class WakingEvents(Events):
        def subscribe(self, pattern: str) -> object:
            @contextlib.asynccontextmanager
            async def made() -> AsyncGenerator[object]:
                async def items() -> AsyncIterator[str]:
                    await asyncio.sleep(0)
                    yield "changed"
                    await asyncio.sleep(60)

                yield items()

            return made()

    waking = _gates(service, events=WakingEvents())  # pyright: ignore[reportArgumentType]
    watch = asyncio.create_task(watch_tasks(waking))
    await asyncio.sleep(0.05)
    watch.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await watch


async def test_run_retries_a_broken_recover_and_scheduling(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gates_module, "POLL_SECONDS", 0.01)
    gates = _gates(service)
    calls = {"recover": 0, "reap": 0}
    retried = asyncio.Event()
    original_recover = gates.recover

    def count(name: str) -> int:
        calls[name] += 1
        if calls["recover"] >= 2 and calls["reap"] >= 1:
            retried.set()
        return calls[name]

    async def original_reap() -> bool:
        return await reap_changed(gates)

    async def recover() -> None:
        if count("recover") == 1:
            raise RuntimeError("db down")
        await original_recover()

    async def reap() -> bool:
        if count("reap") == 1:
            raise RuntimeError("db down")
        return await original_reap()

    monkeypatch.setattr(gates, "recover", recover)
    monkeypatch.setattr(gates, "_reap_changed", reap)
    stop = asyncio.Event()
    running = asyncio.create_task(gates.run(stop))
    await asyncio.wait_for(retried.wait(), timeout=5)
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
    assert queued.job not in books(app.gate_jobs)[2][0]
    job = await _ended(service, queued.job, (GateState.STOPPED,))
    assert job.why == "cli stop"


async def test_a_gate_that_passes_then_finishes_push_uses_the_tested_commit(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: pytest.MonkeyPatch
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

    async def problem(task: Task, *, shell: HostShell, sha: str) -> str:
        calls["n"] += 1
        said = await original(task, shell=shell, sha=sha)
        if calls["n"] == 2:
            (worktree / "later.txt").write_text("a commit after the check\n")
            git("add", "later.txt", cwd=worktree)
            git("commit", "-m", "later", cwd=worktree)
        return said

    monkeypatch.setattr(workspace, "worktree_problem", problem)
    await execute(gates, job)
    ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert ended is not None
    assert ended.state is GateState.PASSED
    assert git("rev-parse", check.branch, cwd=home / "origin.git") == check.sha
    assert git("rev-parse", "HEAD", cwd=worktree) != check.sha


async def test_stopping_a_job_from_the_cli_without_serving_publishes_ended(
    service: UDLService,
) -> None:
    waiting = _job(service)
    await GateJobRecords(AppRecords(service.db)).save(waiting)
    cli = Orch(OrchSettings(), clock=service.clock, records=AppRecords(service.db))
    cli.service = service
    token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
    try:
        stopped = await cli.stop_gate(StopGateRequest(job=waiting.id, reason="not now"))
        listed = await service.call("list_events", {"type": "orch.gate.*"})
    finally:
        current_principal.reset(token)
    assert stopped.state is GateState.STOPPED
    kinds = [one.type for one in getattr(listed, "events", [])]
    assert "orch.gate.ended" in kinds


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
    assert job.exit_code == 3
    info = await service.call("orch_get_gate", {"job": str(job.id)})
    assert secret not in getattr(info, "output", "")
    # A masked stop reason in the CLI branch too.
    cli = Orch(OrchSettings(), clock=service.clock, records=AppRecords(service.db))
    cli.service = service
    waiting = _job(service)
    await GateJobRecords(AppRecords(service.db)).save(waiting)
    token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
    try:
        stopped = await cli.stop_gate(StopGateRequest(job=waiting.id, reason=f"it was {secret}"))
    finally:
        current_principal.reset(token)
    assert secret not in stopped.why
    assert "***" in stopped.why


async def test_worker_errors_become_failed_jobs_and_event_failures_are_safe(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _job(service, sha="a" * 40, origin_sha="b" * 40)
    await GateJobRecords(AppRecords(service.db)).save(job)

    async def refused(task: Task) -> Repo:
        raise NotAllowed("no repo for you")

    gates = _gates(service, repo_of=refused)
    await execute(gates, job)
    found = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert found is not None
    assert found.state is GateState.FAILED
    assert "no repo for you" in found.why

    # An unexpected exception is caught and the job failed.
    async def boom(task: Task) -> Repo:
        raise ValueError("unexpected")

    boom_gates = _gates(service, repo_of=boom)
    job2 = _job(service, sha="c" * 40, origin_sha="d" * 40)
    await GateJobRecords(AppRecords(service.db)).save(job2)
    await execute(boom_gates, job2)
    found2 = await GateJobRecords(AppRecords(service.db)).job(job2.id)
    assert found2 is not None
    assert found2.state is GateState.FAILED
    assert "ValueError" in found2.why

    # Emitting an event that fails does not fail the job.
    class BadEvents:
        async def emit(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("event bus down")

    bad = _gates(service, events=BadEvents())  # pyright: ignore[reportArgumentType]
    await emit(bad, job)
    await emit(bad, job, ended=True)
    await emit(_gates(service), job)
    await emit(_gates(service), job, ended=True)


async def test_execute_handles_missing_job_and_unswappable_job(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gates = _gates(service)
    missing = _job(service)
    await execute(gates, missing)
    job = _job(service)
    await GateJobRecords(AppRecords(service.db)).save(job)

    async def never(*args: object, **kwargs: object) -> bool:
        return False

    monkeypatch.setattr(AppRecords, "swap", never)
    await execute(gates, job)
    found = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert found is not None
    assert found.state is GateState.WAITING
    monkeypatch.undo()


async def test_end_handles_a_missing_record_and_swap_races(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gates = _gates(service)
    job = _job(service)
    await GateJobRecords(AppRecords(service.db)).save(job)
    # A record already ended is left as it is.
    stopped = await end(gates, job, state=GateState.STOPPED, why="first")
    again = await end(gates, job, state=GateState.FAILED, why="second")
    assert stopped.state is GateState.STOPPED
    assert again.state is GateState.STOPPED
    # Swap fails, then fresh record is gone.
    job2 = _job(service)
    records = AppRecords(service.db)
    await GateJobRecords(records).save(job2)

    async def gone(store: AppRecords, old: GateJob, new: GateJob) -> bool:
        await store.delete(GateJob, job2.id)
        return False

    monkeypatch.setattr(AppRecords, "swap", gone)
    ended = await end(gates, job2, state=GateState.PASSED)
    assert ended.state is GateState.PASSED
    # Swap fails, fresh record ended by someone else.
    job3 = _job(service)
    await GateJobRecords(records).save(job3)

    async def ended_elsewhere(store: AppRecords, old: GateJob, new: GateJob) -> bool:
        await store.save(old.model_copy(update={"state": GateState.STOPPED, "why": "someone else"}))
        return False

    monkeypatch.setattr(AppRecords, "swap", ended_elsewhere)
    ended3 = await end(gates, job3, state=GateState.PASSED)
    assert ended3.state is GateState.STOPPED
    # Swap keeps failing while the record is still active.
    job4 = _job(service)
    await GateJobRecords(records).save(job4)

    async def never(store: AppRecords, old: GateJob, new: GateJob) -> bool:
        return False

    monkeypatch.setattr(AppRecords, "swap", never)
    ended4 = await end(gates, job4, state=GateState.PASSED)
    assert ended4.state is GateState.WAITING
    # Missing record.
    job5 = _job(service)
    monkeypatch.undo()
    ended5 = await end(gates, job5, state=GateState.PASSED)
    assert ended5.id == job5.id


async def test_a_job_that_is_stopped_right_after_its_gate_does_not_push(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gates = _gates(service)
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    check = await workspace.check_push(
        found, repo=repo, shell=await service.hosts.shell("local"), records=AppRecords(service.db)
    )
    saved_job = _job(service, sha=check.sha, origin_sha=check.origin_sha)
    await GateJobRecords(AppRecords(service.db)).save(saved_job)
    original = workspace.run_gate

    async def stopped_after(
        task: Task,
        *,
        repo: workspace.RepoLike,
        host: Host,
        shell: HostShell,
        service: UDLService,
        within: timedelta,
        memory: int | None = None,
        cleanup: Sequence[str] | None = None,
        slots: int = 1,
        unit: str | None = None,
        holder: str | None = None,
        lane: workspace.GateLane | None = None,
        argv: Sequence[str] | None = None,
        job: GateJob | None = None,
        job_provider: Callable[[], Awaitable[GateJob | None]] | None = None,
        on_invocation: Callable[[str], Awaitable[None]] | None = None,
        tmp_dir: str | None = None,
        env: Mapping[str, str] | None = None,
        run_in: str = "host",
        image: str | None = None,
        sha: str | None = None,
        network: str = "open",
        containerfile: str | None = None,
        services: Mapping[str, object] | None = None,
    ) -> GateRun:
        result = await original(
            task,
            repo=repo,
            host=host,
            shell=shell,
            service=service,
            within=within,
            memory=memory,
            cleanup=cleanup,
            slots=slots,
            unit=unit,
            holder=holder,
            lane=lane,
            argv=argv,
            job=job,
            job_provider=job_provider,
            on_invocation=on_invocation,
            tmp_dir=tmp_dir,
            env=env,
        )
        current = await GateJobRecords(AppRecords(service.db)).job(saved_job.id)
        assert current is not None
        await AppRecords(service.db).swap(
            current,
            current.model_copy(update={"state": GateState.STOPPED, "why": "stopped"}),
        )
        return result

    monkeypatch.setattr(workspace, "run_gate", stopped_after)
    await execute(gates, saved_job)
    ended = await GateJobRecords(AppRecords(service.db)).job(saved_job.id)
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
    await execute(gates, wrong)
    ended_wrong = await GateJobRecords(AppRecords(service.db)).job(wrong.id)
    assert ended_wrong is not None
    assert ended_wrong.state is GateState.VOID
    job = _job(service, task="missing", state=GateState.RUNNING, started_at=datetime.now(UTC))
    await GateJobRecords(AppRecords(service.db)).save(job)
    lane = workspace.GateLane(service.db, host="local", holder="x", clock=service.clock, slots=1)
    await run_running(gates, job, lane, timedelta(minutes=1))
    found = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert found is not None
    assert found.state is GateState.VOID

    # Worker shutdown cancels a running task and waits for it.
    stop = asyncio.Event()
    running = asyncio.create_task(gates.run(stop))
    await asyncio.sleep(0.05)
    sleeper = asyncio.create_task(asyncio.sleep(60))
    books(gates)[2][0][uuid4()] = sleeper
    stop.set()
    await asyncio.wait_for(running, timeout=5)
    assert sleeper.cancelled()


async def test_two_jobs_on_one_slot_run_in_turn_and_on_two_together(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = GateJobRecords(AppRecords(service.db))
    first = _job(service, queued_at=datetime.now(UTC) - timedelta(seconds=2))
    second = _job(service, queued_at=datetime.now(UTC))
    await records.save(first)
    await records.save(second)
    started: list[UUID] = []
    releases: dict[UUID, asyncio.Event] = {}

    async def hold(job: GateJob) -> None:
        started.append(job.id)
        releases[job.id] = asyncio.Event()
        await releases[job.id].wait()

    one = _gates(service, settings_=OrchSettings(gates_per_host=1))
    monkeypatch.setattr(one, "_execute", hold)
    await schedule(one)
    await asyncio.sleep(0)
    assert started == [first.id]
    releases[first.id].set()
    await asyncio.gather(*list(books(one)[2][0].values()))
    stored = await records.job(first.id)
    assert stored is not None
    await records.save(stored.model_copy(update={"state": GateState.PASSED}))
    books(one)[2][0].clear()
    books(one)[2][1].clear()
    await schedule(one)
    await asyncio.sleep(0)
    assert started == [first.id, second.id]
    releases[second.id].set()
    await asyncio.gather(*list(books(one)[2][0].values()))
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
    monkeypatch.setattr(two, "_execute", hold)
    await schedule(two)
    await asyncio.sleep(0)
    assert set(started) == {third.id, fourth.id}
    for release in releases.values():
        release.set()
    await asyncio.gather(*list(books(two)[2][0].values()))


async def test_a_host_that_cannot_be_reached_fails_the_job(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    gates = _gates(service)
    job = _job(service, host="nowhere", sha="a" * 40, origin_sha="b" * 40)
    await GateJobRecords(AppRecords(service.db)).save(job)
    await execute(gates, job)
    ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert ended is not None
    assert ended.state is GateState.FAILED
    assert "No host called 'nowhere'" in ended.why


class _CappedShell:
    """The local shell, with the gate's ending scripted for a time or memory cap."""

    def __init__(self, shell: HostShell, mode: str) -> None:
        self._shell = shell
        self.host = shell.host
        self.mode = mode

    async def run(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
        within: timedelta | None = None,
        cancel: CancelToken | None = None,
        check: bool = True,
        tail: bool = False,
        limits: ResourceLimits | None = None,
        unit: str | None = None,
    ) -> ProcessResult:
        if list(argv) == ["systemd-run", "--user", "--scope", "-q", "true"]:
            return ProcessResult(returncode=127, stdout="", stderr="")
        if limits is not None:
            if self.mode == "timeout":
                raise TimeoutError
            return ProcessResult(
                returncode=137, stdout="", stderr="", limits="enforced", oom=self.mode == "memory"
            )
        return await self._shell.run(
            argv,
            cwd=cwd,
            env=env,
            secret_env=secret_env,
            stdin=stdin,
            within=within,
            cancel=cancel,
            check=check,
            tail=tail,
            limits=limits,
            unit=unit,
        )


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
    await execute(gates, job)
    ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert ended is not None
    assert ended.state is GateState.FAILED
    assert "not installed" in ended.why


async def test_time_and_memory_caps_fail_the_job_with_their_words(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: pytest.MonkeyPatch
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

        def capped(name: str, m: str = mode) -> object:
            return _shell(real_shell, m)

        monkeypatch.setattr(service.hosts, "shell", capped)
        await execute(gates, job)
        ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
        assert ended is not None
        assert ended.state is GateState.FAILED
        assert words in ended.output


async def _shell(real: HostShell, mode: str) -> _CappedShell:
    return _CappedShell(real, mode)


async def test_a_test_job_over_its_memory_cap_stops_with_memory(
    service: UDLService, worktree: Path, home: Path, as_agent: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    repos = RepoRecords(AppRecords(service.db))
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    await repos.save_repo(
        repo.model_copy(update={"tests": {"unit": RepoTest(argv=["true"], minutes=1)}})
    )
    real_shell = await service.hosts.shell("local")

    async def fake_shell(name: str) -> _CappedShell:
        return await _shell(real_shell, "memory")

    monkeypatch.setattr(service.hosts, "shell", fake_shell)
    gates = _gates(service, settings_=OrchSettings(gate_memory=1024, gate_minutes=1))
    job = _job(service, purpose=GatePurpose.TEST, check="unit")
    await GateJobRecords(AppRecords(service.db)).save(job)
    await execute(gates, job)
    ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert ended is not None
    assert ended.state is GateState.STOPPED
    assert ended.why == "memory"
    assert "stopped: memory" in ended.output


@pytest.mark.parametrize(("state", "role"), [(CANCELLED, "cancel"), (BLOCKED, "block")])
async def test_a_cancelled_or_blocked_task_stops_its_job(
    service: UDLService, worktree: Path, home: Path, as_agent: None, state: State, role: Role
) -> None:
    tasks = TaskRecords(AppRecords(service.db))
    task = await tasks.task("udl", "F-1.1")
    assert task is not None
    await tasks.move(task, state, by=Who(kind="system", role=role))
    job = _job(service)
    await GateJobRecords(AppRecords(service.db)).save(job)
    gates = _gates(service)
    await reap_changed(gates)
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

        answer_text: str | None = None

        async def _answers(self, task: Task, session: AgentSession, telling: Telling) -> str:
            if self.answer_text is not None:
                return self.answer_text
            return await Dispatcher._answers(self, task, session, telling)

        async def _what_changed(
            self, task: Task, session: AgentSession, telling: Telling
        ) -> tuple[str | None, AgentSession, WaitKind | None, bool]:
            return await super()._what_changed(task, session, telling)

    fake: FakeDispatcher = FakeDispatcher()
    active = _job(service, state=GateState.RUNNING, started_at=datetime.now(UTC))
    active = await GateJobRecords(records).save(active)
    said, _session, waiting, _new = await what_changed(fake, task, session, Telling())
    assert said is None
    assert waiting == "tests"
    prompt, _session, kind, waiting = await next_prompt(fake, task, session, Telling())
    assert prompt is None
    assert kind == "waiting"
    assert waiting == "tests"

    fake.answer_text = "Your question was answered: yes"
    prompt, _session, kind, waiting = await next_prompt(fake, task, session, Telling())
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
    said, _session, waiting, _new = await what_changed(fake, task, session, telling)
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
    guards = {
        name: guard
        for name, guard in repo.guards.items()
        if isinstance(guard, Guard) and guard.on != "request"
    }
    for name, command in checks.items():
        guards[name] = Guard(command=command, title=name, on="request")
    await repos.save_repo(repo.model_copy(update={"guards": guards}))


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


async def test_a_passing_gate_gets_a_temporary_folder_of_its_own_and_removes_it(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    seen = home / "tmpdir"
    script = home / "tmp.sh"
    script.write_text(f'printf "%s\\n" "$TMPDIR" > {seen}\nexit 0\n')
    await set_gate(service, ["sh", str(script)])

    result = PushResult.model_validate(await service.call("orch_run_checks", {"key": "F-1.1"}))
    assert result.job is not None
    await _ended(service, result.job, (GateState.PASSED,))

    path = Path(seen.read_text().strip())
    cache = Path(os.environ["XDG_CACHE_HOME"])
    assert path.is_relative_to(cache / "udl" / "jobs")
    assert result.job.hex[:8] in path.name
    await _gone(path)


async def test_a_folder_removed_a_moment_after_the_state_is_waited_for(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    serving: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = home / "tmpdir"
    script = home / "tmp-slow-remove.sh"
    script.write_text(f'printf "%s\\n" "$TMPDIR" > {seen}\nexit 0\n')
    await set_gate(service, ["sh", str(script)])
    original = job_tmp.remove
    release = asyncio.Event()

    async def slow(shell: HostShell, path: str, job_id: UUID | None = None) -> bool:
        await release.wait()
        return await original(shell, path, job_id)

    monkeypatch.setattr(job_tmp, "remove", slow)
    result = PushResult.model_validate(await service.call("orch_run_checks", {"key": "F-1.1"}))
    assert result.job is not None
    await _ended(service, result.job, (GateState.PASSED,))
    path = Path(seen.read_text().strip())
    assert path.exists()  # noqa: ASYNC240
    release.set()
    await _gone(path)


async def test_a_jobs_tmpdir_is_outside_the_worktree(
    service: UDLService, worktree: Path, home: Path
) -> None:
    shell = await service.hosts.shell("local")
    now = datetime.now(UTC)
    path = await job_tmp.create(
        shell,
        job_id=uuid4(),
        project="udl",
        task="F-1.1",
        now=now,
        same_task_cleanup=False,
    )
    found = await shell.run(["git", "rev-parse", "--show-toplevel"], cwd=path, check=False)
    assert found.returncode != 0
    assert found.stdout.strip() == ""
    nested = Path(path) / "pytest-0"
    nested.mkdir(parents=True)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind(str(nested / "socket"))
    finally:
        sock.close()
    assert (nested / "socket").exists()


async def test_a_queued_job_does_not_remove_a_running_inline_gates_folder(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    shell = await service.hosts.shell("local")
    inline_id = uuid4()
    inline_path = await job_tmp.create(
        shell,
        job_id=inline_id,
        project="udl",
        task="F-1.1",
        now=datetime.now(UTC),
        same_task_cleanup=False,
    )
    script = home / "tmp-inline.sh"
    script.write_text("exit 0\n")
    await set_tests(service, {"quick": RepoTest(argv=["sh", str(script)], minutes=1)})
    job = _job(service, purpose=GatePurpose.TEST, check="quick")
    await GateJobRecords(AppRecords(service.db)).save(job)
    gates = _gates(service)
    await execute(gates, job)
    final = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert final is not None
    assert final.state is GateState.PASSED
    assert Path(inline_path).exists()  # noqa: ASYNC240


async def test_a_gate_job_fails_with_the_reason_when_its_folder_cannot_be_made(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    serving: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = home / "tmp-refuse.sh"
    script.write_text("exit 0\n")
    await set_tests(service, {"quick": RepoTest(argv=["sh", str(script)], minutes=1)})
    job = _job(service, purpose=GatePurpose.TEST, check="quick")
    await GateJobRecords(AppRecords(service.db)).save(job)
    gates = _gates(service)

    async def refuse(*args: object, **kwargs: object) -> str:
        raise NotAllowed("the job's cache folder is a symbolic link")

    monkeypatch.setattr(job_tmp, "create", refuse)
    await execute(gates, job)
    final = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert final is not None
    assert final.state is GateState.FAILED
    assert "symbolic link" in final.why


async def test_a_failing_folder_removal_does_not_hide_a_gate_jobs_result(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    serving: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = home / "tmp-boom.sh"
    script.write_text("exit 0\n")
    await set_tests(service, {"quick": RepoTest(argv=["sh", str(script)], minutes=1)})
    job = _job(service, purpose=GatePurpose.TEST, check="quick")
    await GateJobRecords(AppRecords(service.db)).save(job)
    gates = _gates(service)

    async def boom(*args: object, **kwargs: object) -> bool:
        raise RuntimeError("ssh went away")

    monkeypatch.setattr(job_tmp, "remove", boom)
    await execute(gates, job)
    final = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert final is not None
    assert final.state is GateState.PASSED


async def test_a_failing_gate_keeps_its_folder_until_the_next_job_of_the_task(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    seen = home / "tmpdir"
    script = home / "tmp-fail.sh"
    script.write_text(f'printf "%s\\n" "$TMPDIR" > {seen}\nexit 1\n')
    await set_gate(service, ["sh", str(script)])
    failed = PushResult.model_validate(await service.call("orch_run_checks", {"key": "F-1.1"}))
    assert failed.job is not None
    await _ended(service, failed.job, (GateState.FAILED,))
    old = Path(seen.read_text().strip())
    assert old.exists()  # noqa: ASYNC240

    seen2 = home / "tmpdir2"
    script2 = home / "tmp-ok.sh"
    script2.write_text(f'printf "%s\\n" "$TMPDIR" > {seen2}\nexit 0\n')
    await set_gate(service, ["sh", str(script2)])
    passed = PushResult.model_validate(await service.call("orch_run_checks", {"key": "F-1.1"}))
    assert passed.job is not None
    await _ended(service, passed.job, (GateState.PASSED,))
    assert not old.exists()  # noqa: ASYNC240
    new = Path(seen2.read_text().strip())
    assert new != old
    await _gone(new)


async def test_a_gate_that_sets_its_own_tmpdir_keeps_it(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    own = home / "own-tmp"
    own.mkdir()
    seen = home / "tmpdir"
    script = home / "tmp-own.sh"
    script.write_text(f'TMPDIR="{own}"\nprintf "%s\\n" "$TMPDIR" > {seen}\nexit 0\n')
    await set_gate(service, ["sh", str(script)])

    result = PushResult.model_validate(await service.call("orch_run_checks", {"key": "F-1.1"}))
    assert result.job is not None
    await _ended(service, result.job, (GateState.PASSED,))
    assert Path(seen.read_text().strip()) == own
    assert own.exists()


async def test_two_test_jobs_at_the_same_time_do_not_share_a_folder(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    a_out = home / "a-tmp"
    b_out = home / "b-tmp"
    a_script = home / "a.sh"
    b_script = home / "b.sh"
    a_script.write_text(
        f'printf "%s\\n" "$TMPDIR" > {a_out}\n'
        f"i=0; while [ ! -f {b_out} ] && [ $i -lt 100 ]; do sleep 0.02; i=$((i+1)); done\n"
    )
    b_script.write_text(
        f'printf "%s\\n" "$TMPDIR" > {b_out}\n'
        f"i=0; while [ ! -f {a_out} ] && [ $i -lt 100 ]; do sleep 0.02; i=$((i+1)); done\n"
    )
    await set_tests(
        service,
        {
            "a": RepoTest(argv=["sh", str(a_script)], minutes=1),
            "b": RepoTest(argv=["sh", str(b_script)], minutes=1),
        },
    )
    records = GateJobRecords(AppRecords(service.db))
    jobs = [_job(service, purpose=GatePurpose.TEST, check=name) for name in ("a", "b")]
    for job in jobs:
        await records.save(job)
    gates = _gates(service)
    await asyncio.gather(*(execute(gates, job) for job in jobs))
    a_path = Path(a_out.read_text().strip())
    b_path = Path(b_out.read_text().strip())
    assert a_path != b_path
    await _gone(a_path)
    await _gone(b_path)


async def test_a_stopped_job_removes_its_temporary_folder(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    seen = home / "tmpdir"
    script = home / "tmp-sleep.sh"
    script.write_text(
        f'printf "%s\\n" "$TMPDIR" > {seen}\n'
        "i=0; while [ $i -lt 100 ]; do sleep 0.1; i=$((i+1)); done\n"
    )
    await set_tests(service, {"slow": RepoTest(argv=["sh", str(script)], minutes=1)})
    result = PushResult.model_validate(
        await service.call("orch_run_test", {"key": "F-1.1", "test": "slow", "wait": False})
    )
    assert result.job is not None
    job_id = result.job
    for _ in range(200):
        if seen.exists():
            break
        await asyncio.sleep(0.02)
    assert seen.exists()
    path = Path(seen.read_text().strip())
    assert path.exists()  # noqa: ASYNC240
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    assert app.gate_jobs is not None
    await app.gate_jobs.stop(job_id, "cut off")
    await _ended(service, job_id, (GateState.STOPPED,))
    await _gone(path)


async def test_a_job_that_outlives_a_restart_loses_its_folder_or_keeps_it_when_failed(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    records = GateJobRecords(AppRecords(service.db))
    shell = await service.hosts.shell("local")
    now = datetime.now(UTC)
    first = _job(service, state=GateState.RUNNING, started_at=now)
    await records.save(first)
    first_path = await job_tmp.create(
        shell,
        job_id=first.id,
        project="udl",
        task="F-1.1",
        now=now,
        same_task_cleanup=False,
    )
    assert Path(first_path).exists()  # noqa: ASYNC240
    gates = _gates(service)
    await gates.recover()
    found = await records.job(first.id)
    assert found is not None
    assert found.state is GateState.WAITING
    assert not Path(first_path).exists()  # noqa: ASYNC240

    await records.save(found.model_copy(update={"state": GateState.RUNNING, "attempts": 2}))
    second_path = await job_tmp.create(
        shell,
        job_id=first.id,
        project="udl",
        task="F-1.1",
        now=now,
        same_task_cleanup=False,
    )
    assert Path(second_path).exists()  # noqa: ASYNC240
    await gates.recover()
    failed = await records.job(first.id)
    assert failed is not None
    assert failed.state is GateState.FAILED
    assert Path(second_path).exists()  # noqa: ASYNC240


async def test_a_folder_without_a_marker_a_symlink_and_someone_elses_folder_are_never_touched(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    shell = await service.hosts.shell("local")
    now = datetime.now(UTC)
    root = Path(os.environ["XDG_CACHE_HOME"]) / "udl" / "jobs"
    root.mkdir(parents=True, exist_ok=True)
    stray = root / "stray"
    stray.mkdir()
    (stray / "keep.txt").write_text("keep")
    assert not await job_tmp.remove(shell, str(stray))
    assert stray.exists()

    other = root / "other"
    other.mkdir()
    (other / ".job.json").write_text("job=00000000-0000-0000-0000-000000000000\n")
    assert not await job_tmp.remove(shell, str(other))
    assert other.exists()

    target = home / "target"
    target.mkdir()
    (target / "keep.txt").write_text("keep")
    link_id = uuid4()
    link = root / link_id.hex[:8]
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(NotAllowed):
        await job_tmp.create(
            shell,
            job_id=link_id,
            project="udl",
            task="F-1.1",
            now=now,
            same_task_cleanup=False,
        )
    assert link.is_symlink()
    assert (target / "keep.txt").read_text() == "keep"

    # A job of the same task does not remove any of them.
    fresh_id = uuid4()
    fresh = await job_tmp.create(
        shell,
        job_id=fresh_id,
        project="udl",
        task="F-1.1",
        now=now,
        keep_job_ids=set(),
        same_task_cleanup=True,
    )
    assert stray.exists()
    assert other.exists()
    assert link.is_symlink()
    assert await job_tmp.remove(shell, fresh, fresh_id)
    assert not Path(fresh).exists()  # noqa: ASYNC240
    assert stray.exists()
    assert other.exists()
    assert link.is_symlink()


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


async def test_a_wait_that_runs_out_stops_waiting(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gates_module, "POLL_SECONDS", 0.01)
    clock = FakeClock()
    records = GateJobRecords(AppRecords(service.db))
    job = _job(service, state=GateState.WAITING, queued_at=clock.now())
    await records.save(job)
    gates = _gates(service, clock=clock)
    waiter = asyncio.create_task(gates.wait(job.id, within=timedelta(seconds=1)))
    await asyncio.sleep(0.03)
    await clock.advance(timedelta(seconds=2))
    ended = await asyncio.wait_for(waiter, 2)
    assert ended is not None
    assert ended.waited is False
    started = ended.model_copy(update={"state": GateState.RUNNING, "started_at": clock.now()})
    assert reaper.due(started, reaper.Measures(), clock.now() + timedelta(seconds=61)) is None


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
    args = [
        f"; touch {sentinel}",
        "$(echo hi)",
        "${HOME}",
        "$$",
        "$UDL_SURELY_UNSET_VARIABLE",
        "line\nbreak",
    ]
    result = PushResult.model_validate(
        await service.call("orch_run_test", {"key": "F-1.1", "test": "echo", "args": args})
    )
    assert result.state is GateState.PASSED
    assert result.gate is not None
    assert result.gate.output == "\n".join(args) + "\n"
    assert not sentinel.exists()


async def test_gate_arguments_that_look_like_shell_arrive_as_plain_arguments(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    script = home / "echo-args.sh"
    script.write_text('printf "%s\\n" "$@"\n')
    args = ["$(pwd)", "${HOME}", "$$", "$UDL_SURELY_UNSET_VARIABLE"]
    await set_gate(service, ["sh", str(script), *args])
    result = PushResult.model_validate(await service.call("orch_run_checks", {"key": "F-1.1"}))
    assert result.state is GateState.PASSED
    assert result.gate is not None
    assert result.gate.output == "\n".join(args)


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


async def test_a_gate_that_prints_failure_words_is_failed_not_missing(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    script = home / "gate-words.sh"
    script.write_text("echo 'Failed to find executable x: No such file or directory' >&2\nexit 1\n")
    await set_gate(service, ["sh", str(script)])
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
    await execute(gates, job)
    ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert ended is not None
    assert ended.state is GateState.FAILED
    assert "not installed" not in ended.why


async def test_a_relative_gate_script_in_the_worktree_is_found(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    script = worktree / "gate.sh"
    script.write_text("#!/bin/sh\nexit 1\n")
    script.chmod(0o755)
    git("add", "gate.sh", cwd=worktree)
    git("commit", "-m", "test: the gate", cwd=worktree)
    await set_gate(service, ["./gate.sh"])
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
    await execute(gates, job)
    ended = await GateJobRecords(AppRecords(service.db)).job(job.id)
    assert ended is not None
    assert ended.state is GateState.FAILED
    assert "not installed" not in ended.why


def _fake_proc(
    root: Path,
    worktree: Path,
    *,
    pid: int = 1234,
    cgroup: str = "0::/user.slice/udl-session-deepseek-b-0a1b2c3d.scope\n",
    cwd: Path | None = None,
    argv: bytes = b"sleep\x0060\x00",
    start: int = 0,
    ppid: int = 0,
) -> Path:
    proc = root / "proc"
    pid_dir = proc / str(pid)
    pid_dir.mkdir(parents=True, exist_ok=True)
    (pid_dir / "cmdline").write_bytes(argv)
    (pid_dir / "cgroup").write_text(cgroup)
    fields = ["0"] * 20
    fields[0] = str(ppid)
    fields[18] = str(start)
    stat = f"{pid} (sleep) S " + " ".join(fields) + "\n"
    (pid_dir / "stat").write_text(stat)
    (pid_dir / "cwd").symlink_to(cwd or worktree)
    return proc


async def _managed_session(service: UDLService, agent: str = AGENT) -> None:
    records = AppRecords(service.db)
    sessions = SessionRecords(records)
    if not await sessions.sessions(agent):
        await sessions.save_session(
            AgentSession(
                agent=agent,
                project="udl",
                task="F-1.1",
                ref=SessionRef(runner="fake", id="ses_found", cwd="/work", host="local"),
                state=SessionState.RUNNING,
            )
        )


@pytest.mark.parametrize("missing", ["none", "cgroup", "cwd", "argv", "uid"])
async def test_found_tests_need_all_four_conditions(
    service: UDLService,
    worktree: Path,
    tmp_path: Path,
    missing: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from udl.plugins.apps.orch import reaper as reaper_module

    await _managed_session(service)
    await set_tests(service, {"sleep": RepoTest(argv=["sleep", "60"], minutes=1)})
    cgroup = (
        "0::/other\n"
        if missing == "cgroup"
        else "0::/user.slice/udl-session-deepseek-b-0a1b2c3d.scope\n"
    )
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    proc = _fake_proc(
        tmp_path,
        worktree,
        cgroup=cgroup,
        cwd=cwd if missing == "cwd" else None,
        argv=b"other\x00" if missing == "argv" else b"sleep\x0060\x00",
    )
    if missing == "uid":
        real_uid = os.getuid()
        monkeypatch.setattr("os.getuid", lambda: real_uid + 1)
    found = await reaper_module.find_found(
        service, AppRecords(service.db), datetime.now(UTC), proc=proc
    )
    if missing == "none":
        assert [one.task for one in found] == ["F-1.1"]
    else:
        assert found == []


async def test_found_tests_need_the_exact_command_argv(
    service: UDLService, worktree: Path, tmp_path: Path
) -> None:
    from udl.plugins.apps.orch import reaper as reaper_module

    await _managed_session(service)
    await set_tests(
        service,
        {
            "pytest": RepoTest(argv=["pytest", "-q"], minutes=1),
            "abs": RepoTest(argv=["/usr/bin/pytest", "-q"], minutes=1),
            "sleep": RepoTest(argv=["sleep", "60"], minutes=1),
        },
    )
    cgroup = "0::/user.slice/udl-session-deepseek-b-0a1b2c3d.scope\n"
    cases: list[tuple[bytes, list[str]]] = [
        (b"/tmp/pytest-of-x/pytest\x00-q\x00", []),
        (b"python3\x00/tmp/pytest-of-x/pytest\x00-q\x00", []),
        (b"pytest\x00-q\x00tests/foo.py\x00", ["pytest"]),
        (b"/usr/bin/pytest\x00-q\x00", ["abs"]),
    ]
    sleep = shutil.which("sleep")
    if sleep is not None:
        cases.append((f"{sleep}\x0060\x00".encode(), ["sleep"]))
    for index, (argv, expected) in enumerate(cases):
        proc = _fake_proc(tmp_path / str(index), worktree, argv=argv, cgroup=cgroup)
        found = await reaper_module.find_found(
            service, AppRecords(service.db), datetime.now(UTC), proc=proc
        )
        assert [one.name for one in found] == expected


async def test_run_test_refuses_over_the_agent_limit_with_the_test_job_hint(
    service: UDLService, worktree: Path, as_agent: None
) -> None:
    await set_tests(service, {"true": RepoTest(argv=["true"], minutes=1)})
    records = AppRecords(service.db)
    jobs = GateJobRecords(records)
    for _ in range(2):
        await jobs.save(
            _job(service, purpose=GatePurpose.TEST, check="unit", state=GateState.WAITING)
        )
    with pytest.raises(NotAllowed) as refused:
        await service.call("orch_run_test", {"key": "F-1.1", "test": "true"})
    assert "already has 2 tests running" in str(refused.value)
    assert "the test job" in (refused.value.hint or "")


async def test_found_tests_real_unit_ends_only_udl_started(
    service: UDLService, worktree: Path
) -> None:
    from udl.plugins.apps.orch import reaper as reaper_module

    if shutil.which("systemd-run") is None:
        pytest.skip("no user systemd here")
    env = {
        **os.environ,
        "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}",
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{os.getuid()}/bus",
    }
    probe = subprocess.run(  # noqa: ASYNC221
        ["systemd-run", "--user", "--scope", "-q", "true"],  # noqa: S607
        env=env,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip("no user systemd here")
    await _managed_session(service)
    await set_tests(service, {"sleep": RepoTest(argv=["sleep", "60"], minutes=1)})
    unit = f"udl-session-{AGENT}-{uuid4().hex[:8]}"
    started = subprocess.run(  # noqa: S603, ASYNC221
        [  # noqa: S607
            "systemd-run",
            "--user",
            f"--unit={unit}",
            "--collect",
            "--working-directory",
            str(worktree),
            "sleep",
            "60",
        ],
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    if started.returncode != 0:
        pytest.skip(f"cannot start a user unit: {started.stderr}")
    outside = await asyncio.create_subprocess_exec("sleep", "60", cwd=worktree)
    try:
        await asyncio.sleep(0.3)
        found = await reaper_module.find_found(service, AppRecords(service.db), datetime.now(UTC))
        assert [one.task for one in found] == ["F-1.1"]
        assert found[0].unit.endswith(f"{unit}.service") or unit in found[0].unit
        assert await reaper_module.end_found(found[0])
        await asyncio.sleep(0.3)
        shown = subprocess.run(  # noqa: S603, ASYNC221
            ["systemctl", "--user", "is-active", f"{unit}.service"],  # noqa: S607
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        assert shown.stdout.strip() in ("inactive", "failed", "unknown", "")
        assert outside.returncode is None
    finally:
        if outside.returncode is None:
            outside.kill()
            await outside.wait()
        subprocess.run(  # noqa: S603, ASYNC221
            ["systemctl", "--user", "stop", f"{unit}.service"],  # noqa: S607
            env=env,
            check=False,
        )


async def test_found_tests_real_unit_leaves_other_programs_harness_and_outside_agent(
    service: UDLService, worktree: Path
) -> None:
    from udl.plugins.apps.orch import reaper as reaper_module

    if shutil.which("systemd-run") is None:
        pytest.skip("no user systemd here")
    env = {
        **os.environ,
        "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}",
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{os.getuid()}/bus",
    }
    probe = subprocess.run(  # noqa: ASYNC221
        ["systemd-run", "--user", "--scope", "-q", "true"],  # noqa: S607
        env=env,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip("no user systemd here")
    await _managed_session(service)
    await set_tests(service, {"sleep": RepoTest(argv=["sleep", "60"], minutes=1)})
    await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(name="other", title="other", runner="opencode", host="local")
    )
    tasks = TaskRecords(AppRecords(service.db))
    other_task = Task(
        project="udl",
        feature="F-1",
        key="F-1.2",
        title="It 2",
        repo="udl",
        assignee="other",
        branch="feat/other",
    )
    await tasks.save_task(other_task)
    await tasks.move(other_task, IN_PROGRESS, by=Who(kind="system", role="start"))
    unit = f"udl-session-{AGENT}-{uuid4().hex[:8]}"
    child_file = worktree / "child.pid"
    other_file = worktree / "other.pid"
    harness_file = worktree / "harness.pid"
    outside_file = worktree / "outside.pid"
    script_path = worktree / "found-script.sh"
    script_path.write_text(
        f"echo $$ > {harness_file}; "
        f"sleep 60 & echo $! > {child_file}; "
        f"sleep 61 & echo $! > {other_file}; wait\n"
    )
    started = subprocess.run(  # noqa: S603, ASYNC221
        [  # noqa: S607
            "systemd-run",
            "--user",
            f"--unit={unit}",
            "--collect",
            "--working-directory",
            str(worktree),
            "sh",
            str(script_path),
        ],
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    if started.returncode != 0:
        pytest.skip(f"cannot start a user unit: {started.stderr}")
    outside_unit = f"udl-session-other-{uuid4().hex[:8]}"
    outside_path = worktree / "outside-script.sh"
    outside_path.write_text(f"echo $$ > {outside_file}; exec sleep 60\n")
    outside_started = subprocess.run(  # noqa: S603, ASYNC221
        [  # noqa: S607
            "systemd-run",
            "--user",
            f"--unit={outside_unit}",
            "--collect",
            "--working-directory",
            str(worktree),
            "sh",
            str(outside_path),
        ],
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    if outside_started.returncode != 0:
        pytest.skip(f"cannot start a user unit: {outside_started.stderr}")
    try:
        for _ in range(100):
            if all(
                one.exists() and one.read_text().strip()
                for one in (child_file, other_file, harness_file, outside_file)
            ):
                break
            await asyncio.sleep(0.05)
        found = await reaper_module.find_found(service, AppRecords(service.db), datetime.now(UTC))
        assert [one.task for one in found] == ["F-1.1"]
        child = int(child_file.read_text().strip())
        other = int(other_file.read_text().strip())
        harness = int(harness_file.read_text().strip())
        outside_pid = int(outside_file.read_text().strip())
        assert found[0].pids[0] == child
        assert await reaper_module.end_found(found[0])
        await asyncio.sleep(0.3)
        assert reaper_module.start_ticks(child, Path("/proc")) is None
        assert reaper_module.start_ticks(other, Path("/proc")) is not None
        assert reaper_module.start_ticks(harness, Path("/proc")) is not None
        assert reaper_module.start_ticks(outside_pid, Path("/proc")) is not None
        assert not any(one.agent == "other" for one in found)
    finally:
        subprocess.run(  # noqa: S603, ASYNC221
            ["systemctl", "--user", "stop", f"{unit}.service"],  # noqa: S607
            env=env,
            check=False,
        )
        subprocess.run(  # noqa: S603, ASYNC221
            ["systemctl", "--user", "stop", f"{outside_unit}.service"],  # noqa: S607
            env=env,
            check=False,
        )


async def test_found_tests_count_only_agents_whose_session_udl_runs(
    service: UDLService, worktree: Path, tmp_path: Path
) -> None:
    from udl.plugins.apps.orch import reaper as reaper_module

    await set_tests(service, {"sleep": RepoTest(argv=["sleep", "60"], minutes=1)})
    proc = _fake_proc(tmp_path, worktree)
    found = await reaper_module.find_found(
        service, AppRecords(service.db), datetime.now(UTC), proc=proc
    )
    assert found == []
    await _managed_session(service)
    found = await reaper_module.find_found(
        service, AppRecords(service.db), datetime.now(UTC), proc=proc
    )
    assert [one.task for one in found] == ["F-1.1"]


async def test_found_tests_treat_the_same_pids_with_other_starts_as_a_new_run(
    service: UDLService, worktree: Path, tmp_path: Path
) -> None:
    from udl.plugins.apps.orch import reaper as reaper_module

    await _managed_session(service)
    await set_tests(service, {"sleep": RepoTest(argv=["sleep", "60"], minutes=1)})
    now = datetime.now(UTC)
    proc = _fake_proc(tmp_path, worktree, start=100)
    first = await reaper_module.find_found(service, AppRecords(service.db), now, proc=proc)
    assert first[0].starts == [100]
    stat = proc / "1234" / "stat"
    fields = ["0"] * 20
    fields[18] = "200"
    stat.write_text("1234 (sleep) S " + " ".join(fields) + "\n")
    later = now + timedelta(seconds=30)
    second = await reaper_module.find_found(service, AppRecords(service.db), later, proc=proc)
    assert second[0].id != first[0].id
    assert second[0].starts == [200]
    assert second[0].first_seen == later
    stored = await FoundTestRecords(AppRecords(service.db)).all()
    assert [one.id for one in stored] == [second[0].id]


async def test_found_tests_keep_a_run_by_its_topmost_process_as_children_change(
    service: UDLService, worktree: Path, tmp_path: Path
) -> None:
    from udl.plugins.apps.orch import reaper as reaper_module

    await _managed_session(service)
    await set_tests(service, {"sleep": RepoTest(argv=["sleep", "60"], minutes=1)})
    now = datetime.now(UTC)
    proc = _fake_proc(tmp_path, worktree, pid=1234, start=100)
    _fake_proc(tmp_path, worktree, pid=1235, start=200, ppid=1234)
    first = await reaper_module.find_found(service, AppRecords(service.db), now, proc=proc)
    assert len(first) == 1
    assert first[0].pids == [1234, 1235]
    shutil.rmtree(proc / "1235")
    _fake_proc(tmp_path, worktree, pid=1236, start=300, ppid=1234)
    later = now + timedelta(minutes=1)
    second = await reaper_module.find_found(service, AppRecords(service.db), later, proc=proc)
    assert len(second) == 1
    assert second[0].id == first[0].id
    assert second[0].first_seen == now
    assert second[0].pids == [1234, 1236]
    assert second[0].starts == [100, 300]
    stored = await FoundTestRecords(AppRecords(service.db)).all()
    assert [one.id for one in stored] == [first[0].id]
    due_time = now + timedelta(minutes=2)
    assert (
        reaper_module.due(
            reaper_module.FoundJob(second[0], waited=False),
            reaper_module.Measures(cpu_ns=10_000_000_000, window_seconds=600, quiet_minutes=10),
            due_time,
        )
        == "time"
    )
    shutil.rmtree(proc / "1234")
    after = now + timedelta(minutes=3)
    third = await reaper_module.find_found(service, AppRecords(service.db), after, proc=proc)
    assert len(third) == 1
    assert third[0].id != first[0].id
    assert third[0].first_seen == after
    assert third[0].pids == [1236]


async def test_found_tests_keep_a_record_for_each_topmost_run(
    service: UDLService, worktree: Path, tmp_path: Path
) -> None:
    from udl.plugins.apps.orch import reaper as reaper_module

    await _managed_session(service)
    await set_tests(service, {"sleep": RepoTest(argv=["sleep", "60"], minutes=1)})
    _fake_proc(tmp_path, worktree, pid=1234, start=10)
    proc = _fake_proc(tmp_path, worktree, pid=2345, start=20)
    now = datetime.now(UTC)
    found = await reaper_module.find_found(service, AppRecords(service.db), now, proc=proc)
    assert len(found) == 2
    assert sorted(one.pids[0] for one in found) == [1234, 2345]
    assert {one.first_seen for one in found} == {now}
    assert len({one.id for one in found}) == 2


async def test_found_tests_match_the_agent_unit_by_its_whole_name(
    service: UDLService, worktree: Path, tmp_path: Path
) -> None:
    from udl.plugins.apps.orch import reaper as reaper_module

    await _managed_session(service)
    await set_tests(service, {"sleep": RepoTest(argv=["sleep", "60"], minutes=1)})
    other = _fake_proc(
        tmp_path / "other",
        worktree,
        cgroup="0::/user.slice/udl-session-deepseek-0a1b2c3d.scope\n",
    )
    assert (
        await reaper_module.find_found(
            service, AppRecords(service.db), datetime.now(UTC), proc=other
        )
        == []
    )
    agents = AgentRecords(AppRecords(service.db))
    agent = await agents.agent(AGENT)
    assert agent is not None
    await agents.save_agent(
        agent.model_copy(update={"runner_options": {"harness_unit": "opencode"}})
    )
    prefix = _fake_proc(
        tmp_path / "prefix",
        worktree,
        cgroup="0::/user.slice/udl-session-deepseek-b-0a1b2c3d.scope\n",
    )
    assert (
        await reaper_module.find_found(
            service, AppRecords(service.db), datetime.now(UTC), proc=prefix
        )
        == []
    )
    wrong = _fake_proc(
        tmp_path / "wrong",
        worktree,
        cgroup="0::/user.slice/opencode-2.service\n",
    )
    assert (
        await reaper_module.find_found(
            service, AppRecords(service.db), datetime.now(UTC), proc=wrong
        )
        == []
    )
    right = _fake_proc(
        tmp_path / "right",
        worktree,
        cgroup="0::/user.slice/opencode.service\n",
    )
    found = await reaper_module.find_found(
        service, AppRecords(service.db), datetime.now(UTC), proc=right
    )
    assert [one.task for one in found] == ["F-1.1"]


async def test_found_tests_say_when_they_cannot_look(
    service: UDLService, worktree: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from udl.plugins.apps.orch import reaper as reaper_module

    await _managed_session(service)
    await set_tests(service, {"sleep": RepoTest(argv=["sleep", "60"], minutes=1)})
    missing = tmp_path / "no-proc"
    found = await reaper_module.find_found(
        service, AppRecords(service.db), datetime.now(UTC), proc=missing
    )
    assert found == []
    assert "cannot look for tests: no /proc" in caplog.text
    agents = AgentRecords(AppRecords(service.db))
    agent = await agents.agent(AGENT)
    assert agent is not None
    await agents.save_agent(agent.model_copy(update={"host": "thevault"}))
    caplog.clear()
    found = await reaper_module.find_found(
        service, AppRecords(service.db), datetime.now(UTC), proc=_fake_proc(tmp_path, worktree)
    )
    assert found == []
    assert "cannot look for tests on host thevault" in caplog.text


# ---------------------------------------------------------------------------------------------
# Guards of a push (62.4): one unit for each guard, stopping all of them, cleanup once
# ---------------------------------------------------------------------------------------------


def _guard_run(name: str, *, within: int = 5) -> GuardResult:
    run_id = uuid4()
    return GuardResult(
        name=name,
        state=GuardState.RUNNING,
        run_id=run_id,
        unit=f"udl-gate-udl-F-1.1-{run_id.hex[:8]}",
        invocation=f"inv-{name}",
        started_at=datetime.now(UTC),
        within=within,
    )


async def test_a_stop_ends_every_running_guard_unit_and_runs_cleanup_once(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    await RepoRecords(AppRecords(service.db)).save_repo(
        repo.model_copy(update={"gate_cleanup": ["clean-up"]})
    )
    guards = [_guard_run("lint"), _guard_run("test")]
    found = _job(service, state=GateState.RUNNING, started_at=datetime.now(UTC)).model_copy(
        update={"guards": guards}
    )
    await GateJobRecords(AppRecords(service.db)).save(found)
    calls: list[tuple[str | None, Sequence[str] | None]] = []

    async def record(
        shell: HostShell,
        *,
        job: reaper.JobLike | None,
        cleanup: Sequence[str] | None = None,
        path: str = "",
    ) -> str:
        calls.append((None if job is None else job.unit, cleanup))
        return ""

    monkeypatch.setattr(workspace, "stop_gate_unit", record)
    stopped = await gates.stop(found.id, "stopped by a person")
    assert stopped is not None
    assert stopped.state is GateState.STOPPED
    assert calls == [
        (guards[0].unit, None),
        (guards[1].unit, None),
        (None, ["clean-up"]),
    ]


async def test_recover_ends_both_guard_units_once_gives_the_job_back(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    await RepoRecords(AppRecords(service.db)).save_repo(
        repo.model_copy(update={"gate_cleanup": ["clean-up"]})
    )
    guards = [_guard_run("lint"), _guard_run("test")]
    found = _job(service, state=GateState.RUNNING, started_at=datetime.now(UTC)).model_copy(
        update={"guards": guards}
    )
    await GateJobRecords(AppRecords(service.db)).save(found)
    calls: list[tuple[str | None, Sequence[str] | None]] = []

    async def record(
        shell: HostShell,
        *,
        job: reaper.JobLike | None,
        cleanup: Sequence[str] | None = None,
        path: str = "",
    ) -> str:
        calls.append((None if job is None else job.unit, cleanup))
        return ""

    monkeypatch.setattr(workspace, "stop_gate_unit", record)
    await gates.recover()
    assert calls == [
        (guards[0].unit, None),
        (guards[1].unit, None),
        (None, ["clean-up"]),
    ]
    given = await GateJobRecords(AppRecords(service.db)).job(found.id)
    assert given is not None
    assert given.state is GateState.WAITING
    assert given.started_at is None
    assert given.guards == []


async def test_two_guards_in_one_step_run_side_by_side_with_two_units(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    repo = await RepoRecords(records).save_repo(
        repo.model_copy(
            update={
                "guards": {
                    "lint": Guard(command=["true"], title="lint", on="push"),
                    "test": Guard(command=["true"], title="test", on="push"),
                }
            }
        )
    )
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    check = await workspace.check_push(
        task, repo=repo, shell=await service.hosts.shell("local"), records=records
    )
    job = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC),
        sha=check.sha,
        origin_sha=check.origin_sha,
        base=check.base,
    )
    await GateJobRecords(records).save(job)
    both = asyncio.Event()
    units: list[str] = []

    async def fake_run_gate(
        task: Task,
        *,
        repo: workspace.RepoLike,
        host: Host,
        shell: HostShell,
        service: UDLService,
        within: timedelta,
        memory: int | None = None,
        cleanup: Sequence[str] | None = None,
        slots: int = 1,
        unit: str | None = None,
        holder: str | None = None,
        lane: workspace.GateLane | None = None,
        argv: Sequence[str] | None = None,
        job: GateJob | None = None,
        job_provider: Callable[[], Awaitable[GateJob | None]] | None = None,
        on_invocation: Callable[[str], Awaitable[None]] | None = None,
        tmp_dir: str | None = None,
        env: Mapping[str, str] | None = None,
        run_in: str = "host",
        image: str | None = None,
        sha: str | None = None,
        network: str = "open",
        containerfile: str | None = None,
        services: Mapping[str, object] | None = None,
    ) -> GateRun:
        assert unit is not None
        units.append(unit)
        if len(units) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), timeout=5)
        return GateRun(
            exit_code=0,
            output=f"ok {unit}",
            seconds=0.1,
            ended_at=datetime.now(UTC),
        )

    monkeypatch.setattr(workspace, "run_gate", fake_run_gate)
    ran = await gates.run_push_guards(
        job,
        task,
        repo=repo,
        host=await service.hosts.get("local"),
        shell=await service.hosts.shell("local"),
        lane=None,
        within=timedelta(minutes=1),
    )
    assert ran.run.exit_code == 0
    assert len(units) == 2
    assert len(set(units)) == 2
    saved = await GateJobRecords(records).job(job.id)
    assert saved is not None
    assert {one.name for one in saved.guards} == {"lint", "test"}
    assert all(one.state is GuardState.PASSED for one in saved.guards)


async def test_a_secret_in_a_guards_output_is_masked_in_the_jobs_guards(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import SecretStr

    from udl.plugins.secrets.base import SecretRef

    secret = "a-guard-secret-value"  # noqa: S105
    await service.secrets.set(SecretRef.of("guard-secret"), SecretStr(secret))
    gates = _gates(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    repo = await RepoRecords(records).save_repo(
        repo.model_copy(
            update={"guards": {"lint": Guard(command=["true"], title="lint", on="push")}}
        )
    )
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    check = await workspace.check_push(
        task, repo=repo, shell=await service.hosts.shell("local"), records=records
    )
    job = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC),
        sha=check.sha,
        origin_sha=check.origin_sha,
        base=check.base,
    )
    await GateJobRecords(records).save(job)

    async def fake_run_gate(
        task: Task,
        *,
        repo: workspace.RepoLike,
        host: Host,
        shell: HostShell,
        service: UDLService,
        within: timedelta,
        memory: int | None = None,
        cleanup: Sequence[str] | None = None,
        slots: int = 1,
        unit: str | None = None,
        holder: str | None = None,
        lane: workspace.GateLane | None = None,
        argv: Sequence[str] | None = None,
        job: GateJob | None = None,
        job_provider: Callable[[], Awaitable[GateJob | None]] | None = None,
        on_invocation: Callable[[str], Awaitable[None]] | None = None,
        tmp_dir: str | None = None,
        env: Mapping[str, str] | None = None,
        run_in: str = "host",
        image: str | None = None,
        sha: str | None = None,
        network: str = "open",
        containerfile: str | None = None,
        services: Mapping[str, object] | None = None,
    ) -> GateRun:
        return GateRun(
            exit_code=0,
            output=f"said {secret}",
            seconds=0.1,
            ended_at=datetime.now(UTC),
        )

    monkeypatch.setattr(workspace, "run_gate", fake_run_gate)
    await gates.run_push_guards(
        job,
        task,
        repo=repo,
        host=await service.hosts.get("local"),
        shell=await service.hosts.shell("local"),
        lane=None,
        within=timedelta(minutes=1),
    )
    saved = await GateJobRecords(records).job(job.id)
    assert saved is not None
    assert len(saved.guards) == 1
    assert secret not in saved.guards[0].output
    assert "***" in saved.guards[0].output


async def test_a_guard_that_passed_is_used_again_after_a_failure_same_commit(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    repo = await RepoRecords(records).save_repo(
        repo.model_copy(
            update={
                "guards": {
                    "lint": Guard(command=["lint"], title="lint", on="push"),
                    "test": Guard(command=["test"], title="test", on="push"),
                }
            }
        )
    )
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    check = await workspace.check_push(
        task, repo=repo, shell=await service.hosts.shell("local"), records=records
    )
    calls: list[str] = []

    async def fake_run_gate(
        task: Task,
        *,
        repo: workspace.RepoLike,
        host: Host,
        shell: HostShell,
        service: UDLService,
        within: timedelta,
        memory: int | None = None,
        cleanup: Sequence[str] | None = None,
        slots: int = 1,
        unit: str | None = None,
        holder: str | None = None,
        lane: workspace.GateLane | None = None,
        argv: Sequence[str] | None = None,
        job: GateJob | None = None,
        job_provider: Callable[[], Awaitable[GateJob | None]] | None = None,
        on_invocation: Callable[[str], Awaitable[None]] | None = None,
        tmp_dir: str | None = None,
        env: Mapping[str, str] | None = None,
        run_in: str = "host",
        image: str | None = None,
        sha: str | None = None,
        network: str = "open",
        containerfile: str | None = None,
        services: Mapping[str, object] | None = None,
    ) -> GateRun:
        assert argv is not None
        calls.append(str(argv[0]))
        if argv[0] == "test":
            raise NotAllowed("`test` failed with exit code 1", hint="test says no", exit_code=1)
        return GateRun(exit_code=0, output="lint ok", seconds=0.1, ended_at=datetime.now(UTC))

    monkeypatch.setattr(workspace, "run_gate", fake_run_gate)
    first = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC),
        sha=check.sha,
        origin_sha=check.origin_sha,
        base=check.base,
    )
    await GateJobRecords(records).save(first)
    with pytest.raises(NotAllowed, match="`test` failed"):
        await gates.run_push_guards(
            first,
            task,
            repo=repo,
            host=await service.hosts.get("local"),
            shell=await service.hosts.shell("local"),
            lane=None,
            within=timedelta(minutes=1),
        )
    assert sorted(calls) == ["lint", "test"]
    stored_first = await GateJobRecords(records).job(first.id)
    assert stored_first is not None
    await GateJobRecords(records).save(stored_first.model_copy(update={"state": GateState.FAILED}))
    calls.clear()
    second = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC),
        sha=check.sha,
        origin_sha=check.origin_sha,
        base=check.base,
    )
    await GateJobRecords(records).save(second)
    with pytest.raises(NotAllowed, match="`test` failed"):
        await gates.run_push_guards(
            second,
            task,
            repo=repo,
            host=await service.hosts.get("local"),
            shell=await service.hosts.shell("local"),
            lane=None,
            within=timedelta(minutes=1),
        )
    assert calls == ["test"]
    stored_second = await GateJobRecords(records).job(second.id)
    assert stored_second is not None
    reused = next(one for one in stored_second.guards if one.name == "lint")
    assert reused.state is GuardState.PASSED
    assert reused.used_again is True


async def test_a_reused_guard_runs_again_when_the_projects_default_changes(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    repo = await RepoRecords(records).save_repo(
        repo.model_copy(
            update={"guards": {"lint": Guard(command=["lint"], title="lint", on="push")}}
        )
    )
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    check = await workspace.check_push(
        task, repo=repo, shell=await service.hosts.shell("local"), records=records
    )
    calls: list[dict[str, object]] = []

    async def body(**values: object) -> GateRun:
        calls.append(values)
        return GateRun(exit_code=0, output="ok", seconds=0.1, ended_at=datetime.now(UTC))

    _install_fake_gate(monkeypatch, body)

    async def run_once() -> None:
        job = _job(
            service,
            state=GateState.RUNNING,
            started_at=datetime.now(UTC),
            sha=check.sha,
            origin_sha=check.origin_sha,
            base=check.base,
        )
        await GateJobRecords(records).save(job)
        ran = await gates.run_push_guards(
            job,
            task,
            repo=repo,
            host=await service.hosts.get("local"),
            shell=await service.hosts.shell("local"),
            lane=None,
            within=timedelta(minutes=1),
        )
        assert ran.run.exit_code == 0
        stored = await GateJobRecords(records).job(job.id)
        assert stored is not None
        await GateJobRecords(records).save(
            stored.model_copy(update={"state": GateState.PASSED, "ended_at": datetime.now(UTC)})
        )

    projects = ProjectRecords(records)
    project = await projects.project("udl")
    assert project is not None

    await run_once()
    assert len(calls) == 1
    await projects.save_project(project.model_copy(update={"description": "unrelated"}))
    await run_once()
    assert len(calls) == 1

    await projects.save_project(
        project.model_copy(update={"run_in": "container", "image": "one:latest"})
    )
    await run_once()
    assert len(calls) == 2
    assert calls[-1]["run_in"] == "container"
    assert calls[-1]["image"] == "one:latest"

    await projects.save_project(
        project.model_copy(update={"run_in": "container", "image": "two:latest"})
    )
    await run_once()
    assert len(calls) == 3
    assert calls[-1]["image"] == "two:latest"

    await projects.save_project(
        project.model_copy(
            update={
                "run_in": "container",
                "image": None,
                "containerfile": "containers/other.Containerfile",
            }
        )
    )
    await run_once()
    assert len(calls) == 4
    assert calls[-1]["containerfile"] == "containers/other.Containerfile"

    await projects.save_project(
        project.model_copy(
            update={
                "run_in": "container",
                "image": None,
                "containerfile": "containers/other.Containerfile",
                "title": "A new title",
            }
        )
    )
    await run_once()
    assert len(calls) == 4


def _argv_of(values: Mapping[str, object]) -> list[str]:
    raw = values.get("argv")
    if not isinstance(raw, Sequence):
        return []
    return [part for part in raw if isinstance(part, str)]  # pyright: ignore[reportUnknownVariableType]


def _install_fake_gate(
    monkeypatch: pytest.MonkeyPatch,
    body: Callable[..., Awaitable[GateRun]],
) -> None:
    async def fake_run_gate(
        task: Task,
        *,
        repo: workspace.RepoLike,
        host: Host,
        shell: HostShell,
        service: UDLService,
        within: timedelta,
        memory: int | None = None,
        cleanup: Sequence[str] | None = None,
        slots: int = 1,
        unit: str | None = None,
        holder: str | None = None,
        lane: workspace.GateLane | None = None,
        argv: Sequence[str] | None = None,
        job: GateJob | None = None,
        job_provider: Callable[[], Awaitable[GateJob | None]] | None = None,
        on_invocation: Callable[[str], Awaitable[None]] | None = None,
        tmp_dir: str | None = None,
        env: Mapping[str, str] | None = None,
        run_in: str = "host",
        image: str | None = None,
        sha: str | None = None,
        network: str = "open",
        containerfile: str | None = None,
        services: Mapping[str, object] | None = None,
    ) -> GateRun:
        return await body(
            task=task,
            repo=repo,
            unit=unit,
            argv=argv,
            job=job,
            job_provider=job_provider,
            run_in=run_in,
            image=image,
            network=network,
            containerfile=containerfile,
            services=services,
        )

    monkeypatch.setattr(workspace, "run_gate", fake_run_gate)


async def test_watchdog_uses_a_guards_own_limit_from_a_stored_job(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    repo = await RepoRecords(records).save_repo(
        repo.model_copy(
            update={"guards": {"gate": Guard(command=["true"], title="gate", on="push", within=60)}}
        )
    )
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    check = await workspace.check_push(
        task, repo=repo, shell=await service.hosts.shell("local"), records=records
    )
    now = datetime.now(UTC)
    job = _job(
        service,
        state=GateState.RUNNING,
        started_at=now,
        sha=check.sha,
        origin_sha=check.origin_sha,
        base=check.base,
    )
    await GateJobRecords(records).save(job)
    seen: list[int] = []

    async def body(**_: object) -> GateRun:
        saved = await GateJobRecords(records).job(job.id)
        assert saved is not None
        runs = reaper.runs_of(saved)
        assert len(runs) == 1
        seen.append(runs[0].minutes)
        measures = reaper.Measures(gate_minutes=None)
        assert reaper.due(runs[0], measures, now + timedelta(minutes=40)) is None
        assert reaper.due(runs[0], measures, now + timedelta(minutes=61)) == "time"
        return GateRun(exit_code=0, output="ok", seconds=0.1, ended_at=now)

    _install_fake_gate(monkeypatch, body)
    await gates.run_push_guards(
        job,
        task,
        repo=repo,
        host=await service.hosts.get("local"),
        shell=await service.hosts.shell("local"),
        lane=None,
        within=timedelta(minutes=1),
    )
    assert seen == [60]


async def test_two_guards_side_by_side_and_a_changed_worktree_names_both(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    repo = await RepoRecords(records).save_repo(
        repo.model_copy(
            update={
                "guards": {
                    "a": Guard(command=["a"], title="a", on="push", step=1),
                    "b": Guard(command=["b"], title="b", on="push", step=1),
                    "c": Guard(command=["c"], title="c", on="push", step=2),
                }
            }
        )
    )
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    check = await workspace.check_push(
        task, repo=repo, shell=await service.hosts.shell("local"), records=records
    )
    job = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC),
        sha=check.sha,
        origin_sha=check.origin_sha,
        base=check.base,
    )
    await GateJobRecords(records).save(job)
    ran: list[str] = []

    async def body(**values: object) -> GateRun:
        argv = _argv_of(values)
        ran.append(argv[0])
        return GateRun(exit_code=0, output="ok", seconds=0.1, ended_at=datetime.now(UTC))

    calls = {"n": 0}

    async def problem(task: Task, *, shell: HostShell, sha: str) -> str:
        del task, shell, sha
        calls["n"] += 1
        return "" if calls["n"] == 1 else "dirty"

    _install_fake_gate(monkeypatch, body)
    monkeypatch.setattr(workspace, "worktree_problem", problem)
    with pytest.raises(gates_module.GuardChangedWorktree) as caught:
        await gates.run_push_guards(
            job,
            task,
            repo=repo,
            host=await service.hosts.get("local"),
            shell=await service.hosts.shell("local"),
            lane=None,
            within=timedelta(minutes=1),
        )
    assert "one of `a`, `b` changed the worktree" in str(getattr(caught.value, "message", ""))
    assert sorted(ran) == ["a", "b"]
    saved = await GateJobRecords(records).job(job.id)
    assert saved is not None
    later = next(one for one in saved.guards if one.name == "c")
    assert later.state is GuardState.NOT_RUN


async def test_a_host_guard_in_a_mixed_plan_that_dirties_the_worktree_is_caught(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    repo = await RepoRecords(records).save_repo(
        repo.model_copy(
            update={
                "guards": {
                    "host": Guard(command=["host"], title="host", on="push", step=1),
                    "box": Guard(
                        command=["box"],
                        title="box",
                        on="push",
                        step=1,
                        run_in="container",
                        image="python:3.12",
                    ),
                }
            }
        )
    )
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    check = await workspace.check_push(
        task, repo=repo, shell=await service.hosts.shell("local"), records=records
    )
    job = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC),
        sha=check.sha,
        origin_sha=check.origin_sha,
        base=check.base,
    )
    await GateJobRecords(records).save(job)
    ran: list[str] = []

    async def body(**values: object) -> GateRun:
        argv = _argv_of(values)
        ran.append(argv[0])
        if argv[0] == "host":
            (worktree / "made-by-host.txt").write_text("dirty\n")
        return GateRun(exit_code=0, output="ok", seconds=0.1, ended_at=datetime.now(UTC))

    _install_fake_gate(monkeypatch, body)
    with pytest.raises(gates_module.GuardChangedWorktree) as caught:
        await gates.run_push_guards(
            job,
            task,
            repo=repo,
            host=await service.hosts.get("local"),
            shell=await service.hosts.shell("local"),
            lane=None,
            within=timedelta(minutes=1),
        )
    assert "the guard `host` changed the worktree" in str(getattr(caught.value, "message", ""))
    assert sorted(ran) == ["box", "host"]


async def test_a_host_guard_after_a_container_step_checks_the_worktree_before_it(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    repo = await RepoRecords(records).save_repo(
        repo.model_copy(
            update={
                "guards": {
                    "box": Guard(
                        command=["box"],
                        title="box",
                        on="push",
                        step=1,
                        run_in="container",
                        image="python:3.12",
                    ),
                    "host": Guard(command=["host"], title="host", on="push", step=2),
                }
            }
        )
    )
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    check = await workspace.check_push(
        task, repo=repo, shell=await service.hosts.shell("local"), records=records
    )
    job = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC),
        sha=check.sha,
        origin_sha=check.origin_sha,
        base=check.base,
    )
    await GateJobRecords(records).save(job)
    ran: list[str] = []

    async def body(**values: object) -> GateRun:
        argv = _argv_of(values)
        ran.append(argv[0])
        if argv[0] == "box":
            (worktree / "moved.txt").write_text("moved\n")
            git("add", "moved.txt", cwd=worktree)
            git("commit", "-m", "test: moved", cwd=worktree)
        return GateRun(exit_code=0, output="ok", seconds=0.1, ended_at=datetime.now(UTC))

    _install_fake_gate(monkeypatch, body)
    with pytest.raises(StepNotRun) as caught:
        await gates.run_push_guards(
            job,
            task,
            repo=repo,
            host=await service.hosts.get("local"),
            shell=await service.hosts.shell("local"),
            lane=None,
            within=timedelta(minutes=1),
        )
    assert ran == ["box"]
    assert "not the job's commit" in caught.value.problem
    saved = await GateJobRecords(records).job(job.id)
    assert saved is not None
    by_name = {one.name: one for one in saved.guards}
    assert by_name["box"].state is GuardState.PASSED
    assert by_name["host"].state is GuardState.NOT_RUN
    assert "not the job's commit" in (by_name["host"].why or "")


async def test_a_request_only_or_disabled_container_guard_does_not_skip_host_checks(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    repo = await RepoRecords(records).save_repo(
        repo.model_copy(
            update={
                "guards": {
                    "asked": Guard(
                        command=["asked"],
                        title="asked",
                        on="request",
                        run_in="container",
                        image="python:3.12",
                    ),
                    "off": Guard(
                        command=["off"],
                        title="off",
                        on="push",
                        enabled=False,
                        run_in="container",
                        image="python:3.12",
                    ),
                    "host": Guard(command=["host"], title="host", on="push"),
                }
            }
        )
    )
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    check = await workspace.check_push(
        task, repo=repo, shell=await service.hosts.shell("local"), records=records
    )
    job = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC),
        sha=check.sha,
        origin_sha=check.origin_sha,
        base=check.base,
    )
    await GateJobRecords(records).save(job)
    (worktree / "dirty.txt").write_text("dirty\n")
    ran: list[str] = []

    async def body(**values: object) -> GateRun:
        argv = _argv_of(values)
        ran.append(argv[0])
        return GateRun(exit_code=0, output="ok", seconds=0.1, ended_at=datetime.now(UTC))

    _install_fake_gate(monkeypatch, body)
    with pytest.raises(StepNotRun) as caught:
        await gates.run_push_guards(
            job,
            task,
            repo=repo,
            host=await service.hosts.get("local"),
            shell=await service.hosts.shell("local"),
            lane=None,
            within=timedelta(minutes=1),
        )
    assert ran == []
    assert "uncommitted" in caught.value.problem


async def test_a_required_guard_failing_ends_its_neighbour_unit_before_the_job(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    repo = await RepoRecords(records).save_repo(
        repo.model_copy(
            update={
                "guards": {
                    "a": Guard(command=["a"], title="a", on="push", step=1),
                    "b": Guard(command=["b"], title="b", on="push", step=1),
                }
            }
        )
    )
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    check = await workspace.check_push(
        task, repo=repo, shell=await service.hosts.shell("local"), records=records
    )
    job = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC),
        sha=check.sha,
        origin_sha=check.origin_sha,
        base=check.base,
    )
    await GateJobRecords(records).save(job)
    started = asyncio.Event()
    events: list[str] = []

    async def body(**values: object) -> GateRun:
        argv = _argv_of(values)
        if argv[0] == "a":
            await asyncio.wait_for(started.wait(), timeout=5)
            raise NotAllowed("`a` failed with exit code 1", hint="no", exit_code=1)
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            events.append("b ended")
            raise
        return GateRun(exit_code=0, output="ok", seconds=0.1, ended_at=datetime.now(UTC))

    _install_fake_gate(monkeypatch, body)
    with pytest.raises(NotAllowed, match="`a` failed"):
        await gates.run_push_guards(
            job,
            task,
            repo=repo,
            host=await service.hosts.get("local"),
            shell=await service.hosts.shell("local"),
            lane=None,
            within=timedelta(minutes=1),
        )
    events.append("job ended")
    assert events == ["b ended", "job ended"]


async def test_cleanup_runs_once_after_a_cap_and_never_after_a_plain_failure(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    repo = await RepoRecords(records).save_repo(
        repo.model_copy(
            update={
                "gate_cleanup": ["clean"],
                "guards": {
                    "a": Guard(command=["a"], title="a", on="push", step=1),
                    "b": Guard(command=["b"], title="b", on="push", step=1),
                },
            }
        )
    )
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    check = await workspace.check_push(
        task, repo=repo, shell=await service.hosts.shell("local"), records=records
    )
    events: list[str] = []
    both = asyncio.Event()
    count = 0

    async def body(**values: object) -> GateRun:
        nonlocal count
        argv = _argv_of(values)
        count += 1
        if count == 2:
            both.set()
        await asyncio.wait_for(both.wait(), timeout=5)
        if argv[0] == "a":
            raise GateCapped("the gate passed its time cap", exit_code=1)
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            events.append("b ended")
            raise
        return GateRun(exit_code=0, output="ok", seconds=0.1, ended_at=datetime.now(UTC))

    async def cleanup(shell: HostShell, argv: Sequence[str], path: str) -> str:
        del shell, argv, path
        events.append("cleanup")
        return "cleaned up"

    _install_fake_gate(monkeypatch, body)
    monkeypatch.setattr(workspace, "cleanup_worktree", cleanup)
    job = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC),
        sha=check.sha,
        origin_sha=check.origin_sha,
        base=check.base,
    )
    await GateJobRecords(records).save(job)
    with pytest.raises(NotAllowed, match="`a` failed"):
        await gates.run_push_guards(
            job,
            task,
            repo=repo,
            host=await service.hosts.get("local"),
            shell=await service.hosts.shell("local"),
            lane=None,
            within=timedelta(minutes=1),
        )
    assert events.count("cleanup") == 1
    assert events.index("b ended") < events.index("cleanup")
    saved = await GateJobRecords(records).job(job.id)
    assert saved is not None
    capped = next(one for one in saved.guards if one.name == "a")
    stopped = next(one for one in saved.guards if one.name == "b")
    assert "cleaned up" in capped.output
    assert "cleaned up" in stopped.output


async def test_a_plain_failed_guard_runs_no_cleanup(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    repo = await RepoRecords(records).save_repo(
        repo.model_copy(
            update={
                "gate_cleanup": ["clean"],
                "guards": {"a": Guard(command=["a"], title="a", on="push", step=1)},
            }
        )
    )
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    check = await workspace.check_push(
        task, repo=repo, shell=await service.hosts.shell("local"), records=records
    )
    cleaned: list[str] = []

    async def body(**_: object) -> GateRun:
        raise NotAllowed("`a` failed with exit code 1", hint="no", exit_code=1)

    async def cleanup(shell: HostShell, argv: Sequence[str], path: str) -> str:
        del shell, argv, path
        cleaned.append("cleanup")
        return "cleaned up"

    _install_fake_gate(monkeypatch, body)
    monkeypatch.setattr(workspace, "cleanup_worktree", cleanup)
    job = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC),
        sha=check.sha,
        origin_sha=check.origin_sha,
        base=check.base,
    )
    await GateJobRecords(records).save(job)
    with pytest.raises(NotAllowed, match="failed"):
        await gates.run_push_guards(
            job,
            task,
            repo=repo,
            host=await service.hosts.get("local"),
            shell=await service.hosts.shell("local"),
            lane=None,
            within=timedelta(minutes=1),
        )
    assert cleaned == []


async def test_a_project_wide_guard_runs_on_request_and_a_repos_own_or_off_decides(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    records = AppRecords(service.db)
    project_script = home / "project-wide.sh"
    repo_script = home / "repo-wide.sh"
    project_script.write_text("echo project wide\n")
    repo_script.write_text("echo repo wide\n")
    project = await ProjectRecords(records).project("udl")
    assert project is not None
    await ProjectRecords(records).save_project(
        project.model_copy(
            update={
                "guards": {
                    "wide": Guard(
                        command=["sh", str(project_script)],
                        title="wide",
                        on="request",
                        required=False,
                    )
                }
            }
        )
    )
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    await RepoRecords(records).save_repo(
        repo.model_copy(
            update={
                "guards": {
                    "wide": Guard(
                        command=["sh", str(repo_script)], title="wide", on="request", required=False
                    )
                }
            }
        )
    )
    first = PushResult.model_validate(
        await service.call("orch_run_checks", {"key": "F-1.1", "check": "wide"})
    )
    assert first.job is not None
    ran_repo = await _ended(service, first.job, (GateState.PASSED,))
    assert "repo wide" in ran_repo.output
    await RepoRecords(records).save_repo(repo.model_copy(update={"guards": {"wide": "off"}}))
    with pytest.raises(NotAllowed, match="no check 'wide'"):
        await service.call("orch_run_checks", {"key": "F-1.1", "check": "wide"})


async def test_cleanup_words_go_only_to_the_capped_guard(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = _gates(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    repo = await RepoRecords(records).save_repo(
        repo.model_copy(
            update={
                "gate_cleanup": ["clean"],
                "guards": {
                    "a": Guard(command=["a"], title="a", on="push", step=1),
                    "b": Guard(command=["b"], title="b", on="push", step=1),
                },
            }
        )
    )
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    check = await workspace.check_push(
        task, repo=repo, shell=await service.hosts.shell("local"), records=records
    )
    b_ended = asyncio.Event()

    async def body(**values: object) -> GateRun:
        argv = _argv_of(values)
        if argv[0] == "b":
            b_ended.set()
            return GateRun(exit_code=1, output="b broke", seconds=0.1, ended_at=datetime.now(UTC))
        await asyncio.wait_for(b_ended.wait(), timeout=5)
        raise GateCapped("the gate passed its time cap", exit_code=1)

    async def cleanup(shell: HostShell, argv: Sequence[str], path: str) -> str:
        del shell, argv, path
        return "cleaned up"

    _install_fake_gate(monkeypatch, body)
    monkeypatch.setattr(workspace, "cleanup_worktree", cleanup)
    job = _job(
        service,
        state=GateState.RUNNING,
        started_at=datetime.now(UTC),
        sha=check.sha,
        origin_sha=check.origin_sha,
        base=check.base,
    )
    await GateJobRecords(records).save(job)
    with pytest.raises(NotAllowed, match="`a` failed"):
        await gates.run_push_guards(
            job,
            task,
            repo=repo,
            host=await service.hosts.get("local"),
            shell=await service.hosts.shell("local"),
            lane=None,
            within=timedelta(minutes=1),
        )
    saved = await GateJobRecords(records).job(job.id)
    assert saved is not None
    capped = next(one for one in saved.guards if one.name == "a")
    failed = next(one for one in saved.guards if one.name == "b")
    assert "cleaned up" in capped.output
    assert "cleaned up" not in failed.output


async def test_a_tasks_last_push_answers_its_guards_and_output(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    records = AppRecords(service.db)
    job = _job(service, state=GateState.FAILED)
    guards = [
        GuardResult(
            name="lint",
            title="Lint",
            source="repo",
            step=1,
            required=True,
            state=GuardState.FAILED,
            exit_code=1,
            seconds=2.5,
            why="lint failed",
            output="the last words of lint",
        ),
        GuardResult(
            name="unit",
            title="Unit",
            source="repo",
            step=2,
            required=True,
            state=GuardState.PASSED,
            exit_code=0,
            seconds=1.0,
            why=None,
            output="lots of passing output",
        ),
        GuardResult(
            name="e2e",
            title="E2E",
            source="repo",
            step=3,
            required=False,
            state=GuardState.STOPPED,
            exit_code=None,
            seconds=0.2,
            why="stopped",
            output="stopped output",
        ),
        GuardResult(
            name="docs",
            title="Docs",
            source="repo",
            step=4,
            required=False,
            state=GuardState.LEFT_OUT,
            exit_code=None,
            seconds=None,
            why="no file of its paths changed",
            output="",
        ),
        GuardResult(
            name="later",
            title="Later",
            source="repo",
            step=5,
            required=True,
            state=GuardState.NOT_RUN,
            exit_code=None,
            seconds=None,
            why="`lint` failed",
            output="",
        ),
    ]
    await GateJobRecords(records).save(
        job.model_copy(update={"guards": guards, "guard_files": ["Makefile"]})
    )
    raw = await service.call("orch_get_task", {"project": "udl", "key": "F-1.1"})
    answer = TaskInfo.model_validate(raw)
    last = answer.last_push
    assert last is not None
    assert last.guard_files == ["Makefile"]
    assert [one.name for one in last.guards] == ["lint", "unit", "e2e", "docs", "later"]
    assert last.guards[0].output == "the last words of lint"
    assert last.guards[1].why is None
    assert last.guards[1].output == ""
    assert last.guards[2].output == "stopped output"
    assert last.guards[3].why == "no file of its paths changed"


async def test_a_guard_that_asks_for_a_container_never_runs_on_the_host(
    service: UDLService,
    worktree: Path,
    home: Path,
    as_agent: None,
    serving: None,
    tmp_path: Path,
) -> None:
    marker = home / "ran"
    script = home / "should-not-run.sh"
    script.write_text(f"#!/bin/sh\necho ran > {marker}\n")
    script.chmod(0o755)
    repos = RepoRecords(AppRecords(service.db))
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    guards = dict(repo.guards)
    guards["gate"] = Guard(
        command=["sh", str(script)],
        title="gate",
        on="push",
        run_in="container",
        image="python:3.12",
    )
    await repos.save_repo(repo.model_copy(update={"guards": guards}))
    folder = tmp_path / "bin"
    folder.mkdir()
    for name in ("git", "sh"):
        real = shutil.which(name)
        assert real is not None
        (folder / name).symlink_to(real)
    host = await service.hosts.get("local")
    await service.db.upsert_record(
        host.model_copy(update={"container_engine": "podman", "env": {"PATH": str(folder)}})
    )

    with pytest.raises(NotAllowed, match="podman"):
        await service.call("orch_run_checks", {"key": "F-1.1", "wait": True})

    assert not marker.exists()
