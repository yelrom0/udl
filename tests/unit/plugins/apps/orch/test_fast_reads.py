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
from support.engine import settings
from support.orch import orch_registry
from udl.core.service import UDLService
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


async def _seeded(tmp_path: Path, count: int) -> UDLService:
    """A service with `count` merged tasks, each with a history, a wait, a pull, a review and a
    note, so every per-task read these calls make has something to read."""
    running = UDLService(settings(tmp_path), registry=orch_registry())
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
    """45.15: reads do not grow with the number of tasks (at most 15 reads)."""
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
    assert counts[200] <= 15, (operation, counts)


async def test_old_notes_are_not_read_by_the_merge_list(tmp_path: Path) -> None:
    """45.15: the merge list reads only the 14 days' notes, and a recent merged-by still counts."""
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
        since = NOW - timedelta(days=14)
        grouped = await NoteRecords(records).for_owners(
            OwnerKind.TASK, [old_task.id, recent_task.id], since=since
        )
        assert grouped[old_task.id] == []
        assert grouped[recent_task.id]
        rows = await running.call("orch_merge_list", {"project": "udl"})
        assert isinstance(rows, MergeList)
        done = {row.task: row for row in rows.done}
        assert done[old_task.key].merged_by == ""
        assert done[recent_task.key].merged_by == "doer"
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
