"""46.1: the rules of bugs and their reports, pure: how many reports in the project's window
make a bug high or urgent, and how a report raises a bug's priority without lowering it or
overriding a person's choice.

The caller reads the reports and the project's rules, and applies `priority_after_report` to
the bug's task after each report; nothing here touches a database, a clock or a log.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Final

from udl.plugins.apps.orch.models import BugRules, Priority, PriorityBy
from udl.plugins.apps.orch.records import BugReport

__all__ = [
    "TRIAGE_HOLD",
    "effective_priority",
    "higher",
    "priority_after_report",
    "priority_for",
    "rank",
    "reports_in_window",
]

TRIAGE_HOLD: Final = "waiting for triage"
"""The `hold` a bug starts with when an intake holds its bugs for a person to triage (46.1)."""

_PRIORITY_RANK: Final[dict[Priority, int]] = {
    Priority.LOW: 0,
    Priority.NORMAL: 1,
    Priority.HIGH: 2,
    Priority.URGENT: 3,
}


def effective_priority(priority: Priority | None) -> Priority:
    """`priority`, with None read as normal (a task nobody prioritized)."""
    return Priority.NORMAL if priority is None else priority


def rank(priority: Priority | None) -> int:
    """How high a priority is: low 0, normal 1, high 2, urgent 3 (None reads as normal)."""
    return _PRIORITY_RANK[effective_priority(priority)]


def higher(left: Priority | None, right: Priority | None) -> Priority:
    """The higher of two priorities, with None read as normal."""
    one, two = effective_priority(left), effective_priority(right)
    return one if rank(one) >= rank(two) else two


def priority_for(count_in_window: int, rules: BugRules) -> Priority:
    """What `count_in_window` reports in the window make a bug: urgent at `urgent_at`, high at
    `high_at`, and normal below that."""
    if count_in_window >= rules.urgent_at:
        return Priority.URGENT
    if count_in_window >= rules.high_at:
        return Priority.HIGH
    return Priority.NORMAL


def reports_in_window(reports: Iterable[BugReport], *, now: datetime, rules: BugRules) -> int:
    """How many of `reports` were received in the `window_days` up to `now` (its start and
    `now` included; reports dated after `now` are not counted)."""
    start = now - timedelta(days=rules.window_days)
    return sum(1 for report in reports if start <= report.received_at <= now)


def priority_after_report(
    priority: Priority | None,
    *,
    priority_by: PriorityBy,
    reports_in_window: int,
    rules: BugRules,
) -> Priority | None:
    """The bug's priority after a report: a person's choice stays as it is; otherwise what the
    reports in the window make it when that is strictly higher, else what it already has (None
    stays None when one report only reads as normal)."""
    if priority_by == "person":
        return priority
    raised = priority_for(reports_in_window, rules)
    return raised if rank(raised) > rank(priority) else priority
