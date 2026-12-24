"""46.1: the pure rules of bugs: how many recent reports make a bug high or urgent, how a
report raises a bug's priority without lowering it or overriding a person's choice, and what a
bug report keeps (and never shows in its repr)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from udl.plugins.apps.orch import bugs
from udl.plugins.apps.orch.models import BugRules, Priority
from udl.plugins.apps.orch.records import BugReport, Project, Task

NOW = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)


def report(received_at: datetime = NOW, **fields: object) -> BugReport:
    return BugReport.model_validate(
        {
            "project": "udl",
            "task": "46.1",
            "source": "email",
            "external_id": "mail-1",
            "fingerprint": "same-fault",
            "received_at": received_at,
            **fields,
        }
    )


# ---------------------------------------------------------------------------------------------
# priority_for
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (0, "normal"),
        (1, "normal"),
        (2, "normal"),
        (3, "high"),
        (4, "high"),
        (9, "high"),
        (10, "urgent"),
        (11, "urgent"),
        (100, "urgent"),
    ],
)
def test_priority_for_at_each_edge(count: int, expected: Priority) -> None:
    assert bugs.priority_for(count, BugRules()) == expected


def test_priority_for_uses_the_project_s_own_thresholds() -> None:
    rules = BugRules(high_at=2, urgent_at=4)

    assert [bugs.priority_for(count, rules) for count in range(5)] == [
        "normal",
        "normal",
        "high",
        "high",
        "urgent",
    ]


def test_none_reads_as_normal() -> None:
    assert bugs.effective_priority(None) == "normal"
    assert bugs.effective_priority(Priority.LOW) == "low"
    assert bugs.higher(None, Priority.LOW) == "normal"
    assert bugs.higher(Priority.URGENT, Priority.NORMAL) == "urgent"
    assert bugs.higher(Priority.LOW, Priority.HIGH) == "high"
    assert [
        bugs.rank(one)
        for one in (
            None,
            Priority.LOW,
            Priority.NORMAL,
            Priority.HIGH,
            Priority.URGENT,
        )
    ] == [1, 0, 1, 2, 3]


# ---------------------------------------------------------------------------------------------
# After a report: a person's priority stays; reports only raise
# ---------------------------------------------------------------------------------------------


def test_a_person_s_priority_stays() -> None:
    rules = BugRules()

    assert (
        bugs.priority_after_report(
            Priority.LOW, priority_by="person", reports_in_window=100, rules=rules
        )
        == "low"
    )
    assert (
        bugs.priority_after_report(
            Priority.URGENT, priority_by="person", reports_in_window=0, rules=rules
        )
        == "urgent"
    )


def test_reports_raise_priority_and_never_lower_it() -> None:
    rules = BugRules()

    assert (
        bugs.priority_after_report(None, priority_by="reports", reports_in_window=1, rules=rules)
        is None
    )
    assert (
        bugs.priority_after_report(None, priority_by="reports", reports_in_window=3, rules=rules)
        == "high"
    )
    assert (
        bugs.priority_after_report(
            Priority.LOW, priority_by="reports", reports_in_window=1, rules=rules
        )
        == "normal"
    )
    assert (
        bugs.priority_after_report(
            Priority.NORMAL, priority_by="reports", reports_in_window=3, rules=rules
        )
        == "high"
    )
    assert (
        bugs.priority_after_report(
            Priority.HIGH, priority_by="reports", reports_in_window=10, rules=rules
        )
        == "urgent"
    )
    assert (
        bugs.priority_after_report(
            Priority.URGENT, priority_by="reports", reports_in_window=1, rules=rules
        )
        == "urgent"
    )
    assert (
        bugs.priority_after_report(
            Priority.HIGH, priority_by="reports", reports_in_window=1, rules=rules
        )
        == "high"
    )


# ---------------------------------------------------------------------------------------------
# The window
# ---------------------------------------------------------------------------------------------


def test_reports_in_window_counts_the_last_window_days_including_its_start() -> None:
    rules = BugRules(window_days=30)
    reports = [
        report(NOW),
        report(NOW - timedelta(days=30)),
        report(NOW - timedelta(days=30, seconds=1)),
        report(NOW + timedelta(seconds=1)),
    ]

    assert bugs.reports_in_window(reports, now=NOW, rules=rules) == 2


def test_reports_in_window_uses_the_project_s_window_days() -> None:
    rules = BugRules(window_days=7)
    reports = [
        report(NOW - timedelta(days=7)),
        report(NOW - timedelta(days=7, seconds=1)),
        report(NOW - timedelta(days=1)),
    ]

    assert bugs.reports_in_window(reports, now=NOW, rules=rules) == 2


# ---------------------------------------------------------------------------------------------
# The records and their defaults
# ---------------------------------------------------------------------------------------------


def test_project_bugs_defaults() -> None:
    rules = BugRules()

    assert (rules.feature, rules.high_at, rules.urgent_at, rules.window_days) == (
        "bugs",
        3,
        10,
        30,
    )
    assert Project.example().bugs == rules
    assert Task.example().priority is None
    assert Task.example().priority_by == "reports"


def test_a_bug_report_s_personal_fields_are_hidden_from_repr() -> None:
    marker = "MARKER-7f3a9c"
    found = report(
        reporter=marker,
        summary=marker,
        excerpt=marker,
        fields={"note": marker},
    )

    shown = repr(found)

    assert marker not in shown
    assert "orch_bug_report" in shown or "BugReport" in shown


def test_a_bug_report_s_summary_is_at_most_200_characters() -> None:
    assert len(report(summary="x" * 200).summary) == 200
    with pytest.raises(ValueError, match="200"):
        report(summary="x" * 201)


def test_a_bug_report_s_excerpt_is_at_most_4_kib() -> None:
    assert len(report(excerpt="x" * 4096).excerpt) == 4096
    with pytest.raises(ValueError, match="4 KiB"):
        report(excerpt="x" * 4097)
    with pytest.raises(ValueError, match="4 KiB"):
        report(excerpt="é" * 2049)  # 4098 bytes


def test_a_bug_report_s_fields_are_at_most_16_kib() -> None:
    assert report(fields={"x": "a" * 100}).fields == {"x": "a" * 100}
    with pytest.raises(ValueError, match="16 KiB"):
        report(fields={"x": "a" * (16 * 1024)})


def test_reports_in_window_counts_the_start_and_now_and_nothing_outside() -> None:
    rules = BugRules(window_days=7)
    start = NOW - timedelta(days=7)
    reports = [
        report(start - timedelta(microseconds=1)),
        report(start),
        report(NOW),
        report(NOW + timedelta(microseconds=1)),
    ]
    assert bugs.reports_in_window(reports, now=NOW, rules=rules) == 2
