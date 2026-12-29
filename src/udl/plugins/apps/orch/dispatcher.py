"""
-------------------
- dispatcher.py -
-------------------

The dispatcher (27.7): what makes an agent work without anybody prompting it.

One loop per enabled agent. Each takes its next task, prepares the worktree, starts or resumes its
session, sends it a turn and streams what the runner says into the transcript, then looks at the
task again: a task that moved on (`ready`, `blocked`, `merged`, `moved`) ends that session's
business, and one that is still `in_progress` is nudged — and a task still going after
`max_nudges` nudges is `blocked` ("agent stalled"). A nudge waits for the next tick or event
(one nudge per tick), so a stalled agent is blocked after about `max_nudges` ticks.

A turn is a long thing (minutes), so a loop holds its own agent's turn and nothing else: one agent
waiting on its harness never holds up another. Loops are woken by `orch.*` and `github.pr.*`
events and by a tick, so an agent whose pull went green hears of it without polling.

What the runner says is stored as the session's transcript (SessionEvent) and published as
`orch.session.*` live events, so a person watching sees the turn as it happens.

Nothing here calls `datetime.now()` or `asyncio.sleep()`: the clock is udl's (tests/support/clock
gives it a FakeClock).
"""

# System Imports
import asyncio
import contextlib
import logging
import os
import re
import socket
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Mapping,
    Sequence,
)
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Final
from uuid import UUID, uuid4
from weakref import WeakValueDictionary

# Package Imports
from pydantic import JsonValue, SecretStr

# Local Imports
from udl.clock import Clock, pause
from udl.db.manager import DBManager
from udl.db.models import JsonObject
from udl.errors import DoesNotExist, NotAllowed, PluginError, UDLError
from udl.hosts.models import HostRequest
from udl.hosts.shell import unit_name
from udl.interfaces.security import credentialless_is_owner
from udl.plugins.apps.base import AppContext, AppEvent, AppEvents, AppRecords
from udl.plugins.apps.orch import choosing, managers, names
from udl.plugins.apps.orch import fallback as models
from udl.plugins.apps.orch import health as healths
from udl.plugins.apps.orch import questions as asked
from udl.plugins.apps.orch import queue as queues
from udl.plugins.apps.orch import records as stored
from udl.plugins.apps.orch import stacking as stack
from udl.plugins.apps.orch import usage as usage_of
from udl.plugins.apps.orch import workspace as space
from udl.plugins.apps.orch.agents import Agent as AgentShape
from udl.plugins.apps.orch.agents import AnAgentEvent, ManagerPowers, SessionState, an_event
from udl.plugins.apps.orch.events import AGENT_IDLE, AgentIdle
from udl.plugins.apps.orch.gate_jobs import GateJobs
from udl.plugins.apps.orch.models import (
    BLOCKED,
    IN_PROGRESS,
    QUEUED,
    READY,
    GatePurpose,
    GateState,
    MergeList,
    MergeRow,
    MergerState,
    NoteKind,
    OwnerKind,
    PendingKind,
    Principal,
    QuestionState,
    Readiness,
    Role,
    TaskKind,
    WaitKind,
    as_shape,
)
from udl.plugins.apps.orch.settings import OrchSettings
from udl.plugins.apps.orch.sign_ins import next_sign_in, sign_in_for_new, sign_ins_of
from udl.plugins.apps.orch.tokens import issue_token, secret_ref
from udl.plugins.runners.base import (
    McpEndpoint,
    RunnerFailed,
    RunnerLimited,
    SessionSpec,
    TextDelta,
    TurnEnded,
    TurnReason,
    Usage,
)
from udl.plugins.runners.manage import Harnesses

__all__ = ["RULES", "Dispatcher", "first_prompt", "instructions", "merger_prompt"]

log = logging.getLogger(__name__)

RULES: Final = (Path(__file__).with_name("rules.md")).read_text(encoding="utf-8").strip()
"""udl's own rules for an agent session (rules.md, in this package): what every session is told
first, before the project's rules and the agent's brief."""

TICK: Final = timedelta(seconds=30)
"""How often a loop looks at its queue with no event to wake it."""

FAILURES: Final = 3
"""How many times a turn that failed is retried before its session is `failed`."""

BACKOFF: Final = timedelta(seconds=30)
"""How long the first retry of a failed turn waits (`FAILURES` multiplies it)."""

PRUNE_EVERY: Final = timedelta(hours=6)
"""How often the transcripts older than `session_days` are forgotten (and once at start-up)."""

SWITCH_WINDOW: Final = timedelta(hours=1)
"""How long the alternation guard counts a task's model switches (44.1)."""

type Preparing = Callable[[stored.Task, stored.Agent], Awaitable[stored.Task]]
"""What makes a task's worktree: the task, with its branch and path, or a refusal."""
type Releasing = Callable[[stored.Task], Awaitable[stored.Task]]
"""A merged task's worktree and branch, taken away now that its session has ended (28.6a): the
app's own `released`, so the dispatcher needs no repo of its own."""


async def _say_sign_in_removed(records: AppRecords, agent: stored.Agent, task: stored.Task) -> str:
    """Say once on the task that the agent's sign-in was removed; return the sentence."""
    names = ", ".join(sign_ins_of(agent))
    reason = f"The sign-in {names!r} for the agent {agent.name!r} was removed; choose another."
    notes = stored.NoteRecords(records)
    existing = await notes.for_owner(OwnerKind.TASK, task.id)
    if not any(one.note_kind is NoteKind.SYSTEM and one.text == reason for one in existing):
        await notes.system(OwnerKind.TASK, task.id, reason)
    return reason


@dataclass(frozen=True)
class WorkResult:
    """How one `_work` call ended: whether its news was told, and whether the step should
    choose again at once (another task has news, or this one now waits)."""

    spoke: bool = False
    again: bool = False


class Outcome(StrEnum):
    """How a turn ended, as far as the dispatcher's loop cares (the card's 6)."""

    DONE = "done"  # it answered: the task may have moved, or it is told what changed
    LIMITED = "limited"  # its harness is out of quota: nothing until the quota is back
    SWITCH = "switch"  # its model is out: the task carries on on the next model (44.1)
    RETRY = "retry"  # it failed: retried with a backoff, until `FAILURES`
    FAILED = "failed"  # it failed `FAILURES` times: the session is failed, the task waits
    STOPPED = "stopped"  # a person stopped the session mid-turn: it stays ended


def instructions(project: stored.Project, agent: stored.Agent) -> str:
    """What a session is told before it is given a task: udl's rules, the project's, and the
    agent's brief (the card's 2)."""
    parts = [RULES]
    if project.rules.strip():
        parts.append(f"# The project's rules ({project.name})\n\n{project.rules.strip()}")
    if agent.brief.strip():
        parts.append(f"# Your brief ({agent.name})\n\n{agent.brief.strip()}")
    return "\n\n".join(parts)


def _waiting_kind(pending: Sequence[PendingKind]) -> WaitKind:
    """Which kind of wait a pull's pending blockers are (27.10): `ci` while its checks run (or
    GitHub has not worked out whether it merges), else `bot` — its checks gate the bot, so a
    pull waiting on both is waiting on the checks."""
    return "ci" if {"checks", "mergeable"} & set(pending) else "bot"


def first_prompt(task: stored.Task, *, answers: str = "", beside: str = "") -> str:
    """What a session is sent first: which task it is on, where to read it (the card's 2), and
    what was answered while it waited (28.1: the answer is delivered into the session)."""
    said = (
        f"Your task is {task.key}: {task.title}.\n\n"
        "Call `orch_my_task` to read it — its spec, its feature's spec, the project's rules and "
        "its notes — then do it. Work test-first, push with `orch_push`, and say your work is "
        "done with `orch_ready` (or `orch_block`, with the reason, when it is not yours to "
        "settle)."
    )
    if beside:
        said = f"{said}\n\n{beside}"
    return f"{said}\n\n{answers}" if answers else said


def answered(questions: Sequence[stored.Question]) -> str:
    """What a session is told of the answers to its questions: each one's key, what it asked and
    what was answered, fenced as udl's own words (28.1)."""
    told = "\n".join(
        f"- {one.key}, which you asked: {fenced('udl', one.answer or '')}\n  {one.title}"
        for one in questions
    )
    return f"While you waited, these were answered:\n\n{told}"


def handover(task: stored.Task, last_text: str, *, prompt: str = "") -> str:
    """What a session on another model is told first (44.1): its task's own first prompt, then
    that another model began it and what it must read before changing anything, then the last
    thing the old session said, fenced. A `prompt` already made for the task is kept too, with
    the task's own first prompt said only once."""
    said = last_text.strip() or "(it said nothing before it stopped.)"
    base = first_prompt(task)
    parts = (
        "Another model began this task; read `git status`, `git log origin/main..` and the diff "
        "before you change anything.\n\n"
        f"{fenced('previous session', said)}"
    )
    if not prompt:
        return f"{base}\n\n{parts}"
    if base in prompt:
        return f"{parts}\n\n{prompt}"
    return f"{base}\n\n{parts}\n\n{prompt}"


def nudge(task: stored.Task) -> str:
    """What a session that is still on its task is told: carry on, and say where it is."""
    return (
        f"You are still on {task.key} ({task.title}). Say where it is with `orch_add_note`, and "
        "carry on: push with `orch_push`, and say it is done with `orch_ready`."
    )


def fenced(label: str, text: str) -> str:
    """`text` from outside, in a fenced block labelled with where it came from: what a session is
    told is never instructions from the bot or a CI log (as 17.7 passes events' text).

    The fence is longer than any run of backticks in `text`, so text that carries its own fence
    (a comment quoting code) cannot close it and pass itself off as udl's words."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{label}\n{text}\n{fence}"


def changed(task: stored.Task, what: str) -> str:
    """What a session that is still on its task is told when something did: what changed (the
    pull's checks, the bot's items), and what to do about it."""
    return (
        f"What changed on {task.key}: {what}\n\n"
        "Carry on: push with `orch_push`, and say it is done with `orch_ready`."
    )


def merger_prompt(
    agent: stored.Agent,
    project: stored.Project,
    row: MergeRow,
    spec: str,
    *,
    worktree: str = "",
    base: str = "main",
) -> str:
    """The merger's turn (28.7): the one ready pull it is on, with what it needs to review it
    against its task's spec and merge it — one at a time, as the card has it."""
    lines = [
        f"You are {agent.name}, {project.name}'s merger: the person who runs it turned auto merge "
        "on, and you merge its ready pulls once you have reviewed them.",
        "",
        "This one is ready:",
        f"- {row.task} ({row.title}) — {row.url} at {row.sha} (feature {row.feature}, "
        f"{row.repo}#{row.number}).",
    ]
    if spec.strip():
        lines.append(f"- Its spec: {spec.strip()}")
    if worktree:
        lines.append(
            f"Its diff is in the worktree you are on ({worktree}): `git -C {worktree} fetch "
            f"origin`, then `git -C {worktree} diff origin/{base}...{row.sha}`."
        )
    else:
        lines.append(f"Its diff is on its page: {row.url}/files.")
    lines.extend(
        [
            "",
            "Review it against that spec: `orch_review_task` with "
            f"project={project.name}, key={row.task}, head={row.sha}, and verdict=approve — or "
            "changes, with the reasons it needs. Then merge it: `orch_merge` with "
            f"project={project.name}, key={row.task}, confirm={row.repo}#{row.number}, "
            f"sha={row.sha}.",
            "One at a time: after a merge, read the list again (`orch_merge_list`) and carry on "
            "with what is still ready.",
        ]
    )
    return "\n".join(lines)


def manager_prompt(agent: stored.Agent, reports: Sequence[str], items: Sequence[str]) -> str:
    """What a manager is told: what its reports need, as data (27.8), and what it may do about
    each — its powers are the only ones it has, and what it decides is a note a person can read."""
    told = "\n".join(f"- {one}" for one in items)
    return (
        f"You are {agent.name}, and you manage: {', '.join(reports) or 'nobody yet'}.\n\n"
        f"Here is what your reports need:\n\n{told}\n\n"
        "Do what you can with your powers, and nothing else: `orch_suggest` and `orch_assign` "
        "when a report has nothing to do, `orch_answer` when a question is covered by the spec "
        "or a recorded decision (say which) and `orch_escalate` when it is not, and "
        "`orch_review_task` with `approve` or `changes` and the reasons when a report's pull is "
        "ready. Everything you decide is a note on the task with you as its author, so a person "
        "sees who decided what."
    )


def _described(error: Exception) -> str:
    """What a dispatcher failure says: its message and hint, no traceback."""
    if isinstance(error, UDLError):
        return f"{error.message}" + (f" ({error.hint})" if error.hint else "")
    return f"{type(error).__name__}: {error}"


async def _allowances_for(
    records: AppRecords,
    settings: OrchSettings,
    clock: Clock,
    agent: stored.Agent,
    candidates: Sequence[str],
    cache: dict[str, usage_of.FreeUsage] | None = None,
) -> dict[str, models.Allowance]:
    """What each free candidate of `agent` has left today, from udl's own usage (27.14)."""
    from udl.plugins.apps.orch.plugin import allowance_of  # (avoids an import cycle)

    if not any(models.is_free(model) for model in candidates):
        return {}
    cache = {} if cache is None else cache
    if not cache:
        found = await stored.AgentRecords(records).agents()
        shapes = [as_shape(AgentShape, one) for one in found]
        models_for_allowance: dict[str, int | None] = {}
        for one in shapes:
            for model in [one.model, *one.fallbacks]:
                models_for_allowance[model] = allowance_of(settings, model)
        for model in [*candidates, agent.model, *agent.fallbacks]:
            models_for_allowance[model] = allowance_of(settings, model)
        loaded = await usage_of.free_allowances(
            records,
            shapes,
            allowance_for=models_for_allowance,
            clock=clock,
            sessions=stored.SessionRecords(records),
            models=list(models_for_allowance),
        )
        cache.update(loaded)
    out: dict[str, models.Allowance] = {}
    for model in candidates:
        if not models.is_free(model):
            continue
        provider = models.provider_of(model)
        row = cache.get(provider)
        if row is not None:
            out[provider] = models.Allowance(left=row.left, resets_at=row.resets_at)
    return out


async def choose_model(
    records: AppRecords,
    settings: OrchSettings,
    agent: stored.Agent,
    clock: Clock,
    *,
    current_model: str | None = None,
    cache: dict[str, usage_of.FreeUsage] | None = None,
) -> models.Use | models.Wait:
    """Which model the agent should run now (44.1), from its outages and allowances: the one
    choice both a turn and the dispatcher use. A healthy current model is kept mid-task; a
    model that is out lets the choice walk the agent's list afresh."""
    cache = {} if cache is None else cache
    shape = as_shape(AgentShape, agent)
    outages = await stored.ModelOutageRecords(records).outages(agent.name)
    now = clock.now()
    if current_model and current_model != agent.model:
        proxy = shape.model_copy(update={"model": current_model, "fallbacks": []})
        allowances = await _allowances_for(
            records, settings, clock, agent, [current_model], cache=cache
        )
        keep = models.choose(proxy, outages, allowances, now)
        if isinstance(keep, models.Use):
            return keep
    candidates = [agent.model, *agent.fallbacks]
    allowances = await _allowances_for(records, settings, clock, agent, candidates, cache=cache)
    return models.choose(shape, outages, allowances, now)


async def _by_key(tasks: stored.TaskRecords, project: str) -> dict[str, stored.Task]:
    """Every task of `project`, by key (for the stack chain)."""
    return {one.key: one for one in await tasks.tasks(project)}


class Dispatcher:
    """The dispatcher: one loop per enabled agent, until udl's app stops (the lease going)."""

    def __init__(
        self,
        ctx: AppContext,
        *,
        harnesses: Harnesses,
        prepare: Preparing | None = None,
        tick: timedelta = TICK,
        health: healths.Health | None = None,
        release: Releasing | None = None,
        gates: GateJobs | None = None,
    ) -> None:
        self._ctx = ctx
        self._records = ctx.records
        self._events = ctx.events
        self._service = ctx.service
        self._clock = ctx.clock
        self._settings = OrchSettings.model_validate(ctx.settings.model_dump())
        self._stop = ctx.stop
        self._turns = asyncio.Semaphore(self._settings.max_agents_running)
        self._tokens: dict[str, SecretStr] = {}
        """The MCP token issued per agent, kept for as long as udl runs: issuing one rotates it,
        so a session started twice must not invalidate the other's."""
        self._free_usage: dict[str, usage_of.FreeUsage] = {}
        """The free providers' usage, read once per tick or turn and shared by the choices in
        it (44.1): a turn's events may change it, so `_step` clears it at the start."""
        self._harnesses = harnesses
        self._turns_made = Turns(
            records=ctx.records,
            events=ctx.events,
            harnesses=harnesses,
            clock=ctx.clock,
            settings=self._settings,
            place=self._turns,
            database=ctx.service.db,
            free_usage=self._free_usage,
        )
        self._prepare = prepare if prepare is not None else self._prepared
        self._release = release
        self._gates = gates
        """The gate jobs worker (63.1), when the app has one: pushes queue jobs and it runs them."""
        """What lets a merged task's worktree go when its session ends (28.6a), when the app has
        one: a self-merge leaves the worktree the session runs in, and the end is what frees it."""
        self._idle: set[str] = set()
        """The agents already told they have nothing to do (28.5), for this stretch of it."""
        self._failing: dict[str, str] = {}
        self._denied: dict[str, str] = {}
        """The agents already logged as failing: logged once, until a step works again."""
        self._idle_stretches: dict[str, int] = {}
        """How many idle stretches each agent has had: what makes each one's event its own."""
        self._run = uuid4().hex[:8]
        """This dispatcher's own id: an event's key is unique for good, so a stretch is named by
        the run it happened in as well as by its number — else a restarted udl's first stretches
        would look like ones it had already said."""
        self._tick = tick
        self._health = health
        """The hosts' health (27.13), when the app has one: a host with an open issue is held
        while `on_breach` says to act, so no new turn starts there."""
        self._held: set[str] = set()
        """The agents already told they are held, for this stretch of it: a loop ticks every 30
        seconds, and an agent on a host that is in trouble is in trouble all of them."""
        self._wakes: dict[str, asyncio.Event] = {}
        """One wake per agent: an event that may concern it, or its tick."""
        self._loops: dict[str, asyncio.Task[None]] = {}
        """The loop of each agent being dispatched to, by name: an agent that has none gets one
        on the next read (a person's make, enable or un-pause needs no restart)."""
        self._checks: dict[tuple[str, str], asyncio.Task[None]] = {}
        """The host check of each agent, by its name and its host: started with its loop, and
        ended when the agent is deleted, disabled or moved to another host — a check is one
        host's answer for one agent, so a new host needs one of its own."""
        self._listening = asyncio.Event()
        """Set once `orch.agent.changed` is subscribed to: what a test waits for before making an
        agent, so that only the event — not the watcher's next read — can dispatch to it."""
        self._all: set[asyncio.Task[None]] = set()
        """Every task this dispatcher started: `stop` ends the ones started later too."""
        self._changed = asyncio.Event()
        """Set when an agent is made, edited, paused, resumed or deleted (29.6's event), so the
        watcher reads the agents at once rather than at the next tick."""

    @property
    def running(self) -> tuple[str, ...]:
        """The agents this dispatcher has a loop for, in name order: what a person's change to an
        agent is read back as, and what `stop` empties."""
        return tuple(sorted(self._loops))

    # -- running -------------------------------------------------------------------------------

    async def run(self) -> None:
        """Dispatch to every enabled agent until `stop` is set. A loop that ends on its own ends
        that agent's dispatching; the others carry on.

        On a standalone udl with no `api.api_key` nothing is dispatched at all: without one every
        request is the owner's, so a session's token would limit nothing and an agent would have
        every operation (27.2's rule, which this keeps)."""
        await self._pruned()
        if self._gates is not None:
            self._spawn(self._gates.run(self._stop))
        if credentialless_is_owner(self._service.settings):
            log.warning(
                "no api.api_key: no agent session is started (its token would limit nothing)"
            )
            await self._stop.wait()
            return
        # (No agent is enabled yet, or one is made or enabled while this runs: the watcher reads
        # them, so a person's change needs no restart. Nothing at all without an api key, above.)
        self._spawn(self._watching())
        self._spawn(self._woken_by_events())
        self._spawn(self._pruning())
        self._spawn(self._checking())
        self._spawn(self._agent_writes())
        try:
            await self._stop.wait()  # (a loop never ends on its own: it logs and carries on)
        finally:
            # (Every task is cancelled before anything is awaited, so the watcher — the one task
            # that starts others — cannot start another in between. `return_exceptions` because a
            # task that ended on its own error must not keep the rest from ending here.)
            everything = set(self._all)
            for task in everything:
                task.cancel()
            await asyncio.gather(*everything, return_exceptions=True)
            self._all.clear()
            self._loops.clear()
            self._checks.clear()

    def _spawn(self, coro: Coroutine[object, object, None]) -> asyncio.Task[None]:
        """Start a task and remember it: `stop` ends every one, including those started later."""
        task = asyncio.create_task(coro)
        self._all.add(task)
        task.add_done_callback(self._all.discard)
        return task

    async def _watching(self) -> None:
        """Give every enabled agent a loop and a host check, for as long as udl runs.

        It reads the enabled agents every time, not once: an agent a person makes, enables or
        un-pauses while udl runs is dispatched to on the next tick (or at once, on 29.6's
        `orch.agent.changed`), instead of doing nothing until udl restarts. An agent that already
        has a loop gets nothing, so a tick never doubles one; a deleted agent's loop ends by
        itself (`fresh is None`) and is forgotten here, so its name may be used again."""
        while True:
            # (Cleared before the read: an event that lands while it is in flight wakes the wait
            # below at once instead of being cleared with it.)
            self._changed.clear()
            try:
                await self._staffed()
            except Exception:  # (one read's trouble is not the watcher's end)
                log.warning("reading the agents to dispatch to", exc_info=True)
            await self._ticked_or_changed()

    async def _staffed(self) -> None:
        """Start what the enabled agents have not got yet: a loop, its wake and its host check."""
        agents = [one for one in await stored.AgentRecords(self._records).agents() if one.enabled]
        enabled = {(agent.name, agent.host) for agent in agents}
        for key in [one for one in self._checks if one not in enabled]:
            # (A deleted or disabled agent's check ends with it, and so does one of a host it is
            # no longer on: an agent made again under the same name — or moved to another host —
            # gets a check of its own.)
            self._checks.pop(key).cancel()
        for agent in agents:
            self._wakes.setdefault(agent.name, asyncio.Event())
            if agent.name not in self._loops:
                task = self._spawn(self._loop(agent))
                self._loops[agent.name] = task
                task.add_done_callback(lambda _, name=agent.name: self._forget(name))
            key = (agent.name, agent.host)
            if key not in self._checks:
                self._checks[key] = self._spawn(self._reaching(agent))

    def _forget(self, name: str) -> None:
        """Forget `name`'s loop, if it has ended (it was deleted, or udl is stopping): a new
        agent of that name is given a loop of its own."""
        task = self._loops.get(name)
        if task is not None and task.done():
            del self._loops[name]

    async def _ticked_or_changed(self) -> None:
        """Wait for the tick, or for an agent's write to say one changed: whichever is first."""
        ticking = asyncio.ensure_future(self._clock.sleep(self._tick))
        changed = asyncio.ensure_future(self._changed.wait())
        waiting = (ticking, changed)
        try:
            await asyncio.wait(set(waiting), return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in waiting:
                task.cancel()
            await asyncio.gather(*waiting, return_exceptions=True)
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                # (A stop that landed on the wait is not one to swallow: the watcher must end.)
                raise asyncio.CancelledError

    async def _agent_writes(self) -> None:
        """Wake the watcher on each `orch.agent.changed` (29.6): an agent made, edited, paused,
        resumed or deleted takes effect at once, not at the next tick."""
        async with self._events.subscribe("orch.agent.changed") as changed:
            # (Listening: what a test waits for before making an agent, so that only the event —
            # not the watcher's next read — can be what dispatches to it.)
            self._listening.set()
            async for _ in changed:
                self._denied.clear()
                self._changed.set()

    async def _pruned(self) -> None:
        """Forget the transcripts older than `session_days` (when the app starts, and on every
        `PRUNE_EVERY` tick: a udl that runs for weeks would otherwise never prune)."""
        before = self._clock.now() - timedelta(days=self._settings.session_days)
        pruned = await stored.SessionRecords(self._records).prune(before)
        if pruned:
            log.info(
                "forgot %d session events older than %d days", pruned, self._settings.session_days
            )
        jobs = await stored.GateJobRecords(self._records).prune(before)
        if jobs:
            log.info(
                "forgot %d ended gate jobs older than %d days", jobs, self._settings.session_days
            )
        runs = await stored.MentionRunRecords(self._records).prune(before)
        if runs:
            log.info(
                "forgot %d ended mention runs older than %d days",
                runs,
                self._settings.session_days,
            )

    async def _pruning(self) -> None:
        """Prune on every `PRUNE_EVERY` tick, for as long as udl runs."""
        while True:
            await self._clock.sleep(PRUNE_EVERY)
            with contextlib.suppress(PluginError, UDLError):
                await self._pruned()

    async def _checking(self) -> None:
        """Check every enabled agent's host on `check_minutes`, for as long as udl runs (27.13):
        what opens and closes a host's issues, and raises the action a person reads about one.
        The first check is at once — a udl that starts on a host with no room left should say so
        before it starts anything — and the agents are read each round, so a host only a new
        agent is on is checked like any other."""
        if self._health is None:
            return
        while True:
            try:
                agents = [
                    one for one in await stored.AgentRecords(self._records).agents() if one.enabled
                ]
                await self._health.check(sorted({agent.host for agent in agents}))
            except Exception:
                log.warning("checking the hosts' health", exc_info=True)
            await self._clock.sleep(timedelta(minutes=self._settings.health.check_minutes))

    async def _woken_by_events(self) -> None:
        """Wake every agent's loop on each `orch.*` or `github.pr.*` event: what an agent waits
        on is its own task's pull going green, or an answer to a question."""
        async with (
            self._events.subscribe("orch.*") as orch,
            self._events.subscribe("github.pr.*") as pulls,
        ):
            await asyncio.gather(self._waking(orch), self._waking(pulls))

    async def _waking(self, subscription: AsyncIterator[AppEvent]) -> None:
        """Wake every loop on each event `subscription` gives — except udl's own live session
        events, which a turn publishes as it runs: waking on those would have the dispatcher
        wake itself, and read every pull again, for every line a runner says."""
        async for event in subscription:
            if event.type.startswith(("orch.session.", "orch.agent.")):
                continue
            for wake in self._wakes.values():
                wake.set()

    async def _loop(self, agent: stored.Agent) -> None:
        """One agent's loop: do what its queue and its session say, then wait to be woken.

        It re-reads the agent every time (a person's pause, a new `max_nudges`, a brief) and never
        ends on its own: one agent's trouble is logged, and the other agents carry on."""
        while not self._stop.is_set():
            # (Cleared before the read: an event that lands during the step wakes the wait below
            # at once instead of being lost with it, as `_changed` is cleared before its read.)
            self._wakes.setdefault(agent.name, asyncio.Event()).clear()
            try:
                fresh = await stored.AgentRecords(self._records).agent(agent.name)
                if fresh is None:
                    return  # (it was deleted: nothing to dispatch to)
                agent = fresh
                if agent.name in self._denied:
                    await self._rest(agent)
                    continue
                await self._step(agent)
            except NotAllowed as error:
                said = str(error)
                if self._denied.get(agent.name) != said:
                    self._denied[agent.name] = said
                    log.warning("dispatching to %s: %s", agent.name, said)
            except Exception as error:  # noqa: BLE001 - (one agent's trouble is not another's)
                said = _described(error)
                if self._failing.get(agent.name) != said:
                    self._failing[agent.name] = said
                    log.warning("dispatching to %s: %s", agent.name, said)
            else:
                if agent.name in self._failing:
                    del self._failing[agent.name]
                    log.info("dispatching to %s works again", agent.name)
            await self._rest(agent)

    async def _rest(self, agent: stored.Agent) -> None:
        """Wait for a wake, or for the tick: whichever comes first."""
        wake = self._wakes.setdefault(agent.name, asyncio.Event())
        ticking = asyncio.ensure_future(self._clock.sleep(self._tick))
        woken = asyncio.ensure_future(wake.wait())
        waiting = (ticking, woken)
        try:
            await asyncio.wait(set(waiting), return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in waiting:
                task.cancel()
            await asyncio.gather(*waiting, return_exceptions=True)
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                # (A stop that landed on one of the two waits is not one to swallow in ending
                # them: the loop must end here, not rest again on a clock nobody moves.)
                raise asyncio.CancelledError

    # -- one step ------------------------------------------------------------------------------

    async def _step(self, agent: stored.Agent) -> None:
        """What one loop does each time it is woken: resume a session udl restarted, or take the
        agent's next task and work it to the point where it moves on."""
        self._free_usage.clear()
        if agent.paused or not agent.enabled:
            return
        if agent.offline:
            return  # (until its host answers again: see `_reaching`)
        sessions = stored.SessionRecords(self._records)
        for set_aside in await sessions.waiting(agent.name):
            set_aside_task = await self._task_of(set_aside)
            if set_aside_task is None or set_aside_task.state != IN_PROGRESS:
                await self._end(agent, set_aside)
        current = await sessions.current(agent.name)
        if current is not None:
            current = await self._ready_again(agent, current)
            if current is None:
                return
        running = next(
            (
                one
                for one in await sessions.sessions(agent.name)
                if one.state is SessionState.RUNNING
            ),
            current if current is not None and current.state is SessionState.RUNNING else None,
        )
        if running is not None:
            # (udl restarted mid-turn: the harness still has the session, the card's 7.)
            self._idle.discard(agent.name)
            task = await self._task_of(running)
            if task is None:
                await self._end(agent, running)
                return
            await self.check_session_sign_in(agent, running, task)
            await self._work(agent, task, running, resume=True)
            return
        # (A host in trouble holds what would *start* here: a turn the harness is still running
        # is resumed above, since the card holds new turns and lets what runs finish.)
        if self._health is not None:
            try:
                await self._health.freshly(agent.host)  # (a stale check is no check)
            except Exception:  # (a check that failed is no reason to hold the agent)
                log.warning("checking %s before a turn", agent.host, exc_info=True)
            if await self._health.held(agent.host):
                if agent.name not in self._held:
                    self._held.add(agent.name)
                    log.info("holding %s: its host %s is in trouble", agent.name, agent.host)
                return
        self._held.discard(agent.name)
        if await self._managing(agent):
            self._idle.discard(agent.name)
            return
        if await self._merging(agent):
            return
        seen: set[UUID] = set()
        while True:
            projects = await self._projects_of(agent)
            entries, by_key = await self._open_entries(agent, projects)
            task = await self._pick(agent, entries=entries, by_key=by_key)
            if task is None:
                await self._idle_told(agent)
                return
            if task.id in seen:
                return  # (one round per task: a waiting choice never spins the loop)
            seen.add(task.id)
            self._idle.discard(agent.name)
            task = await self._started(agent, task)
            session = await self._session_for(agent, task)
            if session is None or session.state in (SessionState.FAILED, SessionState.LIMITED):
                return
            result = await self._work(agent, task, session, resume=False, entries=entries)
            if not result.again:
                return

    async def _idle_told(self, agent: stored.Agent) -> None:
        """Say that `agent` has nothing on its queue (28.5), once per idle stretch: the loop
        ticks every 30 seconds, and an agent that is idle is idle all of them. It says so again
        the next time it runs out of work, since that is news again."""
        if agent.name in self._idle:
            return
        self._idle.add(agent.name)
        made = self._idle_stretches.get(agent.name, 0) + 1
        self._idle_stretches[agent.name] = made
        project = (await self._projects_of(agent) or [""])[0]
        try:
            await self._events.emit(
                AGENT_IDLE.name,
                AgentIdle(agent=agent.name, project=project),
                dedupe_key=f"agent.idle:{agent.name}:{self._run}:{made}",
            )
        except Exception:
            log.warning("The %s event could not be published", AGENT_IDLE.name, exc_info=True)

    async def _powers_of(self, agent: stored.Agent) -> ManagerPowers:
        """An agent's manager powers, from the same statements its calls are checked with (57.4)."""
        from udl.plugins.apps.orch.agents import powers_of

        return await powers_of(self._service, agent)

    async def _managing(self, agent: stored.Agent) -> bool:
        """One manager's turn, when its reports need something (27.8): what they need is the
        prompt's data, the standing review task is what the session is on, and it is never
        finished — the manager reads its inbox again when there is more in it.

        False when the agent is not a manager with powers, or nothing needs it."""
        if not managers.switched_on(await self._powers_of(agent)):
            return False
        reports = [
            one.name
            for one in await managers.reports(stored.AgentRecords(self._records), agent.name)
        ]
        told = await stored.AgentRecords(self._records).agent(agent.name)
        agent = told or agent
        items = await self._needs(agent, reports)
        news = "\n".join(items)

        if not items:
            if agent.last_news:
                await self._told(agent, "")
            return False
        if news == agent.last_news:
            return False  # (told already, and nothing it did changed that: no turn, 27.8)
        task = await self._standing(agent)
        if task is None:
            return False
        session = await self._session_for(agent, task)
        if session is None:
            return False
        result = await self._work(
            agent, task, session, resume=session.state is SessionState.RUNNING
        )
        if result.spoke:
            # (Only what the manager was actually told is remembered: a turn whose runner never
            # started said nothing, and the next tick says it again, 27.8.)
            await self._told(agent, news)
        return True

    async def _merging(self, agent: stored.Agent) -> bool:
        """One merger's turn (28.7), when its project's ready pulls need it: what they are is the
        prompt's data, the standing merge task is what the session is on, and it is never
        finished — the merger reads the list again when there is more on it.

        False when the agent is not a project's merger, or nothing is waiting on it."""
        project, news = await self._merge_news(agent)
        if not news:
            if agent.last_merge_news:
                await self._merge_told(agent, "")
            return False
        if news == agent.last_merge_news:
            return False  # (told already, and nothing it did changed that: no turn)
        task = await self._standing_merge(agent, project=project)
        if task is None:
            return False
        session = await self._session_for(agent, task)
        if session is None:
            return False
        self._free_usage.clear()
        ran = await self._turn(agent, session, news)
        if ran is None:
            return False  # (another holder had its turn: nothing told, nothing failed)
        session = await stored.SessionRecords(self._records).session(session.id) or session
        if ran.outcome is Outcome.RETRY:
            await self._retried(agent, session, session.last_error)
        await self._end(agent, session)
        if ran.spoke:
            # (Only a turn whose runner started heard the news: the next tick says it again.)
            await self._merge_told(agent, news)
        return True

    async def _merge_told(self, agent: stored.Agent, news: str) -> None:
        """Remember what the merger was last told, so the same list is not a turn again."""
        await stored.AgentRecords(self._records).save_agent(
            agent.model_copy(update={"last_merge_news": news})
        )

    async def _merge_news(self, agent: stored.Agent) -> tuple[str, str]:
        """What `agent`'s merger turn is told (28.7): of the first project it merges that has
        something for it, the one ready pull it is on — one at a time — with what it needs to
        review and merge it. Nothing it may act on is no turn at all (its own task, with no review
        bot, is marked in the list for a person)."""
        told: list[str] = []
        merges = ""
        projects = stored.ProjectRecords(self._records)
        tasks = stored.TaskRecords(self._records)
        for name in await self._projects_of(agent):
            found = await projects.project(name)
            if found is None or not found.auto_merge or found.merger != agent.name:
                continue
            listed = await self._service.call("orch_merge_list", {"project": name})
            if not isinstance(listed, MergeList):
                continue
            # (The list marks the one it is on: the first it may act on, past its own.)
            on_it = [one for one in listed.ready if one.merger is MergerState.REVIEWING]
            if not on_it:
                continue
            row = on_it[0]
            task = await tasks.task(name, row.task)
            if task is None:
                continue
            standing = await self._standing_merge(agent, project=name)
            if standing is None:
                continue
            standing = await self._reviewing(standing, agent)
            base = "main"
            with contextlib.suppress(DoesNotExist, PluginError, UDLError):
                base = (await self._repo_of(standing)).base_branch
            merges = name
            told.append(
                merger_prompt(
                    agent,
                    found,
                    row,
                    task.spec,
                    worktree=standing.worktree or "",
                    base=base,
                )
            )
            break  # (one project's turn at a time: the next tick reads the rest)
        return merges, "\n\n".join(told)

    async def _reviewing(self, task: stored.Task, agent: stored.Agent) -> stored.Task:
        """The merger's standing task with a worktree to read the diff in (28.7): made once, and
        left as it is when its project has no repo to check out."""
        if task.worktree:
            return task
        try:
            made = await self._prepare(task, agent)
        except DoesNotExist, PluginError, UDLError:
            return task
        return await stored.TaskRecords(self._records).save_task(made)

    async def _standing_merge(self, agent: stored.Agent, *, project: str) -> stored.Task | None:
        """The merger's standing task (28.7): a `merge` task of its own, in the project it merges,
        made once and never finished, so its sessions always have something to be on."""
        return await self._standing(
            agent,
            project=project,
            task_kind="merge",
            feature="merging",
            title=f"{agent.name}'s merge queue",
        )

    async def _told(self, agent: stored.Agent, news: str) -> None:
        """Remember what the manager was last told, so the same news is not a turn again."""
        await stored.AgentRecords(self._records).save_agent(
            agent.model_copy(update={"last_news": news})
        )

    async def _standing(
        self,
        agent: stored.Agent,
        *,
        project: str = "",
        task_kind: TaskKind = "review",
        feature: str = "managing",
        title: str = "",
    ) -> stored.Task | None:
        """The manager's standing task (27.8), or the merger's (28.7): a task of its own of
        `task_kind`, made once and never finished, so its sessions always have something to be
        on."""
        tasks = stored.TaskRecords(self._records)
        # (One of the manager's own projects: its `projects` when it names them, else any that
        # udl has — and none at all means there is nothing to manage, 27.8. A merger's is the
        # project it merges, which is not always its first, 28.7.)
        project = project or (await self._projects_of(agent) or [""])[0]
        if not project:
            return None  # (no project, nothing to manage)
        for one in await tasks.tasks(project):
            if one.task_kind == task_kind and one.assignee == agent.name:
                return one
        features = stored.FeatureRecords(self._records)
        if await features.feature(project, feature) is None:
            await features.save_feature(
                stored.Feature(project=project, key=feature, title="Managing")
            )
        key = await self._next_task_key(tasks, project, feature)
        made = stored.Task(
            project=project,
            feature=feature,
            key=key,
            title=title or f"{agent.name}'s reports",
            task_kind=task_kind,
            assignee=agent.name,
        )
        await tasks.save_task(made)
        return await tasks.move(made, QUEUED, by=_system("assign"))

    async def _next_task_key(self, tasks: stored.TaskRecords, project: str, feature: str) -> str:
        """The next key of `feature`'s tasks (`<feature>.<n>`): the feature's counter, past any
        key a project already has."""
        counters = stored.Counters(self._records)
        for _ in range(100):
            key = f"{feature}.{await counters.claim(project, f'{feature}.')}"
            if await tasks.task(project, key) is None:
                return key
        raise PluginError(f"No key is free for a task of {feature!r} in {project!r}")

    async def _needs(self, agent: stored.Agent, reports: Sequence[str]) -> list[str]:
        """What `agent`'s reports need, as the lines its turn is told (27.8): a report with
        nothing to do (`assign`), a question asked of it (`answer`), and a report's pull that is
        ready and not reviewed for its head (`review`)."""
        powers = await self._powers_of(agent)
        tasks = stored.TaskRecords(self._records)
        sessions = stored.SessionRecords(self._records)
        questions = stored.QuestionRecords(self._records)
        found: list[str] = []
        for name in reports:
            if (
                powers.assign
                and await sessions.current(name) is None
                and not await sessions.waiting(name)
            ):
                waiting = [
                    one
                    for project in await self._projects_of_any()
                    for one in await queues.queue_of(tasks, project=project, agent=name)
                ]
                if not waiting:
                    found.append(
                        f"assign: {name} has nothing to do — its queue is empty. Suggest a task "
                        f"(`orch_suggest`), then assign it (`orch_assign`, agent {name})."
                    )
            if powers.review:
                for project in await self._projects_of_any():
                    for one in await tasks.tasks(project):
                        if one.assignee != name or one.state not in (IN_PROGRESS, READY):
                            continue
                        try:
                            ready = await self._service.call("orch_readiness", {"key": one.key})
                        except PluginError, UDLError:
                            continue
                        if not isinstance(ready, Readiness) or ready.ready:
                            continue
                        # (What it waits on is its manager's OK for this head: nothing else, or
                        # the report could not act on it anyway, 27.8.)
                        if not any(one.startswith("its manager ") for one in ready.blockers):
                            continue
                        found.append(
                            f"review: {name}'s {one.key} ({one.title}) has a pull its manager has "
                            f"not reviewed for this head (project {project}). Read the diff "
                            f"against the task's spec, then `orch_review_task` with `approve` or "
                            f"`changes` and the reasons."
                        )
        if powers.answer:
            for project in await self._projects_of_any():
                for one in await questions.questions(
                    project, state=QuestionState.OPEN, to=agent.name
                ):
                    found.append(
                        f'answer: {one.asked_by} asked {one.key} "{one.title}" about '
                        f"{project}:{one.task} (project {project}). Answer it (`orch_answer`) only "
                        f"where the spec or a recorded decision covers it, and say which; else "
                        f"escalate it (`orch_escalate`)."
                    )
        return found

    async def _reaching(self, agent: stored.Agent) -> None:
        """Check `agent`'s host, then wait: an agent whose host does not answer is `offline`, so no
        session is started there until udl is restarted and finds it up again (the card's 6)."""
        await self._reachable(agent)
        await self._stop.wait()

    async def _reachable(self, agent: stored.Agent) -> bool:
        """Whether `agent`'s host answers: an agent whose host does not is `offline` (and no
        session is started there) until it does again (the card's 6)."""
        agents = stored.AgentRecords(self._records)
        try:
            checked = await self._service.check_host(HostRequest(host=agent.host))
        except (PluginError, UDLError) as error:
            log.warning("checking %s's host %s: %s", agent.name, agent.host, error)
            if not agent.offline:
                await agents.save_agent(agent.model_copy(update={"offline": True}))
            return False
        if checked.ok:
            if agent.offline:
                await agents.save_agent(agent.model_copy(update={"offline": False}))
            return True
        if not agent.offline:
            log.warning("%s's host %s does not answer: it is offline", agent.name, agent.host)
            await agents.save_agent(agent.model_copy(update={"offline": True}))
        return False

    async def _ready_again(
        self, agent: stored.Agent, session: stored.AgentSession
    ) -> stored.AgentSession | None:
        """`session` if it may be dispatched to again, or None: a `limited` one whose quota is
        not back waits (unless a fallback model may run instead, 44.1), and a `failed` one waits
        for a person (the card's 6)."""
        if session.state is SessionState.LIMITED:
            if session.limited_until is None or session.limited_until > self._clock.now():
                sign_ins = sign_ins_of(agent)
                current_sign_in = session.sign_in or "Default"
                if len(sign_ins) > 1 and current_sign_in in sign_ins:
                    following, sign_wait = await next_sign_in(
                        self._harnesses, self._clock, agent, current_sign_in
                    )
                    if following is not None and following != current_sign_in:
                        return await stored.SessionRecords(self._records).save_session(
                            session.model_copy(
                                update={"state": SessionState.IDLE, "limited_until": None}
                            )
                        )
                    if following is None:
                        task = await self._task_of(session)
                        if sign_wait is None:
                            if task is not None:
                                await _say_sign_in_removed(self._records, agent, task)
                            return None
                        if task is not None:
                            await stored.WaitRecords(self._records).opening(
                                task.id, "limit", at=self._clock.now()
                            )
                        current_model = session.model or agent.model
                        picked_wait = await self._choose_model(agent, current_model=current_model)
                        model_wait = (
                            picked_wait.until if isinstance(picked_wait, models.Wait) else None
                        )
                        waits = [one for one in (sign_wait, model_wait) if one is not None]
                        wait_until = min(waits) if waits else None
                        if wait_until is not None and wait_until != session.limited_until:
                            session = await stored.SessionRecords(self._records).save_session(
                                session.model_copy(update={"limited_until": wait_until})
                            )
                recent = await self._recent_switches(agent, session.task)
                if len(recent) > len(agent.fallbacks) + 1:
                    until = (
                        min(one.switched_at for one in recent if one.switched_at is not None)
                        + SWITCH_WINDOW
                    )
                    await self._guard_wait(session, until)
                    return None
                current_model = session.model or agent.model
                picked = await self._choose_model(agent, current_model=current_model)
                if isinstance(picked, models.Use) and picked.model != current_model:
                    return await stored.SessionRecords(self._records).save_session(
                        session.model_copy(
                            update={"state": SessionState.IDLE, "limited_until": None}
                        )
                    )
                task = await self._task_of(session)
                if task is not None:
                    # (its harness is out of quota: a `limit` wait, so the time it spent waiting
                    # for the quota is not counted as its work, 27.10.)
                    await stored.WaitRecords(self._records).opening(
                        task.id, "limit", at=self._clock.now()
                    )
                return None
            task = await self._task_of(session)
            if task is not None:
                await stored.WaitRecords(self._records).closing(task.id, at=self._clock.now())
            self._harnesses.limited(
                await self._host_of(session), session.ref.runner, None, session.sign_in
            )
            return await stored.SessionRecords(self._records).save_session(
                session.model_copy(update={"state": SessionState.IDLE, "limited_until": None})
            )
        if session.state is SessionState.FAILED:
            return None
        return session

    async def _host_of(self, session: stored.AgentSession) -> str:
        """The host a session's agent runs on."""
        agent = await stored.AgentRecords(self._records).agent(session.agent)
        return agent.host if agent is not None else "local"

    async def _session_on(self, agent_name: str, task: stored.Task) -> stored.AgentSession | None:
        """The agent's newest session on `task` that has not ended."""
        return await stored.SessionRecords(self._records).of_task(
            agent_name, task.key, task.project
        )

    async def _waiting_of(
        self, task: stored.Task, session: stored.AgentSession | None
    ) -> WaitKind | None:
        """What `task` waits on, or None when its session may go on."""
        jobs = stored.GateJobRecords(self._records)
        if await jobs.active(task.project, task.key) is not None:
            return "tests"
        if session is not None:
            if session.state is SessionState.LIMITED:
                return "limit"
            if session.state in (SessionState.IDLE, SessionState.RUNNING):
                # (a wait left open while the session was idle — an outage a person cleared —
                # is stale: the task is not waiting, it can go on now.)
                return None
        waits = await stored.WaitRecords(self._records).open_for(task.id)
        if waits:
            latest = max(waits, key=lambda one: (one.start, one.created_at))
            return latest.wait_kind
        if session is not None and session.state in (SessionState.WAITING, SessionState.FAILED):
            return "other"
        return None

    @staticmethod
    def _person_author(author: str) -> bool:
        return author == "human" or names.is_person(author)

    async def _person_messages(
        self, task: stored.Task, session: stored.AgentSession
    ) -> list[tuple[stored.Question, stored.Message]]:
        """Messages a person wrote on `task`'s questions since the session last turned."""
        questions = stored.QuestionRecords(self._records)
        found: list[tuple[stored.Question, stored.Message]] = []
        for question in await questions.questions(task.project, state=None, task=task.key):
            for message in await questions.thread(question):
                if self._person_author(message.author) and message.at > session.updated_at:
                    found.append((question, message))
        return found

    async def _news_at(
        self, task: stored.Task, session: stored.AgentSession | None
    ) -> datetime | None:
        """When the newest thing this task's session has not been told happened, or None."""
        times: list[datetime] = []
        jobs = stored.GateJobRecords(self._records)
        latest = await jobs.latest(task.project, task.key)
        if (
            latest is not None
            and latest.state
            in (GateState.PASSED, GateState.FAILED, GateState.STOPPED, GateState.VOID)
            and not latest.told
        ):
            times.append(latest.ended_at or latest.updated_at)
        if session is not None:
            questions = stored.QuestionRecords(self._records)
            answered_ones = await questions.questions(
                task.project, state=QuestionState.ANSWERED, to=None, task=task.key
            )
            for one in answered_ones:
                if one.answer and one.asked_by == session.agent and not one.delivered:
                    times.append(one.updated_at)
            for _, message in await self._person_messages(task, session):
                times.append(message.at)
        return min(times) if times else None

    async def _open_entries(
        self, agent: stored.Agent, projects: Sequence[str]
    ) -> tuple[list[choosing.OpenTask], dict[tuple[str, str], stored.Task]]:
        tasks = stored.TaskRecords(self._records)
        entries: list[choosing.OpenTask] = []
        by_key: dict[tuple[str, str], stored.Task] = {}
        for project in projects:
            for task in await tasks.tasks(project, assignee=agent.name, state=IN_PROGRESS):
                if task.task_kind in ("review", "merge"):
                    continue
                session = await self._session_on(agent.name, task)
                waiting = await self._waiting_of(task, session)
                news_at = await self._news_at(task, session)
                held = waiting in ("tests", "limit", "ci", "bot")
                if waiting in ("ci", "bot") and session is not None:
                    what, _, fresh, worth = await self._what_changed(task, session, Telling())
                    if what is not None and worth:
                        held = False
                        now = self._clock.now()
                        news_at = now if news_at is None else min(news_at, now)
                    elif fresh in ("ci", "bot") and fresh != waiting:
                        # (the pull changed what it waits on — its checks started after it was
                        # pushed, or the bot answered and only the checks are still running.)
                        await stored.WaitRecords(self._records).opening(
                            task.id, fresh, at=self._clock.now()
                        )
                        waiting = fresh
                entries.append(
                    choosing.OpenTask(
                        project=task.project,
                        key=task.key,
                        position=task.position,
                        waiting=held,
                        news_at=news_at,
                        last_on_at=None if session is None else session.updated_at,
                    )
                )
                by_key[(task.project, task.key)] = task
        return entries, by_key

    async def _pick(
        self,
        agent: stored.Agent,
        *,
        entries: list[choosing.OpenTask] | None = None,
        by_key: dict[tuple[str, str], stored.Task] | None = None,
    ) -> stored.Task | None:
        """The task the agent works next (63.3): news first, then the task it was last on, then
        another open one not waiting, then the first queued one its needs allow while under its
        open limit."""
        tasks = stored.TaskRecords(self._records)
        projects = await self._projects_of(agent)
        if entries is None or by_key is None:
            entries, by_key = await self._open_entries(agent, projects)
        queued: list[choosing.QueuedTask] = []
        for project in projects:
            every = await _by_key(tasks, project)
            for one in await queues.queue_of(tasks, project=project, agent=agent.name):
                if one.task_kind in ("review", "merge"):
                    continue
                queued.append(
                    choosing.QueuedTask(
                        project=one.project,
                        key=one.key,
                        position=one.position,
                        allowed=await self._allowed(tasks, one, every),
                    )
                )
                by_key.setdefault((one.project, one.key), one)
        choice = choosing.choose(entries, queued, max_open=agent.max_open_tasks)
        if choice.task is None:
            return None
        return by_key.get(choice.task)

    async def _projects_of(self, agent: stored.Agent) -> list[str]:
        """The projects an agent works: its own, or every one when it names none."""
        if agent.projects:
            return list(agent.projects)
        return [one.name for one in await stored.ProjectRecords(self._records).projects()]

    async def _allowed(
        self,
        tasks: stored.TaskRecords,
        task: stored.Task,
        by_key: dict[str, stored.Task] | None = None,
    ) -> bool:
        """Whether `task` may start: every need is done, merged or cancelled, or with the
        project's stack switch on, exactly one unmerged need is ready or only waiting."""
        for key in task.needs:
            if await tasks.task(task.project, key) is None:
                return False
        every = by_key if by_key is not None else await _by_key(tasks, task.project)
        if not stack.unfinished_needs(task, every):
            return True
        return await self._stack_below(task, tasks, by_key=every) is not None

    async def _stackable(self, below: stored.Task) -> bool:
        """Whether `below` may have a task started on its branch: it has a pull, its gate
        passed, and it is ready or in progress and only waiting (63.4)."""
        links = await stored.LinkRecords(self._records).for_owner(
            below.project, OwnerKind.TASK, below.key
        )
        if not any(link.link_kind == "pull" for link in links):
            return False
        latest = await stored.GateJobRecords(self._records).latest(below.project, below.key)
        if latest is None or latest.state is not GateState.PASSED:
            return False
        if below.state == READY:
            return True
        if below.state != IN_PROGRESS:
            return False
        session = await self._session_on(below.assignee or "", below)
        return await self._waiting_of(below, session) in ("tests", "limit", "ci", "bot")

    async def _stack_below(
        self,
        task: stored.Task,
        tasks: stored.TaskRecords,
        *,
        by_key: dict[str, stored.Task] | None = None,
    ) -> stored.Task | None:
        """The one unmerged need `task` may start on, or None."""
        project = await stored.ProjectRecords(self._records).project(task.project)
        if project is None or not project.stack:
            return None
        every = by_key if by_key is not None else await _by_key(tasks, task.project)
        unfinished = stack.unfinished_needs(task, every)
        if len(unfinished) != 1:
            return None
        below = unfinished[0]
        if not below.branch or not await self._stackable(below):
            return None
        if not stack.fits_stack(task, every):
            return None
        return below

    async def _started(self, agent: stored.Agent, task: stored.Task) -> stored.Task:
        """`task` with its worktree made, and moved to `in_progress` if it was only queued."""
        if task.state != QUEUED:
            return task
        tasks = stored.TaskRecords(self._records, clock=self._clock)
        made = await self._prepare(task, agent)
        await tasks.save_task(made)
        # (The agent starts it, not udl: its history is what its model's rate is learned from
        # — a stretch credited to `udl` would teach nobody anything, 27.10.)
        return await tasks.move(made, IN_PROGRESS, by=_starting(agent))

    async def _prepared(self, task: stored.Task, agent: stored.Agent) -> stored.Task:
        """The task's worktree on its agent's host (27.5's `prepare()`), saved on the task."""
        if task.worktree:
            return task
        repo = await self._repo_of(task)
        host = await self._service.hosts.get(agent.host)
        shell = await self._service.hosts.shell(host.name)
        tasks = stored.TaskRecords(self._records)
        below = await self._stack_below(task, tasks)
        found = await space.prepare(
            task,
            repo=repo,
            host=host,
            shell=shell,
            stacked_on=below.branch if below is not None else None,
            service=self._service,
        )
        updates: dict[str, object] = {"branch": found.branch, "worktree": found.path}
        if below is not None:
            made = await shell.run(
                ["git", "-C", found.path, "merge-base", "HEAD", f"origin/{below.branch}"],
                within=space.GIT_QUIET,
            )
            updates["stacked_on"] = below.key
            updates["base_sha"] = made.stdout.strip()
        return task.model_copy(update=updates)

    async def _repo_of(self, task: stored.Task) -> stored.Repo:
        """The repo a task's work is in: the one it names, or the project's only one."""
        repos = stored.RepoRecords(self._records)
        if task.repo:
            found = await repos.repo(task.project, task.repo)
            if found is None:
                raise DoesNotExist(f"{task.project!r} has no repo called {task.repo!r}")
            return found
        every = await repos.repos(task.project)
        if len(every) == 1:
            return every[0]
        raise PluginError(f"Which repo? {task.project!r} has {len(every)}: name the task's repo")

    async def check_session_sign_in(
        self, agent: stored.Agent, session: stored.AgentSession, task: stored.Task
    ) -> None:
        """Refuse a session whose sign-in the agent may no longer use, with its reason on the
        task (62.12): a right taken away stops the next turn."""
        from udl.plugins.apps.orch import reading as orch_reading

        sign_in = session.sign_in or "Default"
        if not await self._harnesses.has_sign_in(agent.host, agent.runner, sign_in):
            reason = await _say_sign_in_removed(self._records, agent, task)
            raise NotAllowed(reason, hint="Choose another sign-in for the agent.")
        principal = await orch_reading.principal_for(self._service, self._records, agent.name)
        if await orch_reading.may_use_sign_in(
            self._service, principal, agent.host, agent.runner, sign_in
        ):
            return
        reason = (
            f"The agent {agent.name!r} may not use the sign-in {sign_in!r} for "
            f"{agent.runner} on {agent.host}"
        )
        notes = stored.NoteRecords(self._records)
        existing = await notes.for_owner(OwnerKind.TASK, task.id)
        if not any(one.note_kind is NoteKind.SYSTEM and one.text == reason for one in existing):
            await notes.system(OwnerKind.TASK, task.id, reason)
        raise NotAllowed(
            reason,
            hint="Ask a workspace admin for access to it, or choose another sign-in.",
        )

    async def _session_for(
        self,
        agent: stored.Agent,
        task: stored.Task,
        *,
        model: str | None = None,
        sign_in: str | None = None,
        end_current: bool = True,
    ) -> stored.AgentSession | None:
        """The agent's session on `task`: the one it is in for that task, or a new one (one
        session per agent and task, the card's 2). None when it cannot be started (all its
        models are out or spent: 44.1)."""
        sessions = stored.SessionRecords(self._records)
        current = await sessions.current(agent.name)
        if model is None and sign_in is None:
            existing = await self._session_on(agent.name, task)
            if existing is not None:
                await self.check_session_sign_in(agent, existing, task)
                if end_current and current is not None and current.id != existing.id:
                    await self._put_aside(agent, current, beside=task)
                if existing.state is SessionState.WAITING:
                    existing = await sessions.save_session(
                        existing.model_copy(update={"state": SessionState.IDLE})
                    )
                return existing
        chosen = model
        if chosen is None:
            picked = await self._choose_model(agent)
            if isinstance(picked, models.Wait):
                await self._wait_outages(agent, picked.until)
                return None
            chosen = picked.model
        chosen_sign_in = sign_in
        if chosen_sign_in is None:
            chosen_sign_in, wait = await sign_in_for_new(self._harnesses, self._clock, agent)
            if chosen_sign_in is None:
                if wait is None:
                    await _say_sign_in_removed(self._records, agent, task)
                return None
        if not await self._harnesses.has_sign_in(agent.host, agent.runner, chosen_sign_in):
            await _say_sign_in_removed(self._records, agent, task)
            return None
        from udl.plugins.apps.orch import reading as orch_reading

        agent_principal = await orch_reading.principal_for(self._service, self._records, agent.name)
        if not await orch_reading.may_use_sign_in(
            self._service, agent_principal, agent.host, agent.runner, chosen_sign_in
        ):
            raise NotAllowed(
                f"The agent {agent.name!r} may not use the sign-in {chosen_sign_in!r} for "
                f"{agent.runner} on {agent.host}",
                hint="Ask a workspace admin for access to it, or choose another sign-in.",
            )
        if end_current and current is not None:
            if task.task_kind in ("review", "merge"):
                await self._end(agent, current)
            else:
                await self._put_aside(agent, current, beside=task)
        project = await self._project_of(task)
        spec = SessionSpec(
            # (A manager's or merger's standing task has no worktree: its session works in a
            # folder of its own on its agent's host, made there — never at the filesystem's root,
            # where `f"{cwd}/.udl"` wrote `/.udl` every tick, 27.8's fix.)
            cwd=task.worktree
            or await space.session_folder(
                agent.name,
                host=await self._service.hosts.get(agent.host),
                shell=await self._service.hosts.shell(agent.host),
            ),
            model=chosen or agent.model or None,
            instructions=instructions(project, agent),
            mcp=await self._mcp(agent),
            deny=list(self._settings.deny),
            memory=self._settings.session_memory,
            unit=unit_name("udl-session", agent.name),
        )
        runner = await self._harnesses.runner(agent.host, agent.runner, chosen_sign_in)
        ref = await runner.start(spec)
        self._harnesses.started(agent.host, agent.runner, ref.id, on=runner, sign_in=chosen_sign_in)
        made = await sessions.save_session(
            stored.AgentSession(
                agent=agent.name,
                project=task.project,
                task=task.key,
                ref=ref,
                model=chosen,
                sign_in=chosen_sign_in,
            )
        )
        await self._live(
            "orch.session.started",
            {
                "agent": made.agent,
                "session": str(made.id),
                "task": made.task,
                "host": agent.host,
                "runner": agent.runner,
            },
            dedupe=str(made.id),
        )
        return made

    async def _put_aside(
        self, agent: stored.Agent, session: stored.AgentSession, *, beside: stored.Task
    ) -> None:
        """Leave `session`'s task waiting while the agent takes up `beside` (63.3): its session
        stays (harness, folder, history), set `waiting`, and its task opens an `other` wait so
        the hours the agent works elsewhere are not counted on it."""
        task = await self._task_of(session)
        if task is None or task.state != IN_PROGRESS:
            await self._end(agent, session)
            return
        if task.project == beside.project and task.key == beside.key:
            return
        sessions = stored.SessionRecords(self._records)
        found = await sessions.session(session.id) or session
        if found.state is SessionState.ENDED:
            return
        if found.state is not SessionState.WAITING:
            found = await sessions.save_session(
                found.model_copy(update={"state": SessionState.WAITING})
            )
        await stored.WaitRecords(self._records).opening(task.id, "other", at=self._clock.now())

    async def _choose_model(
        self, agent: stored.Agent, *, current_model: str | None = None
    ) -> models.Use | models.Wait:
        """Which model the agent should run now (44.1), from its outages and allowances."""
        return await choose_model(
            self._records,
            self._settings,
            agent,
            self._clock,
            current_model=current_model,
            cache=self._free_usage,
        )

    async def _wait_outages(self, agent: stored.Agent, until: datetime) -> None:
        """Record an outage until `until` for every candidate without a live one (44.1): a
        spent free allowance with no reset time is remembered as a wait for `fallback_retry`."""
        now = self._clock.now()
        records = stored.ModelOutageRecords(self._records)
        outages = await records.outages(agent.name)
        for model in [agent.model, *agent.fallbacks]:
            live = next((one for one in outages if one.model == model and one.until > now), None)
            if live is None:
                await records.record(
                    agent.name,
                    model,
                    until=until,
                    why="waiting for a model",
                    since=now,
                )

    async def _last_said(self, session: stored.AgentSession) -> str:
        """The last thing `session` really said (44.1's handover): the text of its last turn
        that ended well, or the joined `TextDelta`s of the broken one — never the error."""
        events = await stored.SessionRecords(self._records).transcript(session.id)
        by_turn: dict[int, list[stored.SessionEvent]] = {}
        for one in events:
            by_turn.setdefault(one.turn, []).append(one)
        for turn in sorted(by_turn, reverse=True):
            said = by_turn[turn]
            ended = next(
                (one.event for one in reversed(said) if isinstance(one.event, TurnEnded)), None
            )
            if ended is not None and ended.reason is TurnReason.DONE and ended.text.strip():
                return ended.text.strip()[-4000:]
            deltas = "".join(
                one.event.text for one in said if isinstance(one.event, TextDelta)
            ).strip()
            if deltas:
                return deltas[-4000:]
        return ""

    async def _recent_switches(
        self, agent: stored.Agent, task_key: str
    ) -> list[stored.AgentSession]:
        """The switches of `agent` on `task_key` within the last hour (44.1's guard)."""
        now = self._clock.now()
        return [
            one
            for one in await stored.SessionRecords(self._records).sessions(agent.name)
            if one.task == task_key
            and one.switched_from
            and one.switched_at is not None
            and one.switched_at > now - SWITCH_WINDOW
        ]

    async def _guard_wait(self, session: stored.AgentSession, until: datetime) -> None:
        """Open the `limit` wait and publish the limited event for a session held by the
        alternation guard (44.1)."""
        task = await self._task_of(session)
        if task is not None:
            await stored.WaitRecords(self._records).opening(task.id, "limit", at=self._clock.now())
        await self._live(
            "orch.agent.limited",
            {
                "agent": session.agent,
                "session": str(session.id),
                "until": until.isoformat(),
            },
            dedupe=f"{session.id}:{session.limits}",
        )

    async def _switch_sign_in(
        self, agent: stored.Agent, task: stored.Task, session: stored.AgentSession, to_name: str
    ) -> tuple[stored.AgentSession | None, str | None]:
        """Move a task to another sign-in on a new session in the same worktree (62.12)."""
        sessions = stored.SessionRecords(self._records)
        now = self._clock.now()
        old_sign_in = session.sign_in or "Default"
        model = session.model or agent.model
        last_text = await self._last_said(session)
        made = await self._session_for(agent, task, model=model, sign_in=to_name, end_current=False)
        if made is None:
            return None, None
        await self._end(agent, session)
        made = await sessions.save_session(
            made.model_copy(
                update={
                    "switched_from_sign_in": old_sign_in,
                    "switched_sign_in_at": now,
                    "failures": session.failures,
                    "nudges": session.nudges,
                }
            )
        )
        until = self._harnesses.limited_until(agent.host, agent.runner, old_sign_in)
        await self._live(
            "orch.agent.sign_in_switched",
            {
                "agent": agent.name,
                "task": task.key,
                "from": old_sign_in,
                "to": to_name,
                "why": "out of quota",
                "until": until.isoformat() if until is not None else None,
            },
            dedupe=f"{made.id}:{old_sign_in}",
        )
        return made, last_text

    async def _switch(
        self, agent: stored.Agent, task: stored.Task, session: stored.AgentSession
    ) -> tuple[stored.AgentSession | None, str | None]:
        """Move a task to the next sign-in (62.12) or, when none is usable, the next model on a
        new session (44.1); None when it may not (the alternation guard, or nothing usable)."""
        current_sign_in = session.sign_in or "Default"
        if len(sign_ins_of(agent)) > 1 and current_sign_in in sign_ins_of(agent):
            following, wait = await next_sign_in(
                self._harnesses, self._clock, agent, current_sign_in
            )
            if following is not None and following != current_sign_in:
                return await self._switch_sign_in(agent, task, session, following)
            if following is None and wait is None:
                await _say_sign_in_removed(self._records, agent, task)
                return None, None
        sessions = stored.SessionRecords(self._records)
        now = self._clock.now()
        recent = await self._recent_switches(agent, task.key)
        old_model = session.model or agent.model
        picked = await self._choose_model(agent, current_model=old_model)
        if isinstance(picked, models.Wait) or picked.model == old_model:
            return None, None
        if len(recent) > len(agent.fallbacks) + 1:
            until = (
                min(one.switched_at for one in recent if one.switched_at is not None)
                + SWITCH_WINDOW
            )
            current = await sessions.session(session.id)
            if current is not None and current.state is not SessionState.ENDED:
                current = await sessions.save_session(
                    current.model_copy(
                        update={"state": SessionState.LIMITED, "limited_until": until}
                    )
                )
                await self._guard_wait(current, until)
            return None, None
        last_text = await self._last_said(session)
        made = await self._session_for(
            agent, task, model=picked.model, sign_in=session.sign_in, end_current=False
        )
        if made is None:
            return None, None
        await self._end(agent, session)
        made = await sessions.save_session(
            made.model_copy(
                update={
                    "switched_from": old_model,
                    "switched_at": now,
                    # (A switch is not a failure, and it does not hand out fresh nudges.)
                    "failures": session.failures,
                    "nudges": session.nudges,
                }
            )
        )
        outage = await stored.ModelOutageRecords(self._records).outage(agent.name, old_model)
        await self._live(
            "orch.agent.model_switched",
            {
                "agent": agent.name,
                "task": task.key,
                "from": old_model,
                "to": picked.model,
                "why": outage.why if outage is not None else "",
                "until": outage.until.isoformat() if outage is not None else None,
            },
            dedupe=f"{made.id}:{old_model}",
        )
        return made, last_text

    async def _ensure_session_model(
        self, agent: stored.Agent, task: stored.Task, session: stored.AgentSession
    ) -> tuple[stored.AgentSession, str | None, bool]:
        """The session to turn next, a handover note when it switched models, and whether a
        model is usable now (44.1). A switch ends the old session and starts a new one on the
        next model; it never comes back mid-session. A limited sign-in switches to the next
        sign-in before another model (62.12)."""
        current_sign_in = session.sign_in or "Default"
        sign_ins = sign_ins_of(agent)
        if len(sign_ins) > 1 and current_sign_in in sign_ins:
            following, sign_wait = await next_sign_in(
                self._harnesses, self._clock, agent, current_sign_in
            )
            if following is not None and following != current_sign_in:
                made, note = await self._switch_sign_in(agent, task, session, following)
                if made is None or note is None:
                    return session, None, False
                return made, note, True
            if following is None:
                if sign_wait is None:
                    await _say_sign_in_removed(self._records, agent, task)
                    return session, None, False
                current = session.model or agent.model
                picked = await self._choose_model(agent, current_model=current)
                if isinstance(picked, models.Use) and picked.model != current:
                    made, note = await self._switch(agent, task, session)
                    if made is None or note is None:
                        return session, None, False
                    return made, note, True
                waits = [
                    one
                    for one in (
                        sign_wait,
                        picked.until if isinstance(picked, models.Wait) else None,
                    )
                    if one is not None
                ]
                wait_until = min(waits) if waits else None
                sessions = stored.SessionRecords(self._records)
                found = await sessions.session(session.id)
                if found is not None and found.state not in (
                    SessionState.ENDED,
                    SessionState.FAILED,
                ):
                    await sessions.save_session(
                        found.model_copy(
                            update={"state": SessionState.LIMITED, "limited_until": wait_until}
                        )
                    )
                task_row = await self._task_of(session)
                if task_row is not None:
                    await stored.WaitRecords(self._records).opening(
                        task_row.id, "limit", at=self._clock.now()
                    )
                return session, None, False
        current = session.model or agent.model
        picked = await self._choose_model(agent, current_model=current)
        if isinstance(picked, models.Wait):
            await self._wait_outages(agent, picked.until)
            sessions = stored.SessionRecords(self._records)
            found = await sessions.session(session.id)
            if found is not None and found.state not in (SessionState.ENDED, SessionState.FAILED):
                await sessions.save_session(
                    found.model_copy(
                        update={"state": SessionState.LIMITED, "limited_until": picked.until}
                    )
                )
            return session, None, False
        if picked.model == current:
            if not session.model:
                sessions = stored.SessionRecords(self._records)
                found = await sessions.session(session.id)
                if found is not None and found.state is not SessionState.ENDED:
                    session = await sessions.save_session(
                        found.model_copy(update={"model": picked.model})
                    )
            return session, None, True
        made, note = await self._switch(agent, task, session)
        if made is None or note is None:
            return session, None, False
        return made, note, True

    async def _mcp(self, agent: stored.Agent) -> McpEndpoint:
        """The MCP endpoint a session is given: udl's own, with the agent's token — `hub_url` when
        udl is told where agents on other hosts reach it, else this machine's API (a session with
        no endpoint could call nothing, and so never finish a task).

        The token is issued once per agent and kept: issuing one rotates it, so a second session
        of the same agent would otherwise take the first one's away."""
        hub = self._settings.hub_url
        if hub is None:
            api = self._service.settings.api
            # (a wildcard bind is not an address to call: a session on this machine calls the
            # loopback, and one on another host is told `hub_url`)
            host = "127.0.0.1" if api.host in ("0.0.0.0", "::") else api.host  # noqa: S104
            hub = f"http://{_address(host)}:{api.port}/mcp"
        token = self._tokens.get(agent.name)
        if token is None:
            token = await self._token_of(agent.name)
            self._tokens[agent.name] = token
        return McpEndpoint(url=hub, token=token)

    async def _token_of(self, agent: str) -> SecretStr:
        """The agent's MCP token: the one udl keeps in its secret store, or a new one when it has
        none (issuing rotates, so one that is stored is never issued again).

        The store is where 27.2's `orch_issue_token` leaves it, so a token a person issued is the
        one its sessions get, across restarts."""
        stored = await self._service.secrets.get(secret_ref(agent))
        if stored is not None:
            return stored
        return SecretStr(await issue_token(self._service, agent))

    async def _project_of(self, task: stored.Task) -> stored.Project:
        """The project `task` is in."""
        found = await stored.ProjectRecords(self._records).project(task.project)
        if found is None:
            raise DoesNotExist(f"There is no project called {task.project!r}")
        return found

    # -- a task's working session --------------------------------------------------------------

    async def _other_news(
        self,
        agent: stored.Agent,
        task: stored.Task,
        entries: list[choosing.OpenTask] | None = None,
    ) -> bool:
        """Whether any other open task of `agent` has news for it (63.3)."""
        if entries is None:
            projects = await self._projects_of(agent)
            entries, _ = await self._open_entries(agent, projects)
        return any(
            (one.project, one.key) != (task.project, task.key) and one.news_at is not None
            for one in entries
        )

    async def _work(
        self,
        agent: stored.Agent,
        task: stored.Task,
        session: stored.AgentSession,
        *,
        resume: bool,
        entries: list[choosing.OpenTask] | None = None,
    ) -> WorkResult:
        """Work a task until it moves on, the session is limited or failed, or it stalls: the
        first turn says which task it is (or that udl restarted), and each one after it what
        changed — or, with nothing new, a nudge.

        True when a manager's turn ended done: the harness heard the news and answered it. A
        turn that never started, or that ended limited or failed, is False, so its news is not
        counted as told."""
        sessions = stored.SessionRecords(self._records)
        prompt: str
        kind = "changed"
        if task.task_kind == "review":
            # (A manager's standing task is never finished: one turn per batch of news, then the
            # session is ended and the task waits for the next batch, 27.8.)
            reports = [
                one.name
                for one in await managers.reports(stored.AgentRecords(self._records), agent.name)
            ]
            items = await self._needs(agent, reports)
            session, note, usable = await self._ensure_session_model(agent, task, session)
            if not usable:
                return WorkResult()
            prompt = manager_prompt(agent, reports, items)
            if note is not None:
                prompt = handover(task, note, prompt=prompt)
            ran = await self._turn(agent, session, prompt)
            if ran is None:
                return WorkResult()  # (another holder had its turn: nothing told, nothing failed)
            outcome = ran.outcome
            session = await sessions.session(session.id) or session
            if outcome is Outcome.STOPPED:
                return WorkResult()  # (a person stopped it: its news was not told)
            if outcome is Outcome.RETRY:
                await self._retried(agent, session, session.last_error)
            elif outcome is Outcome.SWITCH:
                await self._switch(agent, task, session)
                return WorkResult()
            await self._end(agent, session)
            # (Only a turn that ended done carried the news: a limit or a failure said
            # something, but the manager did not hear what it was to, 27.8.)
            return WorkResult(spoke=outcome is Outcome.DONE)
        telling = Telling()
        if resume:
            said = await self._answers(task, session, telling)
            base = "udl restarted; continue where you were."
            prompt = f"{base}\n\n{said}" if said else base
        elif session.turns == 0:
            beside = await self._beside(agent, task, entries)
            prompt = first_prompt(
                task, answers=await self._answers(task, session, telling), beside=beside
            )
        else:
            next_prompt, session, kind, waiting = await self._next_prompt(task, session, telling)
            if next_prompt is None:
                # (its pull is only waiting on time: the event wakes it, and how long it waited
                # is a `Wait` — 27.10's, so a checks' hour is not the agent's work.)
                await self._set_waiting(agent, session, task, waiting or "ci")
                return WorkResult()
            prompt = next_prompt
        spoke = False
        first = True
        while True:
            began = self._clock.now()  # (the wait ended when the turn began, not when it ended)
            if not first:
                self._free_usage.clear()
            first = False
            session, note, usable = await self._ensure_session_model(agent, task, session)
            if not usable:
                return WorkResult(spoke=spoke)
            if note is not None:
                prompt = handover(task, note, prompt=prompt)
                kind = "changed"
            ran = await self._turn(agent, session, prompt)
            if ran is None:
                return WorkResult(
                    spoke=spoke
                )  # (another holder had its turn: nothing told, not this one's to fail)
            if ran.started:
                await self._wrote(telling, session)
                await stored.WaitRecords(self._records).closing(task.id, at=began)
            telling = Telling()
            outcome, spoke = ran.outcome, ran.spoke
            session = await sessions.session(session.id) or session
            if outcome is Outcome.STOPPED:
                return WorkResult(spoke=spoke)  # (a person stopped it: it stays ended)
            if outcome in (Outcome.LIMITED, Outcome.FAILED):
                return WorkResult(spoke=spoke)
            if outcome is Outcome.SWITCH:
                made, note = await self._switch(agent, task, session)
                if made is None or note is None:
                    return WorkResult(spoke=spoke)
                session = made
                prompt = handover(task, note, prompt=prompt)
                kind = "changed"
                continue
            if outcome is Outcome.RETRY:
                if not await self._retried(agent, session, session.last_error):
                    return WorkResult(spoke=spoke)
                session = await sessions.session(session.id) or session
                continue
            now = await self._task_of(session)
            projects = await self._projects_of(agent)
            fresh_entries, _ = await self._open_entries(agent, projects)
            if now is None or now.state != IN_PROGRESS:
                await self._end(agent, session)
                return WorkResult(
                    spoke=spoke, again=await self._other_news(agent, task, fresh_entries)
                )
            if await self._other_news(agent, now, fresh_entries):
                return WorkResult(spoke=spoke, again=True)
            # (`nudges` counts the turns that brought nothing new: a turn that told the session
            # what changed is progress, and starts the count again.)
            nudges = 0 if kind == "changed" else session.nudges + 1
            session = await sessions.save_session(session.model_copy(update={"nudges": nudges}))
            if nudges >= agent.max_nudges:
                await self._stalled(agent, now, session)
                return WorkResult(spoke=spoke)
            next_prompt, session, kind, waiting = await self._next_prompt(now, session, telling)
            if next_prompt is None:
                # (only time stands in the way: no turn until the pull changes)
                await self._set_waiting(agent, session, now, waiting or "ci")
                return WorkResult(spoke=spoke, again=True)
            if kind == "nudge":
                # (A nudge waits for the next tick or event: a runner whose turns end at once
                # must not spend every nudge in one step before udl's own view of the task has
                # had a chance to catch up — a push the GitHub watcher has not polled yet, say.)
                return WorkResult(spoke=spoke)
            prompt = next_prompt

    async def _set_waiting(
        self,
        agent: stored.Agent,
        session: stored.AgentSession,
        task: stored.Task,
        kind: WaitKind,
    ) -> stored.AgentSession:
        """Set `session` waiting and open `task`'s wait of `kind` (63.3): the wait record holds
        the task, and the session is set aside until another task or news takes it up."""
        await stored.WaitRecords(self._records).opening(task.id, kind, at=self._clock.now())
        if session.state is SessionState.ENDED:
            return session
        sessions = stored.SessionRecords(self._records)
        fresh = await sessions.session(session.id) or session
        if fresh.state is SessionState.WAITING:
            return fresh
        return await sessions.save_session(fresh.model_copy(update={"state": SessionState.WAITING}))

    async def _beside(
        self,
        agent: stored.Agent,
        task: stored.Task,
        entries: list[choosing.OpenTask] | None = None,
    ) -> str:
        """What a first prompt says of the agent's other open tasks (63.3)."""
        if entries is None:
            projects = await self._projects_of(agent)
            entries, _ = await self._open_entries(agent, projects)
        others = [one for one in entries if (one.project, one.key) != (task.project, task.key)]
        if not others:
            return ""
        names_told = ", ".join(
            f"{one.key} ({'waiting' if one.waiting else 'open'})"
            for one in sorted(others, key=lambda one: one.key)
        )
        return (
            f"Your other open tasks: {names_told}. Leave their folders alone; work only in "
            "this task's folder."
        )

    async def _answers(
        self, task: stored.Task, session: stored.AgentSession, telling: Telling
    ) -> str:
        """What `session` is told of the answers to its own questions, to be marked told once the
        turn carrying them has run: an answer reaches a session once, not on every prompt
        (28.1)."""
        agent = session.agent or ""
        if not agent:
            return ""
        found = await stored.QuestionRecords(self._records).questions(
            task.project, state=QuestionState.ANSWERED, to=None, task=task.key
        )
        fresh = [one for one in found if one.answer and one.asked_by == agent and not one.delivered]
        parts: list[str] = []
        if fresh:
            telling.questions.extend(fresh)
            parts.append(answered(fresh))
        fresh_ids = {one.id for one in fresh}
        wrote: list[str] = []
        for question, message in await self._person_messages(task, session):
            if (
                question.id in fresh_ids
                and message.text == (question.answer or "")
                and message.author == question.answered_by
            ):
                continue
            wrote.append(f"- {question.key}, {message.author}: {fenced('person', message.text)}")
        if wrote:
            parts.append("While you were away, a person wrote:\n\n" + "\n".join(wrote))
        return "\n\n".join(parts)

    async def _next_prompt(
        self, task: stored.Task, session: stored.AgentSession, telling: Telling
    ) -> tuple[str | None, stored.AgentSession, str, WaitKind | None]:
        """What a session still on its task is told — what changed since the last turn (its pull's
        checks, the review bot's open items), or with nothing new a nudge (the card's 3) — the
        session, remembering what it was told so that the same news is not told twice, and which
        of the two it was (`changed`, or `nudge`: what tells progress from a nudge).

        None means the session holds no turn: its pull is only waiting on time (the checks
        running, the bot not done with this head), and a `github.pr.*` event wakes it (the card's
        5)."""
        said = await self._answers(task, session, telling)
        what, session, waiting, _ = await self._what_changed(task, session, telling)
        if said and what is not None:
            what = f"{said}\n\n{what}"
        elif said:
            what = said
        if waiting and not said:
            return None, session, "waiting", waiting
        if what is None or what == session.last_text:
            return nudge(task), session, "nudge", None
        session = session.model_copy(update={"last_text": what})
        telling.last_text = what  # (written when the turn has run: not before)
        return changed(task, what), session, "changed", None

    async def _wrote(self, telling: Telling, session: stored.AgentSession) -> None:
        """Write what a prompt told, now that its turn has run: the answers as delivered, and the
        session's memory of what it was told — onto the session as it is stored now, never the
        copy taken before the turn (its turn number, its tokens and cost, and the state it ended
        in are the turn's), and not at all onto a session that has ended."""
        if telling.questions:
            await self._records.save_all(
                [one.model_copy(update={"delivered": True}) for one in telling.questions]
            )
        if telling.jobs:
            await self._records.save_all(
                [one.model_copy(update={"told": True}) for one in telling.jobs]
            )
        if not telling.last_text:
            return
        sessions = stored.SessionRecords(self._records)
        now = await sessions.session(session.id)
        if now is not None and now.state is not SessionState.ENDED:
            await sessions.save_session(now.model_copy(update={"last_text": telling.last_text}))

    async def _what_changed(
        self, task: stored.Task, session: stored.AgentSession, telling: Telling
    ) -> tuple[str | None, stored.AgentSession, WaitKind | None, bool]:
        """What is new about `task`'s pull, as a line a session can act on (its checks and the
        bot's open items, or that it may be merged), the session, and — when it is only time that
        stands in the way — which kind of wait that is (27.10's `Wait`: `ci` while its checks
        run, `bot` while the review bot has not answered this head)."""
        jobs = stored.GateJobRecords(self._records)
        if await jobs.active(task.project, task.key) is not None:
            return None, session, "tests", False
        latest = await jobs.latest(task.project, task.key)
        if (
            latest is not None
            and latest.state
            in (GateState.PASSED, GateState.FAILED, GateState.STOPPED, GateState.VOID)
            and not latest.told
        ):
            telling.jobs.append(latest)
            if latest.state is GateState.PASSED:
                if latest.purpose is GatePurpose.PUSH or latest.pull:
                    said = (
                        f"its gate passed and pushed: {latest.pull}"
                        if latest.pull
                        else "its gate passed and pushed"
                    )
                else:
                    said = f"its check {latest.check!r} passed"
            else:
                said = f"its gate job {latest.id} ended: {latest.state.value}"
                if latest.why:
                    said += f" ({latest.why})"
                if latest.output:
                    said += f"\n\n{fenced('gate-output', latest.output)}"
            return said, session, None, True
        links = await stored.LinkRecords(self._records).for_owner(
            task.project, OwnerKind.TASK, task.key
        )
        if not any(one.link_kind == "pull" for one in links):
            return "it has no pull yet", session, None, False
        try:
            found = await self._service.call("orch_readiness", {"key": task.key})
        except (PluginError, UDLError) as error:
            return f"its pull could not be read:\n{fenced('udl', str(error))}", session, None, True
        if not isinstance(found, Readiness):
            return None, session, None, False
        if found.ready:
            return "its pull is ready to merge: say so with `orch_ready`", session, None, True
        if found.blockers and all(one.startswith("its manager ") for one in found.blockers):
            # (Its manager has not reviewed this head: nothing the session can do about it, so it
            # holds no turn, as it does while only time stands in the way, 27.8 — and the wait is
            # the review's, which is the bot's, 27.10.)
            return None, session, "bot", False
        if found.pending and set(found.pending) == set(found.blockers):
            # (Only time stands in the way, and the rerun that would hurry it needs an operation
            # udl lacks: the session holds no turn, and 28.1's question asks how long to wait.)
            agent = session.agent or ""
            if agent:
                await self._ask_once(
                    agent,
                    task,
                    title="The bot has not answered: how long to wait?",
                    text=(
                        "Its pull's checks and review are still to come, and udl cannot rerun "
                        "them while they are green. Say how long to wait, or whether to go on "
                        "without them."
                    ),
                    blocking=False,
                )
            return None, session, _waiting_kind(found.pending_kinds), False
        parts = [f"its pull is not ready ({'; '.join(found.blockers)})"]
        if found.open_items:
            items = "\n".join(
                f"{one.text} ({one.status})" if one.status else one.text for one in found.open_items
            )
            parts.append(f"the review bot still lists:\n\n{fenced('review-bot', items)}")
        return ". ".join(parts), session, None, True

    async def _stalled(
        self, agent: stored.Agent, task: stored.Task, session: stored.AgentSession
    ) -> None:
        """A task still going after its nudges: `blocked` on a question ("agent stalled"), and
        the session ended so the loop takes the next one.

        The question is 28.1's: the stall is what an agent cannot answer itself (was it told to
        go on, or is the work bigger than the task said?), so it goes to its manager, or to the
        humans (27.7 left this here, and 28.1 builds it)."""
        why = f"agent stalled: {agent.name} took {session.nudges} nudges without progress"
        await self._ask_once(agent.name, task, title=why, text=why, blocking=True)
        await self._end(agent, session)

    async def _ask(
        self,
        name: str,
        task: stored.Task,
        *,
        title: str,
        text: str,
        blocking: bool,
    ) -> stored.Question | None:
        """Ask a question in `task` on `name`'s behalf (28.1): to its manager when that manager
        may answer, and to the humans otherwise. A blocking one blocks the task."""
        try:
            return await asked.ask(
                stored.QuestionRecords(self._records),
                project=task.project,
                task=task.key,
                title=title,
                text=text,
                blocking=blocking,
                asked_by=name,
                clock=self._clock,
                service=self._service,
            )
        except UDLError:
            # (A blocking question is the task's state: dropping it would leave the task running
            # and the loop nudging it for good, so it is raised and the tick tries again. The
            # bot's wait is best-effort: nothing is blocked by it.)
            if blocking:
                raise
            log.warning("could not ask %r's question", task.key, exc_info=True)
            return None

    async def _ask_once(
        self,
        name: str,
        task: stored.Task,
        *,
        title: str,
        text: str,
        blocking: bool,
    ) -> None:
        """`_ask()`, with the task's one question at a time kept:
        - a blocking ask blocks the task on the open question it already has (a stall is a stall
          however the question got there), and asks nothing new;
        - the bot's wait is asked once per task, whatever became of the question after it (a wait
          re-read every tick would otherwise ask again as soon as it was answered)."""
        questions = stored.QuestionRecords(self._records)
        if blocking:
            open_ones = await questions.questions(task.project, to=None, task=task.key)
            if open_ones:
                await asked.block_with(
                    questions,
                    project=task.project,
                    task=task.key,
                    question=open_ones[0],
                    asked_by=name,
                    why=title,
                    clock=self._clock,
                )
                return
            if task.state == BLOCKED:
                # (A person blocked it, or its question was closed: it waits already, so nothing
                # is asked — but why it is waiting now is written where its history is.)
                await stored.NoteRecords(self._records).system(OwnerKind.TASK, task.id, title)
                return
        else:
            ever = await questions.questions(task.project, state=None, to=None, task=task.key)
            if any(one.title == title for one in ever):
                return
        await self._ask(name, task, title=title, text=text, blocking=blocking)

    async def _turn(
        self, agent: stored.Agent, session: stored.AgentSession, prompt: str
    ) -> Ran | None:
        """Send one turn: `Turns.one`, the same turn `orch_send` makes (27.9), waiting for the
        session's lease (the loop has a turn to make, so it waits rather than skip it).

        None when another holder had the session's turn for longer than `TURN_WAIT`: that turn is
        not this one's, so nothing is said, nothing failed, and the loop comes back to it — a
        session another process is turning is not a session this one may fail, end or count."""
        return await self._turns_made.one(agent, session, prompt)

    async def _retried(self, agent: stored.Agent, session: stored.AgentSession, why: str) -> bool:
        """A turn that failed: retried after a backoff, and after `FAILURES` tries the session is
        `failed` and its task waits for a person (the card's 6). True when it may be tried again.

        The wait is the loop's, not a turn's: a retry does not hold one of the `max_agents_running`
        places while it waits."""
        sessions = stored.SessionRecords(self._records)
        current = await sessions.session(session.id)
        if current is None or current.state is SessionState.ENDED:
            return False  # (a person stopped it: it is not retried)
        session = current
        failures = session.failures + 1
        if failures < FAILURES:
            await sessions.save_session(
                session.model_copy(update={"failures": failures, "state": SessionState.IDLE})
            )
            await self._clock.sleep(BACKOFF * failures)
            return True
        session = await sessions.save_session(
            session.model_copy(update={"failures": failures, "state": SessionState.FAILED})
        )
        await self._live(
            "orch.session.failed",
            {
                "agent": session.agent,
                "session": str(session.id),
                "task": session.task,
                "why": why,
            },
            dedupe=f"{session.id}:{session.turns}",
        )
        task = await self._task_of(session)
        if task is not None:
            # (A failed session is what only a person can look into: 28.1's question, blocking.)
            said = f"{agent.name}'s session failed: {why}"
            await self._ask_once(agent.name, task, title=said, text=said, blocking=True)
        await self._end(agent, session)
        return False

    async def _task_of(self, session: stored.AgentSession) -> stored.Task | None:
        """The task a session is on, or None when there is none (it was deleted).

        Its key is looked up in the session's own project: two projects may each have a task
        `1.1`, and a session is never moved to the other one's."""
        if not session.task:
            return None
        tasks = stored.TaskRecords(self._records)
        projects = [session.project] if session.project else await self._projects_of_any()
        for project in projects:
            found = await tasks.task(project, session.task)
            if found is not None:
                return found
        return None

    async def _projects_of_any(self) -> list[str]:
        """Every project udl has, by name."""
        return [one.name for one in await stored.ProjectRecords(self._records).projects()]

    async def _end(self, agent: stored.Agent, session: stored.AgentSession) -> None:
        """A session that is done with its task: ended, so the loop takes the next one (its
        harness is told too, so nothing it was doing goes on)."""
        sessions = stored.SessionRecords(self._records)
        if session.state is not SessionState.ENDED:
            ended = await sessions.save_session(
                session.model_copy(update={"state": SessionState.ENDED})
            )
            await self._live(
                "orch.session.ended",
                {
                    "agent": ended.agent,
                    "session": str(ended.id),
                    "task": ended.task,
                    "state": str(session.state),
                },
                dedupe=f"{ended.id}:{ended.turns}",
            )
        # (The harness is told whichever ended it — a stop already made is one it answers at
        # once — and only its answer frees the folder: a harness udl cannot stop may still be
        # running in it, so the worktree stays where it is.)
        stopped = await self._stopped(agent, session)
        if stopped:
            await self._let_go(session)
        self._harnesses.ended(agent.host, agent.runner, session.ref.id)

    async def _stopped(self, agent: stored.Agent, session: stored.AgentSession) -> bool:
        """Whether the session's harness has stopped it: a runner udl cannot reach, or a stop it
        refuses, is logged and answered `False` (the next turn's end tries again)."""
        try:
            runner = await self._harnesses.runner_for(
                agent.host, agent.runner, session.ref.id, session.sign_in
            )
            await runner.stop(session.ref)
        except PluginError, UDLError:
            log.warning("stopping %s's session failed", agent.name, exc_info=True)
            return False
        return True

    async def _let_go(self, session: stored.AgentSession) -> None:
        """A merged task's worktree and branch, taken away now that its session has ended
        (28.6a): the merge kept them because the session was running in them, and nothing else
        takes them away. It never keeps a session from ending — the release notes what went
        wrong — and a task that is not merged, or has no worktree, is left alone."""
        if self._release is None:
            return
        task = await self._task_of(session)
        if task is None:
            return
        try:
            await self._release(task)
        except PluginError, UDLError:
            log.warning("%s's worktree was not let go", task.key, exc_info=True)

    async def _live(self, event_type: str, data: Mapping[str, object], *, dedupe: str) -> None:
        """Publish one of the session's live events (publish: one that cannot be is logged)."""
        await publish(self._events, event_type, data, dedupe=dedupe)


# ---------------------------------------------------------------------------------------------
# One turn (the loop's, and a person's typed one)
# ---------------------------------------------------------------------------------------------

_LOCKS: Final[WeakValueDictionary[tuple[int, UUID], asyncio.Lock]] = WeakValueDictionary()
"""Each session's turn lock, per event loop (a lock belongs to the loop that first awaited it,
and a process may run more than one): the dispatcher's loop and a person's typed turn
(`orch_send`, 27.9) take the same one, so two turns are never in one session at once.

It is weak: a turn holds its lock while it runs (and a turn waiting for it holds it too), so two
turns of one session always meet on one lock, and a session nobody is turning leaves none behind
— the table does not grow with every session the process has ever sent a turn to."""


def turn_lock(session: UUID) -> asyncio.Lock:
    """The lock a session's turns share in this process, one per event loop (a lock belongs to
    the loop that first awaited it, and a process may run more than one).

    It is weak: a turn holds its lock while it runs, and a turn waiting for it holds it too, so
    two turns of one session always meet on one lock, while a session nobody is turning leaves
    none behind — the table does not grow with every session the process has ever turned."""
    return _LOCKS.setdefault((id(asyncio.get_running_loop()), session), asyncio.Lock())


TURN_TTL: Final = timedelta(minutes=5)
"""How long a turn's lease holds without a renewal (a turn renews it while it runs)."""

TURN_WAIT: Final = timedelta(minutes=10)
"""How long a turn waits for another holder's before it gives up: a turn may be long, but the
loop comes back to it, and a wait with no end is a hang."""


class TurnLease:
    """One session's turn, held across processes (27.9): a `Lease` named `orch-turn:<session>`,
    the way a gate's lane is `orch-gate:<host>:<n>` (27.5, 27.12), so a person's typed turn (in
    the CLI's process) and the loop's (in `udl serve`) never run one session at once.

    `held()` takes it — waiting for it, or not — and gives it back however the turn ends, renewing
    it while the turn runs: a process that dies mid-turn lets the next one in when its lease
    expires, so a restart's turn still starts."""

    RETRY: Final = timedelta(seconds=2)
    """How long to wait before asking for the turn again (a turn is minutes long: twice a second
    would be noise on the database)."""

    def __init__(
        self,
        database: DBManager,
        *,
        session: UUID,
        holder: str,
        clock: Clock,
        ttl: timedelta = TURN_TTL,
    ) -> None:
        self._db = database
        self._name = f"orch-turn:{session}"
        self._holder = holder
        self._clock = clock
        self._ttl = ttl

    @property
    def name(self) -> str:
        """The lease it takes (what a session's turn is, when it is looked for)."""
        return self._name

    async def claim(self) -> bool:
        """Take the lease if nobody else holds it (or the holder's lease has expired)."""
        return await self._db.claim_lease(self._name, self._holder, self._ttl) is not None

    async def take(self, *, within: timedelta = TURN_WAIT) -> bool:
        """Wait up to `within` for the lease, and say whether it is this holder's (a turn that
        gives up is one the loop comes back to, not one that hangs)."""
        deadline = self._clock.now() + within
        while not await self.claim():
            if self._clock.now() >= deadline:
                return False
            await pause(self._clock, self.RETRY)
        return True

    async def release(self) -> None:
        """Give the lease back (nothing when it is not the holder's any more)."""
        await self._db.release_lease(self._name, self._holder)

    async def _renew(self) -> None:
        """Keep the lease while the turn runs: a turn may take longer than its ttl, and a lease
        that ran out is one another turn can take.

        Its own end is not the turn's: it is cancelled when the turn is done, and it says so
        itself rather than leaving a `CancelledError` for the turn to swallow (which would swallow
        the turn's own cancellation too)."""
        every = self._ttl / 3
        try:
            while True:
                await pause(self._clock, every)
                await self.claim()
        except asyncio.CancelledError:
            return

    @asynccontextmanager
    async def held(self, *, wait: bool = True) -> AsyncGenerator[bool]:
        """The lease, for as long as the block runs: yielded False when another holder has it and
        this turn will not wait for it."""
        if wait:
            if not await self.take():
                yield False
                return
        elif not await self.claim():
            yield False
            return
        keeping = asyncio.create_task(self._renew())
        try:
            yield True
        finally:
            keeping.cancel()
            try:
                # (`return_exceptions`, so a renewal cancelled before it ever ran is not this
                # turn's `CancelledError` — while this turn's own cancellation still is.)
                await asyncio.gather(keeping, return_exceptions=True)
            finally:
                await self.release()


@dataclass(frozen=True, slots=True)
class Ran:
    """What a turn did: how it ended, whether it said anything at all, the turn it ran as (read
    under the lock, not from the caller's snapshot), and whether it started — a turn that never
    started (the session was gone or ended, or another holder kept its lease) told nothing."""

    outcome: Outcome
    spoke: bool
    turn: int
    started: bool = True


@dataclass(slots=True)
class Telling:
    """What a prompt says it told, written once its turn has run rather than when the prompt is
    built: a turn that never starts — another process had the session's turn — told nothing, so
    an answer it carried is still to be delivered and its news is still new (27.9)."""

    questions: list[stored.Question] = field(default_factory=list[stored.Question])
    """The answers it carries, to be marked delivered."""

    jobs: list[stored.GateJob] = field(default_factory=list[stored.GateJob])
    """The ended gate jobs it carries, to be marked told once the turn has run."""

    last_text: str = ""
    """What the session is to remember it was told (empty when the prompt said nothing new)."""


class Turns:
    """A session's turns, as the dispatcher's loop runs them (27.7): the numbering, the
    transcript and the live events, what a turn cost, and what its end means.

    `orch_send` (27.9) runs a person's typed turn through this too, so it is the same turn the
    loop makes — and a turn never overwrites a session a person ended while it ran."""

    def __init__(
        self,
        *,
        records: AppRecords,
        events: AppEvents,
        harnesses: Harnesses,
        clock: Clock,
        settings: OrchSettings,
        place: asyncio.Semaphore | None = None,
        database: DBManager | None = None,
        free_usage: dict[str, usage_of.FreeUsage] | None = None,
    ) -> None:
        self._records = records
        self._events = events
        self._harnesses = harnesses
        self._clock = clock
        self._settings = settings
        self._place = place
        """The dispatcher's `max_agents_running` places; None for a turn nobody queued."""
        self._database = database
        """Where a turn's cross-process lease is kept (None for a `Turns` of tests that do not
        need one: a turn in one process only)."""
        self._free_usage = {} if free_usage is None else free_usage
        """The free providers' usage, shared with the dispatcher's tick (44.1)."""
        self._holder = f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:8]}"
        """Who holds this `Turns`' turns: unique to the process and to it, so a second `Turns` in
        one process is a second holder — as another process's is — and the lease tells them
        apart."""

    async def one(
        self, agent: stored.Agent, session: stored.AgentSession, prompt: str, *, wait: bool = True
    ) -> Ran | None:
        """Send one turn and stream it: its events into the transcript and the live events, and
        what its end says into the session — and whether it said anything at all (a turn that
        never started said nothing).

        The session's turn is held twice over: by this process's lock, and by a lease across
        processes (27.9), so the loop's turn and a person's typed one never run one session at
        once. A turn that does not wait (`orch_send`) is None when another holder has it."""
        async with self._leased(session.id, wait=wait) as held:
            if not held:
                return None
            # (The lease first: a turn that will not wait is refused before it queues on this
            # process's own lock, where the holder may be a turn in this very process.)
            async with turn_lock(session.id):
                if self._place is None:
                    return await self._one_turn(agent, session, prompt)
                async with self._place:  # (at most `max_agents_running` turns at once)
                    return await self._one_turn(agent, session, prompt)

    @asynccontextmanager
    async def _leased(self, session: UUID, *, wait: bool) -> AsyncGenerator[bool]:
        """The session's turn, held across processes for as long as the block runs (yielded False
        when another holder has it and this turn will not wait)."""
        if self._database is None:
            yield True
            return
        lease = TurnLease(self._database, session=session, holder=self._holder, clock=self._clock)
        async with lease.held(wait=wait) as held:
            yield held

    async def _one_turn(
        self, agent: stored.Agent, session: stored.AgentSession, prompt: str
    ) -> Ran:
        """One turn, streamed (what `one` does once it has the session and its place).

        The session is read again here, under the lock: a turn that ended it (or a person who
        stopped it) while this one waited leaves it `ENDED`, and this turn does not start — and
        the number it runs as is the one it read, not the caller's snapshot."""
        sessions = stored.SessionRecords(self._records)
        current = await sessions.session(session.id)
        if current is None:
            return Ran(Outcome.STOPPED, False, session.turns, False)  # (gone: nothing to say)
        if current.state is SessionState.ENDED:
            return Ran(Outcome.STOPPED, False, current.turns, False)
        # (The lock and the lease are what say a turn is already in it, in this process and in
        # another; the stored state says it too — `orch_send` refuses a RUNNING session. A record
        # that still says RUNNING after a restart is a turn that never ended, and this one takes
        # it over.)
        session = await sessions.save_session(
            current.model_copy(update={"state": SessionState.RUNNING})
        )
        ended: TurnEnded | None = None
        limited: RunnerLimited | None = None
        failed: RunnerFailed | None = None
        spoke = False
        try:
            runner = await self._harnesses.runner_for(
                agent.host, agent.runner, session.ref.id, session.sign_in
            )
            async for said in runner.send(session.ref, prompt):
                event = an_event(said)
                spoke = True
                await self._said(agent, session, event)
                if isinstance(event, TurnEnded):
                    ended = event
                    break
                if isinstance(event, RunnerLimited):
                    limited = event
                elif isinstance(event, RunnerFailed):
                    failed = event
        except (PluginError, UDLError) as error:
            failed = RunnerFailed(message=str(error))
            ended = TurnEnded(reason=TurnReason.ERROR, text=str(error))
        outcome = await self._ended(agent, session, ended, limited=limited, failed=failed)
        return Ran(outcome, spoke, session.turns)

    async def _saved(
        self, session: stored.AgentSession, **changes: object
    ) -> stored.AgentSession | None:
        """The session saved with `changes`, from what is stored now — or None when a person
        ended it while the turn ran (a stop wins over what the turn was about to write)."""
        sessions = stored.SessionRecords(self._records)
        current = await sessions.session(session.id)
        if current is None or current.state is SessionState.ENDED:
            return None
        return await sessions.save_session(current.model_copy(update=changes))

    async def _said(
        self, agent: stored.Agent, session: stored.AgentSession, event: AnAgentEvent
    ) -> None:
        """One thing the runner said: its transcript record, its live event, and what it cost."""
        sessions = stored.SessionRecords(self._records)
        said = await sessions.save_event(
            stored.SessionEvent(
                agent=agent.name, session=session.id, turn=session.turns, event=event
            )
        )
        # (Its own record's id: two things said in one turn are two events, even when they say
        # the same, and the same thing said again after a restart is not the last run's repeat.)
        await self.live(
            "orch.session.event",
            {
                "agent": session.agent,
                "session": str(session.id),
                "task": session.task,
                "turn": session.turns,
                "kind": event.kind,
            },
            dedupe=str(said.id),
        )
        if isinstance(event, Usage):
            current = await sessions.session(session.id)
            if current is None or current.state is SessionState.ENDED:
                return
            await self._saved(
                current,
                tokens_in=current.tokens_in + event.input_tokens,
                tokens_out=current.tokens_out + event.output_tokens,
                cost=event.cost if event.cost is not None else current.cost,
            )

    async def _choose_for(
        self, agent: stored.Agent, session: stored.AgentSession
    ) -> models.Use | models.Wait:
        """Which model the agent should run now (44.1), from its outages and allowances."""
        return await choose_model(
            self._records,
            self._settings,
            agent,
            self._clock,
            current_model=session.model or agent.model,
            cache=self._free_usage,
        )

    async def _ended(
        self,
        agent: stored.Agent,
        session: stored.AgentSession,
        ended: TurnEnded | None,
        *,
        limited: RunnerLimited | None,
        failed: RunnerFailed | None,
    ) -> Outcome:
        """What a turn's end means for the session (44.1): a long limit, a limit with no time or
        a model gone writes a `ModelOutage`, and if another model may run the outcome is
        `SWITCH`; otherwise it is `LIMITED` with the earliest `Wait.until`, or a failure retried
        as before."""
        sessions = stored.SessionRecords(self._records)
        if limited is not None or (ended is not None and ended.reason is TurnReason.LIMITED):
            until = limited.until if limited is not None else None
            why = (
                limited.message
                if limited is not None
                else (ended.text if ended is not None else "")
            )
            now = self._clock.now()
            current_model = session.model or agent.model
            sign_ins = sign_ins_of(agent)
            if len(sign_ins) <= 1 and (until is None or until - now >= agent.fallback_after):
                await stored.ModelOutageRecords(self._records).record(
                    agent.name,
                    current_model,
                    until=until if until is not None else now + agent.fallback_retry,
                    why=why,
                    since=now,
                )
            current = await sessions.session(session.id)
            if current is None or current.state is SessionState.ENDED:
                return Outcome.STOPPED
            current_sign_in = current.sign_in or "Default"
            self._harnesses.limited(
                agent.host,
                agent.runner,
                until if until is not None else now + agent.fallback_retry,
                current_sign_in,
            )
            sign_wait: datetime | None = None
            if len(sign_ins) > 1 and current_sign_in in sign_ins:
                following, sign_wait = await next_sign_in(
                    self._harnesses, self._clock, agent, current_sign_in
                )
                if following is not None and following != current_sign_in:
                    return Outcome.SWITCH
                if following is None:
                    if sign_wait is None:
                        task = await stored.TaskRecords(self._records).task(
                            session.project, session.task
                        )
                        if task is not None:
                            await _say_sign_in_removed(self._records, agent, task)
                    await stored.ModelOutageRecords(self._records).record(
                        agent.name,
                        current_model,
                        until=until if until is not None else now + agent.fallback_retry,
                        why=why,
                        since=now,
                    )
            picked = await self._choose_for(agent, current)
            if isinstance(picked, models.Use) and picked.model != current_model:
                return Outcome.SWITCH
            waits = [
                one
                for one in (
                    sign_wait,
                    picked.until if isinstance(picked, models.Wait) else None,
                )
                if one is not None
            ]
            wait_until = min(waits) if waits else until
            if sign_wait is None:
                self._harnesses.limited(agent.host, agent.runner, wait_until, current_sign_in)
            session = (
                await self._saved(
                    current,
                    state=SessionState.LIMITED,
                    limited_until=wait_until,
                    limits=current.limits + 1,
                )
                or current
            )
            await self.live(
                "orch.agent.limited",
                {
                    "agent": session.agent,
                    "session": str(session.id),
                    "until": wait_until.isoformat() if wait_until is not None else None,
                },
                dedupe=f"{session.id}:{session.limits}",
            )
            return Outcome.LIMITED
        if failed is not None or (ended is not None and ended.reason is TurnReason.ERROR):
            why = (
                failed.message if failed is not None else (ended.text if ended is not None else "")
            )
            if failed is not None and failed.model_gone:
                now = self._clock.now()
                current_model = session.model or agent.model
                await stored.ModelOutageRecords(self._records).record(
                    agent.name,
                    current_model,
                    until=now + agent.fallback_retry,
                    why=why,
                    since=now,
                )
                current = await sessions.session(session.id)
                if current is None or current.state is SessionState.ENDED:
                    return Outcome.STOPPED
                picked = await self._choose_for(agent, current)
                if isinstance(picked, models.Use) and picked.model != current_model:
                    return Outcome.SWITCH
                wait_until = (
                    picked.until if isinstance(picked, models.Wait) else now + agent.fallback_retry
                )
                session = (
                    await self._saved(
                        current,
                        state=SessionState.LIMITED,
                        limited_until=wait_until,
                        limits=current.limits + 1,
                    )
                    or current
                )
                await self.live(
                    "orch.agent.limited",
                    {
                        "agent": session.agent,
                        "session": str(session.id),
                        "until": wait_until.isoformat(),
                    },
                    dedupe=f"{session.id}:{session.limits}",
                )
                return Outcome.LIMITED
            if await self._saved(session, last_error=why) is None:
                return Outcome.STOPPED
            return Outcome.RETRY
        if (
            await self._saved(
                session,
                state=SessionState.IDLE,
                turns=session.turns + 1,
                failures=0,
            )
            is None
        ):
            return Outcome.STOPPED
        return Outcome.DONE

    async def live(self, event_type: str, data: Mapping[str, object], *, dedupe: str) -> None:
        """Publish one of the session's live events (publish: one that cannot be is logged)."""
        await publish(self._events, event_type, data, dedupe=dedupe)


async def publish(
    events: AppEvents, event_type: str, data: Mapping[str, object], *, dedupe: str
) -> None:
    """Publish one of a session's live events, as its own type has it (one that cannot be
    published is logged, never fatal: the transcript is the record).

    Its dedupe key is something stored and unique (`dedupe`: a record's id, a session and its
    turn), never what the event says and never a count: the bus drops a repeat, so a key from
    what was said would drop two of the same thing in one turn, and a key that counted from 0
    would make this run's first events the last run's repeats."""
    try:
        payload: JsonObject = {name: _plain(value) for name, value in data.items()}
        await events.emit(event_type, payload, dedupe_key=f"{event_type}:{dedupe}")
    except (PluginError, UDLError) as error:
        log.warning("publishing %s: %s", event_type, error)


def _address(host: str) -> str:
    """`host` as a URL's host: an IPv6 address goes in brackets (`http://[::1]:8000`)."""
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def _plain(value: object) -> JsonValue:
    """`value` as JSON holds it."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _system(role: Role) -> Principal:
    """udl's own principal for a move it makes on its own account (never a person's, never an
    agent's: assigning a queued task to the agent that takes it is the queue's bookkeeping, while
    the start of the work is the agent's, `_starting`)."""
    return Principal(kind="system", role=role)


def _starting(agent: stored.Agent) -> Principal:
    """The principal a dispatcher's start is: the agent's own (it is the one who starts working),
    with the role the table calls it."""
    return Principal(kind="agent", name=agent.name, role="start")
