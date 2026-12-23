"""46.1: the bugs' operations over a service: reporting, listing, reports, merging and moving."""

from __future__ import annotations

import pytest

from udl.core.service import UDLService
from udl.errors import NotAllowed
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
    moved = await service.call("orch_move_report", {"report": report_id, "to": two.task})
    assert moved.task == two.task
    moved_new = await service.call("orch_move_report", {"report": report_id})
    assert moved_new.new is True
    # merge the remaining report's bug into another
    await service.call("orch_merge_bugs", {"source": two.task, "into": moved_new.task})
    assert (await service.call("orch_bug_reports", {"task": two.task})).reports == []
    assert len((await service.call("orch_bug_reports", {"task": moved_new.task})).reports) >= 1
