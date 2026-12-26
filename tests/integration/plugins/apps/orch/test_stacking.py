"""
--------------------
- test_stacking.py -
--------------------

Stacked tasks (63.4): a task starts on the branch of the one it needs, and moves with it as
that branch gets commits or merges, on real git repositories.
"""

# System Imports
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.engine import databases, registry, settings
from support.git import git
from udl.config import Settings
from udl.errors import NotAllowed
from udl.hosts import Host, shell_for
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.merge import after_close
from udl.plugins.apps.orch.models import (
    BLOCKED,
    CANCELLED,
    IN_PROGRESS,
    MERGED,
    QUEUED,
    READY,
    Guard,
    OwnerKind,
    Principal,
    PullState,
)
from udl.plugins.apps.orch.records import (
    Feature,
    FeatureRecords,
    LinkRecords,
    Project,
    ProjectRecords,
    Repo,
    RepoRecords,
    Task,
    TaskRecords,
)
from udl.plugins.apps.orch.workspace import check_push, prepare


@pytest.fixture
def home(tmp_path: Path) -> Path:
    (tmp_path / "work").mkdir()
    (tmp_path / "checkout").mkdir()
    bare = tmp_path / "origin.git"
    git("init", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    checkout = tmp_path / "checkout"
    git("init", "-b", "main", cwd=checkout)
    (checkout / "README.md").write_text("udl\n")
    git("add", "README.md", cwd=checkout)
    git("commit", "-m", "the first commit", cwd=checkout)
    git("remote", "add", "origin", str(bare), cwd=checkout)
    git("config", "user.name", "udl", cwd=checkout)
    git("config", "user.email", "udl@example.com", cwd=checkout)
    git("push", "-u", "origin", "main", cwd=checkout)
    return tmp_path


@pytest.fixture
async def store(tmp_path: Path, home: Path) -> AsyncIterator[tuple[AppRecords, Repo]]:
    plugins = registry()
    config: Settings = settings(tmp_path)
    db = databases(config, plugins)
    await db.connect()
    records = AppRecords(db)
    await ProjectRecords(records).save_project(Project(name="udl", title="udl", stack=True))
    await FeatureRecords(records).save_feature(Feature(project="udl", key="F-1", title="It"))
    repo = Repo(
        project="udl",
        name="udl",
        github="yelrom0/udl",
        account="github:yelrom0",
        base_branch="main",
        guards={"gate": Guard(command=["true"])},
        checkouts={"local": str(home / "checkout")},
    )
    await RepoRecords(records).save_repo(repo)
    yield records, repo
    await db.close()


def _host(home: Path) -> Host:
    return Host.local(str(home / "work"))


async def _task(records: AppRecords, key: str, **updates: object) -> Task:
    tasks = TaskRecords(records)
    task = Task(project="udl", feature="F-1", key=key, title=key, repo="udl").model_copy(
        update=updates
    )
    await tasks.save_task(task)
    return task


async def _ready_worktree(
    records: AppRecords, repo: Repo, home: Path, key: str, *, base_file: str = ""
) -> tuple[Task, Path]:
    task = await _task(records, key)
    found = await prepare(task, repo=repo, host=_host(home), shell=shell_for(_host(home)))
    path = Path(found.path)
    (path / f"{key}.txt").write_text(f"{key}\n")
    git("add", f"{key}.txt", cwd=path)
    git("commit", "-m", f"feat: {key}", cwd=path)
    git("push", "origin", f"{found.branch}:refs/heads/{found.branch}", cwd=path)
    saved = await TaskRecords(records).task("udl", key)
    assert saved is not None
    saved = saved.model_copy(update={"branch": found.branch, "worktree": found.path})
    await TaskRecords(records).save_task(saved)
    return saved, path


async def _stacked(
    records: AppRecords, repo: Repo, home: Path, below: Task, key: str
) -> tuple[Task, Path]:
    task = await _task(records, key, stacked_on=below.key)
    found = await prepare(
        task,
        repo=repo,
        host=_host(home),
        shell=shell_for(_host(home)),
        stacked_on=below.branch,
    )
    path = Path(found.path)
    base = git("rev-parse", "HEAD", cwd=path)
    (path / f"{key}.txt").write_text(f"{key}\n")
    git("add", f"{key}.txt", cwd=path)
    git("commit", "-m", f"feat: {key}", cwd=path)
    saved = task.model_copy(
        update={
            "branch": found.branch,
            "worktree": found.path,
            "stacked_on": below.key,
            "base_sha": base,
        }
    )
    await TaskRecords(records).save_task(saved)
    return saved, path


async def test_squash_merge_below_leaves_only_the_upper_tasks_own_commits(
    store: tuple[AppRecords, Repo], home: Path
) -> None:
    records, repo = store
    below, _ = await _ready_worktree(records, repo, home, "F-1.1")
    upper, path = await _stacked(records, repo, home, below, "F-1.2")
    # Below is squash-merged into main.
    checkout = home / "checkout"
    git("merge", "--squash", f"origin/{below.branch}", cwd=checkout)
    git("commit", "-m", "squash F-1.1", cwd=checkout)
    git("push", "origin", "main", cwd=checkout)
    await TaskRecords(records).move(
        await TaskRecords(records).task("udl", below.key) or below,
        MERGED,
        by=Principal(kind="human", name="user:test"),
    )
    saved = await TaskRecords(records).task("udl", upper.key)
    assert saved is not None
    check = await check_push(saved, repo=repo, shell=shell_for(_host(home)), records=records)
    log = git("log", "--format=%s", "origin/main..HEAD", cwd=path)
    assert log.splitlines() == ["feat: F-1.2"]
    assert (path / "F-1.1.txt").exists()
    assert check.base == git("rev-parse", "origin/main", cwd=checkout)
    after = await TaskRecords(records).task("udl", upper.key)
    assert after is not None
    assert after.base_sha == check.base


async def test_new_commits_below_move_the_upper_task(
    store: tuple[AppRecords, Repo], home: Path
) -> None:
    records, repo = store
    below, below_path = await _ready_worktree(records, repo, home, "F-1.1")
    upper, path = await _stacked(records, repo, home, below, "F-1.2")
    (below_path / "more.txt").write_text("more\n")
    git("add", "more.txt", cwd=below_path)
    git("commit", "-m", "feat: more below", cwd=below_path)
    git("push", "origin", f"{below.branch}:refs/heads/{below.branch}", cwd=below_path)
    saved = await TaskRecords(records).task("udl", upper.key)
    assert saved is not None
    check = await check_push(saved, repo=repo, shell=shell_for(_host(home)), records=records)
    log = git("log", "--format=%s", "origin/main..HEAD", cwd=path)
    assert "feat: more below" in log.splitlines()
    assert "feat: F-1.2" in log.splitlines()
    assert check.base == git("rev-parse", f"origin/{below.branch}", cwd=path)


async def test_amended_commit_below_moves_the_upper_task(
    store: tuple[AppRecords, Repo], home: Path
) -> None:
    records, repo = store
    below, below_path = await _ready_worktree(records, repo, home, "F-1.1")
    upper, path = await _stacked(records, repo, home, below, "F-1.2")
    (below_path / "F-1.1.txt").write_text("changed\n")
    git("add", "F-1.1.txt", cwd=below_path)
    git("commit", "--amend", "-m", "feat: F-1.1 amended", cwd=below_path)
    git("push", "--force", "origin", f"{below.branch}:refs/heads/{below.branch}", cwd=below_path)
    saved = await TaskRecords(records).task("udl", upper.key)
    assert saved is not None
    check = await check_push(saved, repo=repo, shell=shell_for(_host(home)), records=records)
    log = git("log", "--format=%s", "origin/main..HEAD", cwd=path)
    assert log.splitlines() == ["feat: F-1.2", "feat: F-1.1 amended"]
    assert check.base == git("rev-parse", f"origin/{below.branch}", cwd=path)


async def test_a_conflict_below_refuses_the_upper_push(
    store: tuple[AppRecords, Repo], home: Path
) -> None:
    records, repo = store
    below, below_path = await _ready_worktree(records, repo, home, "F-1.1")
    upper, _path = await _stacked(records, repo, home, below, "F-1.2")
    (below_path / "F-1.2.txt").write_text("below changed this\n")
    git("add", "F-1.2.txt", cwd=below_path)
    git("commit", "-m", "feat: conflict below", cwd=below_path)
    git("push", "origin", f"{below.branch}:refs/heads/{below.branch}", cwd=below_path)
    saved = await TaskRecords(records).task("udl", upper.key)
    assert saved is not None
    with pytest.raises(NotAllowed, match="does not rebase"):
        await check_push(saved, repo=repo, shell=shell_for(_host(home)), records=records)


async def test_below_cancelled_blocks_the_upper_task(
    store: tuple[AppRecords, Repo], home: Path
) -> None:
    records, repo = store
    below, _ = await _ready_worktree(records, repo, home, "F-1.1")
    upper, _ = await _stacked(records, repo, home, below, "F-1.2")
    await TaskRecords(records).move(
        await TaskRecords(records).task("udl", below.key) or below,
        CANCELLED,
        by=Principal(kind="human", name="user:test"),
    )
    blocked = await TaskRecords(records).task("udl", upper.key)
    assert blocked is not None
    assert blocked.state == BLOCKED
    assert blocked.blocked_on is not None
    assert "cancelled" in blocked.blocked_on
    with pytest.raises(NotAllowed, match="cancelled"):
        await check_push(blocked, repo=repo, shell=shell_for(_host(home)), records=records)


async def test_a_closed_pull_below_blocks_the_upper_task(
    store: tuple[AppRecords, Repo], home: Path
) -> None:
    records, repo = store
    below, _ = await _ready_worktree(records, repo, home, "F-1.1")
    upper, _ = await _stacked(records, repo, home, below, "F-1.2")
    await LinkRecords(records).add(
        project="udl",
        owner_kind=OwnerKind.TASK,
        owner=below.key,
        kind="pull",
        url="https://github.com/yelrom0/udl/pull/9",
        state=PullState(state="closed"),
    )
    saved = await TaskRecords(records).task("udl", upper.key)
    assert saved is not None
    with pytest.raises(NotAllowed, match="closed"):
        await check_push(saved, repo=repo, shell=shell_for(_host(home)), records=records)
    blocked = await TaskRecords(records).task("udl", upper.key)
    assert blocked is not None
    assert blocked.state == BLOCKED
    assert blocked.blocked_on is not None
    assert "closed" in blocked.blocked_on


async def test_a_closed_pull_below_then_a_new_open_one_lets_the_upper_task_push(
    store: tuple[AppRecords, Repo], home: Path
) -> None:
    records, repo = store
    below, _ = await _ready_worktree(records, repo, home, "F-1.1")
    upper, path = await _stacked(records, repo, home, below, "F-1.2")
    links = LinkRecords(records)
    await links.add(
        project="udl",
        owner_kind=OwnerKind.TASK,
        owner=below.key,
        kind="pull",
        url="https://github.com/yelrom0/udl/pull/57",
        state=PullState(state="closed"),
    )
    await links.add(
        project="udl",
        owner_kind=OwnerKind.TASK,
        owner=below.key,
        kind="pull",
        url="https://github.com/yelrom0/udl/pull/61",
        state=PullState(state="open"),
    )
    saved = await TaskRecords(records).task("udl", upper.key)
    assert saved is not None
    check = await check_push(saved, repo=repo, shell=shell_for(_host(home)), records=records)
    assert check.base == git("rev-parse", f"origin/{below.branch}", cwd=home / "checkout")
    log = git("log", "--format=%s", "origin/main..HEAD", cwd=path)
    assert "feat: F-1.1" in log.splitlines()
    assert "feat: F-1.2" in log.splitlines()


async def test_merge_after_names_the_open_pull_not_an_older_closed_one(
    store: tuple[AppRecords, Repo], home: Path
) -> None:
    from udl.plugins.apps.orch.workspace import _merge_after  # pyright: ignore[reportPrivateUsage]

    records, repo = store
    below, _ = await _ready_worktree(records, repo, home, "F-1.1")
    upper = await _task(records, "F-1.2", needs=[below.key])
    links = LinkRecords(records)
    await links.add(
        project="udl",
        owner_kind=OwnerKind.TASK,
        owner=below.key,
        kind="pull",
        url="https://github.com/yelrom0/udl/pull/57",
        state=PullState(state="closed"),
    )
    await links.add(
        project="udl",
        owner_kind=OwnerKind.TASK,
        owner=below.key,
        kind="pull",
        url="https://github.com/yelrom0/udl/pull/61",
        state=PullState(state="open"),
    )

    assert await _merge_after(upper, records=records) == ["Merge after #61"]


async def test_a_cancelled_task_blocks_the_whole_chain_above_it(
    store: tuple[AppRecords, Repo], home: Path
) -> None:
    records, repo = store
    below, _ = await _ready_worktree(records, repo, home, "F-1.1")
    middle, middle_path = await _stacked(records, repo, home, below, "F-1.2")
    assert middle.branch is not None
    git("push", "origin", f"{middle.branch}:refs/heads/{middle.branch}", cwd=middle_path)
    top, _ = await _stacked(records, repo, home, middle, "F-1.3")
    await TaskRecords(records).move(
        await TaskRecords(records).task("udl", below.key) or below,
        CANCELLED,
        by=Principal(kind="human", name="user:test"),
    )
    for key in (middle.key, top.key):
        blocked = await TaskRecords(records).task("udl", key)
        assert blocked is not None
        assert blocked.state == BLOCKED
        assert blocked.blocked_on is not None
        assert "cancelled" in blocked.blocked_on


async def test_closing_the_below_pull_blocks_the_upper_task(
    store: tuple[AppRecords, Repo], home: Path
) -> None:
    records, repo = store
    below, _ = await _ready_worktree(records, repo, home, "F-1.1")
    upper, _ = await _stacked(records, repo, home, below, "F-1.2")
    human = Principal(kind="human", name="user:test")
    current = await TaskRecords(records).task("udl", below.key) or below
    for to in (QUEUED, IN_PROGRESS, READY):
        current = await TaskRecords(records).move(current, to, by=human)
    await after_close(records, project="udl", key=below.key, why="closed by hand")
    saved = await TaskRecords(records).task("udl", upper.key)
    assert saved is not None
    assert saved.state == BLOCKED
    assert saved.blocked_on is not None
    assert "closed" in saved.blocked_on


async def test_a_resolved_conflict_does_not_replay_below_commits_on_the_next_push(
    store: tuple[AppRecords, Repo], home: Path
) -> None:
    records, repo = store
    below, below_path = await _ready_worktree(records, repo, home, "F-1.1")
    upper, path = await _stacked(records, repo, home, below, "F-1.2")
    (path / "F-1.2.txt").write_text("upper\n")
    git("add", "F-1.2.txt", cwd=path)
    git("commit", "-m", "upper change", cwd=path)
    (below_path / "F-1.2.txt").write_text("below\n")
    git("add", "F-1.2.txt", cwd=below_path)
    git("commit", "-m", "below change", cwd=below_path)
    git("push", "origin", f"{below.branch}:refs/heads/{below.branch}", cwd=below_path)
    checkout = home / "checkout"
    git("merge", "--squash", f"origin/{below.branch}", cwd=checkout)
    git("commit", "-m", "squash F-1.1", cwd=checkout)
    git("push", "origin", "main", cwd=checkout)
    await TaskRecords(records).move(
        await TaskRecords(records).task("udl", below.key) or below,
        MERGED,
        by=Principal(kind="human", name="user:test"),
    )
    saved = await TaskRecords(records).task("udl", upper.key)
    assert saved is not None
    with pytest.raises(NotAllowed, match="does not rebase"):
        await check_push(saved, repo=repo, shell=shell_for(_host(home)), records=records)
    (path / "F-1.2.txt").write_text("resolved one\n")
    git("add", "F-1.2.txt", cwd=path)
    with contextlib.suppress(AssertionError):
        git("-c", "core.editor=true", "rebase", "--continue", cwd=path)
    (path / "F-1.2.txt").write_text("resolved two\n")
    git("add", "F-1.2.txt", cwd=path)
    git("-c", "core.editor=true", "rebase", "--continue", cwd=path)
    saved = await TaskRecords(records).task("udl", upper.key)
    assert saved is not None
    check = await check_push(saved, repo=repo, shell=shell_for(_host(home)), records=records)
    log = git("log", "--format=%s", "origin/main..HEAD", cwd=path)
    assert log.splitlines() == ["upper change", "feat: F-1.2"]
    assert check.base == git("rev-parse", "origin/main", cwd=checkout)


async def test_a_merged_pull_below_uses_the_base_branch_before_its_state_moves(
    store: tuple[AppRecords, Repo], home: Path
) -> None:
    records, repo = store
    below, _ = await _ready_worktree(records, repo, home, "F-1.1")
    upper, path = await _stacked(records, repo, home, below, "F-1.2")
    await LinkRecords(records).add(
        project="udl",
        owner_kind=OwnerKind.TASK,
        owner=below.key,
        kind="pull",
        url="https://github.com/yelrom0/udl/pull/9",
        state=PullState(state="merged"),
    )
    assert below.branch is not None
    checkout = home / "checkout"
    git("merge", "--squash", f"origin/{below.branch}", cwd=checkout)
    git("commit", "-m", "squash F-1.1", cwd=checkout)
    git("push", "origin", "main", cwd=checkout)
    git("push", "origin", "--delete", below.branch, cwd=checkout)
    saved = await TaskRecords(records).task("udl", upper.key)
    assert saved is not None
    check = await check_push(saved, repo=repo, shell=shell_for(_host(home)), records=records)
    log = git("log", "--format=%s", "origin/main..HEAD", cwd=path)
    assert log.splitlines() == ["feat: F-1.2"]
    assert check.base == git("rev-parse", "origin/main", cwd=checkout)


async def test_a_task_above_is_not_ready_to_merge_while_below_is_unmerged() -> None:
    from udl.plugins.apps.orch.readiness import Pull, readiness

    found = readiness(
        Pull(mergeable=True, mergeable_state="clean"),
        bot=None,
        task=Task(
            project="udl",
            feature="F-1",
            key="F-1.2",
            title="two",
            needs=["F-1.1"],
        ),
        tasks={"F-1.1": READY},
    )
    assert not found.ready
    assert any("F-1.1" in one for one in found.blockers)


def test_a_stack_holds_at_most_three_tasks() -> None:
    from udl.plugins.apps.orch.models import OPEN
    from udl.plugins.apps.orch.stacking import fits_stack

    a = Task(project="udl", feature="F-1", key="F-1.1", title="a", state=READY)
    b = Task(project="udl", feature="F-1", key="F-1.2", title="b", needs=["F-1.1"], state=READY)
    c = Task(project="udl", feature="F-1", key="F-1.3", title="c", needs=["F-1.2"], state=OPEN)
    d = Task(project="udl", feature="F-1", key="F-1.4", title="d", needs=["F-1.3"], state=OPEN)
    by_key = {one.key: one for one in (a, b, c, d)}
    assert fits_stack(c, by_key) is True
    assert fits_stack(d, by_key) is False


async def test_a_merged_pull_needed_uses_the_base_branch_before_its_state_moves(
    store: tuple[AppRecords, Repo], home: Path
) -> None:
    records, repo = store
    below, _ = await _ready_worktree(records, repo, home, "F-1.1")
    upper, _ = await _ready_worktree(records, repo, home, "F-1.2")
    saved = await TaskRecords(records).task("udl", upper.key)
    assert saved is not None
    await TaskRecords(records).save_task(saved.model_copy(update={"needs": [below.key]}))
    await LinkRecords(records).add(
        project="udl",
        owner_kind=OwnerKind.TASK,
        owner=below.key,
        kind="pull",
        url="https://github.com/yelrom0/udl/pull/9",
        state=PullState(state="merged"),
    )
    assert below.branch is not None
    checkout = home / "checkout"
    git("merge", "--squash", f"origin/{below.branch}", cwd=checkout)
    git("commit", "-m", "squash F-1.1", cwd=checkout)
    git("push", "origin", "main", cwd=checkout)
    git("push", "origin", "--delete", below.branch, cwd=checkout)
    saved = await TaskRecords(records).task("udl", upper.key)
    assert saved is not None
    check = await check_push(saved, repo=repo, shell=shell_for(_host(home)), records=records)
    assert check.base == git("rev-parse", "origin/main", cwd=checkout)
