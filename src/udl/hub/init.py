"""
-----------
- init.py -
-----------

`udl hub init` (31.5): create the hub database and the Workspace record whose database is the
node's current [db] connections (no data moves). `udl serve` on a hub refuses to start until
the hub database exists, with a hint naming `udl hub init`.
"""

# System Imports
from pathlib import Path

# Package Imports
from pydantic import ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

# Local Imports
from udl.clock import Clock
from udl.config import Settings, expand_path
from udl.db.records import RecordQuery
from udl.errors import ConfigError
from udl.plugins.registry import PluginRegistry

from .config import HubSettings
from .manager import hub_manager
from .records import Workspace

_HINT = "Run `udl hub init` to create the hub database."


def config_lines(workspace: str) -> str:
    """The `[hub]` and `[hub.workspaces.<name>]` lines to add to the config file."""
    return f"[hub]\nenabled = true\n\n[hub.workspaces.{workspace}]\nlocal = true"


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
    db = hub_manager(settings.hub, registry, clock=clock)
    try:
        await db.connect()
        if require_workspace:
            found = await db.list_records(Workspace, RecordQuery(limit=1))
            if not found:
                raise ConfigError("The hub database has no workspaces", hint=_HINT)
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
        candidate = Workspace(name=workspace, db=list(settings.db.connections))
    except ValidationError as e:
        raise ConfigError(f"The workspace name {workspace!r} is not valid: {e}") from e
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
