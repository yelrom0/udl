"""Audit log: records, append-only rules and the hash chain."""

# System Imports
import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Package Imports
import anyio
import pytest

# Local Imports
from support.clock import FakeClock
from support.engine import connection, registry, settings
from udl.audit.chain import verify_entries
from udl.audit.log import AuditLog, entry_hash, move_log
from udl.audit.models import AuditEntry, AuditOutcome, AuditVia, DecidedBy
from udl.config import DBConnectionConfig
from udl.db.manager import DBManager
from udl.db.records import Record, RecordQuery
from udl.db.sync import sync
from udl.errors import Conflict, DatabaseError, DuplicateKey, NotAllowed
from udl.plugins.databases.memory import MemoryDatabase
from udl.plugins.databases.sqlite import SQLitePlugin

T0 = datetime(2026, 1, 2, tzinfo=UTC)


def an_entry(**fields: object) -> AuditEntry:
    values: dict[str, object] = {
        "log": "hub",
        "at": T0,
        "actor": "user:alice",
        "via": AuditVia.WEB,
        "action": "orch_set_task",
        "outcome": AuditOutcome.OK,
        "by": DecidedBy.HUMAN,
    }
    values.update(fields)
    return AuditEntry.model_validate(values)


@pytest.fixture(params=("memory", "sqlite"))
def plugin(request: pytest.FixtureRequest) -> str:
    return request.param


async def a_manager(plugin: str, tmp_path: Path) -> DBManager:
    if plugin == "memory":
        connection = DBConnectionConfig(
            name="local", plugin="memory", url="memory://", primary=True
        )
        plugins = registry()
    else:
        url = f"sqlite:///{tmp_path}/audit.db"
        connection = DBConnectionConfig(name="local", plugin="sqlite", url=url, primary=True)
        plugins = registry(databases=(SQLitePlugin,))
    return DBManager(settings(tmp_path, connections=[connection]).db, plugins, clock=FakeClock(T0))


async def test_append_numbers_entries_and_chains_them(plugin: str, tmp_path: Path) -> None:
    async with await a_manager(plugin, tmp_path) as db:
        log = AuditLog(db, "hub")
        first = await log.append(an_entry())
        second = await log.append(an_entry(action="orch_get_task"))

        genesis = await log.genesis()
        assert (first.log, first.seq, first.prev_hash) == ("hub", 1, genesis.digest())
        assert (first.asked, first.answered) == ("", "")
        assert first.hash == entry_hash(first)
        assert (second.log, second.seq, second.prev_hash) == ("hub", 2, first.hash)
        assert second.hash == entry_hash(second)
        assert [one.id for one in await log.entries()] == [first.id, second.id]


async def test_verify_entries_names_the_first_bad_entry(plugin: str, tmp_path: Path) -> None:
    async with await a_manager(plugin, tmp_path) as db:
        log = AuditLog(db, "hub")
        first = await log.append(an_entry())
        second = await log.append(an_entry(action="orch_get_task"))
        stored = await log.entries()
        verify_entries(stored, "hub", (await log.genesis()).digest())
        assert first.hash == stored[0].hash
        assert second.prev_hash == first.hash

        broken = [stored[0], stored[1].model_copy(update={"action": "changed"})]
        with pytest.raises(DatabaseError, match="entry 2"):
            verify_entries(broken, "hub", (await log.genesis()).digest())


def test_the_hash_covers_asked_and_answered() -> None:
    base = an_entry()
    asked = base.model_copy(update={"asked": "a" * 64})
    answered = base.model_copy(update={"answered": "b" * 64})
    changed = base.model_copy(update={"changed": ["udl:task:udl/1"]})
    left_out = base.model_copy(update={"left_out": ["request.password"]})
    correlation = base.model_copy(update={"correlation": "event-1"})
    assert entry_hash(base) != entry_hash(asked)
    assert entry_hash(base) != entry_hash(answered)
    assert entry_hash(asked) != entry_hash(answered)
    assert entry_hash(base) != entry_hash(changed)
    assert entry_hash(base) != entry_hash(left_out)
    assert entry_hash(base) != entry_hash(correlation)


async def test_concurrent_appends_do_not_fork_the_chain(plugin: str, tmp_path: Path) -> None:
    async with await a_manager(plugin, tmp_path) as db:
        log = AuditLog(db, "hub")
        stored = await asyncio.gather(*(log.append(an_entry(action=f"act-{n}")) for n in range(8)))

        by_seq = sorted(stored, key=lambda entry: entry.seq)
        assert [entry.seq for entry in by_seq] == list(range(1, 9))
        assert [entry.prev_hash for entry in by_seq[1:]] == [entry.hash for entry in by_seq[:-1]]


async def test_an_append_never_overwrites_or_deletes_an_entry(plugin: str, tmp_path: Path) -> None:
    async with await a_manager(plugin, tmp_path) as db:
        log = AuditLog(db, "hub")
        first = await log.append(an_entry())

        with pytest.raises(Conflict):
            await db.upsert_record(first.model_copy(update={"action": "changed"}))
        with pytest.raises(Conflict):
            await db.upsert_record(an_entry(seq=1))
        with pytest.raises(Conflict):
            await db.update_record(first.model_copy(update={"action": "changed"}))
        with pytest.raises(Conflict):
            await db.swap_record(first, first.model_copy(update={"action": "changed"}))
        with pytest.raises(NotAllowed):
            await db.delete_record(AuditEntry, first.id)
        with pytest.raises(NotAllowed):
            await db.prune_records(AuditEntry, T0 + timedelta(days=1))

        assert await db.get_record(AuditEntry, first.id) == first
        assert await log.entries() == [first]


async def test_a_table_without_keep_until_refuses_every_delete_and_a_migration_still_runs(
    tmp_path: Path,
) -> None:
    """Contents and checkpoints have no keep_until: their trigger never names a column they
    lack (SQLite would fail the next migration with "error in trigger"), and a delete is
    always refused."""
    import sqlalchemy as sa

    from udl.audit.chain import AuditCheckpoint
    from udl.audit.models import AuditContent
    from udl.plugins.databases.sqlalchemy import SQLAlchemyDatabase, record_table

    async with await a_manager("sqlite", tmp_path) as db:
        plugin = db.database(db.primary)
        assert isinstance(plugin, SQLAlchemyDatabase)
        await db.upsert_record(AuditContent(log="hub", digest="a" * 64, size=2, body=""))
        await db.upsert_record(
            AuditCheckpoint(log="hub", seq=1, hash="b" * 64, at=T0, signature="sig")
        )
        for statement in (
            sa.text("DELETE FROM record_audit_content"),
            sa.text("DELETE FROM record_audit_checkpoint"),
        ):
            with pytest.raises(Exception, match="audit record is kept"):
                async with plugin.engine.begin() as conn:
                    await conn.execute(statement)
        # (A migration after the trigger: the same trigger is made again without an error.)
        async with plugin.engine.begin() as conn:
            await conn.run_sync(
                plugin._ensure_append_only_triggers,  # pyright: ignore[reportPrivateUsage]
                record_table(AuditContent),
            )


async def test_a_duplicate_key_from_the_plugin_is_a_conflict(plugin: str, tmp_path: Path) -> None:
    async with await a_manager(plugin, tmp_path) as db:
        log = AuditLog(db, "hub")
        first = await log.append(an_entry())
        # A plugin may report the unique key rather than let the manager see it first.
        with pytest.raises((Conflict, DuplicateKey)):
            await db.upsert_record(first.model_copy(update={"id": AuditEntry.example().id}))


async def test_an_entry_stored_before_the_connection_broke_is_answered_as_written(
    plugin: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with await a_manager(plugin, tmp_path) as db:
        log = AuditLog(db, "hub")
        original = db.upsert_record
        raised = False

        async def store_then_raise(record: AuditEntry) -> AuditEntry:
            nonlocal raised
            stored = await original(record)
            if not raised:
                raised = True
                raise DatabaseError("the connection broke after the commit")
            return stored

        monkeypatch.setattr(db, "upsert_record", store_then_raise)
        entry = an_entry()
        with pytest.raises(DatabaseError, match="connection broke"):
            await log.append(entry)

        monkeypatch.setattr(db, "upsert_record", original)
        written = await log.append(entry)
        entries = await log.entries()
        assert len(entries) == 1
        assert written == entries[0]
        assert written.id == entry.id
        assert written.action == entry.action

        with pytest.raises(Conflict):
            await log.append(an_entry(id=entry.id, action="changed"))
        assert len(await log.entries()) == 1


async def test_a_record_of_another_log_is_separate(plugin: str, tmp_path: Path) -> None:
    async with await a_manager(plugin, tmp_path) as db:
        hub = await AuditLog(db, "hub").append(an_entry())
        workspace = await AuditLog(db, "acme").append(an_entry(log="acme"))

        assert (hub.log, hub.seq) == ("hub", 1)
        assert (workspace.log, workspace.seq) == ("acme", 1)
        assert await db.list_records(AuditEntry, RecordQuery(where={"log": "hub"})) == [hub]


def test_audit_entry_is_runtime_never_synced_and_append_only() -> None:
    from udl.db.records import RecordScope, SyncRule

    assert AuditEntry.scope is RecordScope.RUNTIME
    assert AuditEntry.sync is SyncRule.NEVER
    assert AuditEntry.append_only is True
    assert AuditEntry.example().model_dump(mode="json")["by"] == "human"


async def test_sync_leaves_audit_entries_where_they_are() -> None:
    async with (
        MemoryDatabase(connection("source")) as source,
        MemoryDatabase(connection("target")) as target,
    ):
        stored = await source.upsert_record(an_entry(seq=1))
        result = await sync(source, target)
        assert "audit_entry" not in result.records
        assert await target.list_records(AuditEntry, RecordQuery()) == []
        assert await source.list_records(AuditEntry, RecordQuery()) == [stored]


async def test_an_append_loads_only_the_head(
    plugin: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with await a_manager(plugin, tmp_path) as db:
        log = AuditLog(db, "hub")
        await db.upsert_records([an_entry(seq=number) for number in range(1, 1001)])
        calls: list[int] = []
        original = db.list_records

        async def counting[R: Record](kind: type[R], query: RecordQuery) -> list[R]:
            found = await original(kind, query)
            calls.append(len(found))
            return found

        monkeypatch.setattr(db, "list_records", counting)
        await log.append(an_entry(action="next"))

        assert calls
        assert max(calls) == 1


async def test_move_log_adds_the_rest_when_the_target_has_its_beginning(
    plugin: str, tmp_path: Path
) -> None:
    source = await a_manager(plugin, tmp_path / "source")
    target = await a_manager(plugin, tmp_path / "target")
    async with source, target:
        log = AuditLog(source, "hub")
        entries = [await log.append(an_entry(action=f"change-{number}")) for number in range(1, 4)]
        await target.upsert_records(entries[:2])

        assert await move_log(source, target, "hub") == 3
        assert await AuditLog(target, "hub").entries() == entries


async def test_move_log_keeps_its_start_across_clocks_and_can_be_taken_up_again(
    plugin: str, tmp_path: Path
) -> None:
    from udl.audit.chain import AuditGenesis, verify_database

    def make(root: Path, clock: datetime) -> DBManager:
        if plugin == "memory":
            conn = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
            return DBManager(
                settings(root, connections=[conn]).db, registry(), clock=FakeClock(clock)
            )
        conn = DBConnectionConfig(
            name="local", plugin="sqlite", url=f"sqlite:///{root}/audit.db", primary=True
        )
        return DBManager(
            settings(root, connections=[conn]).db,
            registry(databases=(SQLitePlugin,)),
            clock=FakeClock(clock),
        )

    source = make(tmp_path / "source", T0)
    target = make(tmp_path / "target", T0 + timedelta(days=30))
    async with source, target:
        log = AuditLog(source, "hub")
        entries = [await log.append(an_entry(action=f"change-{number}")) for number in range(1, 4)]
        genesis = await log.genesis()
        started = genesis.started_at
        changed = genesis.model_copy(update={"created_at": T0 + timedelta(days=9)})
        assert changed.digest() == genesis.digest()

        # (The move stopped halfway: the target has the first two entries and no start yet.)
        await target.upsert_records(entries[:2])
        assert await move_log(source, target, "hub") == 3

        report = await verify_database(target, "hub")
        assert report.ok
        assert report.entries == 3
        moved = await target.list_records(AuditGenesis, RecordQuery(where={"log": "hub"}))
        assert moved[0].digest() == genesis.digest()
        assert moved[0].started_at == started
        moved_entries = await AuditLog(target, "hub").entries()
        assert [entry.hash for entry in moved_entries] == [entry.hash for entry in entries]


async def test_move_log_refuses_a_target_with_other_entries(plugin: str, tmp_path: Path) -> None:
    source = await a_manager(plugin, tmp_path / "source")
    target = await a_manager(plugin, tmp_path / "target")
    async with source, target:
        log = AuditLog(source, "hub")
        entries = [await log.append(an_entry(action=f"change-{number}")) for number in range(1, 4)]
        await target.upsert_records([entries[0], entries[2]])

        with pytest.raises(Conflict):
            await move_log(source, target, "hub")


async def test_move_log_moves_contents_and_checkpoints_too(plugin: str, tmp_path: Path) -> None:
    from udl.audit.chain import AuditCheckpoint
    from udl.audit.contents import load_content, store_content
    from udl.audit.models import AuditContent

    source = await a_manager(plugin, tmp_path / "source")
    target = await a_manager(plugin, tmp_path / "target")
    async with source, target:
        log = AuditLog(source, "hub")
        entry = await log.append(an_entry(action="connect_account"))
        stored = await store_content(source, "hub", {"note": "asked"})
        checkpoint = await source.upsert_record(
            AuditCheckpoint(log="hub", seq=entry.seq, hash=entry.hash, at=T0, signature="sig")
        )
        assert await move_log(source, target, "hub") == 1
        assert await load_content(target, "hub", stored.digest) == {"note": "asked"}
        assert [
            one.id
            for one in await target.list_records(AuditCheckpoint, RecordQuery(where={"log": "hub"}))
        ] == [checkpoint.id]
        assert len(await target.list_records(AuditContent, RecordQuery(where={"log": "hub"}))) == 1


async def test_canonical_orders_keys_as_rfc_8785_jcs() -> None:
    from udl.audit.jcs import jcs
    from udl.audit.log import canonical

    entry = an_entry(request={"\uffff": 1, "\U00010000": 2})
    fields = set(AuditEntry.own_fields()) - {"hash"}
    assert canonical(entry) == jcs(entry.model_dump(mode="json", include=fields))
    assert canonical(entry).index(b'"\xf0\x90\x80\x80"') < canonical(entry).index(b'"\xef\xbf\xbf"')


async def test_checkpoint_due_counts_a_thousand_entries_since_the_last(
    plugin: str, tmp_path: Path
) -> None:
    from udl.audit.chain import AuditCheckpoint, checkpoint_due

    async with await a_manager(plugin, tmp_path) as db:
        log = AuditLog(db, "hub")
        entry = await log.append(an_entry(action="one"))
        clock = FakeClock()
        assert await checkpoint_due(db, "hub", clock) is True
        await db.upsert_record(
            AuditCheckpoint(
                log="hub", seq=entry.seq, hash=entry.hash, at=clock.now(), signature="s"
            )
        )
        await db.upsert_records(
            [an_entry(seq=number, action=f"change-{number}") for number in range(2, 1001)]
        )
        assert await checkpoint_due(db, "hub", clock) is False
        await db.upsert_records(
            [an_entry(seq=number, action=f"change-{number}") for number in range(1001, 1501)]
        )
        assert await checkpoint_due(db, "hub", clock) is True


async def test_the_checkpoint_job_writes_one_when_an_hour_passed_and_nothing_was_written(
    plugin: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import contextlib

    from udl.audit import writer
    from udl.audit.chain import AuditCheckpoint
    from udl.audit.keys import load_signing_key
    from udl.config import SecretsSettings
    from udl.plugins.secrets.memory import MemorySecretStore

    async with await a_manager(plugin, tmp_path) as db:
        log = AuditLog(db, "hub")
        first = await log.append(an_entry(action="one"))
        clock = FakeClock()
        store = MemorySecretStore(SecretsSettings())
        await load_signing_key(store)
        monkeypatch.setattr(writer, "CHECKPOINT_CHECK_SECONDS", 0.01)
        stop = asyncio.Event()
        task = asyncio.create_task(writer.checkpoint_loop(db, "hub", store, clock, stop))
        checkpoints: list[AuditCheckpoint] = []
        try:
            for _ in range(100):
                checkpoints = await db.list_records(AuditCheckpoint, RecordQuery())
                if checkpoints:
                    break
                await asyncio.sleep(0.01)
            assert [one.seq for one in checkpoints] == [first.seq]
            second = await log.append(an_entry(action="two"))
            await clock.jump(timedelta(hours=2))
            for _ in range(100):
                checkpoints = await db.list_records(AuditCheckpoint, RecordQuery())
                if any(one.seq == second.seq for one in checkpoints):
                    break
                await asyncio.sleep(0.01)
            assert sorted(one.seq for one in checkpoints) == [first.seq, second.seq]
        finally:
            stop.set()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def test_checkpoint_due_is_false_when_nothing_was_written_since_the_last(
    plugin: str, tmp_path: Path
) -> None:
    from udl.audit.chain import AuditCheckpoint, checkpoint_due

    async with await a_manager(plugin, tmp_path) as db:
        log = AuditLog(db, "hub")
        clock = FakeClock()
        entry = await log.append(an_entry(action="one"))
        await db.upsert_record(
            AuditCheckpoint(
                log="hub", seq=entry.seq, hash=entry.hash, at=clock.now(), signature="s"
            )
        )
        await clock.jump(timedelta(hours=2))
        assert await checkpoint_due(db, "hub", clock) is False


async def test_a_checkpoint_that_cannot_be_signed_warns_once_not_every_check(
    plugin: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import contextlib
    import logging

    from udl.audit import writer
    from udl.audit.chain import AuditCheckpoint
    from udl.config import SecretsSettings
    from udl.plugins.secrets.memory import MemorySecretStore

    class Unusable(MemorySecretStore):
        def unavailable(self) -> str | None:
            return "no keyring here"

    async with await a_manager(plugin, tmp_path) as db:
        log = AuditLog(db, "hub")
        await log.append(an_entry(action="one"))
        clock = FakeClock()
        store = Unusable(SecretsSettings())
        monkeypatch.setattr(writer, "CHECKPOINT_CHECK_SECONDS", 0.01)
        stop = asyncio.Event()
        task = asyncio.create_task(writer.checkpoint_loop(db, "hub", store, clock, stop))
        try:
            with caplog.at_level(logging.WARNING):
                await asyncio.sleep(0.15)
            assert await db.list_records(AuditCheckpoint, RecordQuery()) == []
        finally:
            stop.set()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    said = [one for one in caplog.records if "Could not write an audit checkpoint" in one.message]
    assert len(said) == 1, [one.message for one in said]


async def test_the_checkpoint_job_does_nothing_while_the_log_is_off(
    plugin: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import contextlib

    from udl.audit import writer
    from udl.audit.chain import AuditCheckpoint
    from udl.config import AuditSettings, SecretsSettings
    from udl.plugins.secrets.memory import MemorySecretStore

    async with await a_manager(plugin, tmp_path) as db:
        log = AuditLog(db, "hub")
        await log.append(an_entry(action="one"))
        clock = FakeClock()
        store = MemorySecretStore(SecretsSettings())
        state = writer.AuditState()
        state.switch_db = db
        monkeypatch.setattr(writer, "CHECKPOINT_CHECK_SECONDS", 0.01)
        stop = asyncio.Event()
        task = asyncio.create_task(
            writer.checkpoint_loop(
                db, "hub", store, clock, stop, state=state, audit=AuditSettings()
            )
        )
        try:
            await asyncio.sleep(0.05)
            assert await db.list_records(AuditCheckpoint, RecordQuery()) == []
        finally:
            stop.set()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def test_finished_inside_a_cancelled_scope_ends_and_is_cancelled_a_few_times() -> None:
    from udl.audit.writer import finished

    started = anyio.Event()
    release = anyio.Event()
    ended = False

    async def work() -> str:
        nonlocal ended
        started.set()
        await release.wait()
        ended = True
        return "done"

    async def canceller(scope: anyio.CancelScope) -> None:
        await started.wait()
        scope.cancel()
        with anyio.CancelScope(shield=True):
            await anyio.sleep(0.02)
        release.set()

    current = asyncio.current_task()
    assert current is not None
    result: str | None = None
    cancels = 0
    with anyio.CancelScope() as scope:
        async with anyio.create_task_group() as tg:
            tg.start_soon(canceller, scope)
            with contextlib.suppress(asyncio.CancelledError):
                result = await finished(work())
            cancels = current.cancelling()
    assert ended
    assert result == "done"
    assert cancels <= 10
