"""
------------------------
- test_close_thread.py -
------------------------

Finished review threads are closed in udl (45.61): a repository that merges a pull only when its
threads are closed says "blocked" and nothing more, so readiness and the merge list name the open
ones, and `orch_close_thread` closes one for the task whose pull it is on. Against the real github
integration, on a fake GitHub.
"""

# System Imports
from collections.abc import AsyncIterator, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.github import BASE, LOGIN, TOKEN, FakeGitHub
from support.interfaces import Harness
from udl.core.operations import Caller, current_caller
from udl.core.service import UDLService
from udl.errors import DoesNotExist, NotAllowed
from udl.integrations.models import ConnectAccountRequest
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import (
    IN_PROGRESS,
    READY,
    Merged,
    MergeList,
    MergePolicy,
    OwnerKind,
    PullThread,
    Readiness,
)
from udl.plugins.apps.orch.models import Principal as Who
from udl.plugins.apps.orch.plugin import Orch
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
from udl.plugins.integrations.base import ConnectMethod
from udl.plugins.integrations.github.models import GhReviewComment
from udl.plugins.integrations.github.plugin import GitHubIntegration
from udl.plugins.registry import APPS, INTEGRATIONS

REPO: str = "acme/widgets"
HEAD: str = "abc1234"
BOT: str = "claude[bot]"


@pytest.fixture
def fake() -> FakeGitHub:
    """A GitHub whose repository wants every review thread closed."""
    return FakeGitHub(threads_hold=True)


@pytest.fixture
async def service(tmp_path: Path, fake: FakeGitHub) -> AsyncIterator[UDLService]:
    """A project with a ready task (F-1.1, on pull 7) and another (F-1.2, on pull 8)."""
    harness = Harness(tmp_path)
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    harness.registry.register(APPS, Orch)
    harness.http = fake.http()
    async with harness.service() as found:
        await found.connect_account(
            ConnectAccountRequest(
                integration="github",
                name="work",
                method=ConnectMethod.TOKENS,
                options={"api_url": BASE, "repos": [REPO]},
                tokens={"token": SecretStr(TOKEN)},
            )
        )
        records = AppRecords(found.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await FeatureRecords(records).save_feature(Feature(project="udl", key="F-1", title="It"))
        await RepoRecords(records).save_repo(
            Repo(
                project="udl",
                name="widgets",
                github=REPO,
                account="github:work",
                base_branch="main",
            )
        )
        tasks = TaskRecords(records)
        for key, number in (("F-1.1", 7), ("F-1.2", 8)):
            await tasks.save_task(
                Task(
                    project="udl",
                    feature="F-1",
                    key=key,
                    title="It",
                    repo="widgets",
                    assignee="agent-1",
                )
            )
            for state in (IN_PROGRESS, READY):
                task = await tasks.task("udl", key)
                assert task is not None
                await tasks.move(task, state, by=Who(kind="human", name="yelrom0"))
            await LinkRecords(records).add(
                project="udl",
                owner_kind=OwnerKind.TASK,
                owner=key,
                kind="pull",
                url=f"https://github.com/{REPO}/pull/{number}",
            )
        yield found


@contextmanager
def over(through: Caller, who: Principal) -> Generator[None]:
    """Calls made by `who`, through `through`."""
    calling, called = current_principal.set(who), current_caller.set(through)
    try:
        yield
    finally:
        current_caller.reset(called)
        current_principal.reset(calling)


def opened(fake: FakeGitHub, *, answered: bool = False, number: int = 7) -> GhReviewComment:
    """A thread the review bot opened."""
    found = fake.review_comment(
        "**This** leaks", path="src/app.py", line=12, login=BOT, number=number
    )
    if answered:
        fake.review_comment("Fixed in abc1234", login="dev", reply_to=found.id, number=number)
    return found


async def close(service: UDLService, thread: str, **given: Any) -> PullThread:
    """Close `thread` for the task F-1.1."""
    found = await service.call("orch_close_thread", {"key": "F-1.1", "thread": thread, **given})
    assert isinstance(found, PullThread)
    return found


async def test_the_open_threads_are_what_a_blocked_pull_waits_on(
    service: UDLService, fake: FakeGitHub
) -> None:
    thread = opened(fake, answered=True)

    ready = await service.call("orch_readiness", {"key": "F-1.1"})
    listed = await service.call("orch_merge_list", {})

    assert isinstance(ready, Readiness)
    why = "GitHub says it is blocked: a review thread is open (src/app.py:12)"
    assert ready.blockers == [why]
    assert isinstance(listed, MergeList)
    row = next(one for one in listed.ready if one.task == "F-1.1")
    assert row.blockers == [why]
    assert [one.model_dump() for one in row.threads] == [
        {
            "id": fake.thread_id(thread),
            "path": "src/app.py",
            "line": 12,
            "closed": False,
            "outdated": False,
            "author": BOT,
            "text": "**This** leaks",
            "answered_by": "dev",
            "answer": "Fixed in abc1234",
            "url": thread.html_url,
        }
    ]
    assert ready.threads == row.threads
    with pytest.raises(NotAllowed, match=r"a review thread is open \(src/app\.py:12\)"):
        await service.call("orch_merge", {"key": "F-1.1", "sha": HEAD, "confirm": f"{REPO}#7"})
    assert fake.merged == []


async def test_closing_the_last_open_thread_lets_the_pull_merge(
    service: UDLService, fake: FakeGitHub
) -> None:
    thread = opened(fake, answered=True)
    await service.call("orch_merge_list", {})  # (kept for the next list, were it not for the close)

    with over(Caller.MCP, Principal(kind=PrincipalKind.OWNER, name="owner", via=Caller.MCP)):
        closed = await close(service, fake.thread_id(thread))

    assert closed.closed
    listed = await service.call("orch_merge_list", {})
    assert isinstance(listed, MergeList)
    row = next(one for one in listed.ready if one.task == "F-1.1")
    assert (row.blockers, row.threads) == ([], [])
    done = await service.call("orch_merge", {"key": "F-1.1", "sha": HEAD, "confirm": f"{REPO}#7"})
    assert isinstance(done, Merged)
    assert fake.merged == [f"{REPO}#7"]


async def test_a_thread_nobody_answered_says_what_became_of_it_first(
    service: UDLService, fake: FakeGitHub
) -> None:
    thread = opened(fake)

    with pytest.raises(NotAllowed, match="nobody answered") as refused:
        await close(service, fake.thread_id(thread))
    assert "reply" in (refused.value.hint or "")

    closed = await close(service, fake.thread_id(thread), reply="Fixed in abc1234")

    assert (closed.closed, closed.answered_by, closed.answer) == (True, LOGIN, "Fixed in abc1234")
    assert fake.review_comments[f"{REPO}#7"][-1].body == "Fixed in abc1234"


async def test_a_thread_of_another_task_s_pull_is_not_closed(
    service: UDLService, fake: FakeGitHub
) -> None:
    elsewhere = opened(fake, answered=True, number=8)

    with pytest.raises(DoesNotExist, match="acme/widgets#7 has no review thread"):
        await close(service, fake.thread_id(elsewhere))

    assert fake.closed_threads == set()


async def test_a_task_without_a_pull_has_no_thread_to_close(service: UDLService) -> None:
    records = AppRecords(service.db)
    await TaskRecords(records).save_task(
        Task(project="udl", feature="F-1", key="F-1.3", title="No pull", repo="widgets")
    )

    with pytest.raises(NotAllowed, match="it has no pull"):
        await service.call("orch_close_thread", {"key": "F-1.3", "thread": "PRRT_1"})


@pytest.mark.parametrize("policy", [MergePolicy.HUMAN, MergePolicy.AGENT])
async def test_an_agent_closes_a_thread_only_where_it_may_merge(
    service: UDLService, fake: FakeGitHub, policy: MergePolicy
) -> None:
    records = AppRecords(service.db)
    projects = ProjectRecords(records)
    project = await projects.project("udl")
    assert project is not None
    await projects.save_project(project.model_copy(update={"merge": policy}))
    thread = fake.thread_id(opened(fake, answered=True))
    agent = Principal(kind=PrincipalKind.AGENT, name="agent-1", role="implementer", via=Caller.MCP)

    with over(Caller.MCP, agent):
        if policy is MergePolicy.HUMAN:
            with pytest.raises(NotAllowed, match="not agent-1's to merge"):
                await close(service, thread)
        else:
            assert (await close(service, thread)).closed

    assert fake.closed_threads == ({thread} if policy is MergePolicy.AGENT else set())
