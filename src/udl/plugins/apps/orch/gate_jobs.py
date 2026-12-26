"""Gate jobs (63.1): pushes queue a gate job and answer at once; the dispatcher runs it.

A job is kept in `GateJob` records so a queued or running gate survives a restart: a job that
was running when udl stopped is given back once, and one that was interrupted twice is failed.
"""

# System Imports
import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4

# Package Imports
from udl.clock import Clock
from udl.core.service import UDLService
from udl.errors import GateCapped, NotAllowed, PluginFailed, ToolUnavailable, UDLError
from udl.hosts import Host
from udl.hosts.container import (
    choose_engine,
    cleanup_ended_containers,
    cleanup_ended_networks,
    cleanup_ended_task_volumes,
    container_hosts,
    udl_id,
)
from udl.hosts.images import cleanup_old_images, is_digest
from udl.hosts.services import ServiceLike
from udl.hosts.shell import HostShell, LocalShell, ResourceLimits, enforces, unit_name
from udl.plugins.apps.base import AppEvents, AppRecords
from udl.plugins.apps.orch import guard_plan, job_tmp, workspace
from udl.plugins.apps.orch import reaper as reaper_module
from udl.plugins.apps.orch.events import GATE_ENDED, GATE_STARTED, GateEnded, GateStarted
from udl.plugins.apps.orch.guard_runs import (
    GuardResult,
    GuardState,
    StepNotRun,
    run_plan,
)
from udl.plugins.apps.orch.models import (
    BLOCKED,
    CANCELLED,
    DONE,
    MERGED,
    GateInfo,
    GatePurpose,
    GateRun,
    GateState,
    GateSummary,
    Guard,
    PushResult,
)
from udl.plugins.apps.orch.records import (
    GateJob,
    GateJobRecords,
    Project,
    ProjectRecords,
    Repo,
    RepoRecords,
    Task,
    TaskRecords,
)
from udl.process import ProcessResult

log = logging.getLogger(__name__)

POLL_SECONDS: float = 1.0
"""How often the gate worker looks for queued work when it is not woken directly."""

IDLE_SECONDS: float = 10.0
"""How often an idle gate worker looks for a job another process stored."""

_RepoOf = Callable[[Task], Awaitable[Repo]]
_Held = Callable[[str], Awaitable[bool]]


class GuardChangedWorktree(Exception):
    """A guard changed the worktree: the job is void and names the guard."""

    def __init__(self, guard: str, problem: str, *, one_of: Sequence[str] | None = None) -> None:
        super().__init__(problem)
        self.guard = guard
        if one_of:
            names = ", ".join(f"`{name}`" for name in one_of)
            self.message = f"one of {names} changed the worktree: {problem}"
        else:
            self.message = f"the guard `{guard}` changed the worktree: {problem}"
        self.output = ""


@dataclass(frozen=True)
class PushRun:
    """What a push's guards did: the run, their results, and the guard files it changed."""

    run: GateRun
    guards: tuple[GuardResult, ...]
    guard_files: tuple[str, ...]


class _GateSettings(Protocol):
    gate_minutes: int
    gate_memory: int | None
    gates_per_host: int
    tests_per_agent: int
    test_quiet_minutes: int


class GateJobs:
    """The gate jobs of one udl: submit, wait, stop, and the worker that runs them."""

    def __init__(
        self,
        records: AppRecords,
        *,
        service: UDLService,
        clock: Clock,
        settings: _GateSettings,
        repo_of: _RepoOf,
        events: AppEvents | None = None,
        held: _Held | None = None,
    ) -> None:
        self._records = records
        self._jobs = GateJobRecords(records)
        self._service = service
        self._clock = clock
        self._settings = settings
        self._repo_of = repo_of
        self._events = events
        self._held = held
        self._wake = asyncio.Event()
        self._events_by_job: dict[UUID, asyncio.Event] = {}
        self._waiters: dict[UUID, int] = {}
        self._tasks: dict[UUID, asyncio.Task[None]] = {}
        self._task_hosts: dict[UUID, str] = {}
        self._task_purposes: dict[UUID, GatePurpose] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._lock_waiters: dict[tuple[str, str], int] = {}
        self._temps: dict[UUID, tuple[HostShell, str]] = {}
        self._test_lock = asyncio.Lock()
        self._stale_task: asyncio.Task[None] | None = None
        self._reaper = reaper_module.Reaper(
            records=records, clock=clock, settings=settings, service=service, gates=self
        )

    def wake(self) -> None:
        """Tell the worker to look for queued jobs now."""
        self._wake.set()

    async def submit(
        self,
        *,
        project: str,
        task: str,
        agent: str,
        host: str,
        purpose: GatePurpose,
        check: str,
        sha: str,
        origin_sha: str,
        base: str = "",
        title: str,
        body: str,
        args: list[str] | None = None,
        minutes: int = 10,
        waited: bool = True,
    ) -> GateJob:
        """Queue a gate job, or take the slot of the task's waiting one (63.1)."""

        def updated_from(existing: GateJob) -> GateJob:
            return existing.model_copy(
                update={
                    "agent": agent,
                    "host": host,
                    "purpose": purpose,
                    "check": check,
                    "title": title,
                    "body": body,
                    "origin_sha": origin_sha,
                    "base": base,
                }
            )

        key = (project, task)
        lock = self._locks.setdefault(key, asyncio.Lock())
        self._lock_waiters[key] = self._lock_waiters.get(key, 0) + 1
        try:
            async with lock:
                existing = (
                    None if purpose is GatePurpose.TEST else await self._jobs.active(project, task)
                )
                now = self._clock.now()
                if existing is not None:
                    if existing.sha == sha:
                        same = existing.purpose is purpose and existing.check == check
                        promote = (
                            existing.purpose is GatePurpose.CHECKS
                            and existing.check == "gate"
                            and purpose is GatePurpose.PUSH
                        )
                        answer = (
                            existing.purpose is GatePurpose.PUSH
                            and purpose is GatePurpose.CHECKS
                            and check == "gate"
                        )
                        if not (same or promote or answer):
                            raise NotAllowed(
                                f"The task already has a {existing.purpose.value} job "
                                f"{existing.id} ({existing.check})",
                                hint="Wait for it to end, or stop it with `orch_stop_gate`.",
                            )
                        if answer:
                            return existing
                        updated = updated_from(existing)
                        for _ in range(5):
                            if await self._records.swap(existing, updated):
                                self.wake()
                                return updated
                            fresh = await self._jobs.job(existing.id)
                            if fresh is None:
                                existing = None
                                break
                            if fresh.state not in (
                                GateState.WAITING,
                                GateState.RUNNING,
                            ):
                                return fresh
                            existing = fresh
                            updated = updated_from(existing)
                    else:
                        with contextlib.suppress(NotAllowed):
                            await self.stop(existing.id, "replaced by a newer push")
                job = GateJob(
                    project=project,
                    task=task,
                    agent=agent,
                    host=host,
                    purpose=purpose,
                    check=check,
                    sha=sha,
                    origin_sha=origin_sha,
                    base=base,
                    state=GateState.WAITING,
                    title=title,
                    body=body,
                    queued_at=now,
                    args=list(args or []),
                    minutes=minutes,
                    waited=waited,
                )
                if purpose is GatePurpose.TEST:
                    async with self._test_lock:
                        active_tests = [
                            one
                            for one in await self._jobs.unfinished()
                            if one.purpose is GatePurpose.TEST and one.agent == agent
                        ]
                        if len(active_tests) >= self._settings.tests_per_agent:
                            named = ", ".join(str(one.id) for one in active_tests)
                            count = len(active_tests)
                            word = "test" if count == 1 else "tests"
                            raise NotAllowed(
                                f"{agent!r} already has {count} {word} running: {named}",
                                hint=(
                                    "Wait for one to end, or stop the test job with "
                                    "`orch_stop_gate`."
                                ),
                            )
                        saved = await self._jobs.save(job)
                else:
                    saved = await self._jobs.save(job)
                active = await self._jobs.active_jobs(project=project, task=task)
                if len(active) > 1:
                    winner = min(active, key=lambda one: (one.queued_at, one.created_at, one.id))
                    if winner.id != saved.id:
                        with contextlib.suppress(NotAllowed):
                            await self.stop(saved.id, f"replaced by {winner.id}")
                        return winner
                    for other in active:
                        if other.id != saved.id:
                            with contextlib.suppress(NotAllowed):
                                await self.stop(other.id, f"replaced by {winner.id}")
                self.wake()
                return saved
        finally:
            remaining = self._lock_waiters.get(key, 1) - 1
            if remaining <= 0:
                self._lock_waiters.pop(key, None)
                self._locks.pop(key, None)
            else:
                self._lock_waiters[key] = remaining

    async def passed_gate(
        self,
        *,
        project: str,
        task: str,
        host: str,
        sha: str,
        base: str,
        repo: Repo | None = None,
        task_record: Task | None = None,
        shell: HostShell | None = None,
    ) -> GateJob | None:
        """A passed `gate` job for the same commit, host and base (63.2), newest first; with
        the repo, task and shell, only when all guards of today's plan passed for it."""
        needed: list[guard_plan.PlacedGuard] = []
        found_project: Project | None = None
        if repo is not None and task_record is not None and shell is not None:
            found_project = await ProjectRecords(self._records).project(project)
            if found_project is None:
                found_project = Project(name=project, title=project)
            placed = guard_plan.guards_of(found_project, repo)
            changed = await guard_plan.changed_files(shell, task_record.worktree or "", base)
            a_plan = guard_plan.plan(placed, changed)
            needed = [guard for step in a_plan.steps for guard in step.guards]
        found = await self._jobs.jobs(
            project=project,
            task=task,
            host=host,
            state=GateState.PASSED,
        )
        for one in found:
            if (
                one.purpose is not GatePurpose.TEST
                and one.check == "gate"
                and one.sha == sha
                and one.base == base
            ):
                if one.guards and needed and found_project is not None and repo is not None:
                    passed = {
                        guard.fingerprint
                        for guard in one.guards
                        if guard.state is GuardState.PASSED and guard.fingerprint
                    }
                    if not all(
                        guard_plan.guard_fingerprint(guard.guard, found_project, repo) in passed
                        for guard in needed
                    ):
                        continue
                return one
        return None

    async def run_now(self, job_id: UUID) -> GateJob | None:
        """Run a queued job in this process now (a udl that does not serve, 63.2)."""
        job = await self._jobs.job(job_id)
        if job is None:
            return None
        if job.state is GateState.WAITING:
            await self._execute(job)
        return await self._jobs.job(job_id)

    async def ahead(self, job: GateJob) -> int:
        """How many active jobs are before `job` on its host."""
        if job.state not in (GateState.WAITING, GateState.RUNNING):
            return 0
        active: list[GateJob] = []
        for state in (GateState.WAITING, GateState.RUNNING):
            active.extend(await self._jobs.jobs(host=job.host, state=state))
        order = (job.queued_at, job.created_at)
        return sum(
            1 for one in active if one.id != job.id and (one.queued_at, one.created_at) < order
        )

    async def wait(self, job_id: UUID, *, within: timedelta) -> GateJob | None:
        """Wait until `job_id` has ended, or `within` passes: while it is waiting, that runs
        from this call; once it is running, from its `started_at`. Answer its newest record."""
        waiting_deadline = self._clock.now() + within
        deadline: datetime | None = None
        last_touch: datetime | None = None
        self._waiters[job_id] = self._waiters.get(job_id, 0) + 1
        try:
            while True:
                found = await self._jobs.job(job_id)
                if found is None:
                    return None
                if found.state not in (GateState.WAITING, GateState.RUNNING):
                    return found
                now = self._clock.now()
                if last_touch is None or now - last_touch >= timedelta(seconds=20):
                    await self._mark_waited(found, now)
                    last_touch = now
                if found.state is GateState.WAITING and now >= waiting_deadline:
                    return await self._mark_unwaited(found)
                if found.state is GateState.RUNNING:
                    if deadline is None:
                        deadline = (found.started_at or self._clock.now()) + within
                    if self._clock.now() >= deadline:
                        return await self._mark_unwaited(found)
                event = self._events_by_job.setdefault(job_id, asyncio.Event())
                remaining = (
                    waiting_deadline - self._clock.now()
                    if found.state is GateState.WAITING
                    else (
                        deadline - self._clock.now()
                        if deadline is not None
                        else timedelta(seconds=POLL_SECONDS)
                    )
                )
                pause = max(0.0, min(POLL_SECONDS, remaining.total_seconds()))
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(event.wait(), timeout=pause)
                event.clear()
        finally:
            remaining = self._waiters.get(job_id, 1) - 1
            if remaining <= 0:
                self._waiters.pop(job_id, None)
                self._events_by_job.pop(job_id, None)
            else:
                self._waiters[job_id] = remaining

    async def _mark_waited(self, job: GateJob, at: datetime) -> None:
        """Write `waited_at` on a job another process may have changed, retrying the swap."""
        current = job
        for _ in range(5):
            if current.state not in (GateState.WAITING, GateState.RUNNING):
                return
            candidate = current.model_copy(update={"waited_at": at})
            if await self._records.swap(current, candidate):
                return
            fresh = await self._jobs.job(current.id)
            if fresh is None:
                return
            current = fresh

    async def _mark_unwaited(self, job: GateJob) -> GateJob:
        """Write `waited=False` when this call stops waiting because its own time is over."""
        current = job
        for _ in range(5):
            if current.state not in (GateState.WAITING, GateState.RUNNING):
                return current
            if not current.waited:
                return current
            candidate = current.model_copy(update={"waited": False})
            if await self._records.swap(current, candidate):
                return candidate
            fresh = await self._jobs.job(current.id)
            if fresh is None:
                return current
            current = fresh
        return current

    def _finished(self, job_id: UUID) -> None:
        event = self._events_by_job.get(job_id)
        if event is not None:
            event.set()

    async def stop(self, job_id: UUID, reason: str = "") -> GateJob | None:
        """Stop a waiting or running job, answering its record."""
        found = await self._jobs.job(job_id)
        if found is None:
            return None
        if found.state not in (GateState.WAITING, GateState.RUNNING):
            raise NotAllowed(
                f"The gate job {job_id} has already ended ({found.state.value})",
                hint="List the jobs with `udl orch gates list`.",
            )
        stopped = await self._end(
            found, state=GateState.STOPPED, why=reason or "stopped by a person"
        )
        running = self._tasks.get(job_id)
        if running is not None and not running.done():
            running.cancel()
        await self._stop_unit_for(found)
        if running is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await running
        self._finished(job_id)
        fresh = await self._jobs.job(job_id)
        return fresh if fresh is not None else stopped

    async def _stop_unit_for(self, job: GateJob) -> str:
        """Stop the units of a running job (one for each running guard, or its own), then run
        its repo's clean-up once (best effort)."""
        if job.started_at is None:
            return ""
        try:
            from udl.plugins.apps.orch import reaper

            task = await TaskRecords(self._records).task(job.project, job.task)
            if task is None:
                return ""
            repo = await self._repo_of(task)
            shell = await self._service.hosts.shell(job.host)
            if not job.guards:
                said = await workspace.stop_gate_unit(
                    shell,
                    job=job,
                    cleanup=repo.gate_cleanup,
                    path=task.worktree or "",
                )
            else:
                parts: list[str] = []
                for run in reaper.runs_of(job):
                    part = await workspace.stop_gate_unit(
                        shell, job=run, cleanup=None, path=task.worktree or ""
                    )
                    if part.strip():
                        parts.append(part)
                if repo.gate_cleanup is not None:
                    part = await workspace.stop_gate_unit(
                        shell,
                        job=None,
                        cleanup=repo.gate_cleanup,
                        path=task.worktree or "",
                    )
                    if part.strip():
                        parts.append(part)
                said = "\n".join(parts)
            if said.strip():
                await self._note_output(job.id, said)
            return said
        except Exception:
            log.warning("stopping gate job %s's unit", job.id, exc_info=True)
            return ""

    async def _note_output(self, job_id: UUID, said: str) -> None:
        """Add what a stop found to the job's output, once."""
        for _ in range(5):
            fresh = await self._jobs.job(job_id)
            if fresh is None or said in fresh.output:
                return
            text = f"{fresh.output}\n{said}" if fresh.output.strip() else said
            updated = fresh.model_copy(update={"output": self._service.mask_secrets(text)})
            if await self._records.swap(fresh, updated):
                return

    async def _remember_invocation(self, job_id: UUID, unit: str, invocation: str) -> None:
        """Store the unit's InvocationID on the running job, or on its guard's line (so only
        that run can be ended); two guards that start together never lose each other's."""
        for _ in range(5):
            fresh = await self._jobs.job(job_id)
            if fresh is None or fresh.state is not GateState.RUNNING:
                return
            if not fresh.guards:
                updated = fresh.model_copy(update={"unit": unit, "invocation": invocation})
            else:
                lines = [
                    one.model_copy(update={"invocation": invocation}) if one.unit == unit else one
                    for one in fresh.guards
                ]
                updated = fresh.model_copy(update={"guards": lines})
            if await self._records.swap(fresh, updated):
                return

    def has_waiter(self, job_id: UUID) -> bool:
        """Whether a call is still waiting for `job_id`."""
        return self._waiters.get(job_id, 0) > 0

    async def run(self, stop: asyncio.Event) -> None:
        """Run queued jobs until `stop` is set (the dispatcher starts this)."""
        watcher: asyncio.Task[None] | None = None
        if self._events is not None:
            watcher = asyncio.create_task(self._watch_tasks())
        reaper_task = asyncio.create_task(self._reaper.run(stop))
        recovered = False
        try:
            while not stop.is_set():
                active = False
                if not recovered:
                    try:
                        await self.recover()
                        recovered = True
                    except Exception:
                        log.warning("recovering gate jobs", exc_info=True)
                if recovered:
                    try:
                        active = await self._reap_changed()
                        await self._schedule()
                    except Exception:
                        log.warning("scheduling gate jobs", exc_info=True)
                self._wake.clear()
                waiting = asyncio.ensure_future(self._wake.wait())
                stopping = asyncio.ensure_future(stop.wait())
                delay = POLL_SECONDS if (not recovered or active or self._tasks) else IDLE_SECONDS
                ticking = asyncio.ensure_future(self._clock.sleep(timedelta(seconds=delay)))
                try:
                    await asyncio.wait(
                        {waiting, stopping, ticking},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    for task in (waiting, stopping, ticking):
                        task.cancel()
                    await asyncio.gather(waiting, stopping, ticking, return_exceptions=True)
                    current = asyncio.current_task()
                    if current is not None and current.cancelling():
                        raise asyncio.CancelledError
                if stop.is_set():
                    break
        finally:
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            reaper_task.cancel()
            await asyncio.gather(reaper_task, return_exceptions=True)
            for task in list(self._tasks.values()):
                task.cancel()
            if self._tasks:
                await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    async def _watch_tasks(self) -> None:
        """Wake the worker when a task changes, so a stopped task's job is reaped at once."""
        events = self._events
        if events is None:
            return
        try:
            async with events.subscribe("orch.task.changed") as subs:
                async for _ in subs:
                    self.wake()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("watching task changes for gate jobs", exc_info=True)

    async def _remember_resolved_image(
        self,
        project_name: str,
        repo_name: str,
        guard_name: str,
        old_image: str,
        new_image: str,
        tag: str,
    ) -> None:
        """Write a tag's resolved digest back to the guard that still has that tag, with swap."""
        for _ in range(5):
            repo = await RepoRecords(self._records).repo(project_name, repo_name)
            if repo is not None:
                stored = repo.guards.get(guard_name)
                if isinstance(stored, Guard):
                    if stored.image != old_image:
                        return
                    updated = stored.model_copy(update={"image": new_image, "image_tag": tag})
                    candidate = repo.model_copy(
                        update={"guards": {**repo.guards, guard_name: updated}}
                    )
                    if await self._records.swap(repo, candidate):
                        return
                    continue
            project = await ProjectRecords(self._records).project(project_name)
            if project is not None:
                stored = project.guards.get(guard_name)
                if isinstance(stored, Guard):
                    if stored.image != old_image:
                        return
                    updated = stored.model_copy(update={"image": new_image, "image_tag": tag})
                    candidate = project.model_copy(
                        update={"guards": {**project.guards, guard_name: updated}}
                    )
                    if await self._records.swap(project, candidate):
                        return
                    continue
            return

    async def _last_image_use(self) -> dict[str, datetime]:
        """The newest end time of each image any guard run used (for cleanup by last use)."""
        used: dict[str, datetime] = {}
        for job in await self._jobs.jobs(limit=500):
            at = job.ended_at or job.queued_at
            for one in job.guards:
                if not one.image:
                    continue
                current = used.get(one.image)
                if current is None or at > current:
                    used[one.image] = at
        return used

    async def _clean_containers_on(self, host: Host, owner: str, finished: set[str]) -> None:
        """Remove stale guard containers on one host, with its own time limit and try."""
        try:
            shell = await asyncio.wait_for(self._service.hosts.shell(host.name), timeout=15)
            engine = await asyncio.wait_for(choose_engine(shell, host.container_engine), timeout=15)
            active = {str(one.id) for one in await self._jobs.running()}
            await asyncio.wait_for(
                cleanup_ended_containers(
                    shell, engine=engine.binary, active_jobs=active, owner_id=owner
                ),
                timeout=60,
            )
            await asyncio.wait_for(
                cleanup_ended_task_volumes(
                    shell, engine=engine.binary, owner_id=owner, finished=finished
                ),
                timeout=60,
            )
            await asyncio.wait_for(
                cleanup_ended_networks(
                    shell, engine=engine.binary, active_jobs=active, owner_id=owner
                ),
                timeout=60,
            )
            await asyncio.wait_for(
                cleanup_old_images(
                    shell,
                    engine=engine.binary,
                    owner_id=owner,
                    last_used=await self._last_image_use(),
                ),
                timeout=60,
            )
        except Exception:
            log.warning("removing stale guard containers on %s", host.name, exc_info=True)

    async def _remove_stale_containers(self) -> None:
        """Remove this udl's guard containers left by jobs that ended with the old process."""
        owner = udl_id()
        names = container_hosts()
        if not names:
            return
        try:
            hosts = [one for one in await self._service.hosts.all() if one.name in names]
            projects = ProjectRecords(self._records)
            finished: set[str] = set()
            for project in await projects.projects():
                for task in await TaskRecords(self._records).tasks(project.name):
                    if task.state in (MERGED, DONE, CANCELLED):
                        finished.add(f"{project.name}/{task.key}")
        except Exception:
            log.warning("listing hosts for stale guard containers", exc_info=True)
            return
        await asyncio.gather(*(self._clean_containers_on(one, owner, finished) for one in hosts))

    async def recover(self) -> None:
        """Give back jobs that were running when udl stopped; fail one stopped twice."""
        try:
            await self._reaper.recover()
        except Exception:
            log.warning("recovering gate jobs", exc_info=True)
        if self._stale_task is None or self._stale_task.done():
            self._stale_task = asyncio.create_task(self._remove_stale_containers())
        running = await self._jobs.running()
        active = {one.id for one in running}
        for found in running:
            await self._stop_unit_for(found)
            kept = found.attempts >= 2
            if kept:
                await self._end(
                    found,
                    state=GateState.FAILED,
                    why="the udl that ran it stopped twice",
                )
            else:
                await self._jobs.save(
                    found.model_copy(
                        update={
                            "state": GateState.WAITING,
                            "started_at": None,
                            "why": "given back after a restart",
                            "guards": [],
                        }
                    )
                )
            task = await TaskRecords(self._records).task(found.project, found.task)
            if task is not None and task.worktree:
                try:
                    shell = await self._service.hosts.shell(found.host)
                    if not kept:
                        path = await job_tmp.folder_for(shell, found.id)
                        await job_tmp.remove(shell, path, found.id)
                    known = {
                        one.id
                        for one in await self._jobs.jobs(project=found.project, task=found.task)
                    }
                    await job_tmp.clean_task(
                        shell,
                        now=self._clock.now(),
                        project=found.project,
                        task=found.task,
                        keep_job_ids=active if kept else active - {found.id},
                        known_job_ids=known,
                    )
                except Exception:
                    log.warning("cleaning gate job %s's temporary folder", found.id, exc_info=True)

    async def _reap_changed(self) -> bool:
        """Stop jobs whose task was cancelled, blocked or moved to another agent.

        Answers whether any job is waiting or running (so the worker ticks each second)."""
        active = await self._jobs.unfinished()
        for job in active:
            task = await TaskRecords(self._records).task(job.project, job.task)
            reason = ""
            if task is None:
                reason = "the task is gone"
            elif task.state in (CANCELLED, BLOCKED):
                reason = f"the task is {task.state}"
            elif task.assignee is not None and task.assignee != job.agent:
                reason = f"the task moved to {task.assignee}"
            if reason:
                with contextlib.suppress(NotAllowed):
                    await self.stop(job.id, reason)
        return bool(active)

    async def _schedule(self) -> None:
        """Start waiting jobs up to the host's slots."""
        slots = self._settings.gates_per_host
        waiting = sorted(
            await self._jobs.jobs(state=GateState.WAITING),
            key=lambda one: (one.queued_at, one.created_at),
        )
        if not waiting:
            return
        for job in waiting:
            if job.id in self._tasks:
                continue
            if self._held is not None:
                try:
                    if await self._held(job.host):
                        continue
                except Exception:
                    log.warning("checking whether %s is held", job.host, exc_info=True)
            if job.purpose is GatePurpose.TEST:
                running_tests = [
                    one
                    for one in await self._jobs.unfinished()
                    if one.purpose is GatePurpose.TEST
                    and one.agent == job.agent
                    and (one.state is GateState.RUNNING or one.id in self._tasks)
                ]
                if len(running_tests) >= self._settings.tests_per_agent:
                    continue
            else:
                running_here = sum(
                    1
                    for job_id, task in self._tasks.items()
                    if not task.done()
                    and self._task_hosts.get(job_id) == job.host
                    and self._task_purposes.get(job_id) is not GatePurpose.TEST
                )
                db_running = sum(
                    1
                    for one in await self._jobs.running(host=job.host)
                    if one.id not in self._tasks and one.purpose is not GatePurpose.TEST
                )
                if running_here + db_running >= slots:
                    continue
            task = asyncio.create_task(self._execute(job))
            self._tasks[job.id] = task
            self._task_hosts[job.id] = job.host
            self._task_purposes[job.id] = job.purpose
            task.add_done_callback(lambda _, job_id=job.id, task=task: self._forget(job_id, task))

    def _forget(self, job_id: UUID, task: asyncio.Task[None]) -> None:
        """Drop a finished job's task from the worker's bookkeeping, if it is still its own."""
        if self._tasks.get(job_id) is not task:
            return
        self._tasks.pop(job_id, None)
        self._task_hosts.pop(job_id, None)
        self._task_purposes.pop(job_id, None)
        self.wake()

    async def _execute(self, queued: GateJob) -> None:
        """Run one job on its host's lane and record how it ended."""
        within = timedelta(minutes=self._settings.gate_minutes)
        lane = workspace.GateLane(
            self._service.db,
            host=queued.host,
            holder=f"gate-job:{queued.id}",
            clock=self._clock,
            ttl=within + workspace.GATE_MARGIN,
            slots=self._settings.gates_per_host,
        )
        holding = contextlib.nullcontext() if queued.purpose is GatePurpose.TEST else lane.held()
        try:
            async with holding:
                running: GateJob | None = None
                for _ in range(5):
                    fresh = await self._jobs.job(queued.id)
                    if fresh is None or fresh.state is not GateState.WAITING:
                        return
                    candidate = fresh.model_copy(
                        update={
                            "state": GateState.RUNNING,
                            "started_at": self._clock.now(),
                            "attempts": fresh.attempts + 1,
                            "why": "",
                        }
                    )
                    if await self._records.swap(fresh, candidate):
                        running = candidate
                        break
                if running is None:
                    return
                await self._emit_started(running)
                work = asyncio.create_task(self._run_running(running, lane, within))
                watch = asyncio.create_task(self._watch_stopped(running.id))
                try:
                    done, _ = await asyncio.wait({work, watch}, return_when=asyncio.FIRST_COMPLETED)
                    if watch in done and not work.done():
                        current = await self._jobs.job(running.id)
                        if current is None or current.state is GateState.STOPPED:
                            work.cancel()
                            await asyncio.gather(work, return_exceptions=True)
                            if current is not None:
                                await self._stop_unit_for(current)
                            return
                    await work
                finally:
                    watch.cancel()
                    await asyncio.gather(watch, return_exceptions=True)
                    if not work.done():
                        work.cancel()
                    await asyncio.gather(work, return_exceptions=True)
                current = await self._jobs.job(running.id)
                if current is not None and current.state is GateState.STOPPED:
                    await self._stop_unit_for(current)
        except asyncio.CancelledError:
            raise
        except UDLError as failed:
            current = await self._jobs.job(queued.id)
            if current is None or current.state is GateState.STOPPED:
                return
            await self._end(
                current,
                state=GateState.FAILED,
                why=failed.message,
                exit_code=failed.exit_code,
                output=failed.hint or "",
            )
        except Exception as error:
            log.exception("gate job %s failed", queued.id)
            current = await self._jobs.job(queued.id)
            if current is not None and current.state is not GateState.STOPPED:
                await self._end(
                    current,
                    state=GateState.FAILED,
                    why=f"{type(error).__name__}: {error}",
                )
        finally:
            made = self._temps.pop(queued.id, None)
            if made is not None:
                try:
                    shell, path = made
                    final = await self._jobs.job(queued.id)
                    if final is None or final.state is not GateState.FAILED:
                        await job_tmp.remove(shell, path, queued.id)
                except Exception:
                    log.warning("removing gate job %s's temporary folder", queued.id, exc_info=True)

    async def _watch_stopped(self, job_id: UUID) -> GateJob | None:
        """Look for a stop written by another process (the CLI), and answer the record."""
        while True:
            await self._clock.sleep(timedelta(seconds=POLL_SECONDS))
            current = await self._jobs.job(job_id)
            if current is None or current.state not in (GateState.WAITING, GateState.RUNNING):
                return current

    async def _make_temp(self, running: GateJob, task: Task, shell: HostShell) -> str | None:
        """Make the job's own temporary folder, and keep it for cleanup when it ends."""
        if not task.worktree:
            return None
        keep = {one.id for one in await self._jobs.unfinished()}
        known = {
            one.id for one in await self._jobs.jobs(project=running.project, task=running.task)
        }
        path = await job_tmp.create(
            shell,
            job_id=running.id,
            project=running.project,
            task=running.task,
            now=self._clock.now(),
            keep_job_ids=keep,
            known_job_ids=known,
            same_task_cleanup=True,
        )
        self._temps[running.id] = (shell, path)
        return path

    async def _store_guards(self, job_id: UUID, results: Sequence[GuardResult]) -> None:
        """Store the job's guard results through the secret masker, keeping each guard's start
        fields when a later state change does not carry them."""
        masked = [
            one.model_copy(
                update={
                    "output": self._service.mask_secrets(one.output),
                    "why": None if one.why is None else self._service.mask_secrets(one.why),
                }
            )
            for one in results
        ]
        for _ in range(5):
            fresh = await self._jobs.job(job_id)
            if fresh is None:
                return
            old_by_name = {one.name: one for one in fresh.guards}
            merged: list[GuardResult] = []
            for one in masked:
                old = old_by_name.get(one.name)
                if old is not None:
                    update: dict[str, object] = {}
                    if one.run_id is None and old.run_id is not None:
                        update["run_id"] = old.run_id
                    if not one.unit and old.unit:
                        update["unit"] = old.unit
                    if not one.invocation and old.invocation:
                        update["invocation"] = old.invocation
                    if one.started_at is None and old.started_at is not None:
                        update["started_at"] = old.started_at
                    if one.within is None and old.within is not None:
                        update["within"] = old.within
                    if not one.output and old.output and one.state is GuardState.RUNNING:
                        update["output"] = old.output
                    if update:
                        one = one.model_copy(update=update)
                merged.append(one)
            updated = fresh.model_copy(update={"guards": merged})
            if await self._records.swap(fresh, updated):
                return

    def _masked_results(self, results: Sequence[GuardResult]) -> list[GuardResult]:
        """Guard results with secrets in their text masked, as stored."""
        return [
            one.model_copy(
                update={
                    "output": self._service.mask_secrets(one.output),
                    "why": None if one.why is None else self._service.mask_secrets(one.why),
                }
            )
            for one in results
        ]

    async def _store_guard_files(self, job_id: UUID, files: Sequence[str]) -> None:
        """Store which guard files this push changed."""
        for _ in range(5):
            fresh = await self._jobs.job(job_id)
            if fresh is None:
                return
            updated = fresh.model_copy(update={"guard_files": list(files)})
            if await self._records.swap(fresh, updated):
                return

    async def _begin_guard(
        self,
        job_id: UUID,
        name: str,
        run_id: UUID,
        unit: str,
        started_at: datetime,
        within: int | None = None,
    ) -> None:
        """Write a guard's run id, unit and start on its line before its process starts."""
        for _ in range(5):
            fresh = await self._jobs.job(job_id)
            if fresh is None:
                return
            lines = [
                one.model_copy(
                    update={
                        "state": GuardState.RUNNING,
                        "run_id": run_id,
                        "unit": unit,
                        "started_at": started_at,
                        "within": within,
                    }
                )
                if one.name == name
                else one
                for one in fresh.guards
            ]
            updated = fresh.model_copy(update={"guards": lines})
            if await self._records.swap(fresh, updated):
                return

    async def _reused_guards(self, job: GateJob) -> dict[str, GuardResult]:
        """Guard results that passed before for the same commit, base, host and settings."""
        found: dict[str, GuardResult] = {}
        history = await self._jobs.jobs(project=job.project, task=job.task)
        for previous in history:
            if (
                previous.id == job.id
                or previous.purpose is not GatePurpose.PUSH
                or previous.host != job.host
                or previous.sha != job.sha
                or previous.base != job.base
                or previous.state in (GateState.VOID, GateState.WAITING, GateState.RUNNING)
            ):
                continue
            for one in previous.guards:
                if (
                    one.state is GuardState.PASSED
                    and one.fingerprint
                    and one.fingerprint not in found
                ):
                    found[one.fingerprint] = one
        return found

    async def run_push_guards(
        self,
        job: GateJob,
        task: Task,
        *,
        repo: Repo,
        host: Host,
        shell: HostShell,
        lane: workspace.GateLane | None,
        within: timedelta,
        tmp_dir: str | None = None,
        persist: bool = True,
        only: str | None = None,
    ) -> PushRun:
        """Run the push guards of `job`'s repo in order and side by side within a step; a failed
        required guard stops the rest and raises NotAllowed naming it."""
        project = await ProjectRecords(self._records).project(job.project)
        if project is None:
            project = Project(name=job.project, title=job.project)
        placed = guard_plan.guards_of(project, repo)
        touched: list[str] = []
        if only is not None:
            chosen = next((one for one in placed if one.name == only), None)
            if chosen is None:
                raise NotAllowed(f"the repo has no guard {only!r}")
            a_plan = guard_plan.GuardPlan(
                steps=(guard_plan.Step(number=chosen.guard.step, guards=(chosen,)),),
                left_out=(),
            )
        else:
            changed = await guard_plan.changed_files(shell, task.worktree or "", job.base)
            touched = [file for file in changed if guard_plan.matches(project.guard_files, [file])]
            if persist:
                await self._store_guard_files(job.id, touched)
            a_plan = guard_plan.plan(placed, changed)
        held_lane = lane
        if held_lane is None:
            held_lane = workspace.GateLane(
                self._service.db,
                host=host.name,
                holder=f"gate-job:{job.id}",
                clock=self._clock,
                ttl=within + workspace.GATE_MARGIN,
                slots=self._settings.gates_per_host,
            )

        async def on_change(results: list[GuardResult]) -> None:
            if persist:
                await self._store_guards(job.id, results)

        reuse = await self._reused_guards(job) if only is None else {}
        stopped_names: set[str] = set()

        async def run_one(chosen: guard_plan.PlacedGuard) -> GuardResult:
            guard = chosen.guard
            run_in, image = guard_plan.effective_run_in(guard, project, repo)
            fingerprint = guard_plan.guard_fingerprint(guard, project, repo)
            if only is None and fingerprint in reuse:
                old = reuse[fingerprint]
                return GuardResult(
                    name=chosen.name,
                    title=guard.title,
                    source=chosen.source,
                    step=guard.step,
                    required=guard.required,
                    state=GuardState.PASSED,
                    exit_code=old.exit_code,
                    seconds=old.seconds,
                    ran_on=old.ran_on,
                    output=old.output,
                    used_again=True,
                    fingerprint=fingerprint,
                )
            run_id = uuid4()
            started_at = self._clock.now()
            unit = unit_name("udl-gate", task.project, task.key, run_id.hex[:8])
            minutes = guard.within or self._settings.gate_minutes
            if persist:
                await self._begin_guard(job.id, chosen.name, run_id, unit, started_at, guard.within)
            view = job.model_copy(
                update={
                    "id": run_id,
                    "unit": unit,
                    "invocation": "",
                    "started_at": started_at,
                    "state": GateState.RUNNING,
                    "minutes": minutes,
                }
            )

            async def provider() -> GateJob | None:
                fresh = await self._jobs.job(job.id)
                if fresh is None:
                    return view
                line = next((one for one in fresh.guards if one.run_id == run_id), None)
                if line is None:
                    return view
                return fresh.model_copy(
                    update={
                        "id": run_id,
                        "unit": line.unit,
                        "invocation": line.invocation,
                        "started_at": line.started_at or started_at,
                        "minutes": line.within or minutes,
                    }
                )

            async def remember(invocation: str) -> None:
                if persist:
                    await self._remember_invocation(job.id, unit, invocation)

            def answer(
                state: GuardState,
                *,
                exit_code: int | None,
                seconds: float | None,
                why: str | None = None,
                output: str = "",
                image: str | None = None,
            ) -> GuardResult:
                return GuardResult(
                    name=chosen.name,
                    title=guard.title,
                    source=chosen.source,
                    step=guard.step,
                    required=guard.required,
                    run_id=run_id,
                    unit=unit,
                    started_at=started_at,
                    within=guard.within,
                    ran_on=host.name,
                    state=state,
                    exit_code=exit_code,
                    seconds=seconds,
                    why=why,
                    output=output,
                    image=image,
                    fingerprint=fingerprint,
                )

            containerfile = guard_plan.effective_containerfile(guard, project, repo)
            services: Mapping[str, ServiceLike] | None = guard.services or None

            async def run_it(cf: str | None, svc: Mapping[str, ServiceLike] | None) -> GateRun:
                if cf is not None and svc is not None:
                    return await workspace.run_gate(
                        task,
                        repo=repo,
                        host=host,
                        shell=shell,
                        service=self._service,
                        within=timedelta(minutes=minutes),
                        memory=guard.memory or self._settings.gate_memory,
                        slots=self._settings.gates_per_host,
                        unit=unit,
                        holder=f"gate-job:{job.id}",
                        lane=held_lane,
                        argv=guard.command,
                        job=view,
                        job_provider=provider,
                        on_invocation=remember,
                        tmp_dir=tmp_dir,
                        env=guard.env,
                        run_in=run_in,
                        image=image,
                        sha=job.sha,
                        network=guard.network,
                        containerfile=cf,
                        services=svc,
                    )
                if cf is not None:
                    return await workspace.run_gate(
                        task,
                        repo=repo,
                        host=host,
                        shell=shell,
                        service=self._service,
                        within=timedelta(minutes=minutes),
                        memory=guard.memory or self._settings.gate_memory,
                        slots=self._settings.gates_per_host,
                        unit=unit,
                        holder=f"gate-job:{job.id}",
                        lane=held_lane,
                        argv=guard.command,
                        job=view,
                        job_provider=provider,
                        on_invocation=remember,
                        tmp_dir=tmp_dir,
                        env=guard.env,
                        run_in=run_in,
                        image=image,
                        sha=job.sha,
                        network=guard.network,
                        containerfile=cf,
                    )
                if svc is not None:
                    return await workspace.run_gate(
                        task,
                        repo=repo,
                        host=host,
                        shell=shell,
                        service=self._service,
                        within=timedelta(minutes=minutes),
                        memory=guard.memory or self._settings.gate_memory,
                        slots=self._settings.gates_per_host,
                        unit=unit,
                        holder=f"gate-job:{job.id}",
                        lane=held_lane,
                        argv=guard.command,
                        job=view,
                        job_provider=provider,
                        on_invocation=remember,
                        tmp_dir=tmp_dir,
                        env=guard.env,
                        run_in=run_in,
                        image=image,
                        sha=job.sha,
                        network=guard.network,
                        services=svc,
                    )
                return await workspace.run_gate(
                    task,
                    repo=repo,
                    host=host,
                    shell=shell,
                    service=self._service,
                    within=timedelta(minutes=minutes),
                    memory=guard.memory or self._settings.gate_memory,
                    slots=self._settings.gates_per_host,
                    unit=unit,
                    holder=f"gate-job:{job.id}",
                    lane=held_lane,
                    argv=guard.command,
                    job=view,
                    job_provider=provider,
                    on_invocation=remember,
                    tmp_dir=tmp_dir,
                    env=guard.env,
                    run_in=run_in,
                    image=image,
                    sha=job.sha,
                    network=guard.network,
                )

            try:
                ran = await run_it(containerfile, services)
            except NotAllowed as failed:
                if isinstance(failed, GateCapped):
                    stopped_names.add(chosen.name)
                return answer(
                    GuardState.FAILED,
                    exit_code=failed.exit_code,
                    seconds=round((self._clock.now() - started_at).total_seconds(), 1),
                    why=failed.message,
                    output=failed.hint or "",
                )
            if (
                containerfile is None
                and ran.image is not None
                and guard.image is not None
                and not is_digest(guard.image)
                and guard.image != ran.image
            ):
                tag = guard.image_tag or guard.image
                await self._remember_resolved_image(
                    repo.project, repo.name, chosen.name, guard.image, ran.image, tag
                )
            return answer(
                GuardState.PASSED,
                exit_code=ran.exit_code,
                seconds=ran.seconds,
                output=ran.output,
                image=ran.image,
            )

        changed_worktree: list[tuple[list[str], str]] = []

        def runs_on_host(chosen: guard_plan.PlacedGuard) -> bool:
            if guard_plan.effective_run_in(chosen.guard, project, repo)[0] != "host":
                return False
            fingerprint = guard_plan.guard_fingerprint(chosen.guard, project, repo)
            return not (only is None and fingerprint in reuse)

        async def before_step(step: guard_plan.Step) -> str | None:
            if not any(runs_on_host(one) for one in step.guards):
                return None
            return await workspace.worktree_problem(task, shell=shell, sha=job.sha) or None

        async def after_step(
            step: guard_plan.Step, step_results: Sequence[GuardResult]
        ) -> str | None:
            host_names = {one.name for one in step.guards if runs_on_host(one)}
            if not host_names:
                return None
            problem = await workspace.worktree_problem(task, shell=shell, sha=job.sha)
            if problem:
                names = [one.name for one in step_results if one.name in host_names]
                changed_worktree.append((names, problem))
                return problem
            return None

        if lane is None:
            async with held_lane.held():
                results = await run_plan(
                    a_plan, run_one, on_change, before_step=before_step, after_step=after_step
                )
        else:
            results = await run_plan(
                a_plan, run_one, on_change, before_step=before_step, after_step=after_step
            )
        stopped_names.update(one.name for one in results if one.state is GuardState.STOPPED)
        if changed_worktree:
            stopped_names.update(changed_worktree[0][0])
        if stopped_names and repo.gate_cleanup:
            said = await workspace.cleanup_worktree(shell, repo.gate_cleanup, task.worktree or "")
            if said:
                results = [
                    one.model_copy(update={"output": f"{one.output}\n{said}".strip()})
                    if one.name in stopped_names
                    and one.state in (GuardState.FAILED, GuardState.STOPPED)
                    else one
                    for one in results
                ]
                await on_change(results)
        if changed_worktree:
            names, problem = changed_worktree[0]
            if len(names) == 1:
                raise GuardChangedWorktree(names[0], problem)
            raise GuardChangedWorktree(names[0], problem, one_of=names)
        if not a_plan.steps:
            said = "no guards to run"
            if a_plan.left_out:
                said = "no guards to run: " + "; ".join(
                    f"{one.guard.name} {one.reason}" for one in a_plan.left_out
                )
            return PushRun(
                run=GateRun(exit_code=0, output=said, seconds=0.0, ended_at=self._clock.now()),
                guards=tuple(self._masked_results(results)),
                guard_files=tuple(touched),
            )
        failed = next(
            (one for one in results if one.state is GuardState.FAILED and one.required),
            None,
        )
        if failed is not None:
            output = self._service.mask_secrets(failed.output)
            if failed.exit_code is not None:
                why = f"`{failed.name}` failed with exit code {failed.exit_code}"
            else:
                why = f"`{failed.name}` failed: {self._service.mask_secrets(failed.why or '')}"
            raise NotAllowed(why, hint=output or None, exit_code=failed.exit_code)
        output = "\n".join(one.output for one in results if one.output.strip())
        return PushRun(
            run=GateRun(
                exit_code=0,
                output=output,
                seconds=round(sum(one.seconds or 0.0 for one in results), 1),
                ended_at=self._clock.now(),
            ),
            guards=tuple(self._masked_results(results)),
            guard_files=tuple(touched),
        )

    async def _run_running(
        self, running: GateJob, lane: workspace.GateLane, within: timedelta
    ) -> None:
        """Run a job that is recorded as running, then finish its push if still running."""
        task = await TaskRecords(self._records).task(running.project, running.task)
        if task is None:
            await self._end(running, state=GateState.VOID, why="the task is gone")
            return
        repo = await self._repo_of(task)
        host = await self._service.hosts.get(running.host)
        shell = await self._service.hosts.shell(running.host)
        if running.purpose is GatePurpose.TEST:
            tmp_dir = await self._make_temp(running, task, shell)
            await self._run_test(running, task, repo=repo, shell=shell, tmp_dir=tmp_dir)
            return
        tmp_dir = await self._make_temp(running, task, shell)
        only: str | None = None
        if running.purpose is GatePurpose.CHECKS:
            only = running.check
            project_record = await ProjectRecords(self._records).project(running.project)
            if project_record is None:
                project_record = Project(name=running.project, title=running.project)
            found = next(
                (one for one in guard_plan.guards_of(project_record, repo) if one.name == only),
                None,
            )
            if found is None or not found.guard.enabled:
                await self._end(
                    running,
                    state=GateState.VOID,
                    why=f"the repo has no check {running.check!r}",
                )
                return
        try:
            outcome = await self.run_push_guards(
                running,
                task,
                repo=repo,
                host=host,
                shell=shell,
                lane=lane,
                within=within,
                tmp_dir=tmp_dir,
                only=only,
            )
        except StepNotRun as blocked:
            await self._end(running, state=GateState.VOID, why=blocked.problem)
            return
        except GuardChangedWorktree as changed:
            await self._end(running, state=GateState.VOID, why=changed.message)
            return
        fresh = await self._jobs.job(running.id)
        if fresh is None or fresh.state is not GateState.RUNNING:
            return
        if fresh.purpose is GatePurpose.CHECKS:
            await self._end(
                fresh,
                state=GateState.PASSED,
                exit_code=outcome.run.exit_code,
                output=outcome.run.output,
            )
            return
        check = workspace.PushCheck(
            path=task.worktree or "",
            branch=task.branch or "",
            origin_sha=fresh.origin_sha,
            sha=fresh.sha,
            base=fresh.base,
        )
        result = await workspace.finish_push(
            task,
            check=check,
            repo=repo,
            shell=shell,
            service=self._service,
            records=self._records,
            title=fresh.title or None,
            body=fresh.body or None,
            ran=outcome.run,
            guards=outcome.guards,
            guard_files=outcome.guard_files,
        )
        await self._end(
            fresh,
            state=GateState.PASSED,
            exit_code=outcome.run.exit_code,
            output=outcome.run.output,
            pull=result.pull or "",
        )

    async def _run_test(
        self,
        running: GateJob,
        task: Task,
        *,
        repo: Repo,
        shell: HostShell,
        tmp_dir: str | None = None,
    ) -> None:
        """Run a test command in the worktree (63.7): uncommitted work is allowed."""
        command = repo.tests.get(running.check)
        if command is None:
            await self._end(
                running,
                state=GateState.VOID,
                why=f"the repo has no test {running.check!r}",
            )
            return
        if not task.worktree:
            await self._end(running, state=GateState.VOID, why="the task has no worktree")
            return
        argv = [*command.argv, *running.args]
        limits = ResourceLimits(
            memory=self._settings.gate_memory,
            runtime_max=running.minutes * 60,
        )
        unit = unit_name("udl-test", running.project, running.task, running.id.hex[:8])
        run_task: asyncio.Future[ProcessResult] = asyncio.ensure_future(
            shell.run(
                argv,
                cwd=task.worktree,
                env={"TMPDIR": tmp_dir} if tmp_dir else None,
                within=timedelta(minutes=running.minutes),
                check=False,
                tail=True,
                limits=limits,
                unit=unit,
            )
        )
        watcher: asyncio.Task[None] | None = None
        if await enforces(shell):
            watcher = asyncio.create_task(
                workspace.watch_invocation(
                    shell,
                    unit,
                    lambda invocation, job_id=running.id, unit=unit: self._remember_invocation(
                        job_id, unit, invocation
                    ),
                )
            )
        try:
            result = await run_task
        except TimeoutError:
            fresh = await self._jobs.job(running.id)
            said = ""
            if fresh is not None:
                from udl.plugins.apps.orch import reaper

                if not await reaper.end_run(shell, fresh):
                    if isinstance(shell, LocalShell) and not await shell.probe.there():
                        said = "the run was not ended: udl no longer holds its process group"
                    else:
                        said = "the run was not ended: its unit is no longer the same"
            await self._end(
                running,
                state=GateState.STOPPED,
                why="time",
                output=said,
            )
            return
        except (PluginFailed, ToolUnavailable) as error:
            await self._end(
                running,
                state=GateState.FAILED,
                why=f"{type(error).__name__}: {error}",
            )
            return
        finally:
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
        current = await self._jobs.job(running.id)
        if current is not None and current.state is not GateState.RUNNING:
            return
        output = (result.stdout or "") + (result.stderr or "")
        capped = workspace.over_cap(result, limits)
        if capped is not None:
            await self._end(
                running,
                state=GateState.STOPPED,
                why="memory",
                exit_code=result.returncode,
                output=f"stopped: memory\n{output}",
            )
        elif result.returncode == 0:
            await self._end(running, state=GateState.PASSED, exit_code=0, output=output)
        else:
            await self._end(
                running,
                state=GateState.FAILED,
                why=f"the test failed with exit code {result.returncode}",
                exit_code=result.returncode,
                output=output,
            )

    async def _end(
        self,
        job: GateJob,
        *,
        state: GateState,
        why: str = "",
        exit_code: int | None = None,
        output: str = "",
        pull: str = "",
    ) -> GateJob:
        """Store a job's ending, publish its event and wake whoever waits for it."""
        current = await self._jobs.job(job.id)
        if current is not None and current.state not in (GateState.WAITING, GateState.RUNNING):
            return current
        for _ in range(5):
            if current is None:
                return job
            ended = current.model_copy(
                update={
                    "state": state,
                    "ended_at": self._clock.now(),
                    "why": self._service.mask_secrets(why),
                    "exit_code": exit_code,
                    "output": self._service.mask_secrets(output),
                    "pull": pull,
                }
            )
            if await self._records.swap(current, ended):
                await self._emit_ended(ended)
                self._finished(job.id)
                return ended
            fresh = await self._jobs.job(job.id)
            if fresh is None:
                return ended
            if fresh.state not in (GateState.WAITING, GateState.RUNNING):
                return fresh
            current = fresh
        current = await self._jobs.job(job.id)
        return current if current is not None else job

    async def _emit_started(self, job: GateJob) -> None:
        """Publish `orch.gate.started` (never the output)."""
        if self._events is None:
            return
        try:
            await self._events.emit(
                GATE_STARTED.name,
                GateStarted(
                    project=job.project,
                    task=job.task,
                    agent=job.agent,
                    host=job.host,
                    job=str(job.id),
                    check=job.check,
                    state=GateState.RUNNING.value,
                    seconds=0.0,
                ),
                dedupe_key=f"{job.id}:{job.attempts}:started",
                occurred_at=job.started_at or self._clock.now(),
            )
        except Exception:
            log.warning("publishing gate job %s started", job.id, exc_info=True)

    async def _emit_ended(self, job: GateJob) -> None:
        """Publish `orch.gate.ended` (never the output)."""
        if self._events is None:
            return
        start = job.started_at or job.queued_at
        end = job.ended_at or self._clock.now()
        seconds = round((end - start).total_seconds(), 1)
        try:
            await self._events.emit(
                GATE_ENDED.name,
                GateEnded(
                    project=job.project,
                    task=job.task,
                    agent=job.agent,
                    host=job.host,
                    job=str(job.id),
                    check=job.check,
                    state=job.state.value,
                    seconds=seconds,
                ),
                dedupe_key=f"{job.id}:ended",
                occurred_at=end,
            )
        except Exception:
            log.warning("publishing gate job %s ended", job.id, exc_info=True)

    @staticmethod
    def summary(job: GateJob) -> GateSummary:
        """A job as a list shows it (without its output)."""
        return GateSummary(
            id=job.id,
            project=job.project,
            task=job.task,
            agent=job.agent,
            host=job.host,
            purpose=job.purpose,
            check=job.check,
            sha=job.sha,
            origin_sha=job.origin_sha,
            state=job.state,
            queued_at=job.queued_at,
            started_at=job.started_at,
            ended_at=job.ended_at,
            exit_code=job.exit_code,
            why=job.why,
            pull=job.pull,
            attempts=job.attempts,
        )

    @staticmethod
    def info(job: GateJob) -> GateInfo:
        """A job as `orch_get_gate` shows it, with its output."""
        return GateInfo(**GateJobs.summary(job).model_dump(), output=job.output)

    @staticmethod
    def gate_run(job: GateJob) -> GateRun | None:
        """The GateRun a job's record describes, or None when it never started/ended."""
        if job.started_at is None or job.ended_at is None:
            return None
        return GateRun(
            exit_code=job.exit_code if job.exit_code is not None else 1,
            output=job.output,
            seconds=round((job.ended_at - job.started_at).total_seconds(), 1),
            ended_at=job.ended_at,
        )

    @staticmethod
    def result(job: GateJob, *, task: Task, ahead: int | None = None) -> PushResult:
        """The push result a completed job answers with."""
        gate = GateJobs.gate_run(job)
        return PushResult(
            project=job.project,
            key=job.task,
            branch=task.branch or "",
            gate=gate,
            pull=job.pull or None,
            job=job.id,
            state=job.state,
            ahead=ahead,
        )
