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
runtime. `status_report()` reports each
workspace's runtime separately, and what is wrong with the hub's own database.
"""

# System Imports
import asyncio
import contextlib
import logging
import re
import traceback
from collections import defaultdict
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Final, Self
from uuid import UUID

# Package Imports
# Local Imports
from udl.audit.writer import AuditState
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
from udl.db.changes import HUB_WORKSPACE, ChangeFeed
from udl.db.manager import DBManager, DBRole
from udl.db.records import Lease, PluginSettings, RecordQuery
from udl.errors import ConfigError, NotAllowed, UDLError
from udl.hub.manager import connections_for, hub_manager, workspace_manager
from udl.hub.names import current_name
from udl.hub.records import WORKSPACE_NAME_PATTERN, Workspace, WorkspaceStatus, workspace_not_found
from udl.hub.secrets import NamespacedStore
from udl.people.notices import prune_access_notices
from udl.plugins.apps.base import AppPlugin, AppRecords
from udl.plugins.registry import APPS, PluginRegistry
from udl.plugins.secrets.base import LazySecretStore, SecretRef, SecretStore, open_secret_store
from udl.plugins.secrets.resolvers import ResolvingStore, resolving_store

log = logging.getLogger(__name__)

RECHECK: Final = timedelta(seconds=5)
"""How often the hub's runtime supervisor looks at its workspaces again."""
CLEANUP: Final = timedelta(hours=1)
"""How often the hub's runtime supervisor removes the hub's records that have gone by age."""
IDLE_RECHECK: Final = timedelta(seconds=30)
"""How often a workspace past `max_active_runtimes` is asked again whether it has work."""
WORKSPACE_TIMEOUT: Final = timedelta(seconds=15)
"""How long one workspace may take in a reconcile pass or a status read."""
STOP_GRACE: Final = timedelta(seconds=5)
"""How long a stopping supervisor waits for a reconcile pass before cancelling it."""

_PASSWORD_IN_URL: Final = re.compile(r"(://[^:/@\s]*:)([^\s]+)(@[^@\s/]+)")
"""The password part of a URL in an error message (through the last @ before the host)."""


def without_passwords(text: str) -> str:
    """`text` with the passwords in any URLs in it hidden."""
    return _PASSWORD_IN_URL.sub(r"\1***\3", text)


def _seconds(timeout: timedelta | float) -> float:
    """`timeout` as seconds (a timedelta or a number, for tests)."""
    return timeout.total_seconds() if isinstance(timeout, timedelta) else float(timeout)


def workspace_profile_dir(profile_dir: Path, workspace: str) -> Path:
    """The browser profile folder of one workspace: its own folder under the node's workspaces
    folder, beside the node's profile folder (so two workspaces never share cookies)."""
    return profile_dir.parent / "workspaces" / workspace / profile_dir.name


class _CleanTraceback(logging.Filter):
    """Hide passwords in the formatted traceback of a log record (the error's message and
    the source line it came from)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info is not None and record.exc_info[0] is not None:
            record.exc_text = without_passwords(
                "".join(traceback.format_exception(*record.exc_info))
            )
        return True


log.addFilter(_CleanTraceback())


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
        workspace_timeout: timedelta | float = WORKSPACE_TIMEOUT,
        callback_url: str | None = None,
    ) -> None:
        self.settings = settings
        self.clock: Clock = clock or SystemClock()
        self.callback_url = callback_url
        """The OAuth callback URL every workspace service gets when this hub serves HTTP
        (`udl serve`); None keeps each service's own listener (the CLI on a hub's machine)."""
        self._pending_authorizations: dict[str, tuple[str, datetime]] = {}
        """Which workspace started each OAuth authorization, by its one-time state."""
        self.workspace_timeout = workspace_timeout
        if registry is None:
            registry = PluginRegistry.discover(settings.plugin_dirs)
        self.registry = registry
        self._make_service = make_service
        if isinstance(secrets, ResolvingStore):
            raise ConfigError(
                "WorkspaceServices cannot use a ResolvingStore as its secret store",
                hint="Pass the hub's base store; each workspace wraps it with its own resolvers.",
            )
        self._secrets = secrets
        self._owns_hub = hub is None
        self._hub = (
            hub if hub is not None else hub_manager(settings.hub, registry, clock=self.clock)
        )
        self._services: dict[str, UDLService] = {}
        self.changes = ChangeFeed()
        """The shared change notices of every workspace this hub serves."""
        self._hub.share_changes(self.changes, HUB_WORKSPACE)
        self._workspace_ids: dict[str, UUID] = {}
        """The Workspace record id each cached service was built for (a delete and create of
        the same name by another process makes a cached service stale)."""
        self._locks: dict[str, asyncio.Lock] = {}
        self.renaming = asyncio.Lock()
        """Held while a workspace is renamed: one at a time."""
        self._connected = False
        self.audit_state = AuditState()
        self.audit_state.switch_db = self._hub
        self._checkpoint_stop = asyncio.Event()
        self._checkpoint_task: asyncio.Task[None] | None = None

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
            from udl.audit.writer import sync_audit_config

            await sync_audit_config(
                self._hub,
                "hub",
                clock=self.clock,
                audit=self.settings.audit,
                state=self.audit_state,
                key_store=self._base_store(),
                keys_db=self._hub,
            )
            await self.start_checkpoint_loop()
            self._connected = True

    async def start_checkpoint_loop(self) -> None:
        """Start the hub log's hourly checkpoint task, when the audit log is on (so nothing
        runs while the log is off)."""
        from udl.audit.writer import checkpoint_loop

        if self._checkpoint_task is not None:
            return
        if not self.audit_state.last_enabled:
            return
        self._checkpoint_stop.clear()
        self._checkpoint_task = asyncio.create_task(
            checkpoint_loop(
                self._hub,
                "hub",
                self._base_store(),
                self.clock,
                self._checkpoint_stop,
                state=self.audit_state,
                audit=self.settings.audit,
                keys_db=self._hub,
            )
        )

    async def workspaces(self) -> list[Workspace]:
        """Every workspace of the hub, by name."""
        await self._connect()
        found = await self._hub.list_records(Workspace, RecordQuery())
        return sorted(found, key=lambda workspace: workspace.name)

    async def clean_up(self, *, now: datetime | None = None) -> None:
        """Remove the hub's own records that have gone by age."""
        await self._connect()
        moment = now if now is not None else self.clock.now()
        await prune_access_notices(self._hub, now=moment)

    async def _workspace(self, name: str) -> Workspace:
        if re.fullmatch(WORKSPACE_NAME_PATTERN, name) is None:
            raise workspace_not_found(name)
        found = await self._hub.list_records(Workspace, RecordQuery(where={"name": name}, limit=1))
        if not found:
            raise workspace_not_found(name)
        return found[0]

    async def current_name(self, name: str) -> str:
        """What the workspace once called `name` is called now: a renamed workspace's old names
        still lead to it."""
        return await current_name(self._hub, name)

    def cached(self, name: str) -> UDLService | None:
        """The workspace's already-running service, without starting one."""
        return self._services.get(name)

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
                if self._workspace_ids.get(name) == workspace.id:
                    return cached
                self._services.pop(name, None)
                self._workspace_ids.pop(name, None)
                await cached.close()
            for other, workspace_id in list(self._workspace_ids.items()):
                if workspace_id == workspace.id and other != name:
                    # (Another udl renamed it: the service under its old name holds its lock.)
                    await self.close(other)
            service = self._build(workspace)
            try:
                await service.start()
            except BaseException:
                with contextlib.suppress(Exception):
                    await service.close()
                raise
            self._services[name] = service
            self._workspace_ids[name] = workspace.id
            return service

    def _workspace_config(self, workspace: Workspace) -> Settings:
        """The hub's settings as `workspace` sees them: its own databases, its own secret
        settings (1Password resolver) and only its own `[hub.workspaces.<name>]` table (the one
        under its latest name, when it was renamed)."""
        updates: dict[str, object] = {}
        if workspace.node_db:
            updates["db"] = self.settings.db
        else:
            connections = connections_for(self.settings, workspace)
            updates["db"] = DBSettings(connections=connections)
        tables = self.settings.hub.workspaces
        names = (workspace.name, *reversed(workspace.former_names))
        own = next((tables[name] for name in names if name in tables), None)
        if own is not None and "onepassword" in own.model_fields_set:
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
            updates["secrets"] = self.settings.secrets.model_copy(
                update={"onepassword": settings_onepassword}
            )
        elif not workspace.node_db:
            updates["secrets"] = self.settings.secrets.model_copy(
                update={"onepassword": OnePasswordSettings(enabled=False)}
            )
        updates["hub"] = self.settings.hub.model_copy(
            update={"workspaces": {workspace.name: own} if own is not None else {}}
        )
        if not workspace.node_db:
            updates["browser"] = self.settings.browser.model_copy(
                update={
                    "profile_dir": workspace_profile_dir(
                        self.settings.browser.profile_dir, workspace.stored_as
                    )
                }
            )
        return self.settings.model_copy(update=updates)

    def base_store(self) -> SecretStore:
        """The hub's own secret store, where the audit signing key is kept."""
        return self._base_store()

    def _base_store(self) -> SecretStore:
        if self._secrets is None:
            self._secrets = LazySecretStore(
                lambda: open_secret_store(self.settings.secrets, self.registry),
                self.settings.secrets,
            )
        return self._secrets

    def _open_workspace_store(
        self, name: str, config: Settings, *, node_db: bool = False
    ) -> SecretStore:
        namespaced = NamespacedStore(self._base_store(), name, node_db=node_db)
        return resolving_store(namespaced, config.secrets, self.registry, clock=self.clock)

    def _store_for(self, name: str, config: Settings, *, node_db: bool = False) -> SecretStore:
        if self._secrets is not None and not isinstance(self._secrets, LazySecretStore):
            return self._open_workspace_store(name, config, node_db=node_db)
        return LazySecretStore(
            lambda: self._open_workspace_store(name, config, node_db=node_db),
            self.settings.secrets,
        )

    def _build(self, workspace: Workspace) -> UDLService:
        """Build the workspace's service. A custom `make_service` factory gets the workspace's
        Settings only and brings its own registry, clock and secret store (tests and fakes);
        the default UDLService is given the hub's."""
        config = self._workspace_config(workspace)
        if self.changes.is_closed:
            self.changes = ChangeFeed()
        if self._make_service is UDLService:
            service = UDLService(
                config,
                registry=self.registry,
                clock=self.clock,
                secrets=self._store_for(workspace.stored_as, config, node_db=workspace.node_db),
                workspace=workspace.name,
                workspace_id=str(workspace.id),
                workspace_lock=not workspace.node_db,
                hub_db=self._hub,
                audit_key_store=self._base_store(),
                audit_keys_db=self._hub,
            )
        else:
            service = self._make_service(config)
            service.workspace = workspace.name
            service.workspace_id = str(workspace.id)
            service.hub_db = self._hub
            service.audit_state.switch_db = self._hub
            service.audit_key_store = self._base_store()
            service.audit_keys_db = self._hub
        if not workspace.node_db:
            service.use_workspace_lock(workspace.stored_as)
        service.db.share_changes(self.changes, workspace.name)
        if self.callback_url is not None:
            service.accounts.callback_url = self.callback_url
        name = workspace.name
        service.accounts.authorization_started = lambda state, until, name=name: (
            self._remember_authorization(name, state, until)
        )
        service.accounts.authorization_finished = self._forget_authorization
        return service

    @contextlib.asynccontextmanager
    async def temporary(self, workspace: Workspace) -> AsyncGenerator[UDLService]:
        """A workspace's service for a one-off read (export), not cached, even when the
        workspace is suspended. Only its database is opened: nothing runs, recovers or starts."""
        service = self._build(workspace)
        try:
            await service.db.connect()
            yield service
        finally:
            await service.db.close()

    @contextlib.asynccontextmanager
    async def read_database(self, workspace: Workspace) -> AsyncGenerator[DBManager]:
        """The workspace's database for a one-off read (a permission check): its running
        service's database when it has one, else a temporary connection that is closed after.
        Takes the workspace's start lock so a temporary connection never races a starting
        service (SQLite would say "database is locked")."""
        async with self._lock_for(workspace.name):
            cached = self._services.get(workspace.name)
            if cached is not None:
                yield cached.db
                return
            async with self.temporary(workspace) as service:
                yield service.db

    async def resume(self, name: str) -> Workspace:
        """Mark a suspended workspace active again. Raises DoesNotExist when it is unknown and
        NotAllowed when it is being deleted."""
        workspace = await self._workspace(name)
        if workspace.status is WorkspaceStatus.ACTIVE:
            return workspace
        if workspace.status is WorkspaceStatus.DELETING:
            raise NotAllowed(
                f"The workspace {name!r} is being deleted",
                hint="It cannot be resumed while it is being deleted.",
            )
        return await self.hub.upsert_record(
            workspace.model_copy(update={"status": WorkspaceStatus.ACTIVE})
        )

    async def delete_workspace_secrets(self, name: str) -> int:
        """Forget every secret under the workspace's `ws/<name>/` namespace."""
        return await self._base_store().delete_prefix(SecretRef.of("ws", name))

    async def publish_group_changed(
        self, workspace: str, group: str, added: list[str], removed: list[str]
    ) -> None:
        """Publish `people.group.changed` for a group of `workspace` on the workspace's bus
        (using a temporary service when none is cached; never starting one)."""
        from udl.people.groups import publish_group_changed

        cached = self._services.get(workspace)
        if cached is not None:
            await publish_group_changed(cached.bus, workspace, group, added, removed)
            return
        try:
            found = await self._workspace(workspace)
            async with self.temporary(found) as temporary:
                await publish_group_changed(temporary.bus, workspace, group, added, removed)
        except Exception:
            log.warning(
                "Could not publish people.group.changed for workspace %r", workspace, exc_info=True
            )

    async def forget_person(self, workspace: str, user: str) -> None:
        """Tell every app to forget `user` in `workspace` (32.7): when they leave the workspace
        or their account is deleted, old project roles must not come back. Uses the workspace's
        running service when there is one, and only builds a temporary one when it is not."""
        cached = self._services.get(workspace)
        if cached is not None:
            await self._forget_with(cached, user)
            return
        found = await self._workspace(workspace)
        service = self._build(found)
        try:
            await service.db.connect()
            await self._forget_with(service, user)
        finally:
            await service.db.close()

    async def _forget_with(self, service: UDLService, user: str) -> None:
        records = AppRecords(service.db)
        for info, cls in self.registry.entries():
            if info.kind != APPS.group:
                continue
            if not issubclass(cls, AppPlugin):
                continue
            await cls.person_removed(records=records, user=user)

    def _remember_authorization(self, workspace: str, state: str, until: datetime) -> None:
        now = self.clock.now()
        for old, (_, old_until) in list(self._pending_authorizations.items()):
            if old_until <= now:
                del self._pending_authorizations[old]
        self._pending_authorizations[state] = (workspace, until)

    def _forget_authorization(self, state: str) -> None:
        self._pending_authorizations.pop(state, None)

    def workspace_for_state(self, state: str) -> str | None:
        """The workspace that started the OAuth authorization `state`; None when no flow this
        hub started is waiting for it. The workspace's own `complete()` forgets the state, so a
        retry after a failed start (e.g. a suspended workspace) can still find it."""
        found = self._pending_authorizations.get(state)
        return found[0] if found is not None else None

    def _forget_workspace_authorizations(self, name: str) -> None:
        self._pending_authorizations = {
            state: (workspace, until)
            for state, (workspace, until) in self._pending_authorizations.items()
            if workspace != name
        }

    async def close(self, name: str) -> None:
        """Close one workspace's service (if it is open) and forget it."""
        async with self._lock_for(name):
            service = self._services.pop(name, None)
            self._workspace_ids.pop(name, None)
            self._forget_workspace_authorizations(name)
            if service is not None:
                await service.close()

    async def close_all(self) -> None:
        """Close every workspace's service. Whatever the hub's checkpoint loop ends with (it
        may have been cancelled), every workspace is closed; a cancel of `close_all` itself
        still closes them all and is then passed on."""
        self._checkpoint_stop.set()
        task = self._checkpoint_task
        self._checkpoint_task = None
        try:
            if task is not None:
                # (`asyncio.wait` never raises what the task ended with, a cancel it was given
                # included; a cancel of close_all itself comes out of it, and the finally still
                # closes every workspace before it is passed on.)
                await asyncio.wait({task})
        finally:
            await self._close_workspaces()
            self.changes.close()

    async def _close_workspaces(self) -> None:
        for name in sorted(set(self._services) | set(self._locks)):
            async with self._lock_for(name):
                service = self._services.pop(name, None)
                self._workspace_ids.pop(name, None)
                self._forget_workspace_authorizations(name)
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
        return workspace_manager(
            self.settings.hub, workspace.stored_as, self.registry, clock=self.clock
        )

    async def _workspace_list(self) -> tuple[list[Workspace], str | None]:
        """The hub's workspaces, or what is wrong with reading the hub's own database, under
        one limit."""
        try:
            async with asyncio.timeout(_seconds(self.workspace_timeout)):
                await self._connect()
                found = await self._hub.list_records(Workspace, RecordQuery())
        except TimeoutError:
            return [], f"timed out after {_seconds(self.workspace_timeout):g}s"
        except Exception as e:  # noqa: BLE001 - a status command must still answer
            return [], without_passwords(str(e))
        return sorted(found, key=lambda workspace: workspace.name), None

    async def status_report(self) -> tuple[list[WorkspaceRuntimeStatus], str | None]:
        """Each workspace's runtime, separately (read from each workspace's database, side by
        side and with the same limit for each), and what is wrong with the hub's own database,
        if anything, reading the hub once."""
        workspaces, error = await self._workspace_list()
        if error is not None:
            log.warning("Could not read the hub's workspaces: %s", error)
            return [], error

        async def one(workspace: Workspace) -> WorkspaceRuntimeStatus:
            try:
                async with asyncio.timeout(_seconds(self.workspace_timeout)):
                    return await self.status_of(workspace)
            except TimeoutError:
                return WorkspaceRuntimeStatus(
                    name=workspace.name,
                    status=workspace.status,
                    automations=AutomationState.STOPPED,
                    error=f"timed out after {_seconds(self.workspace_timeout):g}s",
                )

        return list(await asyncio.gather(*(one(workspace) for workspace in workspaces))), None

    async def status_of(self, workspace: Workspace) -> WorkspaceRuntimeStatus:
        """One workspace's runtime status."""
        return await self._status(workspace)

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
                error=without_passwords(str(e)),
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
        workspace_timeout: timedelta | float = WORKSPACE_TIMEOUT,
    ) -> None:
        self.services = services
        self.max_active = (
            max_active if max_active is not None else services.settings.hub.max_active_runtimes
        )
        self.recheck = recheck
        self.workspace_timeout = workspace_timeout
        self._runtimes: dict[str, AutomationRuntime] = {}
        self._stops: dict[str, asyncio.Event] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        # (One start or stop of a workspace at a time: a second start would hide the first
        # runtime, which nothing could stop any more, and a stop would miss one that is starting.)
        self._changing: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._failing: set[str] = set()
        self._idle_checked: dict[str, datetime] = {}
        self._last_cleanup: datetime | None = None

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

    async def status_report(self) -> tuple[list[WorkspaceRuntimeStatus], str | None]:
        """Each workspace's runtime, separately, and what is wrong with the hub's own database,
        if anything, reading the hub once."""
        return await self.services.status_report()

    async def serve(self, stop: asyncio.Event) -> None:
        """Reconcile the workspaces' runtimes until `stop` is set. A reconcile pass still running
        when `stop` is set gets `STOP_GRACE` to end before it is cancelled."""
        try:
            while not stop.is_set():
                pass_task = asyncio.create_task(self.reconcile())
                stopping = asyncio.create_task(stop.wait())
                try:
                    done, _ = await asyncio.wait(
                        {pass_task, stopping}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if pass_task in done:
                        try:
                            await pass_task
                        except Exception:
                            log.exception("Reconciling the hub's workspace runtimes failed")
                    elif not pass_task.done():
                        try:
                            await asyncio.wait_for(
                                asyncio.shield(pass_task), timeout=_seconds(STOP_GRACE)
                            )
                        except TimeoutError:
                            pass_task.cancel()
                            with contextlib.suppress(asyncio.CancelledError, Exception):
                                await pass_task
                        except Exception:
                            log.exception("Reconciling the hub's workspace runtimes failed")
                finally:
                    stopping.cancel()
                    if not pass_task.done():
                        pass_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await pass_task
                    self._ready.set()
                if stop.is_set():
                    break
                await pause(self.services.clock, self.recheck, stop)
        finally:
            self._ready.set()
            await self._stop_all()

    def _failed(self, name: str, error: BaseException) -> None:
        if name in self._failing:
            return
        self._failing.add(name)
        said = without_passwords(str(error))
        if isinstance(error, UDLError):
            log.error("Workspace %r failed: %s: %s", name, type(error).__name__, said)
        else:
            log.error("Workspace %r failed: %s", name, said, exc_info=error)

    def _recovered(self, name: str) -> None:
        if name in self._failing:
            self._failing.discard(name)
            log.info("Workspace %r works again", name)

    def timed_out(self, name: str) -> TimeoutError:
        """The error a workspace that took past the limit is failed with."""
        return TimeoutError(
            f"workspace {name!r} took more than {_seconds(self.workspace_timeout):g}s"
        )

    async def _clean_up(self) -> None:
        now = self.services.clock.now()
        if self._last_cleanup is not None and now - self._last_cleanup < CLEANUP:
            return
        self._last_cleanup = now
        try:
            await self.services.clean_up(now=now)
        except Exception:
            log.exception("Cleaning up the hub's records failed")

    async def reconcile(self) -> None:
        """Start the runtimes that should run, and stop those that should not. Each workspace is
        looked at and started on its own, side by side, so a slow or broken one never holds up
        the others; those with work start first, then idle ones by name up to the limit."""
        await self._clean_up()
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

        async def retire(name: str) -> None:
            try:
                async with asyncio.timeout(_seconds(self.workspace_timeout)):
                    if name in self._runtimes or name in self._tasks:
                        await self._stop_runtime(name)
                    await self.services.close(name)
            except TimeoutError:
                self._failed(name, self.timed_out(name))
            except Exception as e:  # noqa: BLE001 - a broken workspace must not stop the rest
                self._failed(name, e)
            else:
                self._idle_checked.pop(name, None)
                self._recovered(name)

        async def consider(workspace: Workspace) -> None:
            name = workspace.name
            if name in self._runtimes:
                self._recovered(name)
                return
            try:
                async with asyncio.timeout(_seconds(self.workspace_timeout)):
                    now = self.services.clock.now()
                    last = self._idle_checked.get(name)
                    if last is not None and now - last < IDLE_RECHECK:
                        idle.append(workspace)
                        return
                    self._idle_checked[name] = now
                    has = await self.services.has_work(workspace)
                    if has:
                        await self._try_start(name)
                    else:
                        idle.append(workspace)
            except TimeoutError:
                self._failed(name, self.timed_out(name))
            except Exception as e:  # noqa: BLE001 - a broken workspace must not stop the rest
                self._failed(name, e)
                idle.append(workspace)

        async with asyncio.TaskGroup() as group:
            # (What runs under a name no workspace has was renamed or deleted by another udl.)
            for name in {one.name for one in workspaces} | set(self._tasks):
                if name not in active_names:
                    group.create_task(retire(name))
            for workspace in active:
                group.create_task(consider(workspace))
        available = max(0, self.max_active - len(self._runtimes))
        to_start = sorted(idle, key=lambda found: found.name)[:available]
        if to_start:
            async with asyncio.TaskGroup() as group:
                for workspace in to_start:
                    group.create_task(self._try_start(workspace.name))

    async def _try_start(self, name: str) -> None:
        try:
            async with asyncio.timeout(_seconds(self.workspace_timeout)):
                await self._start_runtime(name)
        except TimeoutError:
            self._failed(name, self.timed_out(name))
        except Exception as e:  # noqa: BLE001 - a broken workspace must not stop the rest
            self._failed(name, e)
        else:
            self._idle_checked.pop(name, None)
            self._recovered(name)

    async def _try_stop(self, name: str) -> None:
        try:
            async with asyncio.timeout(_seconds(self.workspace_timeout)):
                await self._stop_runtime(name)
        except TimeoutError:
            self._failed(name, self.timed_out(name))
        except Exception as e:  # noqa: BLE001 - a broken workspace must not stop the rest
            self._failed(name, e)
        else:
            self._recovered(name)

    async def _start_runtime(self, name: str) -> None:
        async with self._changing[name]:
            if name in self._tasks:
                return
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
            try:
                await runtime.ready.wait()
            except BaseException:
                stop.set()
                task = self._tasks.get(name)
                if task is not None and not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
                self._runtimes.pop(name, None)
                self._stops.pop(name, None)
                self._tasks.pop(name, None)
                raise
            if failure is not None:
                raise failure

    async def _stop_runtime(self, name: str) -> None:
        async with self._changing[name]:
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

    async def stop(self, name: str) -> None:
        """Stop the workspace's runtime, if it has one."""
        await self._try_stop(name)

    async def _stop_all(self) -> None:
        await asyncio.gather(*(self._try_stop(name) for name in list(self._tasks)))
