"""
---------------
- databases.py -
---------------

The database plugins the tests run on: each plugin's name, its class, and the URL of a fresh,
empty database for it (from the fixture named in `CONNECTIONS`; a test that needs a server skips
when there is none to use)
"""

# System Imports
from collections.abc import Awaitable, Callable, Sequence

# Package Imports
import pytest

# Local Imports
from udl.config import DBConnectionConfig
from udl.db.records import Record
from udl.plugins.databases.base import DatabasePlugin
from udl.plugins.databases.memory import MemoryDatabase
from udl.plugins.databases.mongodb import MongoDBPlugin
from udl.plugins.databases.postgres import PostgresPlugin
from udl.plugins.databases.sqlite import SQLitePlugin

# The URL of a fresh, empty database for each plugin. Those that need a server get one from its
# fixture (tests/conftest.py), which skips them when there is no server to use.
CONNECTIONS: dict[str, Callable[[pytest.FixtureRequest], str]] = {
    "memory": lambda _: "memory://",
    "sqlite": lambda request: f"sqlite+aiosqlite:///{request.getfixturevalue('tmp_path')}/udl.db",
    "postgres": lambda request: request.getfixturevalue("postgres_url"),
    "mongodb": lambda request: request.getfixturevalue("mongodb_emptied_url"),
}

type OlderRecordHook = Callable[[type[Record], Record, Sequence[str]], Awaitable[None]]
"""Stores a record as an older udl did, without the named indexed fields."""

PLUGINS: dict[str, type[DatabasePlugin]] = {
    "memory": MemoryDatabase,
    "sqlite": SQLitePlugin,
    "postgres": PostgresPlugin,
    "mongodb": MongoDBPlugin,
}


def connection_for(
    request: pytest.FixtureRequest,
    plugin: str,
    *,
    name: str = "local",
    primary: bool = True,
) -> DBConnectionConfig:
    """A connection to a fresh, empty database of `plugin`, for this test's `request`."""
    return DBConnectionConfig(
        name=name, plugin=plugin, url=CONNECTIONS[plugin](request), primary=primary
    )


class BatchRecordingSQLite(SQLitePlugin):
    """SQLite that keeps every batch written through `upsert_records`, and can fail one."""

    def __init__(self, connection: DBConnectionConfig) -> None:
        super().__init__(connection)
        self.batches: list[list[Record]] = []
        self.batch_error: Callable[[list[Record]], Exception | None] | None = None

    async def upsert_records[R: Record](self, records: Sequence[R]) -> list[R]:
        batch: list[Record] = list(records)
        self.batches.append(batch)
        if self.batch_error is not None:
            error = self.batch_error(batch)
            if error is not None:
                raise error
        return await super().upsert_records(records)
