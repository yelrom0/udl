"""Reaping runs udl started (63.7): a pure `due` rule and the one function that ends a run.

A run is ended only by the unit udl made for it, and only while that unit is still the same
invocation udl started. No process id, unit name or command from a caller is accepted.
"""

# System Imports
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal, Protocol
from uuid import UUID

# Package Imports
from udl.errors import NotAllowed
from udl.hosts.shell import HostShell, scope_of, unit_name
from udl.plugins.apps.orch.models import GatePurpose, GateState

__all__ = ["JobLike", "Measures", "Reason", "due", "end_run", "unit_for"]

type Reason = Literal["time", "quiet", "left", "task", "memory"]

_ENDED_TASK_STATES: Final = frozenset({"cancelled", "blocked", "merged", "done", "moved"})
_UNIT_PATTERN: Final = re.compile(r"^udl-(?:gate|test)-[A-Za-z0-9:_.-]+$")
_BAD_UNIT_CHARS: Final = frozenset(" \t\r\n*?[]{}")


class JobLike(Protocol):
    """What `due` and `end_run` need of a job record."""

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
