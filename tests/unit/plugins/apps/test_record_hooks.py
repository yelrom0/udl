"""Record hooks in app plugins (32.29)."""

# Package Imports
# Local Imports
from contextlib import suppress

import pytest

from udl.db.records import RECORD_KINDS, Record
from udl.errors import PluginError
from udl.plugins.apps.base import _record_hooks, notify_record_changed, watch_records


class Watched(Record):
    kind = "test_watched_record"
    value: str = ""

    @classmethod
    def example(cls) -> Watched:
        return cls()


@pytest.fixture(scope="module", autouse=True)
def _forget_the_test_kind() -> object:
    yield
    RECORD_KINDS.pop("test_watched_record", None)
    _record_hooks.pop("test_watched_record", None)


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
