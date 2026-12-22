"""
---------------
- services.py -
---------------

Workspaces' services and runtimes on a hub. `WorkspaceServices` builds each workspace's
UDLService on first use (from the hub's Settings, with `db` replaced by the workspace's
connections, explicit or from the `workspace_db` template) and keeps it; `close(name)` and
`close_all()` close them. `WorkspaceRuntimes` runs the automations of each active workspace
under that workspace's own lease while `udl serve` runs on a hub: every active workspace gets a
runtime (up to `[hub] max_active_runtimes` for workspaces with no subscriptions, schedules or
apps, which then start only when one appears), and suspending a workspace stops only its
runtime. `statuses()` (and `workspace_statuses()` for a CLI status) report each workspace's
runtime separately.
"""

# System Imports
import asyncio
import contextlib
import logging
from datetime import timedelta
from types import TracebackType
from typing import TYPE_CHECKING, Final, Self

# Local Imports
from udl.automations.runtime import (
    LEASE,
    AutomationRuntime,
    AutomationState,
    WorkspaceRuntimeStatus,
    automations_state,
)
from udl.automations.schedules import Schedule
from udl.automations.subscriptions import Subscription
from udl.clock import Clock, SystemClock, pause
from udl.config import DBSettings, Settings
from udl.core.service import ServiceFactory, UDLService
from udl.db.manager import DBManager, DBRole
from udl.db.records import Lease, PluginSettings, RecordQuery
from udl.errors import DoesNotExist, NotAllowed
from udl.hub.manager import hub_manager, workspace_connections, workspace_manager
from udl.hub.records import Workspace, WorkspaceStatus
from udl.plugins.registry import APPS, PluginRegistry
from udl.plugins.secrets.base import SecretStore

if TYPE_CHECKING:
    pass

log = logging.getLogger(__name__)

RECHECK: Final = timedelta(seconds=5)
"""How often the hub's runtime supervisor looks at its workspaces again."""


class WorkspaceServices:
    """The services of a hub's workspaces, each built once on first use and cached."""

    def __init__(
        self,
        settings: Settings,
        registry: PluginRegistry | None = None,
        clock: Clock | None = None,
        make_service: ServiceFactory = UDLService,
        *,
        hub: DBManager | None = None,
        secrets: SecretStore | None = None,
    ) -> None:
        self.settings = settings
        self.clock: Clock = clock or SystemClock()
        if registry is None:
            registry = PluginRegistry.discover(settings.plugin_dirs)
        self.registry = registry
        self._make_service = make_service
        self._secrets = secrets
        self._owns_hub = hub is None
        self._hub = (
            hub if hub is not None else hub_manager(settings.hub, registry, clock=self.clock)
        )
        self._services: dict[str, UDLService] = {}
        self._lock = asyncio.Lock()
        self._connected = False

    @property
    def hub(self) -> DBManager:
        """The hub's own databases (Workspace records and the other HUB kinds)."""
        return self._hub

    async def __aenter__(self) -> Self:
        await self._connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close_all()
        if self._owns_hub:
            await self._hub.close()
        self._connected = False

    async def _connect(self) -> None:
        if not self._connected:
            await self._hub.connect()
            self._connected = True

    async def workspaces(self) -> list[Workspace]:
        """Every workspace of the hub, by name."""
        await self._connect()
        found = await self._hub.list_records(Workspace, RecordQuery())
        return sorted(found, key=lambda workspace: workspace.name)

    async def _workspace(self, name: str) -> Workspace:
        found = await self._hub.list_records(Workspace, RecordQuery(where={"name": name}, limit=1))
        if not found:
            raise DoesNotExist(
                f"No workspace called {name!r}",
                hint="`udl workspaces` lists them.",
            )
        return found[0]

    async def get(self, name: str) -> UDLService:
        """The workspace's service, started on first use and cached. Raises DoesNotExist for an
        unknown workspace and NotAllowed when it is suspended or being deleted."""
        await self._connect()
        async with self._lock:
            workspace = await self._workspace(name)
            if workspace.status is WorkspaceStatus.SUSPENDED:
                raise NotAllowed(
                    f"The workspace {name!r} is suspended",
                    hint="Resume the workspace to use it.",
                )
            if workspace.status is WorkspaceStatus.DELETING:
                raise NotAllowed(
                    f"The workspace {name!r} is being deleted",
                    hint="It cannot be used while it is being deleted.",
                )
            cached = self._services.get(name)
            if cached is not None:
                return cached
            service = self._build(workspace)
            await service.start()
            self._services[name] = service
            return service

    def _build(self, workspace: Workspace) -> UDLService:
        connections = (
            workspace.db
            if workspace.db is not None
            else workspace_connections(self.settings.hub, workspace.name)
        )
        config = self.settings.model_copy(update={"db": DBSettings(connections=connections)})
        if self._make_service is UDLService:
            service = UDLService(
                config,
                registry=self.registry,
                clock=self.clock,
                secrets=self._secrets,
                workspace=workspace.name,
            )
        else:
            service = self._make_service(config)
            service.workspace = workspace.name
        return service

    async def close(self, name: str) -> None:
        """Close one workspace's service (if it is open) and forget it."""
        async with self._lock:
            service = self._services.pop(name, None)
        if service is not None:
            await service.close()

    async def close_all(self) -> None:
        """Close every workspace's service."""
        async with self._lock:
            services = list(self._services.values())
            self._services.clear()
        for service in services:
            with contextlib.suppress(Exception):
                await service.close()

    # -- the supervisor's questions -----------------------------------------------------------

    async def has_work(self, workspace: Workspace) -> bool:
        """Whether `workspace` has subscriptions, schedules or apps (so its runtime should run
        even past `[hub] max_active_runtimes`)."""
        cached = self._services.get(workspace.name)
        if cached is not None:
            return await _has_work(cached.db, self.settings, self.registry)
        db = self._manager_for(workspace)
        await db.connect()
        try:
            return await _has_work(db, self.settings, self.registry)
        except Exception as e:  # noqa: BLE001 - a broken workspace is reported, not fatal
            log.warning("Could not read workspace %r: %s", workspace.name, e)
            return False
        finally:
            await db.close()

    def _manager_for(self, workspace: Workspace) -> DBManager:
        if workspace.db is not None:
            return DBManager(
                DBSettings(connections=workspace.db),
                self.registry,
                clock=self.clock,
                role=DBRole.WORKSPACE,
            )
        return workspace_manager(self.settings.hub, workspace.name, self.registry, clock=self.clock)

    async def statuses(self) -> list[WorkspaceRuntimeStatus]:
        """Each workspace's runtime, separately (read from each workspace's database)."""
        await self._connect()
        workspaces = sorted(
            await self._hub.list_records(Workspace, RecordQuery()),
            key=lambda workspace: workspace.name,
        )
        return [await self._status(workspace) for workspace in workspaces]

    async def _status(self, workspace: Workspace) -> WorkspaceRuntimeStatus:
        if not self.settings.automations.enabled:
            return WorkspaceRuntimeStatus(
                name=workspace.name,
                status=workspace.status,
                automations=AutomationState.DISABLED,
            )
        if workspace.status is not WorkspaceStatus.ACTIVE:
            return WorkspaceRuntimeStatus(
                name=workspace.name,
                status=workspace.status,
                automations=AutomationState.STOPPED,
            )
        service = self._services.get(workspace.name)
        if service is not None:
            state, lease = await automations_state(service)
            runtime = service.runtime
            return WorkspaceRuntimeStatus(
                name=workspace.name,
                status=workspace.status,
                automations=state,
                holder=lease.holder if lease is not None else None,
                lease_expires_at=lease.expires_at if lease is not None else None,
                here=runtime.holder if runtime is not None else None,
            )
        db = self._manager_for(workspace)
        await db.connect()
        try:
            found = await db.list_records(Lease, RecordQuery(where={"name": LEASE}, limit=1))
        finally:
            await db.close()
        lease = found[0] if found else None
        now = self.clock.now()
        state = (
            AutomationState.ELSEWHERE
            if lease is not None and lease.expires_at > now
            else AutomationState.STOPPED
        )
        return WorkspaceRuntimeStatus(
            name=workspace.name,
            status=workspace.status,
            automations=state,
            holder=lease.holder if lease is not None else None,
            lease_expires_at=lease.expires_at if lease is not None else None,
        )


async def _has_work(db: DBManager, settings: Settings, registry: PluginRegistry) -> bool:
    """Whether `db` holds a subscription, schedule or app setting."""
    if await db.list_records(Subscription, RecordQuery(limit=1)):
        return True
    if await db.list_records(Schedule, RecordQuery(limit=1)):
        return True
    if settings.apps:
        return True
    app_names = {info.name for info in registry.plugins(APPS)}
    if app_names:
        stored = await db.list_records(PluginSettings, RecordQuery())
        if any(record.plugin in app_names for record in stored):
            return True
    return False


async def workspace_statuses(
    settings: Settings, registry: PluginRegistry, clock: Clock
) -> list[WorkspaceRuntimeStatus]:
    """Each workspace's runtime status, for a command outside `udl serve` (e.g. `udl status`)."""
    services = WorkspaceServices(settings, registry, clock=clock)
    try:
        return await services.statuses()
    finally:
        await services.hub.close()


class WorkspaceRuntimes:
    """Runs the automations of each active workspace under that workspace's own lease (while
    `udl serve` runs on a hub). Suspended workspaces' runtimes are stopped; past
    `[hub] max_active_runtimes`, a workspace with no work gets a runtime only when it has one."""

    def __init__(
        self,
        services: WorkspaceServices,
        *,
        max_active: int | None = None,
        recheck: timedelta = RECHECK,
    ) -> None:
        self.services = services
        self.max_active = (
            max_active if max_active is not None else services.settings.hub.max_active_runtimes
        )
        self.recheck = recheck
        self._runtimes: dict[str, AutomationRuntime] = {}
        self._stops: dict[str, asyncio.Event] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()

    @property
    def runtimes(self) -> dict[str, AutomationRuntime]:
        """The runtimes currently running, by workspace name."""
        return dict(self._runtimes)

    def runtime(self, name: str) -> AutomationRuntime | None:
        """The runtime of workspace `name`, if it has one."""
        return self._runtimes.get(name)

    async def __aenter__(self) -> Self:
        self._stop.clear()
        self._ready.clear()
        self._task = asyncio.create_task(self.serve(self._stop), name="udl hub runtimes")
        await self._ready.wait()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._stop.set()
        if self._task is not None:
            await self._task
            self._task = None

    async def statuses(self) -> list[WorkspaceRuntimeStatus]:
        """Each workspace's runtime, separately."""
        return await self.services.statuses()

    async def serve(self, stop: asyncio.Event) -> None:
        """Reconcile the workspaces' runtimes until `stop` is set."""
        try:
            while not stop.is_set():
                try:
                    await self.reconcile()
                except Exception:
                    log.exception("Reconciling the hub's workspace runtimes failed")
                finally:
                    self._ready.set()
                await pause(self.services.clock, self.recheck, stop)
        finally:
            self._ready.set()
            await self._stop_all()

    async def reconcile(self) -> None:
        """Start the runtimes that should run, and stop those that should not."""
        if not self.services.settings.automations.enabled:
            for name in list(self._runtimes):
                await self._stop_runtime(name)
            return
        workspaces = await self.services.workspaces()
        active = [
            workspace for workspace in workspaces if workspace.status is WorkspaceStatus.ACTIVE
        ]
        active_names = {workspace.name for workspace in active}
        for name in list(self._runtimes):
            if name not in active_names:
                await self._stop_runtime(name)
        work: set[str] = set()
        for workspace in active:
            if workspace.name in self._runtimes:
                continue
            if await self.services.has_work(workspace):
                work.add(workspace.name)
        desired: set[str] = set(work) | (set(self._runtimes) & active_names)
        for workspace in sorted(active, key=lambda found: found.name):
            if len(desired) >= self.max_active:
                break
            desired.add(workspace.name)
        for name in sorted(desired):
            if name not in self._runtimes:
                await self._start_runtime(name)

    async def _start_runtime(self, name: str) -> None:
        service = await self.services.get(name)
        runtime = AutomationRuntime(service)
        stop = asyncio.Event()
        started = asyncio.Event()
        self._runtimes[name] = runtime
        self._stops[name] = stop

        async def run() -> None:
            try:
                async with runtime:
                    started.set()
                    await stop.wait()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("The runtime of workspace %r failed", name)
                runtime.ready.set()
                started.set()
            finally:
                self._runtimes.pop(name, None)
                self._stops.pop(name, None)
                self._tasks.pop(name, None)

        self._tasks[name] = asyncio.create_task(run(), name=f"udl workspace {name} runtime")
        await runtime.ready.wait()

    async def _stop_runtime(self, name: str) -> None:
        stop = self._stops.get(name)
        task = self._tasks.get(name)
        if stop is not None:
            stop.set()
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._runtimes.pop(name, None)
        self._stops.pop(name, None)
        self._tasks.pop(name, None)

    async def _stop_all(self) -> None:
        for name in list(self._tasks):
            await self._stop_runtime(name)


# (A descriptive alias for callers that name the supervisor by what it does.)
WorkspaceRuntimeSupervisor = WorkspaceRuntimes
