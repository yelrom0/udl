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
from udl.hosts.shell import HostShell, scope_of, unit_name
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


__all__ = ["JobLike", "Measures", "Reaper", "Reason", "due", "end_run", "end_unit", "unit_for"]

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


@dataclass(frozen=True)
class Measures:
    """What the reaper knows about one running job at a moment."""

    cpu_ns: int = 0
    """CPU time used by the unit, in nanoseconds."""
    cpu_seconds: float | None = None
    """CPU time used, when a caller has it in seconds (takes precedence over `cpu_ns`)."""
    sampled_at: datetime | None = None
    """When `cpu_ns` was read (None: `now`)."""
    quiet_minutes: int = 10
    """How long under 1 % of one core counts as quiet."""
    waited: bool = True
    """Whether the call that waited for the job is still there."""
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
    if measures.waited is False:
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
        if cpu_seconds is None:
            cpu_seconds = float(measures.cpu_ns) / 1_000_000_000
        if cpu_seconds / max(elapsed.total_seconds(), 1e-9) < 0.01:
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
    if current != invocation:
        return False
    await shell.run(
        ["systemctl", "--user", "stop", scope_of(unit)],
        within=timedelta(seconds=30),
        check=False,
    )
    return True


async def end_unit(shell: HostShell, unit: str) -> bool:
    """End a unit udl made for a job whose record is at hand, by its unit name.

    The name is checked first; the invocation is read from systemd and passed through the same
    `end_run` check, so a unit that is not udl's or has been replaced is never stopped."""
    suffix = unit.rsplit("-", 1)[-1]
    if not suffix or any(char in _BAD_UNIT_CHARS for char in unit):
        raise NotAllowed("refusing to end a run with an invalid unit name")
    if not _UNIT_PATTERN.fullmatch(unit):
        raise NotAllowed(f"refusing to end a run of {unit!r}: it is not a udl test or gate unit")
    shown = await shell.run(
        ["systemctl", "--user", "show", "--property=InvocationID", "--value", scope_of(unit)],
        within=timedelta(seconds=30),
        check=False,
    )
    invocation = (shown.stdout or "").strip()
    if not invocation:
        return False
    fake_id = UUID(int=int(suffix, 16) << (128 - 4 * len(suffix)))
    job = _UnitJob(
        id=fake_id,
        project="",
        task="",
        agent="",
        purpose=GatePurpose.TEST if unit.startswith("udl-test-") else GatePurpose.PUSH,
        unit=unit,
        invocation=invocation,
        started_at=None,
        state=GateState.RUNNING,
        minutes=10,
    )
    return await end_run(shell, job)


@dataclass(frozen=True)
class _UnitJob:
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

    async def recover(self) -> None:
        """End udl units of this host whose job is no longer active after a restart."""
        from udl.plugins.apps.orch import records as stored

        shell = await self._service.hosts.shell("local")
        listed = await shell.run(
            [
                "systemctl",
                "--user",
                "list-units",
                "--type=scope",
                "--all",
                "--plain",
                "--no-legend",
                "udl-*",
            ],
            within=timedelta(seconds=30),
            check=False,
        )
        active = {
            (job.unit or unit_for(job))
            for job in await stored.GateJobRecords(self._records).unfinished()
        }
        for line in (listed.stdout or "").splitlines():
            name = line.strip().split(" ", 1)[0]
            unit = name.removesuffix(".scope")
            if not (unit.startswith("udl-test-") or unit.startswith("udl-gate-")):
                continue
            if unit in active:
                continue
            with contextlib.suppress(NotAllowed):
                await end_unit(shell, unit)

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
        for job in await job_records.running():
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
            try:
                cpu_ns = int((shown.stdout or "0").strip() or 0)
            except ValueError:
                cpu_ns = 0
            task = await tasks.task(job.project, job.task)
            measures = Measures(
                cpu_ns=cpu_ns,
                quiet_minutes=self._settings.test_quiet_minutes,
                waited=job.waited,
                task_state=None if task is None else str(task.state),
                task_assignee=None if task is None else task.assignee,
                gate_minutes=self._settings.gate_minutes,
            )
            reason = due(job, measures, now)
            if reason is None:
                continue
            ended = await end_run(shell, job)
            if not ended:
                continue
            with contextlib.suppress(Exception):
                await self._gates.stop(job.id, reason)
