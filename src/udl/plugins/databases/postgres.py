"""
---------------
- postgres.py -
---------------

PostgreSQL, through psycopg (udl's `postgres` extra): a database several machines can share
"""

# System Imports
import logging
from collections.abc import Callable
from typing import ClassVar

# Package Imports
from sqlalchemy import Connection, event, func, select
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import ConnectionPoolEntry

# Local Imports
from udl.config import DBConnectionConfig
from udl.errors import ConfigError
from udl.plugins.requirements import Requirement

from .sqlalchemy import SQLAlchemyDatabase, udl_table_names

_DRIVER = "postgresql+psycopg"
# The backend names of PostgreSQL URLs ("postgres://" is libpq's spelling, which SQLAlchemy no
# longer takes).
_BACKENDS = ("postgresql", "postgres")
# The advisory lock udls hold while they migrate a database: any number will do, as long as
# every udl uses the same one ("udl.sch" in ASCII).
_SCHEMA_LOCK = 0x75_64_6C_2E_73_63_68

log = logging.getLogger(__name__)


def _search_path_listener(schema: str) -> Callable[[DBAPIConnection, ConnectionPoolEntry], None]:
    """A connection event listener that sets `search_path` to `schema` on every connection."""
    from psycopg import sql

    def set_search_path(dbapi_connection: DBAPIConnection, _: ConnectionPoolEntry) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            # (Committed here, not left to the connection's first transaction: PostgreSQL undoes
            # a SET when its transaction rolls back, and a pooled connection would lose the
            # search_path for good.)
            dbapi_connection.commit()
        finally:
            cursor.close()

    return set_search_path


class PostgresPlugin(SQLAlchemyDatabase):
    """A PostgreSQL database, e.g. `postgresql://udl@nas/udl`.

    Whichever driver the URL names, udl uses psycopg's async one. udl's tables go in the
    database's default schema; to keep them apart, give udl's user a schema of its own (or add
    `?options=-csearch_path%3Dudl` to the URL), or name one with `?udl_schema=ws_acme`: udl
    creates it if it is missing and sets `search_path` to it on every connection.
    """

    name = "postgres"
    requires = (
        Requirement.module(
            "psycopg",
            hint="Install udl's postgres extra: `uv sync --all-extras` in udl's project, "
            "or `scripts/install-tool.sh browser,postgres` for the installed udl. The script "
            "replaces that udl, so name every extra you use, and each `--with`.",
        ),
    )

    # How long to wait for the server, in seconds, unless the URL says (connect_timeout):
    # libpq waits for as long as the system does, which can be minutes.
    connect_timeout: ClassVar[float] = 10

    def __init__(self, connection: DBConnectionConfig) -> None:
        super().__init__(connection)
        if self.url.get_backend_name() not in _BACKENDS:
            raise ConfigError(
                f"The database connection {connection.name!r} is not a PostgreSQL URL: "
                f"{self.url.render_as_string()}"
            )
        self.url = self.url.set(drivername=_DRIVER)
        if "connect_timeout" not in self.url.query:
            timeout = str(round(self.connect_timeout))
            self.url = self.url.update_query_dict({"connect_timeout": timeout})
        schema = self.url.query.get("udl_schema")
        self._schema: str | None = None
        if schema is not None:
            if isinstance(schema, tuple):
                raise ConfigError(
                    f"The database connection {connection.name!r} has more than one udl_schema"
                )
            self._schema = schema
            self.url = self.url.difference_update_query(["udl_schema"])

    def _create_engine(self) -> AsyncEngine:
        engine = super()._create_engine()
        if self._schema is not None:
            event.listen(engine.sync_engine, "connect", _search_path_listener(self._schema))
        return engine

    def _lock_schema(self, conn: Connection) -> None:
        conn.execute(select(func.pg_advisory_xact_lock(_SCHEMA_LOCK)))

    async def drop_storage(self) -> None:
        """Drop udl's own tables, leaving the database itself; with a `udl_schema`, also drop
        the schema with RESTRICT (so another application's tables keep it, and that is logged,
        not an error)."""
        from psycopg import sql

        if self._schema is None:
            try:
                async with self.engine.begin() as conn:
                    for table in udl_table_names():
                        await conn.exec_driver_sql(
                            sql.SQL("DROP TABLE IF EXISTS {}")
                            .format(sql.Identifier(table))
                            .as_string()
                        )
                    await conn.exec_driver_sql("DROP FUNCTION IF EXISTS udl_append_only_guard()")
            except SQLAlchemyError as e:
                raise self._error(e) from e
            finally:
                await self.close()
            return
        schema = self._schema
        try:
            async with self.engine.begin() as conn:
                exists = (
                    await conn.exec_driver_sql(
                        sql.SQL("SELECT 1 FROM information_schema.schemata WHERE schema_name = {}")
                        .format(sql.Literal(schema))
                        .as_string()
                    )
                ).scalar()
                if exists is None:
                    return
                for table in udl_table_names():
                    await conn.exec_driver_sql(
                        sql.SQL("DROP TABLE IF EXISTS {}.{}")
                        .format(sql.Identifier(schema), sql.Identifier(table))
                        .as_string()
                    )
                await conn.exec_driver_sql(
                    sql.SQL("DROP FUNCTION IF EXISTS {}.udl_append_only_guard()")
                    .format(sql.Identifier(schema))
                    .as_string()
                )
            # (A separate transaction: udl's tables are gone even when the schema is kept by
            # another application's objects and DROP SCHEMA RESTRICT refuses.)
            try:
                async with self.engine.begin() as conn:
                    await conn.exec_driver_sql(
                        sql.SQL("DROP SCHEMA {} RESTRICT")
                        .format(sql.Identifier(schema))
                        .as_string()
                    )
            except SQLAlchemyError as e:
                sqlstate = getattr(getattr(e, "orig", None), "sqlstate", None)
                if sqlstate != "2BP01":
                    raise self._error(e) from e
                log.warning(
                    "The PostgreSQL schema %r still holds other application's objects, so it "
                    "is kept; udl's tables were dropped",
                    schema,
                )
        except SQLAlchemyError as e:
            raise self._error(e) from e
        finally:
            await self.close()

    def _before_migrate(self, conn: Connection) -> None:
        if self._schema is None:
            return
        from psycopg import sql

        statement = sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self._schema))
        conn.exec_driver_sql(statement.as_string())
