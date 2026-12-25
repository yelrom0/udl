"""Typed access to GateJobs' inner steps for its tests (63.1)."""

# System Imports
import asyncio
from datetime import timedelta
from uuid import UUID

# Local Imports
from udl.plugins.apps.orch import workspace
from udl.plugins.apps.orch.dispatcher import Dispatcher, Telling
from udl.plugins.apps.orch.gate_jobs import GateJobs
from udl.plugins.apps.orch.models import GateState, WaitKind
from udl.plugins.apps.orch.records import AgentSession, GateJob, Task


async def execute(gates: GateJobs, queued: GateJob) -> None:
    await gates._execute(queued)  # pyright: ignore[reportPrivateUsage]


async def end(
    gates: GateJobs,
    job: GateJob,
    *,
    state: GateState,
    why: str = "",
    exit_code: int | None = None,
    output: str = "",
    pull: str = "",
) -> GateJob:
    return await gates._end(  # pyright: ignore[reportPrivateUsage]
        job,
        state=state,
        why=why,
        exit_code=exit_code,
        output=output,
        pull=pull,
    )


async def reap_changed(gates: GateJobs) -> bool:
    return await gates._reap_changed()  # pyright: ignore[reportPrivateUsage]


async def schedule(gates: GateJobs) -> None:
    await gates._schedule()  # pyright: ignore[reportPrivateUsage]


async def watch_tasks(gates: GateJobs) -> None:
    await gates._watch_tasks()  # pyright: ignore[reportPrivateUsage]


async def run_running(
    gates: GateJobs, running: GateJob, lane: workspace.GateLane, within: timedelta
) -> None:
    await gates._run_running(running, lane, within)  # pyright: ignore[reportPrivateUsage]


async def emit(gates: GateJobs, job: GateJob, *, ended: bool = False) -> None:
    if ended:
        await gates._emit_ended(job)  # pyright: ignore[reportPrivateUsage]
    else:
        await gates._emit_started(job)  # pyright: ignore[reportPrivateUsage]


def forget(gates: GateJobs, job_id: UUID, task: asyncio.Task[None]) -> None:
    gates._forget(job_id, task)  # pyright: ignore[reportPrivateUsage]


async def what_changed(
    dispatcher: Dispatcher, task: Task, session: AgentSession, telling: Telling
) -> tuple[str | None, AgentSession, WaitKind | None, bool]:
    return await dispatcher._what_changed(  # pyright: ignore[reportPrivateUsage]
        task, session, telling
    )


async def next_prompt(
    dispatcher: Dispatcher, task: Task, session: AgentSession, telling: Telling
) -> tuple[str | None, AgentSession, str, WaitKind | None]:
    return await dispatcher._next_prompt(  # pyright: ignore[reportPrivateUsage]
        task, session, telling
    )


def books(
    gates: GateJobs,
) -> tuple[
    tuple[dict[tuple[str, str], asyncio.Lock], dict[tuple[str, str], int]],
    tuple[dict[UUID, asyncio.Event], dict[UUID, int]],
    tuple[dict[UUID, asyncio.Task[None]], dict[UUID, str]],
]:
    return (
        (gates._locks, gates._lock_waiters),  # pyright: ignore[reportPrivateUsage]
        (gates._events_by_job, gates._waiters),  # pyright: ignore[reportPrivateUsage]
        (gates._tasks, gates._task_hosts),  # pyright: ignore[reportPrivateUsage]
    )
