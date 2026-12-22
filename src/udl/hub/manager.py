"""
--------------
- manager.py -
--------------

The hub's databases: its own (hub-level records only) and each workspace's (from the
workspace_db template, never hub-level records)
"""

# Package Imports
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

# Local Imports
from udl.clock import Clock
from udl.config import DBConnectionConfig, DBSettings
from udl.db.manager import DBManager
from udl.db.records import RecordScope
from udl.errors import ConfigError
from udl.plugins.registry import PluginRegistry

from .config import HubSettings, workspace_url

_PLUGINS = {"sqlite": "sqlite", "postgresql": "postgres", "mongodb": "mongodb"}


def hub_manager(
    hub: HubSettings, registry: PluginRegistry, *, clock: Clock | None = None
) -> DBManager:
    """The hub's own databases: they keep hub-level records (RecordScope.HUB) only."""
    return DBManager(DBSettings(connections=hub.db), registry, clock=clock, scope=RecordScope.HUB)


def plugin_for_url(url: str) -> str:
    """The database plugin a URL names: sqlite, postgres or mongodb."""
    try:
        backend = make_url(url).get_backend_name()
    except ArgumentError as e:
        raise ConfigError(f"workspace_db is not a database URL: {e}") from e
    try:
        return _PLUGINS[backend]
    except KeyError:
        raise ConfigError(
            f"workspace_db names no database plugin for {backend!r}",
            hint="Use a sqlite://, postgresql:// or mongodb:// URL.",
        ) from None


def workspace_connections(hub: HubSettings, workspace: str) -> list[DBConnectionConfig]:
    """The connections to a workspace's database, from the hub's workspace_db template."""
    url = workspace_url(hub.workspace_db, workspace)
    return [DBConnectionConfig(name="workspace", plugin=plugin_for_url(url), url=url, primary=True)]


def workspace_manager(
    hub: HubSettings, workspace: str, registry: PluginRegistry, *, clock: Clock | None = None
) -> DBManager:
    """A workspace's databases: they keep its records, never hub-level ones."""
    return DBManager(
        DBSettings(connections=workspace_connections(hub, workspace)),
        registry,
        clock=clock,
        scope=RecordScope.CONFIG,
    )
