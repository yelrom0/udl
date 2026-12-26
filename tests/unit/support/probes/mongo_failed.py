"""
------------------
- mongo_failed.py -
------------------

A probe for test_conftest.py, never collected on its own: a MongoDB test that fails still has its
documents cleaned away for the next test in the worker.
"""

# System Imports
import os
from pathlib import Path

# Package Imports
import pymongo


def _said() -> Path:
    return Path(os.environ["PROBE_SAID"])


def _database(url: str) -> pymongo.MongoClient[dict[str, object]]:
    return pymongo.MongoClient(url)


def test_a_failed_use_leaves_a_document(mongodb_emptied_url: str) -> None:
    _said().write_text(mongodb_emptied_url)
    with _database(mongodb_emptied_url) as client:
        client.get_default_database()["failed"].insert_one({"name": "left"})
    raise RuntimeError("the use failed on purpose")


def test_after_a_failed_use_the_database_is_empty(mongodb_emptied_url: str) -> None:
    assert mongodb_emptied_url == _said().read_text()
    with _database(mongodb_emptied_url) as client:
        assert client.get_default_database()["failed"].count_documents({}) == 0
