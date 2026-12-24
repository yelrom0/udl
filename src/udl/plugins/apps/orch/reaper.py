"""Reaping runs udl started (63.7): a pure `due` rule and the one function that ends a run.

A run is ended only by the unit udl made for it, and only while that unit is still the same
invocation udl started. No process id, unit name or command from a caller is accepted.
"""

# System Imports
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, Literal, Protocol
from uuid import UUID

# Package Imports
from udl.errors import NotAllowed
from udl.hosts.shell import HostShell, LocalShell, scope_of, unit_name
from udl.plugins.apps.orch.models import GatePurpose, GateState

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from udl.clock import Clock
    from udl.core.service import UDLService
    from udl.plugins.apps.base import AppRecords
    from udl.plugins.apps.orch.gate_jobs import GateJobs


class SettingsLike(Protocol):
    """The two settings the reaper reads."""

    gate_minutes: int
    test_quiet_minutes: int


__all__ = ["JobLike", "Measures", "Reaper", "Reason", "due", "end_run", "unit_for"]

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

    Answers whether the unit was stopped. Refuses (without running anything) a unit name that is
    not this job's, or an invocation that is empty or no longer the unit's."""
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
                await end_run(shell, job)
            except Exception:
                log.warning("ending orphaned unit of job %s", job.id, exc_info=True)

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

    async def tick(self) -> None:
        """Check every running job once and end those that are due."""
        from udl.plugins.apps.orch import records as stored

        job_records = stored.GateJobRecords(self._records)
        tasks = stored.TaskRecords(self._records)
        now = self._clock.now()
        running = await job_records.running()
        alive = {job.id for job in running}
        self._samples = {key: value for key, value in self._samples.items() if key in alive}
        for job in running:
            try:
                unit = unit_for(job)
                shell = await self._service.hosts.shell(job.host)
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
                raw = (shown.stdout or "").strip()
                cpu_ns: int | None
                try:
                    cpu_ns = int(raw) if raw and raw != "[not set]" else None
                except ValueError:
                    cpu_ns = None
                window_seconds: float | None = None
                if cpu_ns is not None:
                    samples = self._samples.setdefault(job.id, [])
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
                    gate_minutes=self._settings.gate_minutes,
                )
                reason = due(job, measures, now)
                if reason is None:
                    continue
                await self._gates.stop(job.id, reason)
                self._samples.pop(job.id, None)
            except Exception:
                log.warning("reaping gate job %s", job.id, exc_info=True)
