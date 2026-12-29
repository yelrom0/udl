"""
--------------------------------
- test_sign_ins.py -
--------------------------------

62.12: named sign-ins in the dispatcher: a session belongs to the sign-in it started with,
a limit switches to the next sign-in before another model, both out waits for the earlier
time, the next task goes back to the first, and a sign-in removed while in use says so.
"""

# System Imports
import asyncio
import contextlib
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import ClassVar

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.clock import FakeClock
from support.databases import PLUGINS
from support.engine import registry, settings
from support.runners import FakeRunner, FakeRunnerOptions, Sessions, Turn
from udl.automations.models import EventList
from udl.config import APISettings, DBConnectionConfig
from udl.core.service import UDLService
from udl.errors import DoesNotExist, NotAllowed
from udl.hosts.shell import HostShell
from udl.plugins.apps.base import AppContext, AppEvents, AppRecords
from udl.plugins.apps.orch import events as orch_events
from udl.plugins.apps.orch import reading as orch_reading
from udl.plugins.apps.orch.agents import SessionState
from udl.plugins.apps.orch.dispatcher import Dispatcher
from udl.plugins.apps.orch.models import QUEUED, NoteKind, OwnerKind, Principal
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    AgentSession,
    Feature,
    FeatureRecords,
    ModelOutageRecords,
    NoteRecords,
    Project,
    ProjectRecords,
    SessionRecords,
    Task,
    TaskRecords,
)
from udl.plugins.apps.orch.settings import OrchSettings
from udl.plugins.databases.base import DatabasePlugin
from udl.plugins.registry import APPS, RUNNERS, PluginRegistry
from udl.plugins.runners.base import (
    AgentEvent,
    RunnerLimited,
    SessionRef,
    SessionSpec,
    TextDelta,
    TurnEnded,
    TurnReason,
    sign_in_env_of,
)
from udl.plugins.runners.records import SignIn

SCRIPT: dict[str, list[Turn]] = {}
STORE: Sessions = Sessions()
SEEN: list[tuple[str, str]] = []
"""(sign-in folder, prompt) for every turn."""
PROMPTS: list[tuple[str, str]] = []
"""(sign-in name, prompt) for every turn."""
AGENT: str = "deepseek-b"
TASK: str = "F-1.1"


class SignInRunner(FakeRunner):
    """`FakeRunner`, scripted by the sign-in folder the shell was given, and able to hold
    several sign-ins."""

    name: ClassVar[str] = "fake"
    capabilities: ClassVar[frozenset[str]] = frozenset({"several_sign_ins"})
    sign_in_variable: ClassVar[str | None] = "FAKE_CONFIG_DIR"

    def __init__(self, options: FakeRunnerOptions, *, shell: HostShell, clock: FakeClock) -> None:
        super().__init__(options, shell=shell, clock=clock, store=STORE)

    async def start(self, spec: SessionSpec) -> SessionRef:
        env = sign_in_env_of(self._shell)
        folder = env.get("FAKE_CONFIG_DIR", "")
        SEEN.append((folder, "start"))
        return await super().start(spec)

    def send(self, session: SessionRef, prompt: str) -> AsyncIterator[AgentEvent]:
        env = sign_in_env_of(self._shell)
        folder = env.get("FAKE_CONFIG_DIR", "")
        name = folder.rsplit("/", 1)[-1] if folder else "Default"
        PROMPTS.append((name, prompt))
        return self._send(session, name)

    async def _send(self, session: SessionRef, name: str) -> AsyncIterator[AgentEvent]:
        STORE.turns += 1
        turns = SCRIPT.get(name)
        if turns:
            turn = turns.pop(0)
            async for event in turn(self, session):
                yield event
            return
        yield TextDelta(text=f"done on {name}")
        yield TurnEnded(reason=TurnReason.DONE, text=f"done on {name}")


def orch_registry(databases: Sequence[type[DatabasePlugin]] = ()) -> PluginRegistry:
    plugins = registry(databases=databases)
    plugins.register(APPS, Orch)
    plugins.register(RUNNERS, SignInRunner)
    return plugins


async def fake_prepare(task: Task, agent: Agent) -> Task:
    return task.model_copy(
        update={"worktree": f"/work/{task.key}", "branch": f"feat/{task.key}-{task.title}"}
    )


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    SCRIPT.clear()
    STORE.specs.clear()
    STORE.stopped.clear()
    STORE.turns = 0
    PROMPTS.clear()
    SEEN.clear()
    yield
    SCRIPT.clear()
    STORE.specs.clear()
    STORE.stopped.clear()
    STORE.turns = 0
    PROMPTS.clear()
    SEEN.clear()


@pytest.fixture
async def service(tmp_path: Path) -> AsyncGenerator[UDLService]:
    running = UDLService(
        settings(
            tmp_path,
            api=APISettings(api_key=SecretStr("test-key")),
            connections=[
                DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
            ],
        ),
        registry=orch_registry(databases=[PLUGINS["memory"]]),
    )
    async with running:
        records = AppRecords(running.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await FeatureRecords(records).save_feature(Feature(project="udl", key="F-1", title="It"))
        root = tmp_path / ".local/share/udl/sign-ins/fake"
        (root / "One").mkdir(parents=True, exist_ok=True)
        (root / "Two").mkdir(parents=True, exist_ok=True)
        await records.save(
            SignIn(machine="local", harness="fake", name="One", folder=str(root / "One"))
        )
        await records.save(
            SignIn(machine="local", harness="fake", name="Two", folder=str(root / "Two"))
        )
        await AgentRecords(records).save_agent(
            Agent(
                name=AGENT,
                title=AGENT,
                runner="fake",
                host="local",
                model="one",
                brief="Build it.",
                sign_ins=["One", "Two"],
            )
        )
        tasks = TaskRecords(records)
        task = Task(project="udl", feature="F-1", key=TASK, title="It", assignee=AGENT)
        await tasks.save_task(task)
        await tasks.move(task, QUEUED, by=Principal(kind="system", role="assign"))
        yield running


async def make_dispatcher(service: UDLService, clock: FakeClock) -> Dispatcher:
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
    return Dispatcher(
        ctx,
        harnesses=app.harnesses,
        prepare=fake_prepare,
        tick=timedelta(seconds=30),
    )


async def run_ticks(
    service: UDLService,
    clock: FakeClock,
    *,
    ticks: int = 4,
    step: timedelta = timedelta(seconds=31),
) -> None:
    found = await make_dispatcher(service, clock)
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


def done_turn(text: str = "did it") -> Turn:
    async def turn(_: FakeRunner, __: SessionRef) -> AsyncIterator[AgentEvent]:
        yield TextDelta(text=text)
        yield TurnEnded(reason=TurnReason.DONE, text=text)

    return turn


async def sessions_of(service: UDLService) -> list[AgentSession]:
    found = await SessionRecords(AppRecords(service.db)).sessions(AGENT)
    return sorted(found, key=lambda one: one.created_at)


async def test_a_limit_switches_to_the_next_sign_in_on_a_new_session(
    service: UDLService,
) -> None:
    clock = FakeClock()
    until = clock.now() + timedelta(hours=2)
    SCRIPT["One"] = [limit_turn(until, text="I was working on F-1.1.")]
    SCRIPT["Two"] = [done_turn("continued on Two")]

    await run_ticks(service, clock, ticks=6)

    sessions = await sessions_of(service)
    assert [one.sign_in for one in sessions] == ["One", "Two"]
    assert sessions[0].state is SessionState.ENDED
    assert sessions[1].switched_from_sign_in == "One"
    second_prompts = [prompt for name, prompt in PROMPTS if name == "Two"]
    assert second_prompts
    assert "I was working on F-1.1." in second_prompts[0]
    assert "out of quota" not in second_prompts[0]
    published = await service.call(
        "list_events", {"type": orch_events.SIGN_IN_SWITCHED.name, "limit": 20}
    )
    assert isinstance(published, EventList)
    assert published.events


async def test_both_out_waits_for_the_earlier_time_then_carries_on(
    service: UDLService,
) -> None:
    clock = FakeClock()
    SCRIPT["One"] = [limit_turn(clock.now() + timedelta(hours=2))]
    SCRIPT["Two"] = [limit_turn(clock.now() + timedelta(hours=1)), done_turn("Two is back")]

    await run_ticks(service, clock, ticks=6)
    sessions = await sessions_of(service)
    assert [one.sign_in for one in sessions] == ["One", "Two"]
    assert sessions[1].state is SessionState.LIMITED
    assert sessions[1].limited_until is not None
    before = len(PROMPTS)
    await run_ticks(service, clock, ticks=1, step=timedelta(minutes=1))
    assert len(PROMPTS) == before
    await run_ticks(service, clock, ticks=3, step=timedelta(minutes=25))
    assert len(PROMPTS) > before
    assert all(name == "Two" for name, _ in PROMPTS[before:])


async def _outage_then_limit(service: UDLService, model_until: datetime, limit: datetime) -> Turn:
    async def turn(_: FakeRunner, __: SessionRef) -> AsyncIterator[AgentEvent]:
        await ModelOutageRecords(AppRecords(service.db)).record(
            AGENT,
            "one",
            until=model_until,
            why="model out",
            since=model_until - timedelta(hours=1),
        )
        yield TextDelta(text="working")
        yield RunnerLimited(until=limit, message="out of quota")
        yield TurnEnded(reason=TurnReason.LIMITED, text="out of quota")

    return turn


async def test_a_model_back_before_the_sign_ins_sets_the_wait(service: UDLService) -> None:
    clock = FakeClock()
    now = clock.now()
    SCRIPT["One"] = [
        await _outage_then_limit(service, now + timedelta(minutes=5), now + timedelta(hours=2))
    ]
    SCRIPT["Two"] = [limit_turn(now + timedelta(hours=1))]
    await run_ticks(service, clock, ticks=6)
    sessions = await sessions_of(service)
    assert sessions[-1].state is SessionState.LIMITED
    assert sessions[-1].limited_until is not None
    assert sessions[-1].limited_until < now + timedelta(minutes=10)


async def test_the_next_task_goes_back_to_the_first_sign_in(service: UDLService) -> None:
    clock = FakeClock()
    until = clock.now() + timedelta(hours=2)
    SCRIPT["One"] = [limit_turn(until)]
    SCRIPT["Two"] = [done_turn("finished task one"), done_turn("finished task two")]

    await run_ticks(service, clock, ticks=4)
    sessions = await sessions_of(service)
    assert [one.sign_in for one in sessions] == ["One", "Two"]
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
    assert sessions[-1].sign_in == "One"
    assert sessions[-1].task == "F-1.2"


async def test_removing_a_sign_in_updates_agents_and_skips_the_gone_one(
    service: UDLService,
) -> None:
    from udl.plugins.apps.orch.sign_ins import next_sign_in, sign_in_for_new
    from udl.plugins.runners.manage import RemoveSignInRequest

    clock = FakeClock()
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    records = AppRecords(service.db)
    agent = await AgentRecords(records).agent(AGENT)
    assert agent is not None
    await app.harnesses.remove_sign_in(
        RemoveSignInRequest(host="local", runner="fake", name="One", force=True)
    )
    agent = await AgentRecords(records).agent(AGENT)
    assert agent is not None
    assert agent.sign_ins == ["Two"]
    await app.harnesses.remove_sign_in(
        RemoveSignInRequest(host="local", runner="fake", name="Two", force=True)
    )
    agent = await AgentRecords(records).agent(AGENT)
    assert agent is not None
    assert agent.sign_ins == ["Two"]  # (the last one stays named: empty means Default)
    assert await sign_in_for_new(app.harnesses, clock, agent) == (None, None)
    assert await next_sign_in(app.harnesses, clock, agent, "Two") == (None, None)


async def test_the_dispatcher_says_once_that_the_sign_in_is_gone_and_starts_nothing(
    service: UDLService,
) -> None:
    from udl.plugins.runners.manage import RemoveSignInRequest

    clock = FakeClock()
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    await app.harnesses.remove_sign_in(
        RemoveSignInRequest(host="local", runner="fake", name="One", force=True)
    )
    await app.harnesses.remove_sign_in(
        RemoveSignInRequest(host="local", runner="fake", name="Two", force=True)
    )
    await run_ticks(service, clock, ticks=4)
    assert await sessions_of(service) == []
    records = AppRecords(service.db)
    task = await TaskRecords(records).task("udl", TASK)
    assert task is not None
    notes = [
        one
        for one in await NoteRecords(records).for_owner(OwnerKind.TASK, task.id)
        if one.note_kind is NoteKind.SYSTEM and "was removed; choose another" in one.text
    ]
    assert len(notes) == 1


async def test_a_sign_in_removed_between_choosing_and_starting_starts_nothing(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.apps.orch import dispatcher as dispatcher_module
    from udl.plugins.runners.manage import RemoveSignInRequest

    clock = FakeClock()
    found = await make_dispatcher(service, clock)
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    records = AppRecords(service.db)
    agent = await AgentRecords(records).agent(AGENT)
    task = await TaskRecords(records).task("udl", TASK)
    assert agent is not None
    assert task is not None

    async def choose_then_gone(*_args: object, **_kwargs: object) -> tuple[str | None, None]:
        await app.harnesses.remove_sign_in(
            RemoveSignInRequest(host="local", runner="fake", name="Two", force=True)
        )
        return "Two", None

    monkeypatch.setattr(dispatcher_module, "sign_in_for_new", choose_then_gone)
    made = await found._session_for(agent, task)  # pyright: ignore[reportPrivateUsage]
    assert made is None
    assert await sessions_of(service) == []
    notes = [
        one
        for one in await NoteRecords(records).for_owner(OwnerKind.TASK, task.id)
        if one.note_kind is NoteKind.SYSTEM and "was removed; choose another" in one.text
    ]
    assert len(notes) == 1


async def test_a_sign_in_removed_while_in_use_is_refused_with_a_sentence(
    service: UDLService,
) -> None:
    clock = FakeClock()
    SCRIPT["One"] = [done_turn("first")]
    await run_ticks(service, clock, ticks=1)
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    from udl.plugins.runners.manage import RemoveSignInRequest

    with pytest.raises(NotAllowed, match="is used by"):
        await app.harnesses.remove_sign_in(
            RemoveSignInRequest(host="local", runner="fake", name="One")
        )
    with pytest.raises(DoesNotExist, match="There is no sign-in"):
        await app.harnesses.sign_in_record("local", "fake", "Gone")


async def test_a_session_whose_sign_in_right_was_taken_away_gets_one_note_and_stands_still(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    records = AppRecords(service.db)
    agent = await AgentRecords(records).agent(AGENT)
    task = await TaskRecords(records).task("udl", TASK)
    assert agent is not None
    assert task is not None
    session = AgentSession(
        agent=AGENT,
        project="udl",
        task=TASK,
        ref=SessionRef(runner="fake", id="s-one", cwd="/work", host="local"),
        state=SessionState.RUNNING,
        sign_in="One",
    )
    await SessionRecords(records).save_session(session)
    allowed = False

    async def may_use(*_args: object, **_kwargs: object) -> bool:
        return allowed

    monkeypatch.setattr(orch_reading, "may_use_sign_in", may_use)
    dispatcher = await make_dispatcher(service, clock)
    with pytest.raises(NotAllowed, match="may not use the sign-in"):
        await dispatcher.check_session_sign_in(agent, session, task)
    with pytest.raises(NotAllowed, match="may not use the sign-in"):
        await dispatcher.check_session_sign_in(agent, session, task)
    notes = await NoteRecords(records).for_owner(OwnerKind.TASK, task.id)
    said = [one for one in notes if one.note_kind is NoteKind.SYSTEM and "may not use" in one.text]
    assert len(said) == 1
    before = len(PROMPTS)
    await run_ticks(service, clock, ticks=3)
    assert len(PROMPTS) == before
    allowed = True
    await run_ticks(service, clock, ticks=3)
    assert len(PROMPTS) > before
