"""
---------------
- queue.py -
---------------

Agents' queues (27.3, the card's second bullet): what an agent is to work, in the order it works
it.

A task on a queue is `queued` and assigned to an agent; its `position` is its place, and a
queue's positions are dense (0, 1, 2 …) so the order is read from them alone. `assign()` puts a
task in a queue (at its end, or where it is asked), `reorder()` sets a queue's order to exactly
the keys it is given, and `unassign()` takes a task out of a queue and closes the gap. Each of
them renumbers the queue it changes, so no caller ever sees a gap.

Assigning a task another agent holds moves it: it leaves that agent's queue, a `system` note says
who must stop working on it (26.5), and the dispatcher stops that agent's session (27.7). Every
state change goes through `orch.transitions.move()`, so a task a role may not move is refused
here too.

A person's task (`task_kind` `human`) is assigned to `user:<handle>` and appears in that person's
own list, never in an agent's queue (28.2's To action).
"""

# System Imports
import asyncio
import contextlib
from collections.abc import AsyncGenerator, Sequence
from weakref import WeakKeyDictionary

# Local Imports
from udl.db.records import Record
from udl.errors import DoesNotExist, NotAllowed
from udl.plugins.apps.orch import actions, names, transitions
from udl.plugins.apps.orch.models import (
    IN_PROGRESS,
    MOVED,
    OPEN,
    QUEUED,
    NoteKind,
    OwnerKind,
    Principal,
    Role,
)
from udl.plugins.apps.orch.records import (
    AgentRecords,
    HumanAction,
    Note,
    Task,
    TaskRecords,
    move_note,
)

__all__ = ["assign", "next_task", "queue_of", "reorder", "unassign"]

_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, str], asyncio.Lock]] = (
    WeakKeyDictionary()
)
"""One lock per (project, assignee) queue, per event loop: two calls in this udl cannot
interleave the read of a queue with the write that renumbers it (another udl's can, so a batch is
all or nothing on the database's side: 27.3a). A loop's locks go when the loop does, so a test's
loop does not keep a lock a later one would wait on, and a queue is one entry while it is used."""


def _lock(project: str, agent: str) -> asyncio.Lock:
    """The lock of one queue (made the first time this event loop asks for it)."""
    held = _locks.setdefault(asyncio.get_running_loop(), {})
    key = (project, agent)
    found = held.get(key)
    if found is None:
        found = held[key] = asyncio.Lock()
    return found


@contextlib.asynccontextmanager
async def _locked(*queues: tuple[str, str]) -> AsyncGenerator[None]:
    """These queues held, in one fixed order (by key), for as long as the block runs.

    A reassign changes two queues and takes both; taken in the callers' order instead, two
    opposite reassigns (A→B and B→A) would wait on each other forever."""
    async with contextlib.AsyncExitStack() as held:
        for project, agent in sorted(set(queues)):
            await held.enter_async_context(_lock(project, agent))
        yield


def _by(by: Principal | None, role: Role) -> Principal:
    """Who is moving a task: `by`, or udl itself doing `role` (the queue's own moves)."""
    if by is not None:
        return by if by.role is not None else by.model_copy(update={"role": role})
    return Principal(kind="system", role=role)


async def assign(
    tasks: TaskRecords,
    key: str,
    agent: str,
    *,
    project: str,
    position: int | None = None,
    by: Principal | None = None,
) -> Task:
    """The task called `key` in `agent`'s queue, at `position` (the end, when it is None).

    Raises DoesNotExist when there is no such task, and NotAllowed when `position` is outside its
    queue (0 to its length), when a person's task is given to an agent, and when the task is in a
    state the table does not let a caller move to `queued` (a `ready` task has a PR waiting).
    Assigning a task another agent holds leaves that agent's queue (renumbered), and a system note
    says who must stop.

    The two queues are written in one write, under both of their locks (27.3a): a queue is never
    seen, or stored, half renumbered."""
    agent = names.normalize(agent)
    while True:
        task = await _task(tasks, project, key)
        # (Which queues the write touches is read before the locks are taken; a reassign takes
        # both, in a fixed order.)
        held = _queues_of(project, task, agent)
        async with _locked(*held):
            task = await _task(tasks, project, key)  # (again: it may have moved while we waited)
            if _queues_of(project, task, agent) != held:
                # (It changed hands while this call waited: the queue it is on now is not held,
                # so it is read again and both queues taken, from the start.)
                continue
            return await _assign(tasks, task, agent, project=project, position=position, by=by)


def _queues_of(project: str, task: Task, agent: str) -> list[tuple[str, str]]:
    """The queues an assignment of `task` to `agent` writes: the agent's, and the one it leaves
    (in a fixed order, so two opposite reassigns cannot deadlock)."""
    held = [(project, agent)]
    if task.assignee is not None and names.normalize(task.assignee) != agent:
        held.append((project, task.assignee))
    return sorted(held)


async def _assign(
    tasks: TaskRecords,
    task: Task,
    agent: str,
    *,
    project: str,
    position: int | None,
    by: Principal | None,
) -> Task:
    """`task` put in `agent`'s queue, at `position`, as one write (its two queues' locks held)."""
    key = task.key
    await _check_agent(tasks, task, agent, key=key)
    if (
        task.assignee is not None
        and names.normalize(task.assignee) == agent
        and task.state != QUEUED
    ):
        # (Its session is working the task: putting it back on that queue would leave the
        # session working what is no longer its own, and nobody told to stop.)
        raise NotAllowed(
            f"{key!r} is already {agent}'s, and it is on it ({task.state!r})",
            hint="Unassign it first, or reorder the queue it is on.",
        )
    others = [
        found for found in await queue_of(tasks, project=project, agent=agent) if found.key != key
    ]
    at = len(others) if position is None else position
    if at < 0 or at > len(others):
        raise NotAllowed(
            f"{key!r} cannot go to position {at} of {agent}'s queue",
            hint=f"The positions are 0 to {len(others)} (its end, when it is {len(others)}).",
        )
    stopped = (
        task.assignee
        if task.assignee is not None and names.normalize(task.assignee) != agent
        else None
    )
    # (A reassign is one move, twice: to `moved` for the agent that had it, then to `queued` for
    # the new one, both with the role `move` the table gives that pair.)
    role: Role = "move" if stopped is not None else "assign"
    # (The moves are planned on copies first, so a refusal cannot leave a task half-moved, and
    # each one is noted as it happens: a reassign is queued → moved → queued, not one step.)
    planned = task
    moved_notes: list[Note] = []
    if stopped is not None:
        moved = transitions.move(planned, MOVED, by=_by(by, "move"))
        moved_notes.append(move_note(planned, moved, _by(by, "move")))
        planned = moved
    if planned.state != QUEUED:
        moved = transitions.move(planned, QUEUED, by=_by(by, role))
        moved_notes.append(move_note(planned, moved, _by(by, role)))
        planned = moved
    placed = planned.model_copy(update={"assignee": agent, "position": at})
    order = [*others[:at], placed, *others[at:]]
    writes = _renumbered(order, was=others)
    also: list[Record] = []
    if stopped is not None:
        left = [
            found
            for found in await queue_of(tasks, project=project, agent=stopped)
            if found.key != key
        ]
        writes += _renumbered(left, was=left)
        also.append(_stopped(placed, stopped=stopped, agent=agent))
    said: list[HumanAction] = []
    if placed.task_kind == "human":
        # (A person's task is something only they can do: it is their action from the moment it
        # is theirs, 28.2. The action is planned here and written in the same batch, so a task
        # is never queued without it — the batch is one write, or none.)
        action = await actions.plan_for_task(
            actions.ActionRecords(tasks.records), placed, assignee=agent
        )
        also.append(action)
        said.append(action)
    also.extend(moved_notes)
    saved = await tasks.save_all(writes, also=also)
    for action in said:
        await actions.ActionRecords(tasks.records).say_needed(action)
    return next((one for one in saved if one.id == placed.id), placed)


async def _check_agent(tasks: TaskRecords, task: Task, agent: str, *, key: str) -> None:
    """`agent` may take `task`: an agent there is (27.1), or a named person for a person's task.

    Raises NotAllowed for a blank name, for `user:` with no handle after it, for a person's task
    given to an agent, for a task that is not a person's given to one, and for an agent that is
    not one (a typo would make a queue no dispatcher ever picks up)."""
    if not agent.strip():
        raise NotAllowed(f"{key!r} cannot be assigned to nobody", hint="Name who takes it.")
    if names.is_person(agent):
        if not (names.handle(agent) or "").strip():
            raise NotAllowed(
                f"{key!r} cannot be assigned to {names.PREFIX!r}: a person has a name",
                hint=f"Name the person: {names.PREFIX}<handle>.",
            )
        if task.task_kind != "human":
            raise NotAllowed(
                f"{key!r} is not a person's task: it is an agent's",
                hint=(
                    f"A person's task is a `human` one (28.2's To action); assign {key!r} to "
                    "the agent that does it."
                ),
            )
        return
    if task.task_kind == "human":
        raise NotAllowed(
            f"{key!r} is a person's task: it is assigned to {names.PREFIX}<handle>, not {agent!r}",
            hint=(
                f"A human task is a person's (28.2's To action); assign it to "
                f"{names.PREFIX}<handle>."
            ),
        )
    known = [found.name for found in await AgentRecords(tasks.records).agents()]
    if agent not in known:
        raise NotAllowed(
            f"There is no agent called {agent!r}",
            hint=f"The agents: {', '.join(known) or 'none'} (add it first, 27.1).",
        )


async def reorder(
    tasks: TaskRecords,
    *,
    project: str,
    agent: str,
    keys: Sequence[str],
    by: Principal | None = None,
) -> list[Task]:
    """`agent`'s queue in the order `keys` names, renumbered 0, 1, 2 ….

    Raises NotAllowed when `keys` is not exactly the keys on that queue, each once: a task that
    is not on it is not the reorder's to move, and one it leaves out would be lost. The queue is
    read and written under its lock, in one write (27.3a)."""
    agent = names.normalize(agent)
    async with _locked((project, agent)):
        return await _reorder(tasks, project=project, agent=agent, keys=keys)


async def _reorder(
    tasks: TaskRecords, *, project: str, agent: str, keys: Sequence[str]
) -> list[Task]:
    """`agent`'s queue in the order `keys` names, as one write (its lock held)."""
    queue = await queue_of(tasks, project=project, agent=agent)
    on_it = [found.key for found in queue]
    if sorted(keys) != sorted(on_it):
        missing = [key for key in on_it if key not in keys]
        extra = [key for key in keys if key not in on_it]
        named = [
            *((f"it is missing {', '.join(missing)}",) if missing else ()),
            *((f"{', '.join(extra)} is not on it",) if extra else ()),
            *((f"it names a task twice ({', '.join(_twice(keys))})",) if _twice(keys) else ()),
        ]
        raise NotAllowed(
            f"{agent}'s queue cannot be reordered by {', '.join(keys) or 'nothing'}: "
            f"{'; '.join(named)}",
            hint=f"Its queue is {', '.join(on_it) or 'empty'}.",
        )
    by_key = {found.key: found for found in queue}
    return await _place(tasks, [by_key[key] for key in keys])


async def unassign(
    tasks: TaskRecords, *, project: str, key: str, by: Principal | None = None
) -> Task:
    """The task called `key`, taken out of its agent's queue: back to `open`, and nobody's.

    Raises DoesNotExist when there is no such task, and NotAllowed when it is nobody's (there is
    no queue to leave) or is not `queued` (a task an agent is on is stopped first, 27.7). The
    queue is read and written under its lock, in one write (27.3a)."""
    while True:
        task = await _task(tasks, project, key)
        held = (project, _on_a_queue(task, key=key))
        async with _locked(held):
            task = await _task(tasks, project, key)  # (again: it may have moved while we waited)
            if (project, _on_a_queue(task, key=key)) != held:
                # (It changed hands while this call waited: the queue it is on now is not held,
                # so it is read again and that one taken, from the start.)
                continue
            return await _unassign(tasks, task, project=project, key=key, by=by)


def _on_a_queue(task: Task, *, key: str) -> str:
    """`task`'s assignee. Raises NotAllowed when it is nobody's (there is no queue to leave)."""
    if task.assignee is None:
        raise NotAllowed(
            f"{key!r} is nobody's to unassign",
            hint="A task that is not on a queue leaves none.",
        )
    return task.assignee


async def _unassign(
    tasks: TaskRecords, task: Task, *, project: str, key: str, by: Principal | None
) -> Task:
    """`task`, off its agent's queue (whose lock the caller holds), in one write."""
    agent = _on_a_queue(task, key=key)
    if task.state != QUEUED:
        raise NotAllowed(
            f"{key!r} cannot leave a queue from {task.state!r}",
            hint="Only a queued task is taken off its queue.",
        )
    freed = transitions.move(task, OPEN, by=_by(by, "assign")).model_copy(
        update={"assignee": None, "position": None}
    )
    left = [
        found for found in await queue_of(tasks, project=project, agent=agent) if found.key != key
    ]
    also: list[Record] = []
    if freed.task_kind == "human":
        # (The action it had is nobody's now: it goes back to `open` and off the person's list,
        # so a task nobody holds is not still on someone's To action, 28.2. It is written in
        # the queue's own batch, like its assignment.)
        stored = actions.ActionRecords(tasks.records)
        for found in await stored.actions(project, state=OPEN, task=freed.key):
            also.append(found.model_copy(update={"assignee": None}))
    also.append(move_note(task, freed, _by(by, "assign")))
    saved = await tasks.save_all([freed, *_renumbered(left, was=left)], also=also)
    return saved[0]


async def queue_of(tasks: TaskRecords, *, project: str, agent: str) -> list[Task]:
    """`agent`'s queue: its queued tasks, in the order it works them (by position)."""
    queued = await tasks.tasks(project, assignee=agent, state=QUEUED)
    return sorted(
        queued, key=lambda found: (found.position is None, found.position or 0, found.key)
    )


async def next_task(tasks: TaskRecords, *, project: str, agent: str) -> Task | None:
    """What `agent` is on: the task it is in progress on, else the first on its queue, or None
    when it has nothing to do."""
    working = await tasks.tasks(project, assignee=agent, state=IN_PROGRESS)
    if working:
        return sorted(
            working, key=lambda found: (found.position is None, found.position or 0, found.key)
        )[0]
    queued = await queue_of(tasks, project=project, agent=agent)
    return queued[0] if queued else None


async def _place(tasks: TaskRecords, order: Sequence[Task]) -> list[Task]:
    """`order`, stored as a queue: each task at its index, and only the ones that moved saved —
    all of them in one write, so a queue is never stored half renumbered (27.3a)."""
    moved = _renumbered(order, was=order)
    if not moved:
        return list(order)
    saved = {task.id: task for task in await tasks.save_all(moved)}
    return [saved.get(task.id, task) for task in order]


def _renumbered(order: Sequence[Task], *, was: Sequence[Task]) -> list[Task]:
    """`order` at its places, keeping only the tasks that are not stored as they are here (a write
    bumps a record's `updated_at`, and on MongoDB it is one more document in the transaction). A
    task that `was` does not have — the one just placed — is always kept."""
    stored = {one.id: one for one in was}
    kept: list[Task] = []
    for index, one in enumerate(order):
        placed = one.model_copy(update={"position": index})
        if placed != stored.get(one.id):
            kept.append(placed)
    return kept


def _stopped(task: Task, *, stopped: str, agent: str) -> Note:
    """The system note that says `stopped` must stop working on `task` (26.5): it was moved to
    `agent`'s queue, and its session is the dispatcher's to stop (27.7)."""
    return Note(
        owner_kind=OwnerKind.TASK,
        owner=task.id,
        note_kind=NoteKind.SYSTEM,
        text=f"Moved to {agent}'s queue: {stopped} must stop working on it.",
        author="udl",
    )


async def _task(tasks: TaskRecords, project: str, key: str) -> Task:
    """The task called `key` of `project`. Raises DoesNotExist when there is none."""
    found = await tasks.task(project, key)
    if found is None:
        raise DoesNotExist(f"There is no task called {key!r} in {project!r}")
    return found


def _twice(keys: Sequence[str]) -> list[str]:
    """The keys `keys` names more than once."""
    seen: set[str] = set()
    twice: list[str] = []
    for key in keys:
        if key in seen and key not in twice:
            twice.append(key)
        seen.add(key)
    return twice
