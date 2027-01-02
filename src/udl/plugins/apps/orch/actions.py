"""
-----------------
- actions.py -
-----------------

Human actions (28.2): something only a person can do, with a result line — what human-comms.md's
"To action" section is today, as records.

An action is `now`, `after` a task, or `later`. One that waits `after` a task becomes `now` when
that task merges (`become_now()`, which 28.3 calls on a merge). A person's task (`task_kind`
`human`) has an action from the moment it is assigned to `user:<handle>` (`for_task()`), and
finishing that action moves the task to `merged`: a person's work is done when they say it is,
not when a PR merges.

`finish()` writes its result as a note on the task the action is about (26.5), so what a person
did is in the task's history like everything else.
"""

# System Imports
import asyncio
import logging
from weakref import WeakKeyDictionary, WeakValueDictionary

# Package Imports
from pydantic import JsonValue

# Local Imports
from udl.db.records import Record, RecordQuery
from udl.errors import DoesNotExist, NotAllowed
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import names, transitions
from udl.plugins.apps.orch import queue as queues
from udl.plugins.apps.orch.corrections import in_a_line, with_why
from udl.plugins.apps.orch.events import (
    ACTION_DROPPED,
    ACTION_FINISHED,
    ACTION_NEEDED,
    ACTION_REOPENED,
    ActionDropped,
    ActionFinished,
    ActionNeeded,
    ActionReopened,
)
from udl.plugins.apps.orch.models import (
    AFTER,
    BLOCKED,
    CANCELLED,
    DONE,
    MERGED,
    OPEN,
    QUEUED,
    ActionState,
    ActionWhen,
    NoteKind,
    OwnerKind,
    Principal,
    QuestionState,
)
from udl.plugins.apps.orch.records import (
    Counters,
    HumanAction,
    Note,
    NoteRecords,
    Project,
    ProjectRecords,
    QuestionRecords,
    Task,
    TaskRecords,
    matching_values,
    move_note,
)

__all__ = [
    "ACTIONS",
    "ActionRecords",
    "become_now",
    "drop",
    "finish",
    "for_task",
    "set_action",
    "take_over_automation",
    "undo",
]

log = logging.getLogger(__name__)

ACTIONS = "A-"
"""What an action's key is counted from (`A-1`, `A-2` …)."""

_ORDER: dict[ActionWhen, int] = {ActionWhen.NOW: 0, ActionWhen.AFTER: 1, ActionWhen.LATER: 2}
"""The order actions are due in: now, then after, then later."""

_FINISH_LOCKS: WeakKeyDictionary[
    asyncio.AbstractEventLoop, WeakValueDictionary[tuple[str, str], asyncio.Lock]
] = WeakKeyDictionary()
"""One lock per (project, task or action key), per event loop: two to-dos finished at the same
moment on one task cannot both read the other as still open and both leave the task open (45.29).
A loop's locks go when the loop does, as a queue's do."""


def _finish_lock(project: str, subject: str) -> asyncio.Lock:
    """The lock for finishing to-dos about `subject` (a task key, or an action's own key)."""
    held = _FINISH_LOCKS.setdefault(asyncio.get_running_loop(), WeakValueDictionary())
    key = (project, subject)
    found = held.get(key)
    if found is None:
        found = held[key] = asyncio.Lock()
    return found


class ActionRecords:
    """Where orch keeps its human actions: read by project, state, when and person."""

    def __init__(self, records: AppRecords) -> None:
        self._records = records

    @property
    def records(self) -> AppRecords:
        """The records the actions are kept in."""
        return self._records

    async def save_action(self, action: HumanAction) -> HumanAction:
        """Store `action` (by its id, so storing one again replaces it), and say it is needed when
        it is open (28.5): once per action and `when`, so one that becomes due says so again."""
        saved = await self._records.save(action)
        if saved.state is ActionState.OPEN:
            await self.say_needed(saved)
        return saved

    async def say_needed(self, action: HumanAction) -> None:
        """Publish that `action` is a person's to do (28.5), keyed by the action and its `when`:
        the queue says it for the action it writes in its own batch, so a person's task is never
        queued without it."""
        events = self._records.events
        if events is None:
            return
        try:
            await events.emit(
                ACTION_NEEDED.name,
                ActionNeeded(
                    project=action.project,
                    action=action.key,
                    task=action.task or "",
                    when=ActionWhen(action.when).value,
                    assignee=action.assignee or "",
                ),
                dedupe_key=f"action.needed:{action.id}:{ActionWhen(action.when).value}",
            )
        except Exception:
            log.warning("The %s event could not be published", ACTION_NEEDED.name, exc_info=True)

    async def say_finished(self, action: HumanAction, *, by: str) -> None:
        """Publish that `action` was finished (45.17): key, project and by, no text."""
        await self._say_ended(ACTION_FINISHED.name, ActionFinished, action, by=by)

    async def say_dropped(self, action: HumanAction, *, by: str) -> None:
        """Publish that `action` was dropped (45.17): key, project and by, no text."""
        await self._say_ended(ACTION_DROPPED.name, ActionDropped, action, by=by)

    async def say_reopened(self, action: HumanAction, *, by: str) -> None:
        """Publish that `action` is open again (45.45): key, project and by, no text."""
        await self._say_ended(ACTION_REOPENED.name, ActionReopened, action, by=by)

    async def _say_ended(
        self,
        name: str,
        model: type[ActionFinished] | type[ActionDropped] | type[ActionReopened],
        action: HumanAction,
        *,
        by: str,
    ) -> None:
        events = self._records.events
        if events is None:
            return
        try:
            await events.emit(
                name,
                model(project=action.project, action=action.key, by=by),
                # (By its save: one that was opened again is finished a second time.)
                dedupe_key=f"{name}:{action.id}:{action.updated_at.isoformat()}",
            )
        except Exception:
            log.warning("The %s event could not be published", name, exc_info=True)

    async def action(self, project: str, key: str) -> HumanAction | None:
        """The action called `key` of `project`, or None when there is none."""
        found = await self._records.list(
            HumanAction, RecordQuery(where={"project": project, "key": key})
        )
        return found[0] if found else None

    async def actions(
        self,
        project: str,
        *,
        state: ActionState | str | None = OPEN,
        when: ActionWhen | str | None = None,
        assignee: str | None = None,
        task: str | None = None,
    ) -> list[HumanAction]:
        """The actions of `project` that match what is given, due first (now, after, later),
        then oldest first. `state` is None for every state."""
        where: dict[str, JsonValue] = {"project": project}
        if task is not None:
            where["task"] = task
        if assignee is None:
            found = await self._records.list(HumanAction, RecordQuery(where=where))
        else:
            found: list[HumanAction] = []
            values: list[str] = await matching_values(self._records, assignee)
            for value in values:
                found.extend(
                    await self._records.list(
                        HumanAction, RecordQuery(where={**where, "assignee": value})
                    )
                )
        if state is not None:
            found = [action for action in found if action.state == state]
        if when is not None:
            found = [action for action in found if action.when == when]
        return sorted(
            found, key=lambda action: (_ORDER[ActionWhen(action.when)], action.created_at)
        )


async def set_action(
    actions: ActionRecords,
    *,
    project: str,
    title: str,
    text: str = "",
    when: ActionWhen | str = ActionWhen.NOW,
    after: str | None = None,
    task: str | None = None,
    assignee: str | None = None,
) -> HumanAction:
    """Add an action to `project`, with the next `A-` number. Raises DoesNotExist when the
    project is not there, and NotAllowed for a `when` that does not match what it waits for, or
    for an assignee that is an agent (an action is a person's)."""
    planned = await plan_action(
        actions,
        project=project,
        title=title,
        text=text,
        when=when,
        after=after,
        task=task,
        assignee=assignee,
    )
    return await actions.save_action(planned)


async def take_over_automation(records: AppRecords, action: str) -> HumanAction | None:
    """Ask the admins of the first project (by name) to take over an automation whose owner
    can no longer run it: one open To action per automation while it stays open."""
    projects = sorted(await records.list(Project), key=lambda one: one.name)
    if not projects:
        return None
    title = f"Take over automation {action!r}"
    open_actions = await records.list(HumanAction, RecordQuery(where={"state": ActionState.OPEN}))
    if any(one.title == title for one in open_actions):
        return None
    return await set_action(
        ActionRecords(records),
        project=projects[0].name,
        title=title,
        text=(
            f"The person who saved the automation {action!r} can no longer run it. "
            "Give it a new owner, or change what it runs as."
        ),
        when=ActionWhen.NOW,
        after=None,
        task=None,
        assignee=None,
    )


async def plan_action(
    actions: ActionRecords,
    *,
    project: str,
    title: str,
    text: str = "",
    when: ActionWhen | str = ActionWhen.NOW,
    after: str | None = None,
    task: str | None = None,
    assignee: str | None = None,
) -> HumanAction:
    """The action `set_action` would store, with its `A-` number already claimed, and not
    stored: what a caller that writes a task in one batch carries in it (28.2's review: a
    person's task and its action are one write, not two).

    The claim is its own write — a compare-and-set on the counter, which a batch cannot take —
    so a caller whose batch then fails has burned a number and written no action."""
    await ProjectRecords(actions.records).require(project)
    due = ActionWhen(when)
    _check_when(due, after=after)
    tasks = TaskRecords(actions.records)
    for named in (task, after):
        if named is not None and await tasks.task(project, named) is None:
            raise DoesNotExist(f"There is no task called {named!r} in {project!r}")
    if assignee is not None:
        assignee = names.normalize(assignee)
        _check_person(assignee)
    number = await Counters(actions.records).claim(project, ACTIONS)
    return HumanAction(
        project=project,
        key=f"{ACTIONS}{number}",
        title=title,
        text=text,
        when=due,
        after=after,
        task=task,
        assignee=assignee,
    )


def _check_when(when: ActionWhen, *, after: str | None) -> None:
    """Raises NotAllowed when `when` and `after` disagree: an action that waits for a task names
    it, and one that does not names none."""
    if when is ActionWhen.AFTER and after is None:
        raise NotAllowed(
            "An action after a task must say after which task",
            hint="Name the task it waits for, by its key (`28.3`), or set it to now or later.",
        )
    if when is not ActionWhen.AFTER and after is not None:
        raise NotAllowed(
            f"An action that is {when.value} does not wait for a task",
            hint="Only an action `after` a task names one.",
        )


def _check_person(assignee: str) -> None:
    """Raises NotAllowed when `assignee` is not a person (`user:<handle>`)."""
    if not names.is_person(assignee):
        raise NotAllowed(
            f"An action is a person's: {assignee!r} is an agent's name",
            hint=f"Assign it to {names.PREFIX}<handle>, or to nobody.",
        )
    if not (names.handle(assignee) or "").strip():
        raise NotAllowed(
            f"An action is a person's: {assignee!r} has no name",
            hint=f"Assign it to {names.PREFIX}<handle>, or to nobody.",
        )


async def become_now(actions: ActionRecords, *, project: str, task: str) -> list[HumanAction]:
    """Every open action waiting `after` the task called `task` is `now` again. Answers with the
    ones that changed (28.3 calls this when a task merges)."""
    waiting = await actions.actions(project, state=OPEN, when=AFTER)
    changed: list[HumanAction] = []
    for action in waiting:
        if action.after != task:
            continue
        changed.append(
            await actions.save_action(
                action.model_copy(update={"when": ActionWhen.NOW, "after": None})
            )
        )
    return changed


async def finish(
    actions: ActionRecords,
    *,
    project: str,
    key: str,
    result: str,
    by: Principal | None = None,
) -> HumanAction:
    """Finish the action called `key`: it is `done`, with `result`, which is written as a note on
    the task it is about — and that task, when it is a person's (`task_kind` `human`) and the
    finished to-do was its last open one, is `merged` (45.29). A to-do of a task already merged,
    done or cancelled still finishes and writes its note; the task stays as it is.

    Raises DoesNotExist when there is no such action, and NotAllowed when it is not open."""
    action = await _action(actions, project=project, key=key)
    if action.state is not ActionState.OPEN:
        raise NotAllowed(
            f"{key!r} is already {action.state.value}",
            hint="Only an open action is finished or dropped.",
        )
    subject = action.task if action.task is not None else action.key
    async with _finish_lock(project, subject):
        action = await _action(actions, project=project, key=key)
        if action.state is not ActionState.OPEN:
            raise NotAllowed(
                f"{key!r} is already {action.state.value}",
                hint="Only an open action is finished or dropped.",
            )
        author = (by.who if by is not None else "") or "human"
        tasks = TaskRecords(actions.records)
        merged: Task | None = None
        made_due: list[HumanAction] = []
        if action.task is not None:
            task = await tasks.task(project, action.task)
            if task is not None:
                await NoteRecords(actions.records).add(
                    Note(
                        owner_kind=OwnerKind.TASK,
                        owner=task.id,
                        note_kind=NoteKind.PROGRESS,
                        text=result,
                        author=author,
                    )
                )
                closed = task.state in (MERGED, DONE, CANCELLED)
                siblings = [
                    one
                    for one in await actions.actions(project, state=OPEN, task=task.key)
                    if one.key != action.key
                ]
                if task.task_kind == "human" and not closed and not siblings:
                    # (A person's task is done when they say it is, and only once its last
                    # open to-do is finished: there is no PR to merge. It leaves their list,
                    # and the list closes up behind it.)
                    merged, person = task, task.assignee
                    moved = await tasks.move(
                        task, MERGED, by=Principal(kind="human", name=author, role="merge")
                    )
                    await tasks.save_task(
                        moved.model_copy(update={"assignee": None, "position": None})
                    )
                    if person is not None:
                        left = await queues.queue_of(tasks, project=project, agent=person)
                        if left:
                            await queues.reorder(
                                tasks,
                                project=project,
                                agent=person,
                                keys=[found.key for found in left],
                            )
                    # (A person's task merges here, with no PR: what waited `after` it is now
                    # due.)
                    made_due = await become_now(actions, project=project, task=task.key)
        saved = await actions.save_action(
            action.model_copy(
                update={
                    "state": ActionState.DONE,
                    "result": result,
                    # (Where the task this merged stood: what `undo()` goes back to.)
                    "task_was": merged.state if merged is not None else None,
                    "task_was_of": merged.assignee if merged is not None else None,
                    "task_waited_on": merged.blocked_on if merged is not None else None,
                    "made_due": [one.key for one in made_due],
                }
            )
        )
        await actions.say_finished(saved, by=author)
        return saved


async def undo(
    actions: ActionRecords,
    *,
    project: str,
    key: str,
    why: str = "",
    by: Principal | None = None,
) -> HumanAction:
    """Open the finished action called `key` again (45.45): it is not done after all. Its task
    keeps the result it was told, with a correction behind it. When finishing it had merged the
    task (a person's, `finish()`), that one goes back to the state and the person it had, at the
    front of their list, and the to-dos that were due only because of that merge wait for it
    again — unless it has moved on since. All of it is one write.

    Raises DoesNotExist when there is no such action, and NotAllowed when it is not done."""
    action = await _action(actions, project=project, key=key)
    async with _finish_lock(project, action.task if action.task is not None else action.key):
        action = await _action(actions, project=project, key=key)
        if action.state is not ActionState.DONE:
            raise NotAllowed(
                f"{key!r} isn't done: it is {action.state.value}",
                hint="Only a finished action can be opened again.",
            )
        author = (by.who if by is not None else "") or "human"
        also: list[Record] = [
            action.model_copy(
                update={
                    "state": ActionState.OPEN,
                    "result": None,
                    "task_was": None,
                    "task_was_of": None,
                    "task_waited_on": None,
                    "made_due": [],
                }
            )
        ]
        tasks = TaskRecords(actions.records)
        task = await tasks.task(project, action.task) if action.task is not None else None
        moved: list[Task] = []
        if task is not None:
            result = in_a_line(action.result or "")
            also.append(
                Note(
                    owner_kind=OwnerKind.TASK,
                    owner=task.id,
                    note_kind=NoteKind.PROGRESS,
                    text=with_why(
                        f"Correction: {action.key} isn't done after all. "
                        f'Its result was: "{result}"',
                        why,
                    ),
                    author=author,
                )
            )
            if action.task_was is not None and task.state == MERGED:
                who = Principal(kind="human", name=author)
                moved = await _moved_back(tasks, task, action, by=who)
                also.append(move_note(task, moved[0], who))
                also.extend(await _waiting_again(actions, action, task=task.key))
        await tasks.save_all(moved, also=also)
        opened = await _action(actions, project=project, key=key)
        await actions.say_reopened(opened, by=author)
        return opened


async def _moved_back(
    tasks: TaskRecords, task: Task, action: HumanAction, *, by: Principal
) -> list[Task]:
    """`task` as it was before `action` merged it, first in its person's list, and the rest of
    that list behind it. A question it waited on that was answered meanwhile isn't waited on
    again: the task is where that answer would have put it (`questions.answer()`)."""
    person = action.task_was_of
    state, waited_on = action.task_was or OPEN, action.task_waited_on
    if state == BLOCKED and waited_on is not None:
        question = await QuestionRecords(tasks.records).question(task.project, waited_on)
        if question is not None and question.state is QuestionState.ANSWERED:
            state, waited_on = QUEUED if person is not None else OPEN, None
    back = transitions.move(task, state, by=by, note=waited_on or "").model_copy(
        update={"assignee": person, "position": None if person is None else 0}
    )
    if person is None:
        return [back]
    others = await queues.queue_of(tasks, project=task.project, agent=person)
    return [
        back,
        *(one.model_copy(update={"position": at + 1}) for at, one in enumerate(others)),
    ]


async def _waiting_again(
    actions: ActionRecords, action: HumanAction, *, task: str
) -> list[HumanAction]:
    """The to-dos that finishing `action` made due, waiting `after` the task called `task` again:
    the ones still open and due now. One that was done, dropped or put off meanwhile stays."""
    found = [await actions.action(action.project, key) for key in action.made_due]
    return [
        one.model_copy(update={"when": ActionWhen.AFTER, "after": task})
        for one in found
        if one is not None and one.state is ActionState.OPEN and one.when is ActionWhen.NOW
    ]


async def drop(
    actions: ActionRecords,
    *,
    project: str,
    key: str,
    reason: str = "",
    by: Principal | None = None,
) -> HumanAction:
    """Drop the action called `key` (it is not going to be done), with `reason`.

    Raises DoesNotExist when there is no such action, and NotAllowed when it is not open."""
    action = await _action(actions, project=project, key=key)
    if action.state is ActionState.DROPPED:
        # (Dropping is idempotent: a client that retries gets the same answer, 28.2.)
        return action
    if action.state is not ActionState.OPEN:
        raise NotAllowed(
            f"{key!r} is already {action.state.value}",
            hint="Only an open action is finished or dropped.",
        )
    saved = await actions.save_action(
        action.model_copy(update={"state": ActionState.DROPPED, "result": reason or None})
    )
    author = (by.who if by is not None else "") or "human"
    await actions.say_dropped(saved, by=author)
    return saved


async def for_task(actions: ActionRecords, task: Task, *, assignee: str) -> HumanAction:
    """The action of the person's task `task`, given to `assignee`, stored: the one it has, or a
    new one (its title and text are the task's). Raises NotAllowed when `task` is not a person's."""
    planned = await plan_for_task(actions, task, assignee=assignee)
    return await actions.save_action(planned)


async def plan_for_task(actions: ActionRecords, task: Task, *, assignee: str) -> HumanAction:
    """The action of the person's task `task`, given to `assignee`, not stored: what the queue's
    own write carries, so a task is never queued without its action (28.2's review).

    Raises NotAllowed when `task` is not a person's."""
    assignee = names.normalize(assignee)
    if task.task_kind != "human":
        raise NotAllowed(
            f"{task.key!r} is not a person's task",
            hint="Only a `human` task has an action (28.2's To action).",
        )
    found = await actions.actions(task.project, state=None, task=task.key)
    if found:
        # (A dropped one is reopened: the task is somebody's again, so the action is open again
        # — otherwise it would never reach `merged` through 28.2.)
        return found[0].model_copy(
            update={
                "assignee": assignee,
                "state": ActionState.OPEN,
                "result": None,
            }
        )
    return await plan_action(
        actions,
        project=task.project,
        title=task.title,
        text=task.spec,
        task=task.key,
        assignee=assignee,
    )


async def _action(actions: ActionRecords, *, project: str, key: str) -> HumanAction:
    """The action called `key` of `project`. Raises DoesNotExist when there is none."""
    found = await actions.action(project, key)
    if found is None:
        raise DoesNotExist(f"There is no action called {key!r} in {project!r}")
    return found
