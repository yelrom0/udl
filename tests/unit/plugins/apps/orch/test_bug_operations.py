"""46.1: the bugs' operations over a service: reporting, listing, reports, merging and moving."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from support.databases import CONNECTIONS, PLUGINS, connection_for
from support.engine import registry, settings
from udl.automations.models import EventList
from udl.core.service import UDLService
from udl.db.records import Record
from udl.errors import NotAllowed, UDLError
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import (
    Bug,
    BugReports,
    Bugs,
    BugSource,
    MergedBugs,
    Principal,
    Project,
    ProjectInfo,
    ReportedBug,
    Suggestions,
    Task,
    TaskInfo,
)
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import TaskRecords


async def _answer[ModelT: BaseModel](
    service: UDLService,
    name: str,
    model: type[ModelT],
    request: Mapping[str, object],
) -> ModelT:
    found = await service.call(name, request)
    assert isinstance(found, model)
    return found


async def report(service: UDLService, request: Mapping[str, object]) -> ReportedBug:
    return await _answer(service, "orch_report_bug", ReportedBug, request)


async def bugs_of(service: UDLService, request: Mapping[str, object]) -> Bugs:
    return await _answer(service, "orch_bugs", Bugs, request)


async def bug_reports(service: UDLService, request: Mapping[str, object]) -> BugReports:
    return await _answer(service, "orch_bug_reports", BugReports, request)


async def merge(service: UDLService, request: Mapping[str, object]) -> MergedBugs:
    return await _answer(service, "orch_merge_bugs", MergedBugs, request)


async def move(service: UDLService, request: Mapping[str, object]) -> ReportedBug:
    return await _answer(service, "orch_move_report", ReportedBug, request)


async def events_of(service: UDLService, request: Mapping[str, object]) -> EventList:
    return await _answer(service, "list_events", EventList, request)


async def task_of(service: UDLService, request: Mapping[str, object]) -> TaskInfo:
    return await _answer(service, "orch_get_task", TaskInfo, request)


async def project_info(service: UDLService, request: Mapping[str, object]) -> ProjectInfo:
    return await _answer(service, "orch_get_project", ProjectInfo, request)


async def set_project(service: UDLService, request: Mapping[str, object]) -> Project:
    return await _answer(service, "orch_set_project", Project, request)


async def set_task(service: UDLService, request: Mapping[str, object]) -> Task:
    return await _answer(service, "orch_set_task", Task, request)


async def suggest(service: UDLService, request: Mapping[str, object]) -> Suggestions:
    return await _answer(service, "orch_suggest", Suggestions, request)


def test_orch_offers_the_bugs_operations() -> None:
    offered = {op.name: op for op in Orch.operations()}
    assert [
        name
        for name in offered
        if name in ("report_bug", "bugs", "bug_reports", "merge_bugs", "move_report")
    ] == [
        "report_bug",
        "bugs",
        "bug_reports",
        "merge_bugs",
        "move_report",
    ]


async def test_a_new_bug_and_its_reports(service: UDLService) -> None:
    found = await report(
        service,
        {
            "title": "Saving a note fails",
            "summary": "it times out",
            "reporter": "secret-marker",
            "source": "email",
            "external_id": "mail-1",
            "fingerprint": "fp-1",
        },
    )
    assert isinstance(found, ReportedBug)
    assert found.new is True
    assert found.reports == 1
    task = await TaskRecords(AppRecords(service.db)).task("udl", found.task)
    assert task is not None
    assert "bug" in task.tags
    assert await report(
        service,
        {"title": "other", "fingerprint": "fp-1", "source": "email", "external_id": "mail-2"},
    ) == ReportedBug(task=found.task, new=False, reports=2)
    # Same external id is counted once.
    again = await report(
        service,
        {"title": "other", "source": "email", "external_id": "mail-1"},
    )
    assert again.reports == 2
    listed = await bugs_of(service, {})
    assert isinstance(listed, Bugs)
    assert len(listed.bugs) == 1
    bug = listed.bugs[0]
    assert isinstance(bug, Bug)
    assert bug.reports == 2
    assert bug.first_seen is not None
    reports = await bug_reports(service, {"task": found.task})
    assert isinstance(reports, BugReports)
    assert len(reports.reports) == 2


async def test_reports_raise_priority_until_high_and_urgent(service: UDLService) -> None:
    first = await report(service, {"title": "b", "fingerprint": "f"})
    for _ in range(2):
        await report(service, {"title": "b", "fingerprint": "f"})
    task = await TaskRecords(AppRecords(service.db)).task("udl", first.task)
    assert task is not None
    assert task.priority == "high"
    for _ in range(7):
        await report(service, {"title": "b", "fingerprint": "f"})
    task = await TaskRecords(AppRecords(service.db)).task("udl", first.task)
    assert task is not None
    assert task.priority == "urgent"


async def test_a_finished_bug_reported_again_makes_a_new_one_linked(service: UDLService) -> None:
    first = await report(service, {"title": "Old fault", "fingerprint": "f"})
    tasks = TaskRecords(AppRecords(service.db))
    task = await tasks.task("udl", first.task)
    assert task is not None
    await tasks.move(task, "done", by=Principal(kind="human", name="user:owner"))
    again = await report(service, {"title": "Different title", "fingerprint": "f"})
    assert again.new is True
    assert again.task != first.task
    new_task = await tasks.task("udl", again.task)
    assert new_task is not None
    assert new_task.title == "Old fault"


async def test_held_bug_is_not_assigned(service: UDLService) -> None:
    found = await report(service, {"title": "held", "start": "held"})
    with pytest.raises(NotAllowed, match="triage"):
        await service.call("orch_assign", {"key": found.task, "agent": "deepseek-a"})


async def test_merge_and_move_report(service: UDLService) -> None:
    one = await report(service, {"title": "one", "fingerprint": "a"})
    two = await report(service, {"title": "two", "fingerprint": "b"})
    reports = await bug_reports(service, {"task": one.task})
    report_id = str(reports.reports[0].id)
    moved = await move(service, {"report": report_id, "into": two.task})
    assert moved.task == two.task
    moved_new = await move(service, {"report": report_id})
    assert moved_new.new is True
    # merge the remaining report's bug into another
    await merge(service, {"source": two.task, "into": moved_new.task})
    assert (await bug_reports(service, {"task": two.task})).reports == []
    assert len((await bug_reports(service, {"task": moved_new.task})).reports) >= 1


# ---------------------------------------------------------------------------------------------
# 46.1 review: the faults the first version had, pinned across the databases
# ---------------------------------------------------------------------------------------------


async def _seed_bug_project(service: UDLService) -> None:
    from udl.plugins.apps.orch.records import Project, ProjectRecords

    await ProjectRecords(AppRecords(service.db)).save_project(Project(name="udl", title="udl"))


@pytest.fixture(params=sorted(CONNECTIONS))
async def database_service(
    request: pytest.FixtureRequest, tmp_path: Path
) -> AsyncIterator[UDLService]:
    from udl.plugins.registry import APPS

    connection = connection_for(request, request.param)
    plugins = registry(databases=[PLUGINS[connection.plugin]])
    plugins.register(APPS, Orch)
    async with UDLService(
        settings(tmp_path, connections=[connection]), registry=plugins
    ) as running:
        await _seed_bug_project(running)
        yield running


async def _finish(service: UDLService, key: str) -> None:
    tasks = TaskRecords(AppRecords(service.db))
    task = await tasks.task("udl", key)
    assert task is not None
    await tasks.move(task, "done", by=Principal(kind="human", name="user:owner"))


async def test_same_external_id_twice_on_every_database(database_service: UDLService) -> None:
    first = await report(
        database_service,
        {"title": "one", "source": "email", "external_id": "mail-1", "fingerprint": "fp-x"},
    )
    again = await report(
        database_service,
        {"title": "two", "source": "email", "external_id": "mail-1", "fingerprint": "fp-y"},
    )
    assert again.task == first.task
    assert again.new is False
    assert again.reports == 1
    reports = await bug_reports(database_service, {"task": first.task})
    assert len(reports.reports) == 1


async def test_two_reports_at_once_with_one_fingerprint_make_one_bug(
    database_service: UDLService,
) -> None:
    import asyncio

    for number in range(20):
        fingerprint = f"race-new-{number}"
        one, two = await asyncio.gather(
            report(
                database_service,
                {"title": "race", "fingerprint": fingerprint, "external_id": f"a-{number}"},
            ),
            report(
                database_service,
                {"title": "race", "fingerprint": fingerprint, "external_id": f"b-{number}"},
            ),
        )
        assert one.task == two.task
        assert one.new != two.new
        reports = await bug_reports(database_service, {"task": one.task})
        assert len(reports.reports) == 2
        await _finish(database_service, one.task)
        three, four = await asyncio.gather(
            report(
                database_service,
                {"title": "race", "fingerprint": fingerprint, "external_id": f"c-{number}"},
            ),
            report(
                database_service,
                {"title": "race", "fingerprint": fingerprint, "external_id": f"d-{number}"},
            ),
        )
        assert three.task == four.task
        assert three.task != one.task
        assert three.new != four.new
        reports = await bug_reports(database_service, {"task": three.task})
        assert len(reports.reports) == 2


async def test_a_lost_race_leaves_one_bug_and_the_feature_status_right_without_transactions(
    tmp_path: Path,
) -> None:
    import asyncio

    from udl.config import DBConnectionConfig
    from udl.plugins.apps.orch.records import BugFingerprint, FeatureRecords
    from udl.plugins.databases.memory import MemoryDatabase
    from udl.plugins.registry import APPS

    class Gate:
        on: bool = False
        waiting: int = 0
        both: asyncio.Event

    gate = Gate()
    gate.both = asyncio.Event()

    class NoTransactions(MemoryDatabase):
        name = "no-transactions"

        @property
        def transactions(self) -> bool:
            return False

        async def upsert_record[R: Record](self, record: R) -> R:
            if gate.on and isinstance(record, BugFingerprint):
                gate.waiting += 1
                if gate.waiting == 2:
                    gate.both.set()
                await asyncio.wait_for(gate.both.wait(), 2)
            return await super().upsert_record(record)

        async def upsert_records[R: Record](self, records: Sequence[R]) -> list[R]:
            kept: list[R] = []
            for record in records:
                kept.append(await self.upsert_record(record))
            return kept

    connection = DBConnectionConfig(
        name="local", plugin=NoTransactions.name, url="memory://", primary=True
    )
    plugins = registry(databases=[NoTransactions])
    plugins.register(APPS, Orch)
    async with UDLService(
        settings(tmp_path, connections=[connection]), registry=plugins
    ) as service:
        await _seed_bug_project(service)
        first = await report(service, {"title": "old", "fingerprint": "old-fp"})
        await _finish(service, first.task)
        features = FeatureRecords(AppRecords(service.db))
        done = await features.feature("udl", "bugs")
        assert done is not None
        assert done.status == "done"
        gate.on = True
        one, two = await asyncio.gather(
            report(service, {"title": "race", "fingerprint": "race-fp", "external_id": "r-1"}),
            report(service, {"title": "race", "fingerprint": "race-fp", "external_id": "r-2"}),
        )
        assert one.task == two.task
        assert one.new != two.new
        bug_tasks = [
            task
            for task in await TaskRecords(AppRecords(service.db)).tasks("udl")
            if "bug" in task.tags
        ]
        assert len(bug_tasks) == 2
        assert len([task for task in bug_tasks if task.state != "done"]) == 1
        feature = await features.feature("udl", "bugs")
        assert feature is not None
        assert feature.status == "active"
        assert len((await bug_reports(service, {"task": one.task})).reports) == 2


@pytest.mark.parametrize("transactions", [True, False])
async def test_two_reports_at_once_with_one_external_id_make_one_report(
    tmp_path: Path, transactions: bool
) -> None:
    import asyncio

    from udl.config import DBConnectionConfig
    from udl.plugins.apps.orch.records import BugReport
    from udl.plugins.databases.memory import MemoryDatabase
    from udl.plugins.registry import APPS

    class Gate:
        on: bool = False
        waiting: int = 0
        both: asyncio.Event

    gate = Gate()
    gate.both = asyncio.Event()
    flag = transactions

    class RaceDatabase(MemoryDatabase):
        name = f"race-external-{flag}"

        @property
        def transactions(self) -> bool:
            return flag

        async def _wait(self, has_report: bool) -> None:
            if gate.on and has_report:
                gate.waiting += 1
                if gate.waiting == 2:
                    gate.both.set()
                await asyncio.wait_for(gate.both.wait(), 2)

        async def upsert_record[R: Record](self, record: R) -> R:
            await self._wait(isinstance(record, BugReport))
            return await super().upsert_record(record)

        async def upsert_records[R: Record](self, records: Sequence[R]) -> list[R]:
            await self._wait(any(isinstance(record, BugReport) for record in records))
            return await super().upsert_records(records)

    connection = DBConnectionConfig(
        name="local", plugin=RaceDatabase.name, url="memory://", primary=True
    )
    plugins = registry(databases=[RaceDatabase])
    plugins.register(APPS, Orch)
    async with UDLService(
        settings(tmp_path, connections=[connection]), registry=plugins
    ) as service:
        await _seed_bug_project(service)
        gate.on = True
        one, two = await asyncio.gather(
            report(service, {"title": "race", "source": "email", "external_id": "same-mail"}),
            report(service, {"title": "race", "source": "email", "external_id": "same-mail"}),
        )
        assert one.task == two.task
        assert one.new != two.new
        reports = await bug_reports(service, {"task": one.task})
        assert len(reports.reports) == 1


@pytest.mark.parametrize("transactions", [True, False])
async def test_a_planted_report_without_a_task_makes_a_new_bug(
    tmp_path: Path, transactions: bool, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    from udl.config import DBConnectionConfig
    from udl.plugins.apps.orch.records import BugRecords, BugReport
    from udl.plugins.databases.memory import MemoryDatabase
    from udl.plugins.registry import APPS

    flag = transactions

    class Database(MemoryDatabase):
        name = f"orphan-report-{flag}"

        @property
        def transactions(self) -> bool:
            return flag

    connection = DBConnectionConfig(
        name="local", plugin=Database.name, url="memory://", primary=True
    )
    plugins = registry(databases=[Database])
    plugins.register(APPS, Orch)
    async with UDLService(
        settings(tmp_path, connections=[connection]), registry=plugins
    ) as service:
        await _seed_bug_project(service)
        records = AppRecords(service.db)
        orphan = BugReport(
            project="udl",
            task="bugs.999",
            source=BugSource.EMAIL,
            external_id="orphan-mail",
            summary="left by a writer that died",
        )
        await records.save(orphan)
        caplog.set_level(logging.WARNING)
        found = await report(
            service, {"title": "after orphan", "source": "email", "external_id": "orphan-mail"}
        )
        assert found.new is True
        assert found.task != "bugs.999"
        assert found.reports == 1
        assert await records.get(BugReport, orphan.id) is None
        assert "deleting report" in caplog.text
        assert len((await bug_reports(service, {"task": found.task})).reports) == 1
        again = await report(
            service, {"title": "after orphan", "source": "email", "external_id": "orphan-mail"}
        )
        assert again.task == found.task
        assert again.new is False
        assert again.reports == 1
        assert len(await BugRecords(records).all("udl")) == 1


@pytest.mark.parametrize("transactions", [True, False])
async def test_a_report_whose_task_appears_after_100_ms_answers_that_task(
    tmp_path: Path, transactions: bool
) -> None:
    import asyncio

    from udl.config import DBConnectionConfig
    from udl.plugins.apps.orch.records import BugReport, Feature, FeatureRecords
    from udl.plugins.apps.orch.records import Task as TaskRecord
    from udl.plugins.databases.memory import MemoryDatabase
    from udl.plugins.registry import APPS

    flag = transactions

    class Database(MemoryDatabase):
        name = f"appearing-report-{flag}"

        @property
        def transactions(self) -> bool:
            return flag

    connection = DBConnectionConfig(
        name="local", plugin=Database.name, url="memory://", primary=True
    )
    plugins = registry(databases=[Database])
    plugins.register(APPS, Orch)
    async with UDLService(
        settings(tmp_path, connections=[connection]), registry=plugins
    ) as service:
        await _seed_bug_project(service)
        records = AppRecords(service.db)
        await FeatureRecords(records).save_feature(Feature(project="udl", key="bugs", title="Bugs"))
        await records.save(
            BugReport(
                project="udl",
                task="bugs.7",
                source=BugSource.EMAIL,
                external_id="appears-mail",
                summary="waiting for its task",
            )
        )

        async def create_task_later() -> None:
            await asyncio.sleep(0.1)
            await TaskRecords(records).save_task(
                TaskRecord(
                    project="udl",
                    feature="bugs",
                    key="bugs.7",
                    title="appears",
                    tags=["bug"],
                )
            )

        creator = asyncio.create_task(create_task_later())
        found = await report(
            service, {"title": "appears", "source": "email", "external_id": "appears-mail"}
        )
        assert await TaskRecords(records).task("udl", "bugs.7") is not None
        await creator
        assert found.task == "bugs.7"
        assert found.new is False
        assert found.reports == 1
        bug_tasks = [task for task in await TaskRecords(records).tasks("udl") if "bug" in task.tags]
        assert [task.key for task in bug_tasks] == ["bugs.7"]


async def test_a_failed_new_bug_write_takes_the_claim_back(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from udl.plugins.apps.orch.records import BugRecords

    original = TaskRecords.save_all

    async def fail(
        self: TaskRecords, tasks: Sequence[Task], *, also: Sequence[Record] = ()
    ) -> list[Task]:
        raise RuntimeError("disk said no")

    monkeypatch.setattr(TaskRecords, "save_all", fail)
    with pytest.raises(RuntimeError, match="disk said no"):
        await report(service, {"title": "boom", "fingerprint": "cleanup-fp"})
    assert await BugRecords(AppRecords(service.db)).fingerprint("udl", "cleanup-fp") is None
    assert "could not write the new bug" in caplog.text
    monkeypatch.setattr(TaskRecords, "save_all", original)
    again = await report(service, {"title": "boom", "fingerprint": "cleanup-fp"})
    assert again.new is True


async def test_deleted_bug_can_be_reported_again(service: UDLService) -> None:
    from udl.plugins.apps.orch.records import BugFingerprint, BugRecords, BugReport

    first = await report(service, {"title": "gone", "fingerprint": "gone-fp"})
    tasks = TaskRecords(AppRecords(service.db))
    bug_records = BugRecords(AppRecords(service.db))
    assert await bug_records.reports("udl", first.task)
    assert await bug_records.fingerprint("udl", "gone-fp") is not None
    assert await tasks.delete_task("udl", first.task)
    records = AppRecords(service.db)
    assert await records.list(BugReport, None) == []
    assert await records.list(BugFingerprint, None) == []
    again = await report(service, {"title": "gone", "fingerprint": "gone-fp"})
    assert again.new is True
    assert again.task != first.task
    assert len((await bug_reports(service, {"task": again.task})).reports) == 1


async def test_deleting_a_feature_deletes_its_bugs_reports_and_fingerprints(
    service: UDLService,
) -> None:
    from udl.plugins.apps.orch.records import BugFingerprint, BugReport, FeatureRecords

    first = await report(service, {"title": "gone", "fingerprint": "gone-fp"})
    tasks = TaskRecords(AppRecords(service.db))
    task = await tasks.task("udl", first.task)
    assert task is not None
    assert await FeatureRecords(AppRecords(service.db)).delete_feature("udl", task.feature)
    records = AppRecords(service.db)
    assert await records.list(BugReport, None) == []
    assert await records.list(BugFingerprint, None) == []


async def test_marker_never_appears_in_events_logs_notes_or_errors(
    service: UDLService, caplog: pytest.LogCaptureFixture
) -> None:
    import json
    import logging

    caplog.set_level(logging.DEBUG)
    marker = "MARKER-bug-7f3a9c"
    found = await report(
        service,
        {
            "title": "bug with private text",
            "summary": "it failed",
            "reporter": marker,
            "excerpt": f"excerpt {marker}",
            "fields": {"note": marker},
            "fingerprint": "marker-fp",
        },
    )
    assert marker not in caplog.text
    events = await events_of(service, {"type": "orch.bug.*", "limit": 50})
    assert marker not in json.dumps(events.model_dump(mode="json"), default=str)
    task_info = await task_of(service, {"key": found.task})
    for note in task_info.notes:
        assert marker not in note.text
    with pytest.raises((ValidationError, UDLError)) as invalid:
        await report(
            service,
            {"title": "bad", "summary": marker + "x" * 201},
        )
    assert marker not in str(invalid.value)
    assert marker not in repr(invalid.value)
    with pytest.raises((ValidationError, UDLError)) as too_big:
        await report(
            service,
            {"title": "bad", "fields": {"note": marker + "x" * (16 * 1024)}},
        )
    assert marker not in str(too_big.value)
    assert marker not in repr(too_big.value)


async def test_a_person_s_priority_stays_after_many_reports(service: UDLService) -> None:
    first = await report(service, {"title": "b", "fingerprint": "f"})
    await set_task(service, {"key": first.task, "priority": "low"})
    for number in range(12):
        await report(
            service,
            {"title": "b", "fingerprint": "f", "external_id": f"m-{number}"},
        )
    task = await TaskRecords(AppRecords(service.db)).task("udl", first.task)
    assert task is not None
    assert task.priority == "low"
    assert task.priority_by == "person"


async def test_raising_priority_keeps_an_intermediate_edit(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.apps.orch.records import Task

    first = await report(service, {"title": "b", "fingerprint": "f"})
    await report(service, {"title": "b", "fingerprint": "f"})
    original_swap = AppRecords.swap
    edits = 0

    async def swap(self: AppRecords, old: Record, new: Record) -> bool:
        nonlocal edits
        if edits == 0 and isinstance(old, Task):
            edits += 1
            current = await self.get(Task, old.id)
            assert current is not None
            await self.save(
                current.model_copy(update={"state": "in_progress", "title": "edited meanwhile"})
            )
        return await original_swap(self, old, new)

    monkeypatch.setattr(AppRecords, "swap", swap)
    await report(service, {"title": "b", "fingerprint": "f"})
    task = await TaskRecords(AppRecords(service.db)).task("udl", first.task)
    assert task is not None
    assert task.priority == "high"
    assert task.state == "in_progress"
    assert task.title == "edited meanwhile"


async def test_a_held_bug_is_not_suggested_and_a_person_clears_its_hold(
    service: UDLService,
) -> None:
    from udl.clock import SystemClock
    from udl.people.principals import Principal as PeoplePrincipal
    from udl.people.principals import PrincipalKind, current_principal
    from udl.plugins.apps.orch.models import SetTaskRequest, Suggestions
    from udl.plugins.apps.orch.settings import OrchSettings

    found = await report(service, {"title": "held", "start": "held", "fingerprint": "held-fp"})
    tasks = TaskRecords(AppRecords(service.db))
    task = await tasks.task("udl", found.task)
    assert task is not None
    await tasks.save_task(task.model_copy(update={"assignee": "deepseek-a"}))
    suggestions = await suggest(service, {"agent": "deepseek-a"})
    assert isinstance(suggestions, Suggestions)
    assert found.task not in [one.task for one in suggestions.suggestions]
    caller = current_principal.set(
        PeoplePrincipal(kind=PrincipalKind.AGENT, name="deepseek-a", role="start")
    )
    app = Orch(OrchSettings(), clock=SystemClock(), records=AppRecords(service.db))
    try:
        with pytest.raises(NotAllowed, match="only a person"):
            await app.set_task(SetTaskRequest(key=found.task, hold=None))
    finally:
        current_principal.reset(caller)
    cleared = await set_task(service, {"key": found.task, "hold": None})
    assert cleared.hold is None


async def test_a_fingerprint_of_a_cancelled_bug_takes_the_report_quietly(
    service: UDLService,
) -> None:
    first = await report(service, {"title": "c", "fingerprint": "c-fp"})
    tasks = TaskRecords(AppRecords(service.db))
    task = await tasks.task("udl", first.task)
    assert task is not None
    await tasks.move(task, "cancelled", by=Principal(kind="human", name="user:owner"))
    before = len((await events_of(service, {"type": "orch.bug.reported", "limit": 50})).events)
    quiet = await report(service, {"title": "c", "fingerprint": "c-fp", "external_id": "new"})
    assert quiet.task == first.task
    assert quiet.new is False
    assert quiet.reports == 2
    after = await bug_reports(service, {"task": first.task})
    assert len(after.reports) == 2
    unchanged = await tasks.task("udl", first.task)
    assert unchanged is not None
    assert unchanged.priority is None
    events_after = len(
        (await events_of(service, {"type": "orch.bug.reported", "limit": 50})).events
    )
    assert events_after == before
    with pytest.raises(NotAllowed, match="cancelled"):
        await report(service, {"title": "c", "task": first.task, "external_id": "new-2"})


async def test_a_fingerprint_of_a_merged_bug_goes_to_the_bug_it_was_merged_into(
    service: UDLService,
) -> None:
    one = await report(service, {"title": "one", "fingerprint": "merged-fp"})
    two = await report(service, {"title": "two", "fingerprint": "other-fp"})
    await merge(service, {"source": one.task, "into": two.task})
    again = await report(
        service, {"title": "again", "fingerprint": "merged-fp", "external_id": "new"}
    )
    assert again.task == two.task
    assert again.new is False
    assert again.reports == 3


async def test_merge_raises_priority_by_swapping_the_bug_as_it_is_now(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.apps.orch.records import Task

    one = await report(service, {"title": "one", "fingerprint": "one"})
    await report(service, {"title": "one", "fingerprint": "one", "external_id": "one-2"})
    two = await report(service, {"title": "two", "fingerprint": "two"})
    tasks = TaskRecords(AppRecords(service.db))
    into = await tasks.task("udl", two.task)
    assert into is not None
    original_swap = AppRecords.swap
    edits = 0

    async def swap(self: AppRecords, old: Record, new: Record) -> bool:
        nonlocal edits
        if edits == 0 and isinstance(old, Task) and old.id == into.id:
            edits += 1
            current = await self.get(Task, old.id)
            assert current is not None
            await self.save(
                current.model_copy(update={"state": "in_progress", "title": "edited meanwhile"})
            )
        return await original_swap(self, old, new)

    monkeypatch.setattr(AppRecords, "swap", swap)
    merged = await merge(service, {"source": one.task, "into": two.task})
    assert merged.reports == 3
    assert edits == 1
    result = await tasks.task("udl", two.task)
    assert result is not None
    assert result.priority == "high"
    assert result.state == "in_progress"
    assert result.title == "edited meanwhile"


async def test_an_explicit_task_and_a_stale_fingerprint_write_the_next_round(
    service: UDLService,
) -> None:
    one = await report(service, {"title": "one", "fingerprint": "stale-fp"})
    two = await report(service, {"title": "two", "fingerprint": "two-fp"})
    await _finish(service, one.task)
    added = await report(service, {"title": "two", "fingerprint": "stale-fp", "task": two.task})
    assert added.task == two.task
    assert added.reports == 2
    again = await report(service, {"title": "two", "fingerprint": "stale-fp"})
    assert again.task == two.task
    assert again.new is False
    assert again.reports == 3
    from udl.plugins.apps.orch.records import BugRecords

    newest = await BugRecords(AppRecords(service.db)).fingerprint("udl", "stale-fp")
    assert newest is not None
    assert newest.task == two.task
    assert newest.round == 2


async def test_a_missing_fingerprint_target_also_writes_the_next_round(
    service: UDLService,
) -> None:
    from udl.plugins.apps.orch.records import BugFingerprint

    two = await report(service, {"title": "two", "fingerprint": "two-fp"})
    records = AppRecords(service.db)
    await records.save(
        BugFingerprint(project="udl", fingerprint="gone-fp", task="bugs.999", round=1)
    )
    added = await report(service, {"title": "two", "fingerprint": "gone-fp", "task": two.task})
    assert added.task == two.task
    assert added.reports == 2
    again = await report(service, {"title": "two", "fingerprint": "gone-fp"})
    assert again.task == two.task
    assert again.reports == 3


async def test_a_claim_left_by_a_crash_makes_a_new_bug(service: UDLService) -> None:
    from udl.plugins.apps.orch.records import BugFingerprint, BugRecords

    records = AppRecords(service.db)
    await records.save(
        BugFingerprint(project="udl", fingerprint="crash-fp", task="bugs.999", round=1)
    )
    found = await report(service, {"title": "after crash", "fingerprint": "crash-fp"})
    assert found.new is True
    assert found.task != "bugs.999"
    assert found.reports == 1
    newest = await BugRecords(records).fingerprint("udl", "crash-fp")
    assert newest is not None
    assert newest.task == found.task
    assert newest.round == 2


async def test_set_project_keeps_high_at_at_or_below_urgent(service: UDLService) -> None:
    with pytest.raises((ValidationError, UDLError)):
        await set_project(
            service,
            {
                "name": "udl",
                "title": "udl",
                "bugs": {"high_at": 5, "urgent_at": 4},
            },
        )
    set_up = await set_project(
        service,
        {
            "name": "udl",
            "title": "udl",
            "bugs": {"high_at": 2, "urgent_at": 4, "window_days": 7},
        },
    )
    assert set_up.bugs.high_at == 2
    assert set_up.bugs.urgent_at == 4
    assert set_up.bugs.window_days == 7
    shown = await project_info(service, {"name": "udl"})
    assert shown.project.bugs.high_at == 2
    assert shown.project.bugs.urgent_at == 4


def test_bug_reports_need_write_but_the_bug_list_stays_readable() -> None:
    offered = {op.name: op for op in Orch.operations()}
    assert offered["bugs"].hints.read_only is True
    assert offered["bugs"].hints.permission is None
    assert offered["bug_reports"].hints.read_only is True
    assert offered["bug_reports"].hints.permission == "orch.write"
    assert offered["report_bug"].hints.read_only is False
    assert offered["report_bug"].hints.idempotent is False
    assert offered["merge_bugs"].hints.read_only is False
    assert offered["move_report"].hints.read_only is False
    assert offered["move_report"].hints.idempotent is False


async def test_report_and_move_report_keep_the_feature_s_status_in_step(
    service: UDLService,
) -> None:
    from udl.plugins.apps.orch.records import FeatureRecords

    features = FeatureRecords(AppRecords(service.db))
    first = await report(service, {"title": "one", "fingerprint": "f"})
    await _finish(service, first.task)
    done = await features.feature("udl", "bugs")
    assert done is not None
    assert done.status == "done"
    second = await report(service, {"title": "two", "fingerprint": "f"})
    assert second.new is True
    active = await features.feature("udl", "bugs")
    assert active is not None
    assert active.status == "active"
    await _finish(service, second.task)
    assert (await features.feature("udl", "bugs")) is not None
    finished = await features.feature("udl", "bugs")
    assert finished is not None
    assert finished.status == "done"
    report_id = str((await bug_reports(service, {"task": second.task})).reports[0].id)
    moved_new = await move(service, {"report": report_id})
    assert moved_new.new is True
    reopened = await features.feature("udl", "bugs")
    assert reopened is not None
    assert reopened.status == "active"


async def test_report_summary_stays_only_in_the_report(service: UDLService) -> None:
    marker = "MARKER-summary-8c2d1f"
    found = await report(
        service,
        {
            "title": "saving fails",
            "summary": f"it broke with {marker}",
            "fingerprint": "private-summary",
        },
    )
    task = await TaskRecords(AppRecords(service.db)).task("udl", found.task)
    assert task is not None
    assert task.spec == ""
    assert marker not in task.model_dump_json()
    listed = await bugs_of(service, {})
    assert marker not in listed.model_dump_json()
    tasks = await service.call("orch_list_tasks", {})
    assert marker not in tasks.model_dump_json()
    info = await task_of(service, {"key": found.task})
    assert marker not in info.model_dump_json()


async def test_fingerprint_on_a_task_that_lost_the_bug_tag_makes_a_new_bug(
    service: UDLService,
) -> None:
    first = await report(service, {"title": "one", "fingerprint": "lost-tag"})
    await set_task(service, {"key": first.task, "tags": []})
    again = await report(
        service,
        {"title": "again", "fingerprint": "lost-tag", "external_id": "lost-tag-2"},
    )
    assert again.new is True
    assert again.task != first.task
    assert again.reports == 1


async def test_fingerprint_merged_into_a_task_without_the_bug_tag_makes_a_new_bug(
    service: UDLService,
) -> None:
    from udl.plugins.apps.orch.records import BugFingerprint

    one = await report(service, {"title": "one", "fingerprint": "merged-lost"})
    two = await report(service, {"title": "two", "fingerprint": "other-lost"})
    await merge(service, {"source": one.task, "into": two.task})
    records = AppRecords(service.db)
    await records.save(
        BugFingerprint(project="udl", fingerprint="merged-lost", task=one.task, round=2)
    )
    await set_task(service, {"key": two.task, "tags": []})
    again = await report(
        service,
        {"title": "again", "fingerprint": "merged-lost", "external_id": "merged-lost-2"},
    )
    assert again.new is True
    assert again.task not in (one.task, two.task)


async def test_priority_null_hands_it_back_to_the_reports(service: UDLService) -> None:
    first = await report(service, {"title": "b", "fingerprint": "back"})
    await set_task(service, {"key": first.task, "priority": "low"})
    task = await TaskRecords(AppRecords(service.db)).task("udl", first.task)
    assert task is not None
    assert task.priority == "low"
    assert task.priority_by == "person"
    cleared = await set_task(service, {"key": first.task, "priority": None})
    assert cleared.priority is None
    assert cleared.priority_by == "reports"
    for _ in range(2):
        await report(service, {"title": "b", "fingerprint": "back"})
    task = await TaskRecords(AppRecords(service.db)).task("udl", first.task)
    assert task is not None
    assert task.priority == "high"


async def test_merge_cancels_source_by_swapping_the_bug_as_it_is_now(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.apps.orch.records import Task

    one = await report(service, {"title": "one", "fingerprint": "one"})
    two = await report(service, {"title": "two", "fingerprint": "two"})
    tasks = TaskRecords(AppRecords(service.db))
    source = await tasks.task("udl", one.task)
    assert source is not None
    original_swap = AppRecords.swap
    edits = 0

    async def swap(self: AppRecords, old: Record, new: Record) -> bool:
        nonlocal edits
        if edits == 0 and isinstance(old, Task) and old.id == source.id:
            edits += 1
            current = await self.get(Task, old.id)
            assert current is not None
            await self.save(
                current.model_copy(update={"title": "edited meanwhile", "assignee": "deepseek-a"})
            )
        return await original_swap(self, old, new)

    monkeypatch.setattr(AppRecords, "swap", swap)
    merged = await merge(service, {"source": one.task, "into": two.task})
    assert merged.reports == 2
    assert edits == 1
    after = await tasks.task("udl", one.task)
    assert after is not None
    assert after.state == "cancelled"
    assert after.title == "edited meanwhile"
    assert after.assignee == "deepseek-a"


async def test_merge_finishes_on_a_second_try_after_the_move_batch_fails(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.errors import DatabaseError
    from udl.plugins.apps.orch.records import BugRecords, BugReport, LinkRecords

    one = await report(service, {"title": "one", "fingerprint": "one"})
    two = await report(service, {"title": "two", "fingerprint": "two"})
    original_save_all = AppRecords.save_all
    failed = False

    async def save_all(self: AppRecords, records: list[Record]) -> list[Record]:
        nonlocal failed
        if not failed and any(
            isinstance(one, BugReport) and one.task == two.task for one in records
        ):
            failed = True
            raise DatabaseError("the move batch failed")
        return await original_save_all(self, records)

    monkeypatch.setattr(AppRecords, "save_all", save_all)
    with pytest.raises(DatabaseError, match="the move batch failed"):
        await merge(service, {"source": one.task, "into": two.task})
    tasks = TaskRecords(AppRecords(service.db))
    source = await tasks.task("udl", one.task)
    assert source is not None
    assert source.state == "cancelled"
    bug_records = BugRecords(AppRecords(service.db))
    assert len(await bug_records.reports("udl", one.task)) == 1
    merged = await merge(service, {"source": one.task, "into": two.task})
    assert merged.reports == 2
    assert await bug_records.reports("udl", one.task) == []
    assert len(await bug_records.reports("udl", two.task)) == 2
    from udl.plugins.apps.orch.models import OwnerKind

    links = await LinkRecords(AppRecords(service.db)).for_owner("udl", OwnerKind.TASK, one.task)
    assert len([one for one in links if one.url.endswith(two.task)]) == 1


async def test_merge_publishes_the_source_cancellation_once(service: UDLService) -> None:
    one = await report(service, {"title": "one", "fingerprint": "one"})
    two = await report(service, {"title": "two", "fingerprint": "two"})
    before = len((await events_of(service, {"type": "orch.task.changed", "limit": 100})).events)
    await merge(service, {"source": one.task, "into": two.task})
    after = len((await events_of(service, {"type": "orch.task.changed", "limit": 100})).events)
    assert after - before == 1


async def test_merge_of_an_already_cancelled_source_publishes_no_move(
    service: UDLService,
) -> None:
    one = await report(service, {"title": "one", "fingerprint": "one"})
    two = await report(service, {"title": "two", "fingerprint": "two"})
    tasks = TaskRecords(AppRecords(service.db))
    source = await tasks.task("udl", one.task)
    assert source is not None
    await tasks.move(source, "cancelled", by=Principal(kind="human", name="user:owner"))
    before = len((await events_of(service, {"type": "orch.task.changed", "limit": 100})).events)
    await merge(service, {"source": one.task, "into": two.task})
    after = len((await events_of(service, {"type": "orch.task.changed", "limit": 100})).events)
    assert after == before


async def test_merge_moves_a_report_saved_during_the_cancel_swap(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.apps.orch.models import BugSource
    from udl.plugins.apps.orch.records import BugReport, Task

    one = await report(service, {"title": "one", "fingerprint": "one"})
    two = await report(service, {"title": "two", "fingerprint": "two"})
    original_swap = AppRecords.swap
    saved = False

    async def swap(self: AppRecords, old: Record, new: Record) -> bool:
        nonlocal saved
        result = await original_swap(self, old, new)
        if (
            result
            and not saved
            and isinstance(new, Task)
            and new.key == one.task
            and new.state == "cancelled"
        ):
            saved = True
            await self.save(
                BugReport(
                    project="udl",
                    task=one.task,
                    source=BugSource.EMAIL,
                    external_id="late",
                    fingerprint="late",
                    summary="arrived during the swap",
                )
            )
        return result

    monkeypatch.setattr(AppRecords, "swap", swap)
    merged = await merge(service, {"source": one.task, "into": two.task})
    assert saved
    assert merged.reports == 3
    assert (await bug_reports(service, {"task": one.task})).reports == []
    assert len((await bug_reports(service, {"task": two.task})).reports) == 3


async def test_merge_checks_both_bugs_before_moving_anything(service: UDLService) -> None:
    from udl.plugins.apps.orch.records import BugRecords

    one = await report(service, {"title": "one", "fingerprint": "one"})
    two = await report(service, {"title": "two", "fingerprint": "two"})
    bug_records = BugRecords(AppRecords(service.db))
    tasks = TaskRecords(AppRecords(service.db))
    with pytest.raises(NotAllowed):
        await merge(service, {"source": one.task, "into": one.task})
    assert len(await bug_records.reports("udl", one.task)) == 1
    assert len(await bug_records.reports("udl", two.task)) == 1
    target = await tasks.task("udl", two.task)
    assert target is not None
    await tasks.move(target, "cancelled", by=Principal(kind="human", name="user:owner"))
    with pytest.raises(NotAllowed, match="cancelled"):
        await merge(service, {"source": one.task, "into": two.task})
    assert len(await bug_records.reports("udl", one.task)) == 1
    assert len(await bug_records.reports("udl", two.task)) == 1
    still_one = await tasks.task("udl", one.task)
    assert still_one is not None
    assert still_one.state == "open"


async def test_a_cancelled_source_bug_can_be_merged_into_an_open_one(service: UDLService) -> None:
    from udl.plugins.apps.orch.records import BugRecords

    one = await report(service, {"title": "one", "fingerprint": "one"})
    two = await report(service, {"title": "two", "fingerprint": "two"})
    tasks = TaskRecords(AppRecords(service.db))
    source = await tasks.task("udl", one.task)
    assert source is not None
    await tasks.move(source, "cancelled", by=Principal(kind="human", name="user:owner"))
    merged = await merge(service, {"source": one.task, "into": two.task})
    assert merged.reports == 2
    bug_records = BugRecords(AppRecords(service.db))
    assert await bug_records.reports("udl", one.task) == []
    assert len(await bug_records.reports("udl", two.task)) == 2


async def test_an_agent_cannot_merge_bugs_or_move_a_report(service: UDLService) -> None:
    from udl.clock import SystemClock
    from udl.people.principals import Principal as PeoplePrincipal
    from udl.people.principals import PrincipalKind, current_principal
    from udl.plugins.apps.orch.models import MergeBugsRequest, MoveReportRequest
    from udl.plugins.apps.orch.settings import OrchSettings

    one = await report(service, {"title": "one", "fingerprint": "one"})
    two = await report(service, {"title": "two", "fingerprint": "two"})
    report_id = (await bug_reports(service, {"task": one.task})).reports[0].id
    app = Orch(OrchSettings(), clock=SystemClock(), records=AppRecords(service.db))
    caller = current_principal.set(
        PeoplePrincipal(kind=PrincipalKind.AGENT, name="deepseek-a", role="start")
    )
    try:
        with pytest.raises(NotAllowed, match="only a person"):
            await app.merge_bugs(MergeBugsRequest(source=one.task, into=two.task))
        with pytest.raises(NotAllowed, match="only a person"):
            await app.move_report(MoveReportRequest(report=report_id, into=two.task))
    finally:
        current_principal.reset(caller)
