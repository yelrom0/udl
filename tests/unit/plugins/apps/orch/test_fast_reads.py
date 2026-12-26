"""
--------------------------------
- test_fast_reads.py -
--------------------------------

45.15: the three calls the hub's pages read most make the same number of database reads
however many tasks a project has.
"""

# System Imports
import contextlib
import inspect
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from support.engine import settings
from support.orch import orch_registry
from udl.clock import Clock
from udl.core.service import UDLService
from udl.db.records import Record, RecordQuery
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import (
    IN_PROGRESS,
    MERGED,
    Features,
    MergeList,
    NoteKind,
    OwnerKind,
    PullState,
    Tasks,
)
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Feature,
    FeatureRecords,
    Link,
    Note,
    NoteRecords,
    Project,
    ProjectRecords,
    Review,
    StateChange,
    Task,
    TaskRecords,
    Wait,
)

NOW = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)


async def _seeded(tmp_path: Path, count: int, *, clock: Clock | None = None) -> UDLService:
    """A service with `count` merged tasks, each with a history, a wait, a pull, a review and a
    note, so every per-task read these calls make has something to read."""
    running = UDLService(settings(tmp_path), registry=orch_registry(), clock=clock)
    await running.__aenter__()
    records = AppRecords(running.db)
    await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
    await FeatureRecords(records).save_feature(
        Feature(project="udl", key="63", title="Work", spec="x y " * 1900)
    )
    await AgentRecords(records).save_agent(
        Agent(name="doer", title="doer", runner="fake", model="m")
    )
    for i in range(count):
        key = f"63.{i + 1}"
        task = await TaskRecords(records).save_task(
            Task(
                project="udl",
                feature="63",
                key=key,
                title=f"task {i}",
                spec="the spec",
                size="M",
                assignee="doer",
            )
        )
        task = await TaskRecords(records).import_task(task.model_copy(update={"state": MERGED}))
        await records.save(
            StateChange(
                task=task.id,
                from_state=IN_PROGRESS,
                to_state=MERGED,
                at=NOW - timedelta(days=1, minutes=i),
                by="doer",
            )
        )
        await records.save(
            Wait(
                task=task.id,
                wait_kind="ci",
                start=NOW - timedelta(days=1, minutes=i + 1),
                end=NOW - timedelta(days=1, minutes=i),
            )
        )
        await records.save(
            Link(
                project="udl",
                owner_kind=OwnerKind.TASK,
                owner=key,
                link_kind="pull",
                url=f"https://github.com/o/r/pull/{i + 1}",
                state=PullState(state="merged"),
            )
        )
        await records.save(
            Review(
                project="udl",
                task=key,
                head="a" * 40,
                verdict="approve",
                reasons="good",
                by="doer",
                at=NOW - timedelta(days=1, minutes=i),
            )
        )
        await records.save(
            Note(
                owner_kind=OwnerKind.TASK,
                owner=task.id,
                note_kind=NoteKind.SYSTEM,
                text="Merged by doer.",
                author="udl",
                at=NOW - timedelta(days=1, minutes=i),
            )
        )
    return running


def _count_calls(db: object) -> dict[str, int]:
    """Count every database call the service makes, as the speed test does."""
    count: dict[str, int] = {"n": 0}
    for name in [
        x for x in dir(type(db)) if not x.startswith("_") and x not in ("close", "open", "connect")
    ]:
        method = getattr(db, name)
        if not inspect.iscoroutinefunction(method):
            continue

        def wrap(
            method: Callable[..., Awaitable[object]] = method, name: str = name
        ) -> Callable[..., Awaitable[object]]:
            async def counted(*args: object, **kwargs: object) -> object:
                count["n"] += 1
                count[name] = count.get(name, 0) + 1
                return await method(*args, **kwargs)

            return counted

        with contextlib.suppress(AttributeError):
            setattr(db, name, wrap())
    return count


@pytest.mark.parametrize(
    ("operation", "body"),
    [
        ("orch_progress", {"project": "udl"}),
        ("orch_merge_list", {"project": "udl"}),
        ("orch_inbox", {"project": "udl"}),
    ],
)
async def test_the_three_calls_make_the_same_reads_for_20_and_200_tasks(
    tmp_path: Path, operation: str, body: dict[str, str]
) -> None:
    """45.15: reads do not grow with the number of tasks (at most 18 reads).

    66's mentions add one read of their own, the guards' push jobs one more for the
    merge list's guard files, and the inbox's host lines one more: all the same for 20
    and 200 tasks.
    """
    counts: dict[int, int] = {}
    for count in (20, 200):
        service = await _seeded(tmp_path / str(count), count)
        try:
            calls = _count_calls(service.db)
            await service.call(operation, body)
            counts[count] = calls["n"]
        finally:
            await service.__aexit__(None, None, None)
    assert counts[20] == counts[200], (operation, counts)
    assert counts[200] <= 18, (operation, counts)


async def test_a_task_merged_long_ago_keeps_its_merged_by(tmp_path: Path) -> None:
    """45.15 review: a task merged more than 14 days ago but touched since is still listed, and
    its merged-by note is read with the other merged tasks' notes."""
    running = await _seeded(tmp_path, 2)
    try:
        records = AppRecords(running.db)
        tasks = await TaskRecords(records).tasks("udl")
        old_task, recent_task = tasks[0], tasks[1]
        recent_notes = await NoteRecords(records).for_owner(OwnerKind.TASK, old_task.id)
        for one in recent_notes:
            await records.delete(Note, one.id)
        old = await records.save(
            Note(
                owner_kind=OwnerKind.TASK,
                owner=old_task.id,
                note_kind=NoteKind.SYSTEM,
                text="Merged by old.",
                author="udl",
                at=NOW - timedelta(days=40),
            )
        )
        old = await records.db.update_record(
            old.model_copy(update={"created_at": NOW - timedelta(days=40)})
        )
        assert old
        rows = await running.call("orch_merge_list", {"project": "udl"})
        assert isinstance(rows, MergeList)
        done = {row.task: row for row in rows.done}
        assert done[old_task.key].merged_by == "old"
        assert done[recent_task.key].merged_by == "doer"
    finally:
        await running.__aexit__(None, None, None)


async def test_notes_of_old_merged_tasks_are_not_read(tmp_path: Path) -> None:
    """45.15 review: merged rows older than the merge list's 14 days are dropped anyway, so
    neither they nor their notes are made or read."""
    clock = FakeClock(NOW - timedelta(days=60))
    running = await _seeded(tmp_path, 50, clock=clock)
    try:
        records = AppRecords(running.db)
        tasks = await TaskRecords(records).tasks("udl")
        old_ids = {task.id for task in tasks}
        await clock.advance(timedelta(days=60))
        seen: list[Record] = []
        original = running.db.list_records
        name = "list_records"

        async def counting(kind: type[Record], query: RecordQuery) -> list[Record]:
            found = await original(kind, query)
            if kind is Note:
                seen.extend(found)
            return list(found)

        setattr(running.db, name, counting)
        try:
            rows = await running.call("orch_merge_list", {"project": "udl"})
        finally:
            setattr(running.db, name, original)
        assert isinstance(rows, MergeList)
        assert rows.done == []
        assert not [one for one in seen if isinstance(one, Note) and one.owner in old_ids]
    finally:
        await running.__aexit__(None, None, None)


async def test_a_second_project_s_records_are_not_read(tmp_path: Path) -> None:
    """45.15 review: progress and the merge list ask only for their project's tasks' records, so
    a second project's long history is not read at all."""
    running = await _seeded(tmp_path / "first", 2)
    try:

        async def returned(operation: str) -> int:
            seen = {"n": 0}
            original = running.db.list_records
            name = "list_records"

            async def counting(kind: type[Record], query: RecordQuery) -> list[Record]:
                found = await original(kind, query)
                seen["n"] += len(found)
                return list(found)

            setattr(running.db, name, counting)
            try:
                await running.call(operation, {"project": "udl"})
            finally:
                setattr(running.db, name, original)
            return seen["n"]

        progress = await returned("orch_progress")
        merge = await returned("orch_merge_list")
        assert progress > 0
        assert merge > 0
        records = AppRecords(running.db)
        await ProjectRecords(records).save_project(Project(name="other", title="other"))
        await FeatureRecords(records).save_feature(
            Feature(project="other", key="1", title="Other work", order=1)
        )
        other_tasks = TaskRecords(records)
        for i in range(30):
            other = await other_tasks.save_task(
                Task(project="other", feature="1", key=f"1.{i + 1}", title=f"other {i}", size="M")
            )
            other = await other_tasks.import_task(other.model_copy(update={"state": MERGED}))
            await records.save_all(
                [
                    StateChange(
                        task=other.id,
                        from_state=IN_PROGRESS,
                        to_state=MERGED,
                        at=NOW - timedelta(days=1, minutes=i),
                        by="doer",
                    ),
                    Wait(
                        task=other.id,
                        wait_kind="ci",
                        start=NOW - timedelta(days=1, minutes=i + 1),
                        end=NOW - timedelta(days=1, minutes=i),
                    ),
                    Note(
                        owner_kind=OwnerKind.TASK,
                        owner=other.id,
                        note_kind=NoteKind.SYSTEM,
                        text="Merged by other.",
                        author="udl",
                        at=NOW - timedelta(days=1, minutes=i),
                    ),
                ]
            )
        assert await returned("orch_progress") == progress
        assert await returned("orch_merge_list") == merge
    finally:
        await running.__aexit__(None, None, None)


async def test_an_estimate_reads_only_its_task_and_the_merged_samples(tmp_path: Path) -> None:
    """45.15 review: an open task's history says nothing about the rate, so estimate does not
    read other open tasks' moves and waits."""
    running = await _seeded(tmp_path, 2)
    try:
        records = AppRecords(running.db)
        await TaskRecords(records).save_task(
            Task(
                project="udl",
                feature="63",
                key="63.99",
                title="Queued",
                size="M",
                assignee="doer",
            )
        )

        async def returned() -> int:
            seen = {"n": 0}
            original = running.db.list_records
            name = "list_records"

            async def counting(kind: type[Record], query: RecordQuery) -> list[Record]:
                found = await original(kind, query)
                if kind in (StateChange, Wait):
                    seen["n"] += len(found)
                return list(found)

            setattr(running.db, name, counting)
            try:
                await running.call("orch_estimate", {"project": "udl", "task": "63.99"})
            finally:
                setattr(running.db, name, original)
            return seen["n"]

        before = await returned()
        for i in range(20):
            other = await TaskRecords(records).save_task(
                Task(
                    project="udl",
                    feature="63",
                    key=f"63.{100 + i}",
                    title=f"open {i}",
                    size="S",
                    assignee="doer",
                )
            )
            await records.save_all(
                [
                    StateChange(
                        task=other.id,
                        from_state="open",
                        to_state="in_progress",
                        at=NOW - timedelta(hours=1, minutes=i),
                        by="doer",
                    ),
                    Wait(
                        task=other.id,
                        wait_kind="ci",
                        start=NOW - timedelta(hours=1, minutes=i + 1),
                        end=NOW - timedelta(hours=1, minutes=i),
                    ),
                ]
            )
        assert await returned() == before
    finally:
        await running.__aexit__(None, None, None)


async def test_brief_lists_leave_specs_out_and_still_filter_by_text(tmp_path: Path) -> None:
    """45.15 step 3: `brief` empties specs, says so, and text search still reads them."""
    running = await _seeded(tmp_path, 2)
    try:
        tasks = await running.call("orch_list_tasks", {"project": "udl", "brief": True})
        assert isinstance(tasks, Tasks)
        assert tasks.brief is True
        assert tasks.tasks
        assert all(task.spec == "" for task in tasks.tasks)
        full = await running.call("orch_list_tasks", {"project": "udl"})
        assert isinstance(full, Tasks)
        assert full.brief is False
        assert any(task.spec == "the spec" for task in full.tasks)
        found = await running.call(
            "orch_list_tasks", {"project": "udl", "text": "the spec", "brief": True}
        )
        assert isinstance(found, Tasks)
        assert len(found.tasks) == 2
        features = await running.call("orch_list_features", {"project": "udl", "brief": True})
        assert isinstance(features, Features)
        assert features.brief is True
        assert all(feature.spec == "" for feature in features.features)
        full_features = await running.call("orch_list_features", {"project": "udl"})
        assert isinstance(full_features, Features)
        assert full_features.brief is False
        assert all(feature.spec != "" for feature in full_features.features)
    finally:
        await running.__aexit__(None, None, None)
