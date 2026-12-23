"""
-------------
- sqlite.py -
-------------

The default database: one SQLite file
"""

# System Imports
import asyncio
import contextlib
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

# Package Imports
from sqlalchemy import Connection, event
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

# Local Imports
from udl.config import DBConnectionConfig, expand_path
from udl.errors import ConfigError
from udl.plugins.requirements import Requirement

from .sqlalchemy import SQLAlchemyDatabase

_DRIVER = "sqlite+aiosqlite"


def _no_implicit_transactions(dbapi_connection: Any, _: Any) -> None:
    dbapi_connection.isolation_level = None


def _begin(conn: Connection) -> None:
    if conn.get_execution_options().get("sqlite_immediate", False):
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    else:
        conn.exec_driver_sql("BEGIN")


class SQLitePlugin(SQLAlchemyDatabase):
    """One SQLite file; by default udl.db in the user data dir (see udl.config).

    `~` and `$VARS` in the file's path are expanded, and a sync driver (`sqlite://`) is swapped for
    the async one. `sqlite://` alone is an in-memory database.
    """

    name = "sqlite"
    requires = (Requirement.module("aiosqlite", hint="Install aiosqlite: `uv add aiosqlite`."),)

    def __init__(self, connection: DBConnectionConfig) -> None:
        super().__init__(connection)
        if self.url.get_backend_name() != "sqlite":
            raise ConfigError(
                f"The database connection {connection.name!r} is not a SQLite URL: "
                f"{self.url.render_as_string()}"
            )
        database = self.url.database
        self._file = None if database in (None, "", ":memory:") else expand_path(Path(database))
        self.url = self.url.set(
            drivername=_DRIVER, database=str(self._file) if self._file else database
        )

    def _create_engine(self) -> AsyncEngine:
        connect_args = self._sqlite_connect_args()
        if self._file is None:
            engine = create_async_engine(self.url, connect_args=connect_args)
        else:
            # One connection, shared in turn: SQLite allows one writer at a time, and concurrent
            # transactions on separate connections can fail with "database is locked".
            engine = create_async_engine(
                self.url, pool_size=1, max_overflow=0, connect_args=connect_args
            )
        # The sqlite3 module only begins a transaction before INSERT/UPDATE/DELETE, so schema
        # changes would be committed as they run. Let SQLAlchemy begin every transaction instead,
        # so a migration that fails leaves nothing behind. (The recipe from SQLAlchemy's docs:
        # "Serializable isolation / Savepoints / Transactional DDL".)
        event.listen(engine.sync_engine, "connect", _no_implicit_transactions)
        event.listen(engine.sync_engine, "begin", _begin)
        return engine

    @asynccontextmanager
    async def _schema_write_transaction(self) -> AsyncGenerator[AsyncConnection]:
        async with self.engine.connect() as conn:
            immediate = await conn.execution_options(sqlite_immediate=True)
            async with immediate.begin():
                yield immediate

    async def connect(self) -> None:
        if self._file is not None:
            await asyncio.to_thread(_create, self._file)
        await super().connect()

    async def drop_storage(self) -> None:
        if self._file is None:
            return
        await self.close()
        for suffix in ("", "-wal", "-shm", "-journal"):
            await asyncio.to_thread(Path(f"{self._file}{suffix}").unlink, missing_ok=True)


def _create(path: Path) -> None:
    """Create the database file at `path` (and its directory) unless it exists. SQLite would
    create the file, but not the directory, and both readable by everyone: they are the owner's
    alone, as the file holds the download history (SQLite gives its journals the same mode)."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(FileExistsError):  # (kept as it is: its owner may share it)
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
