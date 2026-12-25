"""Audit entries through every database plugin: the chain, the append-only rules and triggers."""

# System Imports
import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

# Package Imports
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError

# Local Imports
from support.clock import FakeClock
from udl.audit.log import AuditLog, entry_hash
from udl.audit.models import AuditEntry, AuditOutcome, AuditVia, DecidedBy
from udl.config import DBConnectionConfig, DBSettings
from udl.db.manager import DBManager
from udl.db.sync import sync
from udl.errors import Conflict, NotAllowed
from udl.plugins.databases.base import DatabasePlugin
from udl.plugins.databases.sqlalchemy import SQLAlchemyDatabase
from udl.plugins.registry import PluginRegistry

T0 = datetime(2026, 1, 2, tzinfo=UTC)


def an_entry(**fields: object) -> AuditEntry:
    values: dict[str, object] = {
        "log": "hub",
        "at": T0,
        "actor": "user:alice",
        "via": AuditVia.API,
        "action": "orch_set_task",
        "outcome": AuditOutcome.OK,
        "by": DecidedBy.HUMAN,
    }
    values.update(fields)
    return AuditEntry.model_validate(values)


@pytest.fixture
async def manager(connection: DBConnectionConfig) -> AsyncIterator[DBManager]:
    settings = DBSettings(connections=[connection])
    async with DBManager(settings, PluginRegistry.discover(), clock=FakeClock(T0)) as db:
        yield db


async def test_entries_chain_and_survive_every_plugin(manager: DBManager) -> None:
    log = AuditLog(manager, "hub")
    first = await log.append(an_entry())
    second = await log.append(an_entry(action="orch_get_task"))
    stored = await log.entries()

    assert [entry.seq for entry in stored] == [1, 2]
    assert [entry.id for entry in stored] == [first.id, second.id]
    assert stored[1].prev_hash == stored[0].hash
    assert stored[0].hash == entry_hash(stored[0])
    assert stored[1].hash == entry_hash(stored[1])


async def test_concurrent_appends_share_one_chain_in_every_plugin(manager: DBManager) -> None:
    log = AuditLog(manager, "hub")
    stored = await asyncio.gather(*(log.append(an_entry(action=f"act-{n}")) for n in range(5)))

    by_seq = sorted(stored, key=lambda entry: entry.seq)
    assert [entry.seq for entry in by_seq] == [1, 2, 3, 4, 5]
    assert [entry.prev_hash for entry in by_seq[1:]] == [entry.hash for entry in by_seq[:-1]]


async def test_a_hundred_entries_at_once_all_arrive_in_every_plugin(manager: DBManager) -> None:
    """(More than `append` has attempts at the next place: none may run out of them.)"""
    await AuditLog(manager, "hub").append(an_entry())
    entries = [an_entry(action=f"act-{n}") for n in range(100)]

    # (A log object for each, as every request has its own.)
    stored = await asyncio.gather(*(AuditLog(manager, "hub").append(one) for one in entries))

    assert {entry.id for entry in stored} == {entry.id for entry in entries}
    chain = await AuditLog(manager, "hub").entries()
    assert [entry.seq for entry in chain] == list(range(1, 102))
    assert [entry.prev_hash for entry in chain[1:]] == [entry.hash for entry in chain[:-1]]


async def test_an_entry_is_never_overwritten_or_deleted_in_every_plugin(
    manager: DBManager,
) -> None:
    first = await AuditLog(manager, "hub").append(an_entry())

    with pytest.raises(Conflict):
        await manager.upsert_record(first.model_copy(update={"action": "changed"}))
    with pytest.raises(Conflict):
        await manager.upsert_record(an_entry(seq=1))
    with pytest.raises(Conflict):
        await manager.update_record(first.model_copy(update={"action": "changed"}))
    with pytest.raises(Conflict):
        await manager.swap_record(first, first.model_copy(update={"action": "changed"}))
    with pytest.raises(NotAllowed):
        await manager.delete_record(AuditEntry, first.id)
    with pytest.raises(NotAllowed):
        await manager.prune_records(AuditEntry, T0 + timedelta(days=1))
    assert await manager.get_record(AuditEntry, first.id) == first


async def test_sync_leaves_audit_entries_where_they_are(
    manager: DBManager, connection: DBConnectionConfig
) -> None:
    await AuditLog(manager, "hub").append(an_entry())
    other_config = connection.model_copy(update={"name": "other"})
    async with DBManager(
        DBSettings(connections=[other_config]), PluginRegistry.discover(), clock=FakeClock(T0)
    ) as target:
        result = await sync(manager.database(manager.primary), target.database(target.primary))

        assert "audit_entry" not in result.records


async def test_the_database_refuses_an_update_and_an_early_delete(db: DatabasePlugin) -> None:
    if not isinstance(db, SQLAlchemyDatabase) or db.connection.plugin not in ("postgres", "sqlite"):
        pytest.skip("the trigger is PostgreSQL's and SQLite's")
    now = datetime.now(UTC)
    early = AuditEntry.model_validate(
        {
            **an_entry(seq=1, keep_until=now + timedelta(days=1)).model_dump(),
            "id": AuditEntry.example().id,
        }
    )
    expired = early.model_copy(
        update={"id": AuditEntry.example().id, "seq": 2, "keep_until": now - timedelta(days=1)}
    )
    await db.upsert_record(early)
    await db.upsert_record(expired)

    with pytest.raises(DBAPIError):
        async with db.engine.begin() as conn:
            await conn.execute(sa.text("UPDATE record_audit_entry SET data = '{}' WHERE seq = 1"))
    with pytest.raises(DBAPIError):
        async with db.engine.begin() as conn:
            await conn.execute(sa.text("DELETE FROM record_audit_entry WHERE seq = 1"))
    async with db.engine.begin() as conn:
        await conn.execute(sa.text("DELETE FROM record_audit_entry WHERE seq = 2"))
    assert await db.get_record(AuditEntry, expired.id) is None
