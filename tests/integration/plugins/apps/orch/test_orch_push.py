"""
---------------------
- test_orch_push.py -
---------------------

`orch_push` (27.5): an agent's whole path to a pull request, on a real git repository with a bare
`origin` and a fake `github` app. Nothing here touches the network or this repository.

The gate is an argv in the repo's record (`["sh", "-c", "..."]`), so a test says what a passing
one and a failing one do.
"""

# System Imports
import asyncio
import subprocess
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

# Package Imports
import pytest
from pydantic import BaseModel

# Local Imports
from support.engine import registry, settings
from support.git import GIT, git
from udl.core.operations import OperationHints
from udl.core.service import UDLService
from udl.errors import NotAllowed
from udl.hosts import Host
from udl.hosts.shell import inherited
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.apps.base import AppContext, AppEvents, AppPlugin, AppRecords, AppSettings
from udl.plugins.apps.orch.models import (
    BLOCKED,
    IN_PROGRESS,
    GatePurpose,
    Gates,
    GateState,
    Guard,
    OwnerKind,
    PushResult,
)
from udl.plugins.apps.orch.models import Principal as Who
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Feature,
    FeatureRecords,
    GateJob,
    GateJobRecords,
    LinkRecords,
    Project,
    ProjectRecords,
    Repo,
    RepoRecords,
    Task,
    TaskRecords,
)
from udl.plugins.apps.orch.settings import OrchSettings
from udl.plugins.apps.orch.workspace import prepare
from udl.plugins.registry import APPS, PluginRegistry

AGENT: str = "deepseek-b"


class OpenPull(BaseModel):
    """What `github_open_pull` is asked (the parts a push gives it; None: leave it as it is)."""

    repo: str
    head: str
    title: str | None = None
    base: str | None = None
    body: str | None = None


class GetPull(BaseModel):
    """What `github_get_pull` is asked."""

    repo: str
    number: int
    account: str | None = None


class FakePullDetail(BaseModel):
    """What `github_get_pull` answers: the body a later push reads and keeps."""

    body: str | None = None


class FakePull(BaseModel):
    """What `github_open_pull` answers, as a push reads it (a `PullInfo`)."""

    repo: str = "yelrom0/udl"
    number: int = 7
    title: str = "It"
    state: str = "open"
    draft: bool = False
    merged: bool = False
    head: str = "feat/F-1.1-it"
    head_sha: str = "abc1234"
    base: str = "main"
    html_url: str = "https://github.com/yelrom0/udl/pull/7"


class FakeGitHub(AppPlugin[AppSettings]):
    """A `github` app whose one operation answers a pull (what a push opens)."""

    name = "github"
    title = "GitHub (fake)"

    def __init__(self, settings_: AppSettings | None = None, **kwargs: object) -> None:
        super().__init__(settings_ or AppSettings(), **kwargs)  # pyright: ignore[reportArgumentType]
        self.opened: list[dict[str, Any]] = []
        self.bodies: dict[int, str | None] = {7: "It adds a widget"}

    @classmethod
    def operations(cls) -> list[Any]:
        return [
            cls.operation("open_pull", title="Open a pull", hints=OperationHints(open_world=True)),
            cls.operation("get_pull", title="Get a pull", hints=OperationHints(open_world=True)),
        ]

    async def open_pull(self, request: OpenPull) -> FakePull:
        """Record the pull that was asked for (a new one, or the same one updated)."""
        asked = request.model_dump()
        self.opened.append(asked)
        if asked.get("body") is not None:
            self.bodies[7] = str(asked["body"])
        return FakePull(title=str(asked.get("title") or "It"))

    async def get_pull(self, request: GetPull) -> FakePullDetail:
        """Answer the pull's current body."""
        return FakePullDetail(body=self.bodies.get(request.number))


def orch_registry() -> PluginRegistry:
    """The memory database, the secret store, the fake github and the orch app."""
    plugins = registry()
    plugins.register(APPS, FakeGitHub)
    plugins.register(APPS, Orch)
    return plugins


# ---------------------------------------------------------------------------------------------
# A real repository, and a task with a worktree in it
# ---------------------------------------------------------------------------------------------


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """A temp folder: the host's work dir, the bare `origin` and a checkout of it."""
    (tmp_path / "work").mkdir()
    (tmp_path / "checkout").mkdir()
    bare = tmp_path / "origin.git"
    git("init", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    checkout = tmp_path / "checkout"
    git("init", "-b", "main", cwd=checkout)
    (checkout / "README.md").write_text("udl\n")
    git("add", "README.md", cwd=checkout)
    git("commit", "-m", "the first commit", cwd=checkout)
    git("config", "user.name", "udl", cwd=checkout)
    git("config", "user.email", "udl@example.com", cwd=checkout)
    # (The repo's own config, which its worktrees share: udl's rebase is a plain `git rebase`,
    # and the machine's git signs with 1Password, which would fail the test for something udl
    # did not do.)
    git("config", "commit.gpgsign", "false", cwd=checkout)
    git("remote", "add", "origin", str(bare), cwd=checkout)
    git("push", "-u", "origin", "main", cwd=checkout)
    return tmp_path


@pytest.fixture
async def service(tmp_path: Path, home: Path) -> AsyncIterator[UDLService]:
    """A service with the project, its repo, the agent, and the task assigned to it, in its
    worktree."""
    async with UDLService(settings(tmp_path), registry=orch_registry()) as running:
        # (This host is never in trouble: its work dir is on a small tmpfs, and a check of the
        # machine running the test says nothing about what the test is about — 27.13's own
        # tests are the ones that read a host.)
        await running.call(
            "set_plugin_settings",
            {
                "name": "orch",
                "values": {
                    "health": {
                        "memory_min": 1,
                        "swap_max_ratio": 1.0,
                        "disk_min": 1,
                        "btrfs_unallocated_min": 1,
                        "btrfs_metadata_max_ratio": 1.0,
                        "io_pressure_max": 100.0,
                    }
                },
                "reset": [],
            },
        )
        await running.db.upsert_record(Host.local(str(home / "work")))
        records = AppRecords(running.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await FeatureRecords(records).save_feature(Feature(project="udl", key="F-1", title="It"))
        await RepoRecords(records).save_repo(
            Repo(
                project="udl",
                name="udl",
                github="yelrom0/udl",
                account="github:yelrom0",
                base_branch="main",
                guards={"gate": Guard(command=["true"])},
                checkouts={"local": str(home / "checkout")},
            )
        )
        await AgentRecords(records).save_agent(
            Agent(name=AGENT, title=AGENT, runner="opencode", host="local")
        )
        task = Task(
            project="udl",
            feature="F-1",
            key="F-1.1",
            title="It",
            repo="udl",
            assignee=AGENT,
        )
        tasks = TaskRecords(records)
        await tasks.save_task(task)
        await tasks.move(task, IN_PROGRESS, by=Who(kind="system", role="start"))
        started = await tasks.task("udl", "F-1.1")
        assert started is not None
        repo = await RepoRecords(records).repo("udl", "udl")
        assert repo is not None
        found = await prepare(
            started,
            repo=repo,
            host=Host.local(str(home / "work")),
            shell=await running.hosts.shell("local"),
        )
        await tasks.save_task(
            started.model_copy(update={"branch": found.branch, "worktree": found.path})
        )
        yield running


@pytest.fixture
def as_agent() -> Iterator[None]:
    """The caller is the agent (an agent token's principal, as an interface sets it)."""
    token = current_principal.set(
        Principal(kind=PrincipalKind.AGENT, name=AGENT, role="implementer")
    )
    try:
        yield
    finally:
        current_principal.reset(token)


@pytest.fixture
async def worktree(service: UDLService) -> Path:
    """The task's worktree, with one commit of its own in it."""
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    assert found.worktree is not None
    path = Path(found.worktree)
    (path / "work.txt").write_text("the work\n")
    git("add", "work.txt", cwd=path)
    git("commit", "-m", "feat: the work", cwd=path)
    return path


async def pushed(service: UDLService, **request: Any) -> PushResult:
    """`orch_push`, as the agent calls it."""
    found = await service.call("orch_push", request)
    assert isinstance(found, PushResult)
    return found


async def set_gate(service: UDLService, gate: list[str]) -> None:
    """Make the repo's gate `gate` (what a push runs)."""
    repos = RepoRecords(AppRecords(service.db))
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    guards = dict(repo.guards)
    existing = guards.get("gate")
    guards["gate"] = (
        existing.model_copy(update={"command": gate})
        if isinstance(existing, Guard)
        else Guard(command=gate, title="gate", on="push")
    )
    await repos.save_repo(repo.model_copy(update={"guards": guards}))


# ---------------------------------------------------------------------------------------------
# What it refuses
# ---------------------------------------------------------------------------------------------


async def test_a_push_with_uncommitted_work_is_refused(
    service: UDLService, worktree: Path, as_agent: None
) -> None:
    (worktree / "draft.txt").write_text("not committed\n")

    with pytest.raises(NotAllowed, match="uncommitted work"):
        await pushed(service, key="F-1.1", title="It")

    app = await service.apps.get("github")
    assert isinstance(app, FakeGitHub)
    assert app.opened == []


async def test_an_agent_that_is_not_the_task_s_assignee_is_refused(
    service: UDLService, worktree: Path
) -> None:
    token = current_principal.set(
        Principal(kind=PrincipalKind.AGENT, name="deepseek-a", role="implementer")
    )
    try:
        with pytest.raises(NotAllowed, match="is not yours to push"):
            await pushed(service, key="F-1.1", title="It")
    finally:
        current_principal.reset(token)


async def test_a_failing_gate_pushes_nothing(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    script = home / "no-gate.sh"
    script.write_text("echo 'the gate says no'\nexit 5\n")
    await set_gate(service, ["sh", str(script)])

    with pytest.raises(NotAllowed, match="`gate` failed with exit code 5") as refused:
        await pushed(service, key="F-1.1", title="It")

    assert "the gate says no" in (refused.value.hint or "")

    assert (
        git("for-each-ref", "--format=%(refname:short)", "refs/heads", cwd=home / "origin.git")
        == "main"
    )
    app = await service.apps.get("github")
    assert isinstance(app, FakeGitHub)
    assert app.opened == []


async def test_a_long_failing_gate_says_its_code_and_the_end_of_its_output(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    """(The card's "the last 200 lines": the start of a suite's noise is not what a failure is
    read from.)"""
    script = home / "gate.sh"
    script.write_text('i=0\nwhile [ $i -lt 300 ]; do echo "line $i"; i=$((i+1)); done\nexit 4\n')
    await set_gate(service, ["sh", str(script)])

    with pytest.raises(NotAllowed, match="exit code 4") as refused:
        await pushed(service, key="F-1.1", title="It")

    hint = refused.value.hint or ""
    assert "line 299" in hint
    assert "line 0" not in hint


async def test_a_gate_that_prints_more_than_udl_keeps_its_end(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    """(A suite that prints more than udl keeps: what a failure says is at the end, not the
    first 64 KiB, 27.5.)"""
    script = home / "loud.sh"
    script.write_text(
        'i=0\nwhile [ $i -lt 3000 ]; do echo "noise line $i of the run, with some padding to '
        'make it long"; i=$((i+1)); done\necho "the summary: 2 failed, 1 passed"\nexit 2\n'
    )
    await set_gate(service, ["sh", str(script)])

    with pytest.raises(NotAllowed, match="exit code 2") as refused:
        await pushed(service, key="F-1.1", title="It")

    hint = refused.value.hint or ""
    assert "the summary: 2 failed, 1 passed" in hint
    assert "noise line 0" not in hint


# ---------------------------------------------------------------------------------------------
# What it does: push, then open the pull
# ---------------------------------------------------------------------------------------------


async def test_a_passing_gate_pushes_and_opens_the_pull(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    found = await pushed(service, key="F-1.1", title="feat(orch): the work (27.5)", body="It.")

    assert found.branch == "feat/F-1.1-it"
    assert found.gate is not None
    assert found.gate.exit_code == 0
    assert found.pull == "https://github.com/yelrom0/udl/pull/7"
    # (The branch is on origin, at the worktree's commit.)
    assert git("rev-parse", "feat/F-1.1-it", cwd=home / "origin.git") == git(
        "rev-parse", "HEAD", cwd=worktree
    )
    app = await service.apps.get("github")
    assert isinstance(app, FakeGitHub)
    assert [one["head"] for one in app.opened] == ["feat/F-1.1-it"]
    assert app.opened[0]["title"] == "feat(orch): the work (27.5)"
    assert "Task: `F-1.1`" in str(app.opened[0]["body"])
    # (The task has the pull's link, so readiness has a pull to ask about.)
    task = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert task is not None
    links = await LinkRecords(AppRecords(service.db)).for_owner("udl", OwnerKind.TASK, "F-1.1")
    assert [(link.link_kind, link.url) for link in links] == [("pull", found.pull)]


async def test_prepare_saves_the_branch_and_the_path_on_the_task(
    service: UDLService, home: Path
) -> None:
    """(What 27.7's dispatcher does: prepare, then the agent pushes what it made.)"""
    records = AppRecords(service.db)
    tasks = TaskRecords(records)
    await tasks.save_task(Task(project="udl", feature="F-1", key="F-1.2", title="Later"))
    later = await tasks.task("udl", "F-1.2")
    assert later is not None
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None

    found = await prepare(
        later,
        repo=repo,
        host=Host.local(str(home / "work")),
        shell=await service.hosts.shell("local"),
        tasks=tasks,
    )

    saved = await tasks.task("udl", "F-1.2")
    assert saved is not None
    assert (saved.branch, saved.worktree) == (found.branch, found.path)


async def test_a_stacked_task_s_pull_says_what_it_merges_after(
    service: UDLService, home: Path, as_agent: None
) -> None:
    """(The card's body: the task's key, then the pull it waits for.)"""
    await pushed(service, key="F-1.1", title="It")
    records = AppRecords(service.db)
    tasks = TaskRecords(records)
    await tasks.save_task(
        Task(
            project="udl",
            feature="F-1",
            key="F-1.2",
            title="On top",
            repo="udl",
            assignee=AGENT,
            needs=["F-1.1"],
        )
    )
    on_top = await tasks.task("udl", "F-1.2")
    assert on_top is not None
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    found = await prepare(
        on_top,
        repo=repo,
        host=Host.local(str(home / "work")),
        shell=await service.hosts.shell("local"),
        tasks=tasks,
    )
    (Path(found.path) / "work.txt").write_text("on top\n")
    git("add", "work.txt", cwd=Path(found.path))
    git("commit", "-m", "feat: on top", cwd=Path(found.path))

    await pushed(service, key="F-1.2", title="On top")

    app = await service.apps.get("github")
    assert isinstance(app, FakeGitHub)
    body = str(app.opened[-1]["body"])
    assert "Task: `F-1.2`" in body
    assert "Merge after #7" in body


async def test_a_second_push_updates_the_same_pull(
    service: UDLService, worktree: Path, as_agent: None
) -> None:
    await pushed(service, key="F-1.1", title="It")
    (worktree / "work.txt").write_text("the work, again\n")
    git("commit", "-am", "fix: the work again", cwd=worktree)

    await pushed(service, key="F-1.1", title="It, again")

    app = await service.apps.get("github")
    assert isinstance(app, FakeGitHub)
    assert [one["title"] for one in app.opened] == ["It", "It, again"]


async def test_a_second_push_with_no_body_leaves_the_description(
    service: UDLService, worktree: Path, as_agent: None
) -> None:
    """(What a person wrote in the pull's description is not a push's to wipe.)"""
    await pushed(service, key="F-1.1", title="It", body="Why it is done this way.")
    app = await service.apps.get("github")
    assert isinstance(app, FakeGitHub)
    app.bodies[7] = f"{app.bodies[7]}\n\nA person's note"
    (worktree / "work.txt").write_text("the work, again\n")
    git("commit", "-am", "fix: the work again", cwd=worktree)

    await pushed(service, key="F-1.1")

    bodies = [one["body"] for one in app.opened]
    assert bodies[0] is not None
    assert bodies[0].startswith("Why it is done this way.\n\nTask: `F-1.1`")
    assert "Local gates" in bodies[0]
    assert bodies[1] is not None
    assert "A person's note" in bodies[1]
    assert "Why it is done this way." in bodies[1]
    assert bodies[1].count("<!-- udl:local-gates:start -->") == 1
    assert [one["title"] for one in app.opened] == ["It", None]


async def test_a_push_whose_branch_someone_else_moved_is_refused(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    """(The lease is pinned to what the worktree last saw, and a branch that grew on origin
    before the push is not overwritten: the agent rebases onto it instead, 27.5.)"""
    await pushed(service, key="F-1.1", title="It")
    elsewhere = home / "elsewhere"
    git("clone", str(home / "origin.git"), str(elsewhere), cwd=home)
    git("config", "user.name", "someone", cwd=elsewhere)
    git("config", "user.email", "someone@example.com", cwd=elsewhere)
    git("checkout", "-b", "feat/F-1.1-it", "origin/feat/F-1.1-it", cwd=elsewhere)
    (elsewhere / "theirs.txt").write_text("their work\n")
    git("add", "theirs.txt", cwd=elsewhere)
    git("commit", "-m", "feat: their work", cwd=elsewhere)
    git("push", "origin", "feat/F-1.1-it", cwd=elsewhere)
    theirs = git("rev-parse", "HEAD", cwd=elsewhere)

    # (A fetch in the main checkout moves the tracking ref every worktree shares, as another
    # task's push or an agent's own fetch would: the check does not lean on it.)
    git("fetch", "origin", cwd=home / "checkout")
    (worktree / "work.txt").write_text("the work, again\n")
    git("commit", "-am", "fix: the work again", cwd=worktree)

    with pytest.raises(NotAllowed, match="has commits this worktree does not") as refused:
        await pushed(service, key="F-1.1")

    assert "git pull --rebase" in (refused.value.hint or "")
    # (Their commit is still on origin: the push did not overwrite it.)
    assert git("rev-parse", "feat/F-1.1-it", cwd=home / "origin.git") == theirs

    # (And the way out works: once the agent has taken their commit in, the push goes through.)
    git("pull", "--rebase", "origin", "feat/F-1.1-it", cwd=worktree)
    await pushed(service, key="F-1.1")

    assert git("rev-parse", "feat/F-1.1-it", cwd=home / "origin.git") == git(
        "rev-parse", "HEAD", cwd=worktree
    )
    assert git("log", "--format=%s", "feat/F-1.1-it", cwd=home / "origin.git").splitlines()[:2] == [
        "fix: the work again",
        "feat: their work",
    ]


async def test_a_task_that_rewrote_its_own_pushed_commits_pushes_again(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    """(A rebase the agent resolved, an amend, a squash: the task's own commits rewritten after a
    push are its own to replace, so the push goes through, 27.5.)"""
    await pushed(service, key="F-1.1", title="It")
    git("commit", "--amend", "-m", "feat: the work, said better", cwd=worktree)

    await pushed(service, key="F-1.1")

    assert git("log", "-1", "--format=%s", "feat/F-1.1-it", cwd=home / "origin.git").strip() == (
        "feat: the work, said better"
    )


async def test_a_branch_udl_never_pushed_is_not_overwritten_either(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    """(The branch was pushed with plain git, or from another host's checkout: nothing of this
    task says what is on it, and its commits are not overwritten, 27.5.)"""
    # (The worktree fixture's one commit, pushed with plain git.)
    git("push", "origin", "HEAD:refs/heads/feat/F-1.1-it", cwd=worktree)
    elsewhere = home / "elsewhere"
    git("clone", str(home / "origin.git"), str(elsewhere), cwd=home)
    git("config", "user.name", "someone", cwd=elsewhere)
    git("config", "user.email", "someone@example.com", cwd=elsewhere)
    git("checkout", "feat/F-1.1-it", cwd=elsewhere)
    (elsewhere / "theirs.txt").write_text("their work\n")
    git("add", "theirs.txt", cwd=elsewhere)
    git("commit", "-m", "feat: their work", cwd=elsewhere)
    git("push", "origin", "feat/F-1.1-it", cwd=elsewhere)
    theirs = git("rev-parse", "HEAD", cwd=elsewhere)

    with pytest.raises(NotAllowed, match="has commits this worktree does not"):
        await pushed(service, key="F-1.1", title="It")

    assert git("rev-parse", "feat/F-1.1-it", cwd=home / "origin.git") == theirs


async def test_the_branch_is_rebased_when_the_base_moved(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    """(Two agents' branches in one repo: a push rebases on origin's base, so the PR is not
    behind it.)"""
    checkout = home / "checkout"
    (checkout / "README.md").write_text("udl, and a change on main\n")
    git("commit", "-am", "docs: a change on main", cwd=checkout)
    git("push", "origin", "main", cwd=checkout)
    moved = git("rev-parse", "origin/main", cwd=checkout)

    await pushed(service, key="F-1.1", title="It")

    # (Its commit is on top of the base's, not beside it.)
    done = subprocess.run(  # noqa: S603, ASYNC221 - (a test's own argv, a git that ends at once)
        [*GIT, "merge-base", "--is-ancestor", moved, "HEAD"],
        cwd=worktree,
        env=inherited(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    assert git("rev-parse", "HEAD~1", cwd=worktree) == moved


async def test_a_conflict_with_the_base_pushes_nothing(
    service: UDLService, worktree: Path, home: Path, as_agent: None
) -> None:
    checkout = home / "checkout"
    (checkout / "work.txt").write_text("main's version\n")
    git("add", "work.txt", cwd=checkout)
    git("commit", "-m", "docs: main's version", cwd=checkout)
    git("push", "origin", "main", cwd=checkout)

    with pytest.raises(NotAllowed, match="does not rebase"):
        await pushed(service, key="F-1.1", title="It")

    app = await service.apps.get("github")
    assert isinstance(app, FakeGitHub)
    assert app.opened == []


async def test_an_owner_may_push_any_task(service: UDLService, worktree: Path) -> None:
    """(The person who owns udl is not held to an agent's own task.)"""
    current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))

    found = await pushed(service, key="F-1.1", title="It")

    assert found.pull


# ---------------------------------------------------------------------------------------------
# Gate jobs (63.1)
# ---------------------------------------------------------------------------------------------


@pytest.fixture
async def serving(service: UDLService) -> AsyncIterator[None]:
    """Run Orch.serve (the gate jobs worker) for the test."""
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    app.service = service
    records = AppRecords(service.db)
    ctx = AppContext(
        app=app,
        service=service,
        records=records,
        events=AppEvents(service.bus, "orch", Orch.event_types()),
        secrets=service.secrets,
        clock=app.clock,
        settings=OrchSettings(),
        stop=asyncio.Event(),
    )
    task = asyncio.ensure_future(app.serve(ctx))
    try:
        await asyncio.sleep(0.1)
        yield
    finally:
        ctx.stop.set()
        await asyncio.wait_for(task, timeout=30)


async def test_a_push_answers_with_a_queued_job_and_the_worker_finishes_it(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    queued = await pushed(service, key="F-1.1", title="It")
    assert queued.job is not None
    assert queued.state in (GateState.WAITING, GateState.RUNNING, GateState.PASSED)
    assert queued.gate is None or queued.gate.exit_code == 0
    found = await service.call("orch_gates", {"project": "udl"})
    assert isinstance(found, Gates)
    assert found.items
    job_id = queued.job
    for _ in range(200):
        job = await GateJobRecords(AppRecords(service.db)).job(job_id)
        if job is not None and job.state is GateState.PASSED:
            break
        await asyncio.sleep(0.02)
    job = await GateJobRecords(AppRecords(service.db)).job(job_id)
    assert job is not None
    assert job.state is GateState.PASSED
    assert git("rev-parse", "feat/F-1.1-it", cwd=home / "origin.git") == git(
        "rev-parse", "HEAD", cwd=worktree
    )


async def test_push_wait_holds_until_the_job_has_ended(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    found = await pushed(service, key="F-1.1", title="It", wait=True)
    assert found.state is GateState.PASSED
    assert found.gate is not None
    assert found.gate.exit_code == 0
    assert found.pull == "https://github.com/yelrom0/udl/pull/7"


async def _ended(service: UDLService, job_id: Any, states: tuple[GateState, ...]) -> Any:
    """Wait (real time) until the job is in one of `states`, and answer it."""
    records = GateJobRecords(AppRecords(service.db))
    for _ in range(300):
        job = await records.job(job_id)
        if job is not None and job.state in states:
            return job
        await asyncio.sleep(0.02)
    raise AssertionError(f"the gate job did not reach {states}")


async def test_a_failing_gate_job_ends_failed_and_tells_why(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    script = home / "gate-fail.sh"
    script.write_text("echo 'the gate says no'\nexit 5\n")
    await set_gate(service, ["sh", str(script)])

    queued = await pushed(service, key="F-1.1", title="It")
    assert queued.job is not None
    job = await _ended(service, queued.job, (GateState.FAILED,))

    assert job.state is GateState.FAILED
    assert "exit code 5" in job.why
    assert "the gate says no" in job.output
    assert (
        git("for-each-ref", "--format=%(refname:short)", "refs/heads", cwd=home / "origin.git")
        == "main"
    )


async def test_a_worktree_changed_while_the_gate_runs_is_void(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    script = home / "gate-slow.sh"
    script.write_text("sleep 0.4\n")
    await set_gate(service, ["sh", str(script)])

    queued = await pushed(service, key="F-1.1", title="It")
    assert queued.job is not None
    records = GateJobRecords(AppRecords(service.db))
    for _ in range(100):
        job = await records.job(queued.job)
        if job is not None and job.state is GateState.RUNNING:
            break
        await asyncio.sleep(0.01)
    (worktree / "later.txt").write_text("changed during the gate\n")
    job = await _ended(service, queued.job, (GateState.VOID,))

    assert job.state is GateState.VOID
    assert "uncommitted" in job.why
    app = await service.apps.get("github")
    assert isinstance(app, FakeGitHub)
    assert app.opened == []
    assert (
        git("for-each-ref", "--format=%(refname:short)", "refs/heads", cwd=home / "origin.git")
        == "main"
    )


async def test_stopping_a_gate_job_stops_it_and_publishes_events(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    script = home / "gate-wait.sh"
    script.write_text("sleep 5\n")
    await set_gate(service, ["sh", str(script)])

    queued = await pushed(service, key="F-1.1", title="It")
    assert queued.job is not None
    records = GateJobRecords(AppRecords(service.db))
    for _ in range(100):
        job = await records.job(queued.job)
        if job is not None and job.state is GateState.RUNNING:
            break
        await asyncio.sleep(0.01)
    token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
    try:
        stopped = await service.call(
            "orch_stop_gate", {"job": str(queued.job), "reason": "not now"}
        )
        assert getattr(stopped, "state", None) is GateState.STOPPED
        job = await _ended(service, queued.job, (GateState.STOPPED,))
        assert job.why == "not now"

        listed = await service.call("list_events", {"type": "orch.gate.*"})
    finally:
        current_principal.reset(token)
    kinds = [one.type for one in getattr(listed, "events", [])]
    assert "orch.gate.started" in kinds
    assert "orch.gate.ended" in kinds


async def test_a_second_push_of_the_same_head_answers_the_same_job(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    script = home / "gate-slow2.sh"
    script.write_text("sleep 0.3\n")
    await set_gate(service, ["sh", str(script)])
    first = await pushed(service, key="F-1.1", title="It")
    second = await pushed(service, key="F-1.1", title="It")
    assert first.job is not None
    assert second.job == first.job
    job = await _ended(service, first.job, (GateState.PASSED,))
    assert job.state is GateState.PASSED
    assert job.pull


async def test_get_gate_and_ahead_of_an_ended_job(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    await set_gate(service, ["true"])
    queued = await pushed(service, key="F-1.1", title="It")
    assert queued.job is not None
    job = await _ended(service, queued.job, (GateState.PASSED,))
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    gates = app.gate_jobs
    assert gates is not None
    assert await gates.ahead(job) == 0
    info = await service.call("orch_get_gate", {"job": str(job.id)})
    assert getattr(info, "id", None) == job.id
    assert getattr(info, "output", None) == job.output


async def test_stopping_a_waiting_job_and_unknown_job(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    from uuid import uuid4

    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    gates = app.gate_jobs
    assert gates is not None
    assert await gates.stop(uuid4()) is None
    script = home / "gate-wait2.sh"
    script.write_text("sleep 5\n")
    await set_gate(service, ["sh", str(script)])
    queued = await pushed(service, key="F-1.1", title="It")
    assert queued.job is not None
    stopped = await gates.stop(queued.job, "enough")
    assert stopped is not None
    assert stopped.state is GateState.STOPPED
    with pytest.raises(NotAllowed, match="already ended"):
        await gates.stop(queued.job, "again")


async def test_a_task_blocked_while_its_gate_runs_stops_the_job(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    script = home / "gate-wait3.sh"
    script.write_text("sleep 5\n")
    await set_gate(service, ["sh", str(script)])
    queued = await pushed(service, key="F-1.1", title="It")
    assert queued.job is not None
    records = AppRecords(service.db)
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    await TaskRecords(records).save_all([task.model_copy(update={"state": BLOCKED})])
    job = await _ended(service, queued.job, (GateState.STOPPED,))
    assert job.state is GateState.STOPPED


async def test_a_running_job_found_at_start_is_put_back_once_then_failed(
    service: UDLService, worktree: Path, home: Path, as_agent: None, serving: None
) -> None:
    from datetime import UTC, datetime
    from uuid import uuid4

    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    gates = app.gate_jobs
    assert gates is not None
    records = GateJobRecords(AppRecords(service.db))
    now = datetime.now(UTC)
    job = GateJob(
        id=uuid4(),
        project="udl",
        task="F-1.1",
        agent=AGENT,
        host="local",
        purpose=GatePurpose.PUSH,
        check="gate",
        sha="a" * 40,
        origin_sha="b" * 40,
        state=GateState.RUNNING,
        title="It",
        body="",
        queued_at=now,
        started_at=now,
        attempts=1,
    )
    await records.save(job)
    await gates.recover()
    found = await records.job(job.id)
    assert found is not None
    assert found.state is GateState.WAITING
    assert found.attempts == 1
    await records.save(found.model_copy(update={"state": GateState.RUNNING, "attempts": 2}))
    await gates.recover()
    found = await records.job(job.id)
    assert found is not None
    assert found.state is GateState.FAILED
