"""
-----------------
- sqlalchemy.py -
-----------------

SQLAlchemyDatabase: the base for SQL database plugins, usable with any async SQLAlchemy URL.

The domain models are mapped onto tables of udl's own (the *Table classes), in a registry of their
own so they never mix with other SQLModel tables. A SQL plugin is then mostly a name, a URL scheme
and a driver dependency.

Records (udl.db.records) have a table per kind, named after it: the record's id and times, a
column per indexed field (with an index each, and the kind's unique constraints), and its own
fields as JSON (`data`). A kind's table is made by migrate() for the kinds udl knows, or the
first time a record of the kind is used, so a new kind needs no migration. A table that is
already there gets any indexed column it lacks (filled from the record's `data`), and any index
or unique constraint of the kind it lacks, added in the same transaction (32.13).

Schema versioning: the schema_version table holds the version of udl's tables in the database.
migrate() (run by connect()) creates a new database at the current version, and brings one made
by an older udl up to date by running the `migrations` it lacks, all in one transaction. So a
change to the tables needs a migration appended to SQLAlchemyDatabase.migrations.
"""

# System Imports
import asyncio
import enum
import logging
import re
import sqlite3
from collections.abc import AsyncGenerator, Callable, Iterable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, Final
from uuid import UUID, uuid4

# Package Imports
import aiosqlite
import sqlalchemy as sa
from pydantic import AwareDatetime, TypeAdapter
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    Connection,
    DateTime,
    Dialect,
    MetaData,
    Row,
    Table,
    TypeDecorator,
    UniqueConstraint,
    Uuid,
    func,
    insert,
    or_,
)
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.orm import declared_attr, registry
from sqlalchemy.sql.elements import conv
from sqlmodel import Field, SQLModel, col, delete, select, update
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.sqltypes import AutoString

# Local Imports
from udl.chains.models import TagChain
from udl.config import DBConnectionConfig
from udl.db.models import (
    DownloadQuery,
    DownloadRecord,
    JobStatus,
    JsonObject,
    Outcome,
    Site,
    SiteQuery,
    Strategy,
    StrategySource,
    utcnow,
)
from udl.db.records import Lease, Record, RecordQuery, indexed_type, record_kinds
from udl.errors import ConfigError, DatabaseError, DuplicateKey, ErrorInfo

from .base import DatabasePlugin

log = logging.getLogger(__name__)

CLOSE_OPENING_SECONDS: Final = 5.0
"""How long close() waits for a connection opening that was abandoned to finish."""

type Migration = Callable[[Connection], None]
"""A step that upgrades the schema by one version, e.g. `conn.exec_driver_sql("ALTER TABLE …")`."""

# ---------------------------------------------------------------------------------------------
# Column types: store the domain models' Python types faithfully
# ---------------------------------------------------------------------------------------------


class UTCDateTime(TypeDecorator[datetime]):
    """An aware datetime, stored in UTC (SQLite keeps no timezone, so it is put back on load)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return value.astimezone(UTC) if value is not None else None

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class PathType(TypeDecorator[Path]):
    """A filesystem path, stored as text."""

    impl = AutoString
    cache_ok = True

    def process_bind_param(self, value: Path | None, dialect: Dialect) -> str | None:
        return str(value) if value is not None else None

    def process_result_value(self, value: str | None, dialect: Dialect) -> Path | None:
        return Path(value) if value is not None else None


class PydanticJSON(TypeDecorator[Any]):
    """A JSON column, (de)serialised through a Pydantic type, so it loads as that type."""

    impl = JSON
    cache_ok = True

    def __init__(self, pydantic_type: Any) -> None:
        super().__init__(none_as_null=True)
        self.pydantic_type = pydantic_type  # part of the statement cache key
        self._adapter = TypeAdapter[Any](pydantic_type)

    def process_bind_param(self, value: Any, dialect: Dialect) -> Any:
        return None if value is None else self._adapter.dump_python(value, mode="json")

    def process_result_value(self, value: Any, dialect: Dialect) -> Any:
        return None if value is None else self._adapter.validate_python(value)


# ---------------------------------------------------------------------------------------------
# Tables: the domain models plus primary keys, constraints and column types
# ---------------------------------------------------------------------------------------------

_registry = registry()


class _Table(SQLModel, registry=_registry):
    # SiteTable -> site, DownloadRecordTable -> download_record. (SQLModel types __tablename__
    # as a plain declared_attr, which no override can match.)
    @declared_attr.directive
    def __tablename__(cls) -> str:  # noqa: N805  # pyright: ignore[reportIncompatibleVariableOverride]
        return re.sub(r"(?<!^)(?=[A-Z])", "_", cls.__name__.removesuffix("Table")).lower()


class SiteTable(Site, _Table, table=True):
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    key: str = Field(min_length=1, unique=True)
    default_output_dir: Path | None = Field(default=None, sa_type=PathType)
    created_at: AwareDatetime = Field(default_factory=utcnow, sa_type=UTCDateTime)
    updated_at: AwareDatetime = Field(default_factory=utcnow, sa_type=UTCDateTime)


class StrategyTable(Strategy, _Table, table=True):
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    site_key: str = Field(min_length=1, foreign_key="site.key", index=True)
    options: JsonObject = Field(default_factory=dict, sa_type=PydanticJSON(JsonObject))
    chain: TagChain | None = Field(default=None, sa_type=PydanticJSON(TagChain))
    source: StrategySource = Field(sa_type=AutoString)
    last_success_at: AwareDatetime | None = Field(default=None, sa_type=UTCDateTime)
    last_error: ErrorInfo | None = Field(default=None, sa_type=PydanticJSON(ErrorInfo))


class DownloadRecordTable(DownloadRecord, _Table, table=True):
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    site_key: str = Field(min_length=1, index=True)
    status: JobStatus = Field(default=JobStatus.QUEUED, sa_type=AutoString)
    output_dir: Path | None = Field(default=None, sa_type=PathType)
    files: list[Path] = Field(default_factory=list, sa_type=PydanticJSON(list[Path]))
    size_bytes: int = Field(default=0, ge=0, sa_type=BigInteger)
    started_at: AwareDatetime = Field(default_factory=utcnow, sa_type=UTCDateTime, index=True)
    finished_at: AwareDatetime | None = Field(default=None, sa_type=UTCDateTime)
    error: ErrorInfo | None = Field(default=None, sa_type=PydanticJSON(ErrorInfo))


class SchemaVersionTable(_Table, table=True):
    """The version of udl's tables in this database (a single row)."""

    id: int = Field(default=1, primary_key=True)
    version: int


# ---------------------------------------------------------------------------------------------
# Migrations: migrations[n] upgrades the schema from version n + 1 to n + 2
# ---------------------------------------------------------------------------------------------


def _add_strategy_chains(conn: Connection) -> None:
    """Version 2: strategies get a tag chain (a JSON column)."""
    conn.exec_driver_sql(f"ALTER TABLE strategy ADD COLUMN chain {JSON().compile(conn.dialect)}")


def _add_records(conn: Connection) -> None:
    """Version 3: records, a table per kind (which migrate() makes for every kind it knows)."""


def _site(row: SiteTable) -> Site:
    return Site.model_validate(row, from_attributes=True)


def _strategy(row: StrategyTable) -> Strategy:
    return Strategy.model_validate(row, from_attributes=True)


def _download(row: DownloadRecordTable) -> DownloadRecord:
    return DownloadRecord.model_validate(row, from_attributes=True)


# ---------------------------------------------------------------------------------------------
# Records: a table per kind
# ---------------------------------------------------------------------------------------------

_records = MetaData()


def record_table(kind: type[Record]) -> Table:
    """The table of a kind of record: its id and times, a column per indexed field (each with
    an index) under the kind's unique constraints, and its own fields as JSON (`data`)."""
    if (table := _records.tables.get(f"record_{kind.kind}")) is not None:
        return table
    indexed: list[Column[Any]] = []
    for name in kind.indexed:
        python_type, nullable = indexed_type(kind, name)
        indexed.append(Column(name, _column_type(python_type), nullable=nullable, index=True))
    return Table(
        f"record_{kind.kind}",
        _records,
        Column("id", Uuid(), primary_key=True),
        Column("created_at", UTCDateTime(), nullable=False, index=True),
        Column("updated_at", UTCDateTime(), nullable=False),
        *indexed,
        Column("data", JSON(), nullable=False),
        *(
            UniqueConstraint(
                *together,
                name=conv(f"uq_record_{kind.kind}_{'_'.join(together)}"),
            )
            for together in kind.unique
        ),
    )


def udl_table_names() -> list[str]:
    """The names of udl's own tables, dependents first (the order to drop them in)."""
    names = [table.name for table in reversed(_registry.metadata.sorted_tables)]
    names.extend(record_table(kind).name for kind in record_kinds())
    return names


def _column_type(python_type: type) -> Any:
    if python_type is bool:
        return Boolean()
    if python_type is int:
        return BigInteger()
    if python_type is UUID:
        return Uuid()
    if python_type is datetime:
        return UTCDateTime()
    return AutoString()  # (text, and enums of text)


def _column_value(value: Any) -> Any:
    return value.value if isinstance(value, enum.Enum) else value


def _record_row(record: Record) -> dict[str, Any]:
    """`record` as its table's row."""
    return {
        "id": record.id,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        **{name: _column_value(getattr(record, name)) for name in record.indexed},
        "data": record.model_dump(mode="json", include=set(record.own_fields())),
    }


def _record[R: Record](kind: type[R], row: Row[Any]) -> R:
    """The record a row of its kind's table holds."""
    return kind.model_validate(
        {**row.data, "id": row.id, "created_at": row.created_at, "updated_at": row.updated_at}
    )


class _StoppableConnection(aiosqlite.Connection):
    """An aiosqlite connection that may be closed after it was stopped.

    aiosqlite's own `close()` then drops the sqlite3 connection without closing it, and waits for
    a second stop that its ended thread never answers. Here there is one stop, and closing waits
    for it: the thread closes the sqlite3 connection before it ends."""

    def __init__(self, connector: Callable[[], sqlite3.Connection]) -> None:
        super().__init__(connector, iter_chunk_size=64)
        self._stopped: asyncio.Future[object] | None = None

    def stop(self) -> asyncio.Future[object] | None:
        if self._stopped is None:
            self._stopped = super().stop()  # pyright: ignore[reportUnknownMemberType] - (untyped aiosqlite)
        return self._stopped

    async def close(self) -> None:
        if self._stopped is None:
            await super().close()
        elif self._thread.is_alive():
            await asyncio.shield(self._stopped)


# ---------------------------------------------------------------------------------------------
# The plugin
# ---------------------------------------------------------------------------------------------


class SQLAlchemyDatabase(DatabasePlugin):
    """A SQL database reached through an async SQLAlchemy URL, e.g. `sqlite+aiosqlite:///udl.db`.

    Each instance owns its own engine (created by connect()), so several can coexist.
    """

    # migrations[n] upgrades the schema from version n + 1 to n + 2.
    migrations: ClassVar[Sequence[Migration]] = (_add_strategy_chains, _add_records)

    def __init__(self, connection: DBConnectionConfig) -> None:
        super().__init__(connection)
        try:
            self.url: URL = make_url(connection.url)
        except ArgumentError as e:
            raise ConfigError(
                f"The database connection {connection.name!r} has an invalid URL: {e}"
            ) from e
        self._engine: AsyncEngine | None = None
        self._aiosqlite_connections: list[aiosqlite.Connection] = []
        self._openings: set[asyncio.Task[aiosqlite.Connection]] = set()
        self._closing: bool = False
        self._record_tables: set[str] = set()  # the kinds whose tables are known to be made

    @property
    def schema_version(self) -> int:
        """The schema version this code creates and uses."""
        return 1 + len(self.migrations)

    def _sqlite_connect_args(self) -> dict[str, object]:
        """Make SQLAlchemy's aiosqlite connections through a creator that keeps their worker
        threads from outliving a failed or cancelled connect."""
        if self.url.get_backend_name() != "sqlite":
            return {}

        open_database: Callable[..., sqlite3.Connection] = sqlite3.connect

        async def connect(database: str | Path, **kwargs: object) -> aiosqlite.Connection:
            connection = _StoppableConnection(lambda: open_database(database, **kwargs))
            connection._thread.daemon = True  # pyright: ignore[reportPrivateUsage] - (SQLAlchemy does the same)
            self._aiosqlite_connections.append(connection)
            opening = asyncio.ensure_future(connection)
            self._openings.add(opening)
            abandoned = False

            def opened(task: asyncio.Task[aiosqlite.Connection]) -> None:
                self._openings.discard(task)
                error = task.exception() if not task.cancelled() else None
                if abandoned or error is not None:
                    # (A cancellation inside aiosqlite's own `_connect` loses the opened sqlite3
                    # connection: it sets `_connection = None` after queueing the close. The
                    # open runs in a task of its own, which is never cancelled, and closes the
                    # connection as soon as it has one. Reading the error keeps an abandoned
                    # opening that failed from logging "Task exception was never retrieved".)
                    connection.stop()

            opening.add_done_callback(opened)
            try:
                await asyncio.shield(opening)
            except BaseException:
                abandoned = True
                if opening.done():
                    connection.stop()
                raise
            if self._closing:
                connection.stop()
                raise DatabaseError(f"The {self.connection.name!r} database is closed")
            self._aiosqlite_connections = [
                one
                for one in self._aiosqlite_connections
                if one is connection or one._thread.is_alive()  # pyright: ignore[reportPrivateUsage] - (no public check)
            ]
            if connection not in self._aiosqlite_connections:
                self._aiosqlite_connections.append(connection)
            return connection

        return {"async_creator_fn": connect}

    async def _join_aiosqlite(self, connection: aiosqlite.Connection) -> None:
        thread = connection._thread  # pyright: ignore[reportPrivateUsage] - (no public wait)
        if thread.is_alive():
            # (A connection checked out of the pool is not closed by `dispose()`: ask it to stop
            # first, or its worker would wait out the whole join.)
            connection.stop()  # pyright: ignore[reportUnknownMemberType] - (untyped aiosqlite)
        await asyncio.to_thread(thread.join, 5)
        if thread.is_alive():
            log.warning(
                "An aiosqlite worker thread of the %r database did not end within 5 seconds",
                self.connection.name,
            )

    def _create_engine(self) -> AsyncEngine:
        """Subclasses can tune the engine (pooling, dialect options) here."""
        return create_async_engine(self.url, connect_args=self._sqlite_connect_args())

    @property
    def engine(self) -> AsyncEngine:
        if self._engine is None:
            raise DatabaseError(f"The {self.connection.name!r} database is not connected")
        return self._engine

    async def connect(self) -> None:
        if self._engine is None:
            self._engine = self._create_engine()
        try:
            await self.migrate()
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        self._closing = True
        try:
            if self._openings:
                _, pending = await asyncio.wait(set(self._openings), timeout=CLOSE_OPENING_SECONDS)
                if pending:
                    log.warning(
                        "A connection opening of the %r database did not end within %s seconds",
                        self.connection.name,
                        CLOSE_OPENING_SECONDS,
                    )
            try:
                if self._engine is not None:
                    await self._engine.dispose()
                    self._engine = None
            finally:
                connections, self._aiosqlite_connections = self._aiosqlite_connections, []
                for connection in connections:
                    await self._join_aiosqlite(connection)
        finally:
            self._closing = False

    async def migrate(self) -> None:
        try:
            if await self._schema_is_current_async():
                self._record_tables.update(kind.kind for kind in record_kinds())
                return
            async with self._schema_write_transaction() as conn:
                await conn.run_sync(self._migrate)
        except SQLAlchemyError as e:
            raise self._error(e) from e

    async def _schema_is_current_async(self) -> bool:
        """Look, in an ordinary transaction, whether the database needs no migration or
        record-table change at all (a read-only pass, so an up-to-date SQLite file takes no
        write lock)."""
        async with self.engine.begin() as conn:
            return await conn.run_sync(self._schema_is_current)

    @asynccontextmanager
    async def _schema_write_transaction(self) -> AsyncGenerator[AsyncConnection]:
        """A transaction for changing the schema. SQLite overrides it to take the write lock
        from the start (`BEGIN IMMEDIATE`), so a second process waits and then finds nothing
        left to do."""
        async with self.engine.begin() as conn:
            yield conn

    def _schema_is_current(self, conn: Connection) -> bool:
        """Whether `conn`'s schema is at the current version and every record table has all
        its columns, indexes and unique constraints (read-only)."""
        schema = _current_schema(conn)
        if conn.dialect.name == "postgresql" and schema is None:
            return False
        versions = _registry.metadata.tables[SchemaVersionTable.__tablename__]
        if not sa.inspect(conn).has_table(versions.name, schema=schema):
            return False
        stored: int | None = conn.execute(select(versions.c.version)).scalar_one_or_none()
        if stored != self.schema_version:
            return False
        kinds = list(record_kinds())
        columns, existing = _inspect_tables(conn, kinds)
        for kind in kinds:
            table = record_table(kind)
            present = columns.get(table.name)
            if present is None or any(column.name not in present for column in table.columns):
                return False
            if not self._indexes_current(conn, table, existing.get(table.name, _Existing())):
                return False
            if kind.append_only and not self._append_only_triggers_current(conn, table):
                return False
        return True

    def _migrate(self, conn: Connection) -> None:
        self._lock_schema(conn)
        self._before_migrate(conn)
        if self._schema_is_current(conn):
            self._record_tables.update(kind.kind for kind in record_kinds())
            return
        versions = _registry.metadata.tables[SchemaVersionTable.__tablename__]
        versions.create(conn, checkfirst=True)
        stored: int | None = conn.execute(select(versions.c.version)).scalar_one_or_none()
        if stored is None:
            _registry.metadata.create_all(conn)
            conn.execute(insert(versions).values(id=1, version=self.schema_version))
        else:
            self._upgrade(conn, stored)
        self._make_record_tables(conn, record_kinds())

    def _upgrade(self, conn: Connection, stored: int) -> None:
        """Bring a database at schema version `stored` up to date."""
        name = self.connection.name
        versions = _registry.metadata.tables[SchemaVersionTable.__tablename__]
        if stored > self.schema_version:
            raise DatabaseError(
                f"The {name!r} database has schema version {stored}, but this udl only knows "
                f"versions up to {self.schema_version}",
                hint="Upgrade udl to use this database.",
            )
        for version in range(stored + 1, self.schema_version + 1):
            log.info("Migrating the %r database to schema version %d", name, version)
            try:
                self.migrations[version - 2](conn)
            except Exception as e:
                raise DatabaseError(
                    f"Could not migrate the {name!r} database to schema version {version}: {e}"
                ) from e
            conn.execute(update(versions).values(version=version))

    def _make_record_tables(self, conn: Connection, kinds: Iterable[type[Record]]) -> None:
        kinds = list(kinds)
        columns, existing = _inspect_tables(conn, kinds)
        for kind in kinds:
            table = record_table(kind)
            present = columns.get(table.name)
            if present is None:
                table.create(conn, checkfirst=True)
            else:
                self._update_record_table(
                    conn, kind, table, present, existing.get(table.name, _Existing())
                )
            if kind.append_only:
                self._ensure_append_only_triggers(conn, table)
        self._record_tables.update(kind.kind for kind in kinds)

    def _update_record_table(
        self,
        conn: Connection,
        kind: type[Record],
        table: Table,
        present: set[str],
        existing: _Existing,
    ) -> None:
        """Give a record table that is already there each indexed column it lacks, filled from
        the records' `data`, and each index and unique constraint the kind has."""
        missing = [name for name in kind.indexed if name not in present]
        changes: list[str] = []
        if missing:
            preparer = conn.dialect.identifier_preparer
            table_sql = preparer.quote(table.name)
            for name in missing:
                type_sql = table.c[name].type.compile(dialect=conn.dialect)
                conn.exec_driver_sql(
                    f"ALTER TABLE {table_sql} ADD COLUMN {preparer.quote(name)} {type_sql}"
                )
            self._fill_columns(conn, kind, table, missing)
            changes.append(f"the new column{'s' if len(missing) != 1 else ''} {', '.join(missing)}")
        changes.extend(self._add_indexes(conn, table, existing))
        if changes:
            log.info(
                "The %r database's %s table got %s",
                self.connection.name,
                table.name,
                ", ".join(changes),
            )

    def _fill_columns(
        self, conn: Connection, kind: type[Record], table: Table, missing: list[str]
    ) -> None:
        """Fill the newly added columns of `table` from each row's `data`, in batches."""
        batch = 500
        last: UUID | None = None
        while True:
            statement = sa.select(table).order_by(table.c.id).limit(batch)
            if last is not None:
                statement = statement.where(table.c.id > last)
            rows = conn.execute(statement).all()
            if not rows:
                break
            for row in rows:
                last = row.id
                try:
                    record = _record(kind, row)
                except (TypeError, ValueError) as e:  # (a row that cannot be read keeps NULL)
                    log.warning(
                        "The %s record %s could not be read while adding its columns (%s); "
                        "it keeps NULL",
                        kind.kind,
                        row.id,
                        type(e).__name__,
                    )
                    continue
                values = {name: _column_value(getattr(record, name)) for name in missing}
                if all(value is None for value in values.values()):
                    continue
                conn.execute(sa.update(table).where(table.c.id == row.id).values(values))
            if len(rows) < batch:
                break

    def _add_indexes(self, conn: Connection, table: Table, existing: _Existing) -> list[str]:
        """Make each index and unique constraint `table` does not have yet; return a
        description of each."""
        added: list[str] = []
        for index in list(table.indexes):
            if index.name is None:
                continue
            name = str(index.name)
            columns = [column.name for column in index.columns]
            if self._index_present(
                conn, columns, unique=bool(index.unique), name=name, existing=existing
            ):
                continue
            index.create(conn)
            added.append(f"the index {name}")
        for constraint in list(table.constraints):
            if not isinstance(constraint, UniqueConstraint) or not isinstance(constraint.name, str):
                continue
            name = str(constraint.name)
            columns = [column.name for column in constraint.columns]
            if self._index_present(conn, columns, unique=True, name=name, existing=existing):
                continue
            try:
                _create_index(conn, table, constraint.name, columns, unique=True)
            except IntegrityError as e:
                fields = ", ".join(columns)
                raise DatabaseError(
                    f"The {self.connection.name!r} database cannot add the unique rule on "
                    f"{fields} to {table.name}: two rows have the same {fields}",
                    hint=(
                        f"Remove one of the two rows in {table.name} with the same {fields}, "
                        f"then open the {self.connection.name!r} database again."
                    ),
                ) from e
            added.append(f"the unique index {name}")
        return added

    async def _records_of(self, kind: type[Record]) -> Table:
        """The table of `kind`, made first if it is not yet (a kind udl did not know when it
        migrated the database)."""
        if kind.kind not in self._record_tables:
            try:
                if await self._record_current_async(kind):
                    self._record_tables.add(kind.kind)
                else:
                    async with self._schema_write_transaction() as conn:
                        await conn.run_sync(self._lock_schema)
                        await conn.run_sync(self._make_record_tables, [kind])
            except SQLAlchemyError as e:
                raise self._error(e) from e
        return record_table(kind)

    async def _record_current_async(self, kind: type[Record]) -> bool:
        """Look, in an ordinary transaction, whether `kind`'s table has all its columns,
        indexes and unique constraints (read-only, so no write lock is taken when it has)."""
        async with self.engine.begin() as conn:
            return await conn.run_sync(self._record_current, kind)

    def _record_current(self, conn: Connection, kind: type[Record]) -> bool:
        table = record_table(kind)
        columns, existing = _inspect_tables(conn, [kind])
        present = columns.get(table.name)
        if present is None or any(column.name not in present for column in table.columns):
            return False
        if not self._indexes_current(conn, table, existing.get(table.name, _Existing())):
            return False
        return not kind.append_only or self._append_only_triggers_current(conn, table)

    def _indexes_current(self, conn: Connection, table: Table, existing: _Existing) -> bool:
        for index in table.indexes:
            if index.name is None:
                continue
            if not self._index_present(
                conn,
                [column.name for column in index.columns],
                unique=bool(index.unique),
                name=str(index.name),
                existing=existing,
            ):
                return False
        for constraint in table.constraints:
            if not isinstance(constraint, UniqueConstraint) or not isinstance(constraint.name, str):
                continue
            if not self._index_present(
                conn,
                [column.name for column in constraint.columns],
                unique=True,
                name=str(constraint.name),
                existing=existing,
            ):
                return False
        return True

    def _append_only_triggers_current(self, conn: Connection, table: Table) -> bool:
        """Whether `table` has the triggers that refuse an update or an early delete on
        PostgreSQL and SQLite."""
        name = conn.dialect.name
        schema = _current_schema(conn)
        trigger = _trigger_name(table)
        has_keep_until = "keep_until" in table.columns
        if name == "postgresql":
            found = conn.execute(
                sa.text(
                    "SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relname = :table AND n.nspname = :schema AND t.tgname = :trigger "
                    "AND NOT t.tgisinternal"
                ),
                {"table": table.name, "schema": schema, "trigger": trigger},
            ).first()
            if found is None:
                return False
            source = conn.execute(
                sa.text(
                    "SELECT p.prosrc FROM pg_proc p "
                    "JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE p.proname = 'udl_append_only_guard' AND n.nspname = :schema"
                ),
                {"schema": schema},
            ).scalar_one_or_none()
            return isinstance(source, str) and "to_jsonb" in source
        if name == "sqlite":
            rows = conn.execute(
                sa.text(
                    "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' "
                    "AND name IN (:update_name, :delete_name)"
                ),
                {"update_name": trigger, "delete_name": f"{trigger}_delete"},
            ).all()
            found = {row[0]: (row[1] or "") for row in rows}
            if set(found) != {trigger, f"{trigger}_delete"}:
                return False
            return ("keep_until" in found[f"{trigger}_delete"]) == has_keep_until
        return True

    def _ensure_append_only_triggers(self, conn: Connection, table: Table) -> None:
        """Install (or replace) the triggers that refuse an update or an early delete on
        PostgreSQL and SQLite."""
        name = conn.dialect.name
        if name not in ("postgresql", "sqlite"):
            return
        preparer = conn.dialect.identifier_preparer
        table_sql = preparer.quote(table.name)
        trigger = _trigger_name(table)
        trigger_sql = preparer.quote(trigger)
        delete_trigger_sql = preparer.quote(f"{trigger}_delete")
        if name == "postgresql":
            conn.exec_driver_sql(
                """
                CREATE OR REPLACE FUNCTION udl_append_only_guard() RETURNS trigger
                LANGUAGE plpgsql AS $$
                DECLARE
                    kept text;
                BEGIN
                    IF TG_OP = 'UPDATE' THEN
                        RAISE EXCEPTION 'audit records are append-only'
                            USING ERRCODE = 'check_violation';
                    END IF;
                    -- (A table without keep_until, such as contents or checkpoints: kept always.)
                    kept := to_jsonb(OLD) ->> 'keep_until';
                    IF kept IS NULL OR kept::timestamptz > now() THEN
                        RAISE EXCEPTION 'audit record is kept'
                            USING ERRCODE = 'check_violation';
                    END IF;
                    RETURN OLD;
                END;
                $$
                """
            )
            conn.exec_driver_sql(f"DROP TRIGGER IF EXISTS {trigger_sql} ON {table_sql}")
            conn.exec_driver_sql(
                f"CREATE TRIGGER {trigger_sql} BEFORE UPDATE OR DELETE ON {table_sql} "
                "FOR EACH ROW EXECUTE FUNCTION udl_append_only_guard()"
            )
            return
        conn.exec_driver_sql(f"DROP TRIGGER IF EXISTS {trigger_sql}")
        conn.exec_driver_sql(
            f"CREATE TRIGGER {trigger_sql} BEFORE UPDATE ON {table_sql} FOR EACH ROW "
            "BEGIN SELECT RAISE(ABORT, 'audit records are append-only'); END"
        )
        conn.exec_driver_sql(f"DROP TRIGGER IF EXISTS {delete_trigger_sql}")
        has_keep_until = "keep_until" in table.columns
        when = (
            "WHEN OLD.keep_until IS NULL OR julianday(OLD.keep_until) > julianday('now') "
            if has_keep_until
            else ""
        )
        conn.exec_driver_sql(
            f"CREATE TRIGGER {delete_trigger_sql} BEFORE DELETE ON {table_sql} FOR EACH ROW "
            f"{when}BEGIN SELECT RAISE(ABORT, 'audit record is kept'); END"
        )

    def _index_present(
        self,
        conn: Connection,
        columns: Sequence[str],
        *,
        unique: bool,
        name: str,
        existing: _Existing,
    ) -> bool:
        """Whether an index on `columns` exists. PostgreSQL truncates names over 63 characters,
        so there an index is compared by its columns; SQLite by its name."""
        if conn.dialect.name == "postgresql":
            return (tuple(columns), unique) in existing.signatures
        return name in existing.names

    def _lock_schema(self, conn: Connection) -> None:
        """Keep other udls from migrating the database until `conn`'s transaction ends.
        PostgreSQL takes an advisory lock; SQLite takes its write lock from the start of the
        transaction that changes the schema (`BEGIN IMMEDIATE`, in `sqlite.py`)."""

    def _before_migrate(self, conn: Connection) -> None:
        """Subclasses can make what their schema needs before udl's tables (after the lock)."""

    async def health(self) -> bool:
        if self._engine is None:
            return False
        try:
            async with self._engine.connect() as conn:
                await conn.scalar(select(1))
        except SQLAlchemyError:
            return False
        return True

    def _error(self, e: SQLAlchemyError) -> DatabaseError:
        # The driver's own message: SQLAlchemy's adds the statement and the values in it, which
        # are only logged, since the message reaches API clients.
        log.debug("The %r database failed", self.connection.name, exc_info=e)
        cause = e.orig if isinstance(e, DBAPIError) else e
        return DatabaseError(f"The {self.connection.name!r} database failed: {cause}")

    @asynccontextmanager
    async def _transaction(self) -> AsyncGenerator[AsyncSession]:
        """A session that commits when the block succeeds and rolls back when it raises."""
        try:
            async with AsyncSession(self.engine, expire_on_commit=False) as s, s.begin():
                yield s
        except SQLAlchemyError as e:
            raise self._error(e) from e

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncConnection]:
        """A connection in a transaction that commits when the block succeeds and rolls back
        when it raises."""
        try:
            async with self.engine.begin() as conn:
                yield conn
        except SQLAlchemyError as e:
            raise self._error(e) from e

    async def get_site(self, key: str) -> Site | None:
        async with self._transaction() as s:
            row = (await s.exec(select(SiteTable).where(SiteTable.key == key))).first()
            return _site(row) if row else None

    async def list_sites(self, query: SiteQuery) -> list[Site]:
        statement = select(SiteTable).order_by(col(SiteTable.key))
        if query.search:
            term = query.search.lower()
            statement = statement.where(
                or_(
                    func.lower(col(SiteTable.key)).contains(term, autoescape=True),
                    func.lower(col(SiteTable.name)).contains(term, autoescape=True),
                )
            )
        statement = statement.offset(query.offset).limit(query.limit)
        async with self._transaction() as s:
            return [_site(row) for row in await s.exec(statement)]

    async def upsert_site(self, site: Site) -> Site:
        async with self._transaction() as s:
            found = select(SiteTable).where(SiteTable.key == site.key)
            row = (await s.exec(found)).first()
            if row is None:
                try:
                    async with s.begin_nested():
                        row = SiteTable.model_validate(site.model_dump())
                        s.add(row)
                    return _site(row)
                except IntegrityError:
                    # Another writer stored the site since it was looked for: update theirs.
                    row = (await s.exec(found)).one()
            changes = site.model_dump(exclude={"id", "created_at", "updated_at"})
            row.sqlmodel_update(changes, update={"updated_at": utcnow()})
            return _site(row)

    async def delete_site(self, key: str) -> bool:
        async with self._transaction() as s:
            await s.exec(delete(StrategyTable).where(col(StrategyTable.site_key) == key))
            result = await s.exec(delete(SiteTable).where(col(SiteTable.key) == key))
            return result.rowcount > 0

    async def strategies_for(self, site_key: str) -> list[Strategy]:
        statement = (
            select(StrategyTable)
            .where(StrategyTable.site_key == site_key)
            .order_by(
                col(StrategyTable.priority),
                col(StrategyTable.success_count).desc(),
                col(StrategyTable.id),
            )
        )
        async with self._transaction() as s:
            return [_strategy(row) for row in await s.exec(statement)]

    async def upsert_strategy(self, strategy: Strategy) -> Strategy:
        async with self._transaction() as s:
            site = select(SiteTable.id).where(SiteTable.key == strategy.site_key)
            if (await s.exec(site)).first() is None:
                raise DatabaseError(
                    f"Cannot store a strategy for {strategy.site_key!r}: the site is not stored "
                    f"in the {self.connection.name!r} database"
                )
            row = await s.merge(StrategyTable.model_validate(strategy.model_dump()))
            return _strategy(row)

    async def record_outcome(self, strategy_id: UUID, outcome: Outcome) -> Strategy | None:
        # One UPDATE that does its own arithmetic, so concurrent outcomes are all counted.
        if outcome.ok:
            values: dict[str, Any] = {
                "success_count": StrategyTable.success_count + 1,
                "consecutive_failures": 0,
                "last_success_at": outcome.at,
            }
        else:
            values = {
                "failure_count": StrategyTable.failure_count + 1,
                "consecutive_failures": StrategyTable.consecutive_failures + 1,
                "last_error": outcome.error,
            }
        statement = update(StrategyTable).where(col(StrategyTable.id) == strategy_id)
        async with self._transaction() as s:
            result = await s.exec(statement.values(values))
            if result.rowcount == 0:
                return None
            row = await s.get_one(StrategyTable, strategy_id)
            return _strategy(row)

    async def add_download(self, record: DownloadRecord) -> None:
        async with self._transaction() as s:
            if await s.get(DownloadRecordTable, record.id) is not None:
                raise DatabaseError(f"Download {record.id} is already stored")
            s.add(DownloadRecordTable.model_validate(record.model_dump()))

    async def get_download(self, download_id: UUID) -> DownloadRecord | None:
        async with self._transaction() as s:
            row = await s.get(DownloadRecordTable, download_id)
            return _download(row) if row else None

    async def update_download(self, record: DownloadRecord) -> None:
        async with self._transaction() as s:
            if await s.get(DownloadRecordTable, record.id) is None:
                raise DatabaseError(f"Download {record.id} is not stored")
            await s.merge(DownloadRecordTable.model_validate(record.model_dump()))

    async def list_downloads(self, query: DownloadQuery) -> list[DownloadRecord]:
        statement = select(DownloadRecordTable).order_by(
            col(DownloadRecordTable.started_at).desc(), col(DownloadRecordTable.id).desc()
        )
        if query.site_key is not None:
            statement = statement.where(DownloadRecordTable.site_key == query.site_key)
        if query.status is not None:
            statement = statement.where(DownloadRecordTable.status == query.status)
        statement = statement.offset(query.offset).limit(query.limit)
        async with self._transaction() as s:
            return [_download(row) for row in await s.exec(statement)]

    # -----------------------------------------------------------------------------------------
    # Records
    # -----------------------------------------------------------------------------------------

    async def get_record[R: Record](self, kind: type[R], record_id: UUID) -> R | None:
        table = await self._records_of(kind)
        async with self._connection() as conn:
            row = (await conn.execute(sa.select(table).where(table.c.id == record_id))).first()
        return _record(kind, row) if row is not None else None

    def _record_conditions(
        self, table: Table, kind: type[Record], query: RecordQuery
    ) -> list[Any] | None:
        where = kind.where(query.where)
        among = kind.among(query.among)
        if any(not options for options in among.values()):
            return None
        before = kind.before(query.before)
        conditions: list[Any] = []
        for name, value in where.items():
            conditions.append(table.c[name] == _column_value(value))
        for name, options in among.items():
            values = [_column_value(one) for one in options]
            if None in values:
                rest = [one for one in values if one is not None]
                conditions.append(
                    sa.or_(table.c[name].is_(None), table.c[name].in_(rest))
                    if rest
                    else table.c[name].is_(None)
                )
            else:
                conditions.append(table.c[name].in_(values))
        for name, value in before.items():
            conditions.append(table.c[name] < value)
        if query.since is not None:
            conditions.append(table.c.created_at >= query.since)
        if query.until is not None:
            conditions.append(table.c.created_at < query.until)
        return conditions

    async def list_records[R: Record](self, kind: type[R], query: RecordQuery) -> list[R]:
        table = await self._records_of(kind)
        conditions = self._record_conditions(table, kind, query)
        if conditions is None:
            return []
        field = query.order_field(kind)
        if field is None:
            ordering = [table.c.created_at.desc(), table.c.id.desc()]
        else:
            ordering = [
                sa.desc(table.c[field]).nulls_last(),
                table.c.created_at.desc(),
                table.c.id.desc(),
            ]
        statement = sa.select(table).where(*conditions).order_by(*ordering)
        statement = statement.offset(query.offset).limit(query.limit)
        async with self._connection() as conn:
            return [_record(kind, row) for row in await conn.execute(statement)]

    async def count_records[R: Record](self, kind: type[R], query: RecordQuery) -> int:
        table = await self._records_of(kind)
        conditions = self._record_conditions(table, kind, query)
        if conditions is None:
            return 0
        statement = sa.select(sa.func.count()).select_from(table).where(*conditions)
        async with self._connection() as conn:
            value = (await conn.execute(statement)).scalar_one()
        return int(value)

    async def record_ids(self, kind: type[Record], query: RecordQuery) -> set[UUID]:
        table = await self._records_of(kind)
        conditions = self._record_conditions(table, kind, query)
        if conditions is None:
            return set()
        statement = sa.select(table.c.id).where(*conditions)
        async with self._connection() as conn:
            return {row[0] for row in await conn.execute(statement)}

    async def oldest_record_at[R: Record](
        self, kind: type[R], query: RecordQuery, field: str
    ) -> datetime | None:
        table = await self._records_of(kind)
        conditions = self._record_conditions(table, kind, query)
        if conditions is None:
            return None
        statement = sa.select(sa.func.min(table.c[field])).select_from(table).where(*conditions)
        async with self._connection() as conn:
            value = (await conn.execute(statement)).scalar_one_or_none()
        return value if isinstance(value, datetime) else None

    async def upsert_record[R: Record](self, record: R) -> R:
        return (await self.upsert_records([record]))[0]

    async def update_record(self, record: Record) -> bool:
        kind = type(record)
        table = await self._records_of(kind)
        row = _record_row(record)
        changes = {name: value for name, value in row.items() if name != "id"}
        async with self._connection() as conn:
            try:
                updated = await conn.execute(
                    update(table).where(table.c.id == record.id).values(changes)
                )
            except IntegrityError as e:
                raise DuplicateKey(
                    f"A {kind.kind} record with one of its unique keys "
                    f"({_unique(kind)}) the same is already stored"
                ) from e
        return updated.rowcount > 0

    async def upsert_records[R: Record](self, records: Sequence[R]) -> list[R]:
        if not records:
            return []
        # (The tables are made before the connection is taken: a kind defined after connecting
        # needs a connection of its own to be created in, and there is one to spare.)
        tables = [await self._records_of(type(record)) for record in records]
        # (One connection is one transaction: a batch that fails halfway is rolled back whole.)
        stored: list[R] = []
        async with self._connection() as conn:
            for record, table in zip(records, tables, strict=True):
                stored.append(await self._store(conn, record, table))
        return stored

    async def _store[R: Record](self, conn: AsyncConnection, record: R, table: Table) -> R:
        """Store one record in `table` on `conn`: replaced by id, or inserted, then read back."""
        kind = type(record)
        row = _record_row(record)
        changes = {name: value for name, value in row.items() if name not in ("id", "created_at")}
        stored = sa.select(table).where(table.c.id == record.id)
        try:
            async with conn.begin_nested():
                replaced = await conn.execute(
                    update(table).where(table.c.id == record.id).values(changes)
                )
                if replaced.rowcount == 0:
                    await conn.execute(sa.insert(table).values(row))
        except IntegrityError as e:
            raise DuplicateKey(
                f"A {kind.kind} record with one of its unique keys "
                f"({_unique(kind)}) the same is already stored"
            ) from e
        return _record(kind, (await conn.execute(stored)).one())

    async def swap_record[R: Record](self, old: R, new: R) -> bool:
        if new.id != old.id:
            raise ValueError("swap_record needs records with the same id")
        if new.updated_at <= old.updated_at:
            raise ValueError("swap_record needs new.updated_at later than old.updated_at")
        kind = type(old)
        table = await self._records_of(kind)
        row = _record_row(new)
        changes = {name: value for name, value in row.items() if name not in ("id", "created_at")}
        try:
            async with self._connection() as conn:
                replaced = await conn.execute(
                    update(table)
                    .where(
                        table.c.id == old.id,
                        table.c.created_at == old.created_at,
                        table.c.updated_at == old.updated_at,
                    )
                    .values(changes)
                )
        except IntegrityError as e:
            raise DuplicateKey(
                f"A {kind.kind} record with one of its unique keys "
                f"({_unique(kind)}) the same is already stored"
            ) from e
        return replaced.rowcount > 0

    async def delete_record(self, kind: type[Record], record_id: UUID) -> bool:
        table = await self._records_of(kind)
        async with self._connection() as conn:
            deleted = await conn.execute(sa.delete(table).where(table.c.id == record_id))
        return deleted.rowcount > 0

    async def prune_records(self, kind: type[Record], before: datetime) -> int:
        table = await self._records_of(kind)
        async with self._connection() as conn:
            deleted = await conn.execute(sa.delete(table).where(table.c.created_at < before))
        return deleted.rowcount

    async def claim_lease(
        self, name: str, holder: str, ttl: timedelta, *, now: datetime
    ) -> Lease | None:
        table = await self._records_of(Lease)
        claimed = _record_row(
            Lease(name=name, holder=holder, expires_at=now + ttl, created_at=now, updated_at=now)
        )
        # One statement that takes the lease when it is free (or its holder's), then, when no
        # lease of that name is stored yet, one that stores it: either is atomic, so of udls
        # claiming it at once, one gets it.
        free = or_(table.c.holder == holder, table.c.expires_at <= now)
        async with self._connection() as conn:
            taken = await conn.execute(
                sa.update(table)
                .where(table.c.name == name, free)
                .values({key: claimed[key] for key in ("holder", "expires_at", "data")})
                .values(updated_at=now)
            )
            if taken.rowcount == 0:
                try:
                    async with conn.begin_nested():
                        await conn.execute(sa.insert(table).values(claimed))
                except IntegrityError:
                    return None  # (another holds it)
            row = (await conn.execute(sa.select(table).where(table.c.name == name))).one()
        return _record(Lease, row)

    async def release_lease(self, name: str, holder: str) -> bool:
        table = await self._records_of(Lease)
        async with self._connection() as conn:
            released = await conn.execute(
                sa.delete(table).where(table.c.name == name, table.c.holder == holder)
            )
        return released.rowcount > 0


def _create_index(
    conn: Connection, table: Table, name: str, columns: Sequence[str], *, unique: bool
) -> None:
    """Make an index on `table`'s `columns` named `name` (without changing `table`'s own)."""
    copy = Table(
        table.name, MetaData(), *[Column(column, table.c[column].type) for column in columns]
    )
    sa.Index(name, *copy.columns, unique=unique).create(conn)


def _current_schema(conn: Connection) -> str | None:
    """The schema `conn`'s unqualified table names are in (PostgreSQL's search_path first)."""
    if conn.dialect.name == "postgresql":
        return conn.execute(sa.select(func.current_schema())).scalar_one()
    return conn.dialect.default_schema_name


class _Existing:
    """What indexes and unique constraints a record table already has: their names, and (for
    PostgreSQL, where long names are truncated) their column lists and uniqueness."""

    def __init__(self) -> None:
        self.names: set[str] = set()
        self.signatures: set[tuple[tuple[str, ...], bool]] = set()


def _inspect_tables(
    conn: Connection, kinds: Sequence[type[Record]]
) -> tuple[dict[str, set[str]], dict[str, _Existing]]:
    """The columns and the existing index and constraint names of `kinds`' tables in `conn`'s
    own schema, each kind of inspection done once (other applications' tables are not looked
    at)."""
    names = [record_table(kind).name for kind in kinds]
    schema = _current_schema(conn)
    inspector = sa.inspect(conn)
    columns = {
        table: {column["name"] for column in found_columns}
        for (table_schema, table), found_columns in inspector.get_multi_columns(
            schema=schema, filter_names=names
        ).items()
        if schema is None or table_schema == schema
    }
    if conn.dialect.name == "sqlite":
        return columns, _sqlite_existing(conn, kinds, columns)
    existing: dict[str, _Existing] = {table: _Existing() for table in columns}
    for (table_schema, table), indexes in inspector.get_multi_indexes(
        schema=schema, filter_names=names
    ).items():
        if schema is not None and table_schema != schema:
            continue
        found = existing.setdefault(table, _Existing())
        for index in indexes:
            if index["name"] is not None:
                found.names.add(str(index["name"]))
            found.signatures.add(
                (
                    tuple(str(name) for name in index["column_names"] if name is not None),
                    bool(index.get("unique")),
                )
            )
    for (table_schema, table), constraints in inspector.get_multi_unique_constraints(
        schema=schema, filter_names=names
    ).items():
        if schema is not None and table_schema != schema:
            continue
        found = existing.setdefault(table, _Existing())
        for constraint in constraints:
            if constraint["name"] is not None:
                found.names.add(str(constraint["name"]))
            found.signatures.add(
                (
                    tuple(str(name) for name in constraint["column_names"]),
                    True,
                )
            )
    return columns, existing


def _sqlite_existing(
    conn: Connection,
    kinds: Sequence[type[Record]],
    columns: dict[str, set[str]],
) -> dict[str, _Existing]:
    """The existing index and constraint names of `kinds`' tables in SQLite, read from
    `sqlite_master` in one query (SQLite's SQLAlchemy reflection runs hundreds of PRAGMAs for
    every table, too slow for every connect)."""
    names = [record_table(kind).name for kind in kinds]
    schema = _current_schema(conn)
    master = Table(
        "sqlite_master",
        MetaData(),
        Column("name", sa.String),
        Column("tbl_name", sa.String),
        Column("type", sa.String),
        Column("sql", sa.String),
        schema=schema if schema not in (None, "main") else None,
    )
    statement = sa.select(master.c.name, master.c.tbl_name, master.c.type, master.c.sql).where(
        master.c.type.in_(("table", "index")), master.c.tbl_name.in_(names)
    )
    existing: dict[str, _Existing] = {table: _Existing() for table in columns}
    table_sql: dict[str, str] = {}
    for name, table, kind, sql in conn.execute(statement).all():
        if table not in existing:
            continue
        if kind == "index":
            existing[table].names.add(str(name))
        elif sql is not None:
            table_sql[table] = str(sql)
    for kind in kinds:
        table = record_table(kind)
        sql = table_sql.get(table.name, "")
        for constraint in table.constraints:
            if not isinstance(constraint, UniqueConstraint) or constraint.name is None:
                continue
            name = str(constraint.name)
            if re.search(rf"\b{re.escape(name)}\b", sql):
                existing[table.name].names.add(name)
    return existing


def _trigger_name(table: Table) -> str:
    """The name of the append-only trigger of `table` (short enough for PostgreSQL and SQLite)."""
    return f"udl_{table.name}_append_only"


def _unique(kind: type[Record]) -> str:
    return "; ".join(", ".join(together) for together in kind.unique)
