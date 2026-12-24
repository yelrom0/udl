"""Which task an agent works next (63.3): the pure choice and its invariants."""

from datetime import UTC, datetime, timedelta

from udl.plugins.apps.orch.choosing import OpenTask, QueuedTask, choose


def _at(minutes: int) -> datetime:
    return datetime(2026, 12, 24, 10, 0, tzinfo=UTC) + timedelta(minutes=minutes)


def test_news_comes_before_a_new_task() -> None:
    open_tasks = [
        OpenTask(project="udl", key="1", waiting=True, news_at=_at(1)),
    ]
    queue = [QueuedTask(project="udl", key="2")]
    picked = choose(open_tasks, queue, max_open=3)
    assert picked.key == "1"
    assert picked.reason == "news"


def test_a_waiting_task_is_skipped_without_news() -> None:
    open_tasks = [
        OpenTask(project="udl", key="1", waiting=True, position=0),
        OpenTask(project="udl", key="2", position=1),
    ]
    picked = choose(open_tasks, [], max_open=3)
    assert picked.key == "2"


def test_last_worked_open_task_comes_before_another_open_one() -> None:
    open_tasks = [
        OpenTask(project="udl", key="1", position=0, last_on_at=_at(1)),
        OpenTask(project="udl", key="2", position=1, last_on_at=_at(5)),
    ]
    picked = choose(open_tasks, [], max_open=3)
    assert picked.key == "2"
    assert picked.reason == "last"


def test_no_new_task_at_the_open_limit() -> None:
    open_tasks = [
        OpenTask(project="udl", key="1", waiting=True),
        OpenTask(project="udl", key="2", waiting=True),
    ]
    queue = [QueuedTask(project="udl", key="3")]
    assert choose(open_tasks, queue, max_open=2).reason == "none"
    assert choose(open_tasks, queue, max_open=3).key == "3"


def test_every_open_task_waiting_chooses_nothing() -> None:
    open_tasks = [
        OpenTask(project="udl", key="1", waiting=True),
        OpenTask(project="udl", key="2", waiting=True),
    ]
    assert choose(open_tasks, [], max_open=3).reason == "none"


def test_only_the_first_allowed_queued_task_is_taken() -> None:
    queue = [
        QueuedTask(project="udl", key="1", allowed=False),
        QueuedTask(project="udl", key="2", allowed=True),
        QueuedTask(project="udl", key="3", allowed=True),
    ]
    picked = choose([], queue, max_open=3)
    assert picked.key == "2"
    assert picked.reason == "queued"
