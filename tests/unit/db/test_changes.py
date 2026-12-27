"""
--------------
- test_changes.py -
--------------

The change feed: coalesced notices, closed listeners and what a written record maps to.
"""

# System Imports
import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from udl.config import DBConnectionConfig, DBSettings, WritePolicy
from udl.db.changes import (
    UNDRAWN,
    ChangeFeed,
    ChangeKind,
    ChangeNotice,
    change_resource,
    drawn_kinds,
)
from udl.db.manager import DBManager
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import Feature, Project, Task
from udl.plugins.databases.memory import MemoryDatabase
from udl.plugins.registry import APPS, DATABASES, PluginRegistry


def make_registry() -> PluginRegistry:
    registry = PluginRegistry()
    registry.register(DATABASES, MemoryDatabase)
    registry.register(APPS, Orch)
    return registry


def make_manager() -> DBManager:
    registry = make_registry()
    settings = DBSettings(
        connections=[DBConnectionConfig(name="memory", plugin="memory", url="memory://")],
        write_policy=WritePolicy.PRIMARY,
    )
    return DBManager(settings, registry, clock=FakeClock(datetime(2026, 1, 2, tzinfo=UTC)))


async def test_the_same_notice_is_coalesced_and_delivered_once() -> None:
    feed = ChangeFeed(coalesce=0.02)
    heard: list[ChangeNotice] = []

    async def listen() -> None:
        async for notice in feed.notices():
            heard.append(notice)

    task = asyncio.create_task(listen())
    await asyncio.sleep(0)
    feed.publish(ChangeNotice(workspace="default", kind="orch_task", resource="feature:P/F"))
    feed.publish(ChangeNotice(workspace="default", kind="orch_task", resource="feature:P/F"))
    await asyncio.sleep(0.06)
    feed.close()
    await asyncio.wait_for(task, 1)

    assert heard == [ChangeNotice(workspace="default", kind="orch_task", resource="feature:P/F")]


async def test_closing_wakes_a_waiting_listener() -> None:
    feed = ChangeFeed()
    done = asyncio.Event()

    async def listen() -> None:
        async for _ in feed.notices():
            pass
        done.set()

    task = asyncio.create_task(listen())
    await asyncio.sleep(0)
    feed.close()
    await asyncio.wait_for(task, 1)

    assert done.is_set()


async def test_every_kind_is_either_drawn_or_undrawn_with_a_reason() -> None:
    known = set(_all_kinds())
    drawn = drawn_kinds(make_registry())

    assert not (set(drawn) & set(UNDRAWN))
    assert known - set(drawn) - set(UNDRAWN) == set()
    assert all(reason.strip() for reason in UNDRAWN.values())


def _all_kinds() -> list[str]:
    from udl.db.records import RECORD_KINDS

    return sorted(name for name, kind in RECORD_KINDS.items() if kind.__module__.startswith("udl."))


async def test_a_saved_record_announces_its_resource_and_no_content() -> None:
    manager = make_manager()
    await manager.connect()
    heard: list[ChangeNotice] = []

    async def listen() -> None:
        async for notice in manager.changes.notices():
            heard.append(notice)

    task = asyncio.create_task(listen())
    await asyncio.sleep(0)
    await manager.upsert_record(Project(name="P", title="Project"))
    await manager.upsert_record(Feature(project="P", key="F", title="Feature"))
    await manager.upsert_record(Task(project="P", feature="F", key="T", title="Task"))
    await asyncio.sleep(0.25)
    manager.changes.close()
    await asyncio.wait_for(task, 1)
    await manager.close()

    assert [(n.kind, n.resource) for n in heard] == [
        ("orch_project", "project:P"),
        ("orch_feature", "feature:P/F"),
        ("orch_task", "feature:P/F"),
    ]
    assert all("Project" not in n.model_dump_json() for n in heard)


async def test_a_deleted_record_announces_its_resource() -> None:
    manager = make_manager()
    await manager.connect()
    heard: list[ChangeNotice] = []

    async def listen() -> None:
        async for notice in manager.changes.notices():
            heard.append(notice)

    task = asyncio.create_task(listen())
    await asyncio.sleep(0)
    task_record = await manager.upsert_record(Task(project="P", feature="F", key="T", title="Task"))
    await asyncio.sleep(0.25)
    await manager.delete_record(type(task_record), task_record.id)
    await asyncio.sleep(0.25)
    manager.changes.close()
    await asyncio.wait_for(task, 1)
    await manager.close()

    assert [(n.kind, n.resource) for n in heard] == [
        ("orch_task", "feature:P/F"),
        ("orch_task", "feature:P/F"),
    ]


async def test_an_undrawn_record_announces_nothing() -> None:
    manager = make_manager()
    await manager.connect()
    heard: list[ChangeNotice] = []

    async def listen() -> None:
        async for notice in manager.changes.notices():
            heard.append(notice)

    task = asyncio.create_task(listen())
    await asyncio.sleep(0)
    from udl.plugins.apps.orch.records import Counter

    await manager.upsert_record(Counter(project="P", prefix="c"))
    await asyncio.sleep(0.25)
    manager.changes.close()
    await asyncio.wait_for(task, 1)
    await manager.close()

    assert heard == []


async def test_change_resource_for_a_task_is_its_feature() -> None:
    manager = make_manager()
    await manager.connect()
    record = Task(project="P", feature="F", key="T", title="Task")
    assert await change_resource(manager, record) == "feature:P/F"
    await manager.close()


@pytest.mark.parametrize("kind", sorted(drawn_kinds(make_registry())))
def test_every_drawn_kind_has_a_resource_mapper(kind: str) -> None:
    assert drawn_kinds(make_registry())[kind].resource is not None


async def test_a_hundred_writes_in_one_burst_send_one_notice() -> None:
    manager = make_manager()
    await manager.connect()
    heard: list[ChangeNotice] = []

    async def listen() -> None:
        async for notice in manager.changes.notices():
            heard.append(notice)

    task = asyncio.create_task(listen())
    await asyncio.sleep(0)
    for index in range(100):
        await manager.upsert_record(Task(project="P", feature="F", key=f"T{index}", title="Task"))
    await asyncio.sleep(0.3)
    manager.changes.close()
    await asyncio.wait_for(task, 1)
    await manager.close()

    assert len(heard) == 1
    assert heard[0] == ChangeNotice(workspace="default", kind="orch_task", resource="feature:P/F")


async def test_a_refused_or_rolled_back_write_announces_nothing() -> None:
    manager = make_manager()
    await manager.connect()
    heard: list[ChangeNotice] = []

    async def listen() -> None:
        async for notice in manager.changes.notices():
            heard.append(notice)

    task = asyncio.create_task(listen())
    await asyncio.sleep(0)
    task_record = await manager.upsert_record(Task(project="P", feature="F", key="T", title="Task"))
    await asyncio.sleep(0.25)
    heard.clear()
    missing = task_record.model_copy(update={"id": UUID(int=0)})
    assert await manager.update_record(missing) is False
    assert await manager.delete_record(Task, missing.id) is False
    await asyncio.sleep(0.25)
    manager.changes.close()
    await asyncio.wait_for(task, 1)
    await manager.close()

    assert heard == []


async def test_a_reader_that_stops_reading_lags_instead_of_growing() -> None:
    from udl.db.changes import LISTENER_LIMIT

    feed = ChangeFeed(coalesce=0.01)
    seen: list[ChangeNotice] = []

    async def listen() -> None:
        async for notice in feed.notices():
            seen.append(notice)

    task = asyncio.create_task(listen())
    await asyncio.sleep(0)
    # (The listener is not awaited between notices: it falls behind and hears lagged.)
    for index in range(10_000):
        feed.publish(
            ChangeNotice(workspace="default", kind="orch_task", resource=f"feature:P/F{index}")
        )
    for _ in range(100):
        if any(one.kind == "*" for one in seen):
            break
        await asyncio.sleep(0.01)
    feed.close()
    await asyncio.wait_for(task, 1)
    # (The bounded queue overflows into a lagged wildcard notice, not ten thousand notices.)
    assert any(one.kind == "*" for one in seen)
    assert len(seen) <= LISTENER_LIMIT + 1


async def test_a_write_after_the_listener_started_is_not_lost() -> None:
    feed = ChangeFeed(coalesce=0.05)
    notice = ChangeNotice(workspace="default", kind="orch_task", resource="feature:P/F")
    heard: list[ChangeNotice] = []

    async def listen() -> None:
        async for one in feed.notices():
            heard.append(one)

    feed.publish(notice)  # (A, before the page connected)
    task = asyncio.create_task(listen())
    await asyncio.sleep(0)
    feed.publish(notice)  # (B, after it read, within the 150 ms)
    await asyncio.sleep(0.1)
    feed.close()
    await asyncio.wait_for(task, 1)

    assert heard == [notice]


async def test_the_last_write_time_wins_when_a_notice_is_already_waiting() -> None:
    feed = ChangeFeed(coalesce=0.05)
    notice = ChangeNotice(workspace="default", kind="orch_task", resource="feature:P/F")
    heard: list[ChangeNotice] = []

    async def listen() -> None:
        async for one in feed.notices():
            heard.append(one)

    listener = asyncio.create_task(listen())
    await asyncio.sleep(0)
    # (The same record written twice before the delay is delivered once, at its last write time.)
    base = asyncio.get_running_loop().time()
    feed.publish(notice, at=base + 10)
    feed.publish(notice, at=base + 20)
    await asyncio.sleep(0.1)
    feed.close()
    await asyncio.wait_for(listener, 1)
    assert heard == [notice]


def test_drawn_kinds_are_cached_per_registry_and_refreshed_on_register(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    original = Orch.change_kinds

    def counted(cls: type[Orch]) -> tuple[ChangeKind, ...]:
        del cls
        nonlocal calls
        calls += 1
        return tuple(original())

    monkeypatch.setattr(Orch, "change_kinds", classmethod(counted))
    registry = make_registry()
    first = drawn_kinds(registry)
    second = drawn_kinds(registry)
    assert first == second
    assert calls == 1
    registry.register(DATABASES, MemoryDatabase, origin="test")
    drawn_kinds(registry)
    assert calls == 2


def test_hub_workspace_is_not_a_valid_workspace_name() -> None:
    import re

    from udl.db.changes import HUB_WORKSPACE
    from udl.hub.records import WORKSPACE_NAME_PATTERN

    assert re.fullmatch(WORKSPACE_NAME_PATTERN, HUB_WORKSPACE) is None


async def test_twenty_pages_do_not_slow_two_hundred_saves() -> None:
    """45.30: 20 open pages (each reading on a notice) and 200 writes stay quick and read little."""
    import time

    from udl.db.records import RecordQuery
    from udl.plugins.apps.orch.records import Feature, Task

    manager = make_manager()
    await manager.connect()
    await manager.upsert_record(Project(name="P", title="Project"))
    await manager.upsert_record(Feature(project="P", key="F", title="Feature"))

    async def writes(start: int) -> float:
        began = time.perf_counter()
        for index in range(start, start + 200):
            await manager.upsert_record(
                Task(project="P", feature="F", key=f"T{index}", title=f"Task {index}")
            )
        return time.perf_counter() - began

    without = await writes(0)
    await asyncio.sleep(0.25)

    reads = {"n": 0}

    async def page() -> None:
        async for _ in manager.changes.notices():
            reads["n"] += 1
            await manager.list_records(Task, RecordQuery(where={"feature": "F"}))

    pages = [asyncio.create_task(page()) for _ in range(20)]
    await asyncio.sleep(0.05)
    with_pages = await writes(200)
    await asyncio.sleep(0.3)
    manager.changes.close()
    await asyncio.wait_for(asyncio.gather(*pages), 2)
    await manager.close()

    assert reads["n"] <= 40, reads
    assert with_pages < max(without * 5, 0.5), (without, with_pages)


async def test_pruning_more_than_two_thousand_old_records_sends_one_workspace_notice() -> None:
    manager = make_manager()
    await manager.connect()
    t0 = datetime(2026, 1, 2, tzinfo=UTC)
    await manager.upsert_records(
        [
            Task(project="P", feature="F", key=f"T{index}", title="Task", created_at=t0)
            for index in range(2001)
        ]
    )
    await asyncio.sleep(0.25)
    heard: list[ChangeNotice] = []

    async def listen() -> None:
        async for notice in manager.changes.notices():
            heard.append(notice)

    task = asyncio.create_task(listen())
    await asyncio.sleep(0)
    pruned = await manager.prune_records(Task, t0 + timedelta(seconds=1))
    await asyncio.sleep(0.25)
    manager.changes.close()
    await asyncio.wait_for(task, 1)
    await manager.close()

    assert pruned == 2001
    assert heard == [ChangeNotice(workspace="default", kind="orch_task", resource="workspace")]


async def test_a_notice_is_heard_when_the_listener_is_registered_at_the_call() -> None:
    feed = ChangeFeed(coalesce=0.01)
    stream = feed.notices()
    feed.publish(ChangeNotice(workspace="default", kind="orch_task", resource="feature:P/F"))
    first = await asyncio.wait_for(anext(stream), 1)
    feed.close()
    await stream.aclose()

    assert first == ChangeNotice(workspace="default", kind="orch_task", resource="feature:P/F")


async def test_a_listener_made_and_closed_without_a_read_leaves_nothing() -> None:
    feed = ChangeFeed()
    stream = feed.notices()
    assert feed.listener_count == 1
    await stream.aclose()
    assert feed.listener_count == 0


async def test_closing_a_change_listener_twice_does_no_harm() -> None:
    feed = ChangeFeed()
    stream = feed.notices()
    await stream.aclose()
    await stream.aclose()
    assert feed.listener_count == 0


async def test_a_cancelled_change_read_removes_the_listener() -> None:
    feed = ChangeFeed()
    stream = feed.notices()
    waiting = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert feed.listener_count == 0
    await stream.aclose()
