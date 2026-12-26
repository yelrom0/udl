"""
-------------------
- test_mongodb.py -
-------------------

MongoDBPlugin, without a server: the URLs it takes, what it needs installed, and what it does
before it is connected (the contract suite and tests/integration/test_mongodb.py run it against
a server)
"""

# System Imports
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

# Package Imports
import pymongo
import pytest
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.monitoring import (
    CommandFailedEvent,
    CommandListener,
    CommandStartedEvent,
    CommandSucceededEvent,
)

from support.records import Note, NoteStatus

# Local Imports
from udl.config import DBConnectionConfig
from udl.db.models import Site
from udl.db.records import RECORD_KINDS, Record, RecordQuery
from udl.errors import ConfigError, DatabaseError
from udl.plugins.apps.orch.records import Task
from udl.plugins.databases.mongodb import MongoDBPlugin
from udl.plugins.registry import DATABASES, PluginRegistry
from udl.plugins.requirements import RequirementKind

T0 = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)


def connection(url: str) -> DBConnectionConfig:
    return DBConnectionConfig(name="shared", plugin="mongodb", url=url)


def test_it_is_the_mongodb_plugin() -> None:
    assert PluginRegistry.discover().get(DATABASES, "mongodb") is MongoDBPlugin


@pytest.mark.parametrize(
    "url",
    [
        "mongodb://udl:secret@nas:27018/udl",
        "mongodb://nas",
        "mongodb+srv://udl:secret@cluster.example.net/udl?retryWrites=true",
    ],
)
def test_it_takes_mongodb_urls(url: str) -> None:
    MongoDBPlugin(connection(url))


@pytest.mark.parametrize(
    "url", ["postgresql://udl:secret@nas/udl", "sqlite:///udl.db", "nas:27017", "memory://"]
)
def test_a_url_that_is_not_mongodb_is_refused_without_showing_its_password(url: str) -> None:
    with pytest.raises(ConfigError, match="'shared' is not a MongoDB URL") as caught:
        MongoDBPlugin(connection(url))

    assert "secret" not in caught.value.message


def test_it_needs_pymongo() -> None:
    [requirement] = MongoDBPlugin.requires

    assert (requirement.kind, requirement.name) == (RequirementKind.MODULE, "pymongo")
    assert requirement.hint is not None
    assert "mongodb" in requirement.hint
    assert requirement.met()


async def test_it_is_unhealthy_and_refuses_work_until_connected() -> None:
    db = MongoDBPlugin(connection("mongodb://nas/udl"))

    assert await db.health() is False
    with pytest.raises(DatabaseError, match="'shared' database is not connected"):
        await db.upsert_site(Site(key="example.com"))
    await db.close()  # (closing a database that is not connected does nothing)


@pytest.mark.parametrize(
    ("url", "problem"),
    [
        ("mongodb://udl:secret@nas:http/udl", "Port contains non-digit characters"),
        ("mongodb://udl:secret@/udl", "Empty host"),
    ],
)
async def test_an_invalid_url_is_a_database_error_on_connect_without_the_password(
    url: str, problem: str
) -> None:
    db = MongoDBPlugin(connection(url))

    with pytest.raises(DatabaseError, match=problem) as caught:
        await db.connect()

    assert "secret" not in str(caught.value)
    assert await db.health() is False


async def test_a_commit_that_fails_is_a_database_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """The session and the commit run outside `_errors()`: a WriteConflict, a transient error or
    a primary that stepped down at commit must still come out as udl's `DatabaseError`, not as
    pymongo's own error (27.3a's contract: a batch fails as a batch)."""
    from pymongo.errors import PyMongoError

    inserted: list[dict[str, object]] = []

    class Collection:
        async def find_one_and_update(self, *args: object, **kwargs: object) -> None:
            return None  # (not there yet: it is inserted)

        async def insert_one(self, document: dict[str, object], **kwargs: object) -> None:
            inserted.append(document)

    class Transaction:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc: object) -> None:
            raise PyMongoError("commit failed: the primary stepped down")

    class Session:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def start_transaction(self) -> Transaction:
            return Transaction()

    class Client:
        def start_session(self) -> Session:
            return Session()

    async def collection_of[R: Record](kind: type[R]) -> Collection:
        del kind
        return Collection()

    db = MongoDBPlugin(connection("mongodb://nas/udl"))
    assert db.transactions is True  # (nothing asked the deployment: the batch assumes it has them)
    monkeypatch.setattr(db, "_client", Client())
    monkeypatch.setattr(db, "_records_of", collection_of)

    with pytest.raises(DatabaseError, match="commit failed") as caught:
        await db.upsert_records([Note(topic="t", slug="s")])

    assert isinstance(caught.value.__cause__, PyMongoError)
    assert len(inserted) == 1  # (the write went in; only the commit failed)


def raw(url: str) -> pymongo.MongoClient[dict[str, Any]]:
    return pymongo.MongoClient(url)


def old_note(record: Note, missing: str) -> dict[str, Any]:
    """A Note document as an older udl stored it: without the named field."""
    document = record.model_dump(mode="json")
    document["_id"] = document.pop("id")
    document.pop(missing)
    return document


async def test_an_unreadable_old_document_warns_and_the_others_are_filled(
    mongodb_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    good = Note(topic="inbox", slug="good", due=T0, created_at=T0, updated_at=T0)
    bad_id = uuid4()
    marker = "a-value-that-must-not-be-logged-32.14"
    with raw(mongodb_url) as client:
        client.get_default_database()["record_test_note"].insert_many(
            [
                old_note(good, "status"),
                {
                    "_id": str(bad_id),
                    "created_at": "2026-01-02T03:04:05.678901+00:00",
                    "updated_at": "2026-01-02T03:04:05.678901+00:00",
                    "topic": "inbox",
                    "slug": "bad",
                    "count": marker,
                },
            ]
        )

    with caplog.at_level(logging.WARNING, logger="udl.plugins.databases.mongodb"):
        async with MongoDBPlugin(connection(mongodb_url)) as db:
            assert await db.get_record(Note, good.id) == good
            assert await db.list_records(Note, RecordQuery(where={"status": NoteStatus.OPEN})) == [
                good
            ]

    warnings = [
        record.getMessage()
        for record in caplog.records
        if "could not be read" in record.getMessage()
    ]
    assert len(warnings) == 1
    assert "test_note" in warnings[0]
    assert str(bad_id) in warnings[0]
    assert "ValidationError" in warnings[0]
    assert marker not in caplog.text


async def test_old_documents_are_filled_in_more_than_one_batch(
    mongodb_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("udl.plugins.databases.mongodb._FILL_BATCH", 2)
    records = [
        Note(
            topic="inbox",
            slug=f"old-{index}",
            due=T0,
            created_at=T0 + timedelta(seconds=index),
            updated_at=T0 + timedelta(seconds=index),
        )
        for index in range(5)
    ]
    with raw(mongodb_url) as client:
        client.get_default_database()["record_test_note"].insert_many(
            [old_note(record, "status") for record in records]
        )

    async with MongoDBPlugin(connection(mongodb_url)) as db:
        found = await db.list_records(
            Note, RecordQuery(where={"status": NoteStatus.OPEN}, limit=10)
        )

    assert {record.id for record in found} == {record.id for record in records}


async def test_an_old_task_gets_state_filled_and_found_in_mongodb(
    mongodb_url: str,
) -> None:
    task = Task.example().model_copy(update={"state": "ready"})
    with raw(mongodb_url) as client:
        database = client.get_default_database()
        document = task.model_dump(mode="json")
        document["_id"] = document.pop("id")
        database["record_orch_task"].insert_one(document)
        database["filled_fields"].insert_one(
            {
                "_id": "orch_task",
                "fields": ["project", "feature", "key", "assignee", "position"],
            }
        )

    async with MongoDBPlugin(connection(mongodb_url)) as db:
        found = await db.list_records(Task, RecordQuery(where={"state": "ready"}))
        assert [one.id for one in found] == [task.id]

    with raw(mongodb_url) as client:
        filled = client.get_default_database()["filled_fields"].find_one({"_id": "orch_task"})
        assert filled is not None
        assert "state" in filled["fields"]


async def test_a_field_another_udl_wrote_meanwhile_is_kept(
    mongodb_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = Note(topic="inbox", slug="raced", due=T0, created_at=T0, updated_at=T0)
    old = old_note(record, "status")
    with raw(mongodb_url) as client:
        client.get_default_database()["record_test_note"].insert_one(old)
    original = AsyncCollection[dict[str, Any]].bulk_write
    wrote = False

    async def bulk_write_with_other_udl(
        self: AsyncCollection[dict[str, Any]],
        requests: Any,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        nonlocal wrote
        if not wrote:
            wrote = True
            with raw(mongodb_url) as client:
                client.get_default_database()["record_test_note"].update_one(
                    {"_id": str(record.id)}, {"$set": {"status": "done"}}
                )
        return await original(self, requests, *args, **kwargs)

    monkeypatch.setattr(AsyncCollection, "bulk_write", bulk_write_with_other_udl)

    async with MongoDBPlugin(connection(mongodb_url)) as db:
        found = await db.get_record(Note, record.id)

    assert wrote
    assert found == record.model_copy(update={"status": NoteStatus.DONE})
    with raw(mongodb_url) as client:
        document = client.get_default_database()["record_test_note"].find_one(
            {"_id": str(record.id)}
        )
    assert document is not None
    assert document["updated_at"] == old["updated_at"]


class _Commands(CommandListener):
    def __init__(self) -> None:
        self.names: list[str] = []

    def started(self, event: CommandStartedEvent) -> None:
        self.names.append(event.command_name)

    def succeeded(self, event: CommandSucceededEvent) -> None:
        del event

    def failed(self, event: CommandFailedEvent) -> None:
        del event


async def test_an_up_to_date_database_gets_no_update(
    mongodb_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with MongoDBPlugin(connection(mongodb_url)) as db:
        await db.upsert_record(
            Note(topic="inbox", slug="ready", due=T0, created_at=T0, updated_at=T0)
        )
    listener = _Commands()
    original = pymongo.AsyncMongoClient

    def client_with_listener(*args: Any, **kwargs: Any) -> Any:
        kwargs["event_listeners"] = [listener]
        return original(*args, **kwargs)

    monkeypatch.setattr(pymongo, "AsyncMongoClient", client_with_listener)

    async with MongoDBPlugin(connection(mongodb_url)):
        pass

    assert "update" not in listener.names


class _CommandsOn(CommandListener):
    def __init__(self) -> None:
        self.events: list[CommandStartedEvent] = []

    def started(self, event: CommandStartedEvent) -> None:
        self.events.append(event)

    def succeeded(self, event: CommandSucceededEvent) -> None:
        del event

    def failed(self, event: CommandFailedEvent) -> None:
        del event


async def test_a_second_start_reads_no_documents_and_warns_once(
    mongodb_url: str, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = Note(topic="inbox", slug="good-once", due=T0, created_at=T0, updated_at=T0)
    bad_id = uuid4()
    with raw(mongodb_url) as client:
        client.get_default_database()["record_test_note"].insert_many(
            [
                old_note(good, "status"),
                {"_id": str(bad_id), "topic": "inbox", "slug": "bad", "count": "not-a-number"},
            ]
        )
    with caplog.at_level(logging.WARNING, logger="udl.plugins.databases.mongodb"):
        async with MongoDBPlugin(connection(mongodb_url)):
            pass
    warnings = [one for one in caplog.records if "could not be read" in one.getMessage()]
    assert len(warnings) == 1

    listener = _CommandsOn()
    original = pymongo.AsyncMongoClient

    def client_with_listener(*args: Any, **kwargs: Any) -> Any:
        kwargs["event_listeners"] = [listener]
        return original(*args, **kwargs)

    monkeypatch.setattr(pymongo, "AsyncMongoClient", client_with_listener)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="udl.plugins.databases.mongodb"):
        async with MongoDBPlugin(connection(mongodb_url)):
            pass
    assert not [one for one in caplog.records if "could not be read" in one.getMessage()]
    finds = [
        event
        for event in listener.events
        if event.command_name == "find" and event.command.get("find") == "record_test_note"
    ]
    assert finds == []
    assert "update" not in [event.command_name for event in listener.events]


async def test_a_unique_rule_old_documents_break_after_filling_is_a_database_error(
    mongodb_url: str,
) -> None:
    marker = "value-that-must-not-be-shown-32.14"

    class UniqueOld(Record):
        kind = "test_unique_old_fill"
        indexed = ("code",)
        unique = (("code",),)

        code: str = marker

        @classmethod
        def example(cls) -> UniqueOld:
            return cls()

    try:
        with raw(mongodb_url) as client:
            collection = client.get_default_database()["record_test_unique_old_fill"]
            collection.insert_many(
                [
                    {
                        "_id": str(uuid4()),
                        "created_at": T0.isoformat(),
                        "updated_at": T0.isoformat(),
                    },
                    {
                        "_id": str(uuid4()),
                        "created_at": T0.isoformat(),
                        "updated_at": T0.isoformat(),
                    },
                ]
            )

        db = MongoDBPlugin(connection(mongodb_url))
        try:
            with pytest.raises(DatabaseError) as caught:
                await db.connect()
        finally:
            await db.close()
    finally:
        RECORD_KINDS.pop("test_unique_old_fill", None)

    message = str(caught.value)
    assert "shared" in message
    assert "record_test_unique_old_fill" in message
    assert "code" in message
    assert caught.value.hint is not None
    assert "Remove one" in caught.value.hint
    assert marker not in message
