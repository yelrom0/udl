"""
------------------
- chat_models.py -
------------------

What a chat can be started with (45.66), for the side panel's chat and the comment box's alike:
the programs a person is signed in to with their subscription on each machine (Claude Code,
Codex), then the models of each AI service udl is connected to (OpenRouter), then the other
programs.

Every machine and every service is asked at the same time, and nobody waits longer than ten
seconds: one that is off or slow is named with its reason, and the rest can be chosen. What they
said is kept for a short while, since a service has hundreds of models and a machine is asked over
SSH.
"""

# System Imports
import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final
from weakref import WeakValueDictionary

# Package Imports
from pydantic import BaseModel, ConfigDict, Field, ValidationError

# Local Imports
from udl.clock import Clock
from udl.db.records import RecordQuery
from udl.errors import PluginError, SecretStoreError, UDLError
from udl.hosts.shell import LOCAL, Host
from udl.plugins.ai.base import AIProviderConnection
from udl.plugins.ai.models import ListAIModelsRequest
from udl.plugins.apps.orch.codex_chat import CodexChat, CodexQuestion
from udl.plugins.apps.orch.fallback import is_free
from udl.plugins.registry import AI
from udl.plugins.runners.base import AnAgentRunner, RunnerModel, RunnerOptions
from udl.plugins.runners.codex import CodexOptions
from udl.plugins.runners.manage import Harnesses

if TYPE_CHECKING:
    from udl.core.service import UDLService

log = logging.getLogger(__name__)

__all__ = [
    "ChatChoice",
    "ChatModelGroup",
    "ChatModelKind",
    "ChatModelList",
    "ChatModels",
    "ListChatModelsRequest",
]

PROGRAM_WITHIN: float = 5.0
"""How many seconds a machine gets to answer, and then each program on it for all it is asked: a
person is waiting."""
SERVICE_WITHIN: float = 10.0
"""How many seconds an AI service gets for its models and where they run."""
_PROGRAMS_KEPT: Final = timedelta(minutes=1)
"""How long what a machine said is kept: somebody signs in, or installs a program, now and then."""
_SERVICES_KEPT: Final = timedelta(minutes=10)
"""How long an AI service's models are kept: it gains one every few days."""

_ASK_FAILED = (UDLError, PluginError, SecretStoreError, ValidationError, OSError, TimeoutError)
"""What asking a machine or a service can fail with: it becomes a line in the list's problems."""


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)


class ListChatModelsRequest(_Model):
    """What a chat can be started with."""

    again: bool = False
    """Ask every machine and service now, instead of taking what they said a moment ago."""


class ChatModelKind(StrEnum):
    """What a group of the list is."""

    SUBSCRIPTION = "subscription"
    """A program the person is signed in to with their own plan."""
    SERVICE = "service"
    """An AI service udl is connected to."""
    PROGRAM = "program"
    """Another program on one of the machines."""


class ChatChoice(_Model):
    """One thing a chat can be started with."""

    name: str
    """What a person reads."""
    model: str = ""
    """The model (empty: the program's own choice)."""
    providers: list[str] = Field(default_factory=list[str])
    """The connections that have it, by name; a chat uses the first unless another is chosen
    (empty for a program)."""
    costs_money: bool | None = None
    """Whether each use costs money; None when udl cannot tell."""


class ChatModelGroup(_Model):
    """A program on a machine, or an AI service, with what it can answer with."""

    kind: ChatModelKind
    """What it is."""
    title: str
    """What a person calls it (Claude Code, OpenRouter)."""
    runner: str | None = None
    """The program, when it is one."""
    host: str | None = None
    """The machine the program is on."""
    plan: str | None = None
    """The plan it is signed in with, when it says."""
    ready: bool = True
    """Whether a chat can be started with it now."""
    sign_in: bool = False
    """Whether signing in is what it waits for."""
    problem: str = ""
    """Why it isn't ready, in a sentence."""
    choices: list[ChatChoice] = Field(default_factory=list[ChatChoice])
    """What can be chosen (empty while it isn't ready)."""


class ChatModelList(_Model):
    """What a chat can be started with: subscriptions first, then the AI services, then the other
    programs."""

    groups: list[ChatModelGroup] = Field(default_factory=list[ChatModelGroup])
    """The programs and the services."""
    problems: list[str] = Field(default_factory=list[str])
    """The machines and services that did not answer, each with its reason."""


@dataclass(frozen=True, slots=True)
class _Said[T]:
    """What one machine or service said: an answer, or why there is none."""

    answer: T | None = None
    problems: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Service:
    """What an AI service said."""

    models: tuple[str, ...]
    local: bool | None


class _Kept[T]:
    """What was said lately, by who said it. Those who ask at once wait for one answer."""

    def __init__(self, clock: Clock, age: timedelta) -> None:
        self._clock = clock
        self._age = age
        self._said: dict[str, tuple[datetime, T]] = {}
        # (A lock lives as long as somebody waits for it.)
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    async def read(
        self, key: str, ask: Callable[[], Awaitable[T]], *, again: bool, keep: Callable[[T], bool]
    ) -> T:
        """What `key` said at most `age` ago, or else what it says now (always, with `again`)."""
        asked_at = self._clock.now()
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            found = self._said.get(key)
            if found is not None:
                at, said = found
                # (`again` takes only an answer that began after it was asked for.)
                if at > asked_at or (not again and asked_at - at <= self._age):
                    return said
            at, said = self._clock.now(), await ask()
            if keep(said):
                self._said[key] = (at, said)
            else:
                self._said.pop(key, None)
            return said


class ChatModels:
    """What a chat can be started with, asked of every machine and service and kept a while."""

    def __init__(
        self,
        *,
        service: UDLService,
        harnesses: Harnesses,
        clock: Clock,
        hub_url: Callable[[], str | None],
    ) -> None:
        self._service = service
        self._harnesses = harnesses
        self._hub_url = hub_url
        """Where a program on another machine reaches udl (`[apps.orch] hub_url`, as it is now)."""
        self._programs: _Kept[_Said[list[ChatModelGroup]]] = _Kept(clock, _PROGRAMS_KEPT)
        self._services: _Kept[_Said[_Service]] = _Kept(clock, _SERVICES_KEPT)

    async def all(self, request: ListChatModelsRequest) -> ChatModelList:
        """Everything a chat can be started with, each machine and service asked side by side."""
        (programs, machine_problems), (services, service_problems) = await asyncio.gather(
            self._on_machines(again=request.again), self._from_services(again=request.again)
        )
        return ChatModelList(
            groups=[
                *(one for one in programs if one.kind is ChatModelKind.SUBSCRIPTION),
                *services,
                *(one for one in programs if one.kind is ChatModelKind.PROGRAM),
            ],
            problems=[*machine_problems, *service_problems],
        )

    # -- the machines --------------------------------------------------------------------------

    async def _on_machines(self, *, again: bool) -> tuple[list[ChatModelGroup], list[str]]:
        """The programs on every machine that is in use, by program and then by machine."""
        await self._service.hosts.get(LOCAL)  # (makes it, the first time)
        hosts = [one for one in await self._service.hosts.all() if one.enabled]

        async def asked(host: Host) -> _Said[list[ChatModelGroup]]:
            return await self._programs.read(
                f"{host.name} {host.updated_at.isoformat()} {self._hub_url() or ''}",
                lambda: self._on(host),
                again=again,
                # (Somebody who isn't signed in is about to be, and then looks here. A machine that
                # is off is kept too, or everybody who opens the list would wait for it again:
                # "Look again" asks it at once.)
                keep=lambda said: not any(one.sign_in for one in said.answer or ()),
            )

        said = await asyncio.gather(*(asked(host) for host in hosts))
        groups = [group for one in said for group in one.answer or ()]
        order = self._harnesses.names
        groups.sort(key=lambda group: order.index(group.runner or ""))  # (the machines in order)
        return groups, [problem for one in said for problem in one.problems]

    async def _reach(self, host: Host) -> None:
        """Whether `host` answers at all. Raises what it failed with."""
        await self._service.hosts.shell_of(host).run(["true"])

    async def _on(self, host: Host) -> _Said[list[ChatModelGroup]]:
        """The programs on `host`. A machine that is off says so once, not for each program."""
        if host.name != LOCAL:
            try:
                await asyncio.wait_for(self._reach(host), PROGRAM_WITHIN)
            except _ASK_FAILED as failure:
                return _Said(problems=(_why(host.name, failure, PROGRAM_WITHIN),))
        said = await asyncio.gather(
            *(self._program(host.name, name) for name in self._harnesses.names)
        )
        return _Said(
            answer=[one.answer for one in said if one.answer is not None],
            problems=tuple(problem for one in said for problem in one.problems),
        )

    async def _program(self, host: str, name: str) -> _Said[ChatModelGroup]:
        """The program called `name` on `host` (nothing when it isn't installed there)."""
        try:
            runner = await self._harnesses.runner(host, name)
        except _ASK_FAILED as failure:
            # (Its settings don't fit it: that is the settings page's to say, not a chat's.)
            log.info("%s on %s cannot be made for a chat: %s", name, host, failure)
            return _Said()
        title = runner.title or name
        until = asyncio.get_running_loop().time() + PROGRAM_WITHIN
        try:
            async with asyncio.timeout_at(until):
                health = await runner.account()
        except _ASK_FAILED as failure:
            return _Said(problems=(_why(f"{title} on {host}", failure, PROGRAM_WITHIN),))
        if not health.installed:
            return _Said()
        group = ChatModelGroup(
            kind=ChatModelKind.SUBSCRIPTION if runner.subscription else ChatModelKind.PROGRAM,
            title=title,
            runner=name,
            host=host,
            plan=health.plan,
        )
        where = "udl's own machine" if host == LOCAL else host
        if runner.subscription and not health.signed_in:
            return _Said(
                group.model_copy(
                    update={
                        "ready": False,
                        "sign_in": True,
                        "problem": f"You aren't signed in to {title} on {where}.",
                    }
                )
            )
        if host != LOCAL and not self._hub_url():
            return _Said(
                group.model_copy(
                    update={
                        "ready": False,
                        "problem": f"{host} can't reach udl: set `hub_url` under [apps.orch] to "
                        "udl's address, as that machine reaches it.",
                    }
                )
            )
        # (A plan is paid once; a key, or a program udl can't read a plan of, may cost per use.)
        costs = ("key" in (health.plan or "").lower()) if runner.subscription else None
        return _Said(
            group.model_copy(
                update={
                    "choices": [
                        ChatChoice(name=f"{title}'s own choice", costs_money=costs),
                        *(
                            ChatChoice(name=one.name or one.id, model=one.id, costs_money=costs)
                            for one in await self._models(runner, until)
                        ),
                    ]
                }
            )
        )

    async def _models(self, runner: AnAgentRunner, until: float) -> list[RunnerModel]:
        """The models `runner` can answer with, as far as it says them before `until` (none: its
        own choice is left). Codex gives the ones its account may use, which its settings don't
        know: until it does, theirs are shown."""
        known: list[RunnerModel] = []
        try:
            async with asyncio.timeout_at(until):
                known = await runner.models()
                options: RunnerOptions = runner.options
                # (By its settings, not its name: a plugin can put a program of its own there.)
                if isinstance(options, CodexOptions):
                    driver = CodexChat(
                        cli=options.cli, shell=runner.shell, ask=_nothing, within=_LISTING
                    )
                    return await driver.models() or known
        except _ASK_FAILED as failure:
            log.info("%s on %s: no models: %s", runner.name, runner.shell.host.name, failure)
        return known

    # -- the services --------------------------------------------------------------------------

    async def _from_services(self, *, again: bool) -> tuple[list[ChatModelGroup], list[str]]:
        """The models of every AI service, by its title: one that two connections have is one
        row, through the first of them by name."""
        found = await self._service.db.list_records(
            AIProviderConnection, RecordQuery(where={"enabled": True})
        )
        connections = sorted(found, key=lambda one: one.name)

        async def asked(connection: AIProviderConnection) -> _Said[_Service]:
            # (A connection that changed is another one: its key may reach other models.)
            settings = json.dumps(connection.options, sort_keys=True)
            return await self._services.read(
                f"{connection.name} {connection.plugin} {settings}",
                lambda: self._service_says(connection.name),
                again=again,
                keep=lambda said: said.answer is not None,
            )

        said = await asyncio.gather(*(asked(one) for one in connections))
        by_plugin: dict[str, dict[str, ChatChoice]] = {}
        for connection, one in zip(connections, said, strict=True):
            if one.answer is None:
                continue
            models = by_plugin.setdefault(connection.plugin, {})
            for name in one.answer.models:
                before = models.get(name)
                models[name] = (
                    ChatChoice(
                        name=name,
                        model=name,
                        providers=[connection.name],
                        costs_money=None
                        if one.answer.local is None
                        else not one.answer.local and not is_free(name),
                    )
                    if before is None
                    else before.model_copy(
                        update={"providers": [*before.providers, connection.name]}
                    )
                )
        groups = [
            ChatModelGroup(
                kind=ChatModelKind.SERVICE,
                title=self._service.registry.get(AI, plugin).title,
                choices=sorted(models.values(), key=lambda choice: choice.name.casefold()),
            )
            for plugin, models in by_plugin.items()
            if models
        ]
        groups.sort(key=lambda group: group.title.casefold())
        return groups, [problem for one in said for problem in one.problems]

    async def _service_says(self, name: str) -> _Said[_Service]:
        """The models of the connection called `name`, and whether they run on this machine."""
        ai = self._service.ai
        try:
            async with asyncio.timeout(SERVICE_WITHIN):
                listed = await ai.models(ListAIModelsRequest(provider=name))
                local = await ai.local_for(name)
        except _ASK_FAILED as failure:
            return _Said(problems=(_why(name, failure, SERVICE_WITHIN),))
        if listed.problems:
            return _Said(problems=tuple(listed.problems))
        return _Said(_Service(models=tuple(one.name for one in listed.models), local=local))


_LISTING: Final = timedelta(minutes=1)
"""How long the Codex server that lists the models may live."""


async def _nothing(_tool: str, _given: object, _call: str) -> CodexQuestion:
    """What a Codex that only lists its models may do: nothing."""
    return CodexQuestion(allowed=False)


def _why(what: str, failure: Exception, within: float) -> str:
    """Why `what` gave no answer, in a line."""
    if isinstance(failure, TimeoutError):
        return f"{what} didn't answer within {within:g} seconds"
    return f"{what}: {str(failure).strip() or 'it failed without saying why'}"
