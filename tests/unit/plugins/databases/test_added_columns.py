"""
---------------------------
- test_added_columns.py -
---------------------------

An existing database gets the columns, indexes and unique constraints a newer udl's record
kinds look records up by (32.13): SQLAlchemyDatabase._make_record_tables() adds each missing
indexed column to a record table that is already there, fills it from the record's own `data`,
and adds each missing index and unique constraint the kind has (on SQLite and PostgreSQL).
"""

# System Imports
import asyncio
import enum
import logging
import re
import sqlite3
import warnings
from collections.abc import Generator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Self
from uuid import uuid4

# Package Imports
import pytest
import sqlalchemy as sa
from sqlalchemy import Column, Connection, Index, MetaData, Table, UniqueConstraint, event, inspect
from sqlalchemy.engine import make_url

# Local Imports
from udl.config import DBConnectionConfig
from udl.db.records import RECORD_KINDS, Record, RecordQuery, record_kinds
from udl.errors import DatabaseError
from udl.plugins.apps.orch.models import AgentRole
from udl.plugins.apps.orch.records import Agent, NameRewrite
from udl.plugins.databases.postgres import PostgresPlugin
from udl.plugins.databases.sqlalchemy import SQLAlchemyDatabase, record_table
from udl.plugins.databases.sqlite import SQLitePlugin

PLUGINS: Final[dict[str, type[SQLAlchemyDatabase]]] = {
    "sqlite": SQLitePlugin,
    "postgres": PostgresPlugin,
}
FIXTURE: Final = Path(__file__).resolve().parents[3] / "fixtures" / "databases" / "beb09701.sql"


@dataclass
class Database:
    """The test's database, for one plugin: each open() is a new udl connecting to it."""

    plugin: str
    config: DBConnectionConfig

    def open(self) -> SQLAlchemyDatabase:
        return PLUGINS[self.plugin](self.config)


@pytest.fixture(params=sorted(PLUGINS))
def database(request: pytest.FixtureRequest) -> Database:
    plugin: str = request.param
    if plugin == "sqlite":
        url: str = f"sqlite+aiosqlite:///{request.getfixturevalue('tmp_path')}/udl.db"
    else:
        url = request.getfixturevalue("postgres_url")
    return Database(plugin, DBConnectionConfig(name="local", plugin=plugin, url=url))


@dataclass(frozen=True)
class Schema:
    columns: tuple[str, ...]
    indexes: tuple[tuple[str, tuple[str, ...]], ...]
    unique: tuple[tuple[str, tuple[str, ...]], ...]


def current_schema(conn: Connection) -> str | None:
    if conn.dialect.name == "postgresql":
        return conn.execute(sa.select(sa.func.current_schema())).scalar_one()
    return conn.dialect.default_schema_name


def inspect_schema(conn: Connection, table_name: str) -> Schema:
    schema = current_schema(conn)
    inspector = inspect(conn)
    columns = tuple(
        sorted(column["name"] for column in inspector.get_columns(table_name, schema=schema))
    )
    indexes = tuple(
        sorted(
            (
                str(index["name"]),
                tuple(str(name) for name in index["column_names"] if name is not None),
            )
            for index in inspector.get_indexes(table_name, schema=schema)
            if not index.get("unique")
        )
    )
    unique: set[tuple[str, tuple[str, ...]]] = set()
    for constraint in inspector.get_unique_constraints(table_name, schema=schema):
        unique.add(
            (
                str(constraint["name"]),
                tuple(str(name) for name in constraint["column_names"]),
            )
        )
    for index in inspector.get_indexes(table_name, schema=schema):
        if index.get("unique"):
            unique.add(
                (
                    str(index["name"]),
                    tuple(str(name) for name in index["column_names"] if name is not None),
                )
            )
    return Schema(columns, indexes, tuple(sorted(unique)))


async def schema_of(db: SQLAlchemyDatabase, table_name: str) -> Schema:
    async with db.engine.connect() as conn:
        return await conn.run_sync(inspect_schema, table_name)


def old_table(
    table: Table,
    *,
    drop_column: str | None = None,
    drop_index: str | None = None,
    drop_unique: str | None = None,
) -> Table:
    """The table as an older udl made it: without `drop_column` (and its index or constraint),
    or without the index `drop_index`, or without the unique constraint `drop_unique`."""
    old = Table(table.name, MetaData())
    for column in table.columns:
        if column.name == drop_column:
            continue
        old.append_column(
            Column(
                column.name,
                column.type,
                primary_key=column.primary_key,
                nullable=column.nullable,
            )
        )
    for index in table.indexes:
        columns = [column.name for column in index.columns]
        if drop_column in columns or str(index.name) == drop_index:
            continue
        Index(index.name, *[old.c[column] for column in columns], unique=index.unique)
    for constraint in table.constraints:
        if isinstance(constraint, UniqueConstraint):
            columns = [column.name for column in constraint.columns]
            if drop_column in columns or str(constraint.name) == drop_unique:
                continue
            old.append_constraint(
                UniqueConstraint(*[old.c[column] for column in columns], name=constraint.name)
            )
    return old


def without_column(table: Table, name: str) -> Table:
    """The table as an older udl made it: no column `name`, nor its index or constraint."""
    return old_table(table, drop_column=name)


def column_value(value: Any) -> Any:
    return value.value if isinstance(value, enum.Enum) else value


def old_row(kind: type[Record], record: Record, name: str, *, forget: bool) -> dict[str, Any]:
    data = record.model_dump(mode="json", include=set(record.own_fields()))
    if forget:
        data.pop(name, None)
    values: dict[str, Any] = {
        "id": record.id,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "data": data,
    }
    for field in kind.indexed:
        if field != name:
            values[field] = column_value(getattr(record, field))
    return values


async def make_old_table(
    db: SQLAlchemyDatabase,
    kind: type[Record],
    records: Sequence[Record],
    *,
    drop_column: str | None = None,
    drop_index: str | None = None,
    drop_unique: str | None = None,
    forget: bool = False,
) -> None:
    """Replace `kind`'s table in `db` with an older one, holding `records`."""

    def change(conn: Connection) -> None:
        table = record_table(kind)
        old = old_table(
            table,
            drop_column=drop_column,
            drop_index=drop_index,
            drop_unique=drop_unique,
        )
        table.drop(conn)
        old.create(conn)
        for record in records:
            conn.execute(
                old.insert().values(old_row(kind, record, drop_column or "", forget=forget))
            )

    async with db.engine.begin() as conn:
        await conn.run_sync(change)


async def make_old(
    db: SQLAlchemyDatabase,
    kind: type[Record],
    name: str,
    records: Sequence[Record],
    *,
    forget: bool = False,
) -> None:
    """Replace `kind`'s table in `db` with the old one (no column `name`), holding `records`."""
    await make_old_table(db, kind, records, drop_column=name, forget=forget)


def raw_engine(url: str) -> sa.Engine:
    """A sync engine for a URL the plugins take (for looking at a database without migrating)."""
    parsed = make_url(url)
    if parsed.drivername == "sqlite+aiosqlite":
        parsed = parsed.set(drivername="sqlite")
    elif parsed.drivername in ("postgresql", "postgres", "postgresql+psycopg"):
        parsed = parsed.set(drivername="postgresql+psycopg")
    parsed = parsed.difference_update_query(["udl_schema"])
    return sa.create_engine(parsed)


@contextmanager
def raw_connection(database: Database) -> Generator[Connection]:
    engine = raw_engine(database.config.url)
    try:
        with closing(engine.connect()) as raw:
            yield raw
    finally:
        engine.dispose()


def row_value(database: Database, kind: type[Record], record_id: Any, column: str) -> Any:
    table = record_table(kind)
    with raw_connection(database) as raw:
        return raw.execute(sa.select(table.c[column]).where(table.c.id == record_id)).scalar_one()


def column_is_nullable(database: Database, table_name: str, column: str) -> bool:
    with raw_connection(database) as raw:
        column_info = next(c for c in inspect(raw).get_columns(table_name) if c["name"] == column)
        return bool(column_info["nullable"])


# ---------------------------------------------------------------------------------------------
# The case itself: an agent table made before 32.8 gets `owner`
# ---------------------------------------------------------------------------------------------


async def test_an_old_agent_table_gets_owner_and_its_agents_are_found(
    database: Database,
) -> None:
    agent = Agent.example().model_copy(update={"owner": None})
    async with database.open() as db:
        await db.upsert_record(agent)
        await make_old(db, Agent, "owner", [agent], forget=True)

    async with database.open() as db:
        assert [found.id for found in await db.list_records(Agent, RecordQuery())] == [agent.id]
        by_none = await db.list_records(Agent, RecordQuery(where={"owner": None}))
        assert [found.id for found in by_none] == [agent.id]
        owned = agent.model_copy(update={"owner": "bob"})
        await db.upsert_record(owned)
        assert await db.list_records(Agent, RecordQuery(where={"owner": "bob"})) == [owned]


# ---------------------------------------------------------------------------------------------
# Every kind, for ever: each indexed column taken out in turn comes back
# ---------------------------------------------------------------------------------------------


async def test_every_kind_gets_back_each_missing_indexed_column(database: Database) -> None:
    kinds = record_kinds()
    async with database.open() as db:
        fresh = {kind.kind: await schema_of(db, record_table(kind).name) for kind in kinds}

    for kind in kinds:
        example = kind.example()
        async with database.open() as db:
            await db.upsert_record(example)
        for name in kind.indexed:
            async with database.open() as db:
                await make_old(db, kind, name, [example])
            async with database.open() as db:
                assert await db.get_record(kind, example.id) == example, f"{kind.kind}.{name}"
                for field in kind.indexed:
                    found = await db.list_records(
                        kind, RecordQuery(where={field: getattr(example, field)})
                    )
                    assert example.id in [one.id for one in found], (
                        f"{kind.kind}.{name}: not found by {field}"
                    )
                assert await schema_of(db, record_table(kind).name) == fresh[kind.kind], (
                    f"{kind.kind}.{name}"
                )


async def test_every_kind_gets_back_a_missing_index_and_unique_constraint(
    database: Database,
) -> None:
    kinds = record_kinds()
    async with database.open() as db:
        fresh = {kind.kind: await schema_of(db, record_table(kind).name) for kind in kinds}

    for kind in kinds:
        example = kind.example()
        async with database.open() as db:
            await db.upsert_record(example)
        table = record_table(kind)
        index_name = next(
            (str(index.name) for index in table.indexes if index.name is not None), None
        )
        unique_name = next(
            (
                str(constraint.name)
                for constraint in table.constraints
                if isinstance(constraint, UniqueConstraint) and constraint.name is not None
            ),
            None,
        )
        async with database.open() as db:
            await make_old_table(
                db, kind, [example], drop_index=index_name, drop_unique=unique_name
            )
        async with database.open() as db:
            assert await schema_of(db, table.name) == fresh[kind.kind], kind.kind


# ---------------------------------------------------------------------------------------------
# A real old database: the schema of a SQLite database made by beb09701 (before 32.8)
# ---------------------------------------------------------------------------------------------


def load_fixture(path: Path) -> None:
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.executescript(FIXTURE.read_text())


async def test_a_real_old_database_is_opened_and_every_kind_stored_and_found(
    tmp_path: Path,
) -> None:
    path = tmp_path / "old.db"
    load_fixture(path)
    config = DBConnectionConfig(name="local", plugin="sqlite", url=f"sqlite:///{path}")
    new_path = tmp_path / "new.db"
    new_config = DBConnectionConfig(name="local", plugin="sqlite", url=f"sqlite:///{new_path}")
    async with SQLitePlugin(new_config) as new_db:
        fresh = {
            kind.kind: await schema_of(new_db, record_table(kind).name) for kind in record_kinds()
        }

    async with SQLitePlugin(config) as db:
        for kind in record_kinds():
            assert await schema_of(db, record_table(kind).name) == fresh[kind.kind], kind.kind
            example = kind.example()
            assert await db.upsert_record(example) == example
            assert await db.get_record(kind, example.id) == example
            assert await db.list_records(kind, RecordQuery()) == [example]
            for field in kind.indexed:
                found = await db.list_records(
                    kind, RecordQuery(where={field: getattr(example, field)})
                )
                assert example.id in [one.id for one in found]


# ---------------------------------------------------------------------------------------------
# Writes, failures, rows that cannot be read, defaults, late kinds and schemas
# ---------------------------------------------------------------------------------------------


async def test_a_second_migrate_writes_nothing(database: Database) -> None:
    async with database.open() as db:
        statements: list[str] = []

        def count(
            conn: Connection,
            cursor: Any,
            statement: str,
            parameters: Any,
            context: Any,
            executemany: bool,
        ) -> None:
            first = statement.split(None, 1)[0].upper() if statement.strip() else ""
            if first in {"CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "DROP"}:
                statements.append(statement)

        event.listen(db.engine.sync_engine, "before_cursor_execute", count)
        await db.migrate()
        assert statements == []


async def test_an_empty_old_table_is_upgraded_and_logged(
    database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    async with database.open() as db:
        await make_old(db, Agent, "owner", [])

    with caplog.at_level(logging.INFO):
        async with database.open() as db:
            assert await db.list_records(Agent, RecordQuery()) == []
    changed = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.INFO and "record_orch_agent" in record.getMessage()
    ]
    assert len(changed) == 1
    assert "'local'" in changed[0]
    assert "record_orch_agent" in changed[0]
    assert "owner" in changed[0]

    caplog.clear()
    with caplog.at_level(logging.INFO):
        async with database.open() as db:
            assert await db.list_records(Agent, RecordQuery()) == []
    assert not [r for r in caplog.records if "record_orch_agent" in r.getMessage()]


async def test_rows_are_filled_in_more_than_one_batch(database: Database) -> None:
    fresh = f"test_batch_{uuid4().hex[:12]}"
    try:
        async with database.open() as db:

            class Batch(Record):  # (defined after connecting, as a plugin's kind is)
                kind = fresh
                indexed = ("name", "owner")

                name: str
                owner: str | None = None

                @classmethod
                def example(cls) -> Self:
                    return cls(name="example", owner="alice")

            records = [Batch(name=f"row-{i}", owner="alice") for i in range(501)]

            def create_table(conn: Connection) -> None:
                record_table(Batch).create(conn)

            async with db.engine.begin() as conn:
                await conn.run_sync(create_table)
            await make_old(db, Batch, "owner", records)
        async with database.open() as db:
            found = await db.list_records(Batch, RecordQuery(where={"owner": "alice"}, limit=1000))
            assert len(found) == 501
            assert {one.name for one in found} == {f"row-{i}" for i in range(501)}
    finally:
        RECORD_KINDS.pop(fresh, None)


async def test_two_udls_open_an_old_postgres_database_at_once(postgres_url: str) -> None:
    config = DBConnectionConfig(name="local", plugin="postgres", url=postgres_url)
    agent = Agent.example().model_copy(update={"owner": None})
    async with PostgresPlugin(config) as db:
        await db.upsert_record(agent)
        await make_old(db, Agent, "owner", [agent], forget=True)

    first, second = PostgresPlugin(config), PostgresPlugin(config)
    try:
        await asyncio.gather(first.connect(), second.connect())
        for db in (first, second):
            assert await db.get_record(Agent, agent.id) == agent
            found = await db.list_records(Agent, RecordQuery(where={"owner": None}))
            assert [one.id for one in found] == [agent.id]
    finally:
        await first.close()
        await second.close()


async def test_a_duplicate_in_a_new_unique_rule_rolls_the_whole_migration_back(
    database: Database,
) -> None:
    first, second = NameRewrite(), NameRewrite()
    async with database.open() as db:
        await make_old(db, NameRewrite, "mark", [first, second])

    db = database.open()
    with pytest.raises(DatabaseError, match=re.escape("orch_name_rewrite")) as excinfo:
        await db.connect()
    await db.close()

    assert "mark" in str(excinfo.value)
    assert "names" not in str(excinfo.value)
    with raw_connection(database) as raw:
        columns = [c["name"] for c in inspect(raw).get_columns("record_orch_name_rewrite")]
        assert "mark" not in columns
        rows = raw.execute(sa.text("SELECT count(*) FROM record_orch_name_rewrite")).scalar_one()
        assert rows == 2


async def test_a_row_that_cannot_be_read_keeps_null_and_is_logged(
    database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    good = Agent.example()
    broken = good.model_copy(update={"id": uuid4(), "name": "other-agent"})
    bad_data = broken.model_dump(mode="json", include=set(broken.own_fields()))
    bad_data.pop("title")  # (a required field: the row cannot be read as an Agent)
    bad_data["brief"] = "secret-contents-should-not-be-logged"
    async with database.open() as db:
        await db.upsert_record(good)

        def change(conn: Connection) -> None:
            table = record_table(Agent)
            old = without_column(table, "owner")
            table.drop(conn)
            old.create(conn)
            conn.execute(old.insert().values(old_row(Agent, good, "owner", forget=True)))
            values = old_row(Agent, broken, "owner", forget=True)
            values["data"] = bad_data
            conn.execute(old.insert().values(values))

        async with db.engine.begin() as conn:
            await conn.run_sync(change)

    with caplog.at_level(logging.WARNING):
        async with database.open() as db:
            assert await db.get_record(Agent, good.id) == good.model_copy(update={"owner": None})

    messages = "\n".join(record.getMessage() for record in caplog.records)
    assert "orch_agent" in messages
    assert str(broken.id) in messages
    assert "secret-contents" not in messages
    assert row_value(database, Agent, broken.id, "owner") is None


async def test_a_not_null_field_gets_its_default_and_its_column_is_nullable(
    database: Database,
) -> None:
    agent = Agent.example().model_copy(update={"role": AgentRole.IMPLEMENTER})
    async with database.open() as db:
        await db.upsert_record(agent)
        await make_old(db, Agent, "role", [agent], forget=True)

    async with database.open() as db:
        assert await db.get_record(Agent, agent.id) == agent

    assert column_is_nullable(database, "record_orch_agent", "role") is True
    assert row_value(database, Agent, agent.id, "role") == "implementer"


async def test_a_kind_defined_after_connecting_gets_its_missing_column(
    database: Database,
) -> None:
    fresh = f"test_late_{uuid4().hex}"
    try:
        async with database.open() as db:

            class Late(Record):  # (defined after connecting, as a plugin's kind is)
                kind = fresh
                indexed = ("name", "owner")
                unique = (("name",),)

                name: str
                owner: str | None = None

                @classmethod
                def example(cls) -> Self:
                    return cls(name="example")

            def create_old(conn: Connection) -> None:
                without_column(record_table(Late), "owner").create(conn)

            async with db.engine.begin() as conn:
                await conn.run_sync(create_old)
            record = Late(name="late", owner="alice")
            assert await db.upsert_record(record) == record
            assert await db.list_records(Late, RecordQuery(where={"owner": "alice"})) == [record]
    finally:
        RECORD_KINDS.pop(fresh, None)


async def test_another_application_s_table_in_the_same_schema_is_not_inspected(
    postgres_url: str,
) -> None:
    config = DBConnectionConfig(name="local", plugin="postgres", url=postgres_url)
    async with PostgresPlugin(config) as db, db.engine.begin() as conn:
        await conn.exec_driver_sql("CREATE TYPE other_app_type AS (a int)")
        await conn.exec_driver_sql("CREATE TABLE other_app (value other_app_type)")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        async with PostgresPlugin(config) as db:
            assert await db.list_records(Agent, RecordQuery()) == []
    assert not [warning for warning in caught if "Did not recognize type" in str(warning.message)]


async def test_a_table_of_the_same_name_in_another_schema_is_left_alone(
    postgres_url: str,
) -> None:
    other_config = DBConnectionConfig(
        name="other", plugin="postgres", url=f"{postgres_url}?udl_schema=other"
    )
    agent = Agent.example().model_copy(update={"owner": None})
    async with PostgresPlugin(other_config) as other:
        await other.upsert_record(agent)
        await make_old(other, Agent, "owner", [agent], forget=True)

    async with PostgresPlugin(
        DBConnectionConfig(name="local", plugin="postgres", url=postgres_url)
    ) as db:
        assert await db.list_records(Agent, RecordQuery()) == []

    with raw_connection(
        Database(
            "postgres",
            DBConnectionConfig(name="raw", plugin="postgres", url=postgres_url),
        )
    ) as raw:
        columns = [c["name"] for c in inspect(raw).get_columns("record_orch_agent", schema="other")]
        assert "owner" not in columns
