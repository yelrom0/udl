"""46.1: the operations of bugs and their reports, kept apart from the plugin's surface.

Reporting attaches a report to an open bug or makes a new one; a bug's reports are personal data
and need more than a viewer's permission; merging and moving reports are a person's own. The
rules of priority are pure (`bugs.py`), and the records are `records.py`'s.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from uuid import UUID

from udl.automations.events import EventType
from udl.clock import Clock
from udl.db.records import Record, RecordQuery
from udl.errors import DatabaseError, DoesNotExist, DuplicateKey, NotAllowed
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import bugs as bug_rules
from udl.plugins.apps.orch.bugs import TRIAGE_HOLD
from udl.plugins.apps.orch.events import (
    BUG_PRIORITY_CHANGED,
    BUG_REPORTED,
    BugPriorityChanged,
    BugReported,
)
from udl.plugins.apps.orch.models import (
    Bug,
    BugReportInfo,
    BugReports,
    BugReportsRequest,
    BugRules,
    Bugs,
    ListBugsRequest,
    MergeBugsRequest,
    MergedBugs,
    MoveReportRequest,
    NoteKind,
    OwnerKind,
    Principal,
    ReportBugRequest,
    ReportedBug,
    as_shape,
)
from udl.plugins.apps.orch.models import Task as TaskShape
from udl.plugins.apps.orch.records import (
    BugFingerprint,
    BugRecords,
    BugReport,
    Counters,
    Feature,
    FeatureRecords,
    Link,
    LinkRecords,
    Note,
    Project,
    ProjectRecords,
    Task,
    TaskRecords,
)

_MAX_TRIES = 5
_log = logging.getLogger(__name__)


def _now(clock: Clock | None) -> datetime:
    return clock.now() if clock is not None else datetime.now(UTC)


def _natural(key: str) -> tuple[tuple[int, int | str], ...]:
    """A key as numbers where they are numbers, so `bugs.10` comes after `bugs.9`."""
    parts: list[tuple[int, int | str]] = []
    for piece in key.replace(".", " . ").split():
        parts.append((0, int(piece)) if piece.isdigit() else (1, piece))
    return tuple(parts)


async def _emit(
    records: AppRecords,
    event_type: EventType[BugReported] | EventType[BugPriorityChanged],
    data: BugReported | BugPriorityChanged,
    *,
    key: str,
) -> None:
    events = records.events
    if events is None:
        return
    await events.emit(event_type.name, data, dedupe_key=key)


async def _merged_into(records: AppRecords, project: str, task: Task) -> str | None:
    """The bug `task` was merged into, when its links say so."""
    links = await LinkRecords(records).for_owner(project, OwnerKind.TASK, task.key)
    prefix = f"udl:task/{project}/"
    for link in links:
        if link.link_kind == "task" and link.url.startswith(prefix):
            return link.url[len(prefix) :]
    return None


async def _require_bug(
    records: AppRecords,
    project: str,
    task: Task,
    *,
    allow_cancelled: bool = False,
) -> None:
    if "bug" not in task.tags:
        raise NotAllowed(
            f"{task.key!r} is not a bug",
            hint="Only a task tagged `bug` takes reports.",
        )
    if task.state == "cancelled" and not allow_cancelled:
        into = await _merged_into(records, project, task)
        hint = f"It was merged into {into!r}." if into is not None else "Report a new bug instead."
        raise NotAllowed(f"{task.key!r} is cancelled", hint=hint)


async def _task_appears(tasks: TaskRecords, project: str, key: str) -> bool:
    """Wait up to a second for `key` to be written by the writer that claimed it first."""
    deadline = asyncio.get_running_loop().time() + 1.0
    while True:
        if await tasks.task(project, key) is not None:
            return True
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(0.01)


async def _existing_report(
    records: AppRecords,
    project: str,
    request: ReportBugRequest,
    bug_records: BugRecords,
) -> ReportedBug | None:
    """The answer when this source id is already stored (the one place that answer is written)."""
    if request.external_id is None:
        return None
    existing = await bug_records.report(project, request.source, request.external_id)
    if existing is None:
        return None
    tasks = TaskRecords(records)
    if not await _task_appears(tasks, project, existing.task):
        _log.warning(
            "deleting report %s for %s: its task %s is gone",
            existing.id,
            project,
            existing.task,
        )
        with contextlib.suppress(Exception):
            await records.delete(BugReport, existing.id)
        return None
    return ReportedBug(
        task=existing.task,
        new=False,
        reports=len(await bug_records.reports(project, existing.task)),
    )


async def _bugs_feature(records: AppRecords, project: str, found_project: Project) -> str:
    """The feature a project's bugs are filed under, made the first time."""
    key = found_project.bugs.feature
    features = FeatureRecords(records)
    if await features.feature(project, key) is None:
        with contextlib.suppress(DuplicateKey):
            await features.save_feature(
                Feature(
                    project=project,
                    key=key,
                    title="Bugs",
                    spec="Bugs reported to udl.",
                    order=999,
                )
            )
    return key


async def _next_key(tasks: TaskRecords, project: str, feature: str) -> str:
    counters = Counters(tasks.records)
    for _ in range(100):
        key = f"{feature}.{await counters.claim(project, f'{feature}.')}"
        if await tasks.task(project, key) is None:
            return key
    raise NotAllowed(
        f"No key is free for a task of {feature!r} in {project!r}",
        hint="Its counter has run past a hundred taken keys: give the task its key.",
    )


def _bug_report(
    project: str,
    key: str,
    request: ReportBugRequest,
    *,
    received: datetime,
) -> BugReport:
    return BugReport(
        project=project,
        task=key,
        source=request.source,
        external_id=request.external_id,
        reporter=request.reporter,
        received_at=received,
        summary=request.summary,
        fields=request.fields,
        excerpt=request.excerpt,
        fingerprint=request.fingerprint,
    )


async def _raise_priority(
    records: AppRecords,
    project: str,
    task_id: UUID,
    rules: BugRules,
    *,
    now: datetime,
    emit: bool = True,
) -> Task | None:
    """Raise a bug's priority from its reports, swapping the task in until it sticks.

    Re-reads the task each time and swaps against what it read, so a state change or another
    edit made in between stays; a person's choice is left alone.
    """
    bug_records = BugRecords(records)
    for _ in range(20):
        current = await records.get(Task, task_id)
        if current is None:
            return None
        if current.state == "cancelled":
            return current
        reports = await bug_records.reports(project, current.key)
        raised = bug_rules.priority_after_report(
            current.priority,
            priority_by=current.priority_by,
            reports_in_window=bug_rules.reports_in_window(reports, now=now, rules=rules),
            rules=rules,
        )
        if raised == current.priority:
            return current
        updated = current.model_copy(update={"priority": raised})
        if await records.swap(current, updated):
            saved = await records.get(Task, task_id)
            result = saved if saved is not None else updated
            if emit:
                await _emit(
                    records,
                    BUG_PRIORITY_CHANGED,
                    BugPriorityChanged(
                        project=project,
                        task=result.key,
                        priority=bug_rules.effective_priority(result.priority),
                        previous=bug_rules.effective_priority(current.priority),
                    ),
                    key=f"{project}:{result.key}:{result.priority}:{len(reports)}",
                )
            return result
    raise DatabaseError(f"Could not raise the priority of {project}'s bug: too many edits at once")


async def _add_report(
    records: AppRecords,
    project: str,
    target: Task,
    request: ReportBugRequest,
    rules: BugRules,
    *,
    clock: Clock | None,
) -> ReportedBug:
    bug_records = BugRecords(records)
    now = _now(clock)
    received = request.received_at if request.received_at is not None else now
    report = _bug_report(project, target.key, request, received=received)
    fingerprint = None
    if request.fingerprint:
        current = await bug_records.fingerprint(project, request.fingerprint)
        if current is None:
            fingerprint = BugFingerprint(
                project=project,
                fingerprint=request.fingerprint,
                task=target.key,
                round=1,
            )
        elif current.task != target.key:
            named = await TaskRecords(records).task(project, current.task)
            if named is None or "bug" not in named.tags or named.state in ("done", "merged"):
                fingerprint = BugFingerprint(
                    project=project,
                    fingerprint=request.fingerprint,
                    task=target.key,
                    round=current.round + 1,
                )
    if fingerprint is not None:
        await records.save_all([report, fingerprint])
    else:
        await records.save(report)
    reports = await bug_records.reports(project, target.key)
    if target.state == "cancelled":
        return ReportedBug(task=target.key, new=False, reports=len(reports))
    raised = await _raise_priority(records, project, target.id, rules, now=now, emit=True)
    if raised is not None:
        await _emit(
            records,
            BUG_REPORTED,
            BugReported(
                project=project,
                task=raised.key,
                new=False,
                reports=len(reports),
                priority=bug_rules.effective_priority(raised.priority),
            ),
            key=f"{project}:{target.key}:{report.id}",
        )
    return ReportedBug(task=target.key, new=False, reports=len(reports))


async def report(
    records: AppRecords,
    *,
    project: str,
    request: ReportBugRequest,
    clock: Clock | None = None,
) -> ReportedBug:
    """Report a bug (46.1): attach one report to an open bug, or make one (with a link and a
    note when the bug it was last seen on is finished), raising its priority by the reports in
    the window. An explicit task that is cancelled is refused; a fingerprint of a cancelled bug
    takes the report quietly, or follows the merge when it was merged into another bug."""
    found_project = await ProjectRecords(records).require(project)
    rules = found_project.bugs
    tasks = TaskRecords(records)
    bug_records = BugRecords(records)
    now = _now(clock)
    received = request.received_at if request.received_at is not None else now

    for _ in range(_MAX_TRIES):
        existing = await _existing_report(records, project, request, bug_records)
        if existing is not None:
            return existing
        previous: Task | None = None
        target: Task | None = None
        current_fp = (
            await bug_records.fingerprint(project, request.fingerprint)
            if request.fingerprint
            else None
        )
        if request.task is not None:
            given = await tasks.task(project, request.task)
            if given is None:
                raise DoesNotExist(f"There is no task {request.task!r} in {project!r}")
            await _require_bug(records, project, given)
            if given.state in ("done", "merged"):
                previous = given
            else:
                target = given
        elif request.fingerprint and current_fp is not None:
            pointed = await tasks.task(project, current_fp.task)
            if pointed is not None and "bug" not in pointed.tags:
                pointed = None
            if pointed is not None:
                await _require_bug(records, project, pointed, allow_cancelled=True)
                if pointed.state == "cancelled":
                    merged_into = await _merged_into(records, project, pointed)
                    if merged_into is not None:
                        moved = await tasks.task(project, merged_into)
                        if moved is not None and "bug" in moved.tags:
                            await _require_bug(records, project, moved, allow_cancelled=True)
                            pointed = moved
                        else:
                            pointed = None
                if pointed is not None:
                    if pointed.state in ("done", "merged"):
                        previous = pointed
                    else:
                        target = pointed
        if target is not None:
            try:
                return await _add_report(records, project, target, request, rules, clock=clock)
            except DuplicateKey:
                continue
        feature = await _bugs_feature(records, project, found_project)
        title = previous.title if previous is not None else request.title
        key = await _next_key(tasks, project, feature)
        hold = TRIAGE_HOLD if request.start == "held" else None
        new_task = Task(
            project=project,
            feature=feature,
            key=key,
            title=title,
            priority=None,
            priority_by="reports",
            tags=["bug"],
            hold=hold,
        )
        report = _bug_report(project, key, request, received=received)
        try:
            await records.save(report)
        except DuplicateKey:
            continue
        claim: BugFingerprint | None = None
        if request.fingerprint:
            round_no = (current_fp.round + 1) if current_fp is not None else 1
            claim = BugFingerprint(
                project=project,
                fingerprint=request.fingerprint,
                task=key,
                round=round_no,
            )
            try:
                await records.save(claim)
            except DuplicateKey:
                with contextlib.suppress(Exception):
                    await records.delete(BugReport, report.id)
                # The winner has written its claim and is about to write its task; wait for
                # that task so this retry does not mistake the winner's claim for a crash's.
                winning = await bug_records.fingerprint(project, request.fingerprint)
                if winning is not None:
                    await _task_appears(tasks, project, winning.task)
                continue
            except Exception:
                with contextlib.suppress(Exception):
                    await records.delete(BugReport, report.id)
                raise
        also: list[Record] = []
        if previous is not None:
            url = f"udl:task/{project}/{previous.key}"
            also.append(
                Link(
                    project=project,
                    owner_kind=OwnerKind.TASK,
                    owner=key,
                    link_kind="task",
                    url=url,
                    title=previous.title,
                    added_by="udl",
                )
            )
            also.append(
                Note(
                    owner_kind=OwnerKind.TASK,
                    owner=new_task.id,
                    note_kind=NoteKind.SYSTEM,
                    text=f"Reported again after {previous.key} ({previous.state}).",
                    author="udl",
                )
            )
        try:
            await tasks.save_all([new_task], also=also)
        except Exception:
            with contextlib.suppress(Exception):
                await records.delete(BugReport, report.id)
            if claim is not None:
                try:
                    await records.delete(BugFingerprint, claim.id)
                except Exception:  # noqa: BLE001 - the original write failure is still raised
                    _log.exception(
                        "could not take back fingerprint claim %s for %s:%s",
                        claim.id,
                        project,
                        key,
                    )
            _log.exception("could not write the new bug %s in %r", key, project)
            raise
        await _emit(
            records,
            BUG_REPORTED,
            BugReported(
                project=project,
                task=key,
                new=True,
                reports=1,
                priority=bug_rules.effective_priority(new_task.priority),
            ),
            key=f"{project}:{key}:{report.id}",
        )
        return ReportedBug(task=key, new=True, reports=1)
    raise DatabaseError(
        f"Could not report the bug in {project!r}: five tries lost to reports at once"
    )


async def bugs(
    records: AppRecords, *, project: str, request: ListBugsRequest, clock: Clock | None = None
) -> Bugs:
    found_project = await ProjectRecords(records).require(project)
    rules = found_project.bugs
    all_tasks = await TaskRecords(records).tasks(project)
    now = _now(clock)
    bug_records = BugRecords(records)
    all_reports = await bug_records.all(project)
    by_task: dict[str, list[BugReport]] = {}
    for report in all_reports:
        by_task.setdefault(report.task, []).append(report)
    found: list[Bug] = []
    for task in all_tasks:
        if "bug" not in task.tags:
            continue
        if request.state is not None and task.state != request.state:
            continue
        if (
            request.priority is not None
            and bug_rules.effective_priority(task.priority) != request.priority
        ):
            continue
        if request.text and request.text.lower() not in (task.title + "\n" + task.spec).lower():
            continue
        reports = by_task.get(task.key, [])
        shape = as_shape(TaskShape, task)
        found.append(
            Bug.model_validate(
                {
                    **shape.model_dump(exclude={"points"}),
                    "reports": len(reports),
                    "reports_in_window": bug_rules.reports_in_window(reports, now=now, rules=rules),
                    "first_seen": reports[0].received_at if reports else None,
                    "last_seen": reports[-1].received_at if reports else None,
                }
            )
        )

    if request.order == "last_seen":
        found.sort(
            key=lambda bug: (
                -(bug.last_seen.timestamp() if bug.last_seen else 0),
                _natural(bug.key),
            )
        )
    elif request.order == "priority":
        found.sort(key=lambda bug: (-bug_rules.rank(bug.priority), -bug.reports, _natural(bug.key)))
    else:
        found.sort(key=lambda bug: (-bug.reports, _natural(bug.key)))
    return Bugs(project=project, bugs=found)


async def reports(records: AppRecords, *, project: str, request: BugReportsRequest) -> BugReports:
    tasks = TaskRecords(records)
    task = await tasks.task(project, request.task)
    if task is None:
        raise DoesNotExist(f"There is no task {request.task!r} in {project!r}")
    await _require_bug(records, project, task, allow_cancelled=True)
    found = await BugRecords(records).reports(project, task.key)
    return BugReports(
        project=project,
        task=task.key,
        reports=[
            BugReportInfo(
                id=one.id,
                source=one.source,
                external_id=one.external_id,
                reporter=one.reporter,
                received_at=one.received_at,
                summary=one.summary,
                fields=one.fields,
                excerpt=one.excerpt,
                fingerprint=one.fingerprint,
            )
            for one in found
        ],
    )


async def merge(
    records: AppRecords,
    *,
    project: str,
    request: MergeBugsRequest,
    by: Principal,
    clock: Clock | None = None,
) -> MergedBugs:
    tasks = TaskRecords(records)
    source = await tasks.task(project, request.source)
    if source is None:
        raise DoesNotExist(f"There is no task {request.source!r} in {project!r}")
    into = await tasks.task(project, request.into)
    if into is None:
        raise DoesNotExist(f"There is no task {request.into!r} in {project!r}")
    if source.key == into.key:
        raise NotAllowed(
            f"{source.key!r} is the same bug as {into.key!r}",
            hint="Merge one bug into another.",
        )
    await _require_bug(records, project, source, allow_cancelled=True)
    await _require_bug(records, project, into)
    if into.state in ("done", "merged"):
        raise NotAllowed(
            f"{into.key!r} is finished ({into.state})",
            hint="Merge into a bug that is still open.",
        )
    found_project = await ProjectRecords(records).require(project)
    rules = found_project.bugs
    now = _now(clock)
    bug_records = BugRecords(records)
    into_reports = await bug_records.reports(project, into.key)
    moved_count = 0

    async def also_for(_cancelled: Task) -> list[Record]:
        nonlocal moved_count
        source_reports = await bug_records.reports(project, source.key)
        moved_count = len(source_reports)
        moved_reports = [one.model_copy(update={"task": into.key}) for one in source_reports]
        fingerprints = await records.list(
            BugFingerprint,
            RecordQuery(where={"project": project, "task": source.key}),
        )
        moved_fps = [one.model_copy(update={"task": into.key}) for one in fingerprints]
        also: list[Record] = [*moved_reports, *moved_fps]
        url = f"udl:task/{project}/{into.key}"
        links = await LinkRecords(records).for_owner(project, OwnerKind.TASK, source.key)
        if not any(link.url == url for link in links):
            also.append(
                Link(
                    project=project,
                    owner_kind=OwnerKind.TASK,
                    owner=source.key,
                    link_kind="task",
                    url=url,
                    title=into.title,
                    added_by=by.who,
                )
            )
        return also

    await tasks.cancel(source, by=by, also=also_for)
    await _raise_priority(records, project, into.id, rules, now=now, emit=True)
    return MergedBugs(
        project=project,
        source=source.key,
        into=into.key,
        reports=len(into_reports) + moved_count,
    )


async def move_report(
    records: AppRecords,
    *,
    project: str,
    request: MoveReportRequest,
    by: Principal,
    clock: Clock | None = None,
) -> ReportedBug:
    bug_records = BugRecords(records)
    tasks = TaskRecords(records)
    found: BugReport | None = None
    if request.report is not None:
        found = await bug_records.by_id(project, request.report)
    elif request.external_id is not None:
        if request.source is None:
            raise NotAllowed(
                "Moving a report by its source id needs its source",
                hint="Give `source` with `external_id`.",
            )
        found = await bug_records.report(project, request.source, request.external_id)
    if found is None:
        raise DoesNotExist(f"There is no report with that id in {project!r}")
    old = await tasks.task(project, found.task)
    if old is None:
        raise DoesNotExist(f"There is no task {found.task!r} in {project!r}")
    found_project = await ProjectRecords(records).require(project)
    if request.into is not None:
        target = await tasks.task(project, request.into)
        if target is None:
            raise DoesNotExist(f"There is no task {request.into!r} in {project!r}")
        await _require_bug(records, project, target)
        if target.state in ("done", "merged"):
            raise NotAllowed(
                f"{target.key!r} is finished ({target.state})",
                hint="Move a report into a bug that is still open.",
            )
        if target.key == old.key:
            raise NotAllowed(
                f"{found.id} is already a report of {target.key!r}",
                hint="Move it to another bug, or leave it where it is.",
            )
        notes = [
            Note(
                owner_kind=OwnerKind.TASK,
                owner=old.id,
                note_kind=NoteKind.SYSTEM,
                text=f"Report {found.id} moved to {target.key}.",
                author=by.who,
            ),
            Note(
                owner_kind=OwnerKind.TASK,
                owner=target.id,
                note_kind=NoteKind.SYSTEM,
                text=f"Report {found.id} moved from {old.key}.",
                author=by.who,
            ),
        ]
        await records.save_all([found.model_copy(update={"task": target.key}), *notes])
        await _raise_priority(
            records, project, target.id, found_project.bugs, now=_now(clock), emit=True
        )
        return ReportedBug(
            task=target.key,
            new=False,
            reports=len(await bug_records.reports(project, target.key)),
        )
    feature = await _bugs_feature(records, project, found_project)
    key = await _next_key(tasks, project, feature)
    title = request.title or old.title
    new_task = Task(
        project=project,
        feature=feature,
        key=key,
        title=title,
        priority=None,
        priority_by="reports",
        tags=["bug"],
    )
    moved = found.model_copy(update={"task": key})
    notes = [
        Note(
            owner_kind=OwnerKind.TASK,
            owner=old.id,
            note_kind=NoteKind.SYSTEM,
            text=f"Report {found.id} moved to new bug {key}.",
            author=by.who,
        ),
        Note(
            owner_kind=OwnerKind.TASK,
            owner=new_task.id,
            note_kind=NoteKind.SYSTEM,
            text=f"Report {found.id} moved from {old.key}.",
            author=by.who,
        ),
    ]
    await tasks.save_all([new_task], also=[moved, *notes])
    raised = await _raise_priority(
        records, project, new_task.id, found_project.bugs, now=_now(clock), emit=True
    )
    if raised is not None:
        await _emit(
            records,
            BUG_REPORTED,
            BugReported(
                project=project,
                task=key,
                new=True,
                reports=1,
                priority=bug_rules.effective_priority(raised.priority),
            ),
            key=f"{project}:{key}:{moved.id}",
        )
    return ReportedBug(task=key, new=True, reports=1)
