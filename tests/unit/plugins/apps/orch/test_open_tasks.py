"""AgentInfo.open and limit (63.5): what an agent has open, and what each waits for."""

# System Imports
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.core.service import UDLService
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.agents import AgentInfo, AgentStatus, SessionState
from udl.plugins.apps.orch.models import IN_PROGRESS, OwnerKind, PullState
from udl.plugins.apps.orch.models import GatePurpose as Purpose
from udl.plugins.apps.orch.models import GateState as State
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    AgentSession,
    Feature,
    FeatureRecords,
    GateJob,
    GateJobRecords,
    LinkRecords,
    Project,
    ProjectRecords,
    SessionRecords,
    Task,
    TaskRecords,
    WaitRecords,
)
from udl.plugins.runners.base import SessionRef


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[UDLService]:
    async with UDLService(settings(tmp_path), registry=orch_registry()) as running:
        records = AppRecords(running.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await FeatureRecords(records).save_feature(Feature(project="udl", key="63", title="63"))
        await AgentRecords(records).save_agent(
            Agent(name="doer", title="doer", runner="fake", max_open_tasks=4)
        )
        yield running


async def test_open_tasks_say_what_each_waits_for(service: UDLService, tmp_path: Path) -> None:
    records = AppRecords(service.db)
    tasks = TaskRecords(records)
    now = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
    for key, position in (("63.1", 0), ("63.2", 1), ("63.3", 2)):
        await tasks.import_task(
            Task(
                project="udl",
                feature="63",
                key=key,
                title=f"Task {key}",
                state=IN_PROGRESS,
                assignee="doer",
                position=position,
                stacked_on="63.0" if key == "63.3" else None,
            )
        )
    job = await GateJobRecords(records).save(
        GateJob(
            project="udl",
            task="63.1",
            agent="doer",
            host="local",
            purpose=Purpose.PUSH,
            state=State.RUNNING,
            queued_at=now,
            started_at=now + timedelta(seconds=5),
            pull="https://github.com/yelrom0/udl/pull/9",
        )
    )
    task2 = await tasks.task("udl", "63.2")
    assert task2 is not None
    await WaitRecords(records).opening(task2.id, "ci", at=now + timedelta(minutes=2))
    await LinkRecords(records).add(
        project="udl",
        owner_kind=OwnerKind.TASK,
        owner="63.2",
        kind="pull",
        url="https://github.com/yelrom0/udl/pull/10",
        state=PullState(state="open", checks="pending"),
    )
    session = await SessionRecords(records).save_session(
        AgentSession(
            agent="doer",
            project="udl",
            task="63.3",
            ref=SessionRef(runner="fake", id="s1", cwd=str(tmp_path), host="local"),
            state=SessionState.RUNNING,
        )
    )

    found = await service.call("orch_get_agent", {"name": "doer"})
    assert isinstance(found, AgentInfo)
    assert found.limit == 4
    assert [one.key for one in found.open] == ["63.1", "63.2", "63.3"]
    one, two, three = found.open
    assert (one.state, one.waits_for, one.job, one.pull) == (
        "waiting",
        "tests",
        job.id,
        "https://github.com/yelrom0/udl/pull/9",
    )
    assert one.since == now
    assert (two.state, two.waits_for, two.since) == ("waiting", "ci", now + timedelta(minutes=2))
    assert two.pull == "https://github.com/yelrom0/udl/pull/10"
    assert (three.state, three.waits_for, three.since, three.stacked_on) == (
        "working",
        None,
        session.updated_at,
        "63.0",
    )
    assert found.status is AgentStatus.WORKING


async def test_status_waits_only_when_every_open_task_waits(service: UDLService) -> None:
    records = AppRecords(service.db)
    tasks = TaskRecords(records)
    for key in ("63.1", "63.2"):
        await tasks.import_task(
            Task(
                project="udl",
                feature="63",
                key=key,
                title=key,
                state=IN_PROGRESS,
                assignee="doer",
                position=0 if key == "63.1" else 1,
            )
        )
    first = await tasks.task("udl", "63.1")
    assert first is not None
    await WaitRecords(records).opening(first.id, "bot", at=datetime(2026, 12, 25, tzinfo=UTC))

    found = await service.call("orch_get_agent", {"name": "doer"})
    assert isinstance(found, AgentInfo)
    # One task waits on the bot, the other has no session: not every open task waits.
    assert [one.state for one in found.open] == ["waiting", "idle"]
    assert found.status is AgentStatus.IDLE

    second = await tasks.task("udl", "63.2")
    assert second is not None
    await WaitRecords(records).opening(second.id, "ci", at=datetime(2026, 12, 25, tzinfo=UTC))
    found = await service.call("orch_get_agent", {"name": "doer"})
    assert isinstance(found, AgentInfo)
    assert [one.state for one in found.open] == ["waiting", "waiting"]
    assert found.status is AgentStatus.WAITING


async def test_a_running_session_makes_the_agent_working_while_another_task_waits(
    service: UDLService, tmp_path: Path
) -> None:
    records = AppRecords(service.db)
    tasks = TaskRecords(records)
    for key in ("63.1", "63.2"):
        await tasks.import_task(
            Task(
                project="udl",
                feature="63",
                key=key,
                title=key,
                state=IN_PROGRESS,
                assignee="doer",
                position=0 if key == "63.1" else 1,
            )
        )
    first = await tasks.task("udl", "63.1")
    assert first is not None
    await WaitRecords(records).opening(first.id, "bot", at=datetime(2026, 12, 25, tzinfo=UTC))
    await SessionRecords(records).save_session(
        AgentSession(
            agent="doer",
            project="udl",
            task="63.2",
            ref=SessionRef(runner="fake", id="s1", cwd=str(tmp_path), host="local"),
            state=SessionState.RUNNING,
        )
    )

    found = await service.call("orch_get_agent", {"name": "doer"})
    assert isinstance(found, AgentInfo)
    assert [one.state for one in found.open] == ["waiting", "working"]
    assert found.status is AgentStatus.WORKING


async def test_an_ended_session_leaves_its_open_task_idle(
    service: UDLService, tmp_path: Path
) -> None:
    records = AppRecords(service.db)
    tasks = TaskRecords(records)
    for key in ("63.1", "63.2"):
        await tasks.import_task(
            Task(
                project="udl",
                feature="63",
                key=key,
                title=key,
                state=IN_PROGRESS,
                assignee="doer",
                position=0 if key == "63.1" else 1,
            )
        )
    first = await tasks.task("udl", "63.1")
    assert first is not None
    await WaitRecords(records).opening(first.id, "bot", at=datetime(2026, 12, 25, tzinfo=UTC))
    await SessionRecords(records).save_session(
        AgentSession(
            agent="doer",
            project="udl",
            task="63.2",
            ref=SessionRef(runner="fake", id="s2", cwd=str(tmp_path), host="local"),
            state=SessionState.ENDED,
        )
    )

    found = await service.call("orch_get_agent", {"name": "doer"})
    assert isinstance(found, AgentInfo)
    assert [one.state for one in found.open] == ["waiting", "idle"]
    assert found.status is AgentStatus.IDLE
