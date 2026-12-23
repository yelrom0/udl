"""
--------------------------------
- test_fallback.py -
--------------------------------

44.1: the fallback list and switching to the next model, end to end through the dispatcher
with a scripted runner: a long limit or a model-gone failure moves the agent to the next model
on a new session with a handover; a short limit waits; a switched session does not go back
mid-session; all models out waits; a spent shared free allowance skips free models.
"""

# System Imports
import asyncio
import contextlib
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import ClassVar, cast

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.clock import FakeClock
from support.databases import PLUGINS
from support.engine import registry, settings
from support.runners import FakeRunner, FakeRunnerOptions, Sessions, Turn
from udl.automations.models import EventList
from udl.clock import Clock
from udl.config import APISettings, DBConnectionConfig
from udl.core.service import UDLService
from udl.db.records import Record, RecordQuery
from udl.errors import ConfigError, DoesNotExist, NotAllowed, PluginFailed
from udl.hosts.shell import HostShell
from udl.people.principals import Principal as Caller
from udl.people.principals import PrincipalKind, current_principal
from udl.people.records import ProjectRole
from udl.plugins.apps.base import AppContext, AppEvents, AppRecords
from udl.plugins.apps.orch import questions as asked
from udl.plugins.apps.orch.agents import Agent as AgentShape
from udl.plugins.apps.orch.agents import AgentInfo, AgentRole, SessionState, an_event
from udl.plugins.apps.orch.dispatcher import Dispatcher, choose_model
from udl.plugins.apps.orch.events import MODEL_SWITCHED
from udl.plugins.apps.orch.fallback import Wait
from udl.plugins.apps.orch.models import QUEUED, Inbox, Principal
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    AgentSession,
    Feature,
    FeatureRecords,
    ModelOutageRecords,
    Project,
    ProjectMember,
    ProjectRecords,
    QuestionRecords,
    SessionEvent,
    SessionRecords,
    Task,
    TaskRecords,
    WaitRecords,
)
from udl.plugins.apps.orch.settings import OrchSettings
from udl.plugins.apps.orch.usage import FreeUsage
from udl.plugins.databases.base import DatabasePlugin
from udl.plugins.registry import APPS, RUNNERS, PluginRegistry
from udl.plugins.runners.base import (
    AgentEvent,
    RunnerFailed,
    RunnerLimited,
    SessionRef,
    SessionSpec,
    TextDelta,
    TurnEnded,
    TurnReason,
    Usage,
)
from udl.plugins.runners.manage import ListRunnersRequest

SCRIPT: dict[str, list[Turn]] = {}
"""The scripted turns, by model (a list consumed in order)."""
FAIL_START: set[str] = set()
"""Models whose next session start fails once (the harness cannot start it)."""
STORE: Sessions = Sessions()
PROMPTS: list[tuple[str, str]] = []
"""Every prompt a session was sent: (its model, the prompt)."""
AGENT: str = "deepseek-b"
TASK: str = "F-1.1"


class FallbackRunner(FakeRunner):
    """`FakeRunner`, scripted by the session's model rather than by its prompt."""

    name: ClassVar[str] = "fake"

    def __init__(self, options: FakeRunnerOptions, *, shell: HostShell, clock: FakeClock) -> None:
        super().__init__(options, shell=shell, clock=clock, store=STORE)

    async def start(self, spec: SessionSpec) -> SessionRef:
        if spec.model in FAIL_START:
            FAIL_START.remove(spec.model)
            raise PluginFailed(f"cannot start a session on {spec.model}")
        return await super().start(spec)

    def send(self, session: SessionRef, prompt: str) -> AsyncIterator[AgentEvent]:
        spec = STORE.specs.get(session.id)
        model = (spec.model if spec is not None else None) or ""
        PROMPTS.append((model, prompt))
        return self._send(session, model)

    async def _send(self, session: SessionRef, model: str) -> AsyncIterator[AgentEvent]:
        STORE.turns += 1
        turns = SCRIPT.get(model)
        if turns:
            turn = turns.pop(0)
            async for event in turn(self, session):
                yield event
            return
        yield TextDelta(text=f"done on {model}")
        yield TurnEnded(reason=TurnReason.DONE, text=f"done on {model}")


def orch_registry(databases: Sequence[type[DatabasePlugin]] = ()) -> PluginRegistry:
    plugins = registry(databases=databases)
    plugins.register(APPS, Orch)
    plugins.register(RUNNERS, FallbackRunner)
    return plugins


async def fake_prepare(task: Task, agent: Agent) -> Task:
    return task.model_copy(
        update={"worktree": f"/work/{task.key}", "branch": f"feat/{task.key}-{task.title}"}
    )


def service_for(tmp_path: Path, connection: DBConnectionConfig) -> UDLService:
    return UDLService(
        settings(
            tmp_path,
            api=APISettings(api_key=SecretStr("test-key")),
            connections=[connection],
        ),
        registry=orch_registry(databases=[PLUGINS[connection.plugin]]),
    )


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    SCRIPT.clear()
    FAIL_START.clear()
    STORE.specs.clear()
    STORE.stopped.clear()
    STORE.turns = 0
    PROMPTS.clear()
    yield
    SCRIPT.clear()
    FAIL_START.clear()
    STORE.specs.clear()
    STORE.stopped.clear()
    STORE.turns = 0
    PROMPTS.clear()


@pytest.fixture
async def service(tmp_path: Path) -> AsyncGenerator[UDLService]:
    async with service_for(
        tmp_path,
        DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True),
    ) as running:
        records = AppRecords(running.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await FeatureRecords(records).save_feature(Feature(project="udl", key="F-1", title="It"))
        await AgentRecords(records).save_agent(
            Agent(
                name=AGENT,
                title=AGENT,
                runner="fake",
                host="local",
                model="one",
                fallbacks=["two"],
                brief="Build it.",
            )
        )
        tasks = TaskRecords(records)
        task = Task(project="udl", feature="F-1", key=TASK, title="It", assignee=AGENT)
        await tasks.save_task(task)
        await tasks.move(task, QUEUED, by=Principal(kind="system", role="assign"))
        yield running


async def run_ticks(
    service: UDLService,
    clock: FakeClock,
    *,
    ticks: int = 4,
    step: timedelta = timedelta(seconds=31),
) -> None:
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    ctx = AppContext(
        app=app,
        service=service,
        records=AppRecords(service.db),
        events=AppEvents(service.bus, "orch", Orch.event_types()),
        secrets=service.secrets,
        clock=clock,
        settings=OrchSettings(),
        stop=asyncio.Event(),
    )
    found = Dispatcher(
        ctx,
        harnesses=app.harnesses,
        prepare=fake_prepare,
        tick=timedelta(seconds=30),
    )
    running = asyncio.ensure_future(found.run())
    try:
        for _ in range(ticks):
            await clock.advance(step)
    finally:
        running.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await running


def limit_turn(until: datetime | None, *, text: str = "working") -> Turn:
    async def turn(_: FakeRunner, __: SessionRef) -> AsyncIterator[AgentEvent]:
        yield TextDelta(text=text)
        yield RunnerLimited(until=until, message="out of quota")
        yield TurnEnded(reason=TurnReason.LIMITED, text="out of quota")

    return turn


def gone_turn(message: str = "model not found", *, text: str | None = None) -> Turn:
    async def turn(_: FakeRunner, __: SessionRef) -> AsyncIterator[AgentEvent]:
        if text is not None:
            yield TextDelta(text=text)
        yield RunnerFailed(message=message, model_gone=True)
        yield TurnEnded(reason=TurnReason.ERROR, text=message)

    return turn


def streaming_limit_turn(
    until: datetime | None, pieces: Sequence[str], *, message: str = "out of quota"
) -> Turn:
    async def turn(_: FakeRunner, __: SessionRef) -> AsyncIterator[AgentEvent]:
        for piece in pieces:
            yield TextDelta(text=piece)
        yield RunnerLimited(until=until, message=message)
        yield TurnEnded(reason=TurnReason.LIMITED, text=message)

    return turn


def done_turn(text: str = "did it") -> Turn:
    async def turn(_: FakeRunner, __: SessionRef) -> AsyncIterator[AgentEvent]:
        yield TextDelta(text=text)
        yield TurnEnded(reason=TurnReason.DONE, text=text)

    return turn


async def sessions_of(service: UDLService) -> list[AgentSession]:
    found = await SessionRecords(AppRecords(service.db)).sessions(AGENT)
    return sorted(found, key=lambda one: one.created_at)


async def test_a_long_limit_switches_to_the_next_model_on_a_new_session(
    service: UDLService,
) -> None:
    clock = FakeClock()
    until = clock.now() + timedelta(hours=2)
    SCRIPT["one"] = [limit_turn(until, text="I was working on F-1.1.")]
    SCRIPT["two"] = [done_turn("continued on two")]

    await run_ticks(service, clock, ticks=6)

    sessions = await sessions_of(service)
    assert [one.model for one in sessions] == ["one", "two"]
    assert sessions[0].state is SessionState.ENDED
    assert sessions[1].switched_from == "one"
    second_prompts = [prompt for model, prompt in PROMPTS if model == "two"]
    assert second_prompts
    assert "F-1.1" in second_prompts[0]
    assert "Another model began this task" in second_prompts[0]
    assert "previous session" in second_prompts[0]
    assert "I was working on F-1.1." in second_prompts[0]
    assert "out of quota" not in second_prompts[0]
    outages = await ModelOutageRecords(AppRecords(service.db)).outages(AGENT)
    assert [(one.model, one.until) for one in outages] == [("one", until)]
    published = await service.call("list_events", {"type": MODEL_SWITCHED.name, "limit": 20})
    assert isinstance(published, EventList)
    assert published.events


async def test_a_switch_keeps_the_failures_and_nudges_as_they_were(
    service: UDLService,
) -> None:
    clock = FakeClock()
    until = clock.now() + timedelta(hours=2)
    SCRIPT["one"] = [done_turn("first")]
    await run_ticks(service, clock, ticks=1)
    old = (await sessions_of(service))[0]
    await SessionRecords(AppRecords(service.db)).save_session(
        old.model_copy(update={"failures": 2, "nudges": 3})
    )
    SCRIPT["one"] = [limit_turn(until)]
    SCRIPT["two"] = [limit_turn(until)]
    await run_ticks(service, clock, ticks=4)

    sessions = await sessions_of(service)
    assert [one.model for one in sessions] == ["one", "two"]
    assert sessions[1].nudges == 3
    assert sessions[1].failures == 2


async def test_a_short_limit_is_waited_on_the_same_model(service: UDLService) -> None:
    clock = FakeClock()
    SCRIPT["one"] = [limit_turn(clock.now() + timedelta(minutes=5)), done_turn("same model")]

    await run_ticks(service, clock, ticks=2)
    assert len(PROMPTS) == 1
    await run_ticks(service, clock, ticks=12, step=timedelta(minutes=1))

    sessions = await sessions_of(service)
    assert len(sessions) == 1
    assert sessions[0].model == "one"
    assert await ModelOutageRecords(AppRecords(service.db)).outages(AGENT) == []
    assert len(PROMPTS) >= 2
    assert all(model == "one" for model, _ in PROMPTS)


async def test_a_model_gone_failure_goes_to_the_next_model(service: UDLService) -> None:
    clock = FakeClock()
    SCRIPT["one"] = [gone_turn()]
    SCRIPT["two"] = [done_turn("continued on two")]

    await run_ticks(service, clock, ticks=6)

    sessions = await sessions_of(service)
    assert [one.model for one in sessions] == ["one", "two"]
    assert sessions[1].switched_from == "one"
    outages = await ModelOutageRecords(AppRecords(service.db)).outages(AGENT)
    assert [one.model for one in outages] == ["one"]
    assert outages[0].until - outages[0].since == timedelta(hours=1)


async def test_a_switched_session_does_not_come_back_to_the_first_model(
    service: UDLService,
) -> None:
    clock = FakeClock()
    SCRIPT["one"] = [limit_turn(clock.now() + timedelta(minutes=20), text="first work")]
    SCRIPT["two"] = [done_turn("two a"), done_turn("two b"), done_turn("two c")]

    await run_ticks(service, clock, ticks=3)
    # Past the first model's outage, while the second session is still the current one.
    SCRIPT["two"] = [done_turn("two more")]
    await run_ticks(service, clock, ticks=3, step=timedelta(minutes=15))

    sessions = await sessions_of(service)
    assert [one.model for one in sessions] == ["one", "two"]
    assert any(model == "two" for model, _ in PROMPTS[-2:])


async def test_when_every_model_is_out_it_waits_until_the_earliest_then_carries_on(
    service: UDLService,
) -> None:
    clock = FakeClock()
    SCRIPT["one"] = [limit_turn(clock.now() + timedelta(hours=2))]
    SCRIPT["two"] = [gone_turn(), done_turn("two is back")]

    await run_ticks(service, clock, ticks=6)
    sessions = await sessions_of(service)
    assert [one.model for one in sessions] == ["one", "two"]
    assert len(PROMPTS) == 2
    assert sessions[1].state is SessionState.LIMITED
    assert sessions[1].limited_until is not None
    before = sessions[1].model_dump()
    await run_ticks(service, clock, ticks=1, step=timedelta(minutes=1))
    assert (await sessions_of(service))[1].model_dump() == before
    await run_ticks(service, clock, ticks=3, step=timedelta(minutes=25))
    assert len(PROMPTS) >= 3
    assert PROMPTS[2][0] == "two"


async def test_a_402_without_fallbacks_waits_and_does_not_mark_the_harness_limited(
    service: UDLService,
) -> None:
    """(44.1: a 402 is one account's credit at one provider: the agent waits on its model's
    outage, and the harness is not said to be out of quota as a whole.)"""
    records = AppRecords(service.db)
    agents = AgentRecords(records)
    found = await agents.agent(AGENT)
    assert found is not None
    await agents.save_agent(found.model_copy(update={"fallbacks": []}))
    clock = FakeClock()
    SCRIPT["one"] = [gone_turn("no credit")]

    await run_ticks(service, clock, ticks=3)

    sessions = await sessions_of(service)
    assert len(sessions) == 1
    assert sessions[0].state is SessionState.LIMITED
    assert sessions[0].limited_until is not None
    outages = await ModelOutageRecords(records).outages(AGENT)
    assert [(one.model, one.until) for one in outages] == [("one", sessions[0].limited_until)]
    assert len(PROMPTS) == 1
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    listed = await app.harnesses.all(ListRunnersRequest(host="local"))
    [fake] = [one for one in listed.items if one.runner == "fake"]
    assert fake.health.limited_until is None


async def test_an_agent_with_no_fallbacks_and_no_time_tries_again_after_the_retry(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    agents = AgentRecords(records)
    found = await agents.agent(AGENT)
    assert found is not None
    await agents.save_agent(found.model_copy(update={"fallbacks": []}))
    clock = FakeClock()
    SCRIPT["one"] = [limit_turn(None), done_turn("tried again")]

    await run_ticks(service, clock, ticks=2)
    sessions = await sessions_of(service)
    assert len(sessions) == 1
    assert sessions[0].state is SessionState.LIMITED
    assert sessions[0].limited_until is not None
    outages = await ModelOutageRecords(records).outages(AGENT)
    assert [one.until for one in outages] == [sessions[0].limited_until]
    assert outages[0].until - outages[0].since == timedelta(hours=1)
    assert len(PROMPTS) == 1
    await run_ticks(service, clock, ticks=3, step=timedelta(minutes=25))
    assert len(PROMPTS) >= 2
    assert PROMPTS[1][0] == "one"
    assert [one.model for one in await sessions_of(service)] == ["one"]


async def test_the_next_task_goes_back_to_the_first_model(service: UDLService) -> None:
    clock = FakeClock()
    until = clock.now() + timedelta(hours=2)
    SCRIPT["one"] = [limit_turn(until)]
    SCRIPT["two"] = [done_turn("finished task one"), done_turn("finished task two")]

    await run_ticks(service, clock, ticks=4)
    sessions = await sessions_of(service)
    assert [one.model for one in sessions] == ["one", "two"]
    # Finish the first task and open a second one after the outage has passed.
    records = AppRecords(service.db)
    tasks = TaskRecords(records)
    first = await tasks.task("udl", TASK)
    assert first is not None
    await tasks.move(first, "cancelled", by=Principal(kind="system", role="cancel"))
    await tasks.save_task(
        Task(project="udl", feature="F-1", key="F-1.2", title="Next", assignee=AGENT)
    )
    second = await tasks.task("udl", "F-1.2")
    assert second is not None
    await tasks.move(second, QUEUED, by=Principal(kind="system", role="assign"))
    await clock.advance(timedelta(hours=2))
    await run_ticks(service, clock, ticks=3)

    sessions = await sessions_of(service)
    assert sessions[-1].model == "one"
    assert sessions[-1].task == "F-1.2"


async def test_a_spent_shared_free_allowance_skips_the_free_models(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    agents = AgentRecords(records)
    found = await agents.agent(AGENT)
    assert found is not None
    await agents.save_agent(
        found.model_copy(
            update={
                "model": "openrouter/a/free",
                "fallbacks": ["openrouter/b/free", "paid/model"],
            }
        )
    )
    # A finished session today with the whole allowance spent (50 Usage events).
    ref = await FallbackRunner(
        FakeRunnerOptions(), shell=await service.hosts.shell("local"), clock=FakeClock()
    ).start(SessionSpec(cwd="/w"))
    sessions = SessionRecords(records)
    old = await sessions.save_session(
        AgentSession(agent=AGENT, task=TASK, ref=ref, state=SessionState.ENDED, turns=50)
    )
    for number in range(50):
        await sessions.save_event(
            SessionEvent(
                agent=AGENT,
                session=old.id,
                turn=number,
                event=an_event(Usage(input_tokens=1, output_tokens=1)),
            )
        )
    clock = FakeClock()
    SCRIPT["paid/model"] = [done_turn("paid work")]

    await run_ticks(service, clock, ticks=5)

    made = [one for one in await sessions_of(service) if one.id != old.id]
    assert [one.model for one in made] == ["paid/model"]
    assert all(model == "paid/model" for model, _ in PROMPTS)


async def test_more_switches_than_the_list_allows_in_an_hour_waits(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    agents = AgentRecords(records)
    found = await agents.agent(AGENT)
    assert found is not None
    await agents.save_agent(found.model_copy(update={"fallback_retry": timedelta(minutes=1)}))
    SCRIPT["one"] = [gone_turn(), gone_turn(), gone_turn(), gone_turn()]
    SCRIPT["two"] = [gone_turn(), gone_turn(), gone_turn(), gone_turn()]
    clock = FakeClock()

    for _ in range(4):
        await run_ticks(service, clock, ticks=1, step=timedelta(minutes=2))

    sessions = await sessions_of(service)
    assert [one.model for one in sessions] == ["one", "two", "one", "two"]
    assert sessions[-1].state is SessionState.LIMITED
    assert len(PROMPTS) == 7
    switched = [one for one in sessions if one.switched_from]
    assert all(one.switched_at is not None for one in switched)
    first_switch = min(one.switched_at for one in switched if one.switched_at is not None)
    assert sessions[-1].limited_until == first_switch + timedelta(hours=1)
    task = await TaskRecords(records).task("udl", TASK)
    assert task is not None
    waits = await WaitRecords(records).open_for(task.id)
    assert any(one.wait_kind == "limit" for one in waits)
    limited_events = await service.call("list_events", {"type": "orch.agent.limited", "limit": 20})
    assert isinstance(limited_events, EventList)
    assert limited_events.events
    before = sessions[-1].model_dump()
    await run_ticks(service, clock, ticks=1, step=timedelta(minutes=1))
    held = (await sessions_of(service))[-1]
    assert held.model_dump() == before
    assert len(PROMPTS) == 7
    SCRIPT["two"].append(done_turn("after the hour"))
    await clock.advance(timedelta(hours=1, minutes=1))
    await run_ticks(service, clock, ticks=1, step=timedelta(seconds=1))
    assert len(PROMPTS) > 7
    assert PROMPTS[7][0] == "two"


async def test_fallbacks_are_set_by_a_person_and_refused_for_an_agent(
    service: UDLService,
) -> None:
    edited = await service.call("orch_set_agent", {"name": AGENT, "fallbacks": ["two", "three"]})
    assert isinstance(edited, AgentShape)
    assert edited.fallbacks == ["two", "three"]
    token = current_principal.set(
        Caller(kind=PrincipalKind.AGENT, name=AGENT, role=AgentRole.IMPLEMENTER.value)
    )
    try:
        with pytest.raises(NotAllowed, match="not one of the operations"):
            await service.call("orch_set_agent", {"name": AGENT, "fallbacks": ["four"]})
    finally:
        current_principal.reset(token)
    found = await AgentRecords(AppRecords(service.db)).agent(AGENT)
    assert found is not None
    assert found.fallbacks == ["two", "three"]


async def test_set_agent_refuses_a_model_in_its_fallbacks_both_ways(
    service: UDLService,
) -> None:
    with pytest.raises(ConfigError, match="'one'"):
        await service.call("orch_set_agent", {"name": AGENT, "fallbacks": ["one"]})
    with pytest.raises(ConfigError, match="'two'"):
        await service.call("orch_set_agent", {"name": AGENT, "model": "two"})
    with pytest.raises(ConfigError, match="'one'"):
        await service.call(
            "orch_set_agent",
            {
                "name": "newbie",
                "title": "New",
                "runner": "fake",
                "model": "one",
                "fallbacks": ["one"],
            },
        )


async def test_a_turn_and_the_dispatcher_agree_on_a_spent_free_fallback(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    agents = AgentRecords(records)
    found = await agents.agent(AGENT)
    assert found is not None
    await agents.save_agent(
        found.model_copy(update={"model": "one", "fallbacks": ["openrouter/b/free"]})
    )
    ref = await FallbackRunner(
        FakeRunnerOptions(), shell=await service.hosts.shell("local"), clock=FakeClock()
    ).start(SessionSpec(cwd="/w"))
    sessions = SessionRecords(records)
    old = await sessions.save_session(
        AgentSession(
            agent=AGENT,
            task=TASK,
            ref=ref,
            state=SessionState.ENDED,
            turns=50,
            model="openrouter/b/free",
        )
    )
    for number in range(50):
        await sessions.save_event(
            SessionEvent(
                agent=AGENT,
                session=old.id,
                turn=number,
                event=an_event(Usage(input_tokens=1, output_tokens=1)),
            )
        )
    clock = FakeClock()
    SCRIPT["one"] = [limit_turn(clock.now() + timedelta(hours=2))]

    await run_ticks(service, clock, ticks=6)

    made = [one for one in await sessions_of(service) if one.id != old.id]
    assert [one.model for one in made] == ["one"]
    assert made[-1].state is SessionState.LIMITED
    assert made[-1].limited_until is not None
    assert all(model != "openrouter/b/free" for model, _ in PROMPTS)


async def test_the_shared_allowance_read_covers_every_agent_s_fallbacks(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    agents = AgentRecords(records)
    first = await agents.agent(AGENT)
    assert first is not None
    first = first.model_copy(update={"model": "one", "fallbacks": ["openrouter/b/free"]})
    await agents.save_agent(first)
    other = Agent(
        name="other", title="other", runner="fake", host="local", model="openrouter/a/free"
    )
    await agents.save_agent(other)
    ref = await FallbackRunner(
        FakeRunnerOptions(), shell=await service.hosts.shell("local"), clock=FakeClock()
    ).start(SessionSpec(cwd="/w"))
    sessions = SessionRecords(records)
    used = await sessions.save_session(
        AgentSession(
            agent="other",
            task=TASK,
            ref=ref,
            state=SessionState.ENDED,
            turns=1,
            model="openrouter/a/free",
        )
    )
    await sessions.save_event(
        SessionEvent(
            agent="other",
            session=used.id,
            turn=1,
            event=an_event(Usage(input_tokens=1, output_tokens=1)),
        )
    )
    clock = FakeClock()
    await ModelOutageRecords(records).record(
        AGENT, "one", until=clock.now() + timedelta(hours=2), why="out", since=clock.now()
    )
    settings = OrchSettings(allowances={"openrouter:b/*": 1})
    cache: dict[str, FreeUsage] = {}
    await choose_model(records, settings, other, clock, cache=cache)
    picked = await choose_model(records, settings, first, clock, cache=cache)

    assert isinstance(picked, Wait)


async def test_the_allowance_is_read_again_before_each_turn_of_a_step(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    agents = AgentRecords(records)
    found = await agents.agent(AGENT)
    assert found is not None
    await agents.save_agent(
        found.model_copy(update={"model": "openrouter/a/free", "fallbacks": ["paid/model"]})
    )

    async def spends_then_fails(
        runner: FakeRunner, session: SessionRef
    ) -> AsyncIterator[AgentEvent]:
        for _spent in range(50):
            yield Usage(input_tokens=1, output_tokens=1)
        yield RunnerFailed(message="boom")
        yield TurnEnded(reason=TurnReason.ERROR, text="boom")

    SCRIPT["openrouter/a/free"] = [spends_then_fails]
    SCRIPT["paid/model"] = [done_turn("paid work")]
    clock = FakeClock()

    await run_ticks(service, clock, ticks=2, step=timedelta(seconds=31))

    made = await sessions_of(service)
    assert [one.model for one in made] == ["openrouter/a/free", "paid/model"]
    assert [model for model, _ in PROMPTS][:2] == ["openrouter/a/free", "paid/model"]
    assert all(model != "openrouter/a/free" for model, _ in PROMPTS[1:])


async def test_an_answer_carried_by_a_limited_turn_reaches_the_next_model(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    question = await asked.ask(
        QuestionRecords(records), project="udl", task=TASK, title="Which repo?", asked_by=AGENT
    )
    token = current_principal.set(Caller(kind=PrincipalKind.OWNER, name="owner"))
    try:
        await service.call(
            "orch_answer", {"project": "udl", "key": question.key, "answer": "The api one."}
        )
    finally:
        current_principal.reset(token)
    clock = FakeClock()
    SCRIPT["one"] = [limit_turn(clock.now() + timedelta(hours=2))]
    SCRIPT["two"] = [done_turn("continued on two")]

    await run_ticks(service, clock, ticks=6)

    two_prompts = [prompt for model, prompt in PROMPTS if model == "two"]
    assert two_prompts
    assert "The api one." in two_prompts[0]
    assert two_prompts[0].count("Your task is") == 1


async def test_no_usage_is_read_when_no_candidate_is_free(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.apps.orch import usage as usage_module

    async def fail(*args: object, **kwargs: object) -> dict[str, object]:
        raise AssertionError("free_allowances was read for paid models only")

    monkeypatch.setattr(usage_module, "free_allowances", fail)
    clock = FakeClock()
    SCRIPT["one"] = [done_turn("done")]
    await run_ticks(service, clock, ticks=2)
    assert PROMPTS
    assert PROMPTS[0][0] == "one"


async def test_a_failed_start_keeps_the_old_session_and_its_handover(
    service: UDLService,
) -> None:
    clock = FakeClock()
    FAIL_START.add("two")
    SCRIPT["one"] = [gone_turn("model not found", text="I was working on F-1.1.")]
    SCRIPT["two"] = [done_turn("continued on two")]

    await run_ticks(service, clock, ticks=6)

    sessions = await sessions_of(service)
    assert [one.model for one in sessions] == ["one", "two"]
    assert sessions[1].switched_from == "one"
    two_prompts = [prompt for model, prompt in PROMPTS if model == "two"]
    assert two_prompts
    assert "I was working on F-1.1." in two_prompts[0]
    assert "model not found" not in two_prompts[0]


async def test_a_broken_turn_s_handover_joins_its_text_deltas_and_never_the_error(
    service: UDLService,
) -> None:
    clock = FakeClock()
    until = clock.now() + timedelta(hours=2)
    SCRIPT["one"] = [streaming_limit_turn(until, ["I was ", "working on ", "F-1.1."])]
    SCRIPT["two"] = [done_turn("continued on two")]

    await run_ticks(service, clock, ticks=6)

    two_prompts = [prompt for model, prompt in PROMPTS if model == "two"]
    assert two_prompts
    assert "I was working on F-1.1." in two_prompts[0]
    assert "out of quota" not in two_prompts[0]


async def test_a_switch_at_the_top_keeps_answers_and_pull_news(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    ref = await FallbackRunner(
        FakeRunnerOptions(), shell=await service.hosts.shell("local"), clock=FakeClock()
    ).start(SessionSpec(cwd="/w", model="one"))
    await SessionRecords(records).save_session(
        AgentSession(
            agent=AGENT,
            task=TASK,
            ref=ref,
            state=SessionState.IDLE,
            turns=1,
            model="one",
        )
    )
    question = await asked.ask(
        QuestionRecords(records), project="udl", task=TASK, title="Which repo?", asked_by=AGENT
    )
    token = current_principal.set(Caller(kind=PrincipalKind.OWNER, name="owner"))
    try:
        await service.call(
            "orch_answer", {"project": "udl", "key": question.key, "answer": "The api one."}
        )
    finally:
        current_principal.reset(token)
    clock = FakeClock()
    await ModelOutageRecords(records).record(
        AGENT, "one", until=clock.now() + timedelta(hours=2), why="out", since=clock.now()
    )
    SCRIPT["two"] = [done_turn("continued on two")]

    await run_ticks(service, clock, ticks=1)

    two_prompts = [prompt for model, prompt in PROMPTS if model == "two"]
    assert two_prompts
    assert "The api one." in two_prompts[0]
    assert "it has no pull yet" in two_prompts[0]
    assert "Another model began this task" in two_prompts[0]
    assert two_prompts[0].count("Your task is") == 1
    delivered = await QuestionRecords(records).question("udl", question.key)
    assert delivered is not None
    assert delivered.delivered


async def test_free_allowances_are_read_once_per_tick_or_turn(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.apps.orch import usage as usage_module

    records = AppRecords(service.db)
    agents = AgentRecords(records)
    found = await agents.agent(AGENT)
    assert found is not None
    await agents.save_agent(
        found.model_copy(update={"model": "openrouter/a/free", "fallbacks": ["paid/model"]})
    )
    calls = 0
    real = usage_module.free_allowances

    async def counted(
        records: AppRecords,
        agents: Sequence[AgentShape],
        *,
        allowance_for: Mapping[str, int | None] | None = None,
        clock: Clock,
        sessions: SessionRecords | None = None,
        models: Sequence[str] = (),
    ) -> dict[str, usage_module.FreeUsage]:
        nonlocal calls
        calls += 1
        return await real(
            records,
            agents,
            allowance_for=allowance_for,
            clock=clock,
            sessions=sessions,
            models=models,
        )

    monkeypatch.setattr(usage_module, "free_allowances", counted)
    clock = FakeClock()
    SCRIPT["openrouter/a/free"] = [limit_turn(clock.now() + timedelta(hours=2))]
    SCRIPT["paid/model"] = [done_turn("paid")]

    await run_ticks(service, clock, ticks=1)

    assert calls == 1


async def test_get_agent_answers_its_model_and_outages(service: UDLService) -> None:
    records = AppRecords(service.db)
    ref = await FallbackRunner(
        FakeRunnerOptions(), shell=await service.hosts.shell("local"), clock=FakeClock()
    ).start(SessionSpec(cwd="/w"))
    await SessionRecords(records).save_session(
        AgentSession(
            agent=AGENT,
            task=TASK,
            ref=ref,
            state=SessionState.IDLE,
            model="two",
            switched_from="one",
        )
    )
    until = datetime.now(UTC) + timedelta(hours=2)
    await ModelOutageRecords(records).record(
        AGENT, "one", until=until, why="model not found", since=datetime.now(UTC)
    )

    found = cast(AgentInfo, await service.call("orch_get_agent", {"name": AGENT}))

    assert found.current_model == "two"
    assert found.switched_from == "one"
    assert [(one.model, one.until) for one in found.outages] == [("one", until)]


async def test_a_person_clears_an_outage_to_try_the_first_model_again(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    until = datetime.now(UTC) + timedelta(hours=2)
    outages = ModelOutageRecords(records)
    await outages.record(AGENT, "one", until=until, why="model not found", since=datetime.now(UTC))

    cleared = cast(AgentInfo, await service.call("orch_clear_outage", {"name": AGENT}))
    assert cleared.outages == []
    assert await outages.outage(AGENT, "one") is None
    # (idempotent: trying again when it is already clear is no error)
    assert cast(AgentInfo, await service.call("orch_clear_outage", {"name": AGENT})).outages == []

    await outages.record(AGENT, "one", until=until, why="model not found", since=datetime.now(UTC))
    token = current_principal.set(
        Caller(kind=PrincipalKind.AGENT, name=AGENT, role=AgentRole.IMPLEMENTER.value)
    )
    try:
        with pytest.raises(NotAllowed, match=r"not one of the operations|only a person"):
            await service.call("orch_clear_outage", {"name": AGENT})
    finally:
        current_principal.reset(token)
    assert await outages.outage(AGENT, "one") is not None


async def test_clearing_an_outage_wakes_a_session_waiting_for_its_model(
    service: UDLService,
) -> None:
    clock = FakeClock()
    until = clock.now() + timedelta(hours=2)
    SCRIPT["one"] = [limit_turn(until)]
    SCRIPT["two"] = [limit_turn(until)]

    await run_ticks(service, clock, ticks=6)
    sessions = await sessions_of(service)
    assert [one.model for one in sessions] == ["one", "two"]
    assert sessions[1].state is SessionState.LIMITED
    assert sessions[1].limited_until is not None
    assert len(PROMPTS) == 2

    cleared = cast(
        AgentInfo, await service.call("orch_clear_outage", {"name": AGENT, "model": "two"})
    )
    assert all(one.model != "two" for one in cleared.outages)
    SCRIPT["two"] = [done_turn("woke")]
    await run_ticks(service, clock, ticks=4, step=timedelta(seconds=31))

    assert len(PROMPTS) >= 3
    assert PROMPTS[-1][0] == "two"


async def test_clearing_a_model_the_agent_does_not_have_is_refused(service: UDLService) -> None:
    with pytest.raises(ConfigError, match="not one of"):
        await service.call("orch_clear_outage", {"name": AGENT, "model": "nope"})


async def test_a_model_ask_appears_only_in_projects_the_agent_has_a_task_in(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(Project(name="other", title="Other"))
    now = datetime.now(UTC)
    until = now + timedelta(hours=8)
    outages = ModelOutageRecords(records)
    await outages.record(AGENT, "one", until=until, why="out", since=now)
    await outages.record(AGENT, "two", until=until, why="out", since=now)

    in_udl = cast(Inbox, await service.call("orch_inbox", {"project": "udl"}))
    assert any(one.agent == AGENT for one in in_udl.actions)
    in_other = cast(Inbox, await service.call("orch_inbox", {"project": "other"}))
    assert all(one.agent != AGENT for one in in_other.actions)


async def test_a_model_ask_for_an_agent_with_no_tasks_appears_in_its_owners_projects(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(Project(name="other", title="Other"))
    await AgentRecords(records).save_agent(
        Agent(
            name="idle",
            title="Idle",
            runner="fake",
            host="local",
            model="one",
            owner="alice",
            brief="Idle.",
        )
    )
    await records.save(ProjectMember(project="other", user="alice", role=ProjectRole.CONTRIBUTOR))
    now = datetime.now(UTC)
    await ModelOutageRecords(records).record(
        "idle", "one", until=now + timedelta(hours=8), why="out", since=now
    )

    in_other = cast(Inbox, await service.call("orch_inbox", {"project": "other"}))
    assert any(one.agent == "idle" for one in in_other.actions)
    in_udl = cast(Inbox, await service.call("orch_inbox", {"project": "udl"}))
    assert all(one.agent != "idle" for one in in_udl.actions)


async def test_inbox_says_when_every_model_is_out_and_asks_for_another_model_late(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    outages = ModelOutageRecords(records)
    now = datetime.now(UTC)
    await outages.record(AGENT, "one", until=now + timedelta(hours=2), why="out", since=now)

    soon = cast(Inbox, await service.call("orch_inbox", {"project": "udl"}))
    line = next(one for one in soon.agents if one.name == AGENT)
    assert line.current_model == "one"
    assert line.switched_from == ""
    assert [(one.model, one.until) for one in line.outages] == [("one", now + timedelta(hours=2))]
    assert line.models_out_until is None
    assert all("another model" not in one.title for one in soon.actions)

    until = now + timedelta(hours=8)
    await outages.record(AGENT, "one", until=until, why="out", since=now)
    await outages.record(AGENT, "two", until=until + timedelta(hours=1), why="out", since=now)

    late = cast(Inbox, await service.call("orch_inbox", {"project": "udl"}))
    line = next(one for one in late.agents if one.name == AGENT)
    assert line.models_out_until == until
    asked = [one for one in late.actions if "another model" in one.title]
    assert len(asked) == 1
    assert AGENT in asked[0].title
    assert asked[0].when == "now"
    assert until.isoformat() in asked[0].text
    assert asked[0].agent == AGENT
    assert asked[0].assignee == "user:owner"


async def test_inbox_reads_no_tasks_or_memberships_when_no_model_is_out(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[type[Record], RecordQuery | None]] = []
    original = AppRecords.list

    async def spy[R: Record](
        self: AppRecords, kind: type[R], query: RecordQuery | None = None
    ) -> list[R]:
        seen.append((kind, query))
        return await original(self, kind, query)

    monkeypatch.setattr(AppRecords, "list", spy)
    await service.call("orch_inbox", {"project": "udl"})

    assert not any(kind is Task and (query is None or not query.where) for kind, query in seen)
    assert not any(kind is ProjectMember for kind, _ in seen)


async def test_a_model_ask_belongs_to_the_agents_owner_and_says_why_it_cannot_be_finished(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    agents = AgentRecords(records)
    found = await agents.agent(AGENT)
    assert found is not None
    await agents.save_agent(found.model_copy(update={"owner": "alice"}))
    now = datetime.now(UTC)
    until = now + timedelta(hours=8)
    outages = ModelOutageRecords(records)
    await outages.record(AGENT, "one", until=until, why="out", since=now)
    await outages.record(AGENT, "two", until=until + timedelta(hours=1), why="out", since=now)

    inbox = cast(Inbox, await service.call("orch_inbox", {"project": "udl"}))
    [asked] = [one for one in inbox.actions if one.agent == AGENT]

    assert asked.assignee == "user:alice"
    for name, extra in (("orch_finish_action", {"result": "done"}), ("orch_drop_action", {})):
        with pytest.raises(DoesNotExist, match="goes away when a model is back"):
            await service.call(name, {"key": asked.key, **extra})
