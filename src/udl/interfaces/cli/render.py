"""
-------------
- render.py -
-------------

How the commands show their results to people (--json shows the response models instead):
tables, a job's details, progress bars while downloads run, and any response at all (model(),
for the operations plugins add)
"""

# System Imports
import asyncio
import enum
import json
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Final, Protocol, Self, cast
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Package Imports
from pydantic import BaseModel, SecretStr
from rich.console import Console, RenderableType
from rich.filesize import decimal
from rich.markup import escape
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TaskID,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.table import Column, Table

# Local Imports
from udl.automations.events import EventStatus, EventTypeList
from udl.automations.models import (
    ActionInfo,
    ActionList,
    EventDetail,
    EventInfo,
    EventList,
    RunActionResult,
    RunDetail,
    RunInfo,
    RunList,
    ScheduleInfo,
    ScheduleList,
    SchedulePreview,
    ScriptList,
    SubscriptionInfo,
    SubscriptionList,
    SubscriptionTestReport,
)
from udl.automations.runs import RunStatus
from udl.automations.runtime import AutomationState, RuntimeStatus, WorkspaceRuntimeStatus
from udl.automations.schedules import Misfire
from udl.chains.models import FetchMode, TagChain
from udl.chains.shorthand import format_steps
from udl.config import format_duration
from udl.core.models import (
    ChainReport,
    ChainSuggestions,
    ConfigInfo,
    DatabaseList,
    Deleted,
    DownloadBatch,
    DownloadList,
    ImportedChains,
    JobEvent,
    JobEventType,
    JobInfo,
    PluginList,
    PluginSettingsInfo,
    ProbeReport,
    SiteInfo,
    SiteList,
    SyncReport,
)
from udl.db.models import JobStatus, JsonObject, Strategy
from udl.errors import ErrorInfo, UDLError
from udl.fetch.cookies import ImportedCookies
from udl.fetch.models import (
    ChallengeList,
    CookieList,
    FetchBatchInfo,
    FetchBatchList,
    FetchedPageInfo,
    ItemStatus,
    SolveReport,
)
from udl.hosts.models import HostCheck, HostInfo, HostList
from udl.hub.operations import HubStatus
from udl.hub.records import WorkspaceStatus
from udl.integrations.models import AccountInfo, AccountList, Disconnected
from udl.integrations.watchers import WatcherState, WatcherStatus
from udl.plugins.ai.models import AIModelList, AIProviderInfo, AIProviderList
from udl.plugins.apps.orch.models import (
    Action,
    AgentLine,
    FeatureInfo,
    Inbox,
    InboxRequest,
    Link,
    MergeList,
    NoteInfo,
    Question,
)
from udl.plugins.apps.orch.models import Progress as OrchProgress
from udl.plugins.apps.orch.usage import UsageList
from udl.plugins.downloaders.base import MediaCandidate, MediaKind
from udl.plugins.integrations.base import AccountHealth, AccountStatus
from udl.plugins.registry import ACTIONS, DATABASES, DOWNLOADERS, INTEGRATIONS, SECRETS, SITES
from udl.plugins.secrets.models import SecretsStatus

_STATUS: Final[dict[JobStatus, tuple[str, str]]] = {
    JobStatus.QUEUED: ("…", "dim"),
    JobStatus.RUNNING: ("↓", "blue"),
    JobStatus.FINISHED: ("✓", "green"),
    JobStatus.FAILED: ("✗", "red"),
    JobStatus.CANCELLED: ("⊘", "yellow"),
}


def _folded(header: str) -> Column:
    """A column whose long values (URLs, paths) wrap rather than being cut short."""
    return Column(header, overflow="fold")


def _when(at: datetime | None) -> str:
    return at.astimezone().strftime("%Y-%m-%d %H:%M") if at else ""


_PLUGIN_TYPES: Final[dict[str, str]] = {
    DATABASES.group: "database",
    DOWNLOADERS.group: "downloader",
    SITES.group: "site",
    SECRETS.group: "secret store",
    ACTIONS.group: "action",
    INTEGRATIONS.group: "integration",
}


def _yes(flag: bool | None) -> str:
    return {True: "[green]yes[/]", False: "[red]no[/]", None: "-"}[flag]


def _status(status: JobStatus) -> str:
    mark, style = _STATUS[status]
    return f"[{style}]{mark} {status}[/]"


def _error(error: ErrorInfo, *, hint: bool = True) -> str:
    text = f"[red]{escape(error.message)}[/] [dim]({error.code})[/]"
    if hint and error.hint:
        indented = error.hint.replace("\n", "\n  ")
        text += f"\n  [dim]{escape(indented)}[/]"
    return text


# ---------------------------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------------------------


def batch(console: Console, downloaded: DownloadBatch) -> None:
    """What came of each URL: its files, or why it failed."""
    for job in downloaded.jobs:
        mark, style = _STATUS[job.status]
        line = f"[{style}]{mark}[/] {escape(job.url)}"
        if job.status is JobStatus.FINISHED:
            files = ", ".join(escape(str(path)) for path in job.files)
            line += f" → {files} [dim]({decimal(job.size_bytes)}, {job.tool})[/]"
        elif job.error is not None:
            line += f": {_error(job.error)}"
        else:
            line += f" [dim]({job.status})[/]"
        console.print(line, soft_wrap=True)


def job(console: Console, shown: JobInfo) -> None:
    """A download job in full: what it downloaded or why not, and every try."""
    details = Table.grid(padding=(0, 2))
    details.add_column(style="bold")
    details.add_column()
    details.add_row("Download", str(shown.id))
    if shown.batch_id is not None:
        details.add_row("Batch", str(shown.batch_id))
    details.add_row("URL", escape(shown.url))
    details.add_row("Status", _status(shown.status))
    if shown.tool:
        tool = shown.tool + (f" → {shown.handed_off_to}" if shown.handed_off_to else "")
        details.add_row("Tool", tool)
    if shown.title:
        details.add_row("Title", escape(shown.title))
    if shown.output_dir:
        details.add_row("Folder", escape(str(shown.output_dir)))
    for path in shown.files:
        details.add_row("File", escape(str(path)))
    if shown.size_bytes:
        details.add_row("Size", decimal(shown.size_bytes))
    if shown.progress is not None and shown.status is JobStatus.RUNNING:
        done = decimal(shown.progress.downloaded_bytes)
        total = decimal(shown.progress.total_bytes) if shown.progress.total_bytes else "?"
        details.add_row("Progress", f"{done} of {total}")
    details.add_row("Started", _when(shown.started_at))
    if shown.finished_at:
        details.add_row("Ended", _when(shown.finished_at))
    if shown.error is not None:
        details.add_row("Error", _error(shown.error))
    console.print(details)
    if shown.attempts:
        tries = Table("Tool", "Why", "Signed in", "Result", title="Tries", title_justify="left")
        for attempt in shown.attempts:
            result = _error(attempt.error, hint=False) if attempt.error else "[green]worked[/]"
            tries.add_row(attempt.tool, attempt.source, _yes(attempt.signed_in), result)
        console.print(tries)


def downloads(console: Console, listed: DownloadList) -> None:
    """Downloads, one a row."""
    if not listed.downloads:
        console.print("No downloads.")
        return
    table = Table("Started", "Status", "Site", _folded("URL"), "Tool", "Files", "Id")
    for shown in listed.downloads:
        files = f"{len(shown.files)} ({decimal(shown.size_bytes)})" if shown.files else ""
        status = _status(shown.status)
        if shown.error is not None:
            status += f"\n[dim]{shown.error.code}[/]"
        table.add_row(
            _when(shown.started_at),
            status,
            shown.site_key,
            escape(shown.url),
            shown.tool or "",
            files,
            str(shown.id),
        )
    console.print(table)


class DownloadProgress:
    """Progress bars for the jobs of a download, while it runs (only on a terminal, and only
    when `enabled`)."""

    def __init__(self, console: Console, *, enabled: bool = True) -> None:
        self._enabled = enabled and console.is_terminal
        self._progress = Progress(
            TextColumn("{task.description}"),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
            console=console,
            transient=True,
        )
        self._tasks: dict[UUID, TaskID] = {}

    def __enter__(self) -> Self:
        if self._enabled:
            self._progress.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._enabled:
            self._progress.stop()

    async def show(self, event: JobEvent) -> None:
        """Show what happened to a job (DownloadRequest's on_event)."""
        if not self._enabled:
            return
        shown = event.job
        task = self._tasks.get(shown.id)
        if task is None:
            task = self._progress.add_task(escape(shown.url), total=None, start=False)
            self._tasks[shown.id] = task
        if event.type is JobEventType.STARTED:
            self._progress.start_task(task)
        elif event.type is JobEventType.PROGRESS and shown.progress is not None:
            self._progress.update(
                task,
                completed=shown.progress.downloaded_bytes,
                total=shown.progress.total_bytes,
                description=escape(f"{shown.url} ({event.tool})"),
            )
        elif event.type.ends:
            mark, style = _STATUS[shown.status]
            # (The last progress event may have come well before the end.)
            done = shown.progress.downloaded_bytes if shown.progress else 0
            if shown.status is JobStatus.FINISHED:
                done = shown.size_bytes
            self._progress.update(
                task,
                completed=done,
                total=done if shown.status is JobStatus.FINISHED else None,
                description=f"[{style}]{mark}[/] {escape(shown.url)}",
            )
            self._progress.stop_task(task)


# ---------------------------------------------------------------------------------------------
# Probing
# ---------------------------------------------------------------------------------------------


def probe(console: Console, report: ProbeReport) -> None:
    """What each downloader found out about the URL."""
    signed_in = " [dim](signed in)[/]" if report.signed_in else ""
    console.print(f"[bold]{escape(report.url)}[/] [dim]({report.site_key})[/]{signed_in}")
    table = Table("Tool", "Can download", "Confidence", _folded("Found"))
    for result in report.results:
        if result.error is not None:
            found = _error(result.error, hint=False)
        else:
            media = [escape(str(item.url)) for item in result.media[:3]]
            if len(result.media) > len(media):
                media.append(f"[dim]and {len(result.media) - len(media)} more[/]")
            if result.handoff is not None:
                media.append(f"[dim](handed to {result.handoff.tool})[/]")
            found = "\n".join([escape(result.title or ""), *media]).strip()
        table.add_row(result.tool, _yes(result.ok), f"{result.confidence:.2f}", found)
    console.print(table)


# ---------------------------------------------------------------------------------------------
# Sites
# ---------------------------------------------------------------------------------------------


def sites(console: Console, listed: SiteList) -> None:
    if not listed.sites:
        console.print("udl knows no sites yet.")
        return
    table = Table("Site", "Name", _folded("Folder"), "Updated")
    for site in listed.sites:
        folder = str(site.default_output_dir) if site.default_output_dir else ""
        table.add_row(site.key, escape(site.name or ""), escape(folder), _when(site.updated_at))
    console.print(table)


def site(console: Console, info: SiteInfo) -> None:
    """A site, and its strategies."""
    console.print(
        f"[bold]{info.site.key}[/]" + (f" ({escape(info.site.name)})" if info.site.name else "")
    )
    if info.site.default_output_dir:
        console.print(f"Downloads to {escape(str(info.site.default_output_dir))}")
    if info.site.notes:
        console.print(escape(info.site.notes), style="dim")
    if not info.strategies:
        console.print("No strategies.")
        return
    table = Table(
        "Tool",
        "Pattern",
        "Source",
        "Priority",
        "Enabled",
        "Worked",
        "Failed",
        "Sign in",
        "Last error",
    )
    for strategy in info.strategies:
        table.add_row(*_strategy_row(strategy))
    console.print(table)


def _strategy_row(strategy: Strategy) -> list[str]:
    failed = str(strategy.failure_count)
    if strategy.consecutive_failures:
        failed += f" ({strategy.consecutive_failures} in a row)"
    tool = strategy.tool
    if strategy.chain is not None:
        tool += f"\n[dim]{escape(format_steps(strategy.chain.steps))}[/]"
    return [
        tool,
        escape(strategy.url_pattern or "(whole site)"),
        strategy.source,
        str(strategy.priority),
        _yes(strategy.enabled),
        str(strategy.success_count),
        failed,
        _yes(strategy.requires_auth),
        _error(strategy.last_error, hint=False) if strategy.last_error else "",
    ]


def strategy(console: Console, stored: Strategy) -> None:
    """A strategy that was just set."""
    where = f"the URLs matching {stored.url_pattern!r} on" if stored.url_pattern else ""
    console.print(
        f"udl downloads {escape(where)} [bold]{stored.site_key}[/] with [bold]{stored.tool}[/]"
        + (f" {escape(str(stored.options))}" if stored.options else "")
        + (", signed in" if stored.requires_auth else "")
        + "."
    )


# ---------------------------------------------------------------------------------------------
# Tag chains
# ---------------------------------------------------------------------------------------------


def _media(media: MediaCandidate) -> str:
    """Media's type and size, as far as they are known."""
    kind = media.content_type or (media.kind if media.kind is not MediaKind.FILE else "")
    size = decimal(media.size_bytes) if media.size_bytes is not None else ""
    return ", ".join(part for part in (kind, size) if part)


def _chain(chain: TagChain) -> str:
    browser = " [dim](in the browser)[/]" if chain.fetch is FetchMode.BROWSER else ""
    return f"[bold]{escape(format_steps(chain.steps))}[/]{browser}"


def suggestions(console: Console, found: ChainSuggestions) -> None:
    """The suggested chains, numbered, best first."""
    how = "as served" if found.fetch is FetchMode.STATIC else "rendered in the browser"
    signed_in = ", signed in" if found.signed_in else ""
    console.print(f"[bold]{escape(found.url)}[/] [dim]({how}{signed_in})[/]")
    if found.error is not None:
        console.print(_error(found.error))
        return
    if not found.suggestions:
        console.print("No media found on the page.")
        return
    table = Table("#", _folded("Chain"), _folded("Media"), "Type, size", "Found by")
    for number, suggestion in enumerate(found.suggestions, start=1):
        media = suggestion.media
        answer = " [red](no answer)[/]" if suggestion.reachable is False else ""
        table.add_row(
            str(number),
            escape(suggestion.shorthand),
            escape(media.url),
            escape(_media(media)) + answer,
            escape(media.found_by or ""),
        )
    console.print(table)


def chain_report(console: Console, report: ChainReport) -> None:
    """What each step of a chain found, and the media it led to."""
    if report.steps:
        table = Table("#", "Step", _folded("Found"), "Count", title="Steps", title_justify="left")
        for number, step in enumerate(report.steps, start=1):
            found = [escape(value) for value in step.found[:3]]
            if step.count > len(found):
                found.append(f"[dim]and {step.count - len(found)} more[/]")
            table.add_row(str(number), escape(step.step), "\n".join(found), str(step.count))
        console.print(table)
    if report.error is not None:
        console.print(f"[red]✗[/] {_error(report.error)}")
        return
    console.print(f"[green]✓[/] It leads to {len(report.media)} media:")
    for media in report.media:
        about = _media(media)
        console.print(f"  {escape(media.url)}" + (f" [dim]({escape(about)})[/]" if about else ""))


def chain_strategy(console: Console, stored: Strategy) -> None:
    """A chain that was just saved."""
    where = f"the URLs matching {stored.url_pattern!r} on " if stored.url_pattern else ""
    chain = f" by following {_chain(stored.chain)}" if stored.chain else f" with {stored.tool}"
    console.print(
        f"udl downloads {escape(where)}[bold]{stored.site_key}[/]{chain}"
        + (", signed in" if stored.requires_auth else "")
        + "."
    )


def imported(console: Console, done: ImportedChains) -> None:
    """The chains that were imported."""
    if not done.strategies:
        console.print("There were no chains to import.")
        return
    for stored in done.strategies:
        where = f" (URLs matching {stored.url_pattern!r})" if stored.url_pattern else ""
        chain = _chain(stored.chain) if stored.chain else stored.tool
        console.print(f"Imported [bold]{stored.site_key}[/]{escape(where)}: {chain}")


# ---------------------------------------------------------------------------------------------
# udl itself
# ---------------------------------------------------------------------------------------------


def databases(console: Console, listed: DatabaseList) -> None:
    table = Table(
        "Name", "Plugin", _folded("URL"), "Primary", "Priority", "Read-only", "Connected", "Healthy"
    )
    for db in listed.databases:
        table.add_row(
            db.name,
            db.plugin,
            escape(db.url),
            _yes(db.primary),
            str(db.priority),
            _yes(db.read_only),
            _yes(db.connected),
            _yes(db.healthy),
        )
    console.print(table)


def synced(console: Console, report: SyncReport) -> None:
    """What a sync added, replaced and left as it was in each database, by kind of record."""
    table = Table("Into", "Records", "Added", "Updated", "Unchanged")
    for result in report.targets:
        for kind, counts in (
            ("sites", result.sites),
            ("strategies", result.strategies),
            ("downloads", result.downloads),
            *sorted(result.records.items()),
        ):
            table.add_row(
                escape(result.target),
                kind,
                str(counts.added),
                str(counts.updated),
                str(counts.unchanged),
            )
    console.print(f"From [bold]{escape(report.source)}[/]:")
    console.print(table)
    if report.dry_run:
        console.print("Dry run: nothing was changed. A sync would make these changes.")


def plugins(console: Console, listed: PluginList) -> None:
    """The plugins by type (a site plugin with the sites it handles), whether each can run, and
    where local plugins are read from."""
    table = Table("Type", "Name", "Source", "Available", "Needs", _folded("Origin"))
    for plugin in listed.plugins:
        needs = [
            f"{requirement.name} ({requirement.kind})"
            + (f": {requirement.hint}" if requirement.hint else "")
            for requirement in plugin.missing
        ]
        if plugin.problem:
            needs.append(plugin.problem)
        origin = escape(plugin.origin)
        if plugin.overrides:
            origin += f"\n[dim](overrides {escape(plugin.overrides)})[/]"
        table.add_row(
            _PLUGIN_TYPES.get(plugin.kind, plugin.kind),
            "\n".join([plugin.name, *(f"[dim]{escape(d)}[/]" for d in plugin.domains)]),
            plugin.source,
            _yes(plugin.available),
            escape("\n".join(needs)),
            origin,
        )
    console.print(table)
    for problem in listed.problems:
        console.print(f"[red]Could not load[/] {escape(problem.origin)}: {escape(problem.error)}")
    if listed.plugin_dirs:
        dirs = ", ".join(escape(str(directory)) for directory in listed.plugin_dirs)
        console.print(f"Local plugins (a single .py file each) are read from {dirs}.")


def settings(console: Console, info: PluginSettingsInfo) -> None:
    """A plugin's settings: each one's value (secrets hidden) and where it comes from."""
    table = Table("Setting", _folded("Value"), "From", "")
    for name, value in info.values.items():
        notes = [
            note
            for note, applies in (
                ("secret", name in info.secrets),
                ("file only", name in info.file_only),
            )
            if applies
        ]
        table.add_row(
            name,
            escape(json.dumps(value, ensure_ascii=False)),
            str(info.sources.get(name, "")),
            f"[dim]{', '.join(notes)}[/]",
        )
    console.print(f"The [bold]{escape(info.name)}[/] plugin's settings:")
    console.print(table)


def config(console: Console, info: ConfigInfo) -> None:
    """The settings, as JSON (secrets hidden)."""
    console.print_json(info.settings.model_dump_json())


# ---------------------------------------------------------------------------------------------
# Automations
# ---------------------------------------------------------------------------------------------

_RUN_STATUS: Final[dict[RunStatus, tuple[str, str]]] = {
    RunStatus.QUEUED: ("…", "dim"),
    RunStatus.RUNNING: ("▶", "blue"),
    RunStatus.AWAITING_APPROVAL: ("?", "magenta"),
    RunStatus.SUCCEEDED: ("✓", "green"),
    RunStatus.FAILED: ("✗", "red"),
    RunStatus.CANCELLED: ("⊘", "yellow"),
    RunStatus.SKIPPED: ("-", "dim"),
}
_EVENT_STATUS: Final[dict[EventStatus, tuple[str, str]]] = {
    EventStatus.PENDING: ("…", "dim"),
    EventStatus.DISPATCHED: ("✓", "green"),
    EventStatus.DROPPED: ("✗", "yellow"),
}


def _marked[S: enum.Enum](status: S, marks: dict[S, tuple[str, str]]) -> str:
    mark, style = marks[status]
    return f"[{style}]{mark} {status.value}[/]"


def _json(value: object) -> str:
    return escape(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def _lines(console: Console, rows: list[tuple[str, str]]) -> None:
    grid = Table.grid(padding=(0, 2))
    for name, value in rows:
        grid.add_row(f"[bold]{name}[/]", value)
    console.print(grid)


def event_types(console: Console, listed: EventTypeList) -> None:
    """The event types, and the fields a filter can name."""
    table = Table("Type", "From", "What", _folded("Fields"))
    for found in listed.types:
        fields = ", ".join(field.path for field in found.fields) or "[dim](any)[/]"
        table.add_row(found.name, found.source, escape(found.summary), fields)
    console.print(table)


def events(console: Console, listed: EventList) -> None:
    """The events, newest first."""
    table = Table("When", "Type", _folded("Subject"), "Status", "Id")
    for found in listed.events:
        table.add_row(
            _when(found.occurred_at),
            found.type,
            escape(found.subject),
            _marked(found.status, _EVENT_STATUS),
            str(found.id),
        )
    console.print(table)
    if not listed.events:
        console.print("No events.")


def event(console: Console, shown: EventInfo) -> None:
    """An event: what happened, and how it was dispatched."""
    rows = [
        ("Event", str(shown.id)),
        ("Type", shown.type),
        ("Subject", escape(shown.subject)),
        ("From", shown.source),
        ("Happened", _when(shown.occurred_at)),
        ("Status", _marked(shown.status, _EVENT_STATUS)),
    ]
    if shown.dropped_reason:
        rows.append(("Dropped", escape(shown.dropped_reason)))
    if shown.caused_by:
        rows.append(("Caused by", f"the run {shown.caused_by} (depth {shown.depth})"))
    rows.append(("Data", _json(shown.data)))
    _lines(console, rows)


def event_detail(console: Console, detail: EventDetail) -> None:
    """An event and the runs it started."""
    event(console, detail.event)
    if detail.runs:
        runs(console, RunList(runs=detail.runs))


def runs(console: Console, listed: RunList) -> None:
    """The runs, newest first."""
    table = Table("Queued", "Action", "For", "Status", _folded("What came of it"), "Id")
    for found in listed.runs:
        said = found.summary
        if found.error is not None:
            said = found.error.message
        elif found.skipped_reason:
            said = found.skipped_reason
        table.add_row(
            _when(found.queued_at),
            found.action,
            escape(found.subscription or found.event_type or "(asked for)"),
            _marked(found.status, _RUN_STATUS),
            escape(said),
            str(found.id),
        )
    console.print(table)
    if not listed.runs:
        console.print("No runs.")


def run(console: Console, shown: RunInfo) -> None:
    """A run: where it is, what it gave and logged, and why it failed."""
    rows = [
        ("Run", str(shown.id)),
        ("Action", f"{shown.action} [dim]({shown.plugin})[/]"),
        ("Status", _marked(shown.status, _RUN_STATUS)),
        ("Attempt", str(shown.attempt)),
    ]
    if shown.subscription:
        rows.append(("Subscription", shown.subscription))
    if shown.event_id:
        rows.append(("Event", f"{shown.event_id} [dim]({shown.event_type})[/]"))
    for name, at in (("Started", shown.started_at), ("Ended", shown.finished_at)):
        if at is not None:
            rows.append((name, _when(at)))
    if shown.next_try_at is not None:
        rows.append(("Next try", _when(shown.next_try_at)))
    if shown.summary:
        rows.append(("Summary", escape(shown.summary)))
    if shown.skipped_reason:
        rows.append(("Skipped", escape(shown.skipped_reason)))
    if shown.error is not None:
        rows.append(("Error", _error(shown.error)))
    if isinstance(shown, RunDetail):
        if shown.output is not None:
            rows.append(("Output", _json(shown.output)))
        if shown.log:
            rows.append(("Log", escape(shown.log.rstrip())))
    _lines(console, rows)


def run_result(console: Console, result: RunActionResult) -> None:
    """A run asked for, or (a dry run) the options it would have run with."""
    if result.run is not None:
        run(console, result.run)
    else:
        console.print("Dry run: the action would run with these options.")
        console.print(_json(result.options))


def subscriptions(console: Console, listed: SubscriptionList) -> None:
    """The subscriptions, by name."""
    table = Table("Name", "On", _folded("Where"), "Runs", "Throttle", "Enabled")
    for found in listed.subscriptions:
        table.add_row(
            found.name,
            "\n".join(found.events),
            escape(found.filter_text or ""),
            "\n".join(found.actions),
            str(found.throttle or ""),
            _yes(found.enabled),
        )
    console.print(table)
    if not listed.subscriptions:
        console.print("No subscriptions: `udl subs set` makes one.")


def subscription(console: Console, info: SubscriptionInfo) -> None:
    """A subscription."""
    rows = [
        ("Subscription", info.name),
        ("On", ", ".join(info.events)),
        ("Accounts", ", ".join(info.accounts) if info.accounts is not None else "any"),
        ("Where", escape(info.filter_text or "(every event)")),
        ("Runs", ", ".join(info.actions)),
        ("Enabled", _yes(info.enabled)),
    ]
    if info.description:
        rows.insert(1, ("About", escape(info.description)))
    if info.throttle is not None:
        rows.append(("Throttle", str(info.throttle)))
    if info.source_filter is not None:
        rows.append(("Source filter", _json(info.source_filter)))
    _lines(console, rows)


def subscription_test(console: Console, report: SubscriptionTestReport) -> None:
    """What a subscription would have matched."""
    if report.filter is not None:
        console.print(f"Where: {escape(report.filter)}")
    for problem in report.problems:
        console.print(f"[yellow]![/] {escape(problem)}")
    table = Table("When", "Type", _folded("Subject"), "Matched", _folded("Failed"))
    for found in report.events:
        table.add_row(
            _when(found.event.occurred_at),
            found.event.type,
            escape(found.event.subject),
            _yes(found.matched),
            escape(found.failed or ""),
        )
    console.print(table)
    matched = sum(1 for found in report.events if found.matched)
    console.print(f"It would have matched {matched} of {len(report.events)} events.")


def actions(console: Console, listed: ActionList) -> None:
    """The actions, by name."""
    table = Table("Name", "Kind", "Run by", "Enabled", _folded("Warnings"))
    for found in listed.actions:
        table.add_row(
            found.name,
            found.plugin,
            "\n".join(found.used_by),
            _yes(found.enabled),
            escape("\n".join(found.warnings)),
        )
    console.print(table)
    if not listed.actions:
        console.print("No actions: `udl actions set` makes one.")


def action(console: Console, info: ActionInfo) -> None:
    """An action: its kind and options (secrets hidden)."""
    rows = [
        ("Action", info.name),
        ("Kind", info.plugin),
        ("Options", _json(info.options)),
        ("Run by", ", ".join(info.used_by) or "[dim](no subscription)[/]"),
        ("Timeout", format_duration(info.timeout)),
        ("Retries", str(info.retries)),
        ("At once", str(info.max_concurrent)),
        ("Enabled", _yes(info.enabled)),
    ]
    if info.description:
        rows.insert(1, ("About", escape(info.description)))
    _lines(console, rows)
    for warning in info.warnings:
        console.print(f"[yellow]![/] {escape(warning)}")


def scripts(console: Console, listed: ScriptList) -> None:
    """The programs script actions may run."""
    if not listed.exists:
        console.print(
            f"There is no scripts_dir ({escape(str(listed.dir))}) yet: make it, and put the "
            "programs script actions run in it."
        )
        return
    table = Table("Name", "Executable", "Size", "Changed")
    for found in listed.scripts:
        table.add_row(
            escape(found.name), _yes(found.executable), decimal(found.size), _when(found.modified)
        )
    console.print(f"In {escape(str(listed.dir))}:")
    console.print(table)


def status(console: Console, shown: RuntimeStatus) -> None:
    """Who runs the automations, and what waits."""
    said = {
        AutomationState.RUNNING: "[green]running here[/]",
        AutomationState.ELSEWHERE: f"running in [bold]{escape(shown.holder or '')}[/]",
        AutomationState.STOPPED: "[yellow]stopped[/]: nothing runs them (start `udl serve`)",
        AutomationState.DISABLED: f"disabled ({escape('[automations] enabled = false')})",
    }[shown.automations]
    rows = [
        ("Automations", said),
        (
            "Runs",
            f"{shown.queued_runs} queued, {shown.running_runs} running, "
            f"{shown.waiting_runs} waiting for approval",
        ),
        ("Events", f"{shown.pending_events} pending"),
    ]
    if shown.last_dispatch is not None:
        rows.append(("Last dispatch", _when(shown.last_dispatch)))
    if shown.lease_expires_at is not None and shown.automations is not AutomationState.STOPPED:
        rows.append(("Lease until", _when(shown.lease_expires_at)))
    if shown.next_schedules:
        rows.append(
            (
                "Next schedules",
                "\n".join(
                    f"{_when(found.next_run_at)}  {escape(found.name)}"
                    for found in shown.next_schedules
                ),
            )
        )
    if shown.watchers:
        rows.append(("Watchers", "\n".join(_watcher(found) for found in shown.watchers)))
    _lines(console, rows)


def hub_status(console: Console, shown: HubStatus) -> None:
    """The hub's own status: each workspace's runtime, and any hub database error."""
    rows: list[tuple[str, str]] = []
    if shown.hub_error is not None:
        rows.append(("Hub", f"[red]failing[/]: {escape(shown.hub_error)}"))
    if shown.workspaces:
        rows.append(
            ("Workspaces", "\n".join(_workspace_runtime(found) for found in shown.workspaces))
        )
    if not rows:
        rows.append(("Workspaces", "[dim]none[/]"))
    _lines(console, rows)


def _workspace_runtime(found: WorkspaceRuntimeStatus) -> str:
    if found.error is not None:
        said = f"[red]failing[/]: {escape(found.error)}"
    else:
        said = {
            AutomationState.RUNNING: "[green]running here[/]",
            AutomationState.ELSEWHERE: f"running in [bold]{escape(found.holder or '')}[/]",
            AutomationState.STOPPED: "[yellow]stopped[/]",
            AutomationState.DISABLED: "disabled",
        }[found.automations]
    label = escape(found.name)
    if found.status is not WorkspaceStatus.ACTIVE:
        label += f" ({found.status.value})"
    return f"{label}  {said}"


def _watcher(found: WatcherStatus) -> str:
    said = f"{escape(found.account)}  {found.state}"
    if found.state is WatcherState.BACKOFF and found.last_error is not None:
        said += f" (failed {found.failures} times: {escape(found.last_error.message)})"
    if found.last_event_at is not None:
        said += f", last event {_when(found.last_event_at)}"
    return said


def _in_zone(at: datetime | None, zone: str) -> str:
    """A time as it is in a schedule's time zone (the system's, for one without a name)."""
    if at is None:
        return ""
    try:
        local = at.astimezone(ZoneInfo(zone))
    except ZoneInfoNotFoundError, ValueError:
        local = at.astimezone()
    return local.strftime("%Y-%m-%d %H:%M %Z")


def schedules(console: Console, listed: ScheduleList) -> None:
    """The schedules, by name."""
    table = Table("Name", "When", "Zone", "Next", "Last", "Runs", "Enabled")
    for found in listed.schedules:
        table.add_row(
            found.name,
            escape(found.spec_text),
            found.zone,
            _in_zone(found.next_run_at, found.zone) if found.enabled else "",
            _in_zone(found.last_run_at, found.zone),
            "\n".join(found.actions),
            _yes(found.enabled),
        )
    console.print(table)
    if not listed.schedules:
        console.print("No schedules: `udl schedules set` makes one.")


_ACCOUNT_STATUS: Final[dict[AccountStatus, str]] = {
    AccountStatus.PENDING: "[yellow]pending[/] (waiting for the authorization's answer)",
    AccountStatus.CONNECTED: "[green]connected[/]",
    AccountStatus.NEEDS_REAUTH: "[red]needs connecting again[/]",
    AccountStatus.ERROR: "[red]error[/]",
}


def account(console: Console, info: AccountInfo) -> None:
    """An account: who it is, what it is connected for, and what went wrong with it."""
    rows = [
        ("Account", escape(info.account)),
        ("Status", _ACCOUNT_STATUS[info.status]),
        ("Login", escape(info.identity.display) if info.identity is not None else "-"),
        ("Connected", f"{info.method}, for {', '.join(info.access) or 'nothing in particular'}"),
    ]
    if info.options:
        rows.append(("Options", _json(info.options)))
    if not info.enabled:
        rows.append(("Enabled", _yes(info.enabled)))
    if info.pending_until is not None:
        rows.append(("Until", _when(info.pending_until)))
    if info.last_error is not None:
        rows.append(("Error", _error(info.last_error)))
    if info.watcher is not None:
        rows.append(("Watcher", _watcher(info.watcher)))
    _lines(console, rows)


def accounts(console: Console, listed: AccountList) -> None:
    """The accounts, and how each is."""
    if not listed.accounts:
        console.print("No accounts are connected (`udl accounts add` connects one).")
        return
    table = Table("Account", "Status", "Login", "For", "Watcher")
    for found in listed.accounts:
        table.add_row(
            escape(found.account) + ("" if found.enabled else " [dim](disabled)[/]"),
            _ACCOUNT_STATUS[found.status].split(" (")[0],
            escape(found.identity.display) if found.identity is not None else "-",
            ", ".join(found.access),
            found.watcher.state if found.watcher is not None else "-",
        )
    console.print(table)


def account_health(console: Console, health: AccountHealth) -> None:
    """Whether an account works."""
    rows = [("Works", _yes(health.ok))]
    if health.problems:
        rows.append(("Problems", escape("\n".join(health.problems))))
    if health.scopes:
        rows.append(("Granted", escape(" ".join(health.scopes))))
    _lines(console, rows)


def disconnected(console: Console, answer: Disconnected) -> None:
    """What disconnecting an account did."""
    if not answer.deleted:
        console.print("There was no such account: nothing changed.")
        return
    console.print(
        {
            True: "Disconnected: its credentials were given back to the service.",
            None: "Disconnected.",
            False: "Disconnected, but its credentials could not be given back to the service "
            "(revoke them there).",
        }[answer.revoked]
    )
    if answer.subscriptions:
        console.print(
            f"These subscriptions name it, and are kept: {escape(', '.join(answer.subscriptions))}."
        )


def schedule(console: Console, info: ScheduleInfo) -> None:
    """A schedule."""
    rows = [
        ("Schedule", info.name),
        ("When", escape(info.spec_text)),
        ("Zone", info.zone),
        (
            "Next",
            "\n".join(_in_zone(time, info.zone) for time in info.next_times) or "-",
        ),
        ("Runs", ", ".join(info.actions) or "nothing (`--action` to run something)"),
        (
            "Misfire",
            "skip the times missed while udl was stopped"
            if info.misfire is Misfire.SKIP
            else f"fire the latest time missed, if within {format_duration(info.misfire_grace)}",
        ),
        ("Enabled", _yes(info.enabled)),
    ]
    if info.description:
        rows.insert(1, ("About", escape(info.description)))
    if info.jitter:
        rows.append(("Jitter", f"up to {format_duration(info.jitter)}"))
    if info.last_run_at is not None:
        rows.append(("Last", _in_zone(info.last_run_at, info.zone)))
    if info.data:
        rows.append(("Data", _json(info.data)))
    _lines(console, rows)


def schedule_preview(console: Console, preview: SchedulePreview) -> None:
    """When a schedule would fire."""
    console.print(f"When: {escape(preview.spec_text)}")
    table = Table(f"In {preview.zone}", "UTC")
    for time in preview.times:
        table.add_row(time.local.strftime("%Y-%m-%d %H:%M %Z"), time.utc.strftime("%Y-%m-%d %H:%M"))
    console.print(table)
    if not preview.times:
        console.print("It fires no more.")


# ---------------------------------------------------------------------------------------------
# Fetches
# ---------------------------------------------------------------------------------------------

_ITEM_STATUS: Final[dict[ItemStatus, tuple[str, str]]] = {
    ItemStatus.QUEUED: ("·", "dim"),
    ItemStatus.RUNNING: ("…", "cyan"),
    ItemStatus.CHALLENGE: ("?", "yellow"),
    ItemStatus.SUCCEEDED: ("✓", "green"),
    ItemStatus.FAILED: ("✗", "red"),
    ItemStatus.CANCELLED: ("-", "dim"),
    ItemStatus.INTERRUPTED: ("!", "yellow"),
}


def item_status(status: ItemStatus) -> str:
    """A fetched URL's status, marked."""
    mark, style = _ITEM_STATUS[status]
    return f"[{style}]{mark} {status}[/]"


def _counts(counts: dict[ItemStatus, int]) -> str:
    return ", ".join(f"{count} {status}" for status, count in sorted(counts.items())) or "-"


def fetch_batch(console: Console, shown: FetchBatchInfo) -> None:
    """A fetch: each URL's status, how its page was read, or why not."""
    _lines(
        console,
        [
            ("Fetch", f"{shown.id}" + (f" ({escape(shown.label)})" if shown.label else "")),
            ("Status", f"{shown.status}: {_counts(shown.counts)}"),
        ],
    )
    table = Table("", _folded("URL"), "Via", _folded("Page"), "Id")
    for item in shown.items:
        page = escape(item.title or "") if item.status is ItemStatus.SUCCEEDED else ""
        if item.error is not None:
            page = _error(item.error, hint=False)
        elif item.status is ItemStatus.CHALLENGE:
            page = f"[yellow]waits behind a {item.challenge or 'anti-bot'} check[/]"
        if item.note:
            page += f"\n[dim]{escape(item.note)}[/]"
        table.add_row(
            item_status(item.status), escape(item.url), item.via or "", page, str(item.id)
        )
    console.print(table)
    if shown.hint:
        console.print(escape(shown.hint), style="dim")


def fetch_batches(console: Console, listed: FetchBatchList) -> None:
    """The fetches, newest first."""
    if not listed.fetches:
        console.print("No fetches (`udl fetch <url>` reads a page).")
        return
    table = Table("Fetch", "Label", "Status", "URLs", "Asked", "Ended")
    for found in listed.fetches:
        table.add_row(
            str(found.id),
            escape(found.label or ""),
            found.status,
            _counts(found.counts),
            _when(found.created_at),
            _when(found.finished_at),
        )
    console.print(table)


def fetched_page(console: Console, shown: FetchedPageInfo) -> None:
    """A fetched page's content (as it is, for piping), or why there is none."""
    if shown.content is not None:
        console.print(shown.content, markup=False, highlight=False, soft_wrap=True, end="")
        if shown.next_offset is not None:
            console.print(f"\n[dim](it goes on: --offset {shown.next_offset})[/]")
        return
    rows = [("URL", escape(shown.url)), ("Status", item_status(shown.status))]
    if shown.error is not None:
        rows.append(("Error", _error(shown.error)))
    if shown.note:
        rows.append(("Note", escape(shown.note)))
    _lines(console, rows)


def challenges(console: Console, listed: ChallengeList) -> None:
    """The sites whose pages wait for a person to pass their check."""
    if not listed.challenges:
        console.print("No checks wait for you.")
        return
    table = Table("Site", "Check", "URLs", "Since")
    for found in listed.challenges:
        table.add_row(
            escape(found.site),
            found.kind or "-",
            escape("\n".join(found.urls)),
            _when(found.since),
        )
    console.print(table)
    console.print("`udl fetch solve` shows them to you, in a window.", style="dim")


def solve_report(console: Console, report: SolveReport) -> None:
    """What came of showing the checks."""
    if not report.passed and not report.waiting:
        console.print("No checks wait for you.")
        return
    if report.passed:
        console.print(f"Passed: {escape(', '.join(report.passed))}: their pages go on.")
    if report.waiting:
        console.print(f"Still waiting: {escape(', '.join(report.waiting))}.", style="yellow")


def cookie_import(console: Console, done: ImportedCookies) -> None:
    """How many cookies were imported, of which sites."""
    for site, count in done.sites.items():
        console.print(f"{count} cookie{'s' if count != 1 else ''} of {escape(site)}")
    if done.user_agent:
        console.print("udl's plain requests send them with the User-Agent given.", style="dim")


def cookies(console: Console, listed: CookieList) -> None:
    """The cookies in udl's browser profile, by site (never their values)."""
    if not listed.sites:
        console.print("udl's browser profile has no cookies.")
        return
    table = Table("Site", "Name", _folded("Domain"), "Path", "Expires", "Flags")
    for site in listed.sites:
        for found in site.cookies:
            flags = [
                flag
                for flag, on in (("secure", found.secure), ("http-only", found.http_only))
                if on
            ]
            table.add_row(
                escape(site.site),
                escape(found.name),
                escape(found.domain),
                escape(found.path),
                _when(found.expires) or "session",
                ", ".join(flags),
            )
    console.print(table)
    for site in listed.sites:
        if site.user_agent:
            console.print(f"{escape(site.site)}: sent with {escape(site.user_agent)}", style="dim")


def deleted(console: Console, done: Deleted) -> None:
    """Whether something was deleted."""
    console.print("Deleted." if done.deleted else "There was nothing to delete.")


# ---------------------------------------------------------------------------------------------
# The AI providers (17.9a)
# ---------------------------------------------------------------------------------------------


def ai_providers(console: Console, listed: AIProviderList) -> None:
    """The AI providers udl is set up with: which plugin answers for each, whether it answers,
    its default model and whether it is used. Never a key."""
    if not listed.providers:
        console.print("No AI provider is set up.")
        return
    table = Table("Provider", "Plugin", "Answers", "Default model", "Enabled")
    for one in listed.providers:
        table.add_row(
            escape(one.name),
            escape(one.plugin),
            _health(one),
            escape(one.default_model or "-"),
            _yes(one.enabled),
        )
    console.print(table)


def _health(one: AIProviderInfo) -> str:
    """Whether a provider answers, as the list's health says (`-` when it was not asked)."""
    if one.health is None:
        return "-"
    if one.health.ok:
        return "[green]yes[/]"
    return "[red]no[/]"


def ai_provider(console: Console, info: AIProviderInfo) -> None:
    """An AI provider in full: its plugin, its options (its key as where udl keeps it), its
    default model and whether it is used."""
    rows = [
        ("Provider", escape(info.name)),
        ("Plugin", escape(info.plugin)),
        ("Enabled", _yes(info.enabled)),
        ("Default model", escape(info.default_model or "-")),
        ("Chats at once", str(info.max_concurrent)),
    ]
    if info.description:
        rows.append(("Description", escape(info.description)))
    if info.options:
        rows.append(("Options", escape(json.dumps(info.options, indent=2, sort_keys=True))))
    if info.health is not None:
        rows.append(("Answers", _health(info)))
        if info.health.detail:
            rows.append(("It says", escape(info.health.detail)))
        for problem in info.health.problems:
            rows.append(("Problem", escape(problem)))
    _lines(console, rows)


def ai_models(console: Console, listed: AIModelList) -> None:
    """The models the providers have: each one's provider, size, context length and whether it
    takes tools, then the providers that could not be asked."""
    if listed.models:
        table = Table("Provider", "Model", "Size", "Context", "Tools")
        for one in listed.models:
            table.add_row(
                escape(one.provider),
                escape(one.name),
                "-" if one.size is None else decimal(one.size),
                "-" if one.context_length is None else f"{one.context_length:,}",
                _yes(one.tools),
            )
        console.print(table)
    for problem in listed.problems:
        console.print(f"[yellow]{escape(problem)}[/]")
    if not listed.models and not listed.problems:
        console.print("No provider has any model.")


# ---------------------------------------------------------------------------------------------
# Any response
# ---------------------------------------------------------------------------------------------


def model(console: Console, response: BaseModel) -> None:
    """Any response: a line for each field (a list of models as a table)."""
    console.print(_fields(response))


def _fields(found: BaseModel, skip: frozenset[str] = frozenset()) -> Table:
    grid = Table.grid(padding=(0, 2))
    for name, value in found:
        if name in skip:
            continue
        grid.add_row(f"[bold]{escape(name.replace('_', ' ').capitalize())}[/]", _shown(value))
    return grid


def _shown(value: Any) -> RenderableType:
    """A field's value: a list of models as a table, anything else as a line of text."""
    listed = cast(list[object], value) if isinstance(value, list) else []
    items = [item for item in listed if isinstance(item, BaseModel)]
    if items and len(items) == len(listed):
        names = list(type(items[0]).model_fields)
        table = Table(*(name.replace("_", " ").capitalize() for name in names))
        for item in items:
            table.add_row(*(escape(_text(getattr(item, name, None))) for name in names))
        return table
    if value is None:
        return "[dim]-[/]"
    if isinstance(value, bool):
        return _yes(value)
    return escape(_text(value))


def _text(value: Any) -> str:
    """A value in a line of text."""
    if value is None:
        return "-"
    if isinstance(value, SecretStr):
        return "***"
    if isinstance(value, enum.Enum):
        return str(value.value)
    if isinstance(value, BaseModel):
        parts: list[str] = []
        for name, item in value:
            if name == "made_by" and isinstance(item, str) and ":" in item:
                item = item.split(":", 1)[1]
            parts.append(f"{name}: {_text(item)}")
        return ", ".join(parts)
    if isinstance(value, list | tuple | set | frozenset):
        return ", ".join(_text(item) for item in value)  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, dict):
        return json.dumps(value, default=str)
    return str(value)


# ---------------------------------------------------------------------------------------------
# Hosts
# ---------------------------------------------------------------------------------------------


def hosts(console: Console, listed: HostList) -> None:
    """The hosts agents run on: how each is reached, where its worktrees go, and whether it is
    used."""
    table = Table("Host", "Transport", "SSH", "Work dir", "Enabled")
    for host in listed.hosts:
        table.add_row(
            escape(host.name),
            host.transport.value,
            escape(host.ssh or "-"),
            escape(host.work_dir),
            _yes(host.enabled),
        )
    console.print(table)


def host(console: Console, info: HostInfo) -> None:
    """A host in full: how it is reached, where its worktrees go, and the environment."""
    rows = [("Host", escape(info.name)), ("Transport", info.transport.value)]
    if info.ssh is not None:
        rows.append(("SSH", escape(info.ssh)))
    rows.append(("Work dir", escape(info.work_dir)))
    rows.append(("Enabled", _yes(info.enabled)))
    if info.env:
        rows.append(
            ("Environment", escape("\n".join(f"{k}={v}" for k, v in sorted(info.env.items()))))
        )
    _lines(console, rows)


def host_check(console: Console, report: HostCheck) -> None:
    """What checking a host found: whether it answered, what it is, and its tools."""
    rows = [("Host", escape(report.host)), ("Works", _yes(report.ok))]
    if report.uname is not None:
        rows.append(("System", escape(report.uname)))
    if report.problem is not None:
        rows.append(("Problem", escape(report.problem)))
    _lines(console, rows)
    if report.tools:
        table = Table("Tool", "Installed", "Version")
        for tool in report.tools:
            table.add_row(escape(tool.name), _yes(tool.found), escape(tool.version or "-"))
        console.print(table)
    if report.containers:
        engines = Table("Container engine", "Found", "Rootless", "Socket")
        for engine in report.containers:
            engines.add_row(
                escape(engine.name),
                _yes(engine.found),
                _yes(engine.rootless),
                escape(engine.socket or "-"),
            )
        console.print(engines)
        if report.container_engine is not None:
            console.print(f"Container engine: {escape(report.container_engine)}")


def secrets_status(console: Console, found: SecretsStatus) -> None:
    """Where udl keeps its secrets, and what reads the ones it does not keep: each resolver,
    whether udl uses it, what it can read and what is wrong (never a value)."""
    rows = [("Store", escape(found.store))]
    if found.unavailable is not None:
        rows.append(("Unavailable", escape(found.unavailable)))
    _lines(console, rows)
    if not found.resolvers:
        console.print("No resolver: every secret is kept in the store.")
        return
    table = Table("Resolver", "Enabled", "Works", "Vaults", _folded("Problems"))
    for resolver in found.resolvers:
        table.add_row(
            escape(resolver.name),
            _yes(resolver.enabled),
            _yes(resolver.ok),
            escape("\n".join(resolver.vaults) or "-"),
            escape("\n".join(resolver.problems)),
        )
    console.print(table)


def usage(console: Console, found: UsageList) -> None:
    """What each agent has left (27.14): a table of agent, model, what is left, what it sent
    today, when the allowance resets, and its state (`ok`, `low`, `out`)."""
    table = Table(
        "Agent", "Model", "Left", "Today", "Resets", "State", title="Usage", title_justify="left"
    )
    for one in found.items:
        left = one.line if one.line != "nothing to measure" else "-"
        table.add_row(
            escape(one.agent),
            escape(one.model or "-"),
            escape(left),
            str(one.requests_today),
            _when(one.free.resets_at) if one.free is not None else "-",
            escape(one.state),
        )
    console.print(table)


def progress(console: Console, found: OrchProgress) -> None:
    """A project's progress: how many tasks it has in one line, and the rest as the operation
    answers it (`tasks` is left out of the fields so it is not said twice)."""
    if found.tasks.by_state:
        counts = ", ".join(
            f"{count} {state.replace('_', ' ')}"
            for state, count in found.tasks.by_state.items()
            if count
        )
        line = f"tasks: {found.tasks.total}"
        if counts:
            line += f" ({counts})"
        console.print(escape(line))
    console.print(_fields(found, skip=frozenset({"tasks"})))


def feature(console: Console, found: FeatureInfo) -> None:
    """A feature with its tasks (26.6): the feature's own line and words, its tasks as a table of
    the five columns a person reads (key, state, title, size, assignee), and each task's spec
    under its own key.

    The tasks used to be one table of every `Task` field, seventeen of them, so at 80 columns
    every cell was `…`. The spec is not dropped: it is printed below, which is what Phase 26's
    done-when asks (`features show` prints each task's spec). `--json` is the operation's own
    answer, unchanged."""
    one = found.feature
    totals = found.totals
    said = f"[bold]{escape(one.key)}[/]  {escape(one.title)}  [dim]{escape(one.status)}[/]"
    # (What the tasks come to: how many merged (45.19), then 26.8's points when any task has a
    # size, and the sizes are on the rows below.)
    said += f"  [dim]tasks: {totals.tasks_merged} of {totals.tasks} merged"
    if totals.unsized:
        said += f", {totals.unsized} unsized"
    if totals.points:
        said += f", points: {totals.points}"
        if totals.points_merged:
            said += f", {totals.points_merged} merged"
        if totals.points_ready:
            said += f", {totals.points_ready} ready"
    said += "[/]"
    console.print(said)
    if one.spec:
        console.print()
        console.print(escape(one.spec), highlight=False)
    console.print()
    if not found.tasks:
        console.print("[dim]No tasks.[/]")
        return
    table = Table("Key", "State", "Title", "Size", "Assignee", title="Tasks", title_justify="left")
    for task in found.tasks:
        table.add_row(
            escape(task.key),
            escape(str(task.state)),
            escape(task.title),
            escape(str(task.size) if task.size is not None else "-"),
            escape(task.assignee or "-"),
        )
    console.print(table)
    for task in found.tasks:
        if not task.spec:
            continue
        console.print()
        console.print(f"[bold]{escape(task.key)}[/]")
        console.print(escape(task.spec), highlight=False)
    _feature_links(console, found.links)
    _feature_notes(console, found.notes)


def _feature_links(console: Console, links: list[Link]) -> None:
    """What points at the feature: its pulls and issues, kind and URL on one line."""
    if not links:
        return
    console.print()
    console.rule("[bold]Links[/]", align="left")
    for link in links:
        said = f"[bold]{escape(link.link_kind)}[/]  {escape(link.url)}"
        if link.title:
            said += f"  {escape(link.title)}"
        console.print(said)


def _feature_notes(console: Console, notes: list[NoteInfo]) -> None:
    """The feature's notes, oldest first: who wrote it, what kind, and what it says."""
    if not notes:
        return
    console.print()
    console.rule("[bold]Notes[/]", align="left")
    for note in notes:
        console.print(f"[dim]{escape(note.author)} · {escape(str(note.note_kind))}[/]")
        console.print(escape(note.text), highlight=False)
        console.print()


def inbox(console: Console, found: Inbox) -> None:
    """What waits on a person (28.4), in the three sections they read today: what is ready to
    merge, what is being asked, and what only they can do — with what every agent is doing."""
    _merge_section(console, found.merge)
    console.print()
    _question_section(console, found.questions)
    console.print()
    _action_section(console, found.actions)
    console.print()
    _agent_section(console, found.agents)


def _merge_section(console: Console, listed: MergeList) -> None:
    console.rule("[bold]Ready to merge[/]", align="left")
    for row in listed.ready:
        said = f"[bold]{escape(row.task)}[/]  {escape(row.title)}  {escape(row.url)}"
        if row.blockers:
            said += f"  [yellow]({escape('; '.join(row.blockers))})[/]"
        console.print(said)
    for row in listed.held:
        console.print(
            f"[dim]held[/] [bold]{escape(row.task)}[/]  {escape(row.title)}  {escape(row.url)}"
        )
    if listed.coming:
        console.print(f"[dim]Coming: {'  '.join(escape(row.task) for row in listed.coming)}[/]")
    if listed.done:
        console.print(
            f"[dim]Merged lately: {'  '.join(escape(row.task) for row in listed.done)}[/]"
        )
    if not (listed.ready or listed.held or listed.coming or listed.done):
        console.print("[dim]Nothing waits for a merge.[/]")


def _question_section(console: Console, questions: list[Question]) -> None:
    console.rule("[bold]Questions[/]", align="left")
    for one in questions:
        asked = f"  [dim]({escape(one.task)})[/]" if one.task is not None else ""
        blocking = "[red]blocking[/]  " if one.blocking else ""
        console.print(
            f"{blocking}[bold]{escape(one.key)}[/]  {escape(one.title)}{asked}"
            f"  [dim]asked by {escape(one.asked_by or 'udl')}[/]"
        )
    if not questions:
        console.print("[dim]Nothing is being asked.[/]")


def _action_section(console: Console, actions: list[Action]) -> None:
    console.rule("[bold]To action[/]", align="left")
    for one in actions:
        about = f"  [dim]({escape(one.task)})[/]" if one.task is not None else ""
        console.print(
            f"[bold]{escape(one.key)}[/]  [cyan]{one.when.value}[/]  {escape(one.title)}{about}"
        )
    if not actions:
        console.print("[dim]Nothing is only yours to do.[/]")


def _agent_section(console: Console, agents: list[AgentLine]) -> None:
    console.rule("[bold]Agents[/]", align="left")
    for one in agents:
        console.print(escape(one.line))
    if not agents:
        console.print("[dim]No agents.[/]")


WATCH_POLL: Final = 2.0
"""How often `--watch` looks for what changed, in seconds: a burst of events (a merge moves
several tasks) is one draw, and the redraws do not run faster than the inbox can be read."""
WATCH_REFRESH: Final = 30.0
"""How long `--watch` goes without a redraw before drawing it anyway, in seconds: a change that
publishes no event (an ask made over the API, or a task moved by hand) is still shown, and the
pulls' state on GitHub is read again — often enough to be current, rarely enough to be kind."""
_ORCH_EVENTS: Final = "orch.*"
"""The events the inbox follows: the orchestrator's own."""


class InboxSource(Protocol):
    """What `--watch` reads the inbox through (a UDLService is one: it is its operations)."""

    async def call(self, name: str, request: JsonObject) -> BaseModel:
        """Run the operation called `name` with `request`."""
        ...


async def watch_inbox(console: Console, source: InboxSource, request: InboxRequest) -> None:
    """`udl orch inbox --watch`: the inbox again as things happen (28.4), until Ctrl-C.

    It draws once, then looks every couple of seconds at the newest stored `orch.*` event and
    draws again when that is a new one. It reads the events udl *stored*, not the ones this
    process hears: the dispatcher, the GitHub watcher and the API's asks all publish in
    `udl serve`'s process, so a watch that only listened here would draw once and wait forever.

    A burst is one draw, and an inbox it cannot read (GitHub down, say) says why and keeps
    watching: a dashboard is no good if it stops."""
    given = request.model_dump(round_trip=True)
    started = datetime.now(UTC)  # (the poll's own window: nothing before the watch is its news)

    async def newest() -> UUID | None:
        # (`type` is a glob, so the events are filtered here: `since` keeps the scan small — the
        # events stored while the watch has been running, not the whole table.)
        listed = EventList.model_validate(
            await source.call(
                "list_events",
                {"type": _ORCH_EVENTS, "limit": 1, "since": started.isoformat()},
            )
        )
        return listed.events[0].id if listed.events else None

    async def draw() -> None:
        console.clear()
        try:
            found = Inbox.model_validate(await source.call("orch_inbox", given))
        except UDLError as e:
            console.print(f"[bold red]Error:[/] {escape(e.message)}")
            if e.hint:
                console.print(escape(e.hint), style="dim")
            console.print("[dim]Watching: it draws again when something changes.[/]")
            return
        inbox(console, found)

    said: list[str] = []  # (what the last look could not read: an outage is one line, not thirty)

    async def looked() -> tuple[UUID | None, str | None]:
        """The newest event's id, and what could not be read (None when it was read)."""
        try:
            return await newest(), None
        except UDLError as e:
            return None, e.message

    def say(problem: str | None) -> None:
        """What the look could not read, once for an outage, and after the draw: a draw clears
        the screen, so a line said before it would not be seen."""
        if problem is None:
            said.clear()
        elif not said or said[0] != problem:
            said[:] = [problem]
            console.print(f"[bold red]Error:[/] {escape(problem)}")

    loop = asyncio.get_running_loop()
    seen, problem = await looked()
    await draw()
    said.clear()  # (a draw clears the screen: whatever was said before it is not there now)
    say(problem)
    drawn_at = loop.time()
    while True:
        await asyncio.sleep(WATCH_POLL)
        found, problem = await looked()
        if found != seen or loop.time() - drawn_at >= WATCH_REFRESH:
            seen = found
            drawn_at = loop.time()
            await draw()
            said.clear()  # (and the outage that lasts across it is said again)
        say(problem)
