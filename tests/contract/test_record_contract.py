"""
---------------------------
- test_record_contract.py -
---------------------------

The behaviour every database plugin must have with records (udl.db.records): the kinds of data
automations keep (accounts, subscriptions, events...), and the leases that keep two udls from
doing the same work. Each test runs once per plugin in conftest.py's CONNECTIONS.
"""

# System Imports
import asyncio
from datetime import UTC, date, datetime, timedelta, timezone
from uuid import UUID, uuid4

# Package Imports
import pytest

# Local Imports
from support.databases import OlderRecordHook
from support.records import Detail, HubNote, Note, NoteStatus, Tally
from udl.db.records import RECORD_KINDS, Lease, Record, RecordQuery, record_kinds
from udl.errors import DuplicateKey
from udl.people.records import (
    AccessToken,
    Invite,
    Membership,
    PasskeyCredential,
    PasswordCredential,
    ProjectRole,
    Role,
    TotpCredential,
    User,
)
from udl.plugins.apps.orch.records import ProjectMember
from udl.plugins.databases.base import DatabasePlugin

T0 = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)
LONG = timedelta(minutes=5)
MINUTE = timedelta(minutes=1)


def note(topic: str = "inbox", slug: str | None = None, **fields: object) -> Note:
    return Note.model_validate({"topic": topic, "slug": slug or uuid4().hex, **fields})


async def stored(db: DatabasePlugin, *notes: Note) -> list[Note]:
    return [await db.upsert_record(found) for found in notes]


# ---------------------------------------------------------------------------------------------
# Storing records
# ---------------------------------------------------------------------------------------------


async def test_an_unknown_record_is_none(db: DatabasePlugin) -> None:
    assert await db.get_record(Note, uuid4()) is None


async def test_a_batch_is_stored_and_given_back(db: DatabasePlugin) -> None:
    first, second = note(slug="a"), note(slug="b")

    stored = await db.upsert_records([first, second])

    assert [found.slug for found in stored] == ["a", "b"]
    assert await db.get_record(Note, first.id) == first
    assert await db.get_record(Note, second.id) == second


async def test_an_empty_batch_stores_nothing(db: DatabasePlugin) -> None:
    assert await db.upsert_records([]) == []


async def test_a_batch_with_one_bad_record_writes_none(db: DatabasePlugin) -> None:
    # (A queue's positions are written together: half of one is a queue with two tasks in one
    # place, so a batch is all or nothing.)
    await stored(db, note(slug="taken"))
    first, bad = note(slug="a"), note(slug="taken")

    with pytest.raises(DuplicateKey):
        await db.upsert_records([first, bad])

    if db.transactions:
        assert await db.get_record(Note, first.id) is None
        assert [found.slug for found in await db.list_records(Note, RecordQuery())] == ["taken"]
    else:
        # (A standalone MongoDB has none: it says so with `transactions`, and writes in order,
        # so the record before the bad one stays.)
        assert await db.get_record(Note, first.id) is not None


async def test_a_batch_keeps_a_stored_records_created_at(db: DatabasePlugin) -> None:
    record = note(slug="a")
    (kept,) = await stored(db, record.model_copy(update={"created_at": T0, "updated_at": T0}))

    (updated,) = await db.upsert_records(
        [kept.model_copy(update={"count": 2, "created_at": T0 + MINUTE, "updated_at": T0 + MINUTE})]
    )

    assert updated.created_at == T0
    assert updated.count == 2


async def test_a_stored_record_round_trips(db: DatabasePlugin) -> None:
    record = note(
        status=NoteStatus.DONE,
        count=-(2**40),
        flag=True,
        owner=uuid4(),
        # Stored as the same instant, whatever the timezone.
        due=T0.astimezone(timezone(timedelta(hours=-3))),
        ref="r1",
        body={"list": [1, None, True, 2.5], "nested": {"a": "b"}},
        detail=Detail(words=["x", "y"], weight=0.5),
        created_at=T0,
        updated_at=T0 + timedelta(seconds=1),
    )

    assert await db.upsert_record(record) == record
    found = await db.get_record(Note, record.id)

    assert found == record
    assert isinstance(found, Note)
    assert isinstance(found.detail, Detail)  # (JSON data comes back as its model)


async def test_upserting_a_stored_record_replaces_it_keeping_when_it_was_created(
    db: DatabasePlugin,
) -> None:
    [original] = await stored(db, note(count=1, created_at=T0, updated_at=T0))
    later = T0 + timedelta(days=1)

    updated = await db.upsert_record(
        original.model_copy(update={"count": 2, "created_at": later, "updated_at": later})
    )

    # (The caller stamps the times, from its clock: DBManager.)
    assert (updated.id, updated.count, updated.created_at) == (original.id, 2, T0)
    assert updated.updated_at == later
    assert await db.get_record(Note, original.id) == updated
    assert len(await db.list_records(Note, RecordQuery())) == 1


async def test_records_of_each_kind_are_kept_apart(db: DatabasePlugin) -> None:
    [kept] = await stored(db, note())
    tally = await db.upsert_record(Tally(name="t", total=3))

    assert await db.list_records(Note, RecordQuery()) == [kept]
    assert await db.list_records(Tally, RecordQuery()) == [tally]
    assert await db.get_record(Tally, kept.id) is None


async def test_updating_a_stored_record_writes_it_only_when_it_is_still_there(
    db: DatabasePlugin,
) -> None:
    [original] = await stored(db, note(count=1, created_at=T0, updated_at=T0))
    later = T0 + timedelta(days=1)
    changed = original.model_copy(update={"count": 2, "updated_at": later})

    assert await db.update_record(changed) is True
    assert await db.get_record(Note, original.id) == changed

    await db.delete_record(Note, original.id)
    assert await db.update_record(changed.model_copy(update={"count": 3})) is False
    assert await db.get_record(Note, original.id) is None
    assert await db.list_records(Note, RecordQuery()) == []


async def test_updating_a_record_to_another_s_unique_key_is_refused(db: DatabasePlugin) -> None:
    first, second = await stored(db, note("inbox", "a"), note("inbox", "b"))

    with pytest.raises(DuplicateKey):
        await db.update_record(second.model_copy(update={"slug": "a"}))

    assert await db.get_record(Note, second.id) == second
    assert await db.get_record(Note, first.id) == first


async def test_deleting_a_record(db: DatabasePlugin) -> None:
    gone, kept = await stored(db, note(), note())

    assert await db.delete_record(Note, gone.id) is True
    assert await db.delete_record(Note, gone.id) is False

    assert await db.get_record(Note, gone.id) is None
    assert await db.list_records(Note, RecordQuery()) == [kept]


async def test_swapping_a_record_checks_the_old_value(db: DatabasePlugin) -> None:
    [original] = await stored(db, note(count=1, created_at=T0, updated_at=T0))
    newer = original.model_copy(
        update={"count": 2, "created_at": T0 + MINUTE, "updated_at": T0 + MINUTE}
    )

    assert await db.swap_record(original, newer) is True
    found = await db.get_record(Note, original.id)
    assert found == newer.model_copy(update={"created_at": T0})

    stale = original.model_copy(update={"count": 3, "updated_at": T0 + 2 * MINUTE})
    assert await db.swap_record(original, stale) is False
    assert await db.get_record(Note, original.id) == found

    missing = note(created_at=T0, updated_at=T0)
    assert (
        await db.swap_record(missing, missing.model_copy(update={"updated_at": T0 + MINUTE}))
        is False
    )


async def test_swapping_a_record_uses_only_the_id_and_timestamps(db: DatabasePlugin) -> None:
    [original] = await stored(db, note(count=1, created_at=T0, updated_at=T0))
    old = original.model_copy(update={"count": 99})
    newer = original.model_copy(update={"count": 2, "updated_at": T0 + MINUTE})

    assert await db.swap_record(old, newer) is True
    assert await db.get_record(Note, original.id) == newer.model_copy(update={"created_at": T0})


async def test_swapping_a_record_refuses_a_different_id_or_earlier_time(
    db: DatabasePlugin,
) -> None:
    [original] = await stored(db, note(created_at=T0, updated_at=T0))
    other = original.model_copy(update={"id": uuid4(), "updated_at": T0 + MINUTE})
    with pytest.raises(ValueError, match="same id"):
        await db.swap_record(original, other)

    for when in (T0, T0 - MINUTE):
        earlier = original.model_copy(update={"updated_at": when})
        with pytest.raises(ValueError, match="later"):
            await db.swap_record(original, earlier)


async def test_a_record_is_swapped_by_one_of_many_at_once(
    db: DatabasePlugin, other: DatabasePlugin
) -> None:
    [original] = await stored(db, note(count=0, created_at=T0, updated_at=T0))

    results = await asyncio.gather(
        *(
            (db if index % 2 else other).swap_record(
                original,
                original.model_copy(
                    update={"count": index + 1, "updated_at": T0 + timedelta(seconds=index + 1)}
                ),
            )
            for index in range(10)
        )
    )

    assert sum(results) == 1
    found = await db.get_record(Note, original.id)
    assert found is not None
    assert found.count in range(1, 11)


async def test_changing_a_record_does_not_change_the_stored_one(db: DatabasePlugin) -> None:
    record = note(body={"a": [1]})
    returned = await db.upsert_record(record)

    record.body["a"] = [2]
    returned.body["a"] = [3]
    [listed] = await db.list_records(Note, RecordQuery())
    listed.body["a"] = [4]

    found = await db.get_record(Note, record.id)
    assert found is not None
    assert found.body == {"a": [1]}


# ---------------------------------------------------------------------------------------------
# Unique keys
# ---------------------------------------------------------------------------------------------


async def test_a_record_with_another_s_unique_key_is_refused(db: DatabasePlugin) -> None:
    [first] = await stored(db, note("inbox", "a", count=1))

    with pytest.raises(DuplicateKey, match="test_note"):
        await db.upsert_record(note("inbox", "a", count=2))

    assert await db.list_records(Note, RecordQuery()) == [first]


async def test_changing_a_record_to_another_s_unique_key_is_refused(db: DatabasePlugin) -> None:
    first, second = await stored(db, note("inbox", "a"), note("inbox", "b"))

    with pytest.raises(DuplicateKey):
        await db.upsert_record(second.model_copy(update={"slug": "a"}))

    assert await db.get_record(Note, second.id) == second
    assert await db.get_record(Note, first.id) == first


async def test_a_unique_key_is_every_field_of_it_together(db: DatabasePlugin) -> None:
    records = await stored(db, note("inbox", "a"), note("outbox", "a"), note("inbox", "b"))

    assert len(await db.list_records(Note, RecordQuery())) == len(records)


async def test_records_whose_unique_field_is_empty_never_clash(db: DatabasePlugin) -> None:
    await stored(db, note(ref=None), note(ref=None), note(ref="x"))

    with pytest.raises(DuplicateKey):
        await db.upsert_record(note(ref="x"))

    assert len(await db.list_records(Note, RecordQuery())) == 3


async def test_a_record_upserted_again_keeps_its_own_unique_key(db: DatabasePlugin) -> None:
    [record] = await stored(db, note("inbox", "a"))

    again = await db.upsert_record(record.model_copy(update={"count": 9}))

    assert again.count == 9


# ---------------------------------------------------------------------------------------------
# Listing records
# ---------------------------------------------------------------------------------------------


async def test_records_are_listed_newest_first_to_the_microsecond(db: DatabasePlugin) -> None:
    second = T0.replace(microsecond=0)
    times = [
        second,
        second + timedelta(microseconds=1),
        second + timedelta(milliseconds=500),
        (second + timedelta(seconds=1)).astimezone(timezone(timedelta(hours=-5))),
    ]
    records = [note(created_at=at) for at in times]
    await stored(db, *reversed(records))

    assert await db.list_records(Note, RecordQuery()) == records[::-1]


async def test_records_made_at_the_same_time_are_listed_by_id(db: DatabasePlugin) -> None:
    records = await stored(db, *(note(created_at=T0) for _ in range(5)))

    listed = await db.list_records(Note, RecordQuery())

    assert listed == sorted(records, key=lambda record: record.id, reverse=True)


@pytest.mark.parametrize(
    ("where", "wanted"),
    [
        ({"topic": "outbox"}, ["b"]),
        ({"status": "done"}, ["b", "c"]),
        ({"status": NoteStatus.DONE, "topic": "inbox"}, ["c"]),
        ({"count": 7}, ["c"]),
        ({"flag": True}, ["a"]),
        ({"flag": False}, ["b", "c"]),
        ({"owner": "00000000-0000-0000-0000-00000000000a"}, ["a"]),
        ({"owner": None}, ["b", "c"]),
        ({"due": T0.astimezone(timezone(timedelta(hours=2)))}, ["b"]),
        ({"ref": "r"}, []),
    ],
)
async def test_records_are_listed_by_their_indexed_fields(
    db: DatabasePlugin, where: dict[str, object], wanted: list[str]
) -> None:
    await stored(
        db,
        note("inbox", "a", flag=True, owner=UUID(int=10), created_at=T0 + timedelta(seconds=3)),
        note("outbox", "b", status="done", due=T0, created_at=T0 + timedelta(seconds=2)),
        note("inbox", "c", status="done", count=7, created_at=T0 + timedelta(seconds=1)),
    )

    listed = await db.list_records(Note, RecordQuery(where=where))

    assert [record.slug for record in listed] == wanted


_AMONG_CASES: list[tuple[dict[str, frozenset[object]], list[str]]] = [
    ({"status": frozenset({NoteStatus.DONE})}, ["b", "c"]),
    ({"topic": frozenset({"inbox"})}, ["a", "c"]),
    ({"count": frozenset({7, 99})}, ["c"]),
    ({"owner": frozenset({UUID(int=10)})}, ["a"]),
    ({"flag": frozenset({True})}, ["a"]),
    ({"status": frozenset({NoteStatus.DONE}), "topic": frozenset({"outbox"})}, ["b"]),
    ({"topic": frozenset({"nowhere"})}, []),
    ({"topic": frozenset[str]()}, []),
]


@pytest.mark.parametrize(("among", "wanted"), _AMONG_CASES)
async def test_records_are_listed_by_any_of_several_indexed_values(
    db: DatabasePlugin, among: dict[str, frozenset[object]], wanted: list[str]
) -> None:
    await stored(
        db,
        note("inbox", "a", flag=True, owner=UUID(int=10), created_at=T0 + timedelta(seconds=3)),
        note("outbox", "b", status="done", count=3, created_at=T0 + timedelta(seconds=2)),
        note("inbox", "c", status="done", count=7, created_at=T0 + timedelta(seconds=1)),
    )

    listed = await db.list_records(Note, RecordQuery(among=among))

    assert [record.slug for record in listed] == wanted


async def test_among_goes_with_where_limit_and_order(db: DatabasePlugin) -> None:
    await stored(
        db,
        note("inbox", "a", status="done", count=1, created_at=T0 + timedelta(seconds=3)),
        note("inbox", "b", status="done", count=3, created_at=T0 + timedelta(seconds=2)),
        note("inbox", "c", status="open", count=9, created_at=T0 + timedelta(seconds=1)),
        note("outbox", "d", status="done", count=9, created_at=T0),
    )

    listed = await db.list_records(
        Note,
        RecordQuery(
            among={"status": frozenset({NoteStatus.DONE})},
            where={"topic": "inbox"},
            order_by="count",
            limit=1,
        ),
    )

    assert [record.slug for record in listed] == ["b"]


async def test_among_refuses_a_field_that_is_not_indexed_and_a_bad_value(
    db: DatabasePlugin,
) -> None:
    with pytest.raises(ValueError, match="not looked up"):
        await db.list_records(Note, RecordQuery(among={"body": frozenset({"x"})}))
    with pytest.raises(ValueError, match="validation error"):
        await db.list_records(Note, RecordQuery(among={"status": frozenset({"bogus"})}))


async def test_records_are_listed_since_and_until_when_they_were_made(db: DatabasePlugin) -> None:
    records = await stored(db, *(note(created_at=T0 + timedelta(minutes=n)) for n in range(5)))

    since = await db.list_records(Note, RecordQuery(since=T0 + timedelta(minutes=2)))
    until = await db.list_records(Note, RecordQuery(until=T0 + timedelta(minutes=2)))
    between = await db.list_records(
        Note, RecordQuery(since=T0 + timedelta(minutes=1), until=T0 + timedelta(minutes=3))
    )

    assert since == records[:1:-1]  # (from that time on)
    assert until == records[1::-1]  # (before it)
    assert between == records[2:0:-1]


@pytest.mark.parametrize(
    ("missing", "where"),
    [("status", {"status": NoteStatus.OPEN}), ("owner", {"owner": None})],
)
async def test_an_older_record_missing_an_indexed_field_is_filled_and_found(
    db: DatabasePlugin,
    store_older: OlderRecordHook,
    missing: str,
    where: dict[str, object],
) -> None:
    older = note("inbox", f"older-{missing}", due=T0, created_at=T0, updated_at=T0)
    await store_older(Note, older, [missing])

    await db.close()
    await db.connect()

    assert await db.get_record(Note, older.id) == older
    assert await db.list_records(Note, RecordQuery(where=where)) == [older]
    assert await db.list_records(Note, RecordQuery(before={"due": T0 + MINUTE})) == [older]

    saved = older.model_copy(update={"count": 1, "updated_at": T0 + MINUTE})
    assert await db.upsert_record(saved) == saved
    swapped = saved.model_copy(update={"count": 2, "updated_at": T0 + 2 * MINUTE})
    assert await db.swap_record(saved, swapped) is True
    assert await db.get_record(Note, older.id) == swapped


async def test_records_are_listed_before_an_indexed_time(db: DatabasePlugin) -> None:
    records = await stored(
        db,
        note("inbox", "a", due=T0, created_at=T0 + timedelta(seconds=3)),
        note("inbox", "b", due=T0 + timedelta(hours=1), created_at=T0 + timedelta(seconds=2)),
        note("inbox", "c", due=None, created_at=T0 + timedelta(seconds=1)),
    )

    listed = await db.list_records(Note, RecordQuery(before={"due": T0 + timedelta(minutes=30)}))

    assert listed == [records[0]]
    with pytest.raises(ValueError, match="not looked up"):
        await db.list_records(Note, RecordQuery(before={"body": T0}))
    with pytest.raises(ValueError, match="validation error"):
        await db.list_records(Note, RecordQuery(before={"topic": T0}))


def test_before_refuses_an_indexed_field_that_is_not_a_datetime() -> None:
    class DayNote(Record):
        day: date

        @classmethod
        def example(cls) -> DayNote:
            return cls(day=date(2026, 1, 2))

    DayNote.kind = "test_day_note"
    DayNote.indexed = ("day",)

    with pytest.raises(ValueError, match="is not a time"):
        DayNote.before({"day": datetime(2026, 1, 2, tzinfo=UTC)})


async def test_records_are_listed_newest_by_an_indexed_field(db: DatabasePlugin) -> None:
    records = await stored(
        db,
        note("inbox", "a", count=1),
        note("inbox", "b", count=3),
        note("inbox", "c", count=2),
    )

    listed = await db.list_records(Note, RecordQuery(order_by="count"))
    latest = await db.list_records(Note, RecordQuery(order_by="count", limit=1))

    assert [record.count for record in listed] == [3, 2, 1]
    assert latest == [records[1]]
    with pytest.raises(ValueError, match="not looked up"):
        await db.list_records(Note, RecordQuery(order_by="body"))


async def test_records_are_listed_a_page_at_a_time(db: DatabasePlugin) -> None:
    records = await stored(db, *(note(created_at=T0 - timedelta(seconds=n)) for n in range(5)))

    page = await db.list_records(Note, RecordQuery(limit=2, offset=1))
    rest = await db.list_records(Note, RecordQuery(offset=3))

    assert page == records[1:3]
    assert rest == records[3:]


async def test_pruning_deletes_the_records_made_before_a_time(db: DatabasePlugin) -> None:
    records = await stored(db, *(note(created_at=T0 + timedelta(days=n)) for n in range(4)))
    tally = await db.upsert_record(Tally(name="t", created_at=T0))

    pruned = await db.prune_records(Note, T0 + timedelta(days=2))

    assert pruned == 2
    assert await db.list_records(Note, RecordQuery()) == records[:1:-1]
    assert await db.list_records(Tally, RecordQuery()) == [tally]
    assert await db.prune_records(Note, T0) == 0


# ---------------------------------------------------------------------------------------------
# Leases
# ---------------------------------------------------------------------------------------------


async def test_a_free_lease_is_claimed(db: DatabasePlugin) -> None:
    lease = await db.claim_lease("automations", "udl-1", LONG, now=T0)

    assert lease is not None
    assert (lease.name, lease.holder, lease.expires_at) == ("automations", "udl-1", T0 + LONG)


async def test_a_held_lease_is_not_claimed_by_another(
    db: DatabasePlugin, other: DatabasePlugin
) -> None:
    await db.claim_lease("automations", "udl-1", LONG, now=T0)

    assert await other.claim_lease("automations", "udl-2", LONG, now=T0 + MINUTE) is None
    assert await db.claim_lease("other work", "udl-2", LONG, now=T0) is not None


async def test_a_lease_is_renewed_by_its_holder(db: DatabasePlugin, other: DatabasePlugin) -> None:
    await db.claim_lease("automations", "udl-1", LONG, now=T0)

    renewed = await other.claim_lease("automations", "udl-1", LONG, now=T0 + MINUTE)

    assert renewed is not None
    assert (renewed.holder, renewed.expires_at) == ("udl-1", T0 + MINUTE + LONG)


async def test_a_lease_that_expired_is_taken_over(
    db: DatabasePlugin, other: DatabasePlugin
) -> None:
    await db.claim_lease("automations", "udl-1", LONG, now=T0)

    taken = await other.claim_lease("automations", "udl-2", LONG, now=T0 + LONG)

    assert taken is not None
    assert taken.holder == "udl-2"
    assert await db.claim_lease("automations", "udl-1", LONG, now=T0 + LONG) is None


async def test_a_released_lease_is_free_at_once(db: DatabasePlugin, other: DatabasePlugin) -> None:
    await db.claim_lease("automations", "udl-1", LONG, now=T0)

    assert await other.release_lease("automations", "udl-2") is False  # (not theirs)
    assert await db.release_lease("automations", "udl-1") is True
    taken = await other.claim_lease("automations", "udl-2", LONG, now=T0 + MINUTE)

    assert taken is not None
    assert taken.holder == "udl-2"
    assert await db.release_lease("automations", "udl-1") is False


async def test_a_lease_is_claimed_by_one_of_many_at_once(
    db: DatabasePlugin, other: DatabasePlugin
) -> None:
    claims = await asyncio.gather(
        *(
            (db if n % 2 else other).claim_lease("automations", f"udl-{n}", LONG, now=T0)
            for n in range(10)
        )
    )

    holders = {claim.holder for claim in claims if claim is not None}
    assert len(holders) == 1


async def test_leases_are_records_of_their_own_kind(db: DatabasePlugin) -> None:
    lease = await db.claim_lease("automations", "udl-1", LONG, now=T0)

    assert await db.list_records(Lease, RecordQuery()) == [lease]
    assert await db.list_records(Note, RecordQuery()) == []


# ---------------------------------------------------------------------------------------------
# Every kind
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", record_kinds(), ids=lambda kind: kind.kind)
async def test_every_kind_round_trips_its_example(db: DatabasePlugin, kind: type[Record]) -> None:
    example = kind.example()

    assert await db.upsert_record(example) == example
    assert await db.get_record(kind, example.id) == example
    assert await db.list_records(kind, RecordQuery()) == [example]


# ---------------------------------------------------------------------------------------------
# The database itself
# ---------------------------------------------------------------------------------------------


async def test_a_kind_defined_after_connecting_is_stored_too(db: DatabasePlugin) -> None:
    fresh = f"test_later_{uuid4().hex}"  # (one no database has seen)

    class Later(Record):  # (e.g. a plugin's, loaded after udl connected)
        kind = fresh
        indexed = ("name",)
        unique = (("name",),)

        name: str

        @classmethod
        def example(cls) -> Later:
            return cls(name="example")

    try:
        record = await db.upsert_record(Later(name="late"))

        assert await db.list_records(Later, RecordQuery(where={"name": "late"})) == [record]
        with pytest.raises(DuplicateKey):
            await db.upsert_record(Later(name="late"))
    finally:
        # (The class registered itself globally; leave the registry as the test found it.)
        RECORD_KINDS.pop(fresh, None)


async def test_migrate_keeps_records(db: DatabasePlugin) -> None:
    records = await stored(db, note(created_at=T0), note(created_at=T0 + timedelta(seconds=1)))

    await db.migrate()
    await db.migrate()

    assert await db.list_records(Note, RecordQuery()) == records[::-1]


# ---------------------------------------------------------------------------------------------
# Hub-level records (RecordScope.HUB)
# ---------------------------------------------------------------------------------------------


async def test_hub_records_are_stored_looked_up_updated_and_deleted(db: DatabasePlugin) -> None:
    original = HubNote(name="acme", note="old", created_at=T0, updated_at=T0)
    stored_record = await db.upsert_record(original)

    assert stored_record == original
    assert await db.get_record(HubNote, original.id) == original
    assert await db.list_records(HubNote, RecordQuery(where={"name": "acme"})) == [original]
    assert await db.list_records(Note, RecordQuery()) == []

    updated = await db.upsert_record(
        original.model_copy(update={"note": "new", "updated_at": T0 + MINUTE})
    )
    assert (updated.created_at, updated.note) == (T0, "new")
    assert await db.list_records(HubNote, RecordQuery()) == [updated]

    with pytest.raises(DuplicateKey):
        await db.upsert_record(HubNote(name="acme"))

    assert await db.delete_record(HubNote, original.id) is True
    assert await db.delete_record(HubNote, original.id) is False
    assert await db.get_record(HubNote, original.id) is None


async def test_hub_records_are_stored_in_batches_and_pruned(db: DatabasePlugin) -> None:
    old = HubNote(name="old", created_at=T0, updated_at=T0)
    new = HubNote(name="new", created_at=T0 + MINUTE, updated_at=T0 + MINUTE)

    stored_batch = await db.upsert_records([old, new])

    assert stored_batch == [old, new]
    assert await db.prune_records(HubNote, T0 + MINUTE) == 1
    assert await db.list_records(HubNote, RecordQuery()) == [new]


async def test_people_records_round_trip_their_examples(db: DatabasePlugin) -> None:
    for kind in (
        User,
        Membership,
        Invite,
        AccessToken,
        PasswordCredential,
        TotpCredential,
        PasskeyCredential,
    ):
        example = kind.example()
        assert await db.upsert_record(example) == example
        assert await db.get_record(kind, example.id) == example


async def test_a_user_handle_and_email_are_unique_when_set(db: DatabasePlugin) -> None:
    await db.upsert_record(User(handle="alice", email="alice@example.com"))

    with pytest.raises(DuplicateKey):
        await db.upsert_record(User(handle="alice", email="other@example.com"))
    with pytest.raises(DuplicateKey):
        await db.upsert_record(User(handle="bob", email="ALICE@EXAMPLE.COM"))
    await db.upsert_record(User(handle="carol"))
    await db.upsert_record(User(handle="dave"))


async def test_a_membership_is_unique_on_user_and_workspace(db: DatabasePlugin) -> None:
    await db.upsert_record(Membership(user="alice", workspace="acme", role=Role.OWNER))

    with pytest.raises(DuplicateKey):
        await db.upsert_record(Membership(user="alice", workspace="acme", role=Role.MEMBER))
    await db.upsert_record(Membership(user="alice", workspace="other", role=Role.MEMBER))


async def test_a_project_member_is_unique_on_project_and_user(db: DatabasePlugin) -> None:
    await db.upsert_record(ProjectMember(project="udl", user="alice", role=ProjectRole.VIEWER))

    with pytest.raises(DuplicateKey):
        await db.upsert_record(
            ProjectMember(project="udl", user="alice", role=ProjectRole.MAINTAINER)
        )
    await db.upsert_record(ProjectMember(project="other", user="alice", role=ProjectRole.VIEWER))


async def test_an_invite_s_token_hash_is_unique(db: DatabasePlugin) -> None:
    await db.upsert_record(Invite.example())

    with pytest.raises(DuplicateKey):
        await db.upsert_record(Invite.example())


async def test_an_access_token_s_hash_is_unique(db: DatabasePlugin) -> None:
    await db.upsert_record(AccessToken.example())

    with pytest.raises(DuplicateKey):
        await db.upsert_record(AccessToken.example())
