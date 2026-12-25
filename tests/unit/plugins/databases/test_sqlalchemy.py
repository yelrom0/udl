"""
----------------------
- test_sqlalchemy.py -
----------------------

SQLAlchemyDatabase: what SQL plugins add to the database contract (tests/contract), including the
regression tests for the Phase 0 bugs (the per-class singleton, writes that were never committed)
"""

# System Imports
import asyncio
import logging
import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import closing, suppress
from pathlib import Path
from typing import Any

# Package Imports
import aiosqlite
import pytest
from sqlalchemy import Connection, text
from sqlalchemy.exc import SQLAlchemyError

# Local Imports
from support.threads import aiosqlite_workers, workers_ended
from udl.config import DBConnectionConfig
from udl.db.models import DownloadQuery, DownloadRecord, Site, SiteQuery
from udl.db.records import RECORD_KINDS, Lease, Record, RecordQuery, record_kinds
from udl.errors import ConfigError, DatabaseError
from udl.plugins.databases.sqlalchemy import SQLAlchemyDatabase

type MakeDB = Callable[[str], SQLAlchemyDatabase]


def connection(url: str, name: str = "test") -> DBConnectionConfig:
    return DBConnectionConfig(name=name, plugin="sqlalchemy", url=url)


@pytest.fixture
def make_db(tmp_path: Path) -> MakeDB:
    """Create (unconnected) databases in tmp_path, by file name."""

    def make(name: str) -> SQLAlchemyDatabase:
        return SQLAlchemyDatabase(connection(f"sqlite+aiosqlite:///{tmp_path / name}"))

    return make


def table_names(path: Path) -> set[str]:
    with closing(sqlite3.connect(path)) as raw:
        rows = raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {name for (name,) in rows}


async def test_instances_with_different_urls_store_data_separately(make_db: MakeDB) -> None:
    async with make_db("first.db") as first, make_db("second.db") as second:
        await first.upsert_site(Site(key="first.com"))

        assert [site.key for site in await first.list_sites(SiteQuery())] == ["first.com"]
        assert await second.list_sites(SiteQuery()) == []


async def test_writes_are_committed(make_db: MakeDB) -> None:
    site, record = (
        Site(key="example.com"),
        DownloadRecord(url="https://example.com/v", site_key="example.com"),
    )
    async with make_db("udl.db") as db:
        await db.upsert_site(site)
        await db.add_download(record)

    async with make_db("udl.db") as reopened:
        assert await reopened.get_site("example.com") == site
        assert await reopened.list_downloads(DownloadQuery()) == [record]


async def test_connect_creates_udls_tables_and_no_others(tmp_path: Path, make_db: MakeDB) -> None:
    async with make_db("udl.db"):
        pass

    assert table_names(tmp_path / "udl.db") == {
        "schema_version",
        "site",
        "strategy",
        "download_record",
        *(f"record_{kind.kind}" for kind in record_kinds()),  # (a table for each kind of record)
    }


async def test_connect_and_close_can_be_repeated(make_db: MakeDB) -> None:
    db = make_db("udl.db")

    await db.connect()
    await db.connect()
    await db.close()
    await db.close()
    async with db:
        assert await db.health() is True


async def test_using_a_database_before_connecting_raises_database_error(make_db: MakeDB) -> None:
    db = make_db("udl.db")

    with pytest.raises(DatabaseError, match=re.escape("'test' database is not connected")):
        await db.get_site("example.com")


async def test_a_database_that_cannot_be_opened_raises_database_error(tmp_path: Path) -> None:
    db = SQLAlchemyDatabase(
        connection(f"sqlite+aiosqlite:///{tmp_path / 'missing' / 'udl.db'}", name="broken")
    )
    before = aiosqlite_workers()

    try:
        with pytest.raises(DatabaseError, match="'broken' database") as excinfo:
            await db.connect()

        assert "unable to open database file" in str(excinfo.value)
        assert await db.health() is False
        await db.close()
    finally:
        # (Also when an assertion above fails: a worker left behind would fail the next test.)
        await workers_ended(before)  # (each failed open left one: see workers_ended)


def test_a_program_that_ends_without_closing_its_database_exits(tmp_path: Path) -> None:
    database = tmp_path / "udl.db"
    program = (
        "import asyncio\n"
        "from udl.config import DBConnectionConfig\n"
        "from udl.plugins.databases.sqlite import SQLitePlugin\n"
        "async def main():\n"
        "    db = SQLitePlugin(DBConnectionConfig(name='x', plugin='sqlite', "
        f"url={'sqlite:///' + str(database)!r}))\n"
        "    await db.connect()\n"
        "asyncio.run(main())\n"
    )

    done = subprocess.run(  # noqa: S603 - (this Python, running fixed code)
        [sys.executable, "-c", program],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert done.returncode == 0, done.stderr


async def test_a_failed_connect_leaves_no_aiosqlite_worker(tmp_path: Path) -> None:
    broken = tmp_path / "not-a-file"
    broken.mkdir()
    db = SQLAlchemyDatabase(connection(f"sqlite+aiosqlite:///{broken}", name="broken"))
    before = aiosqlite_workers()

    try:
        with pytest.raises(DatabaseError, match="'broken' database"):
            await db.connect()

        assert aiosqlite_workers() == before
    finally:
        await db.close()


async def test_a_cancelled_connect_leaves_no_aiosqlite_worker(
    make_db: MakeDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = make_db("udl.db")
    started = asyncio.Event()

    async def slow_migrate() -> None:
        async with db.engine.connect():
            started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(db, "migrate", slow_migrate)
    before = aiosqlite_workers()
    task = asyncio.create_task(db.connect())
    await started.wait()
    task.cancel()

    try:
        with pytest.raises(asyncio.CancelledError):
            await task

        assert aiosqlite_workers() == before
    finally:
        await db.close()


async def test_a_cancelled_opening_closes_the_opened_sqlite3_connection(
    make_db: MakeDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancellation while aiosqlite is opening its connection must not lose the sqlite3
    connection aiosqlite had just opened (its `_connect` sets `_connection = None` on a cancel)."""
    real = aiosqlite.connect
    opened = threading.Event()
    release = threading.Event()
    made: list[aiosqlite.Connection] = []
    raw: list[sqlite3.Connection] = []

    def fake_connect(database: str | Path, **kwargs: Any) -> aiosqlite.Connection:
        connection = real(database, **kwargs)
        made.append(connection)
        original = connection._connector  # pyright: ignore[reportPrivateUsage]

        def connector() -> sqlite3.Connection:
            result = original()
            raw.append(result)
            opened.set()
            release.wait(timeout=10)
            return result

        connection._connector = connector  # pyright: ignore[reportPrivateUsage]
        return connection

    monkeypatch.setattr(aiosqlite, "connect", fake_connect)
    db = make_db("udl.db")
    task = asyncio.create_task(db.connect())
    assert await asyncio.to_thread(opened.wait, 10)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert made
    assert raw
    await asyncio.to_thread(made[0]._thread.join, 10)  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(sqlite3.ProgrammingError):
        raw[0].execute("select 1")


async def test_an_abandoned_opening_that_fails_logs_no_unretrieved_exception(
    make_db: MakeDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gc

    real = aiosqlite.connect
    opened = threading.Event()
    release = threading.Event()

    def fake_connect(database: str | Path, **kwargs: Any) -> aiosqlite.Connection:
        connection = real(database, **kwargs)

        def connector() -> sqlite3.Connection:
            opened.set()
            release.wait(timeout=10)
            raise OSError("cannot open the test database")

        connection._connector = connector  # pyright: ignore[reportPrivateUsage]
        return connection

    monkeypatch.setattr(aiosqlite, "connect", fake_connect)
    db = make_db("udl.db")
    errors: list[dict[str, object]] = []
    loop = asyncio.get_running_loop()
    old_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: errors.append(dict(context)))
    before = aiosqlite_workers()
    try:
        task = asyncio.create_task(db.connect())
        assert await asyncio.to_thread(opened.wait, 10)
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 10)
        await db.close()
        gc.collect()
        await asyncio.sleep(0.05)
        assert errors == []
        await workers_ended(before)
    finally:
        loop.set_exception_handler(old_handler)
        release.set()
        await db.close()


async def test_an_opening_that_finishes_while_close_runs_is_stopped_and_refused(
    make_db: MakeDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = aiosqlite.connect
    opened = threading.Event()
    release = threading.Event()
    raw: list[sqlite3.Connection] = []

    def fake_connect(database: str | Path, **kwargs: Any) -> aiosqlite.Connection:
        connection = real(database, **kwargs)
        original = connection._connector  # pyright: ignore[reportPrivateUsage]

        def connector() -> sqlite3.Connection:
            result = original()
            raw.append(result)
            opened.set()
            release.wait(timeout=10)
            return result

        connection._connector = connector  # pyright: ignore[reportPrivateUsage]
        return connection

    monkeypatch.setattr(aiosqlite, "connect", fake_connect)
    db = make_db("udl.db")
    before = aiosqlite_workers()
    task = asyncio.create_task(db.connect())
    try:
        assert await asyncio.to_thread(opened.wait, 10)
        closing = asyncio.create_task(db.close())
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(DatabaseError, match="closed"):
            await asyncio.wait_for(task, 10)
        await asyncio.wait_for(closing, 10)
        assert raw
        await workers_ended(before)
    finally:
        release.set()
        await db.close()


async def test_an_opening_that_does_not_end_within_the_limit_is_logged(
    make_db: MakeDB, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from udl.plugins.databases import sqlalchemy as sqlalchemy_plugin

    async def never_opens() -> aiosqlite.Connection:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    db = make_db("udl.db")
    pending = asyncio.create_task(never_opens())
    db._openings.add(pending)  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(sqlalchemy_plugin, "CLOSE_OPENING_SECONDS", 0.05)
    try:
        with caplog.at_level(logging.WARNING):
            await db.close()
        assert "did not end within" in caplog.text
        assert "'test' database" in caplog.text
    finally:
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending


async def test_a_worker_that_does_not_end_is_logged(
    make_db: MakeDB, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    db = make_db("udl.db")
    connection = await aiosqlite.connect(":memory:")

    async def no_wait(_: object, *args: object) -> None:
        return None

    try:
        with monkeypatch.context() as patch:
            patch.setattr(asyncio, "to_thread", no_wait)
            with caplog.at_level(logging.WARNING):
                await db._join_aiosqlite(connection)  # pyright: ignore[reportPrivateUsage]
        assert "did not end within 5 seconds" in caplog.text
        assert "'test' database" in caplog.text
    finally:
        # (The worker was asked to stop while `to_thread` was patched away; wait for it now
        # rather than calling close(), which would queue another stop and wait for ever.)
        await asyncio.to_thread(
            connection._thread.join,  # pyright: ignore[reportPrivateUsage] - (no public wait)
            5,
        )


async def test_ended_aiosqlite_connections_are_forgotten(make_db: MakeDB) -> None:
    db = make_db("udl.db")
    ended = await aiosqlite.connect(":memory:")
    await ended.close()
    live = await aiosqlite.connect(":memory:")
    try:
        db._aiosqlite_connections.extend([ended, live])  # pyright: ignore[reportPrivateUsage]
        await db.connect()
        assert ended not in db._aiosqlite_connections  # pyright: ignore[reportPrivateUsage]
        assert live in db._aiosqlite_connections  # pyright: ignore[reportPrivateUsage]
    finally:
        await live.close()
        await db.close()


async def test_close_stops_a_checked_out_aiosqlite_connection(
    make_db: MakeDB, caplog: pytest.LogCaptureFixture
) -> None:
    db = make_db("udl.db")
    await db.connect()
    checked_out = await db.engine.connect()
    raw = db._aiosqlite_connections[-1]  # pyright: ignore[reportPrivateUsage]
    try:
        with caplog.at_level(logging.WARNING):
            await db.close()
        assert not raw._thread.is_alive()  # pyright: ignore[reportPrivateUsage]
        assert "did not end within 5 seconds" not in caplog.text
    finally:
        await checked_out.close()


async def test_a_database_closed_while_a_connection_is_in_use_lets_it_close(
    make_db: MakeDB,
) -> None:
    db = make_db("udl.db")
    await db.connect()
    checked = await db.engine.connect()
    ready = await checked.execute(text("select 1"))
    ready.close()
    raw = db._aiosqlite_connections[-1]  # pyright: ignore[reportPrivateUsage]
    driver = raw._connection  # pyright: ignore[reportPrivateUsage]
    assert driver is not None
    started = threading.Event()
    release = threading.Event()

    def hold() -> int:
        started.set()
        release.wait(timeout=10)
        return 1

    driver.create_function("hold", 0, hold)
    query = asyncio.create_task(checked.execute(text("select hold()")))
    closing: asyncio.Task[None] | None = None
    connection_closing: asyncio.Task[None] | None = None
    try:
        assert await asyncio.to_thread(started.wait, 5)
        closing = asyncio.create_task(db.close())
        deadline = time.monotonic() + 5
        while raw._running:  # pyright: ignore[reportPrivateUsage]
            assert time.monotonic() < deadline, "the database did not start closing"
            await asyncio.sleep(0.01)
        connection_closing = asyncio.create_task(raw.close())
        await asyncio.sleep(0.05)
        release.set()
        await asyncio.wait_for(connection_closing, 2)
        await asyncio.wait_for(closing, 5)
        with pytest.raises(sqlite3.ProgrammingError):
            driver.execute("select 1")
    finally:
        release.set()
        for task in (query, closing, connection_closing):
            if task is not None and not task.done():
                task.cancel()
        with suppress(BaseException):
            await query
        if closing is not None:
            with suppress(BaseException):
                await closing
        if connection_closing is not None:
            with suppress(BaseException):
                await connection_closing
        with suppress(BaseException):
            await checked.close()


async def test_an_open_connections_worker_is_found_by_name(make_db: MakeDB) -> None:
    """(workers_ended finds aiosqlite's workers by their thread's name: if a later aiosqlite names
    them otherwise, this fails, rather than the wait quietly finding nothing.)"""
    before = aiosqlite_workers()

    async with make_db("udl.db"):
        assert aiosqlite_workers() - before


async def test_database_errors_are_raised_as_database_error(
    tmp_path: Path, make_db: MakeDB
) -> None:
    async with make_db("udl.db") as db:
        with closing(sqlite3.connect(tmp_path / "udl.db")) as raw:
            raw.execute("DROP TABLE site")

        with pytest.raises(DatabaseError, match=r"'test' database failed.*no such table: site"):
            await db.get_site("example.com")


def test_an_invalid_url_raises_config_error_naming_the_connection() -> None:
    with pytest.raises(ConfigError, match=re.escape("'test'")):
        SQLAlchemyDatabase(connection("not a url"))


async def test_a_database_error_does_not_show_the_statement_or_its_values(
    make_db: MakeDB, tmp_path: Path
) -> None:
    # Its message reaches API clients; the values could be anything stored (e.g. options).
    async with make_db("udl.db"):
        pass
    with closing(sqlite3.connect(tmp_path / "udl.db")) as raw, raw:
        raw.execute("ALTER TABLE site DROP COLUMN notes")

    async with make_db("udl.db") as db:
        with pytest.raises(DatabaseError, match=r"'test' database failed: .*notes") as caught:
            await db.upsert_site(Site(key="hunter2.example"))

    assert "hunter2" not in caught.value.message
    assert "SELECT" not in caught.value.message


async def test_a_records_table_that_fails_is_a_database_error(
    tmp_path: Path, make_db: MakeDB
) -> None:
    async with make_db("udl.db") as db:
        with closing(sqlite3.connect(tmp_path / "udl.db")) as raw:
            raw.execute("DROP TABLE record_lease")

        with pytest.raises(DatabaseError, match="no such table"):
            await db.list_records(Lease, RecordQuery())


async def test_a_records_table_that_cannot_be_made_is_a_database_error(
    make_db: MakeDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(conn: Connection) -> None:
        raise SQLAlchemyError("disk full")

    try:
        async with make_db("udl.db") as db:

            class Unmade(Record):  # (a kind the database did not know when it connected)
                kind = "test_unmade"

                @classmethod
                def example(cls) -> Unmade:
                    return cls()

            monkeypatch.setattr(db, "_lock_schema", full)

            with pytest.raises(DatabaseError, match="disk full"):
                await db.list_records(Unmade, RecordQuery())
    finally:
        RECORD_KINDS.pop("test_unmade", None)
