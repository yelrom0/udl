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
import logging
from collections.abc import Sequence
from pathlib import Path

# Package Imports
from pydantic import ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

# Local Imports
from udl.clock import Clock
from udl.config import DBConnectionConfig, Settings, expand_path, format_duration
from udl.db.records import RecordQuery
from udl.errors import ConfigError, UDLError
from udl.plugins.registry import DATABASES, PluginRegistry

from .config import HubSettings, workspace_url
from .manager import connections_for, hub_manager, plugin_for_url, workspace_connections
from .records import Workspace, WorkspaceStatus
from .services import without_passwords

log = logging.getLogger(__name__)

_HINT = "Run `udl hub init` to create the hub database."
_REDACTED_COMMENT = (
    "# The password is not shown: keep the one already in the config or the environment."
)


def _toml(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _connection_lines(connection: DBConnectionConfig) -> list[str]:
    url = without_passwords(connection.url)
    lines = [f"  {_REDACTED_COMMENT}"] if url != connection.url else []
    fields = [
        f"name = {_toml(connection.name)}",
        f"plugin = {_toml(connection.plugin)}",
        f"url = {_toml(url)}",
        f"primary = {'true' if connection.primary else 'false'}",
    ]
    if connection.priority:
        fields.append(f"priority = {connection.priority}")
    if connection.read_only:
        fields.append("read_only = true")
    lines.append("  { " + ", ".join(fields) + " },")
    return lines


def _field_default(name: str) -> object:
    """The default of `HubSettings`' field `name`, read from the model's own field."""
    field = HubSettings.model_fields[name]
    value: object = field.get_default(call_default_factory=True)
    return value


def _toml_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return _toml(value)
    if isinstance(value, list):
        return json.dumps(value, ensure_ascii=False)
    return _toml(str(value))


def config_lines(
    hub: HubSettings,
    workspaces: Sequence[str] | None = None,
    *,
    local: str | None = None,
) -> str:
    """The `[hub]` config: every setting that isn't at its default (its db connections,
    public_url, trusted_proxies, workspace_db, max_active_runtimes, auth) and every
    workspace's table."""
    names = list(workspaces) if workspaces is not None else list(hub.workspaces)
    if local is not None and local not in names:
        names.append(local)
    lines = ["[hub]"]
    for name in HubSettings.model_fields:
        if name == "workspaces":
            continue
        if name == "enabled":
            lines.append("enabled = true")
            continue
        value = getattr(hub, name)
        if name == "db":
            lines.append("db = [")
            for connection in hub.db:
                lines.extend(_connection_lines(connection))
            lines.append("]")
            continue
        if name == "workspace_db":
            workspace_db = without_passwords(str(value))
            if workspace_db != value:
                lines.append(_REDACTED_COMMENT)
            lines.append(f"workspace_db = {_toml(workspace_db)}")
            continue
        if name == "oauth":
            oauth = hub.oauth
            if oauth == _field_default(name):
                continue
            lines.append("")
            lines.append("[hub.oauth]")
            lines.append(f"enabled = {_toml_value(oauth.enabled)}")
            lines.append(f"registration = {_toml_value(oauth.registration.value)}")
            continue
        if name == "auth":
            auth = hub.auth
            if auth == _field_default(name):
                continue
            lines.append("")
            lines.append("[hub.auth]")
            lines.append(f"max_failures = {auth.max_failures}")
            lines.append(f"max_address_failures = {auth.max_address_failures}")
            lines.append(f"lockout = {_toml(format_duration(auth.lockout))}")
            continue
        if value == _field_default(name):
            continue
        lines.append(f"{name} = {_toml_value(value)}")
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
) -> None:
    """Check that the hub database exists and has a workspace, and that the workspace template's
    plugin is installed. What is wrong with one workspace's own connections is only logged: one
    broken workspace must not stop the hub (31.2). Suspended and deleting workspaces are not
    looked at.

    Raises ConfigError with a hint naming `udl hub init` when it has not been initialized."""
    _check_hub_file(settings.hub)
    # (Check the workspace template and its plugin too: a bad workspace_db fails here with
    # its own error, not only when a workspace first starts.)
    template_connections = workspace_connections(settings.hub, "default")
    _check_workspace_connections(settings.hub, "default", template_connections)
    for connection in template_connections:
        registry.get(DATABASES, connection.plugin)
    db = hub_manager(settings.hub, registry, clock=clock)
    try:
        await db.connect()
        workspaces = await db.list_records(Workspace, RecordQuery())
        if not workspaces:
            raise ConfigError("The hub database has no workspaces", hint=_HINT)
        for workspace in workspaces:
            if workspace.status is not WorkspaceStatus.ACTIVE:
                continue
            try:
                connections = connections_for(settings, workspace)
                _check_workspace_connections(settings.hub, workspace.name, connections)
                for connection in connections:
                    registry.get(DATABASES, connection.plugin)
            except UDLError as error:
                log.warning("The workspace %r is not ready: %s", workspace.name, error)
    finally:
        await db.close()


async def has_active_hub_admin(
    settings: Settings,
    registry: PluginRegistry,
    *,
    clock: Clock | None = None,
) -> bool:
    """Whether the hub database has at least one active hub admin account."""
    from udl.people.records import User, UserStatus

    db = hub_manager(settings.hub, registry, clock=clock)
    try:
        await db.connect()
        users = await db.list_records(User, RecordQuery())
        return any(user.hub_admin and user.status is UserStatus.ACTIVE for user in users)
    finally:
        await db.close()


async def init_hub(
    settings: Settings,
    registry: PluginRegistry,
    *,
    workspace: str = "default",
    clock: Clock | None = None,
) -> tuple[Workspace, bool, list[str]]:
    """Create the hub database and the Workspace record named `workspace`, whose database is the
    node's current [db] connections. Returns the stored workspace, whether it was created and
    every workspace's name (on one connection); running it again for a workspace that already
    exists (also under another name, when it was renamed) changes nothing."""
    try:
        candidate = Workspace(name=workspace, node_db=True)
    except ValidationError as e:
        raise ConfigError(f"The workspace name {workspace!r} is not valid: {e}") from e
    plugin_for_url(workspace_url(settings.hub.workspace_db, workspace))
    _check_workspace_connections(settings.hub, workspace, list(settings.db.connections))
    db = hub_manager(settings.hub, registry, clock=clock)
    try:
        await db.connect()
        existing = await db.list_records(Workspace, RecordQuery())
        found = next((one for one in existing if workspace in (one.name, *one.former_names)), None)
        names = {one.name for one in existing}
        if found:
            return found, False, sorted(names)
        stored = await db.upsert_record(candidate)
        names.add(stored.name)
        return stored, True, sorted(names)
    finally:
        await db.close()
