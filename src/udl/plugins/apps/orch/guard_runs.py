"""Running a guard plan without real processes yet (62.4 step 4a): steps, side by side, stopping."""

# System Imports
import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from enum import StrEnum

# Package Imports
from pydantic import BaseModel, ConfigDict

# Local Imports
from udl.plugins.apps.orch.guard_plan import GuardPlan, GuardSource, PlacedGuard

__all__ = ["GuardResult", "GuardState", "run_plan"]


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
    used_again: bool = False


RunOne = Callable[[PlacedGuard], Awaitable[GuardResult]]
OnChange = Callable[[list[GuardResult]], Awaitable[None]]


async def run_plan(a_plan: GuardPlan, run_one: RunOne, on_change: OnChange) -> list[GuardResult]:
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
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - (an error from a guard is its failure)
            failed = results[index].model_copy(
                update={
                    "state": GuardState.FAILED,
                    "why": str(error) or type(error).__name__,
                }
            )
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

    active: set[asyncio.Task[GuardResult]] = set()
    try:
        await notify()
        stop_name: str | None = None
        for entries in steps:
            if stop_name is not None:
                for index, _ in entries:
                    await set_result(
                        index,
                        results[index].model_copy(
                            update={"state": GuardState.NOT_RUN, "why": f"{stop_name} failed"}
                        ),
                    )
                continue
            tasks: dict[asyncio.Task[GuardResult], tuple[int, PlacedGuard]] = {}
            for index, placed in entries:
                task = asyncio.create_task(do(index, placed))
                tasks[task] = (index, placed)
                active.add(task)
            pending: set[asyncio.Task[GuardResult]] = set(tasks)
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    active.discard(task)
                failed_required: list[tuple[int, str]] = []
                for task in done:
                    index, placed = tasks[task]
                    try:
                        finished = task.result()
                    except asyncio.CancelledError:
                        continue
                    if finished.state is GuardState.FAILED and finished.required:
                        failed_required.append((index, placed.name))
                if not failed_required:
                    continue
                # (Let another guard of this step that failed at the same moment finish too, so
                # the first in the plan's order names the stop, whichever task woke first.)
                await asyncio.sleep(0)
                for task in list(pending):
                    if task.done():
                        pending.discard(task)
                        active.discard(task)
                        done.add(task)
                for task in done:
                    if task not in tasks:
                        continue
                    index, placed = tasks[task]
                    if task.cancelled():
                        continue
                    try:
                        finished = task.result()
                    except asyncio.CancelledError:
                        continue
                    if (
                        finished.state is GuardState.FAILED
                        and finished.required
                        and (index, placed.name) not in failed_required
                    ):
                        failed_required.append((index, placed.name))
                failed_required.sort()
                stop_name = failed_required[0][1]
                if pending:
                    for task in pending:
                        task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                    for task in pending:
                        active.discard(task)
                        index, _ = tasks[task]
                        if results[index].state in (GuardState.WAITING, GuardState.RUNNING):
                            await set_result(
                                index,
                                results[index].model_copy(
                                    update={
                                        "state": GuardState.STOPPED,
                                        "why": f"{stop_name} failed",
                                    }
                                ),
                            )
                pending = set()
                break
        return results
    except asyncio.CancelledError:
        if active:
            running = list(active)
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
            active.clear()
        for index, result in enumerate(results):
            if result.state in (GuardState.WAITING, GuardState.RUNNING):
                results[index] = result.model_copy(
                    update={"state": GuardState.STOPPED, "why": "cancelled"}
                )
        with contextlib.suppress(asyncio.CancelledError):
            await notify()
        raise
