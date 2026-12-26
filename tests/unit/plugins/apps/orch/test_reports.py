"""
---------------------------
- test_reports.py -
---------------------------

Agent reports (45.33): the supervisor's summary of what is going on, kept as an immutable
record: bounds, ordering, paging, projects and deletion.
"""

# System Imports
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final
from uuid import UUID

# Package Imports
import pytest
from pydantic import ValidationError

# Local Imports
from udl.db.records import RecordQuery
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.records import (
    AgentReport,
    Project,
    ProjectRecords,
    ReportRecords,
)


@pytest.fixture
async def records(tmp_path: Path) -> AppRecords:
    """Orch's records over a fresh in-memory database."""
    from support.engine import databases, registry, settings
    from udl.config import Settings

    plugins = registry()
    config: Settings = settings(tmp_path)
    db = databases(config, plugins)
    await db.connect()
    return AppRecords(db)


@pytest.fixture
async def reports(records: AppRecords) -> ReportRecords:
    """Orch's reports, over the same records."""
    return ReportRecords(records)


@pytest.fixture
async def projects(records: AppRecords) -> ProjectRecords:
    """Two projects for the reports to belong to."""
    saved = ProjectRecords(records)
    await saved.save_project(Project(name="udl", title="udl"))
    await saved.save_project(Project(name="other", title="Other"))
    return saved


def report(
    text: str = "All quiet.",
    *,
    project: str = "udl",
    author: str = "user:claude",
    at: datetime | None = None,
    period_from: datetime | None = None,
    period_to: datetime | None = None,
) -> AgentReport:
    """A report with sensible defaults."""
    when = at or datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    return AgentReport(
        project=project,
        author=author,
        text=text,
        at=when,
        period_from=period_from,
        period_to=period_to,
    )


REPORT_MAX: Final = 16 * 1024


def test_a_report_needs_some_text() -> None:
    with pytest.raises(ValidationError, match="text"):
        report("")


def test_a_report_may_be_sixteen_kib_and_no_more() -> None:
    assert len(report("x" * REPORT_MAX).text.encode()) == REPORT_MAX
    with pytest.raises(ValidationError, match="text"):
        report("x" * (REPORT_MAX + 1))


def test_a_report_period_must_not_run_backwards() -> None:
    start = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    end = start + timedelta(minutes=30)
    assert report(period_from=start, period_to=end).period_to == end
    with pytest.raises(ValidationError, match="period"):
        report(period_from=end, period_to=start)


async def test_a_report_is_read_back(reports: ReportRecords, projects: ProjectRecords) -> None:
    written = await reports.add(report("## What is going on\n\nAll quiet."))

    found = await reports.get(written.id)
    assert found is not None
    assert (found.project, found.author, found.text) == (
        "udl",
        "user:claude",
        "## What is going on\n\nAll quiet.",
    )
    assert found.at is not None


async def test_reports_are_newest_first_and_keep_order_in_one_second(
    reports: ReportRecords, projects: ProjectRecords
) -> None:
    when = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    first = await reports.add(report("First.", at=when - timedelta(minutes=1)))
    second = await reports.add(report("Second.", at=when))
    third = await reports.add(report("Third.", at=when))

    found = await reports.reports()

    assert [one.text for one in found] == ["Third.", "Second.", "First."]
    assert [one.id for one in found] == [third.id, second.id, first.id]


async def test_reports_can_be_paged(reports: ReportRecords, projects: ProjectRecords) -> None:
    when = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    for number in range(5):
        await reports.add(report(f"Report {number}.", at=when + timedelta(minutes=number)))

    first_page = await reports.reports(limit=2)
    second_page = await reports.reports(limit=2, offset=2)
    last_page = await reports.reports(limit=2, offset=4)

    assert [one.text for one in first_page] == ["Report 4.", "Report 3."]
    assert [one.text for one in second_page] == ["Report 2.", "Report 1."]
    assert [one.text for one in last_page] == ["Report 0."]


async def test_reports_can_be_kept_to_one_project(
    reports: ReportRecords, projects: ProjectRecords
) -> None:
    await reports.add(report("udl's.", project="udl"))
    await reports.add(report("other's.", project="other"))

    assert [one.text for one in await reports.reports(project="udl")] == ["udl's."]
    assert [one.text for one in await reports.reports(project="other")] == ["other's."]
    assert len(await reports.reports()) == 2


async def test_a_report_can_be_deleted(reports: ReportRecords, projects: ProjectRecords) -> None:
    written = await reports.add(report())

    assert await reports.delete(written.id) is True
    assert await reports.get(written.id) is None
    assert await reports.delete(UUID(int=0)) is False


async def test_a_page_asks_the_database_for_only_its_page_and_a_count_without_text(
    reports: ReportRecords,
    projects: ProjectRecords,
    records: AppRecords,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    when = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    await reports.records.save_all(
        [report(f"Report {number}.", at=when + timedelta(seconds=number)) for number in range(25)]
    )
    queries: list[RecordQuery] = []
    counted: list[RecordQuery] = []
    real_list = records.db.list_records
    real_count = records.db.count_records

    async def capture_list(kind: type[AgentReport], query: RecordQuery) -> list[AgentReport]:
        queries.append(query)
        return await real_list(kind, query)

    async def capture_count(kind: type[AgentReport], query: RecordQuery) -> int:
        counted.append(query)
        return await real_count(kind, query)

    monkeypatch.setattr(records.db, "list_records", capture_list)
    monkeypatch.setattr(records.db, "count_records", capture_count)
    page = await reports.reports(projects=frozenset({"udl"}), limit=10, offset=0)
    total = await reports.count(projects=frozenset({"udl"}))

    assert len(page) == 10
    assert total == 25
    assert len(queries) == 1
    assert queries[0].limit == 10
    assert queries[0].offset == 0
    assert queries[0].order_by == "at"
    assert queries[0].among == {"project": frozenset({"udl"})}
    assert len(counted) == 1
    assert counted[0].among == {"project": frozenset({"udl"})}


async def test_a_page_of_two_thousand_reports_reads_ten(
    reports: ReportRecords, projects: ProjectRecords
) -> None:
    when = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    await reports.records.save_all(
        [report(f"Report {number}.", at=when + timedelta(seconds=number)) for number in range(2000)]
    )

    page = await reports.reports(projects=frozenset({"udl"}), limit=10, offset=0)

    assert len(page) == 10
    assert await reports.count(projects=frozenset({"udl"})) == 2000
    oldest = await reports.oldest_at(projects=frozenset({"udl"}))
    assert oldest == when


async def test_reports_can_be_before_a_time_and_count_what_is_newer(
    reports: ReportRecords, projects: ProjectRecords
) -> None:
    when = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    for number in range(3):
        await reports.add(report(f"Report {number}.", at=when + timedelta(hours=number)))

    until = when + timedelta(hours=2)
    older = await reports.reports(projects=frozenset({"udl"}), until=until)
    assert {one.text for one in older} == {"Report 0.", "Report 1."}
    assert await reports.count(projects=frozenset({"udl"}), until=until) == 2
    assert await reports.count(projects=frozenset({"udl"})) == 3
    assert await reports.oldest_at(projects=frozenset({"udl"})) == when
