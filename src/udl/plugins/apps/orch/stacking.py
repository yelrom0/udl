"""63.4: which need a task may start on top of, and how long a chain may be."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from udl.plugins.apps.orch.models import CANCELLED, DONE, MERGED
from udl.plugins.apps.orch.records import Task

__all__ = ["MAX_STACK", "stack_below", "unfinished_needs"]

MAX_STACK: Final = 3
"""How many tasks a stack may hold, counting the one starting."""


def unfinished_needs(task: Task, by_key: Mapping[str, Task]) -> list[Task]:
    """The tasks `task` needs that are not merged, done or cancelled, in the order listed."""
    found: list[Task] = []
    for key in task.needs:
        needed = by_key.get(key)
        if needed is not None and needed.state not in (DONE, MERGED, CANCELLED):
            found.append(needed)
    return found


def stack_below(
    task: Task,
    by_key: Mapping[str, Task],
    *,
    stack: bool,
    stackable: set[str],
) -> Task | None:
    """The one unmerged need `task` may start on, or None: stacking is on, exactly one need is
    unfinished, it is in `stackable`, and the chain from `task` down is at most three tasks."""
    if not stack:
        return None
    unfinished = unfinished_needs(task, by_key)
    if len(unfinished) != 1:
        return None
    below = unfinished[0]
    if below.key not in stackable:
        return None
    depth = 1
    seen = {task.key}
    current = task
    while True:
        nexts = unfinished_needs(current, by_key)
        if not nexts or nexts[0].key in seen:
            return below if depth <= MAX_STACK else None
        current = nexts[0]
        seen.add(current.key)
        depth += 1
        if depth > MAX_STACK:
            return None
