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
