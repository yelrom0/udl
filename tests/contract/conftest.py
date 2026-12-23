"""
---------------
- conftest.py -
---------------

The databases the database contract suites run on: one of each plugin, found the way udl finds
it (by entry point), on a fresh, empty database
"""

# System Imports
import enum
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

# Package Imports
import pytest
from pymongo import AsyncMongoClient
from sqlalchemy import Column, Connection, Index, MetaData, Table, UniqueConstraint

# Local Imports
from support.databases import CONNECTIONS, OlderRecordHook
from udl.config import DBConnectionConfig
from udl.db.records import Record
from udl.plugins.databases.base import DatabasePlugin
from udl.plugins.databases.mongodb import (
    _FILL_COLLECTION,  # pyright: ignore[reportPrivateUsage]
    MongoDBPlugin,
    _collection,  # pyright: ignore[reportPrivateUsage]
)
from udl.plugins.databases.sqlalchemy import SQLAlchemyDatabase, record_table
from udl.plugins.registry import DATABASES, PluginRegistry


@pytest.fixture(params=sorted(CONNECTIONS))
def connection(request: pytest.FixtureRequest) -> DBConnectionConfig:
    """A connection to a fresh, empty database of each plugin."""
    plugin_name: str = request.param
    return DBConnectionConfig(
        name="contract", plugin=plugin_name, url=CONNECTIONS[plugin_name](request)
    )


@pytest.fixture
async def db(connection: DBConnectionConfig) -> AsyncIterator[DatabasePlugin]:
    """The connection's database, connected."""
    plugin = PluginRegistry.discover().get(DATABASES, connection.plugin)
    async with plugin(connection) as database:
        yield database


@pytest.fixture
async def other(
    db: DatabasePlugin, connection: DBConnectionConfig
) -> AsyncIterator[DatabasePlugin]:
    """A second connection to the same database (another udl's). A memory database lives in
    one udl only, so for it this is the same connection."""
    if connection.plugin == "memory":
        yield db
        return
    plugin = PluginRegistry.discover().get(DATABASES, connection.plugin)
    async with plugin(connection) as database:
        yield database


def _column_value(value: Any) -> Any:
    return value.value if isinstance(value, enum.Enum) else value


def _older_table(table: Table, missing: Sequence[str]) -> Table:
    """`table` as an older udl made it: without the columns named `missing` and what indexes
    or unique constraints they took part in."""
    old = Table(table.name, MetaData())
    for column in table.columns:
        if column.name in missing:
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
        if any(name in missing for name in columns):
            continue
        Index(index.name, *[old.c[name] for name in columns], unique=index.unique)
    for constraint in table.constraints:
        if not isinstance(constraint, UniqueConstraint):
            continue
        columns = [column.name for column in constraint.columns]
        if any(name in missing for name in columns):
            continue
        old.append_constraint(
            UniqueConstraint(*[old.c[name] for name in columns], name=constraint.name)
        )
    return old


def _store_older_memory(db: DatabasePlugin) -> OlderRecordHook:
    del db

    async def store(kind: type[Record], record: Record, missing: Sequence[str]) -> None:
        del kind, record, missing
        pytest.skip("memory stores whole models, so a record cannot lack an indexed field")

    return store


def _store_older_sql(db: DatabasePlugin) -> OlderRecordHook:
    """Rebuild the kind's table as an older udl made it and insert `record` into it."""
    if not isinstance(db, SQLAlchemyDatabase):
        raise TypeError(f"{db.name} is not a SQL database")

    async def store(kind: type[Record], record: Record, missing: Sequence[str]) -> None:
        table = record_table(kind)

        def change(conn: Connection) -> None:
            old = _older_table(table, missing)
            table.drop(conn)
            old.create(conn)
            data = record.model_dump(mode="json", include=set(record.own_fields()))
            for name in missing:
                data.pop(name, None)
            values: dict[str, Any] = {
                "id": record.id,
                "created_at": record.created_at,
                "updated_at": record.updated_at,
                "data": data,
            }
            for field in kind.indexed:
                if field not in missing:
                    values[field] = _column_value(getattr(record, field))
            conn.execute(old.insert().values(values))

        async with db.engine.begin() as conn:
            await conn.run_sync(change)

    return store


def _store_older_mongodb(db: DatabasePlugin) -> OlderRecordHook:
    """Store `record` as the plugin does, then remove the missing indexed fields."""
    if not isinstance(db, MongoDBPlugin):
        raise TypeError(f"{db.name} is not a MongoDB database")

    async def store(kind: type[Record], record: Record, missing: Sequence[str]) -> None:
        await db.upsert_record(record)
        client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(db.connection.url)
        try:
            database = client.get_default_database()
            collection = database[_collection(kind)]
            await collection.update_one(
                {"_id": str(record.id)}, {"$unset": dict.fromkeys(missing, "")}
            )
            await database[_FILL_COLLECTION].update_one(
                {"_id": kind.kind}, {"$pull": {"fields": {"$in": list(missing)}}}
            )
        finally:
            await client.close()

    return store


_STORE_OLDER: dict[str, Callable[[DatabasePlugin], OlderRecordHook]] = {
    "memory": _store_older_memory,
    "sqlite": _store_older_sql,
    "postgres": _store_older_sql,
    "mongodb": _store_older_mongodb,
}


@pytest.fixture
def store_older(connection: DBConnectionConfig, db: DatabasePlugin) -> OlderRecordHook:
    """A hook that stores a record as an older udl did, without the named indexed fields."""
    return _STORE_OLDER[connection.plugin](db)
