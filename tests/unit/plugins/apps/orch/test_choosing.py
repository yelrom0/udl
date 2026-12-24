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


# -- invariants over any set of open and queued tasks -----------------------------------------


from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402


@st.composite
def _open(draw: st.DrawFn) -> OpenTask:
    return OpenTask(
        project=draw(st.sampled_from(["udl", "other"])),
        key=draw(st.sampled_from(["1.1", "1.2", "2.1"])),
        position=draw(st.one_of(st.none(), st.integers(min_value=0, max_value=5))),
        waiting=draw(st.booleans()),
        news_at=draw(st.one_of(st.none(), st.just(_at(1)))),
        last_on_at=draw(st.one_of(st.none(), st.just(_at(2)))),
    )


@given(
    open_tasks=st.lists(_open(), max_size=6, unique_by=lambda one: (one.project, one.key)),
    queue=st.lists(
        st.builds(
            QueuedTask,
            project=st.sampled_from(["udl", "other"]),
            key=st.sampled_from(["3.1", "3.2"]),
            position=st.one_of(st.none(), st.integers(min_value=0, max_value=5)),
            allowed=st.booleans(),
        ),
        max_size=4,
    ),
    max_open=st.integers(min_value=1, max_value=10),
)
@settings(max_examples=100)
def test_choose_invariants(
    open_tasks: list[OpenTask], queue: list[QueuedTask], max_open: int
) -> None:
    picked = choose(open_tasks, queue, max_open=max_open)
    if picked.key is None:
        assert picked.reason == "none"
        return
    # never over the open limit for a queued task
    if picked.reason == "queued":
        assert len(open_tasks) < max_open
    # never picks a waiting task without news
    if picked.reason != "news":
        chosen = (
            next(
                one for one in open_tasks if one.project == picked.project and one.key == picked.key
            )
            if any(one.project == picked.project and one.key == picked.key for one in open_tasks)
            else None
        )
        assert chosen is None or not chosen.waiting
    # news always comes before something new
    with_news = [one for one in open_tasks if one.news_at is not None]
    if with_news:
        assert picked.reason == "news"
