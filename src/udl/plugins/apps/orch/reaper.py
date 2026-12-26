"""Reaping runs udl started (63.7): a pure `due` rule and the one function that ends a run.

A run is ended only by the unit udl made for it, and only while that unit is still the same
invocation udl started. No process id, unit name or command from a caller is accepted.
"""

# System Imports
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import signal
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, Protocol
from uuid import UUID

# Package Imports
from udl.errors import NotAllowed, PluginFailed, ToolUnavailable
from udl.hosts.shell import LOCAL, HostShell, LocalShell, enforces, scope_of, unit_name
from udl.plugins.apps.orch.guard_runs import GuardState
from udl.plugins.apps.orch.models import GatePurpose, GateState
from udl.plugins.apps.orch.records import GateJob

log = logging.getLogger(__name__)

FOUND_KILL_AFTER: Final = 10.0
"""How long a found test gets after SIGTERM before SIGKILL (63.8)."""

if TYPE_CHECKING:
    from udl.clock import Clock
    from udl.core.service import UDLService
    from udl.plugins.apps.base import AppRecords
    from udl.plugins.apps.orch.gate_jobs import GateJobs
    from udl.plugins.apps.orch.records import Agent as AgentRecord
    from udl.plugins.apps.orch.records import FoundTest as FoundTestRecord
    from udl.plugins.apps.orch.records import Task as TaskRecord


class SettingsLike(Protocol):
    """The two settings the reaper reads."""

    gate_minutes: int
    test_quiet_minutes: int


__all__ = [
    "JobLike",
    "Measures",
    "Reaper",
    "Reason",
    "due",
    "end_found",
    "end_run",
    "find_found",
    "unit_for",
]

type Reason = Literal["time", "quiet", "left", "task", "memory"]

_ENDED_TASK_STATES: Final = frozenset({"cancelled", "blocked", "merged", "done", "moved"})
_UNIT_PATTERN: Final = re.compile(r"^udl-(?:gate|test)-[A-Za-z0-9:_.-]+$")
_BAD_UNIT_CHARS: Final = frozenset(" \t\r\n*?[]{}")


class JobLike(Protocol):
    """What `due` and `end_run` need of a job record."""

    @property
    def id(self) -> UUID: ...

    @property
    def project(self) -> str: ...

    @property
    def task(self) -> str: ...

    @property
    def agent(self) -> str: ...

    @property
    def purpose(self) -> GatePurpose: ...

    @property
    def unit(self) -> str: ...

    @property
    def invocation(self) -> str: ...

    @property
    def started_at(self) -> datetime | None: ...

    @property
    def state(self) -> GateState: ...

    @property
    def minutes(self) -> int: ...

    @property
    def waited(self) -> bool: ...

    @property
    def waited_at(self) -> datetime | None: ...


@dataclass(frozen=True)
class Measures:
    """What the reaper knows about one running job at a moment."""

    cpu_ns: int | None = None
    """CPU time used by the unit, in nanoseconds (None: unknown, never quiet)."""
    cpu_seconds: float | None = None
    """CPU time used, when a caller has it in seconds (takes precedence over `cpu_ns`)."""
    window_seconds: float | None = None
    """The length of the window `cpu_ns`/`cpu_seconds` covers (None: since `started_at`)."""
    sampled_at: datetime | None = None
    """When `cpu_ns` was read (None: `now`)."""
    quiet_minutes: int = 10
    """How long under 1 % of one core counts as quiet."""
    task_state: str | None = None
    """The task's state, when known."""
    task_assignee: str | None = None
    """The task's assignee, when known."""
    memory_hit: bool = False
    """Whether the memory cap ended it."""
    gate_minutes: int | None = None
    """The gate/check time limit (None: the job's own `minutes`)."""


@dataclass(frozen=True)
class _GuardRun:
    """One guard of a running job, seen as a job of its own: its unit and its clock."""

    id: UUID
    project: str
    task: str
    agent: str
    purpose: GatePurpose
    unit: str
    invocation: str
    started_at: datetime | None
    state: GateState
    minutes: int
    waited: bool
    waited_at: datetime | None


def runs_of(job: GateJob) -> list[JobLike]:
    """The running parts of `job`: the job itself when it has no guards, else one view for
    each guard that is running, with its own run id, unit, invocation, start and time limit."""
    if not job.guards:
        return [job]
    found: list[JobLike] = []
    for guard in job.guards:
        if guard.state is not GuardState.RUNNING or guard.run_id is None:
            continue
        found.append(
            _GuardRun(
                id=guard.run_id,
                project=job.project,
                task=job.task,
                agent=job.agent,
                purpose=job.purpose,
                unit=guard.unit,
                invocation=guard.invocation,
                started_at=guard.started_at or job.started_at,
                state=job.state,
                minutes=guard.within or job.minutes,
                waited=job.waited,
                waited_at=job.waited_at,
            )
        )
    return found


def due(job: JobLike, measures: Measures, now: datetime) -> Reason | None:
    """Why `job` should end now, or None when it should go on.

    Pure: no shell, no clock, no records. A run under its time, using CPU, still waited for,
    and whose task goes on is never due."""
    if job.state not in (GateState.RUNNING, GateState.WAITING):
        return None
    if job.started_at is None:
        return None
    if measures.memory_hit:
        return "memory"
    if measures.task_state in _ENDED_TASK_STATES:
        return "task"
    if measures.task_assignee is not None and measures.task_assignee != job.agent:
        return "task"
    if job.waited and job.waited_at is not None and now - job.waited_at > timedelta(minutes=1):
        return "left"
    minutes = (
        job.minutes
        if job.purpose is GatePurpose.TEST
        else (measures.gate_minutes or job.minutes or 10)
    )
    elapsed = now - job.started_at
    if elapsed > timedelta(minutes=int(minutes)):
        return "time"
    if elapsed >= timedelta(minutes=int(measures.quiet_minutes or 10)):
        cpu_seconds = measures.cpu_seconds
        if cpu_seconds is None and measures.cpu_ns is not None:
            cpu_seconds = float(measures.cpu_ns) / 1_000_000_000
        if cpu_seconds is None:
            return None
        window = measures.window_seconds
        if window is None:
            window = elapsed.total_seconds()
        if window > 0 and cpu_seconds / max(window, 1e-9) < 0.01:
            return "quiet"
    return None


def unit_for(job: JobLike) -> str:
    """The unit name for `job`, checked to be udl's own for this job."""
    given = job.unit or ""
    suffix = job.id.hex[:8]
    if given:
        unit = given
    else:
        prefix = "udl-test" if job.purpose is GatePurpose.TEST else "udl-gate"
        unit = unit_name(prefix, job.project, job.task, suffix)
    if not unit or any(char in _BAD_UNIT_CHARS for char in unit):
        raise NotAllowed("refusing to end a run with an invalid unit name")
    if not _UNIT_PATTERN.fullmatch(unit):
        raise NotAllowed(f"refusing to end a run of {unit!r}: it is not a udl test or gate unit")
    if not unit.endswith("-" + suffix):
        raise NotAllowed(f"refusing to end {unit!r}: it is not this job's unit")
    return unit


async def end_run(shell: HostShell, job: JobLike) -> bool:
    """End `job`'s own unit, only when it is still the invocation udl started.

    Answers whether the unit was stopped; a unit that is already gone counts as stopped. Refuses
    (without running anything) a unit name that is not this job's, an invocation that is empty or
    no longer the unit's, or a query that failed (so a missing systemctl is not read as gone)."""
    unit = unit_for(job)
    if isinstance(shell, LocalShell) and not await shell.probe.there():
        stopped = await shell.stop_group(unit)
        if not stopped:
            log.warning("run %s is not ours to end: udl no longer holds its process group", unit)
        return stopped
    invocation = job.invocation or ""
    if not invocation:
        return False
    shown = await shell.run(
        [
            "systemctl",
            "--user",
            "show",
            "--property=InvocationID",
            "--value",
            scope_of(unit),
        ],
        within=timedelta(seconds=30),
        check=False,
    )
    if shown.returncode != 0:
        return False
    current = (shown.stdout or "").strip()
    if not current:
        return True
    if current != invocation:
        return False
    await shell.run(
        ["systemctl", "--user", "stop", scope_of(unit)],
        within=timedelta(seconds=30),
        check=False,
    )
    return True


class Reaper:
    """Ends running gate and test jobs that are due (63.7): time, quiet, left, task or memory.

    It runs beside GateJobs, reads each running job's unit every minute, and calls `end_run`
    for one that is due. A run that udl did not start is never ended."""

    def __init__(
        self,
        *,
        records: AppRecords,
        clock: Clock,
        settings: SettingsLike,
        service: UDLService,
        gates: GateJobs,
    ) -> None:
        self._records = records
        self._clock = clock
        self._settings = settings
        self._service = service
        self._gates = gates
        self._samples: dict[UUID, list[tuple[datetime, int]]] = {}
        self._found_samples: dict[UUID, list[tuple[datetime, int]]] = {}
        self._warned_hosts: set[str] = set()
        self._left_seen: dict[UUID, datetime] = {}
        """When each found test was first seen without a session (in memory: a restart starts
        `left` again from its first tick that sees the session gone)."""

    async def recover(self) -> None:
        """End units from our own ended jobs of the last day, on every host, when the same
        invocation still runs; a unit with no record of ours is left alone."""
        from udl.plugins.apps.orch import records as stored

        now = self._clock.now()
        cutoff = now - timedelta(days=1)
        jobs = await stored.GateJobRecords(self._records).jobs()
        ended = [
            one
            for one in jobs
            if one.state not in (GateState.WAITING, GateState.RUNNING)
            and one.unit
            and one.invocation
            and (one.ended_at or one.updated_at) >= cutoff
        ]
        for job in ended:
            try:
                shell = await self._service.hosts.shell(job.host)
                for run in runs_of(job):
                    if run.unit and run.invocation:
                        await end_run(shell, run)
            except Exception:
                log.warning("ending orphaned unit of job %s", job.id, exc_info=True)

    async def found(self) -> list[FoundTestRecord]:
        """The tests udl started that are still running, saved with udl's own ids."""
        return await find_found(self._service, self._records, self._clock.now())

    async def _reap_found(self) -> None:
        """End found tests that `due` says are done: time, quiet, task or session left."""
        from udl.plugins.apps.orch import records as stored

        now = self._clock.now()
        quiet = self._settings.test_quiet_minutes
        found = await self.found()
        alive = {one.id for one in found}
        self._found_samples = {
            key: value for key, value in self._found_samples.items() if key in alive
        }
        for one in found:
            try:
                tasks = stored.TaskRecords(self._records)
                task = await tasks.task(one.project, one.task)
                current = await stored.SessionRecords(self._records).current(one.agent)
                waited = current is None
                waited_at = self._left_seen.setdefault(one.id, now) if waited else None
                if not waited:
                    self._left_seen.pop(one.id, None)
                used = sum(cpu_ns(pid) for pid in one.pids)
                samples = self._found_samples.setdefault(one.id, [])
                samples.append((now, used))
                keep_after = now - timedelta(minutes=quiet + 1)
                samples[:] = [(at, value) for at, value in samples if at >= keep_after]
                old = next(
                    ((at, value) for at, value in samples if now - at >= timedelta(minutes=quiet)),
                    None,
                )
                window_seconds: float | None = None
                measured: int | None = None
                if old is not None:
                    difference = used - old[1]
                    measured = difference if difference >= 0 else None
                    window_seconds = (now - old[0]).total_seconds()
                job = FoundJob(one, waited=waited, waited_at=waited_at)
                measures = Measures(
                    cpu_ns=measured,
                    window_seconds=window_seconds,
                    quiet_minutes=quiet,
                    task_state=None if task is None else str(task.state),
                    task_assignee=None if task is None else task.assignee,
                )
                reason = due(job, measures, now)
                if reason is None:
                    continue
                ended = await end_found(one)
                self._found_samples.pop(one.id, None)
                self._left_seen.pop(one.id, None)
                if ended:
                    await stored.FoundTestRecords(self._records).delete(one.id)
                    await self._tell_found(one, reason)
            except Exception:
                log.warning("reaping found test %s", one.id, exc_info=True)

    async def _tell_found(self, found: FoundTestRecord, reason: str) -> None:
        """Tell the agent which test was ended, why, and that orch_run_test keeps its output.

        The notice is an ended test job on the task, so the dispatcher tells the agent's session
        the same way it tells it of a gate or test job udl ended (63.7).
        """
        from udl.plugins.apps.orch import records as stored

        why = f"the test {found.name!r} was ended ({reason}); orch_run_test keeps the output"
        log.warning(
            "ended found test %s of %s on %s: %s (orch_run_test keeps the output)",
            found.name,
            found.agent,
            found.task,
            reason,
        )
        now = self._clock.now()
        await stored.GateJobRecords(self._records).save(
            stored.GateJob(
                id=found.id,
                project=found.project,
                task=found.task,
                agent=found.agent,
                host=found.host,
                purpose=GatePurpose.TEST,
                check=found.name,
                state=GateState.STOPPED,
                queued_at=found.first_seen,
                started_at=found.first_seen,
                ended_at=now,
                why=why,
            )
        )

    async def run(self, stop: asyncio.Event) -> None:
        """Check running jobs once a minute until `stop` is set."""
        while not stop.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("reaping gate jobs", exc_info=True)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=60.0)

    async def _read_cpu(self, shell: HostShell, unit: str, host: str) -> int | None:
        """The unit's CPU time in nanoseconds, or None when this host cannot say."""
        if not await enforces(shell):
            if host not in self._warned_hosts:
                self._warned_hosts.add(host)
                log.warning(
                    "host %s has no user systemd: judging runs by time, left and task only",
                    host,
                )
            return None
        try:
            shown = await shell.run(
                [
                    "systemctl",
                    "--user",
                    "show",
                    "--property=CPUUsageNSec",
                    "--value",
                    scope_of(unit),
                ],
                within=timedelta(seconds=30),
                check=False,
            )
        except (ToolUnavailable, PluginFailed, TimeoutError) as failed:
            if host not in self._warned_hosts:
                self._warned_hosts.add(host)
                log.warning("cannot read CPU usage on host %s: %s", host, failed)
            return None
        raw = (shown.stdout or "").strip()
        if not raw or raw == "[not set]":
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    async def tick(self) -> None:
        """Check every running job once and end those that are due."""
        from udl.plugins.apps.orch import records as stored

        job_records = stored.GateJobRecords(self._records)
        tasks = stored.TaskRecords(self._records)
        now = self._clock.now()
        running = await job_records.running()
        runs = [(job, run) for job in running for run in runs_of(job)]
        alive = {run.id for _, run in runs}
        self._samples = {key: value for key, value in self._samples.items() if key in alive}
        try:
            await self._reap_found()
        except Exception:
            log.warning("reaping found tests", exc_info=True)
        for job, run in runs:
            try:
                unit = unit_for(run)
                shell = await self._service.hosts.shell(job.host)
                cpu_ns = await self._read_cpu(shell, unit, job.host)
                window_seconds: float | None = None
                if cpu_ns is not None:
                    samples = self._samples.setdefault(run.id, [])
                    samples.append((now, cpu_ns))
                    keep_after = now - timedelta(minutes=self._settings.test_quiet_minutes + 1)
                    samples[:] = [(at, value) for at, value in samples if at >= keep_after]
                    old = next(
                        (
                            (at, value)
                            for at, value in samples
                            if now - at >= timedelta(minutes=self._settings.test_quiet_minutes)
                        ),
                        None,
                    )
                    if old is not None:
                        cpu_ns = cpu_ns - old[1]
                        window_seconds = (now - old[0]).total_seconds()
                    else:
                        cpu_ns = None
                task = await tasks.task(job.project, job.task)
                measures = Measures(
                    cpu_ns=cpu_ns,
                    window_seconds=window_seconds,
                    quiet_minutes=self._settings.test_quiet_minutes,
                    task_state=None if task is None else str(task.state),
                    task_assignee=None if task is None else task.assignee,
                    gate_minutes=None if run.id != job.id else self._settings.gate_minutes,
                )
                reason = due(run, measures, now)
                if reason is None:
                    continue
                name = next(
                    (one.name for one in job.guards if one.run_id == run.id and run.id != job.id),
                    "",
                )
                await self._gates.stop(job.id, f"{reason} ({name})" if name else reason)
                self._samples.pop(run.id, None)
            except Exception:
                log.warning("reaping gate job %s", job.id, exc_info=True)


def start_ticks(pid: int, proc: Path) -> int | None:
    try:
        stat = (proc / str(pid) / "stat").read_text()
        rest = stat[stat.rfind(")") + 2 :].split()
        return int(rest[19])
    except OSError, ValueError, IndexError:
        return None


def _cgroup_of(pid: int, proc: Path) -> str:
    try:
        return (proc / str(pid) / "cgroup").read_text()
    except OSError:
        return ""


def _uid_of(pid: int, proc: Path) -> int | None:
    try:
        return (proc / str(pid)).stat().st_uid
    except OSError:
        return None


def _same_program(given: str, declared: str) -> bool:
    """Whether `given` is `declared`, or its absolute path on this machine when declared bare.

    A bare program name (`sleep`) may show up as the absolute path of the same executable
    (`/usr/bin/sleep` from systemd); a path to some other executable is never the same program."""
    if given == declared:
        return True
    if Path(given).is_absolute() and "/" not in declared:
        resolved = shutil.which(declared)
        return resolved is not None and os.path.realpath(given) == os.path.realpath(resolved)
    return False


def _same_argv(argv: list[str], command: list[str]) -> bool:
    """Whether `argv` starts with the exact command argv (the program and its arguments)."""
    if not command or len(argv) < len(command):
        return False
    if not _same_program(argv[0], command[0]):
        return False
    return argv[1 : len(command)] == command[1:]


def _session_unit(cgroup: str, agent: str, harness: object) -> str | None:
    """The whole unit name in `cgroup` that is the agent's harness session, if any.

    A runner with a server of its own names it in `harness_unit`; other runners name each turn
    `unit_name("udl-session", agent)` plus eight hex digits. Never a prefix of another unit.
    """
    parts = cgroup.strip().split("/")
    if isinstance(harness, str) and harness:
        return next(
            (part for part in parts if part == harness or part == f"{harness}.service"), None
        )
    base = unit_name("udl-session", agent)
    for part in parts:
        name = part.removesuffix(".service").removesuffix(".scope")
        if not name.startswith(base + "-"):
            continue
        suffix = name[len(base) + 1 :]
        if len(suffix) == 8 and all(ch in "0123456789abcdef" for ch in suffix):
            return part
    return None


def _found_match(
    pid: int,
    argv: list[str],
    cwd: str,
    cgroup: str,
    uid: int | None,
    tasks: list[tuple[TaskRecord, list[tuple[str, list[str], int]], str]],
    proc: Path,
) -> tuple[TaskRecord, str, list[str], str] | None:
    """The task, test name, argv and unit for a process that meets the four conditions."""
    if uid is None or uid != os.getuid():
        return None
    for task, commands, worktree in tasks:
        if cwd != worktree and not cwd.startswith(worktree + os.sep):
            continue
        for name, command, _minutes in commands:
            if not _same_argv(argv, command):
                continue
            return task, name, command, cgroup
    return None


class FoundJob:
    """A found test seen through `JobLike` for `due` (63.8)."""

    def __init__(
        self, found: FoundTestRecord, *, waited: bool, waited_at: datetime | None = None
    ) -> None:
        self._found = found
        self._waited = waited
        self._waited_at = waited_at

    @property
    def id(self) -> UUID:
        return self._found.id

    @property
    def project(self) -> str:
        return self._found.project

    @property
    def task(self) -> str:
        return self._found.task

    @property
    def agent(self) -> str:
        return self._found.agent

    @property
    def purpose(self) -> GatePurpose:
        return GatePurpose.TEST

    @property
    def unit(self) -> str:
        return self._found.unit

    @property
    def invocation(self) -> str:
        return ""

    @property
    def started_at(self) -> datetime:
        return self._found.first_seen

    @property
    def state(self) -> GateState:
        return GateState.RUNNING

    @property
    def minutes(self) -> int:
        return self._found.minutes

    @property
    def waited(self) -> bool:
        return self._waited

    @property
    def waited_at(self) -> datetime | None:
        if not self._waited:
            return None
        return self._waited_at if self._waited_at is not None else self._found.first_seen


def segment_in_unit(cgroup: str, unit: str) -> bool:
    """Whether `unit` is a whole cgroup path segment (not a prefix of another unit)."""
    if not unit:
        return False
    return any(part == unit or part == f"{unit}.service" for part in cgroup.strip().split("/"))


def _ppid_of(pid: int, proc: Path = Path("/proc")) -> int | None:
    try:
        stat = (proc / str(pid) / "stat").read_text()
        rest = stat[stat.rfind(")") + 2 :].split()
        return int(rest[1])
    except OSError, ValueError, IndexError:
        return None


def cpu_ns(pid: int, proc: Path = Path("/proc")) -> int:
    try:
        stat = (proc / str(pid) / "stat").read_text()
        rest = stat[stat.rfind(")") + 2 :].split()
        ticks = sum(int(rest[index]) for index in (11, 12, 13, 14))
        return int(ticks * 1_000_000_000 / os.sysconf("SC_CLK_TCK"))
    except OSError, ValueError, IndexError:
        return 0


def descendants(pid: int, proc: Path = Path("/proc")) -> list[int]:
    """`pid` and every process below it, read once from `/proc`."""
    children: dict[int, list[int]] = {}
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        child = int(entry.name)
        parent = _ppid_of(child, proc)
        if parent is not None:
            children.setdefault(parent, []).append(child)
    found: list[int] = []
    stack = [pid]
    while stack:
        one = stack.pop()
        if one in found:
            continue
        found.append(one)
        stack.extend(children.get(one, []))
    return found


async def find_found(
    service: UDLService, records: AppRecords, now: datetime, proc: Path = Path("/proc")
) -> list[FoundTestRecord]:
    """Find tests an agent of udl started in its own terminal (63.8), without ending any."""
    from udl.plugins.apps.orch import records as stored

    agents = {one.name: one for one in await stored.AgentRecords(records).agents()}
    managed = {name for name in agents if await stored.SessionRecords(records).sessions(name)}
    tasks = stored.TaskRecords(records)
    repos = stored.RepoRecords(records)
    known: list[tuple[TaskRecord, list[tuple[str, list[str], int]], str]] = []
    for project in await stored.ProjectRecords(records).projects():
        repo = (await repos.repos(project.name) or [None])[0]
        if repo is None or not repo.tests:
            continue
        commands = [(name, cmd.argv, cmd.minutes) for name, cmd in repo.tests.items() if cmd.argv]
        for task in await tasks.tasks(project.name, state="in_progress"):
            if task.worktree and task.assignee and task.assignee in managed:
                known.append((task, commands, task.worktree))
    if not known:
        return []
    hosts = {agents[task.assignee].host for task, _commands, _worktree in known if task.assignee}
    for host in sorted(hosts):
        if host != LOCAL:
            log.warning("cannot look for tests on host %s: only this host's /proc is read", host)
    if not await asyncio.to_thread(proc.is_dir):
        log.warning("cannot look for tests: no /proc on this host")
        return []
    local_known = [one for one in known if agents[one[0].assignee or ""].host == LOCAL]
    if not local_known:
        return []
    raw = await asyncio.to_thread(_scan_found, local_known, agents, proc)
    existing = {one.id: one for one in await stored.FoundTestRecords(records).all()}
    by_key = {
        (
            one.project,
            one.task,
            one.name,
            one.pids[0] if one.pids else 0,
            one.starts[0] if one.starts else 0,
        ): one
        for one in existing.values()
    }
    found: list[FoundTestRecord] = []
    seen: set[UUID] = set()
    for task, name, command, unit, agent, pids, starts, worktree, minutes in raw:
        key = (task.project, task.key, name, pids[0] if pids else 0, starts[0] if starts else 0)
        record = by_key.get(key)
        if record is None:
            record = stored.FoundTest(
                host=agents[agent].host,
                agent=agent,
                project=task.project,
                task=task.key,
                name=name,
                command=" ".join(command),
                argv=command,
                first_seen=now,
                pids=pids,
                starts=starts,
                worktree=worktree,
                unit=unit,
                uid=os.getuid(),
                minutes=minutes,
            )
            record = await stored.FoundTestRecords(records).save(record)
        elif record.pids != pids or record.starts != starts:
            record = await stored.FoundTestRecords(records).save(
                record.model_copy(update={"pids": pids, "starts": starts})
            )
        seen.add(record.id)
        found.append(record)
    for found_id in set(existing) - seen:
        await stored.FoundTestRecords(records).delete(found_id)
    return found


def _scan_found(
    known: list[tuple[TaskRecord, list[tuple[str, list[str], int]], str]],
    agents: dict[str, AgentRecord],
    proc: Path,
) -> list[tuple[TaskRecord, str, list[str], str, str, list[int], list[int], str, int]]:
    processes: dict[int, tuple[list[str], str, str, int | None, int | None]] = {}
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            argv = (entry / "cmdline").read_bytes().decode(errors="replace").split("\0")
            argv = [part for part in argv if part]
            cwd = str((entry / "cwd").readlink())
        except OSError:
            continue
        if not argv:
            continue
        processes[pid] = (
            argv,
            cwd,
            _cgroup_of(pid, proc),
            _uid_of(pid, proc),
            start_ticks(pid, proc),
        )
    matches: dict[int, tuple[TaskRecord, str, list[str], str, str, int]] = {}
    for pid, (argv, cwd, cgroup, uid, _ticks) in processes.items():
        for task, commands, worktree in known:
            agent = task.assignee or ""
            if agent not in agents:
                continue
            spec = agents[agent]
            harness = spec.runner_options.get("harness_unit")
            unit = _session_unit(cgroup, agent, harness)
            if unit is None:
                continue
            matched = _found_match(pid, argv, cwd, cgroup, uid, [(task, commands, worktree)], proc)
            if matched is None:
                continue
            matched_task, name, command, _cgroup_text = matched
            minutes = next((m for n, _c, m in commands if n == name), 10)
            matches[pid] = (matched_task, name, command, unit, agent, minutes)
            break
    topmost: dict[int, tuple[TaskRecord, str, list[str], str, str, int]] = {}
    for pid, match in matches.items():
        parent = _ppid_of(pid, proc)
        if parent in matches and matches[parent][0].key == match[0].key:
            continue
        topmost[pid] = match
    found: list[tuple[TaskRecord, str, list[str], str, str, list[int], list[int], str, int]] = []
    for top, (task, name, command, unit, agent, minutes) in topmost.items():
        pids = [one for one in descendants(top, proc) if start_ticks(one, proc) is not None]
        starts = [start_ticks(pid, proc) or 0 for pid in pids]
        found.append((task, name, command, unit, agent, pids, starts, task.worktree or "", minutes))
    return found


async def end_found(found: FoundTestRecord) -> bool:
    """End a found test through pidfds: SIGTERM, wait up to ten seconds, then SIGKILL.

    Only the topmost process is checked against the command; a descendant is checked by its
    start time, its user, its unit, and by still descending from the topmost one, read before
    anything is signalled."""
    proc = Path("/proc")
    if not found.pids or not found.starts:
        return False
    top = found.pids[0]
    top_start = found.starts[0]
    if (
        start_ticks(top, proc) != top_start
        or _uid_of(top, proc) != os.getuid()
        or not segment_in_unit(_cgroup_of(top, proc), found.unit)
    ):
        return False
    if not _top_matches(found, top, proc):
        return False
    kin = set(descendants(top, proc))
    handles: list[tuple[int, int, int]] = []
    try:
        for pid, start in zip(found.pids, found.starts, strict=False):
            if pid != top and pid not in kin:
                continue
            if start_ticks(pid, proc) != start or _uid_of(pid, proc) != os.getuid():
                continue
            if not segment_in_unit(_cgroup_of(pid, proc), found.unit):
                continue
            try:
                fd = os.pidfd_open(pid)
            except OSError:
                continue
            handles.append((fd, pid, start))
        if not handles:
            return False
        kin = set(descendants(top, proc))
        if (
            start_ticks(top, proc) != top_start
            or _uid_of(top, proc) != os.getuid()
            or not segment_in_unit(_cgroup_of(top, proc), found.unit)
            or not _top_matches(found, top, proc)
        ):
            return False
        valid: list[int] = []
        for fd, pid, start in handles:
            if pid != top and pid not in kin:
                continue
            if start_ticks(pid, proc) != start or _uid_of(pid, proc) != os.getuid():
                continue
            if not segment_in_unit(_cgroup_of(pid, proc), found.unit):
                continue
            valid.append(fd)
        if not valid:
            return False
        for fd in valid:
            with contextlib.suppress(OSError):
                signal.pidfd_send_signal(fd, signal.SIGTERM)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + FOUND_KILL_AFTER
        futures: dict[int, asyncio.Future[None]] = {}
        for fd in valid:
            future: asyncio.Future[None] = loop.create_future()

            def _ready(_fd: int = fd, _future: asyncio.Future[None] = future) -> None:
                loop.remove_reader(_fd)
                if not _future.done():
                    _future.set_result(None)

            loop.add_reader(fd, _ready)
            futures[fd] = future
        try:
            pending: set[asyncio.Future[None]] = set(futures.values())
            while pending:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                _done, pending = await asyncio.wait(pending, timeout=remaining)
        finally:
            for fd in futures:
                loop.remove_reader(fd)
        alive = {fd for fd, future in futures.items() if not future.done()}
        for fd in alive:
            with contextlib.suppress(OSError):
                signal.pidfd_send_signal(fd, signal.SIGKILL)
        return True
    finally:
        for fd, _pid, _start in handles:
            with contextlib.suppress(OSError):
                os.close(fd)


def _top_matches(found: FoundTestRecord, top: int, proc: Path) -> bool:
    """Whether `top` is still in the worktree and runs the found test's command."""
    try:
        cwd = str((proc / str(top) / "cwd").readlink())
        argv = (proc / str(top) / "cmdline").read_bytes().decode(errors="replace").split("\0")
        argv = [part for part in argv if part]
    except OSError:
        return False
    return (cwd == found.worktree or cwd.startswith(found.worktree + os.sep)) and _same_argv(
        argv, found.argv
    )
