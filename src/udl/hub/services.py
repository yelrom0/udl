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
import re
from datetime import timedelta
from types import TracebackType
from typing import Final, Self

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
from udl.config import DBSettings, OnePasswordSettings, Settings
from udl.core.service import ServiceFactory, UDLService
from udl.db.manager import DBManager, DBRole
from udl.db.records import Lease, PluginSettings, RecordQuery
from udl.errors import DoesNotExist, NotAllowed, UDLError
from udl.hub.manager import hub_manager, workspace_connections, workspace_manager
from udl.hub.records import Workspace, WorkspaceStatus
from udl.hub.secrets import NamespacedStore
from udl.plugins.registry import APPS, PluginRegistry
from udl.plugins.secrets.base import SecretStore, open_secret_store
from udl.plugins.secrets.resolvers import ResolvingStore, open_resolvers

log = logging.getLogger(__name__)

RECHECK: Final = timedelta(seconds=5)
"""How often the hub's runtime supervisor looks at its workspaces again."""

_PASSWORD_IN_URL: Final = re.compile(r"(://[^:/@\s]+:)([^@\s]+)(@)")
"""The password part of a URL in an error message."""


def _without_passwords(text: str) -> str:
    """`text` with the passwords in any URLs in it hidden."""
    return _PASSWORD_IN_URL.sub(r"\1***\3", text)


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
        self._locks: dict[str, asyncio.Lock] = {}
        self._connected = False

    def _lock_for(self, name: str) -> asyncio.Lock:
        lock = self._locks.get(name)
        if lock is None:
            lock = self._locks[name] = asyncio.Lock()
        return lock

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
            raise DoesNotExist(f"No workspace called {name!r}")
        return found[0]

    async def get(self, name: str) -> UDLService:
        """The workspace's service, started on first use and cached. Raises DoesNotExist for an
        unknown workspace and NotAllowed when it is suspended or being deleted."""
        await self._connect()
        async with self._lock_for(name):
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
            try:
                await service.start()
            except Exception:
                with contextlib.suppress(Exception):
                    await service.close()
                raise
            self._services[name] = service
            return service

    def _workspace_config(self, workspace: Workspace) -> Settings:
        """The hub's settings as `workspace` sees them: its own databases, its own secret
        settings (1Password resolver) and only its own `[hub.workspaces.<name>]` table."""
        updates: dict[str, object] = {}
        if workspace.node_db:
            updates["db"] = self.settings.db
        else:
            connections = (
                workspace.db
                if workspace.db is not None
                else workspace_connections(self.settings.hub, workspace.name)
            )
            updates["db"] = DBSettings(connections=connections)
        own = self.settings.hub.workspaces.get(workspace.name)
        if own is not None:
            onepassword = own.onepassword
            enabled = onepassword.enabled or (
                bool(onepassword.vaults) and "enabled" not in onepassword.model_fields_set
            )
            settings_onepassword = OnePasswordSettings(
                enabled=enabled,
                vaults=list(onepassword.vaults),
                cache_ttl=onepassword.cache_ttl,
                timeout=onepassword.timeout,
            )
        else:
            settings_onepassword = OnePasswordSettings(enabled=False)
        updates["secrets"] = self.settings.secrets.model_copy(
            update={"onepassword": settings_onepassword}
        )
        updates["hub"] = self.settings.hub.model_copy(
            update={"workspaces": {workspace.name: own} if own is not None else {}}
        )
        return self.settings.model_copy(update=updates)

    def _base_store(self) -> SecretStore:
        if self._secrets is None:
            self._secrets = open_secret_store(self.settings.secrets, self.registry)
        return self._secrets

    def _store_for(self, name: str, config: Settings) -> SecretStore:
        namespaced = NamespacedStore(self._base_store(), name)
        resolvers = [
            resolver
            for resolver in open_resolvers(self.registry, config.secrets, store=namespaced)
            if resolver.enabled
        ]
        if not resolvers:
            return namespaced
        return ResolvingStore(
            namespaced,
            resolvers,
            clock=self.clock,
            cache_ttl=min(resolver.cache_ttl for resolver in resolvers),
        )

    def _build(self, workspace: Workspace) -> UDLService:
        config = self._workspace_config(workspace)
        if self._make_service is UDLService:
            service = UDLService(
                config,
                registry=self.registry,
                clock=self.clock,
                secrets=self._store_for(workspace.name, config),
                workspace=workspace.name,
            )
        else:
            service = self._make_service(config)
            service.workspace = workspace.name
            service.use_workspace_lock(workspace.name)
        return service

    async def close(self, name: str) -> None:
        """Close one workspace's service (if it is open) and forget it."""
        async with self._lock_for(name):
            service = self._services.pop(name, None)
            if service is not None:
                await service.close()

    async def close_all(self) -> None:
        """Close every workspace's service."""
        for name in sorted(set(self._services) | set(self._locks)):
            async with self._lock_for(name):
                service = self._services.pop(name, None)
                if service is None:
                    continue
                try:
                    await service.close()
                except Exception:
                    log.exception("Closing workspace %r failed", name)

    # -- the supervisor's questions -----------------------------------------------------------

    async def has_work(self, workspace: Workspace) -> bool:
        """Whether `workspace` has subscriptions, schedules or apps (so its runtime should run
        even past `[hub] max_active_runtimes`)."""
        cached = self._services.get(workspace.name)
        if cached is not None:
            return await _has_work(cached.db, self.settings, self.registry)
        db = self._manager_for(workspace)
        try:
            await db.connect()
            return await _has_work(db, self.settings, self.registry)
        finally:
            await db.close()

    def _manager_for(self, workspace: Workspace) -> DBManager:
        if workspace.node_db:
            return DBManager(
                self.settings.db,
                self.registry,
                clock=self.clock,
                role=DBRole.WORKSPACE,
            )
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
        try:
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
            try:
                await db.connect()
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
        except Exception as e:  # noqa: BLE001 - one workspace's failure must not hide the rest
            return WorkspaceRuntimeStatus(
                name=workspace.name,
                status=workspace.status,
                automations=AutomationState.STOPPED,
                error=_without_passwords(str(e)),
            )


async def _has_work(db: DBManager, settings: Settings, registry: PluginRegistry) -> bool:
    """Whether `db` holds a subscription, schedule or app setting."""
    if await db.list_records(Subscription, RecordQuery(where={"enabled": True}, limit=1)):
        return True
    if await db.list_records(Schedule, RecordQuery(where={"enabled": True}, limit=1)):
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
        self._failing: set[str] = set()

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

    def _failed(self, name: str, error: BaseException) -> None:
        if name in self._failing:
            return
        self._failing.add(name)
        if isinstance(error, UDLError):
            log.error(
                "Workspace %r failed: %s: %s",
                name,
                type(error).__name__,
                _without_passwords(str(error)),
            )
        else:
            log.error("Workspace %r failed: %s", name, error, exc_info=error)

    def _recovered(self, name: str) -> None:
        if name in self._failing:
            self._failing.discard(name)
            log.info("Workspace %r works again", name)

    async def reconcile(self) -> None:
        """Start the runtimes that should run, and stop those that should not. Each workspace is
        looked at and started on its own, side by side, so a slow or broken one never holds up
        the others; those with work start first, then idle ones by name up to the limit."""
        if not self.services.settings.automations.enabled:
            for name in list(self._runtimes):
                await self._try_stop(name)
            return
        workspaces = await self.services.workspaces()
        active = [
            workspace for workspace in workspaces if workspace.status is WorkspaceStatus.ACTIVE
        ]
        active_names = {workspace.name for workspace in active}
        idle: list[Workspace] = []

        async def retire(workspace: Workspace) -> None:
            try:
                if workspace.name in self._runtimes or workspace.name in self._tasks:
                    await self._stop_runtime(workspace.name)
                await self.services.close(workspace.name)
            except Exception as e:  # noqa: BLE001 - a broken workspace must not stop the rest
                self._failed(workspace.name, e)
            else:
                self._recovered(workspace.name)

        async def consider(workspace: Workspace) -> None:
            name = workspace.name
            if name in self._runtimes:
                self._recovered(name)
                return
            try:
                has = await self.services.has_work(workspace)
            except Exception as e:  # noqa: BLE001 - a broken workspace must not stop the rest
                self._failed(name, e)
                idle.append(workspace)
                return
            if has:
                await self._try_start(name)
            else:
                idle.append(workspace)

        async with asyncio.TaskGroup() as group:
            for workspace in workspaces:
                if workspace.name not in active_names:
                    group.create_task(retire(workspace))
            for workspace in active:
                group.create_task(consider(workspace))
        for workspace in sorted(idle, key=lambda found: found.name):
            if len(self._runtimes) >= self.max_active:
                break
            await self._try_start(workspace.name)

    async def _try_start(self, name: str) -> None:
        try:
            await self._start_runtime(name)
        except Exception as e:  # noqa: BLE001 - a broken workspace must not stop the rest
            self._failed(name, e)
        else:
            self._recovered(name)

    async def _try_stop(self, name: str) -> None:
        try:
            await self._stop_runtime(name)
        except Exception as e:  # noqa: BLE001 - a broken workspace must not stop the rest
            self._failed(name, e)
        else:
            self._recovered(name)

    async def _start_runtime(self, name: str) -> None:
        service = await self.services.get(name)
        runtime = AutomationRuntime(service)
        stop = asyncio.Event()
        failure: BaseException | None = None
        self._runtimes[name] = runtime
        self._stops[name] = stop

        async def run() -> None:
            nonlocal failure
            try:
                async with runtime:
                    await stop.wait()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - reported once by reconcile
                failure = e
                runtime.ready.set()
            finally:
                self._runtimes.pop(name, None)
                self._stops.pop(name, None)
                self._tasks.pop(name, None)

        self._tasks[name] = asyncio.create_task(run(), name=f"udl workspace {name} runtime")
        await runtime.ready.wait()
        if failure is not None:
            raise failure

    async def _stop_runtime(self, name: str) -> None:
        stop = self._stops.get(name)
        task = self._tasks.get(name)
        try:
            if stop is not None:
                stop.set()
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        finally:
            self._runtimes.pop(name, None)
            self._stops.pop(name, None)
            self._tasks.pop(name, None)

    async def _stop_all(self) -> None:
        for name in list(self._tasks):
            await self._try_stop(name)
