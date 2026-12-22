"""
-----------
- init.py -
-----------

`udl hub init` (31.5): create the hub database and the Workspace record whose database is the
node's current [db] connections (no data moves). `udl serve` on a hub refuses to start until
the hub database exists, with a hint naming `udl hub init`.
"""

# System Imports
import json
from collections.abc import Sequence
from pathlib import Path

# Package Imports
from pydantic import ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

# Local Imports
from udl.clock import Clock
from udl.config import DBConnectionConfig, Settings, expand_path
from udl.db.records import RecordQuery
from udl.errors import ConfigError
from udl.plugins.registry import DATABASES, PluginRegistry

from .config import HubSettings, workspace_url
from .manager import hub_manager, plugin_for_url
from .records import Workspace

_HINT = "Run `udl hub init` to create the hub database."


def _toml(value: str) -> str:
    return json.dumps(value)


def _connection_line(connection: DBConnectionConfig) -> str:
    fields = [
        f"name = {_toml(connection.name)}",
        f"plugin = {_toml(connection.plugin)}",
        f"url = {_toml(connection.url)}",
        f"primary = {'true' if connection.primary else 'false'}",
    ]
    if connection.priority:
        fields.append(f"priority = {connection.priority}")
    if connection.read_only:
        fields.append("read_only = true")
    return "  { " + ", ".join(fields) + " },"


def config_lines(
    hub: HubSettings,
    workspaces: Sequence[str] | None = None,
    *,
    local: str | None = None,
) -> str:
    """The whole `[hub]` config: enabled, its db connections, workspace_db and every
    workspace's table."""
    names = list(workspaces) if workspaces is not None else list(hub.workspaces)
    if local is not None and local not in names:
        names.append(local)
    lines = ["[hub]", "enabled = true", "db = ["]
    lines.extend(_connection_line(connection) for connection in hub.db)
    lines.append("]")
    lines.append(f"workspace_db = {_toml(hub.workspace_db)}")
    for name in names:
        lines.append("")
        lines.append(f"[hub.workspaces.{name}]")
        lines.append(
            "# local = true lets this workspace run programs on the hub's machine; a hub "
            "other people use should have false."
        )
        allowed = hub.workspaces[name].local if name in hub.workspaces else name == local
        lines.append(f"local = {'true' if allowed else 'false'}")
    return "\n".join(lines)


def _check_workspace_connections(
    hub: HubSettings, workspace: str, connections: Sequence[DBConnectionConfig]
) -> None:
    hub_names = {connection.name for connection in hub.db}
    repeated = sorted({connection.name for connection in connections} & hub_names)
    if repeated:
        name = repeated[0]
        raise ConfigError(
            f"The workspace {workspace!r} repeats the hub's connection name {name!r}",
            hint="Rename the connection in [db] or [hub] db so the workspace's connections "
            "and the hub's differ.",
        )


def primary_sqlite_file(hub: HubSettings) -> Path | None:
    """The primary hub database's SQLite file, when it is a file (not memory or another plugin)."""
    connections = sorted(hub.db, key=lambda connection: connection.priority)
    primary = next((c for c in connections if c.primary), connections[0])
    if primary.plugin != "sqlite":
        return None
    try:
        url = make_url(primary.url)
    except ArgumentError:
        return None
    if url.get_backend_name() != "sqlite":
        return None
    database = url.database
    if database in (None, "", ":memory:"):
        return None
    return expand_path(Path(database))


def _check_hub_file(hub: HubSettings) -> None:
    """Refuse a file-backed SQLite hub database that does not exist yet (without creating it)."""
    file = primary_sqlite_file(hub)
    if file is not None and not file.exists():
        raise ConfigError("The hub database does not exist", hint=_HINT)


async def require_hub_ready(
    settings: Settings,
    registry: PluginRegistry,
    clock: Clock | None = None,
    *,
    require_workspace: bool = True,
) -> None:
    """Check that the hub database exists (and, when `require_workspace`, has a workspace).

    Raises ConfigError with a hint naming `udl hub init` when it has not been initialized."""
    _check_hub_file(settings.hub)
    # (Check the workspace template and its plugin too: a bad workspace_db fails here with
    # its own error, not only when a workspace first starts.)
    template = workspace_url(settings.hub.workspace_db, "default")
    registry.get(DATABASES, plugin_for_url(template))
    db = hub_manager(settings.hub, registry, clock=clock)
    try:
        await db.connect()
        if require_workspace:
            found = await db.list_records(Workspace, RecordQuery(limit=1))
            if not found:
                raise ConfigError("The hub database has no workspaces", hint=_HINT)
        for workspace in await db.list_records(Workspace, RecordQuery()):
            if workspace.node_db:
                connections = list(settings.db.connections)
            elif workspace.db is not None:
                connections = workspace.db
            else:
                url = workspace_url(settings.hub.workspace_db, workspace.name)
                connections = [
                    DBConnectionConfig(
                        name="workspace",
                        plugin=plugin_for_url(url),
                        url=url,
                        primary=True,
                    )
                ]
            _check_workspace_connections(settings.hub, workspace.name, connections)
            for connection in connections:
                registry.get(DATABASES, connection.plugin)
    finally:
        await db.close()


async def init_hub(
    settings: Settings,
    registry: PluginRegistry,
    *,
    workspace: str = "default",
    clock: Clock | None = None,
) -> tuple[Workspace, bool]:
    """Create the hub database and the Workspace record named `workspace`, whose database is the
    node's current [db] connections. Returns the stored workspace and whether it was created;
    running it again for a workspace that already exists changes nothing."""
    try:
        candidate = Workspace(name=workspace, node_db=True)
    except ValidationError as e:
        raise ConfigError(f"The workspace name {workspace!r} is not valid: {e}") from e
    plugin_for_url(workspace_url(settings.hub.workspace_db, workspace))
    _check_workspace_connections(settings.hub, workspace, list(settings.db.connections))
    db = hub_manager(settings.hub, registry, clock=clock)
    try:
        await db.connect()
        found = await db.list_records(Workspace, RecordQuery(where={"name": workspace}, limit=1))
        if found:
            return found[0], False
        stored = await db.upsert_record(candidate)
        return stored, True
    finally:
        await db.close()
