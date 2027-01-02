"""
-------------------------
- test_chat_models.py -
-------------------------

What a chat can be started with (45.66): the programs a person is signed in to with their
subscription on each machine, then the models of each AI service, for both chats alike.

They run through `service.call()`, as every interface calls the operation. The machines and the
services are fakes; what each of them says is the test's.
"""

# System Imports
import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import ClassVar

# Package Imports
import pytest

# Local Imports
from support.ai import FakeAI, FakeProviderOptions
from support.clock import FakeClock
from support.engine import registry, settings
from support.runners import FakeRunner
from udl.core.service import UDLService
from udl.db.records import RecordQuery
from udl.errors import NotAllowed, PluginFailed
from udl.hosts.models import SetHostRequest
from udl.hosts.shell import Host, HostTransport
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.ai.base import AIProviderConnection, ModelInfo, ProviderOptions
from udl.plugins.apps.orch import chat_models
from udl.plugins.apps.orch.chat_models import ChatModelGroup, ChatModelKind, ChatModelList
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.registry import AI, APPS, RUNNERS
from udl.plugins.runners.base import RunnerHealth, RunnerModel


@dataclass
class World:
    """What the machines and the services say, and what they were asked."""

    health: dict[tuple[str, str], RunnerHealth] = field(
        default_factory=dict[tuple[str, str], RunnerHealth]
    )
    """What each (host, program) says about itself (a missing one isn't installed)."""
    off: dict[str, Exception | None] = field(default_factory=dict[str, Exception | None])
    """The hosts that are off: what reaching one raises (None: it never answers)."""
    models: dict[str, list[str] | Exception | None] = field(
        default_factory=dict[str, list[str] | Exception | None]
    )
    """Each connection's models, by its url (None: it never answers)."""
    asked: list[str] = field(default_factory=list[str])
    """Everything that was asked, in order."""


WORLD = World()


class Program(FakeRunner):
    """A program whose health is the test's."""

    async def health(self) -> RunnerHealth:
        host = self.shell.host.name
        WORLD.asked.append(f"{self.name}@{host}")
        return WORLD.health.get((host, self.name), RunnerHealth(installed=False))

    async def models(self) -> list[RunnerModel]:
        return [RunnerModel(id=f"{self.name}-large", name="large")]


class Plan(Program):
    """A program with a subscription."""

    name: ClassVar[str] = "plan"
    title: ClassVar[str] = "Plan Code"
    subscription: ClassVar[bool] = True


class Tool(Program):
    """A program without one, and without a title."""

    name: ClassVar[str] = "tool"


class OtherCodex(Program):
    """A program somebody put in Codex's place, with settings of its own."""

    name: ClassVar[str] = "codex"


class Shop(FakeAI):
    """A service with models, each used through the internet."""

    name = "shop"
    title = "The Shop"

    async def models(self) -> list[ModelInfo]:
        url = self.options.url or ""
        WORLD.asked.append(url)
        found = WORLD.models[url]
        if found is None:
            await asyncio.Event().wait()
        if isinstance(found, Exception):
            raise found
        return [ModelInfo(name=one) for one in found or []]

    @classmethod
    def local_for(cls, options: ProviderOptions) -> bool:
        return False


class Home(Shop):
    """A service on this machine."""

    name = "home"
    title = "At home"

    @classmethod
    def local_for(cls, options: ProviderOptions) -> bool:
        return True


@pytest.fixture(autouse=True)
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    """Each test's own world, in which nobody waits long."""
    fresh = World()
    monkeypatch.setitem(globals(), "WORLD", fresh)
    monkeypatch.setattr(chat_models, "PROGRAM_WITHIN", 0.3)
    monkeypatch.setattr(chat_models, "SERVICE_WITHIN", 0.3)
    return fresh


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
async def service(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[UDLService]:
    plugins = registry()
    for runner in (Plan, Tool):
        plugins.register(RUNNERS, runner)
    for provider in (Shop, Home):
        plugins.register(AI, provider)
    plugins.register(APPS, Orch)
    async with UDLService(settings(tmp_path), registry=plugins, clock=clock) as running:

        async def reach(_self: object, host: Host) -> None:
            WORLD.asked.append(f"reach {host.name}")
            if host.name in WORLD.off:
                why = WORLD.off[host.name]
                if why is not None:
                    raise why
                await asyncio.Event().wait()

        monkeypatch.setattr(chat_models.ChatModels, "_reach", reach)
        app = await running.apps.get("orch")
        assert isinstance(app, Orch)
        monkeypatch.setattr(
            app, "settings", app.settings.model_copy(update={"hub_url": "https://udl.example"})
        )
        yield running


async def a_host(service: UDLService, name: str) -> None:
    await service.hosts.set(
        SetHostRequest(
            host=Host(
                name=name, transport=HostTransport.SSH, ssh=f"{name}.example", work_dir="/work"
            )
        )
    )


async def a_service(
    service: UDLService, name: str, models: list[str] | Exception | None, plugin: str = "shop"
) -> None:
    """A connection called `name` to an AI service that has `models`."""
    url = f"http://{name}.example"
    WORLD.models[url] = models
    await service.db.upsert_record(
        AIProviderConnection(
            name=name,
            plugin=plugin,
            options=FakeProviderOptions(url=url).model_dump(mode="json", exclude_none=True),
        )
    )


@asynccontextmanager
async def asking(principal: Principal) -> AsyncGenerator[None]:
    token = current_principal.set(principal)
    try:
        yield
    finally:
        current_principal.reset(token)


async def listed(service: UDLService, **request: object) -> ChatModelList:
    return ChatModelList.model_validate(await service.call("orch_list_chat_models", dict(request)))


def rows(group: ChatModelGroup) -> list[tuple[str, str]]:
    """A group's rows: the name a person reads, and the model it starts."""
    return [(one.name, one.model) for one in group.choices]


SIGNED_IN = RunnerHealth(installed=True, signed_in=True, plan="max")


async def test_subscriptions_stand_first_then_the_services_then_other_programs(
    service: UDLService, world: World
) -> None:
    await a_host(service, "elsewhere")
    await a_service(service, "main", ["a/one", "b/two:free"])
    await a_service(service, "desk", ["llama"], plugin="home")
    world.health[("elsewhere", "plan")] = SIGNED_IN
    world.health[("local", "tool")] = RunnerHealth(installed=True)

    found = await listed(service)

    assert [(one.kind, one.title, one.host, one.plan) for one in found.groups] == [
        (ChatModelKind.SUBSCRIPTION, "Plan Code", "elsewhere", "max"),
        (ChatModelKind.SERVICE, "At home", None, None),
        (ChatModelKind.SERVICE, "The Shop", None, None),
        (ChatModelKind.PROGRAM, "tool", "local", None),
    ]
    assert found.problems == []
    plan, home, shop, tool = found.groups
    assert rows(plan) == [("Plan Code's own choice", ""), ("large", "plan-large")]
    assert rows(tool) == [("tool's own choice", ""), ("large", "tool-large")]
    assert all(one.ready for one in found.groups)
    assert [one.costs_money for one in plan.choices] == [False, False]
    assert [one.costs_money for one in tool.choices] == [None, None]
    assert [(one.model, one.costs_money) for one in home.choices] == [("llama", False)]
    assert [(one.model, one.costs_money) for one in shop.choices] == [
        ("a/one", True),
        ("b/two:free", False),
    ]


async def test_a_program_that_is_not_installed_is_left_out(
    service: UDLService, world: World
) -> None:
    assert (await listed(service)) == ChatModelList()
    assert world.asked == ["plan@local", "tool@local"]


async def test_a_program_in_codex_s_place_gives_its_own_models(
    service: UDLService, world: World
) -> None:
    service.registry.register(RUNNERS, OtherCodex)
    world.health[("local", "codex")] = RunnerHealth(installed=True, signed_in=True)

    (only,) = (await listed(service)).groups

    assert [model for _, model in rows(only)] == ["", "codex-large"]


async def test_one_that_is_not_signed_in_says_so_and_cannot_be_chosen(
    service: UDLService, world: World
) -> None:
    world.health[("local", "plan")] = RunnerHealth(installed=True)

    (group,) = (await listed(service)).groups

    assert (group.ready, group.sign_in) == (False, True)
    assert group.problem == "You aren't signed in to Plan Code on udl's own machine."
    assert group.choices == []


async def test_a_key_instead_of_a_subscription_costs_per_use(
    service: UDLService, world: World
) -> None:
    world.health[("local", "plan")] = RunnerHealth(
        installed=True, signed_in=True, plan="an api key"
    )

    (group,) = (await listed(service)).groups

    assert {one.costs_money for one in group.choices} == {True}


async def test_a_model_of_two_connections_is_one_row_through_the_first_by_name(
    service: UDLService,
) -> None:
    await a_service(service, "second", ["a/one", "c/three"])
    await a_service(service, "first", ["b/two", "a/one"])

    (group,) = (await listed(service)).groups

    assert [(one.model, one.providers) for one in group.choices] == [
        ("a/one", ["first", "second"]),
        ("b/two", ["first"]),
        ("c/three", ["second"]),
    ]


async def test_what_is_off_or_slow_is_named_and_holds_up_nothing(
    service: UDLService, world: World
) -> None:
    for name in ("down", "silent", "up"):
        await a_host(service, name)
        world.health[(name, "plan")] = SIGNED_IN
    world.off = {"down": PluginFailed("no route to host"), "silent": None}
    await a_service(service, "broken", PluginFailed("it refused the key"))
    await a_service(service, "slow", None)
    await a_service(service, "works", ["a/one"])

    found = await asyncio.wait_for(listed(service), 2)

    assert [(one.title, one.host) for one in found.groups] == [
        ("Plan Code", "up"),
        ("The Shop", None),
    ]
    assert found.problems == [
        "down: no route to host",
        "silent didn't answer within 0.3 seconds",
        "broken: it refused the key",
        "slow didn't answer within 0.3 seconds",
    ]


async def test_a_machine_that_is_off_is_not_waited_for_again_within_the_minute(
    service: UDLService, world: World, clock: FakeClock
) -> None:
    await a_host(service, "laptop")
    world.health[("laptop", "plan")] = SIGNED_IN
    world.off = {"laptop": None}
    assert (await listed(service)).problems == ["laptop didn't answer within 0.3 seconds"]

    world.off = {}
    world.asked.clear()
    assert (await listed(service)).problems == ["laptop didn't answer within 0.3 seconds"]
    assert world.asked == []

    assert [one.host for one in (await listed(service, again=True)).groups] == ["laptop"]


async def test_a_program_gets_one_limit_for_all_it_is_asked(
    service: UDLService, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slowly(self: Program) -> RunnerHealth:
        await asyncio.sleep(0.2)
        return SIGNED_IN

    async def never(self: Program) -> list[RunnerModel]:
        await asyncio.sleep(0.2)
        return [RunnerModel(id="late", name="late")]

    monkeypatch.setattr(Plan, "health", slowly)
    monkeypatch.setattr(Plan, "models", never)

    (only,) = (await listed(service)).groups

    assert [model for _, model in rows(only)] == [""]


async def test_a_service_that_hangs_on_where_it_runs_is_named_too(
    service: UDLService, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never(_name: str) -> bool:
        await asyncio.Event().wait()
        return False

    await a_service(service, "main", ["a/one"])
    monkeypatch.setattr(service.ai, "local_for", never)

    found = await asyncio.wait_for(listed(service), 2)

    assert found.problems == ["main didn't answer within 0.3 seconds"]


async def test_another_machine_needs_udl_s_address(
    service: UDLService, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    monkeypatch.setattr(app, "settings", app.settings.model_copy(update={"hub_url": None}))
    await a_host(service, "elsewhere")
    for host in ("local", "elsewhere"):
        world.health[(host, "plan")] = SIGNED_IN

    here, there = (await listed(service)).groups

    assert here.ready
    assert (there.ready, there.sign_in, there.choices) == (False, False, [])
    assert "hub_url" in there.problem


async def test_the_answers_are_kept_a_while_and_asked_again_when_told_to(
    service: UDLService, world: World, clock: FakeClock
) -> None:
    world.health[("local", "plan")] = SIGNED_IN
    await a_service(service, "main", ["a/one"])
    asked = ["http://main.example", "plan@local", "tool@local"]

    first = await listed(service)
    assert await listed(service) == first
    assert sorted(world.asked) == asked

    await clock.advance(timedelta(seconds=61))
    await listed(service)
    assert sorted(world.asked) == sorted([*asked, "plan@local", "tool@local"])

    world.asked.clear()
    await listed(service, again=True)
    assert sorted(world.asked) == asked


async def test_somebody_who_just_signed_in_sees_it_at_once(
    service: UDLService, world: World
) -> None:
    world.health[("local", "plan")] = RunnerHealth(installed=True)
    await listed(service)
    world.health[("local", "plan")] = SIGNED_IN

    (group,) = (await listed(service)).groups

    assert group.ready


async def test_two_who_ask_at_once_wait_for_one_answer(service: UDLService, world: World) -> None:
    await a_service(service, "main", ["a/one"])

    first, second = await asyncio.gather(listed(service), listed(service))

    assert first == second
    assert world.asked.count("http://main.example") == 1


async def test_a_connection_that_changed_is_asked_again(service: UDLService, world: World) -> None:
    await a_service(service, "main", ["a/one"])
    await listed(service)
    (connection,) = await service.db.list_records(AIProviderConnection, RecordQuery())
    world.models["http://other.example"] = ["z/last"]
    await service.db.upsert_record(
        connection.model_copy(update={"options": {"url": "http://other.example"}})
    )

    (group,) = (await listed(service)).groups

    assert rows(group) == [("z/last", "z/last")]


async def test_only_who_may_start_a_chat_gets_the_list(service: UDLService) -> None:
    async with asking(Principal(kind=PrincipalKind.AGENT, name="deepseek-a", role="implementer")):
        with pytest.raises(NotAllowed):
            await listed(service)
