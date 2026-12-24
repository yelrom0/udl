"""Record hooks in app plugins (32.29)."""

# Package Imports
from collections.abc import Iterator
from contextlib import suppress

import pytest

# Local Imports
from udl.db.records import RECORD_KINDS, Record
from udl.errors import PluginError
from udl.plugins.apps.base import notify_record_changed, unwatch_records, watch_records


@pytest.fixture
def watched() -> Iterator[type[Record]]:
    class Watched(Record):
        kind = "test_watched_record"
        value: str = ""

        @classmethod
        def example(cls) -> Watched:
            return cls()

    yield Watched
    RECORD_KINDS.pop("test_watched_record", None)
    unwatch_records(Watched)


def test_a_watched_record_reaches_its_hook(watched: type[Record]) -> None:
    seen: list[Record] = []
    watch_records(watched, seen.append)
    record = watched()
    notify_record_changed(record)
    assert seen == [record]


def test_a_second_hook_for_the_same_kind_is_refused(watched: type[Record]) -> None:
    with suppress(PluginError):
        watch_records(watched, lambda record: None)
    with pytest.raises(PluginError, match="already watching"):
        watch_records(watched, lambda record: None)
