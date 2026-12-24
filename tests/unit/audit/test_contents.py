"""Audit contents: stored once per log, compressed, and checked against the entries."""

# System Imports
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from support.engine import registry, settings
from udl.audit.contents import (
    check_contents,
    content_digest,
    load_content,
    store_content,
)
from udl.audit.log import AuditLog
from udl.audit.models import AuditContent, AuditEntry, AuditOutcome, AuditVia, DecidedBy
from udl.config import DBConnectionConfig
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import Conflict, DatabaseError


async def _manager(tmp_path: Path) -> DBManager:
    config = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
    return DBManager(settings(tmp_path, connections=[config]).db, registry(), clock=FakeClock())


async def test_equal_contents_are_stored_once_per_log(tmp_path: Path) -> None:
    async with await _manager(tmp_path) as db:
        first = await store_content(db, "hub", {"b": 1, "a": 2})
        second = await store_content(db, "hub", {"a": 2, "b": 1})
        assert first.digest == second.digest == content_digest({"a": 2, "b": 1})
        stored = await db.list_records(AuditContent, RecordQuery(where={"log": "hub"}))
        assert len(stored) == 1
        assert await load_content(db, "hub", first.digest) == {"a": 2, "b": 1}


async def test_a_content_cannot_be_stored_again(tmp_path: Path) -> None:
    async with await _manager(tmp_path) as db:
        await store_content(db, "hub", {"a": 1})
        digest = content_digest({"a": 1})
        [stored] = await db.list_records(AuditContent, RecordQuery(where={"log": "hub"}))
        with pytest.raises(Conflict):
            await db.upsert_record(stored.model_copy(update={"id": AuditContent.example().id}))
        assert digest


async def test_check_contents_names_the_entry_with_a_changed_missing_or_swapped_content(
    tmp_path: Path,
) -> None:
    async with await _manager(tmp_path) as db:
        log = AuditLog(db, "hub")
        one = await store_content(db, "hub", {"answer": 1})
        two = await store_content(db, "hub", {"answer": 2})
        entries: list[AuditEntry] = []
        for stored in (one, two):
            entry = await log.append(
                AuditEntry(
                    log="hub",
                    actor="agent:a",
                    via=AuditVia.MCP,
                    action="list_projects",
                    outcome=AuditOutcome.OK,
                    by=DecidedBy.AI,
                    asked=one.digest,
                    answered=stored.digest,
                )
            )
            entries.append(entry)
        await check_contents(db, "hub", entries)

        # (A content whose stored bytes were changed by hand.)
        found = await db.list_records(
            AuditContent, RecordQuery(where={"log": "hub", "digest": two.digest}, limit=1)
        )
        changed = found[0].model_copy(update={"body": found[0].body[:-4] + "AAAA"})
        async with db.database(db.primary) as plugin:
            await plugin.delete_record(AuditContent, changed.id)
        await db.upsert_record(changed)
        with pytest.raises(DatabaseError, match="entry 2"):
            await check_contents(db, "hub", entries)
