"""Running a guard plan without real processes yet (62.4 step 4a): steps, side by side, stopping."""

# System Imports
import asyncio
import contextlib
import hashlib
import json
from collections.abc import Awaitable, Callable, Collection, Sequence
from enum import StrEnum
from typing import Final
from uuid import UUID

# Package Imports
from pydantic import AwareDatetime, BaseModel, ConfigDict

# Local Imports
from udl.plugins.apps.orch.guard_plan import GuardPlan, GuardSource, PlacedGuard, Step
from udl.plugins.apps.orch.models import Guard

__all__ = ["GuardResult", "GuardState", "StepNotRun", "guard_fingerprint", "run_plan"]


class StepNotRun(Exception):
    """A step could not start: its guards and the steps after it did not run."""

    def __init__(self, problem: str) -> None:
        super().__init__(problem)
        self.problem = problem


def guard_fingerprint(guard: Guard) -> str:
    """A stable fingerprint of everything a guard runs, except its title."""
    settings = guard.model_dump(mode="json", exclude={"title"})
    text = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


class GuardState(StrEnum):
    """Where a guard is in a run."""

    WAITING = "waiting"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    STOPPED = "stopped"
    LEFT_OUT = "left_out"
    NOT_RUN = "not_run"


class GuardResult(BaseModel):
    """One guard's result in a run: what ran, where, how it ended and what it printed."""

    model_config = ConfigDict(frozen=True)

    name: str
    title: str = ""
    source: GuardSource = "repo"
    step: int = 1
    required: bool = True
    state: GuardState = GuardState.WAITING
    exit_code: int | None = None
    seconds: float | None = None
    ran_on: str | None = None
    why: str | None = None
    output: str = ""
    image: str | None = None
    used_again: bool = False
    run_id: UUID | None = None
    unit: str = ""
    invocation: str = ""
    started_at: AwareDatetime | None = None
    within: int | None = None
    fingerprint: str = ""


RunOne = Callable[[PlacedGuard], Awaitable[GuardResult]]
OnChange = Callable[[list[GuardResult]], Awaitable[None]]
BeforeStep = Callable[[Step], Awaitable[str | None]]
AfterStep = Callable[[Step, Sequence[GuardResult]], Awaitable[str | None]]


async def run_plan(
    a_plan: GuardPlan,
    run_one: RunOne,
    on_change: OnChange,
    *,
    before_step: BeforeStep | None = None,
    after_step: AfterStep | None = None,
) -> list[GuardResult]:
    """Run `a_plan`'s steps in order, guards of one step side by side, reporting every state
    change through `on_change`; return one result for each guard of the plan and each left out,
    in their order."""
    results: list[GuardResult] = []
    steps: list[list[tuple[int, PlacedGuard]]] = []
    for step in a_plan.steps:
        entries: list[tuple[int, PlacedGuard]] = []
        for placed in step.guards:
            entries.append((len(results), placed))
            results.append(
                GuardResult(
                    name=placed.name,
                    title=placed.guard.title,
                    source=placed.source,
                    step=step.number,
                    required=placed.guard.required,
                    state=GuardState.WAITING,
                )
            )
        steps.append(entries)
    for left in a_plan.left_out:
        placed = left.guard
        results.append(
            GuardResult(
                name=placed.name,
                title=placed.guard.title,
                source=placed.source,
                step=placed.guard.step,
                required=placed.guard.required,
                state=GuardState.LEFT_OUT,
                why=left.reason,
            )
        )

    notify_lock = asyncio.Lock()

    async def notify() -> None:
        async with notify_lock:
            await on_change(list(results))

    async def set_result(index: int, result: GuardResult) -> None:
        results[index] = result
        await notify()

    async def do(index: int, placed: PlacedGuard) -> GuardResult:
        await set_result(index, results[index].model_copy(update={"state": GuardState.RUNNING}))
        try:
            out = await run_one(placed)
        except (Exception, asyncio.CancelledError) as error:  # (an error of a guard is its failure)
            if isinstance(error, asyncio.CancelledError) and _is_cancelled():
                raise
            why = str(error) or type(error).__name__
            failed = results[index].model_copy(update={"state": GuardState.FAILED, "why": why})
            await set_result(index, failed)
            return failed
        update: dict[str, object] = {
            "name": placed.name,
            "title": placed.guard.title,
            "source": placed.source,
            "step": placed.guard.step,
            "required": placed.guard.required,
        }
        if out.state not in (GuardState.PASSED, GuardState.FAILED):
            update["state"] = GuardState.FAILED
        out = out.model_copy(update=update)
        await set_result(index, out)
        return out

    async def run_step(entries: list[tuple[int, PlacedGuard]]) -> str | None:
        """Run a step's guards side by side: the name of the required one that failed, if any."""
        tasks = {asyncio.create_task(do(index, placed)): index for index, placed in entries}
        pending: set[asyncio.Task[GuardResult]] = set(tasks)
        try:
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()  # (an error that is not a guard's own ends the run)
                if name := _first_failed(results, entries):
                    # (Two that failed at the same moment: the first in the plan's order is named.)
                    await asyncio.sleep(0)
                    return _first_failed(results, entries) or name
            return None
        finally:
            await _end(pending)

    try:
        await notify()
        failed: str | None = None
        for number, entries in enumerate(steps):
            step = a_plan.steps[number]
            if failed is None and before_step is not None:
                problem = await before_step(step)
                if problem is not None:
                    for index, result in enumerate(results):
                        if result.state in _UNFINISHED:
                            results[index] = result.model_copy(
                                update={"state": GuardState.NOT_RUN, "why": problem}
                            )
                    await notify()
                    raise StepNotRun(problem)
            if failed is None:
                failed = await run_step(entries)
            if failed is None and after_step is not None:
                step_results = [results[index] for index, _ in entries]
                problem = await after_step(step, step_results)
                if problem is not None:
                    for index, result in enumerate(results):
                        if result.state in _UNFINISHED:
                            results[index] = result.model_copy(
                                update={
                                    "state": GuardState.NOT_RUN,
                                    "why": f"changed the worktree: {problem}",
                                }
                            )
                    await notify()
                    return results
            for index, _ in entries:
                state = _UNFINISHED.get(results[index].state)
                if failed is not None and state is not None:
                    left_so = {"state": state, "why": f"{failed} failed"}
                    await set_result(index, results[index].model_copy(update=left_so))
        return results
    except asyncio.CancelledError:
        for index, result in enumerate(results):
            if result.state in _UNFINISHED:
                stopped = {"state": GuardState.STOPPED, "why": "cancelled"}
                results[index] = result.model_copy(update=stopped)
        with contextlib.suppress(asyncio.CancelledError):
            await notify()
        raise


_UNFINISHED: Final = {
    GuardState.WAITING: GuardState.NOT_RUN,
    GuardState.RUNNING: GuardState.STOPPED,
}
"""What a guard that has not ended becomes when a required one failed."""


def _is_cancelled() -> bool:
    """Whether this task itself is being cancelled (rather than something in it having been)."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def _first_failed(
    results: Sequence[GuardResult], entries: Sequence[tuple[int, PlacedGuard]]
) -> str | None:
    """The first required guard of a step that failed, in the plan's order."""
    for index, placed in entries:
        if placed.guard.required and results[index].state is GuardState.FAILED:
            return placed.name
    return None


async def _end(tasks: Collection[asyncio.Task[GuardResult]]) -> None:
    """Cancel `tasks` and wait until every one has ended, also when cancelled meanwhile."""
    for task in tasks:
        task.cancel()
    again: asyncio.CancelledError | None = None
    while any(not task.done() for task in tasks):
        try:
            await asyncio.wait(tasks)
        except asyncio.CancelledError as error:
            again = error
    for task in tasks:
        if not task.cancelled():
            task.exception()  # (read, so that asyncio does not report it as never looked at)
    if again is not None:
        raise again
