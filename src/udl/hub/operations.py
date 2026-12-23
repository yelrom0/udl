"""
-------------------
- operations.py -
-------------------

The hub's own operations (31.7): list, show, create, suspend, resume, delete, export and
import workspaces. They are not a workspace's operations: they have their own registry, and
each interface publishes them beside the workspace operations (the same names and requests
through the CLI, the API and MCP).

An export writes the workspace's primary database to a SQLite file, beside a JSON manifest:
the workspace's name and title, what was copied, and the references of its secrets. The file
never holds a secret's value; importing a workspace copies the records only, and never brings
secrets with it.
"""

# System Imports
import logging
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Final
from uuid import UUID

# Package Imports
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, NonNegativeInt, ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

# Local Imports
from udl.automations.runtime import WorkspaceRuntimeStatus
from udl.config import DBConnectionConfig, Settings, data_dir, expand_path
from udl.core.operations import (
    APISpec,
    Operation,
    OperationHints,
    checks_paths,
    refuse_scopes,
    valid_name,
)
from udl.core.service import UDLService
from udl.db.models import DownloadQuery, SiteQuery
from udl.db.records import Record, RecordQuery, RecordScope, record_kinds
from udl.errors import (
    AlreadyExists,
    ConfigError,
    DoesNotExist,
    DuplicateKey,
    NotAllowed,
)
from udl.hub.manager import connections_for
from udl.hub.records import Workspace, WorkspaceStatus
from udl.hub.services import WorkspaceRuntimes, WorkspaceServices
from udl.plugins.databases.base import DatabasePlugin
from udl.plugins.registry import DATABASES
from udl.plugins.secrets.base import SecretRef

log = logging.getLogger(__name__)

_CONFIG: Final = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)

WorkspaceName = Annotated[
    str,
    Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9-]*$",
        description="The workspace's name: lowercase letters, digits and hyphens.",
    ),
]


class _Frozen(BaseModel):
    model_config = _CONFIG


class ListWorkspacesRequest(_Frozen):
    """Every workspace on the hub."""


class WorkspaceList(_Frozen):
    """The hub's workspaces."""

    workspaces: list[Workspace] = Field(description="Every workspace, by name.")


class HubStatusRequest(_Frozen):
    """The hub's own status."""


class HubStatus(_Frozen):
    """The hub's status: each workspace's runtime and any hub database error."""

    workspaces: list[WorkspaceRuntimeStatus] = Field(
        default_factory=list[WorkspaceRuntimeStatus],
        description="Each workspace's runtime, by name.",
    )
    hub_error: str | None = Field(
        default=None,
        description=(
            "What is wrong with the hub's own database, when it cannot be read (no passwords)."
        ),
    )


class WorkspaceRequest(_Frozen):
    """One workspace, by name."""

    name: WorkspaceName = Field(description="The workspace's name.")


class CreateWorkspaceRequest(_Frozen):
    """Create a workspace."""

    name: WorkspaceName = Field(description="The workspace's name.")
    title: str = Field(default="", description="A title for people to read.")


class DeleteWorkspaceRequest(_Frozen):
    """Delete a workspace, after confirming its name."""

    name: WorkspaceName = Field(description="The workspace's name.")
    confirm: str = Field(description="The workspace's name again, to confirm the deletion.")


class ExportWorkspaceRequest(_Frozen):
    """Export a workspace's records to a file."""

    name: WorkspaceName = Field(description="The workspace's name.")
    file: Path = Field(description="The SQLite file to write.")


class ImportWorkspaceRequest(_Frozen):
    """Import a workspace's records from an export file."""

    file: Path = Field(description="The SQLite file an export wrote.")
    name: WorkspaceName = Field(description="The name of the new workspace.")


class WorkspaceExportManifest(_Frozen):
    """What an export file holds: the workspace's details, what was copied and its secret
    references (never their values)."""

    workspace: str = Field(description="The exported workspace's name.")
    title: str = Field(default="", description="The exported workspace's title.")
    exported_at: AwareDatetime = Field(description="When the export was made.")
    sites: NonNegativeInt = Field(default=0, description="Sites copied.")
    strategies: NonNegativeInt = Field(default=0, description="Strategies copied.")
    downloads: NonNegativeInt = Field(default=0, description="Downloads copied.")
    records: dict[str, NonNegativeInt] = Field(
        default_factory=dict[str, NonNegativeInt], description="Records copied, by kind."
    )
    secrets: list[SecretRef] = Field(
        default_factory=list[SecretRef],
        description="Secret references the workspace held (not values).",
    )


class ExportWorkspaceResponse(_Frozen):
    """The file an export wrote, and its manifest."""

    file: Path = Field(description="The SQLite file written.")
    manifest: WorkspaceExportManifest = Field(description="What the file holds.")


@dataclass
class _Counts:
    sites: int = 0
    strategies: int = 0
    downloads: int = 0
    records: dict[str, int] = field(default_factory=dict[str, int])


# ---------------------------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------------------------


class HubOperations:
    """The hub's workspace operations, on a started WorkspaceServices (and the runtimes, when
    they are running)."""

    def __init__(
        self, services: WorkspaceServices, runtimes: WorkspaceRuntimes | None = None
    ) -> None:
        self.services = services
        self.runtimes = runtimes

    @property
    def hub(self) -> DatabasePlugin:
        """The hub's own database."""
        manager = self.services.hub
        return manager.database(manager.primary)

    @property
    def settings(self) -> Settings:
        return self.services.settings

    async def call(self, name: str, request: BaseModel) -> BaseModel:
        """Run the hub operation called `name`, with `request`."""
        from udl.people.principals import current_principal

        op = hub_operations()[name]
        who = current_principal.get()
        if who is not None:
            refuse_scopes(who, name, op.hints)
            from udl.people.grants import statements_for
            from udl.people.policy import evaluate

            statements = await statements_for(
                who,
                None,
                hub=self.services.hub,
                db=None,
                registry=self.services.registry,
            )
            if not evaluate(statements, "hub.admin", "hub").allowed:
                raise NotAllowed(
                    f"{name} needs the hub.admin permission",
                    hint="Only a hub admin may manage the hub's workspaces.",
                )
        if not isinstance(request, op.request):
            request = op.request.model_validate(request.model_dump())
        return await op.method(self, request)

    async def _authorize(self, name: str) -> None:
        """Only the hub's owner (its key or its user) runs the hub's operations. An agent's
        token may not, and neither may a chat's."""
        from udl.people.principals import current_principal

        who = current_principal.get()
        if who is None:
            return
        if who.is_chat:
            raise NotAllowed(
                f"{name} is not one of the operations a chat's token may call",
                hint="Only the hub's owner runs the hub's workspace operations.",
            )
        if who.is_agent:
            from udl.plugins.apps.orch.tokens import refused

            refused(who, name, admin=True)

    async def _workspace(self, name: str) -> Workspace:
        found = await self.hub.list_records(Workspace, RecordQuery(where={"name": name}, limit=1))
        if not found:
            raise DoesNotExist(
                f"No workspace called {name!r}",
                hint="List the workspaces with `udl workspaces` (or GET /hub/workspaces).",
            )
        return found[0]

    async def list_workspaces(self, request: ListWorkspacesRequest) -> WorkspaceList:
        await self._authorize("list_workspaces")
        found = await self.hub.list_records(Workspace, RecordQuery())
        return WorkspaceList(workspaces=sorted(found, key=lambda workspace: workspace.name))

    async def get_hub_status(self, request: HubStatusRequest) -> HubStatus:
        """The hub's own status: each workspace's runtime and any hub database error."""
        await self._authorize("get_hub_status")
        if self.runtimes is not None:
            workspaces, hub_error = await self.runtimes.status_report()
        else:
            workspaces, hub_error = await self.services.status_report()
        return HubStatus(workspaces=workspaces, hub_error=hub_error)

    async def get_workspace(self, request: WorkspaceRequest) -> Workspace:
        await self._authorize("get_workspace")
        return await self._workspace(request.name)

    async def create_workspace(self, request: CreateWorkspaceRequest) -> Workspace:
        await self._authorize("create_workspace")
        _check_name(request.name)
        try:
            await self.hub.upsert_record(Workspace(name=request.name, title=request.title))
        except DuplicateKey as e:
            raise AlreadyExists(
                f"There already is a workspace called {request.name!r}",
                hint="Choose another name, or show it with `udl workspaces show`.",
            ) from e
        return await self._workspace(request.name)

    async def suspend_workspace(self, request: WorkspaceRequest) -> Workspace:
        await self._authorize("suspend_workspace")
        workspace = await self._workspace(request.name)
        if workspace.status is WorkspaceStatus.SUSPENDED:
            return workspace
        if workspace.status is WorkspaceStatus.DELETING:
            raise NotAllowed(
                f"The workspace {request.name!r} is being deleted",
                hint="It cannot be suspended while it is being deleted.",
            )
        # (Mark it first: a reconcile between stopping the runtime and closing the service
        # must see it is suspended and not start its runtime again.)
        updated = await self.hub.upsert_record(
            workspace.model_copy(update={"status": WorkspaceStatus.SUSPENDED})
        )
        try:
            if self.runtimes is not None:
                await self.runtimes.stop(request.name)
        finally:
            await self.services.close(request.name)
        return updated

    async def resume_workspace(self, request: WorkspaceRequest) -> Workspace:
        await self._authorize("resume_workspace")
        workspace = await self._workspace(request.name)
        if workspace.status is WorkspaceStatus.DELETING:
            raise NotAllowed(
                f"The workspace {request.name!r} is being deleted",
                hint="Create a workspace with the same name once the deletion has finished.",
            )
        if workspace.status is WorkspaceStatus.ACTIVE:
            return workspace
        await self.services.resume(request.name)
        return await self._workspace(request.name)

    async def delete_workspace(self, request: DeleteWorkspaceRequest) -> Workspace:
        await self._authorize("delete_workspace")
        workspace = await self._workspace(request.name)
        if request.confirm != workspace.name:
            raise ConfigError(
                f"Deleting workspace {workspace.name!r} needs its name as confirmation",
                hint=f"Pass confirm={workspace.name!r} (--confirm {workspace.name}).",
            )
        if workspace.node_db:
            raise NotAllowed(
                f"The workspace {workspace.name!r} uses the node's own database and cannot be "
                "deleted",
                hint="Remove it from [hub.workspaces] in the config instead.",
            )
        if await self._shares_the_hubs_database(workspace):
            raise NotAllowed(
                f"The workspace {workspace.name!r} uses storage that another workspace or the "
                "node itself uses and cannot be deleted",
                hint="Remove it from [hub.workspaces] in the config instead.",
            )
        if await self._holds_workspace_records(workspace):
            raise NotAllowed(
                f"The workspace {workspace.name!r}'s database holds hub workspace records and "
                "cannot be deleted",
                hint="Remove those records by hand before deleting the workspace.",
            )
        self._ensure_droppable(workspace)
        # (Mark it first: every udl sees it is deleting and refuses to start it.)
        await self.hub.upsert_record(
            workspace.model_copy(update={"status": WorkspaceStatus.DELETING})
        )
        # (Anything that cannot be removed raises, leaving the workspace marked deleting so
        # the same command can be tried again.)
        if self.runtimes is not None:
            await self.runtimes.stop(workspace.name)
        await self.services.close(workspace.name)
        await self._drop_secrets(workspace.name)
        await self._drop_databases(workspace)
        await self.hub.delete_record(Workspace, workspace.id)
        return workspace.model_copy(update={"status": WorkspaceStatus.DELETING})

    def _check_path(self, path: Path, action: str) -> None:
        """Confine API and MCP export/import paths to the hub's exports folder."""
        if not checks_paths():
            return
        root = (data_dir() / "exports").resolve()
        target = path.resolve()
        if not target.is_relative_to(root):
            raise NotAllowed(
                f"The path {target} is not allowed ({action} files must be under {root})",
                hint=f"Choose a path under {root}.",
            )

    async def export_workspace(self, request: ExportWorkspaceRequest) -> ExportWorkspaceResponse:
        await self._authorize("export_workspace")
        workspace = await self._workspace(request.name)
        if workspace.status is WorkspaceStatus.DELETING:
            raise NotAllowed(
                f"The workspace {request.name!r} is being deleted",
                hint="Wait for the deletion to finish.",
            )
        path = expand_path(request.file)
        self._check_path(path, "export")
        manifest_path = _manifest_path(path)
        if path.exists() or manifest_path.exists():
            raise AlreadyExists(
                f"{path} or its manifest already exists",
                hint="Choose a file that does not exist yet.",
            )
        if workspace.status is WorkspaceStatus.SUSPENDED:
            async with self.services.temporary(workspace) as service:
                return await self._write_export(workspace, path, manifest_path, service)
        service = await self.services.get(request.name)
        return await self._write_export(workspace, path, manifest_path, service)

    async def _write_export(
        self,
        workspace: Workspace,
        path: Path,
        manifest_path: Path,
        service: UDLService,
    ) -> ExportWorkspaceResponse:
        source = service.db.database(service.db.primary)
        secrets = list(await service.secrets.list())
        exported_at = self.services.clock.now()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            file_fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as e:
            raise AlreadyExists(
                f"{path} already exists", hint="Choose a file that does not exist yet."
            ) from e
        os.close(file_fd)
        try:
            try:
                manifest_fd = os.open(manifest_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError as e:
                raise AlreadyExists(
                    f"{manifest_path} already exists",
                    hint="Choose a file that does not exist yet.",
                ) from e
        except BaseException:
            _remove(path)
            raise
        target = _sqlite(self.services, "export", path)
        try:
            try:
                await target.connect()
                counts = await _copy_workspace(source, target)
            finally:
                await target.close()
            manifest = WorkspaceExportManifest(
                workspace=workspace.name,
                title=workspace.title,
                exported_at=exported_at,
                sites=counts.sites,
                strategies=counts.strategies,
                downloads=counts.downloads,
                records=counts.records,
                secrets=secrets,
            )
            with os.fdopen(manifest_fd, "w") as stream:
                manifest_fd = -1
                stream.write(manifest.model_dump_json(indent=2))
        except BaseException:
            if manifest_fd != -1:
                os.close(manifest_fd)
            _remove(path)
            _remove(manifest_path)
            raise
        return ExportWorkspaceResponse(file=path, manifest=manifest)

    async def import_workspace(self, request: ImportWorkspaceRequest) -> Workspace:
        await self._authorize("import_workspace")
        _check_name(request.name)
        existing = await self.hub.list_records(
            Workspace, RecordQuery(where={"name": request.name}, limit=1)
        )
        if existing:
            raise AlreadyExists(
                f"There already is a workspace called {request.name!r}",
                hint="Choose another name for the imported workspace.",
            )
        path = expand_path(request.file)
        self._check_path(path, "import")
        if not path.is_file():
            raise DoesNotExist(
                f"The export file {path} does not exist",
                hint="Give the SQLite file an export wrote.",
            )
        manifest = _read_manifest(path)
        candidate = Workspace(name=request.name)
        self._ensure_droppable(candidate)
        if await self._shares_the_hubs_database(candidate):
            raise NotAllowed(
                f"The workspace {request.name!r} would use storage that another workspace or "
                "the node itself uses and cannot be imported there",
                hint="Change [hub] workspace_db so the new workspace has its own storage.",
            )
        if await self._storage_has_data(candidate):
            raise NotAllowed(
                f"The storage for workspace {request.name!r} already holds data and cannot be "
                "imported into",
                hint="Choose another workspace name, or remove that storage first.",
            )
        try:
            await self.hub.upsert_record(
                Workspace(
                    name=request.name,
                    title=manifest.title if manifest is not None else "",
                )
            )
        except DuplicateKey as e:
            raise AlreadyExists(
                f"There already is a workspace called {request.name!r}",
                hint="Choose another name for the imported workspace.",
            ) from e
        service: UDLService | None = None
        # (Open a copy: connecting may migrate the export file, and the export must stay exactly
        # as it was.)
        with tempfile.TemporaryDirectory(prefix="udl-import-") as directory:
            copy = Path(directory) / path.name
            shutil.copyfile(path, copy)
            source = _sqlite(self.services, "import", copy)
            try:
                service = await self.services.get(request.name)
                target = service.db.database(service.db.primary)
                try:
                    await source.connect()
                    await _copy_workspace(source, target)
                finally:
                    await source.close()
            except Exception:
                if service is not None:
                    await self.services.close(request.name)
                workspace = await self.hub.list_records(
                    Workspace, RecordQuery(where={"name": request.name}, limit=1)
                )
                if workspace:
                    try:
                        await self._drop_secrets(request.name)
                        await self._drop_databases(workspace[0])
                    except Exception:
                        log.warning("Could not clean up after a failed import", exc_info=True)
                        await self.hub.upsert_record(
                            workspace[0].model_copy(update={"status": WorkspaceStatus.DELETING})
                        )
                    else:
                        await self.hub.delete_record(Workspace, workspace[0].id)
                raise
        return await self._workspace(request.name)

    def _ensure_droppable(self, workspace: Workspace) -> None:
        """Refuse before marking or removing anything when a plugin cannot drop its storage
        at all."""
        for connection in connections_for(self.settings, workspace):
            plugin = _plugin(self.services, connection)
            if type(plugin).drop_storage is DatabasePlugin.drop_storage:
                raise NotAllowed(
                    f"The {connection.plugin!r} database plugin cannot drop storage, so "
                    f"workspace {workspace.name!r} cannot be deleted",
                    hint="Remove its data by hand, or use a database plugin that supports "
                    "dropping storage.",
                )

    async def _shares_the_hubs_database(self, workspace: Workspace) -> bool:
        """Whether `workspace`'s storage is also the hub's, the node's, or another
        workspace's: deleting it would destroy their data."""
        others: list[DBConnectionConfig] = [
            *self.settings.hub.db,
            *self.settings.db.connections,
        ]
        for other in await self.hub.list_records(Workspace, RecordQuery()):
            if other.name == workspace.name:
                continue
            others.extend(connections_for(self.settings, other))
        other_keys = [_storage_key(connection.url) for connection in others]
        return any(
            _storage_conflicts(_storage_key(connection.url), other_key)
            for connection in connections_for(self.settings, workspace)
            for other_key in other_keys
        )

    async def _holds_workspace_records(self, workspace: Workspace) -> bool:
        """Whether one of `workspace`'s databases already holds hub-level Workspace records
        (a database reused from elsewhere); deleting it would destroy the hub's records."""
        for connection in connections_for(self.settings, workspace):
            if not _sqlite_exists(connection):
                continue
            plugin = _plugin(self.services, connection)
            try:
                await plugin.connect()
                if await plugin.list_records(Workspace, RecordQuery(limit=1)):
                    return True
            finally:
                await plugin.close()
        return False

    async def _storage_has_data(self, workspace: Workspace) -> bool:
        """Whether any of `workspace`'s storage already holds anything (sites, downloads or
        records); an import must not overwrite or later drop what was already there."""
        for connection in connections_for(self.settings, workspace):
            if not _sqlite_exists(connection):
                continue
            plugin = _plugin(self.services, connection)
            try:
                await plugin.connect()
                if await plugin.list_sites(SiteQuery(limit=1)):
                    return True
                if await plugin.list_downloads(DownloadQuery(limit=1)):
                    return True
                for kind in record_kinds():
                    if await plugin.list_records(kind, RecordQuery(limit=1)):
                        return True
            finally:
                await plugin.close()
        return False

    async def _drop_secrets(self, name: str) -> None:
        """Empty the workspace's own secrets (the store removes its `ws/<name>/` prefix)."""
        await self.services.delete_workspace_secrets(name)

    async def _drop_databases(self, workspace: Workspace) -> None:
        """Drop what udl owns in the workspace's databases (SQLite files, PostgreSQL schemas'
        udl tables and the empty schema, MongoDB's udl collections). A refusal leaves the
        workspace marked deleting for a later attempt."""
        for connection in connections_for(self.settings, workspace):
            plugin = _plugin(self.services, connection)
            try:
                await plugin.connect()
                await plugin.drop_storage()
            finally:
                await plugin.close()


def _check_name(name: str) -> None:
    if not valid_name(name):
        raise ConfigError(
            f"{name!r} is not a valid workspace name",
            hint="Use lowercase letters, digits and hyphens, starting with a letter or digit.",
        )


def _sqlite(services: WorkspaceServices, name: str, path: Path) -> DatabasePlugin:
    plugin = services.registry.get(DATABASES, "sqlite")
    return plugin(
        DBConnectionConfig(name=name, plugin="sqlite", url=f"sqlite:///{path}", primary=True)
    )


def _plugin(services: WorkspaceServices, connection: DBConnectionConfig) -> DatabasePlugin:
    plugin = services.registry.get(DATABASES, connection.plugin)
    return plugin(connection)


def _manifest_path(file: Path) -> Path:
    return file.with_name(file.name + ".manifest.json")


def _remove(path: Path) -> None:
    path.unlink(missing_ok=True)


def _read_manifest(file: Path) -> WorkspaceExportManifest | None:
    sidecar = _manifest_path(file)
    if not sidecar.is_file():
        return None
    try:
        return WorkspaceExportManifest.model_validate_json(sidecar.read_text())
    except OSError, ValidationError, UnicodeDecodeError:
        return None


_DEFAULT_PORTS = {"postgres": 5432, "mongodb": 27017}
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

type StorageKey = tuple[str, str | None, int | None, str | None, str | None]


def _sqlite_exists(connection: DBConnectionConfig) -> bool:
    """Whether a SQLite connection names a file that exists (other plugins always answer True:
    their storage may exist without udl having opened it)."""
    if connection.plugin != "sqlite":
        return True
    try:
        database = make_url(connection.url).database
    except ArgumentError, ValueError:
        return True
    if database in (None, "", ":memory:"):
        return False
    return expand_path(Path(database)).exists()


def _storage_key(url: str) -> StorageKey:
    """What identifies the storage a URL names, for refusing to delete shared storage."""
    try:
        parsed = make_url(url)
    except ArgumentError, ValueError:
        return ("url", url, None, None, None)
    backend = parsed.get_backend_name()
    if backend in ("postgresql", "postgres"):
        backend = "postgres"
    elif backend == "mongodb+srv":
        backend = "mongodb"
    database = parsed.database
    if backend == "sqlite":
        if database in (None, "", ":memory:"):
            database = ":memory:"
        else:
            database = str(expand_path(Path(database)).resolve())
    elif backend == "mongodb":
        database = database or "udl"
    schema = None
    if backend == "postgres":
        schema = parsed.query.get("udl_schema")
        if isinstance(schema, tuple):
            schema = schema[0] if schema else None
    host = parsed.host.lower() if isinstance(parsed.host, str) else None
    if host in (None, "") and backend in ("postgres", "mongodb"):
        host = "localhost"
    if host in _LOCAL_HOSTS:
        host = "localhost"
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is None:
        port = _DEFAULT_PORTS.get(backend)
    return (backend, host, port, database, schema)


def _storage_conflicts(first: StorageKey, second: StorageKey) -> bool:
    """Whether two storage keys name the same storage. A PostgreSQL database named without a
    schema conflicts with every schema in it; two different schemas of one database do not.
    In-memory storage is never shared: each connection has its own."""
    if first[0] == "memory" or second[0] == "memory":
        return False
    if (first[0] == "sqlite" and first[3] == ":memory:") or (
        second[0] == "sqlite" and second[3] == ":memory:"
    ):
        return False
    if first[:4] != second[:4]:
        return False
    if first[0] == "postgres":
        return first[4] is None or second[4] is None or first[4] == second[4]
    return True


async def _copy_workspace(source: DatabasePlugin, target: DatabasePlugin) -> _Counts:
    counts = _Counts()
    for site in await source.list_sites(SiteQuery()):
        await target.upsert_site(site)
        counts.sites += 1
        for strategy in await source.strategies_for(site.key):
            await target.upsert_strategy(strategy)
            counts.strategies += 1
    offset = 0
    seen_downloads: set[UUID] = set()
    while page := await source.list_downloads(DownloadQuery(limit=500, offset=offset)):
        offset += len(page)
        for download in page:
            if download.id in seen_downloads:
                continue
            seen_downloads.add(download.id)
            if await target.get_download(download.id) is None:
                await target.add_download(download)
            else:
                await target.update_download(download)
            counts.downloads += 1
    for kind in record_kinds():
        if kind.scope is RecordScope.HUB:
            continue
        total = 0
        offset = 0
        seen_records: set[UUID] = set()
        while page := await source.list_records(kind, RecordQuery(limit=500, offset=offset)):
            offset += len(page)
            for record in page:
                if record.id in seen_records:
                    continue
                seen_records.add(record.id)
                await _store_record(target, record)
                total += 1
        if total:
            counts.records[kind.kind] = total
    return counts


async def _store_record(target: DatabasePlugin, record: Record) -> None:
    """Store `record` in `target`, replacing any record with one of its unique keys."""
    try:
        await target.upsert_record(record)
    except DuplicateKey:
        kind = type(record)
        for together in kind.unique:
            key = {name: getattr(record, name) for name in together}
            if None in key.values():
                continue
            for clash in await target.list_records(kind, RecordQuery(where=key)):
                if clash.id != record.id:
                    await target.delete_record(kind, clash.id)
        await target.upsert_record(record)


# ---------------------------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------------------------


def hub_operations() -> dict[str, Operation]:
    """The hub's own operations, by name."""
    global _hub_operations
    found = _hub_operations
    if found is None:
        found = _make_hub_operations()
        _hub_operations = found
    return found


_hub_operations: dict[str, Operation] | None = None


def _make_hub_operations() -> dict[str, Operation]:
    built = [
        Operation(
            name="list_workspaces",
            title="List the hub's workspaces",
            request=ListWorkspacesRequest,
            response=WorkspaceList,
            summary="List the hub's workspaces",
            description="Every workspace on this hub, with its status, title and database.",
            method=HubOperations.list_workspaces,
            api=APISpec("GET", "/hub/workspaces", status=200),
            hints=OperationHints(read_only=True, idempotent=True, admin=True),
        ),
        Operation(
            name="get_hub_status",
            title="Show the hub's status",
            request=HubStatusRequest,
            response=HubStatus,
            summary="Show the hub's status",
            description="Each workspace's runtime on this hub, and any hub database error.",
            method=HubOperations.get_hub_status,
            api=APISpec("GET", "/hub/status", status=200),
            hints=OperationHints(read_only=True, idempotent=True, admin=True),
        ),
        Operation(
            name="get_workspace",
            title="Show one of the hub's workspaces",
            request=WorkspaceRequest,
            response=Workspace,
            summary="Show one of the hub's workspaces",
            description="A workspace's details, by name.",
            method=HubOperations.get_workspace,
            api=APISpec("GET", "/hub/workspaces/{name}", status=200),
            hints=OperationHints(read_only=True, idempotent=True, admin=True),
        ),
        Operation(
            name="create_workspace",
            title="Create a workspace",
            request=CreateWorkspaceRequest,
            response=Workspace,
            summary="Create a workspace",
            description="Create a new workspace on the hub, with its own database.",
            method=HubOperations.create_workspace,
            api=APISpec("POST", "/hub/workspaces", status=201),
            hints=OperationHints(admin=True),
        ),
        Operation(
            name="suspend_workspace",
            title="Suspend a workspace",
            request=WorkspaceRequest,
            response=Workspace,
            summary="Suspend a workspace",
            description=(
                "Suspend a workspace: stop its service and refuse new work until it is resumed."
            ),
            method=HubOperations.suspend_workspace,
            api=APISpec("POST", "/hub/workspaces/{name}/suspend", status=200),
            hints=OperationHints(idempotent=True, admin=True),
        ),
        Operation(
            name="resume_workspace",
            title="Resume a workspace",
            request=WorkspaceRequest,
            response=Workspace,
            summary="Resume a workspace",
            description="Resume a suspended workspace, starting its service again.",
            method=HubOperations.resume_workspace,
            api=APISpec("POST", "/hub/workspaces/{name}/resume", status=200),
            hints=OperationHints(idempotent=True, admin=True),
        ),
        Operation(
            name="delete_workspace",
            title="Delete a workspace",
            request=DeleteWorkspaceRequest,
            response=Workspace,
            summary="Delete a workspace",
            description="Delete a workspace and its data, after confirming its name.",
            method=HubOperations.delete_workspace,
            api=APISpec("DELETE", "/hub/workspaces/{name}", status=200),
            hints=OperationHints(destructive=True, admin=True),
        ),
        Operation(
            name="export_workspace",
            title="Export a workspace",
            request=ExportWorkspaceRequest,
            response=ExportWorkspaceResponse,
            summary="Export a workspace",
            description=(
                "Export a workspace's records to a SQLite file, with a manifest of what it holds."
            ),
            method=HubOperations.export_workspace,
            api=APISpec("POST", "/hub/workspaces/{name}/export", status=200),
            hints=OperationHints(admin=True),
        ),
        Operation(
            name="import_workspace",
            title="Import a workspace",
            request=ImportWorkspaceRequest,
            response=Workspace,
            summary="Import a workspace",
            description="Import a workspace from an export file, as a new workspace.",
            method=HubOperations.import_workspace,
            api=APISpec("POST", "/hub/workspaces/import", status=201),
            hints=OperationHints(admin=True),
        ),
    ]
    return {op.name: op for op in built}
