"""
------------------
- mongo_shared.py -
------------------

A probe for test_conftest.py, never collected on its own: the MongoDB tests share one database
per worker, emptied after each test; a test that changes the shape of the database (adds a
collection or drops an index) gets a fresh one, and the direct `mongodb_url` fixture still gives
a new database every time.
"""

# System Imports
import os
from pathlib import Path

# Package Imports
import pymongo


def _said() -> Path:
    return Path(os.environ["PROBE_SAID"])


def _remember(url: str) -> None:
    _said().write_text(url)


def _remembered() -> str:
    return _said().read_text()


def _database(url: str) -> pymongo.MongoClient[dict[str, object]]:
    return pymongo.MongoClient(url)


def test_a_first_use_leaves_a_document(mongodb_emptied_url: str) -> None:
    _remember(mongodb_emptied_url)
    with _database(mongodb_emptied_url) as client:
        indexed = client.get_default_database()["indexed"]
        indexed.create_index("name")
        indexed.insert_one({"name": "kept"})


def test_the_next_use_gets_the_same_database_empty(mongodb_emptied_url: str) -> None:
    assert mongodb_emptied_url == _remembered()
    with _database(mongodb_emptied_url) as client:
        database = client.get_default_database()
        assert database["indexed"].count_documents({}) == 0
        assert "indexed" in database.list_collection_names()


def test_a_use_that_drops_an_index_changes_the_shape(mongodb_emptied_url: str) -> None:
    with _database(mongodb_emptied_url) as client:
        client.get_default_database()["indexed"].drop_index("name_1")


def test_after_a_dropped_index_the_next_use_gets_a_fresh_database(
    mongodb_emptied_url: str,
) -> None:
    with _database(mongodb_emptied_url) as client:
        assert client.get_default_database().list_collection_names() == []


def test_a_use_that_adds_a_collection_changes_the_shape(mongodb_emptied_url: str) -> None:
    with _database(mongodb_emptied_url) as client:
        client.get_default_database()["extra"].insert_one({"name": "new"})


def test_after_a_new_collection_the_next_use_gets_a_fresh_database(
    mongodb_emptied_url: str,
) -> None:
    with _database(mongodb_emptied_url) as client:
        assert client.get_default_database().list_collection_names() == []


def test_a_direct_mongodb_url_use(mongodb_url: str) -> None:
    _remember(mongodb_url)


def test_another_direct_mongodb_url_gets_a_new_database(mongodb_url: str) -> None:
    assert mongodb_url != _remembered()
