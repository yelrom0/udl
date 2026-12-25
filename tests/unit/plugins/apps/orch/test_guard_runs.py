"""The guard runner without real processes (62.4 step 4a): steps, side by side, stopping."""

# System Imports
import asyncio
import contextlib
from collections.abc import Sequence

# Package Imports
import pytest

# Local Imports
from udl.plugins.apps.orch.guard_plan import GuardPlan, LeftOut, PlacedGuard, plan
from udl.plugins.apps.orch.guard_runs import GuardResult, GuardState, run_plan
from udl.plugins.apps.orch.models import Guard


def placed(name: str, *, step: int = 1, required: bool = True) -> PlacedGuard:
    return PlacedGuard(
        name, Guard(command=["true"], title=name.title(), step=step, required=required), "repo"
    )


def result_of(
    one: PlacedGuard,
    state: GuardState,
    *,
    exit_code: int | None = None,
    seconds: float | None = None,
    ran_on: str | None = None,
    why: str | None = None,
) -> GuardResult:
    return GuardResult(
        name=one.name,
        title=one.guard.title,
        source=one.source,
        step=one.guard.step,
        required=one.guard.required,
        state=state,
        exit_code=exit_code,
        seconds=seconds,
        ran_on=ran_on,
        why=why,
    )


async def test_an_empty_plan_has_no_results_and_reports_once() -> None:
    seen: list[list[GuardResult]] = []

    async def changed(results: list[GuardResult]) -> None:
        seen.append(list(results))

    async def never(one: PlacedGuard) -> GuardResult:
        raise AssertionError(one)

    found = await run_plan(GuardPlan(steps=(), left_out=()), never, changed)
    assert found == []
    assert seen == [[]]


async def test_left_out_guards_are_in_the_results_with_their_reason() -> None:
    guard = placed("unit")
    a_plan = GuardPlan(
        steps=(),
        left_out=(LeftOut(guard, "no file of its paths changed"),),
    )
    seen: list[list[GuardResult]] = []

    async def changed(results: list[GuardResult]) -> None:
        seen.append(list(results))

    async def never(one: PlacedGuard) -> GuardResult:
        raise AssertionError(one)

    found = await run_plan(a_plan, never, changed)
    assert len(found) == 1
    assert found[0].name == "unit"
    assert found[0].state is GuardState.LEFT_OUT
    assert found[0].why == "no file of its paths changed"


async def test_a_step_waits_for_the_step_before_and_runs_side_by_side() -> None:
    first = placed("format", step=1)
    second_a = placed("lint", step=2)
    second_b = placed("types", step=2)
    third = placed("test", step=3)
    a_plan = plan([first, second_a, second_b, third], ["x"])
    events: list[str] = []
    both_started = asyncio.Event()
    release = asyncio.Event()

    async def run_one(one: PlacedGuard) -> GuardResult:
        events.append(f"start:{one.name}")
        if one.name in ("lint", "types"):
            if {"lint", "types"} <= {e.split(":")[1] for e in events if e.startswith("start:")}:
                both_started.set()
            await release.wait()
        return result_of(one, GuardState.PASSED, exit_code=0, seconds=0.1, ran_on="local")

    async def changed(results: list[GuardResult]) -> None:
        del results

    task = asyncio.create_task(run_plan(a_plan, run_one, changed))
    await asyncio.wait_for(both_started.wait(), timeout=2)
    assert not any(e.startswith("start:test") for e in events)
    release.set()
    found = await asyncio.wait_for(task, timeout=2)
    assert [one.name for one in found] == ["format", "lint", "types", "test"]
    assert all(one.state is GuardState.PASSED for one in found)
    assert events.index("start:format") < events.index("start:lint")
    assert events.index("start:lint") < events.index("start:test")


async def test_the_first_failed_required_guard_stops_the_rest() -> None:
    lint = placed("lint", step=1)
    types = placed("types", step=1)
    test = placed("test", step=2)
    a_plan = plan([lint, types, test], ["x"])
    cancelled = asyncio.Event()
    both_running = asyncio.Event()
    running: set[str] = set()

    async def run_one(one: PlacedGuard) -> GuardResult:
        running.add(one.name)
        if len(running) == 2:
            both_running.set()
        if one.name == "lint":
            await both_running.wait()
            return result_of(one, GuardState.FAILED, exit_code=1, why="lint failed")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return result_of(one, GuardState.PASSED)

    async def changed(results: list[GuardResult]) -> None:
        del results

    task = asyncio.create_task(run_plan(a_plan, run_one, changed))
    await asyncio.wait_for(task, timeout=2)
    found = await task
    assert cancelled.is_set()
    by = {one.name: one for one in found}
    assert by["lint"].state is GuardState.FAILED
    assert by["types"].state is GuardState.STOPPED
    assert by["test"].state is GuardState.NOT_RUN
    assert by["test"].why == "lint failed"


async def test_a_guard_that_is_not_required_fails_and_the_rest_goes_on() -> None:
    lint = placed("lint", step=1, required=False)
    test = placed("test", step=2)
    a_plan = plan([lint, test], ["x"])

    async def run_one(one: PlacedGuard) -> GuardResult:
        if one.name == "lint":
            return result_of(one, GuardState.FAILED, exit_code=1)
        return result_of(one, GuardState.PASSED)

    async def changed(results: list[GuardResult]) -> None:
        del results

    found = await run_plan(a_plan, run_one, changed)
    by = {one.name: one for one in found}
    assert by["lint"].state is GuardState.FAILED
    assert by["test"].state is GuardState.PASSED


async def test_an_error_from_run_one_is_a_failure_with_the_error_in_why() -> None:
    lint = placed("lint")
    test = placed("test", step=2)
    a_plan = plan([lint, test], ["x"])

    async def run_one(one: PlacedGuard) -> GuardResult:
        raise RuntimeError("boom")

    async def changed(results: list[GuardResult]) -> None:
        del results

    found = await run_plan(a_plan, run_one, changed)
    by = {one.name: one for one in found}
    assert by["lint"].state is GuardState.FAILED
    assert "boom" in (by["lint"].why or "")
    assert by["test"].state is GuardState.NOT_RUN
    assert by["test"].why == "lint failed"


async def test_two_failing_at_once_name_the_first_in_plan_order() -> None:
    first = placed("format", step=1)
    second = placed("lint", step=1)
    later = placed("test", step=2)
    a_plan = plan([first, second, later], ["x"])
    both = asyncio.Event()
    started: set[str] = set()

    async def run_one(one: PlacedGuard) -> GuardResult:
        started.add(one.name)
        if len(started) == 2:
            both.set()
        await both.wait()
        return result_of(one, GuardState.FAILED, exit_code=1)

    async def changed(results: list[GuardResult]) -> None:
        del results

    found = await run_plan(a_plan, run_one, changed)
    by = {one.name: one for one in found}
    assert by["later" if False else "test"].state is GuardState.NOT_RUN
    assert by["test"].why == "format failed"
    assert by["format"].state is GuardState.FAILED
    assert by["lint"].state is GuardState.FAILED


async def test_cancelling_the_caller_cancels_and_awaits_running_guards() -> None:
    first = placed("lint")
    a_plan = plan([first], ["x"])
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def run_one(one: PlacedGuard) -> GuardResult:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return result_of(one, GuardState.PASSED)

    async def changed(results: list[GuardResult]) -> None:
        del results

    task = asyncio.create_task(run_plan(a_plan, run_one, changed))
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()


async def test_each_state_change_is_reported() -> None:
    guard = placed("lint")
    a_plan = plan([guard], ["x"])
    states: list[GuardState] = []

    async def run_one(one: PlacedGuard) -> GuardResult:
        return result_of(one, GuardState.PASSED)

    async def changed(results: list[GuardResult]) -> None:
        if results:
            states.append(results[0].state)

    await run_plan(a_plan, run_one, changed)
    assert states == [GuardState.WAITING, GuardState.RUNNING, GuardState.PASSED]


def one_guard(name: str, *, step: int = 1) -> PlacedGuard:
    return PlacedGuard(name, Guard(command=["true"], step=step), "repo")


async def no_change(results: list[GuardResult]) -> None:
    del results


async def test_a_state_that_cannot_be_stored_leaves_no_guard_running() -> None:
    alive: set[str] = set()
    b_runs = asyncio.Event()

    async def run_one(placed: PlacedGuard) -> GuardResult:
        alive.add(placed.name)
        try:
            if placed.name == "b":
                b_runs.set()
                await asyncio.Event().wait()
            await b_runs.wait()
            return GuardResult(name=placed.name, state=GuardState.PASSED, exit_code=0)
        finally:
            alive.discard(placed.name)

    async def on_change(results: list[GuardResult]) -> None:
        if any(one.state is GuardState.PASSED for one in results):
            raise RuntimeError("the database is away")

    with pytest.raises(RuntimeError, match="away"):
        await run_plan(plan([one_guard("a"), one_guard("b")], []), run_one, on_change)
    assert alive == set()


async def test_a_guard_that_ends_as_cancelled_by_itself_has_failed() -> None:
    ran: list[str] = []

    async def run_one(placed: PlacedGuard) -> GuardResult:
        ran.append(placed.name)
        raise asyncio.CancelledError

    guards = [one_guard("a"), one_guard("b", step=2)]
    found = await run_plan(plan(guards, []), run_one, no_change)
    assert ran == ["a"]
    assert [one.state for one in found] == [GuardState.FAILED, GuardState.NOT_RUN]


async def test_a_run_cancelled_twice_still_waits_for_its_guards() -> None:
    started, stopping, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    ended: list[str] = []

    async def run_one(placed: PlacedGuard) -> GuardResult:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopping.set()
            await release.wait()
            ended.append(placed.name)
        return GuardResult(name=placed.name, state=GuardState.PASSED)

    task = asyncio.create_task(run_plan(plan([one_guard("a")], []), run_one, no_change))
    await started.wait()
    task.cancel()
    await stopping.wait()
    task.cancel()
    asyncio.get_running_loop().call_soon(release.set)
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert ended == ["a"]


async def test_after_step_problem_stops_the_next_step_and_names_the_reason() -> None:
    one = plan([placed("lint", step=1), placed("test", step=2)], [])
    started: list[str] = []
    changes: list[list[GuardResult]] = []

    async def run_one(chosen: PlacedGuard) -> GuardResult:
        started.append(chosen.name)
        return result_of(chosen, GuardState.PASSED)

    async def on_change(results: list[GuardResult]) -> None:
        changes.append(list(results))

    async def after_step(step: object, results: Sequence[GuardResult]) -> str | None:
        del step, results
        return "a file changed"

    out = await run_plan(one, run_one, on_change, after_step=after_step)
    assert started == ["lint"]
    assert out[0].state is GuardState.PASSED
    assert out[1].state is GuardState.NOT_RUN
    assert out[1].why == "changed the worktree: a file changed"
    assert changes[-1][1].state is GuardState.NOT_RUN
