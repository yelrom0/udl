"""Which task an agent works next (63.3): one pure choice over what is open and queued."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

__all__ = ["Choice", "OpenTask", "QueuedTask", "choose"]

Reason = Literal["news", "last", "open", "queued", "none"]


@dataclass(frozen=True)
class OpenTask:
    """A task already in progress for the agent."""

    project: str
    key: str
    position: int | None = None
    waiting: bool = False
    news_at: datetime | None = None
    last_on_at: datetime | None = None


@dataclass(frozen=True)
class QueuedTask:
    """A task on the agent's queue, and whether its needs allow it to start."""

    project: str
    key: str
    position: int | None = None
    allowed: bool = True


@dataclass(frozen=True)
class Choice:
    """What the agent should work next, and why."""

    project: str | None = None
    key: str | None = None
    reason: Reason = "none"

    @property
    def task(self) -> tuple[str, str] | None:
        if self.project is None or self.key is None:
            return None
        return self.project, self.key


def choose(
    open_tasks: list[OpenTask],
    queue: list[QueuedTask],
    *,
    max_open: int,
) -> Choice:
    """Pick the next task: news first, then the one last worked, then any other open one that is
    not waiting, then a queued task while under the open limit."""
    with_news = [one for one in open_tasks if one.news_at is not None]
    if with_news:
        picked = min(
            with_news,
            key=lambda one: (
                one.news_at,
                one.position is None,
                one.position or 0,
                one.key,
            ),
        )
        return Choice(project=picked.project, key=picked.key, reason="news")
    free = [one for one in open_tasks if not one.waiting]
    dated = [(one, one.last_on_at) for one in free if one.last_on_at is not None]
    if dated:
        picked, _ = min(
            dated,
            key=lambda pair: (
                -pair[1].timestamp(),
                pair[0].position is None,
                pair[0].position or 0,
                pair[0].key,
            ),
        )
        return Choice(project=picked.project, key=picked.key, reason="last")
    if free:
        picked = min(
            free,
            key=lambda one: (one.position is None, one.position or 0, one.key),
        )
        return Choice(project=picked.project, key=picked.key, reason="open")
    if len(open_tasks) < max_open:
        for one in queue:
            if one.allowed:
                return Choice(project=one.project, key=one.key, reason="queued")
    return Choice(reason="none")
