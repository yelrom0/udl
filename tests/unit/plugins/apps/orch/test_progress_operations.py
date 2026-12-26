"""
-------------------------------------
- test_progress_operations.py -
-------------------------------------

The catalogue's progress (27.10): `orch_progress` (a project's burn-up, pace, forecast, features,
models and the tasks merged lately) and `orch_estimate` (one task's size, its estimate and the
time worked on it so far), through the service.

The history is written as a history: five one-point tasks, two hours' work each, merged a day
apart, and one three-point task on the agent's queue — so a point is two hours, the five samples
make that the model's own rate, and the estimate of the queued task is six hours.
"""

# System Imports
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypeVar
from uuid import UUID

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.core.operations import OperationHints, project_resource
from udl.core.service import UDLService
from udl.db.records import Record, RecordQuery
from udl.errors import DoesNotExist
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.policy import Statement
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import (
    CustomRole,
    Membership,
    Role,
    RoleBinding,
    User,
    UserStatus,
)
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import (
    CANCELLED,
    IN_PROGRESS,
    MERGED,
    OPEN,
    STATE,
    DayProgress,
    Estimate,
    EstimateRequest,
    MergePolicy,
    Progress,
    ProgressRequest,
    TaskCounts,
)
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Feature,
    FeatureRecords,
    Project,
    ProjectRecords,
    StateChange,
    Task,
    TaskRecords,
)

PROGRESS_OPERATIONS: list[str] = ["progress", "progress_day", "estimate"]

NOW = datetime.now(UTC)
"""When the fixture's history ends: its merges are placed relative to now, so the seven-day pace
is the same whenever the test runs (an absolute date drifts out of the window in a week)."""

START = NOW - timedelta(days=10)
"""Ten days back: where the one merge outside the pace's seven days is."""

DAYS_AGO = (10, 3, 2, 1, 0)
"""How many days before today each merged task's pull was merged: one older than the week."""

TODAY = NOW.replace(hour=0, minute=0, second=0, microsecond=0)
"""The start of today (UTC): the day the series' last point is."""

OF_THE_DAY = (NOW - TODAY) / 2
"""Where in its day each merge is: halfway through today so far, so today's merge is never after
now and each merge is on the day it says. (An hour before now was yesterday for the first hour
after midnight UTC, so a window from yesterday held one merge, not two.)"""


def merged_at(days_ago: int) -> datetime:
    """When the task merged `days_ago` days before today was merged."""
    return TODAY - timedelta(days=days_ago) + OF_THE_DAY


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[UDLService]:
    """A service over a fresh in-memory database, with five merged one-point tasks (two hours
    each, a day apart) and one three-point task on the agent's queue."""
    async with UDLService(settings(tmp_path), registry=orch_registry()) as running:
        records = AppRecords(running.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await FeatureRecords(records).save_feature(
            Feature(project="udl", key="26", title="Work tracking", order=26)
        )
        await AgentRecords(records).save_agent(
            Agent(name="deepseek-a", title="deepseek-a", runner="fake", model="m")
        )
        tasks = TaskRecords(records)
        for number, days_ago in enumerate(DAYS_AGO):
            task = await tasks.save_task(
                Task(
                    project="udl",
                    feature="26",
                    key=f"26.{number + 1}",
                    title=f"Merged {number}",
                    size="S",
                    assignee="deepseek-a",
                )
            )
            await tasks.import_task(task.model_copy(update={"state": MERGED}))
            await records.save_all(
                [
                    StateChange(
                        task=task.id,
                        from_state=OPEN,
                        to_state=IN_PROGRESS,
                        at=merged_at(days_ago) - timedelta(hours=2),
                        by="deepseek-a",
                    ),
                    StateChange(
                        task=task.id,
                        from_state=IN_PROGRESS,
                        to_state=MERGED,
                        at=merged_at(days_ago),
                        by="deepseek-a",
                    ),
                ]
            )
        await tasks.save_task(
            Task(
                project="udl",
                feature="26",
                key="26.9",
                title="Queued",
                size="M",
                assignee="deepseek-a",
            )
        )
        yield running


def test_orch_offers_the_progress_operations() -> None:
    offered = {op.name: op for op in Orch.operations()}

    assert [name for name in offered if name in PROGRESS_OPERATIONS] == PROGRESS_OPERATIONS
    assert offered["progress"].hints.model_copy(
        update={"resource_async": None, "resource_exists": None}
    ) == OperationHints(
        read_only=True,
        filters_itself=True,
        narrow="orch.review_all",
        resource=project_resource,
    )
    assert offered["estimate"].hints.model_copy(
        update={"resource_async": None, "resource_exists": None}
    ) == OperationHints(read_only=True, narrow="orch.review_all", resource=project_resource)
    assert offered["progress"].request is ProgressRequest
    assert offered["progress"].response is Progress
    assert offered["estimate"].request is EstimateRequest
    assert offered["estimate"].response is Estimate


async def test_the_burn_up_counts_a_day_s_scope_and_what_merged(service: UDLService) -> None:
    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    assert found.project == "udl"
    assert len(found.series) == 31  # (thirty days back, and today)
    assert [one.merged for one in found.series if one.merged] == [1, 1, 1, 1, 1]
    assert found.series[-1].points == 8  # (the five merged, and the three-point one)


async def test_the_whole_of_the_work_is_counted_even_after_the_series_s_start(
    service: UDLService,
) -> None:
    """A window that starts after a merge cannot count it, and the page still must: 29.11 draws
    the points merged of all of them, not of the days it happens to show."""
    found = await service.call(
        "orch_progress", {"project": "udl", "since": NOW - timedelta(days=1)}
    )

    assert isinstance(found, Progress)
    # (Three merges are older than the window, so the series holds the two that are not…)
    assert sum(one.merged for one in found.series) == 2
    # (…and the whole of the work is still what the page is told.)
    assert found.merged == 5
    assert found.points == 8


async def test_a_cancelled_task_is_not_in_the_scope_it_said_was_left(
    service: UDLService,
) -> None:
    """A cancelled task is work nobody will do, so the page's "of N points" must not hold it:
    it would say more was left than the burn-up's own scope line."""
    records = AppRecords(service.db)
    tasks = TaskRecords(records)
    cancelled = await tasks.save_task(
        Task(project="udl", feature="26", key="26.10", title="Called off", size="L")
    )
    await tasks.import_task(cancelled.model_copy(update={"state": CANCELLED}))
    # (A real cancellation writes its move: it is what the series reads as the day it left.)
    await records.save_all(
        [
            StateChange(
                task=cancelled.id,
                from_state=OPEN,
                to_state=CANCELLED,
                at=NOW - timedelta(days=1),
                by="person",
            )
        ]
    )

    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    assert found.points == found.series[-1].points == 8


async def test_the_forecast_is_the_queued_work_at_the_model_s_rate(service: UDLService) -> None:
    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    assert found.models[0].model == "m"
    assert found.models[0].runner == "fake"
    assert found.models[0].tasks == 5
    assert found.models[0].hours_per_point.hours == 2.0
    assert found.models[0].hours_per_point.source == "model"
    assert found.forecast is not None
    assert found.forecast.likely > datetime.now(UTC)
    assert found.forecast.early <= found.forecast.likely <= found.forecast.late
    assert found.forecast.unsized == 0


async def test_a_feature_has_its_points_and_its_own_forecast(service: UDLService) -> None:
    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    (feature,) = found.features
    assert (feature.key, feature.points, feature.merged) == ("26", 8, 5)
    assert feature.forecast is not None
    assert feature.forecast.likely > datetime.now(UTC)


async def test_the_recent_tasks_say_what_they_were_estimated_at_and_took(
    service: UDLService,
) -> None:
    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    assert len(found.recent) == 5
    assert {one.size for one in found.recent} == {"S"}
    assert all(one.estimate == timedelta(hours=2) for one in found.recent)
    assert all(one.actual == timedelta(hours=2) for one in found.recent)
    assert found.estimate_ratio == 1.0


async def test_the_pace_is_the_points_merged_a_day_over_the_last_seven(
    service: UDLService,
) -> None:
    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    # (Four of the five merges fell in the last seven days: the tenth-day-old one is older.)
    assert found.pace == pytest.approx(4 / 7)


async def test_a_since_starts_the_series_earlier_or_later(service: UDLService) -> None:
    found = await service.call(
        "orch_progress", {"project": "udl", "since": (START - timedelta(days=2)).isoformat()}
    )

    assert isinstance(found, Progress)
    assert found.series[0].day.isoformat() == (START - timedelta(days=2)).date().isoformat()


async def test_an_estimate_is_a_task_s_size_and_the_time_worked_on_it(
    service: UDLService,
) -> None:
    found = await service.call("orch_estimate", {"project": "udl", "task": "26.9"})

    assert isinstance(found, Estimate)
    assert (found.size, found.worked) == ("M", timedelta(0))
    assert found.estimate == timedelta(hours=6)


async def test_a_merged_task_s_estimate_says_what_it_really_took(service: UDLService) -> None:
    found = await service.call("orch_estimate", {"project": "udl", "task": "26.1"})

    assert isinstance(found, Estimate)
    assert (found.size, found.worked) == ("S", timedelta(hours=2))
    assert found.estimate == timedelta(hours=2)


async def test_an_unsized_task_is_not_estimated(service: UDLService) -> None:
    records = AppRecords(service.db)
    await TaskRecords(records).save_task(
        Task(project="udl", feature="26", key="26.20", title="Unsized")
    )

    found = await service.call("orch_estimate", {"project": "udl", "task": "26.20"})

    assert isinstance(found, Estimate)
    assert (found.size, found.estimate, found.worked) == (None, None, timedelta(0))


async def test_a_task_that_is_not_there_is_refused(service: UDLService) -> None:
    with pytest.raises(DoesNotExist, match=r"26\.99"):
        await service.call("orch_estimate", {"project": "udl", "task": "26.99"})


async def test_a_model_with_no_samples_uses_the_project_s_rate(service: UDLService) -> None:
    # (27.10's review: a merged task whose assignee's model has no samples yet is the project's
    # rate, not a key that is not there — and a merged task is in the recent list either way.)
    records = AppRecords(service.db)
    await AgentRecords(records).save_agent(
        Agent(name="fresh", title="fresh", runner="fake", model="brand-new")
    )
    tasks = TaskRecords(records)
    task = await tasks.save_task(
        Task(
            project="udl",
            feature="26",
            key="26.21",
            title="By the new model",
            size="M",
            assignee="fresh",
        )
    )
    await records.save_all(
        [
            StateChange(
                task=task.id,
                from_state=OPEN,
                to_state=IN_PROGRESS,
                at=START,
                by="fresh",
            ),
            StateChange(
                task=task.id,
                from_state=IN_PROGRESS,
                to_state=MERGED,
                at=START + timedelta(hours=3),
                by="fresh",
            ),
        ]
    )
    await tasks.import_task(task.model_copy(update={"state": MERGED}))

    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    # (Its three points at the project's two hours a point: the six of the five samples.)
    recent = next(one for one in found.recent if one.key == "26.21")
    assert recent.estimate == timedelta(hours=6)


async def test_a_feature_s_points_leave_out_a_cancelled_task(service: UDLService) -> None:
    records = AppRecords(service.db)
    tasks = TaskRecords(records)
    dropped = await tasks.save_task(
        Task(project="udl", feature="26", key="26.22", title="Dropped", size="M")
    )
    await tasks.import_task(dropped.model_copy(update={"state": CANCELLED}))

    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    (feature,) = found.features
    assert feature.points == 8, "the five merged and the queued three-point task, not the cancelled"
    assert feature.merged == 5


async def test_an_imported_merged_task_counts_as_merged(service: UDLService) -> None:
    # (An import writes no move, so a plan's `[x]` has no `MERGED` change: it is merged all the
    # same, and the feature's merged points say so.)
    records = AppRecords(service.db)
    await FeatureRecords(records).save_feature(
        Feature(project="udl", key="27", title="Agents", order=27)
    )
    tasks = TaskRecords(records)
    imported = await tasks.save_task(
        Task(project="udl", feature="27", key="27.1", title="From the plan", size="M")
    )
    await tasks.import_task(imported.model_copy(update={"state": MERGED}))

    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    feature = next(one for one in found.features if one.key == "27")
    assert (feature.points, feature.merged) == (3, 3)
    assert feature.forecast is None, "nothing is left of it"


async def test_a_task_that_ran_past_its_estimate_has_nothing_left(service: UDLService) -> None:
    # (27.10's review: `left_of` clamps at nothing, and nothing must not read as "not known" —
    # an overrun task cannot push the forecast out by its whole estimate again.)
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(Project(name="solo", title="Solo"))
    await FeatureRecords(records).save_feature(
        Feature(project="solo", key="1", title="One", order=1)
    )
    tasks = TaskRecords(records)
    overrun = await tasks.save_task(
        Task(
            project="solo",
            feature="1",
            key="1.1",
            title="Overrun",
            size="M",
            assignee="deepseek-a",
        )
    )
    await tasks.import_task(overrun.model_copy(update={"state": IN_PROGRESS}))
    await records.save_all(
        [
            StateChange(
                task=overrun.id,
                from_state=OPEN,
                to_state=IN_PROGRESS,
                at=datetime.now(UTC) - timedelta(hours=10),
                by="deepseek-a",
            )
        ]
    )

    found = await service.call("orch_progress", {"project": "solo"})

    assert isinstance(found, Progress)
    assert found.forecast is None, "nothing is left of it, so there is no forecast to give"


async def test_an_imported_merge_is_not_a_recent_task(service: UDLService) -> None:
    # (Its history says nothing of hours, so it is no sample and no recent task: it would
    # otherwise read as zero hours of work, and drag `estimate_ratio` to nothing.)
    records = AppRecords(service.db)
    await FeatureRecords(records).save_feature(
        Feature(project="udl", key="27", title="Agents", order=27)
    )
    tasks = TaskRecords(records)
    imported = await tasks.save_task(
        Task(project="udl", feature="27", key="27.1", title="From the plan", size="M")
    )
    await tasks.import_task(imported.model_copy(update={"state": MERGED}))

    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    assert all(one.key != "27.1" for one in found.recent)
    assert found.estimate_ratio == 1.0, "the five worked tasks, not an imported one at zero"


async def test_a_day_lists_the_tasks_merged_that_day(service: UDLService) -> None:
    found = await service.call(
        "orch_progress_day", {"project": "udl", "day": TODAY.date().isoformat()}
    )

    assert isinstance(found, DayProgress)
    assert found.day == TODAY.date()
    assert found.points == 1
    assert [one.key for one in found.tasks] == ["26.5"]
    task = found.tasks[0]
    assert (task.title, task.feature, task.size, task.points) == ("Merged 4", "26", "S", 1)
    assert task.merged_at == merged_at(0)


async def test_a_day_with_no_merges_has_an_empty_list(service: UDLService) -> None:
    empty = TODAY - timedelta(days=4)
    found = await service.call(
        "orch_progress_day", {"project": "udl", "day": empty.date().isoformat()}
    )

    assert isinstance(found, DayProgress)
    assert (found.day, found.points, found.tasks) == (empty.date(), 0, [])


async def test_a_day_reads_only_that_day(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = AppRecords(service.db)
    earlier = TODAY - timedelta(days=20)

    async def add_earlier_moves(count: int) -> None:
        await records.save_all(
            [
                StateChange(
                    task=UUID(int=100_000 + index),
                    from_state=IN_PROGRESS,
                    to_state=MERGED,
                    at=earlier + timedelta(seconds=index),
                    by="deepseek-a",
                )
                for index in range(count)
            ]
        )

    R = TypeVar("R", bound=Record)

    async def read_count() -> int:
        original = service.db.list_records
        read = 0

        async def counting(kind: type[R], query: RecordQuery) -> list[R]:
            nonlocal read
            found = await original(kind, query)
            if kind is StateChange:
                read += len(found)
            return found

        monkeypatch.setattr(service.db, "list_records", counting)
        try:
            found = await service.call(
                "orch_progress_day", {"project": "udl", "day": TODAY.date().isoformat()}
            )
        finally:
            monkeypatch.setattr(service.db, "list_records", original)
        assert isinstance(found, DayProgress)
        assert [one.key for one in found.tasks] == ["26.5"]
        return read

    await add_earlier_moves(200)
    with_200 = await read_count()
    await add_earlier_moves(1_800)
    with_2_000 = await read_count()
    assert with_2_000 == with_200


async def test_a_day_reads_only_the_candidate_tasks(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = AppRecords(service.db)
    tasks = TaskRecords(records)

    async def read_task_count() -> int:
        original_list = service.db.list_records
        original_get = service.db.get_record
        read = 0
        R = TypeVar("R", bound=Record)

        async def counting(kind: type[R], query: RecordQuery) -> list[R]:
            nonlocal read
            found = await original_list(kind, query)
            if kind is Task:
                read += len(found)
            return found

        async def getting(kind: type[R], record_id: UUID) -> R | None:
            nonlocal read
            found = await original_get(kind, record_id)
            if kind is Task and found is not None:
                read += 1
            return found

        monkeypatch.setattr(service.db, "list_records", counting)
        monkeypatch.setattr(service.db, "get_record", getting)
        try:
            found = await service.call(
                "orch_progress_day", {"project": "udl", "day": TODAY.date().isoformat()}
            )
        finally:
            monkeypatch.setattr(service.db, "list_records", original_list)
            monkeypatch.setattr(service.db, "get_record", original_get)
        assert isinstance(found, DayProgress)
        assert [one.key for one in found.tasks] == ["26.5"]
        return read

    assert await read_task_count() == 1
    for number in range(30):
        await tasks.save_task(
            Task(project="udl", feature="26", key=f"26.{100 + number}", title=f"Other {number}")
        )
    assert await read_task_count() == 1


async def test_a_day_uses_the_last_merge_and_agrees_with_the_series(service: UDLService) -> None:
    records = AppRecords(service.db)
    tasks = TaskRecords(records)
    day_one = TODAY - timedelta(days=8)
    day_three = TODAY - timedelta(days=6)
    task = await tasks.save_task(
        Task(project="udl", feature="26", key="26.50", title="Merged twice", size="S")
    )
    await tasks.import_task(task.model_copy(update={"state": MERGED}))
    await records.save_all(
        [
            StateChange(
                task=task.id,
                from_state=OPEN,
                to_state=MERGED,
                at=day_one + timedelta(hours=12),
                by="deepseek-a",
            ),
            StateChange(
                task=task.id,
                from_state=MERGED,
                to_state=OPEN,
                at=day_one + timedelta(days=1, hours=12),
                by="deepseek-a",
            ),
            StateChange(
                task=task.id,
                from_state=OPEN,
                to_state=MERGED,
                at=day_three + timedelta(hours=12),
                by="deepseek-a",
            ),
        ]
    )
    one = await service.call(
        "orch_progress_day", {"project": "udl", "day": day_one.date().isoformat()}
    )
    three = await service.call(
        "orch_progress_day", {"project": "udl", "day": day_three.date().isoformat()}
    )
    assert isinstance(one, DayProgress)
    assert isinstance(three, DayProgress)
    assert one.tasks == []
    assert [item.key for item in three.tasks] == ["26.50"]
    series = await service.call("orch_progress", {"project": "udl", "all": True})
    assert isinstance(series, Progress)
    points = {point.day: point.merged for point in series.series}
    assert points.get(day_one.date(), 0) == 0
    assert points.get(day_three.date(), 0) == 1


async def test_an_unsized_task_merged_that_day_is_listed_with_no_size_and_no_points(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    tasks = TaskRecords(records)
    unsized = await tasks.save_task(
        Task(project="udl", feature="26", key="26.30", title="Unsized", size=None)
    )
    await tasks.import_task(unsized.model_copy(update={"state": MERGED}))
    await records.save_all(
        [
            StateChange(
                task=unsized.id,
                from_state=OPEN,
                to_state=MERGED,
                at=merged_at(0),
                by="deepseek-a",
            )
        ]
    )

    found = await service.call(
        "orch_progress_day", {"project": "udl", "day": TODAY.date().isoformat()}
    )

    assert isinstance(found, DayProgress)
    assert [one.key for one in found.tasks] == ["26.30", "26.5"]
    by_key = {one.key: one for one in found.tasks}
    assert (by_key["26.30"].size, by_key["26.30"].points) == (None, 0)
    assert found.points == 1


async def test_all_starts_the_series_at_the_earliest_task_day(service: UDLService) -> None:
    found = await service.call("orch_progress", {"project": "udl", "all": True})

    assert isinstance(found, Progress)
    assert found.series[0].day == (TODAY - timedelta(days=10)).date()
    assert found.series[-1].day == TODAY.date()
    assert sum(one.merged for one in found.series) == 5


async def test_all_with_no_sized_tasks_starts_today(service: UDLService) -> None:
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(Project(name="bare", title="Bare"))
    await FeatureRecords(records).save_feature(
        Feature(project="bare", key="1", title="Bare", order=1)
    )
    await TaskRecords(records).save_task(
        Task(project="bare", feature="1", key="1.1", title="Unsized", size=None)
    )

    found = await service.call("orch_progress", {"project": "bare", "all": True})

    assert isinstance(found, Progress)
    assert [one.day for one in found.series] == [TODAY.date()]
    assert (found.points, found.merged) == (0, 0)


async def test_all_ignores_a_since(service: UDLService) -> None:
    found = await service.call(
        "orch_progress",
        {"project": "udl", "all": True, "since": (TODAY - timedelta(days=2)).isoformat()},
    )

    assert isinstance(found, Progress)
    assert found.series[0].day == (TODAY - timedelta(days=10)).date()


# ---------------------------------------------------------------------------------------------
# True progress (45.19): tasks counted beside the points, and a forecast only when there is one
# ---------------------------------------------------------------------------------------------


async def test_a_feature_carries_its_tasks_and_its_unsized_count(service: UDLService) -> None:
    await TaskRecords(AppRecords(service.db)).save_task(
        Task(project="udl", feature="26", key="26.11", title="No size yet")
    )

    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    (feature,) = found.features
    assert (feature.tasks, feature.tasks_merged, feature.unsized) == (7, 5, 1)
    # (The old numbers keep their meaning: the points of the sized tasks, merged and not.)
    assert (feature.points, feature.merged) == (8, 5)
    assert feature.forecast is not None
    assert feature.forecast.likely > datetime.now(UTC)


async def test_a_feature_with_only_unsized_tasks_has_no_forecast(service: UDLService) -> None:
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(Project(name="bare", title="Bare"))
    await FeatureRecords(records).save_feature(
        Feature(project="bare", key="1", title="Bare", order=1)
    )
    tasks = TaskRecords(records)
    for number in (1, 2):
        await tasks.save_task(
            Task(project="bare", feature="1", key=f"1.{number}", title=f"Unsized {number}")
        )

    found = await service.call("orch_progress", {"project": "bare"})

    assert isinstance(found, Progress)
    (feature,) = found.features
    assert (feature.tasks, feature.tasks_merged, feature.unsized) == (2, 0, 2)
    assert (feature.points, feature.merged) == (0, 0)
    assert feature.forecast is None
    assert found.forecast is None


async def test_no_enabled_agent_has_no_forecast(service: UDLService) -> None:
    records = AppRecords(service.db)
    agents = AgentRecords(records)
    agent = await agents.agent("deepseek-a")
    assert agent is not None
    await agents.save_agent(agent.model_copy(update={"enabled": False}))

    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    assert found.forecast is None
    (feature,) = found.features
    assert feature.forecast is None


async def test_an_enabled_agent_without_hours_has_no_forecast(service: UDLService) -> None:
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(Project(name="quiet", title="Quiet"))
    await FeatureRecords(records).save_feature(
        Feature(project="quiet", key="1", title="Quiet", order=1)
    )
    await AgentRecords(records).save_agent(
        Agent(name="idle", title="idle", runner="fake", model="m")
    )
    await TaskRecords(records).save_task(
        Task(project="quiet", feature="1", key="1.1", title="Waiting", size="M", assignee="idle")
    )

    found = await service.call("orch_progress", {"project": "quiet"})

    assert isinstance(found, Progress)
    assert found.forecast is None
    assert found.features[0].forecast is None


async def test_work_assigned_to_a_switched_off_agent_has_no_forecast(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    await AgentRecords(records).save_agent(
        Agent(name="off", title="off", runner="fake", model="m", enabled=False)
    )
    await TaskRecords(records).save_task(
        Task(project="udl", feature="26", key="26.12", title="Nobody's", size="M", assignee="off")
    )

    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    assert found.forecast is None
    (feature,) = found.features
    assert feature.forecast is None


async def test_nothing_left_has_no_forecast(service: UDLService) -> None:
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(Project(name="done", title="Done"))
    await FeatureRecords(records).save_feature(
        Feature(project="done", key="1", title="Done", order=1)
    )
    tasks = TaskRecords(records)
    task = await tasks.save_task(
        Task(project="done", feature="1", key="1.1", title="Merged", size="M")
    )
    await tasks.import_task(task.model_copy(update={"state": MERGED}))

    found = await service.call("orch_progress", {"project": "done"})

    assert isinstance(found, Progress)
    assert found.forecast is None
    assert found.features[0].forecast is None


async def test_the_project_forecast_counts_the_tasks_without_a_size(service: UDLService) -> None:
    await TaskRecords(AppRecords(service.db)).save_task(
        Task(project="udl", feature="26", key="26.13", title="No size")
    )

    found = await service.call("orch_progress", {"project": "udl"})

    assert isinstance(found, Progress)
    assert found.forecast is not None
    assert found.forecast.unsized == 1


# ---------------------------------------------------------------------------------------------
# How many tasks a project has (45.24)
# ---------------------------------------------------------------------------------------------


async def test_progress_counts_no_tasks_with_every_state_at_zero(service: UDLService) -> None:
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(Project(name="empty", title="Empty"))

    found = await service.call("orch_progress", {"project": "empty"})

    assert isinstance(found, Progress)
    assert found.tasks is not None
    assert found.tasks.total == 0
    assert list(found.tasks.by_state) == list(STATE)
    assert found.tasks.by_state == dict.fromkeys(STATE, 0)


async def test_progress_counts_every_state_and_cancelled_in_the_total(service: UDLService) -> None:
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(Project(name="every", title="Every"))
    await FeatureRecords(records).save_feature(
        Feature(project="every", key="1", title="Every", order=1)
    )
    tasks = TaskRecords(records)
    for number, state in enumerate(STATE, start=1):
        task = await tasks.save_task(
            Task(project="every", feature="1", key=f"1.{number}", title=f"Task {number}")
        )
        if state != OPEN:
            await tasks.import_task(task.model_copy(update={"state": state}))

    found = await service.call("orch_progress", {"project": "every"})

    assert isinstance(found, Progress)
    assert found.tasks == TaskCounts(total=len(STATE), by_state=dict.fromkeys(STATE, 1))
    assert list(found.tasks.by_state) == list(STATE)
    assert found.tasks.by_state[CANCELLED] == 1


async def test_a_guest_of_one_feature_counts_only_that_feature_s_tasks(tmp_path: Path) -> None:
    registry = orch_registry()
    hub_config = HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )
    async with (
        hub_manager(hub_config, registry) as hub,
        UDLService(settings(tmp_path), registry=registry, workspace="acme", hub_db=hub) as one,
    ):
        records = AppRecords(one.db)
        await ProjectRecords(records).save_project(
            Project(name="udl", title="udl", merge=MergePolicy.HUMAN, rules="Rules.")
        )
        features = FeatureRecords(records)
        await features.save_feature(Feature(project="udl", key="26", title="Mine"))
        await features.save_feature(Feature(project="udl", key="27", title="Hidden"))
        tasks = TaskRecords(records)
        mine = await tasks.save_task(Task(project="udl", feature="26", key="26.1", title="Mine"))
        await tasks.import_task(mine.model_copy(update={"state": MERGED}))
        await tasks.save_task(Task(project="udl", feature="27", key="27.1", title="Hidden one"))
        hidden = await tasks.save_task(
            Task(project="udl", feature="27", key="27.2", title="Hidden two")
        )
        await tasks.import_task(hidden.model_copy(update={"state": CANCELLED}))
        user = await hub.upsert_record(
            User(handle="fay", display_name="Fay", status=UserStatus.ACTIVE)
        )
        await hub.upsert_record(Membership(user="fay", workspace="acme", role=Role.GUEST))
        await hub.upsert_record(
            CustomRole(
                workspace="acme",
                name="one-feature",
                statements=[
                    Statement(
                        effect="allow",
                        permissions=("orch.read",),
                        resources=("feature:udl/26",),
                    )
                ],
            )
        )
        await hub.upsert_record(
            RoleBinding(workspace="acme", subject="user:fay", role="one-feature")
        )
        token = current_principal.set(
            Principal(
                kind=PrincipalKind.USER,
                name=user.handle,
                user_id=user.id,
                workspace="acme",
                role="guest",
            )
        )
        try:
            found = await one.call("orch_progress", {"project": "udl"})
        finally:
            current_principal.reset(token)

    assert isinstance(found, Progress)
    assert found.tasks is not None
    assert found.tasks.total == 1
    assert found.tasks.by_state == {state: (1 if state == MERGED else 0) for state in STATE}
    assert [feature.key for feature in found.features] == ["26"]
