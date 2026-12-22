"""
---------------------------
- test_postgres_schema.py -
---------------------------

PostgresPlugin's `udl_schema` URL parameter, against a real server: the schema is made if
missing, search_path is set on every connection, and two schemas of one database see nothing
of each other
"""

# Package Imports
import psycopg
import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

# Local Imports
from support.records import HubNote
from udl.config import DBConnectionConfig
from udl.db.records import RecordQuery
from udl.errors import DuplicateKey
from udl.hub.config import HubSettings
from udl.hub.manager import workspace_connections
from udl.plugins.databases.postgres import PostgresPlugin


def connection(url: str, name: str = "shared") -> DBConnectionConfig:
    return DBConnectionConfig(name=name, plugin="postgres", url=url)


def plain(url: str) -> str:
    """`url` for psycopg itself (no SQLAlchemy driver name)."""
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


def with_schema(url: str, schema: str) -> str:
    return (
        make_url(url)
        .update_query_dict({"udl_schema": schema})
        .render_as_string(hide_password=False)
    )


async def test_udl_schema_is_removed_from_the_url_and_sets_the_search_path(
    postgres_url: str,
) -> None:
    db = PostgresPlugin(connection(with_schema(postgres_url, "ws_acme")))

    assert "udl_schema" not in db.url.query
    async with db:
        async with db.engine.connect() as conn:
            search_path = (await conn.exec_driver_sql("SHOW search_path")).scalar_one()
        record = await db.upsert_record(HubNote(name="acme"))

    assert search_path == "ws_acme"
    with psycopg.connect(plain(postgres_url), autocommit=True) as raw:
        schemas = {
            row[0] for row in raw.execute("SELECT schema_name FROM information_schema.schemata")
        }
        stored = raw.execute('SELECT name FROM ws_acme."record_test_hub_note"').fetchall()
    assert "ws_acme" in schemas
    assert stored == [(record.name,)]


async def test_a_failed_first_transaction_keeps_the_search_path(postgres_url: str) -> None:
    db = PostgresPlugin(connection(with_schema(postgres_url, "ws_acme")))
    async with db:
        connections = [await db.engine.connect() for _ in range(3)]
        try:
            for conn in connections:
                with pytest.raises(DBAPIError):
                    await conn.exec_driver_sql("SELECT 1 / 0")
                await conn.rollback()
            paths = [
                (await conn.exec_driver_sql("SHOW search_path")).scalar_one()
                for conn in connections
            ]
        finally:
            for conn in connections:
                await conn.close()

    assert paths == ["ws_acme", "ws_acme", "ws_acme"]


async def test_a_failed_write_rolls_back_only_the_write_not_the_search_path(
    postgres_url: str,
) -> None:
    db = PostgresPlugin(connection(with_schema(postgres_url, "ws_acme")))
    async with db:
        await db.upsert_record(HubNote(name="taken"))
        await db.engine.dispose()  # (so the next write opens a fresh connection)

        with pytest.raises(DuplicateKey):
            await db.upsert_record(HubNote(name="taken"))
        stored = await db.upsert_record(HubNote(name="after"))

        assert await db.get_record(HubNote, stored.id) == stored

    with psycopg.connect(plain(postgres_url), autocommit=True) as raw:
        in_schema = raw.execute(
            'SELECT name FROM ws_acme."record_test_hub_note" ORDER BY name'
        ).fetchall()
        in_public = raw.execute("SELECT to_regclass('public.record_test_hub_note')").fetchone()
    assert [row[0] for row in in_schema] == ["after", "taken"]
    assert in_public == (None,)


async def test_two_schemas_of_one_database_see_none_of_each_other_s_records(
    postgres_url: str,
) -> None:
    async with (
        PostgresPlugin(connection(with_schema(postgres_url, "ws_a"))) as first,
        PostgresPlugin(connection(with_schema(postgres_url, "ws_b"))) as second,
    ):
        in_first = await first.upsert_record(HubNote(name="only-a"))

        assert await second.get_record(HubNote, in_first.id) is None
        assert await second.list_records(HubNote, RecordQuery()) == []
        in_second = await second.upsert_record(HubNote(name="only-b"))

        assert await first.list_records(HubNote, RecordQuery()) == [in_first]
        assert await second.list_records(HubNote, RecordQuery()) == [in_second]


async def test_a_workspace_named_acme_corp_uses_a_quoted_schema_name(postgres_url: str) -> None:
    hub = HubSettings.model_validate(
        {
            "enabled": True,
            "workspace_db": f"{postgres_url}?udl_schema=ws_{{workspace}}",
        }
    )
    [connection_config] = workspace_connections(hub, "acme-corp")
    assert connection_config.url.endswith("?udl_schema=ws_acme_corp")

    db = PostgresPlugin(connection_config)
    async with db:
        record = await db.upsert_record(HubNote(name="in-acme-corp"))

    with psycopg.connect(plain(postgres_url), autocommit=True) as raw:
        schemas = {
            row[0] for row in raw.execute("SELECT schema_name FROM information_schema.schemata")
        }
        stored = raw.execute('SELECT name FROM "ws_acme_corp"."record_test_hub_note"').fetchall()
    assert "ws_acme_corp" in schemas
    assert "ws_acme-corp" not in schemas
    assert stored == [(record.name,)]
