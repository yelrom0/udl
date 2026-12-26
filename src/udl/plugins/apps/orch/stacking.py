"""63.4: which need a task may start on top of, and how long a chain may be."""

from __future__ import annotations

# System Imports
from collections.abc import Mapping
from typing import Final

# Local Imports
from udl.plugins.apps.orch.models import CANCELLED, DONE, MERGED
from udl.plugins.apps.orch.records import Task

__all__ = ["MAX_STACK", "fits_stack", "unfinished_needs"]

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


def fits_stack(task: Task, by_key: Mapping[str, Task]) -> bool:
    """Whether the chain from `task` down through unfinished needs is at most three tasks."""
    depth = 1
    seen = {task.key}
    current = task
    while True:
        nexts = unfinished_needs(current, by_key)
        if not nexts or nexts[0].key in seen:
            return True
        current = nexts[0]
        seen.add(current.key)
        depth += 1
        if depth > MAX_STACK:
            return False
