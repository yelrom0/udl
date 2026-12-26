"""
------------------
- reporting.py -
------------------

27.10's numbers, gathered from orch's records: a project's progress (`orch_progress`) and one
task's estimate (`orch_estimate`).

The arithmetic is `timing`'s, `estimates`' and `progress`'s, all pure; this is where the records
are read into their shapes — each task's history and waits, each agent's model and its hours a
day, each feature's points — and the answers are put together.
"""

# System Imports
import statistics
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Final
from uuid import UUID

# Local Imports
from udl.db.records import RecordQuery
from udl.errors import DoesNotExist
from udl.people.grants import ResourceFilter
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.estimates import (
    DEFAULT,
    Rate,
    Sample,
    estimate,
    hours_per_point,
    points_of,
    spread,
)
from udl.plugins.apps.orch.models import (
    CANCELLED,
    DONE,
    IN_PROGRESS,
    MERGED,
    POINTS,
    STATE,
    DayProgress,
    DayTask,
    Estimate,
    FeatureProgress,
    ForecastInfo,
    ModelRow,
    Progress,
    RateInfo,
    RecentTask,
    SeriesPoint,
    State,
    TaskCounts,
    Totals,
    as_shape,
)
from udl.plugins.apps.orch.models import Task as Shaped
from udl.plugins.apps.orch.progress import (
    Card,
    Forecast,
    Load,
    finishes,
    pace,
    series,
)
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Feature,
    FeatureRecords,
    ProjectRecords,
    StateChange,
    Task,
    TaskRecords,
    Wait,
)
from udl.plugins.apps.orch.timing import by_agent, working_time

CLOSED: Final[tuple[str, ...]] = (MERGED, DONE, CANCELLED)
"""The states a task is no longer open in."""

DAYS: Final = 7
"""The days an agent's hours a day (and the pace) are learned over."""

RECENT: Final = 20
"""How many merged tasks a progress page shows."""

SPAN: Final = 30
"""The days a series covers when a caller names no `since`."""

FEWEST: Final = 1.0
"""The hours a day below which an agent's own rate is not used."""

type Rates = Mapping[str | None, Rate]
"""What a point costs, by model (`None`: the model of an agent nobody knows)."""

type Spreads = Mapping[str | None, tuple[float, float]]
"""How far the actual hours fell from a rate, by model: its 25th and 75th percentile."""


def _task_resource(task: Task) -> str:
    """The resource a task hangs on (as orch's own filter names it)."""
    return f"feature:{task.project}/{task.feature}/{task.key}"


def _feature_resource(feature: Feature) -> str:
    """The resource a feature hangs on."""
    return f"feature:{feature.project}/{feature.key}"


class Reporting:
    """A project's progress, gathered from its records."""

    def __init__(self, records: AppRecords, *, now: datetime) -> None:
        self._records = records
        self._now = now

    async def progress(
        self,
        project: str,
        *,
        since: datetime | None = None,
        all_days: bool = False,
        read: ResourceFilter | None = None,
    ) -> Progress:
        """The project's burn-up, pace, forecast, features, models and recent tasks."""
        await ProjectRecords(self._records).require(project)
        tasks = await TaskRecords(self._records).tasks(project)
        if read is not None:
            tasks = [task for task in tasks if read.allows(_task_resource(task))]
        history, rests = await self._histories(task.id for task in tasks)
        agents = {agent.name: agent for agent in await AgentRecords(self._records).agents()}
        samples = self._samples(tasks, history, rests, agents)
        # (Every model an agent runs, so an agent with no samples is still a rate — its project's,
        # or the default — rather than a key that is not there.)
        every = _models(samples) | {agent.model or None for agent in agents.values()} | {None}
        rates = {model: hours_per_point(samples, model=model) for model in every}
        spreads = {model: spread(_mine(samples, model), rate=rate) for model, rate in rates.items()}
        hours_a_day = self._hours_a_day(history, rests, agents)
        merged = {task.id: moved_at(history[task.id]) for task in tasks}
        remaining = {
            task.id: left_of(task, history[task.id], rests[task.id], rates, agents, self._now)
            for task in tasks
        }
        cards = [
            Card(
                points=points_of(task.size) or 0,
                created_at=task.created_at,
                merged_at=merged[task.id],
                cancelled_at=_when(history[task.id], CANCELLED),
            )
            for task in tasks
            if points_of(task.size) is not None
        ]
        if all_days:
            earliest = [
                one
                for card in cards
                for one in (
                    card.created_at.date(),
                    card.merged_at.date() if card.merged_at is not None else None,
                    card.cancelled_at.date() if card.cancelled_at is not None else None,
                )
                if one is not None
            ]
            start = datetime.combine(
                min(earliest) if earliest else self._now.date(),
                datetime.min.time(),
                tzinfo=self._now.tzinfo,
            )
        else:
            start = since or self._now - timedelta(days=SPAN)
        points = series(cards, since=start, now=self._now)
        features = await FeatureRecords(self._records).features(project)
        if read is not None:
            features = [feature for feature in features if read.may_see(_feature_resource(feature))]
        counts: dict[State, int] = dict.fromkeys(STATE, 0)
        for task in tasks:
            counts[task.state] += 1
        return Progress(
            project=project,
            tasks=TaskCounts(total=len(tasks), by_state=counts),
            series=[
                SeriesPoint(day=one.day, points=one.points, merged=one.merged) for one in points
            ],
            # (The whole of the work, not only the days the series holds: a page that shows the
            # last thirty days still says how much of all of it is done. Its scope is the
            # series' own, so the two never disagree about a cancelled task.)
            points=points[-1].points if points else 0,
            merged=sum(
                card.points
                for card in cards
                if card.merged_at is not None and card.cancelled_at is None
            ),
            pace=pace(points),
            forecast=_info(
                _forecast_of(
                    tasks,
                    rates,
                    spreads,
                    hours_a_day,
                    agents,
                    remaining=remaining,
                    now=self._now,
                )
            ),
            features=[
                self._feature(
                    feature, tasks, history, rates, spreads, hours_a_day, agents, remaining
                )
                for feature in features
            ],
            models=self._model_rows(samples, rates, agents),
            recent=self._recent(tasks, history, rests, rates, agents),
            estimate_ratio=self._ratio(tasks, history, rests, rates, agents),
        )

    async def day_progress(self, project: str, day: date) -> DayProgress:
        """The tasks merged on `day`, by key (unsized ones have no size and no points).

        Reads the StateChange pages for every project from the end of that day back to its
        start, then the StateChange and Wait records of the candidates those moves name (by
        their ids), and each candidate task by its id; it does not read the project's whole
        history or its other tasks.
        """
        await ProjectRecords(self._records).require(project)
        start = datetime.combine(day, datetime.min.time(), tzinfo=self._now.tzinfo)
        end = start + timedelta(days=1)
        candidates: set[UUID] = set()
        offset = 0
        page_size = 200
        while True:
            page = await self._records.list(
                StateChange,
                RecordQuery(before={"at": end}, order_by="at", limit=page_size, offset=offset),
            )
            if not page:
                break
            stopped = False
            for change in page:
                if change.at < start:
                    stopped = True
                    continue
                if change.to_state == MERGED:
                    candidates.add(change.task)
            if stopped or len(page) < page_size:
                break
            offset += page_size
        if not candidates:
            return DayProgress(day=day, points=0, tasks=[])
        history, _ = await self._histories(candidates)
        merged_tasks: list[DayTask] = []
        for task_id in candidates:
            task = await self._records.get(Task, task_id)
            if task is None or task.project != project:
                continue
            at = moved_at(history.get(task_id, []))
            if at is None or not (start <= at < end):
                continue
            merged_tasks.append(
                DayTask(
                    key=task.key,
                    title=task.title,
                    feature=task.feature,
                    size=task.size,
                    points=points_of(task.size) or 0,
                    merged_at=at,
                )
            )
        merged_tasks.sort(key=lambda one: one.key)
        return DayProgress(
            day=day,
            points=sum(one.points for one in merged_tasks),
            tasks=merged_tasks,
        )

    async def estimate(self, project: str, key: str) -> Estimate:
        """One task's size, its estimate and the time worked on it so far."""
        await ProjectRecords(self._records).require(project)
        tasks = TaskRecords(self._records)
        found = await tasks.task(project, key)
        if found is None:
            raise DoesNotExist(f"There is no task {key!r} in {project!r}")
        everything = await tasks.tasks(project)
        # (The rate is learned from the merged, sized tasks; the found task's own history is
        # read for its worked time. Other open tasks' histories say nothing about the rate.)
        sampled = [
            one
            for one in everything
            if one.id == found.id
            or (points_of(one.size) is not None and one.state in (MERGED, DONE))
        ]
        history, rests = await self._histories(one.id for one in sampled)
        agents = {agent.name: agent for agent in await AgentRecords(self._records).agents()}
        samples = self._samples(sampled, history, rests, agents)
        mine = history.get(found.id, [])
        model = _rate_model(found, history, agents)
        rate = hours_per_point(samples, model=model)
        return Estimate(
            task=as_shape(Shaped, found),
            size=found.size,
            estimate=estimate(points_of(found.size), rate),
            worked=working_time(mine, rests.get(found.id, []), now=self._now),
        )

    # -- what the records say ------------------------------------------------------------------

    async def _histories(
        self, ids: Iterable[UUID]
    ) -> tuple[dict[UUID, list[StateChange]], dict[UUID, list[Wait]]]:
        """The moves and the waits of the tasks `ids`, by each task's id. One read per kind for
        the whole project (in lots of 1,000 tasks), not one for every task, and no other
        project's history (45.15): what is answered is the same."""
        wanted = set(ids)
        history: dict[UUID, list[StateChange]] = {task: [] for task in wanted}
        rests: dict[UUID, list[Wait]] = {task: [] for task in wanted}
        ordered = sorted(wanted)
        for start in range(0, len(ordered), 1_000):
            lot = frozenset(ordered[start : start + 1_000])
            for move in await self._records.list(StateChange, RecordQuery(among={"task": lot})):
                if move.task in wanted:
                    history[move.task].append(move)
            for rest in await self._records.list(Wait, RecordQuery(among={"task": lot})):
                if rest.task in wanted:
                    rests[rest.task].append(rest)
        for moves in history.values():
            moves.sort(key=lambda one: one.at)
        return history, rests

    def _samples(
        self,
        tasks: Sequence[Task],
        history: Mapping[UUID, Sequence[StateChange]],
        waits: Mapping[UUID, Sequence[Wait]],
        agents: Mapping[str, Agent],
    ) -> list[Sample]:
        """The merged, sized tasks as samples: each agent that worked one is a sample of its own
        model (a task handed on is two), dated the day it merged."""
        found: list[Sample] = []
        for task in tasks:
            points = points_of(task.size)
            merged = moved_at(history.get(task.id, []))
            if points is None or merged is None:
                continue
            worked = by_agent(history.get(task.id, []), waits.get(task.id, []), now=self._now)
            found.extend(
                Sample(model=_model_of(agent, agents), points=points, hours=hours, merged_at=merged)
                for agent, hours in worked.items()
            )
        return found

    def _hours_a_day(
        self,
        history: Mapping[UUID, Sequence[StateChange]],
        rests: Mapping[UUID, Sequence[Wait]],
        agents: Mapping[str, Agent],
    ) -> dict[str, float]:
        """Each agent's working hours a day over the last `DAYS` (0.0 when it has none)."""
        since = self._now - timedelta(days=DAYS)
        worked: dict[str, timedelta] = {}
        for task, moves in history.items():
            for agent, hours in by_agent(
                moves, rests.get(task, []), now=self._now, since=since
            ).items():
                worked[agent] = worked.get(agent, timedelta(0)) + hours
        return {
            name: worked.get(name, timedelta(0)).total_seconds() / 3600 / DAYS for name in agents
        }

    def _feature(
        self,
        feature: Feature,
        tasks: Sequence[Task],
        history: Mapping[UUID, Sequence[StateChange]],
        rates: Rates,
        spreads: Spreads,
        hours_a_day: Mapping[str, float],
        agents: Mapping[str, Agent],
        remaining: Mapping[UUID, timedelta],
    ) -> FeatureProgress:
        """A feature's points, its merged points, and when what is left of it is done.

        Its points are the series': a cancelled task is not part of what the feature is any more.
        A task that is merged or done counts as merged, whatever its history says — an imported
        plan's `[x]` writes no move (27.10's records say so), and it is merged all the same."""
        mine = [task for task in tasks if task.feature == feature.key and task.state != CANCELLED]
        totals = Totals.of(mine)
        return FeatureProgress(
            key=feature.key,
            title=feature.title,
            points=totals.points,
            merged=totals.points_merged,
            tasks=totals.tasks,
            tasks_merged=totals.tasks_merged,
            unsized=totals.unsized,
            forecast=_info(
                _forecast_of(
                    mine,
                    rates,
                    spreads,
                    hours_a_day,
                    agents,
                    remaining=remaining,
                    now=self._now,
                )
            ),
        )

    def _model_rows(
        self, samples: Sequence[Sample], rates: Rates, agents: Mapping[str, Agent]
    ) -> list[ModelRow]:
        """What a point costs each model, and what each size came to for it."""
        found: list[ModelRow] = []
        for model in sorted(_models(samples), key=lambda one: one or ""):
            mine = _mine(samples, model)
            hours: dict[str, list[float]] = {}
            for one in mine:
                hours.setdefault(_size_of(one.points), []).append(one.hours.total_seconds() / 3600)
            found.append(
                ModelRow(
                    model=model or "unknown",
                    runner=_runner_of(model, agents),
                    tasks=len(mine),
                    hours_per_point=_rate_info(rate_in(rates, model)),
                    hours_per_size={
                        size: statistics.median(found) for size, found in hours.items()
                    },
                )
            )
        return found

    def _recent(
        self,
        tasks: Sequence[Task],
        history: Mapping[UUID, Sequence[StateChange]],
        waits: Mapping[UUID, Sequence[Wait]],
        rates: Rates,
        agents: Mapping[str, Agent],
    ) -> list[RecentTask]:
        """The last `RECENT` merged, sized tasks: what each was estimated at, and what it took."""
        merged = [
            (task, moved_at(history.get(task.id, [])))
            for task in tasks
            if points_of(task.size) is not None
        ]
        merged = [(task, at) for task, at in merged if at is not None]
        merged.sort(key=lambda pair: pair[1] or self._now, reverse=True)
        found: list[RecentTask] = []
        for task, _ in merged[:RECENT]:
            if task.size is None:  # (only sized tasks are merged here; it narrows the type)
                continue
            expected = estimate(points_of(task.size) or 0, _rate_for(task, history, rates, agents))
            found.append(
                RecentTask(
                    key=task.key,
                    title=task.title,
                    size=task.size,
                    estimate=expected or timedelta(0),
                    actual=working_time(
                        history.get(task.id, []), waits.get(task.id, []), now=self._now
                    ),
                )
            )
        return found

    def _ratio(
        self,
        tasks: Sequence[Task],
        history: Mapping[UUID, Sequence[StateChange]],
        waits: Mapping[UUID, Sequence[Wait]],
        rates: Rates,
        agents: Mapping[str, Agent],
    ) -> float:
        """The median of actual ÷ estimated over the recent tasks (0.0 when there are none)."""
        ratios = [
            one.actual.total_seconds() / one.estimate.total_seconds()
            for one in self._recent(tasks, history, waits, rates, agents)
            if one.estimate.total_seconds() > 0
        ]
        return statistics.median(ratios) if ratios else 0.0


def _forecast_of(
    tasks: Sequence[Task],
    rates: Rates,
    spreads: Spreads,
    hours_a_day: Mapping[str, float],
    agents: Mapping[str, Agent],
    *,
    remaining: Mapping[UUID, timedelta],
    now: datetime,
) -> Forecast | None:
    """`finishes` over the work `tasks` are: each agent's own in queue order, and the tasks
    nobody has spread over the enabled implementers in name order. None when there is no
    forecast to give: nothing is left, no enabled implementer takes the work (none is enabled,
    or a task is assigned to one that is not), or nobody has worked hours to learn from."""
    enabled = [
        agent for agent in sorted(agents.values(), key=lambda one: one.name) if agent.enabled
    ]
    names = {agent.name for agent in enabled}
    average = _average_day(hours_a_day, [agent.name for agent in enabled])
    loads: dict[str, list[timedelta]] = {agent.name: [] for agent in enabled}
    unassigned: list[Task] = []
    unsized = 0
    for task in tasks:
        if task.state in CLOSED:
            continue
        if points_of(task.size) is None:
            unsized += 1
        elif task.assignee is None:
            unassigned.append(task)
        elif task.assignee not in names:
            # (Sized work left for an agent that is not switched on: nobody enabled takes it.)
            return None
        else:
            loads[task.assignee].append(_hours_left(task, remaining, rates, agents))
    for index, task in enumerate(
        sorted(unassigned, key=lambda one: (one.position is None, one.position or 0, one.key))
    ):
        if enabled:
            loads[enabled[index % len(enabled)].name].append(
                _hours_left(task, remaining, rates, agents)
            )
    found: list[Load] = []
    for name, hours in loads.items():
        left = sum(hours, timedelta(0))
        if left <= timedelta(0):
            continue
        found.append(
            Load(
                agent=name,
                hours=left,
                hours_a_day=_day_of(name, hours_a_day, average),
                low=_low_or_high(_model_of(name, agents), spreads, low=True),
                high=_low_or_high(_model_of(name, agents), spreads, low=False),
            )
        )
    forecast = finishes(found, now=now)
    if forecast is None:
        return None
    return Forecast(
        likely=forecast.likely, early=forecast.early, late=forecast.late, unsized=unsized
    )


def _hours_left(
    task: Task,
    remaining: Mapping[UUID, timedelta],
    rates: Rates,
    agents: Mapping[str, Agent],
) -> timedelta:
    """What is left of `task` as the forecast counts it: what has been worked off its estimate, or
    its estimate when nobody has started it — never its whole estimate because nothing is left
    (a zero is a zero, and `or` would read it as "not known")."""
    left = remaining.get(task.id)
    return left if left is not None else _left(task, rates, agents)


def _left(task: Task, rates: Rates, agents: Mapping[str, Agent]) -> timedelta:
    """A queued task's estimate, at its agent's model's rate (the project's, or the default, when
    that model has no samples yet)."""
    rate = rate_in(rates, _model_of(task.assignee, agents))
    return estimate(points_of(task.size) or 0, rate) or timedelta(0)


def left_of(
    task: Task,
    changes: Sequence[StateChange],
    waits: Sequence[Wait],
    rates: Rates,
    agents: Mapping[str, Agent],
    now: datetime,
) -> timedelta:
    """What is left of a task: its estimate, less the time already worked on it (its estimate
    itself for a task nobody has started)."""
    left = _left(task, rates, agents) - working_time(changes, waits, now=now)
    return left if left > timedelta(0) else timedelta(0)


def rate_in(rates: Rates, model: str | None) -> Rate:
    """The rate for `model`: its own when it has one, else the project's (the rate of a model
    nobody knows, which is `rates[None]`'s)."""
    return rates.get(model) or rates.get(None) or Rate(DEFAULT, "default")


def _rate_for(
    task: Task,
    history: Mapping[UUID, Sequence[StateChange]],
    rates: Rates,
    agents: Mapping[str, Agent],
) -> Rate:
    """The rate a task's estimate is at: its assignee's model's, else the one that last worked
    it, else the project's."""
    return rate_in(rates, _rate_model(task, history, agents))


def _day_of(name: str, hours_a_day: Mapping[str, float], average: float) -> float:
    """An agent's hours a day: its own when it has worked lately, else the project's average
    (0.0 when nobody has worked lately: there is no forecast to give)."""
    own = hours_a_day.get(name, 0.0)
    if own >= FEWEST:
        return own
    return average if average >= FEWEST else 0.0


def _average_day(hours_a_day: Mapping[str, float], names: Sequence[str]) -> float:
    """The project's agents' average hours a day, over those that have worked lately."""
    worked = [hours_a_day.get(name, 0.0) for name in names]
    worked = [one for one in worked if one >= FEWEST]
    return sum(worked) / len(worked) if worked else 0.0


def _low_or_high(model: str | None, spreads: Spreads, *, low: bool) -> float:
    """A model's rate spread's low or high end (1.0 when nothing is known)."""
    found = spreads.get(model)
    return found[0 if low else 1] if found is not None else 1.0


def _info(found: Forecast | None) -> ForecastInfo | None:
    """`found` as the shape a page reads (None: there is no forecast)."""
    if found is None:
        return None
    return ForecastInfo(
        likely=found.likely, early=found.early, late=found.late, unsized=found.unsized
    )


def _rate_info(rate: Rate) -> RateInfo:
    """A rate as the shape a page reads."""
    return RateInfo(hours=rate.hours_per_point, source=rate.source)


def _model_of(agent: str | None, agents: Mapping[str, Agent]) -> str | None:
    """The model an agent runs (None: an agent nobody knows, or one whose model is empty)."""
    found = agents.get(agent) if agent is not None else None
    return (found.model or None) if found is not None else None


def _last_worked(changes: Sequence[StateChange]) -> str | None:
    """Who last moved a task into `in_progress` (whose model the task is learned from)."""
    for change in reversed(changes):
        if change.to_state == IN_PROGRESS:
            return change.by
    return None


def _runner_of(model: str | None, agents: Mapping[str, Agent]) -> str:
    """The runner of the first agent (by name) that runs `model`."""
    for agent in sorted(agents.values(), key=lambda one: one.name):
        if (agent.model or None) == model:
            return agent.runner
    return ""


def _rate_model(
    task: Task, history: Mapping[UUID, Sequence[StateChange]], agents: Mapping[str, Agent]
) -> str | None:
    """The model a task's estimate is at: its assignee's, else the one that last worked it."""
    return _model_of(task.assignee, agents) or _model_of(
        _last_worked(history.get(task.id, [])), agents
    )


def moved_at(changes: Sequence[StateChange]) -> datetime | None:
    """When a task merged, by its history: the move's time, or None — a plan imported as merged
    writes no move, so when it merged is not known (and its hours are not known either: it is in
    no series' merge, no recent list and no rate)."""
    return _when(changes, MERGED)


def merged_at(task: Task, changes: Sequence[StateChange]) -> datetime | None:
    """When a task merged for a feature's count: its move's time, or — for one imported as merged
    or done — when it was last written, since a plan's `[x]` is what says so. Only a feature's
    points read it this way: what a merge cost, and when, is what its history says."""
    if task.state in (MERGED, DONE):
        return _when(changes, MERGED) or task.updated_at
    return _when(changes, MERGED)


def _when(changes: Sequence[StateChange], state: str) -> datetime | None:
    """When a task last moved to `state` (None: it never did)."""
    for change in reversed(changes):
        if change.to_state == state:
            return change.at
    return None


def _models(samples: Sequence[Sample]) -> set[str | None]:
    """The models that worked a sample."""
    return {one.model for one in samples}


def _mine(samples: Sequence[Sample], model: str | None) -> list[Sample]:
    """The samples of one model."""
    return [one for one in samples if one.model == model]


def _size_of(points: int) -> str:
    """The size worth `points` (for the hours-per-size table)."""
    return next((size for size, worth in POINTS.items() if worth == points), str(points))
