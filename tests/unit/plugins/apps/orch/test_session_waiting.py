"""Set-aside sessions and the callers that choose between them (63.3)."""

from datetime import UTC, datetime, timedelta

from udl.core.service import UDLService
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.agents import SessionState
from udl.plugins.apps.orch.records import AgentSession, SessionRecords
from udl.plugins.runners.base import SessionRef


async def _save(
    service: UDLService,
    *,
    task: str,
    state: SessionState,
    project: str = "udl",
    when: datetime | None = None,
) -> AgentSession:
    session = AgentSession(
        agent="deepseek-a",
        project=project,
        task=task,
        ref=SessionRef(runner="fake", id=f"fake-{task}-{state}", cwd="/work", host="local"),
        state=state,
    )
    if when is not None:
        session = session.model_copy(update={"created_at": when})
    return await SessionRecords(AppRecords(service.db)).save_session(session)


async def test_current_is_the_running_session_and_waiting_holds_the_set_aside(
    service: UDLService,
) -> None:
    now = datetime.now(UTC)
    await _save(service, task="26.1", state=SessionState.RUNNING, when=now - timedelta(hours=2))
    await _save(service, task="26.2", state=SessionState.WAITING, when=now - timedelta(hours=1))
    sessions = SessionRecords(AppRecords(service.db))
    current = await sessions.current("deepseek-a")
    assert current is not None
    assert current.task == "26.1"
    waiting = await sessions.waiting("deepseek-a")
    assert [one.task for one in waiting] == ["26.2"]
    chosen = await sessions.current_or_waiting("deepseek-a")
    assert chosen is not None
    assert chosen.task == "26.1"


async def test_current_or_waiting_falls_back_to_the_newest_set_aside(
    service: UDLService,
) -> None:
    now = datetime.now(UTC)
    await _save(service, task="26.1", state=SessionState.WAITING, when=now - timedelta(hours=2))
    await _save(service, task="26.2", state=SessionState.WAITING, when=now - timedelta(hours=1))
    sessions = SessionRecords(AppRecords(service.db))
    assert await sessions.current("deepseek-a") is None
    newest = await sessions.current_or_waiting("deepseek-a")
    assert newest is not None
    assert newest.task == "26.2"


async def test_of_task_is_scoped_by_project(service: UDLService) -> None:
    now = datetime.now(UTC)
    await _save(service, task="26.1", state=SessionState.RUNNING, project="other", when=now)
    sessions = SessionRecords(AppRecords(service.db))
    assert await sessions.of_task("deepseek-a", "26.1", "other") is not None
    assert await sessions.of_task("deepseek-a", "26.1", "udl") is None
