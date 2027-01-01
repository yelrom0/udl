"""
-------------
- common.py -
-------------

What udl's commands share: the settings udl started with and the services they run operations
on, turning udl's errors into a message and an exit code (0 all OK, 1 something failed, 2 a usage
error), and showing responses (rendered for people, or as JSON with --json)
"""

from __future__ import annotations

# System Imports
import asyncio
import json
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal, NoReturn, Protocol, Self, overload

# Package Imports
import typer
from pydantic import BaseModel, JsonValue, ValidationError
from rich.console import Console
from rich.markup import escape

# Local Imports
from udl.config import Settings
from udl.core.operations import Caller, current_caller, current_workspace, operations
from udl.core.service import ServiceFactory, UDLService
from udl.core.urls import URL
from udl.errors import ConfigError, UDLError
from udl.hub.config import not_a_hub
from udl.people.principals import OWNER, Principal, current_principal

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pydantic import BaseModel

    from udl.core.models import (
        BrowserList,
        ChainFile,
        ChainReport,
        ChainSuggestions,
        ChainTestRequest,
        ConfigInfo,
        DatabaseList,
        Deleted,
        DownloadBatch,
        DownloadList,
        DownloadRequest,
        ForgetBrowserRequest,
        GetConfigRequest,
        ImportChainsRequest,
        ImportedChains,
        JobEvent,
        JobInfo,
        JobRequest,
        ListBrowsersRequest,
        ListDatabasesRequest,
        ListPluginsRequest,
        PairBrowserInfo,
        PairBrowserRequest,
        PluginList,
        PluginSettingsInfo,
        PluginSettingsRequest,
        ProbeReport,
        ProbeRequest,
        SetChainRequest,
        SetPluginSettingsRequest,
        SetStrategyRequest,
        SiteInfo,
        SiteList,
        SiteRequest,
        SuggestChainRequest,
        SyncDatabasesRequest,
        SyncReport,
    )
    from udl.db.models import DownloadQuery, SiteQuery, Strategy
    from udl.fetch.cookies import ImportedCookies
    from udl.fetch.models import FetchBatchInfo, FetchRequest, ImportCookiesRequest
    from udl.hub.operations import HubOperations
    from udl.integrations.models import ConnectAccountRequest, Connection
    from udl.interfaces.remote import RemoteHubOperations

EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130  # (128 + SIGINT, as shells report a command stopped by Ctrl-C)

JsonOption = Annotated[bool, typer.Option("--json", help="Print the result as JSON.")]


@dataclass(frozen=True)
class Runtime:
    """What the commands run with (the udl group's ctx.obj)."""

    settings: Settings
    make_service: ServiceFactory
    verbosity: int  # -q: -1, -v: 1, -vv: 2...
    workspace: str | None = None  # --workspace / $UDL_WORKSPACE (on a hub; default: default)
    hub: str | None = None  # --hub / $UDL_HUB (a logged-in hub; None: this udl)
    hub_explicit: bool = False  # --hub / $UDL_HUB was given (not only [cli] hub)

    @classmethod
    def of(cls, ctx: typer.Context) -> Self:
        runtime = ctx.find_object(cls)
        if runtime is None:
            raise RuntimeError("udl's commands run in the udl command group")
        return runtime


# ---------------------------------------------------------------------------------------------
# Which command runs which operation (the parity test checks every operation has one)
# ---------------------------------------------------------------------------------------------

_operations: dict[Callable[..., Any], str] = {}


def runs[F: Callable[..., Any]](name: str) -> Callable[[F], F]:
    """Mark a command as the one that runs the operation called `name`."""
    if name not in operations():
        raise ValueError(f"There is no operation called {name!r}")

    def marked(command: F) -> F:
        mark(command, name)
        return command

    return marked


def mark(command: Callable[..., Any], name: str) -> None:
    """Mark `command` as the one that runs the operation called `name` (udl's own, through
    runs(), or a plugin's: udl.interfaces.adapters makes their commands)."""
    _operations[command] = name


def operation_of(command: Callable[..., Any]) -> str | None:
    """The operation `command` runs, if it runs one."""
    return _operations.get(command)


# ---------------------------------------------------------------------------------------------
# Running operations
# ---------------------------------------------------------------------------------------------


def parse[M: BaseModel](model: type[M], /, **fields: object) -> M:
    """The request that `fields` (the command's arguments) make; a usage error says what is
    wrong with them.

    `model` is positional-only: a request's own field is given as a keyword, and one named `model`
    (a chat's, an agent's) would otherwise take its place — `udl orch agents set --model …` died
    with "parse() got multiple values for argument 'model'" (8.2)."""
    try:
        return model.model_validate(fields)
    except ValidationError as e:
        usage_error(problems(e))


def key_values(pairs: list[str], option: str = "'-O' / '--option'") -> dict[str, JsonValue]:
    """KEY=VALUE pairs (an option's, repeated) as values; a VALUE that is JSON is read as JSON,
    else as text."""
    values: dict[str, JsonValue] = {}
    for pair in pairs:
        key, equals, value = pair.partition("=")
        if not key or not equals:
            raise typer.BadParameter(f"{pair!r} is not KEY=VALUE", param_hint=option)
        try:
            values[key] = json.loads(value)
        except json.JSONDecodeError:
            values[key] = value
    return values


def parse_url(text: str) -> URL:
    """A URL argument; a usage error when it is not an http(s) URL."""
    try:
        return URL.parse(text)
    except ValueError as e:
        usage_error(str(e))


def usage_error(message: str) -> NoReturn:
    """Say what is wrong with the command's arguments, and exit with 2."""
    show_error(stderr(), message, "See the command's --help.")
    raise typer.Exit(EXIT_USAGE)


def problems(error: ValidationError) -> str:
    """A ValidationError, in a line."""
    return "; ".join(
        f"{'.'.join(map(str, problem['loc'])) or 'input'}: {problem['msg']}"
        for problem in error.errors()
    )


class CLIService(Protocol):
    """The operations the CLI calls on a service, local or remote."""

    def call(
        self, name: str, request: BaseModel | Mapping[str, object]
    ) -> Awaitable[BaseModel]: ...
    def cancel_download(self, request: JobRequest) -> Awaitable[DownloadList]: ...
    def connect_account(self, request: ConnectAccountRequest) -> Awaitable[Connection]: ...
    def delete_site(self, request: SiteRequest) -> Awaitable[Deleted]: ...
    def download(
        self,
        request: DownloadRequest,
        *,
        on_event: Callable[[JobEvent], Awaitable[None]] | None = None,
    ) -> Awaitable[DownloadBatch]: ...
    def export_chain(self, request: SiteRequest) -> Awaitable[ChainFile]: ...
    def fetch_pages(self, request: FetchRequest) -> Awaitable[FetchBatchInfo]: ...
    def forget_browser(self, request: ForgetBrowserRequest) -> Awaitable[Deleted]: ...
    def get_config(self, request: GetConfigRequest) -> Awaitable[ConfigInfo]: ...
    def get_download(self, request: JobRequest) -> Awaitable[JobInfo]: ...
    def get_plugin_settings(
        self, request: PluginSettingsRequest
    ) -> Awaitable[PluginSettingsInfo]: ...
    def get_site(self, request: SiteRequest) -> Awaitable[SiteInfo]: ...
    def import_chains(self, request: ImportChainsRequest) -> Awaitable[ImportedChains]: ...
    def import_cookies(self, request: ImportCookiesRequest) -> Awaitable[ImportedCookies]: ...
    def list_browsers(self, request: ListBrowsersRequest) -> Awaitable[BrowserList]: ...
    def list_databases(self, request: ListDatabasesRequest) -> Awaitable[DatabaseList]: ...
    def list_downloads(self, request: DownloadQuery) -> Awaitable[DownloadList]: ...
    def list_plugins(self, request: ListPluginsRequest) -> Awaitable[PluginList]: ...
    def list_sites(self, request: SiteQuery) -> Awaitable[SiteList]: ...
    def pair_browser(self, request: PairBrowserRequest) -> Awaitable[PairBrowserInfo]: ...
    def probe(self, request: ProbeRequest) -> Awaitable[ProbeReport]: ...
    def set_plugin_settings(
        self, request: SetPluginSettingsRequest
    ) -> Awaitable[PluginSettingsInfo]: ...
    def set_site_chain(self, request: SetChainRequest) -> Awaitable[Strategy]: ...
    def set_site_strategy(self, request: SetStrategyRequest) -> Awaitable[Strategy]: ...
    def suggest_chain(self, request: SuggestChainRequest) -> Awaitable[ChainSuggestions]: ...
    def sync_databases(self, request: SyncDatabasesRequest) -> Awaitable[SyncReport]: ...
    def test_chain(self, request: ChainTestRequest) -> Awaitable[ChainReport]: ...


@overload
def run[T](
    ctx: typer.Context,
    work: Callable[[UDLService], Awaitable[T]],
    *,
    settings: Settings | None = None,
    node: bool = False,
    local: Literal[True],
) -> T: ...


@overload
def run[T](
    ctx: typer.Context,
    work: Callable[[CLIService], Awaitable[T]],
    *,
    settings: Settings | None = None,
    node: bool = False,
    local: Literal[False] = False,
) -> T: ...


def run[T](
    ctx: typer.Context,
    work: Callable[..., Awaitable[T]],
    *,
    settings: Settings | None = None,
    node: bool = False,
    local: bool = False,
) -> T:
    """Run `work` on a service (with `settings`, else udl's), started and closed around it.

    On a hub, the service is the workspace's (`--workspace`/`$UDL_WORKSPACE`, else `default`),
    unless `node` asks for the hub's own service (as `udl hub init` does).

    Ctrl-C closes the service, which cancels (and saves) the downloads it runs, and exits with
    130. A UDLError is shown and exits with 1, or 2 when it is the config's fault.
    """
    runtime = Runtime.of(ctx)
    chosen = settings or runtime.settings

    async def main() -> T:
        current_caller.set(Caller.CLI)  # (for this run's context only)
        if runtime.hub is not None and not local:
            from udl.interfaces.remote import open_remote

            async with open_remote(
                chosen, runtime.make_service, runtime.hub, runtime.workspace
            ) as remote:
                called = current_workspace.set(remote.workspace or "default")
                try:
                    return await work(remote)
                finally:
                    current_workspace.reset(called)
        if not chosen.hub.enabled and runtime.workspace not in (None, "default"):
            error = not_a_hub(runtime.workspace)
            raise ConfigError(
                error.message,
                hint="A standalone udl has only the default workspace; leave --workspace out.",
            )
        workspace = "default" if node else (runtime.workspace or "default")
        principal = current_principal.set(
            Principal(
                kind=OWNER.kind,
                name=OWNER.name,
                workspace=workspace if chosen.hub.enabled else None,
                via=Caller.CLI,
            )
        )
        try:
            if chosen.hub.enabled and not node:
                from udl.hub.services import WorkspaceServices

                called = current_workspace.set(workspace)
                try:
                    # (Never started: only its registry and clock are borrowed for the hub's
                    # workspace services.)
                    node_service = runtime.make_service(chosen)
                    services = WorkspaceServices(
                        chosen,
                        registry=node_service.registry,
                        clock=node_service.clock,
                        make_service=runtime.make_service,
                    )
                    async with services:
                        # (A renamed workspace is found by its old name.)
                        name = await services.current_name(workspace)
                        current_workspace.set(name)
                        current_principal.set(
                            Principal(
                                kind=OWNER.kind, name=OWNER.name, workspace=name, via=Caller.CLI
                            )
                        )
                        service = await services.get(name)
                        return await work(service)
                finally:
                    current_workspace.reset(called)
            called = current_workspace.set(workspace)
            try:
                async with runtime.make_service(chosen) as service:
                    return await work(service)
            finally:
                current_workspace.reset(called)
        finally:
            current_principal.reset(principal)

    return run_async(main())


@overload
def run_hub[T](
    ctx: typer.Context,
    work: Callable[[HubOperations], Awaitable[T]],
) -> T: ...


@overload
def run_hub[T](
    ctx: typer.Context,
    work: Callable[[RemoteHubOperations], Awaitable[T]],
) -> T: ...


def run_hub[T](
    ctx: typer.Context,
    work: Callable[..., Awaitable[T]],
) -> T:
    """Run `work` on the hub's workspace operations (a hub's own service, not a workspace's)."""
    runtime = Runtime.of(ctx)
    chosen = runtime.settings

    async def main() -> T:
        current_caller.set(Caller.CLI)
        if runtime.hub is not None:
            from udl.interfaces.remote import open_remote

            async with open_remote(
                chosen, runtime.make_service, runtime.hub, runtime.workspace
            ) as remote:
                return await work(remote.hub_operations)
        principal = current_principal.set(
            Principal(kind=OWNER.kind, name=OWNER.name, via=Caller.CLI)
        )
        try:
            if not chosen.hub.enabled:
                raise ConfigError(
                    "This udl isn't a hub",
                    hint="Add [hub] enabled = true and its database to the config to use "
                    "workspaces.",
                )
            from udl.hub.operations import HubOperations
            from udl.hub.services import WorkspaceServices

            node_service = runtime.make_service(chosen)  # (never started: its registry is borrowed)
            services = WorkspaceServices(
                chosen,
                registry=node_service.registry,
                clock=node_service.clock,
                make_service=runtime.make_service,
            )
            async with services:
                return await work(HubOperations(services))
        finally:
            current_principal.reset(principal)

    return run_async(main())


def run_async[T](work: Coroutine[Any, Any, T]) -> T:
    """Run `work` (see run(), which runs it on a service)."""
    try:
        return asyncio.run(work)
    except KeyboardInterrupt:
        stderr().print("Cancelled.")
        raise typer.Exit(EXIT_INTERRUPTED) from None
    except ConfigError as e:
        fail(e, EXIT_USAGE)
    except UDLError as e:
        fail(e)


def fail(error: UDLError, code: int = EXIT_FAILED) -> NoReturn:
    """Show `error` (and what to do about it), and exit with `code`."""
    show_error(stderr(), error.message, error.hint)
    raise typer.Exit(code)


def show_error(console: Console, message: str, hint: str | None = None) -> None:
    console.print(f"[bold red]Error:[/] {escape(message)}")
    if hint:
        console.print(escape(hint), style="dim")


# ---------------------------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------------------------


def stdout() -> Console:
    """Where results go (stdout, so they can be piped)."""
    return Console()


def stderr() -> Console:
    """Where progress, errors and logs go."""
    return Console(stderr=True)


def show[R: BaseModel](response: R, as_json: bool, render: Callable[[Console, R], None]) -> None:
    """Print a response: as JSON, or rendered by `render`."""
    if as_json:
        typer.echo(response.model_dump_json(indent=2))
    else:
        render(stdout(), response)
