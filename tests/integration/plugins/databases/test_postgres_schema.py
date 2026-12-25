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


async def test_drop_storage_removes_udl_tables_and_the_empty_schema(
    postgres_url: str,
) -> None:
    from udl.plugins.databases.postgres import PostgresPlugin

    db = PostgresPlugin(connection(with_schema(postgres_url, "ws_drop")))
    async with db:
        await db.upsert_record(HubNote(name="gone"))
        await db.drop_storage()
    with psycopg.connect(plain(postgres_url), autocommit=True) as raw:
        schema = raw.execute(
            "SELECT 1 FROM information_schema.schemata WHERE schema_name = 'ws_drop'"
        ).fetchone()
    assert schema is None


async def test_drop_storage_keeps_a_schema_holding_another_application_s_tables(
    postgres_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    from udl.plugins.databases.postgres import PostgresPlugin

    with psycopg.connect(plain(postgres_url), autocommit=True) as raw:
        raw.execute("CREATE SCHEMA ws_shared")
        raw.execute("CREATE TABLE ws_shared.other_app (id int)")
    db = PostgresPlugin(connection(with_schema(postgres_url, "ws_shared")))
    async with db:
        await db.upsert_record(HubNote(name="gone"))
        await db.drop_storage()
    with psycopg.connect(plain(postgres_url), autocommit=True) as raw:
        schema = raw.execute(
            "SELECT 1 FROM information_schema.schemata WHERE schema_name = 'ws_shared'"
        ).fetchone()
        other = raw.execute("SELECT count(*) FROM ws_shared.other_app").fetchone()
        ours = raw.execute("SELECT to_regclass('ws_shared.record_test_hub_note')").fetchone()
    assert schema == (1,)
    assert other == (0,)
    assert ours == (None,)
    assert any("ws_shared" in record.getMessage() for record in caplog.records)


async def test_drop_storage_drops_udl_tables_in_a_database_without_a_schema(
    postgres_url: str,
) -> None:
    from udl.plugins.databases.postgres import PostgresPlugin

    with psycopg.connect(plain(postgres_url), autocommit=True) as raw:
        raw.execute("DROP TABLE IF EXISTS other_app")
        raw.execute("CREATE TABLE other_app (id int)")
    db = PostgresPlugin(connection(postgres_url))
    async with db:
        await db.upsert_record(HubNote(name="gone"))
        await db.drop_storage()
    with psycopg.connect(plain(postgres_url), autocommit=True) as raw:
        ours = raw.execute("SELECT to_regclass('record_test_hub_note')").fetchone()
        other = raw.execute("SELECT to_regclass('other_app')").fetchone()
        raw.execute("DROP TABLE IF EXISTS other_app")
    assert ours == (None,)
    assert other == ("other_app",)


async def test_a_delete_from_audit_contents_is_refused_and_drop_storage_removes_the_guard(
    postgres_url: str,
) -> None:
    """Contents have no keep_until: the guard refuses a delete always. Dropping udl's storage
    leaves no guard function behind (the schema would not be empty)."""
    from sqlalchemy import text

    from udl.audit.models import AuditContent
    from udl.plugins.databases.postgres import PostgresPlugin

    db = PostgresPlugin(connection(with_schema(postgres_url, "ws_audit")))
    async with db:
        await db.upsert_record(AuditContent(log="hub", digest="a" * 64, size=2, body=""))
        with pytest.raises(DBAPIError, match="audit record is kept"):
            async with db.engine.begin() as conn:
                await conn.execute(text('DELETE FROM "record_audit_content"'))
        await db.drop_storage()
    plain_db = PostgresPlugin(connection(postgres_url))
    async with plain_db:
        await plain_db.upsert_record(HubNote(name="gone"))
        await plain_db.drop_storage()
    with psycopg.connect(plain(postgres_url), autocommit=True) as raw:
        left = raw.execute(
            "SELECT 1 FROM pg_proc WHERE proname = 'udl_append_only_guard'"
        ).fetchone()
    assert left is None


async def test_two_schemas_each_with_the_guard_function_do_not_collide(postgres_url: str) -> None:
    """The guard function is per schema: an old one in another schema must not make this
    schema's lookup fail (or pass on the other's version)."""
    from sqlalchemy import text

    from udl.audit.models import AuditContent
    from udl.plugins.databases.postgres import PostgresPlugin

    old = PostgresPlugin(connection(with_schema(postgres_url, "ws_old_guard")))
    async with old:
        await old.upsert_record(AuditContent(log="hub", digest="a" * 64, size=2, body=""))
        async with old.engine.begin() as conn:
            await conn.execute(
                text(
                    "CREATE OR REPLACE FUNCTION udl_append_only_guard() RETURNS trigger "
                    "LANGUAGE plpgsql AS $$ BEGIN RETURN OLD; END; $$"
                )
            )
    first = PostgresPlugin(connection(with_schema(postgres_url, "ws_new_guard")))
    async with first:
        await first.upsert_record(AuditContent(log="hub", digest="b" * 64, size=2, body=""))
    again = PostgresPlugin(connection(with_schema(postgres_url, "ws_new_guard")))
    async with again:
        stored = await again.upsert_record(
            AuditContent(log="hub", digest="c" * 64, size=2, body="")
        )
    assert stored.digest == "c" * 64
