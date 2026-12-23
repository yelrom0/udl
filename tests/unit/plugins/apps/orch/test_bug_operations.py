"""46.1: the bugs' operations over a service: reporting, listing, reports, merging and moving."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from support.databases import CONNECTIONS, PLUGINS, connection_for
from support.engine import registry, settings
from udl.core.service import UDLService
from udl.errors import NotAllowed, UDLError
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import Bug, BugReports, Bugs, Principal, ReportedBug
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import TaskRecords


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
    found = await service.call(
        "orch_report_bug",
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
    assert await service.call(
        "orch_report_bug",
        {"title": "other", "fingerprint": "fp-1", "source": "email", "external_id": "mail-2"},
    ) == ReportedBug(task=found.task, new=False, reports=2)
    # Same external id is counted once.
    again = await service.call(
        "orch_report_bug",
        {"title": "other", "source": "email", "external_id": "mail-1"},
    )
    assert again.reports == 2
    listed = await service.call("orch_bugs", {})
    assert isinstance(listed, Bugs)
    assert len(listed.bugs) == 1
    bug = listed.bugs[0]
    assert isinstance(bug, Bug)
    assert bug.reports == 2
    assert bug.first_seen is not None
    reports = await service.call("orch_bug_reports", {"task": found.task})
    assert isinstance(reports, BugReports)
    assert len(reports.reports) == 2


async def test_reports_raise_priority_until_high_and_urgent(service: UDLService) -> None:
    first = await service.call("orch_report_bug", {"title": "b", "fingerprint": "f"})
    for _ in range(2):
        await service.call("orch_report_bug", {"title": "b", "fingerprint": "f"})
    task = await TaskRecords(AppRecords(service.db)).task("udl", first.task)
    assert task is not None
    assert task.priority == "high"
    for _ in range(7):
        await service.call("orch_report_bug", {"title": "b", "fingerprint": "f"})
    task = await TaskRecords(AppRecords(service.db)).task("udl", first.task)
    assert task is not None
    assert task.priority == "urgent"


async def test_a_finished_bug_reported_again_makes_a_new_one_linked(service: UDLService) -> None:
    first = await service.call("orch_report_bug", {"title": "Old fault", "fingerprint": "f"})
    tasks = TaskRecords(AppRecords(service.db))
    task = await tasks.task("udl", first.task)
    assert task is not None
    await tasks.move(task, "done", by=Principal(kind="human", name="user:owner"))
    again = await service.call("orch_report_bug", {"title": "Different title", "fingerprint": "f"})
    assert again.new is True
    assert again.task != first.task
    new_task = await tasks.task("udl", again.task)
    assert new_task is not None
    assert new_task.title == "Old fault"


async def test_held_bug_is_not_assigned(service: UDLService) -> None:
    found = await service.call("orch_report_bug", {"title": "held", "start": "held"})
    with pytest.raises(NotAllowed, match="triage"):
        await service.call("orch_assign", {"key": found.task, "agent": "deepseek-a"})


async def test_merge_and_move_report(service: UDLService) -> None:
    one = await service.call("orch_report_bug", {"title": "one", "fingerprint": "a"})
    two = await service.call("orch_report_bug", {"title": "two", "fingerprint": "b"})
    reports = await service.call("orch_bug_reports", {"task": one.task})
    report_id = str(reports.reports[0].id)
    moved = await service.call("orch_move_report", {"report": report_id, "into": two.task})
    assert moved.task == two.task
    moved_new = await service.call("orch_move_report", {"report": report_id})
    assert moved_new.new is True
    # merge the remaining report's bug into another
    await service.call("orch_merge_bugs", {"source": two.task, "into": moved_new.task})
    assert (await service.call("orch_bug_reports", {"task": two.task})).reports == []
    assert len((await service.call("orch_bug_reports", {"task": moved_new.task})).reports) >= 1


# ---------------------------------------------------------------------------------------------
# 46.1 review: the faults the first version had, pinned across the databases
# ---------------------------------------------------------------------------------------------


async def _seed_bug_project(service: UDLService) -> None:
    from udl.plugins.apps.orch.records import Project, ProjectRecords

    await ProjectRecords(AppRecords(service.db)).save_project(Project(name="udl", title="udl"))


@pytest.fixture(params=sorted(CONNECTIONS))
async def database_service(request: pytest.FixtureRequest, tmp_path):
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
    first = await database_service.call(
        "orch_report_bug",
        {"title": "one", "source": "email", "external_id": "mail-1", "fingerprint": "fp-x"},
    )
    again = await database_service.call(
        "orch_report_bug",
        {"title": "two", "source": "email", "external_id": "mail-1", "fingerprint": "fp-y"},
    )
    assert again.task == first.task
    assert again.new is False
    assert again.reports == 1
    reports = await database_service.call("orch_bug_reports", {"task": first.task})
    assert len(reports.reports) == 1


async def test_two_reports_at_once_with_one_fingerprint_make_one_bug(
    database_service: UDLService,
) -> None:
    import asyncio

    for number in range(20):
        fingerprint = f"race-new-{number}"
        one, two = await asyncio.gather(
            database_service.call(
                "orch_report_bug",
                {"title": "race", "fingerprint": fingerprint, "external_id": f"a-{number}"},
            ),
            database_service.call(
                "orch_report_bug",
                {"title": "race", "fingerprint": fingerprint, "external_id": f"b-{number}"},
            ),
        )
        assert one.task == two.task
        assert one.new != two.new
        reports = await database_service.call("orch_bug_reports", {"task": one.task})
        assert len(reports.reports) == 2
        await _finish(database_service, one.task)
        three, four = await asyncio.gather(
            database_service.call(
                "orch_report_bug",
                {"title": "race", "fingerprint": fingerprint, "external_id": f"c-{number}"},
            ),
            database_service.call(
                "orch_report_bug",
                {"title": "race", "fingerprint": fingerprint, "external_id": f"d-{number}"},
            ),
        )
        assert three.task == four.task
        assert three.task != one.task
        assert three.new != four.new
        reports = await database_service.call("orch_bug_reports", {"task": three.task})
        assert len(reports.reports) == 2


async def test_deleted_bug_can_be_reported_again(service: UDLService) -> None:
    from udl.plugins.apps.orch.records import BugFingerprint, BugRecords, BugReport

    first = await service.call("orch_report_bug", {"title": "gone", "fingerprint": "gone-fp"})
    tasks = TaskRecords(AppRecords(service.db))
    bug_records = BugRecords(AppRecords(service.db))
    assert await bug_records.reports("udl", first.task)
    assert await bug_records.fingerprint("udl", "gone-fp") is not None
    assert await tasks.delete_task("udl", first.task)
    records = AppRecords(service.db)
    assert await records.list(BugReport, None) == []
    assert await records.list(BugFingerprint, None) == []
    again = await service.call("orch_report_bug", {"title": "gone", "fingerprint": "gone-fp"})
    assert again.new is True
    assert again.task != first.task
    assert len((await service.call("orch_bug_reports", {"task": again.task})).reports) == 1


async def test_deleting_a_feature_deletes_its_bugs_reports_and_fingerprints(
    service: UDLService,
) -> None:
    from udl.plugins.apps.orch.records import BugFingerprint, BugReport, FeatureRecords

    first = await service.call("orch_report_bug", {"title": "gone", "fingerprint": "gone-fp"})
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
    found = await service.call(
        "orch_report_bug",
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
    events = await service.call("list_events", {"type": "orch.bug.*", "limit": 50})
    assert marker not in json.dumps(events.model_dump(mode="json"), default=str)
    task_info = await service.call("orch_get_task", {"key": found.task})
    for note in task_info.notes:
        assert marker not in note.text
    with pytest.raises((ValidationError, UDLError)) as invalid:
        await service.call(
            "orch_report_bug",
            {"title": "bad", "summary": marker + "x" * 201},
        )
    assert marker not in str(invalid.value)
    assert marker not in repr(invalid.value)
    with pytest.raises((ValidationError, UDLError)) as too_big:
        await service.call(
            "orch_report_bug",
            {"title": "bad", "fields": {"note": marker + "x" * (16 * 1024)}},
        )
    assert marker not in str(too_big.value)
    assert marker not in repr(too_big.value)


async def test_a_person_s_priority_stays_after_many_reports(service: UDLService) -> None:
    first = await service.call("orch_report_bug", {"title": "b", "fingerprint": "f"})
    await service.call("orch_set_task", {"key": first.task, "priority": "low"})
    for number in range(12):
        await service.call(
            "orch_report_bug",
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

    first = await service.call("orch_report_bug", {"title": "b", "fingerprint": "f"})
    await service.call("orch_report_bug", {"title": "b", "fingerprint": "f"})
    original_swap = AppRecords.swap
    edits = 0

    async def swap(self, old, new):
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
    await service.call("orch_report_bug", {"title": "b", "fingerprint": "f"})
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

    found = await service.call(
        "orch_report_bug", {"title": "held", "start": "held", "fingerprint": "held-fp"}
    )
    tasks = TaskRecords(AppRecords(service.db))
    task = await tasks.task("udl", found.task)
    assert task is not None
    await tasks.save_task(task.model_copy(update={"assignee": "deepseek-a"}))
    suggestions = await service.call("orch_suggest", {"agent": "deepseek-a"})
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
    cleared = await service.call("orch_set_task", {"key": found.task, "hold": None})
    assert cleared.hold is None


async def test_a_fingerprint_of_a_cancelled_bug_takes_the_report_quietly(
    service: UDLService,
) -> None:
    first = await service.call("orch_report_bug", {"title": "c", "fingerprint": "c-fp"})
    tasks = TaskRecords(AppRecords(service.db))
    task = await tasks.task("udl", first.task)
    assert task is not None
    await tasks.move(task, "cancelled", by=Principal(kind="human", name="user:owner"))
    before = len(
        (await service.call("list_events", {"type": "orch.bug.reported", "limit": 50})).events
    )
    quiet = await service.call(
        "orch_report_bug", {"title": "c", "fingerprint": "c-fp", "external_id": "new"}
    )
    assert quiet.task == first.task
    assert quiet.new is False
    assert quiet.reports == 2
    after = await service.call("orch_bug_reports", {"task": first.task})
    assert len(after.reports) == 2
    unchanged = await tasks.task("udl", first.task)
    assert unchanged is not None
    assert unchanged.priority is None
    events_after = len(
        (await service.call("list_events", {"type": "orch.bug.reported", "limit": 50})).events
    )
    assert events_after == before
    with pytest.raises(NotAllowed, match="cancelled"):
        await service.call(
            "orch_report_bug", {"title": "c", "task": first.task, "external_id": "new-2"}
        )


async def test_a_fingerprint_of_a_merged_bug_goes_to_the_bug_it_was_merged_into(
    service: UDLService,
) -> None:
    one = await service.call("orch_report_bug", {"title": "one", "fingerprint": "merged-fp"})
    two = await service.call("orch_report_bug", {"title": "two", "fingerprint": "other-fp"})
    await service.call("orch_merge_bugs", {"source": one.task, "into": two.task})
    again = await service.call(
        "orch_report_bug", {"title": "again", "fingerprint": "merged-fp", "external_id": "new"}
    )
    assert again.task == two.task
    assert again.new is False
    assert again.reports == 3


async def test_merge_raises_priority_by_swapping_the_bug_as_it_is_now(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.apps.orch.records import Task

    one = await service.call("orch_report_bug", {"title": "one", "fingerprint": "one"})
    await service.call(
        "orch_report_bug", {"title": "one", "fingerprint": "one", "external_id": "one-2"}
    )
    two = await service.call("orch_report_bug", {"title": "two", "fingerprint": "two"})
    tasks = TaskRecords(AppRecords(service.db))
    into = await tasks.task("udl", two.task)
    assert into is not None
    original_swap = AppRecords.swap
    edits = 0

    async def swap(self, old, new):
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
    merged = await service.call("orch_merge_bugs", {"source": one.task, "into": two.task})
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
    one = await service.call("orch_report_bug", {"title": "one", "fingerprint": "stale-fp"})
    two = await service.call("orch_report_bug", {"title": "two", "fingerprint": "two-fp"})
    await _finish(service, one.task)
    added = await service.call(
        "orch_report_bug", {"title": "two", "fingerprint": "stale-fp", "task": two.task}
    )
    assert added.task == two.task
    assert added.reports == 2
    again = await service.call("orch_report_bug", {"title": "two", "fingerprint": "stale-fp"})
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

    two = await service.call("orch_report_bug", {"title": "two", "fingerprint": "two-fp"})
    records = AppRecords(service.db)
    await records.save(
        BugFingerprint(project="udl", fingerprint="gone-fp", task="bugs.999", round=1)
    )
    added = await service.call(
        "orch_report_bug", {"title": "two", "fingerprint": "gone-fp", "task": two.task}
    )
    assert added.task == two.task
    assert added.reports == 2
    again = await service.call("orch_report_bug", {"title": "two", "fingerprint": "gone-fp"})
    assert again.task == two.task
    assert again.reports == 3


async def test_set_project_keeps_high_at_at_or_below_urgent(service: UDLService) -> None:
    with pytest.raises((ValidationError, UDLError)):
        await service.call(
            "orch_set_project",
            {
                "name": "udl",
                "title": "udl",
                "bugs": {"high_at": 5, "urgent_at": 4},
            },
        )
    set_up = await service.call(
        "orch_set_project",
        {
            "name": "udl",
            "title": "udl",
            "bugs": {"high_at": 2, "urgent_at": 4, "window_days": 7},
        },
    )
    assert set_up.bugs.high_at == 2
    assert set_up.bugs.urgent_at == 4
    assert set_up.bugs.window_days == 7
    shown = await service.call("orch_get_project", {"name": "udl"})
    assert shown.project.bugs.high_at == 2
    assert shown.project.bugs.urgent_at == 4


def test_bug_reports_need_write_but_the_bug_list_stays_readable() -> None:
    offered = {op.name: op for op in Orch.operations()}
    assert offered["bugs"].hints.read_only is True
    assert offered["bugs"].hints.permission is None
    assert offered["bug_reports"].hints.read_only is True
    assert offered["bug_reports"].hints.permission == "orch.write"
    assert offered["report_bug"].hints.read_only is False
    assert offered["merge_bugs"].hints.read_only is False
    assert offered["move_report"].hints.read_only is False


async def test_merge_checks_both_bugs_before_moving_anything(service: UDLService) -> None:
    from udl.plugins.apps.orch.records import BugRecords

    one = await service.call("orch_report_bug", {"title": "one", "fingerprint": "one"})
    two = await service.call("orch_report_bug", {"title": "two", "fingerprint": "two"})
    bug_records = BugRecords(AppRecords(service.db))
    tasks = TaskRecords(AppRecords(service.db))
    with pytest.raises(NotAllowed):
        await service.call("orch_merge_bugs", {"source": one.task, "into": one.task})
    assert len(await bug_records.reports("udl", one.task)) == 1
    assert len(await bug_records.reports("udl", two.task)) == 1
    target = await tasks.task("udl", two.task)
    assert target is not None
    await tasks.move(target, "cancelled", by=Principal(kind="human", name="user:owner"))
    with pytest.raises(NotAllowed, match="cancelled"):
        await service.call("orch_merge_bugs", {"source": one.task, "into": two.task})
    assert len(await bug_records.reports("udl", one.task)) == 1
    assert len(await bug_records.reports("udl", two.task)) == 1
    assert (await tasks.task("udl", one.task)).state == "open"


async def test_a_cancelled_source_bug_can_be_merged_into_an_open_one(service: UDLService) -> None:
    from udl.plugins.apps.orch.records import BugRecords

    one = await service.call("orch_report_bug", {"title": "one", "fingerprint": "one"})
    two = await service.call("orch_report_bug", {"title": "two", "fingerprint": "two"})
    tasks = TaskRecords(AppRecords(service.db))
    source = await tasks.task("udl", one.task)
    assert source is not None
    await tasks.move(source, "cancelled", by=Principal(kind="human", name="user:owner"))
    merged = await service.call("orch_merge_bugs", {"source": one.task, "into": two.task})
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

    one = await service.call("orch_report_bug", {"title": "one", "fingerprint": "one"})
    two = await service.call("orch_report_bug", {"title": "two", "fingerprint": "two"})
    report_id = (await service.call("orch_bug_reports", {"task": one.task})).reports[0].id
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
