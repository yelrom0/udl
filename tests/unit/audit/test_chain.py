"""The audit chain: verify names the first bad entry for every kind of tampering."""

import pytest

from udl.audit.log import verify_entries
from udl.audit.models import AuditEntry
from udl.errors import DatabaseError


def _entry(seq: int, prev: str = "") -> AuditEntry:
    from udl.audit.log import entry_hash

    entry = AuditEntry(
        log="hub",
        seq=seq,
        actor="user:alice",
        via="api",
        action=f"act-{seq}",
        outcome="ok",
        by="human",
        prev_hash=prev,
    )
    return entry.model_copy(update={"hash": entry_hash(entry)})


def _chain() -> list[AuditEntry]:
    first = _entry(1)
    second = _entry(2, first.hash)
    third = _entry(3, second.hash)
    return [first, second, third]


def test_verify_accepts_an_intact_chain() -> None:
    verify_entries(_chain(), "hub")


def test_a_changed_entry_is_named() -> None:
    entries = _chain()
    entries[1] = entries[1].model_copy(update={"action": "changed"})
    with pytest.raises(DatabaseError, match="entry 2"):
        verify_entries(entries, "hub")


def test_a_removed_entry_is_named() -> None:
    entries = _chain()
    del entries[1]
    with pytest.raises(DatabaseError, match="entry 2"):
        verify_entries(entries, "hub")


def test_an_inserted_entry_is_named() -> None:
    entries = _chain()
    entries.insert(1, _entry(2, entries[0].hash))
    with pytest.raises(DatabaseError, match="entry 3"):
        verify_entries(entries, "hub")


def test_two_swapped_entries_name_the_first_bad_one() -> None:
    entries = _chain()
    entries[1], entries[2] = entries[2], entries[1]
    with pytest.raises(DatabaseError, match="entry 2"):
        verify_entries(entries, "hub")
