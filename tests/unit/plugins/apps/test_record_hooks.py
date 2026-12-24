"""Record hooks in app plugins (32.29)."""

# Package Imports
# Local Imports
from contextlib import suppress

import pytest

from udl.db.records import Record
from udl.errors import PluginError
from udl.plugins.apps.base import notify_record_changed, watch_records


class Watched(Record):
    kind = "test_watched_record"
    value: str = ""

    @classmethod
    def example(cls) -> Watched:
        return cls()


def test_a_watched_record_reaches_its_hook() -> None:
    seen: list[Watched] = []
    watch_records(Watched, seen.append)
    record = Watched(value="a")
    notify_record_changed(record)
    assert seen == [record]


def test_a_second_hook_for_the_same_kind_is_refused() -> None:
    with suppress(PluginError):
        watch_records(Watched, lambda record: None)
    with pytest.raises(PluginError, match="already watching"):
        watch_records(Watched, lambda record: None)
