"""
----------------------
- test_list_reads.py -
----------------------

What the merge list and the inbox read (45.56): a pull that was read within the last minute will do
for a list, while what a merge is decided on is asked of GitHub now; and what every row needs (the
tasks' states, the repos' accounts, the agents, the reviews) is read once for all of them, so the
reads do not grow with the open pulls
"""

# System Imports
from collections import Counter
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Package Imports
import pytest
from pydantic import BaseModel, ConfigDict

# Local Imports
from support.engine import registry, settings
from udl.core.operations import OperationHints
from udl.core.service import UDLService
from udl.db.records import Record, RecordQuery
from udl.plugins.apps.base import AppPlugin, AppRecords, AppSettings
from udl.plugins.apps.orch.agents import ManagerPowers
from udl.plugins.apps.orch.models import (
    READY,
    Action,
    Actions,
    AgentRole,
    Inbox,
    ManagerVerdict,
    MergeList,
    OwnerKind,
    Principal,
    Questions,
    Readiness,
)
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Feature,
    FeatureRecords,
    LinkRecords,
    Project,
    ProjectRecords,
    Repo,
    RepoRecords,
    Review,
    ReviewRecords,
    Task,
    TaskRecords,
)
from udl.plugins.registry import APPS, PluginRegistry

HEAD = "dc1fd19aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FakePull(_Model):
    """A `github_get_pull` answer, as readiness reads it: open, clean and all clear."""

    repo: str = "yelrom0/udl"
    number: int = 1
    title: str = "It"
    state: str = "open"
    draft: bool = False
    merged: bool = False
    mergeable: bool | None = True
    mergeable_state: str = "clean"
    head: str = "feat/it"
    head_sha: str = HEAD
    head_committed_at: datetime | None = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    base: str = "main"
    author: str = "doer"
    html_url: str = "https://github.com/yelrom0/udl/pull/1"
    checks: list[dict[str, Any]] = [
        {
            "name": "check",
            "status": "completed",
            "conclusion": "success",
            "started_at": "2026-11-20T09:30:00Z",
        }
    ]
    comments: list[dict[str, Any]] = [
        {
            "author": "claude[bot]",
            "body": "## Follow-up review: it (#1), after dc1fd19\n\n**Verdict: all clear**\n",
            "created_at": "2026-11-20T10:00:00Z",
        }
    ]


class GetPullRequest(_Model):
    """`github_get_pull`'s request, with how old its answer may be."""

    repo: str
    number: int
    max_age: int = 0


class MergePullRequest(_Model):
    """`github_merge_pull`'s request, as the fake reads it."""

    repo: str
    number: int
    sha: str
    confirm: str
    method: str = "squash"


class MergeResult(_Model):
    """`github_merge_pull`'s answer."""

    merged: bool = True
    sha: str = HEAD
    message: str = "merged"


class FakeGitHub(AppPlugin[AppSettings]):
    """A `github` app that answers a clean pull, and remembers how each was asked for."""

    name = "github"
    title = "GitHub (fake)"

    def __init__(self, settings_: AppSettings | None = None, **kwargs: object) -> None:
        super().__init__(settings_ or AppSettings(), **kwargs)  # pyright: ignore[reportArgumentType]

    asked: list[GetPullRequest]

    @classmethod
    def operations(cls) -> list[Any]:
        return [
            cls.operation(
                "get_pull", title="One pull", hints=OperationHints(read_only=True, open_world=True)
            ),
            cls.operation(
                "merge_pull",
                title="Merge a pull",
                hints=OperationHints(destructive=True, open_world=True, admin=True, mcp=False),
            ),
        ]

    async def get_pull(self, request: GetPullRequest) -> FakePull:
        """A clean pull, for whatever number is asked."""
        type(self).asked.append(request)
        return FakePull(number=request.number)

    async def merge_pull(self, request: MergePullRequest) -> MergeResult:
        """Every merge works."""
        return MergeResult(sha=request.sha)


def orch_registry() -> PluginRegistry:
    """The memory database, the secret store, the fake github and the orch app."""
    plugins = registry()
    plugins.register(APPS, FakeGitHub)
    plugins.register(APPS, Orch)
    return plugins


@asynccontextmanager
async def planned(tmp_path: Path, pulls: int) -> AsyncGenerator[UDLService]:
    """A service whose project has `pulls` ready tasks, each with its open pull: an agent's, with a
    manager above it who reviews, and a repo of the project's own."""
    FakeGitHub.asked = []
    async with UDLService(settings(tmp_path), registry=orch_registry()) as running:
        records = AppRecords(running.db)
        await ProjectRecords(records).save_project(
            Project(name="udl", title="udl", review_bot="claude[bot]", promotion=["main"])
        )
        await RepoRecords(records).save_repo(
            Repo(project="udl", name="udl", github="yelrom0/udl", account="github:work")
        )
        agents = AgentRecords(records)
        await agents.save_agent(
            Agent(
                name="boss",
                title="boss",
                runner="github",
                role=AgentRole.MANAGER,
                manages=ManagerPowers(review=True),
            )
        )
        await agents.save_agent(
            Agent(
                name="doer",
                title="doer",
                runner="github",
                role=AgentRole.IMPLEMENTER,
                manager="boss",
            )
        )
        await FeatureRecords(records).save_feature(Feature(project="udl", key="F-1", title="It"))
        tasks = TaskRecords(records)
        for number in range(1, pulls + 1):
            await tasks.save_task(
                Task(
                    project="udl",
                    feature="F-1",
                    key=f"F-1.{number}",
                    title=f"Number {number}",
                    assignee="doer",
                    repo="udl",
                )
            )
            await LinkRecords(records).add(
                project="udl",
                owner_kind=OwnerKind.TASK,
                owner=f"F-1.{number}",
                kind="pull",
                url=f"https://github.com/yelrom0/udl/pull/{number}",
            )
            for state, by in (
                ("in_progress", Principal(kind="system", role="start")),
                (READY, Principal(kind="system", role="ready")),
            ):
                found = await tasks.task("udl", f"F-1.{number}")
                assert found is not None
                await tasks.move(found, state, by=by)
        yield running


def counted(service: UDLService, monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """How often each kind of record is listed from now on."""
    kinds: Counter[str] = Counter()
    original = service.db.list_records

    async def counting(kind: type[Record], query: RecordQuery) -> list[Record]:
        kinds[kind.__name__] += 1
        return list(await original(kind, query))

    monkeypatch.setattr(service.db, "list_records", counting)
    return kinds


@pytest.mark.parametrize("operation", ["orch_merge_list", "orch_inbox"])
async def test_the_reads_do_not_grow_with_the_open_pulls(
    tmp_path: Path, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    found: dict[int, Counter[str]] = {}
    for pulls in (1, 8):
        async with planned(tmp_path / str(pulls), pulls) as service:
            with monkeypatch.context() as patched:
                kinds = counted(service, patched)
                await service.call(operation, {"project": "udl"})
            # (Each call of another plugin asks the audit log whether it is on.)
            del kinds["AuditSwitch"]
            found[pulls] = Counter(kinds)
            assert len(FakeGitHub.asked) == pulls

    assert found[1] == found[8]


async def test_the_inbox_reads_the_tasks_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with planned(tmp_path, 3) as service:
        await service.call("orch_ask", {"task": "F-1.1", "title": "Which theme?"})
        await service.call("orch_set_action", {"task": "F-1.2", "title": "Look at it"})
        kinds = counted(service, monkeypatch)

        found = await service.call("orch_inbox", {"project": "udl"})

        assert isinstance(found, Inbox)
        assert [one.title for one in found.questions] == ["Which theme?"]
        assert [one.title for one in found.actions] == ["Look at it"]
        assert len(found.merge.ready) == 3
        assert kinds["Task"] == 1


@pytest.mark.parametrize("operation", ["orch_merge_list", "orch_inbox"])
async def test_a_pull_read_within_the_minute_will_do_for_a_list(
    tmp_path: Path, operation: str
) -> None:
    async with planned(tmp_path, 2) as service:
        await service.call(operation, {"project": "udl"})

        assert sorted((one.number, one.max_age) for one in FakeGitHub.asked) == [(1, 60), (2, 60)]


async def test_what_is_decided_on_is_asked_of_github_now(tmp_path: Path) -> None:
    async with planned(tmp_path, 1) as service:
        await ReviewRecords(AppRecords(service.db)).save_review(
            Review(project="udl", task="F-1.1", head=HEAD, verdict="approve", by="boss")
        )
        await service.call("orch_readiness", {"project": "udl", "key": "F-1.1"})
        await service.call(
            "orch_merge",
            {"project": "udl", "key": "F-1.1", "confirm": "yelrom0/udl#1", "sha": HEAD},
        )

        assert len(FakeGitHub.asked) >= 2
        assert {one.max_age for one in FakeGitHub.asked} == {0}


@pytest.mark.parametrize("verdict", [None, "approve", "changes"])
async def test_a_row_says_what_readiness_says(
    tmp_path: Path, verdict: ManagerVerdict | None
) -> None:
    """(What is read once for all the rows comes to the same as what is read for one task.)"""
    async with planned(tmp_path, 2) as service:
        if verdict is not None:
            await ReviewRecords(AppRecords(service.db)).save_review(
                Review(project="udl", task="F-1.1", head=HEAD, verdict=verdict, by="boss")
            )
        listed = await service.call("orch_merge_list", {"project": "udl"})
        assert isinstance(listed, MergeList)
        rows = {one.task: one.blockers for one in listed.ready}

        for key in ("F-1.1", "F-1.2"):
            one = await service.call("orch_readiness", {"project": "udl", "key": key})
            assert isinstance(one, Readiness)
            assert rows[key] == one.blockers
        assert (rows["F-1.1"] == []) is (verdict == "approve")
        assert rows["F-1.2"] != []


async def test_the_to_dos_notes_are_read_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with planned(tmp_path, 1) as service:
        for title in ("One", "Two", "Three"):
            made = await service.call("orch_set_action", {"task": "F-1.1", "title": title})
            assert isinstance(made, Action)
            await service.call(
                "orch_add_note",
                {"owner_kind": "action", "owner": made.key, "text": f"About {title}"},
            )
        kinds = counted(service, monkeypatch)

        found = await service.call("orch_list_actions", {"project": "udl"})

        assert isinstance(found, Actions)
        assert {one.title: [note.text for note in one.notes] for one in found.actions} == {
            title: [f"About {title}"] for title in ("One", "Two", "Three")
        }
        assert kinds["Note"] == 1
        assert kinds["MentionRun"] <= 1
        assert kinds["Task"] == 1


async def test_a_list_of_more_tasks_than_one_query_names_reads_them_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("udl.plugins.apps.orch.plugin._KEYS_AT_ONCE", 1)
    async with planned(tmp_path, 3) as service:
        for key in ("F-1.1", "F-1.2"):
            await service.call("orch_ask", {"task": key, "title": f"About {key}?"})

        found = await service.call("orch_list_questions", {"project": "udl"})

        assert isinstance(found, Questions)
        assert [one.task for one in found.questions] == ["F-1.1", "F-1.2"]


async def test_the_inbox_without_its_pulls_asks_github_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(The To action page shows no pull.)"""
    async with planned(tmp_path, 2) as service:
        await service.call("orch_set_action", {"task": "F-1.2", "title": "Look at it"})
        kinds = counted(service, monkeypatch)

        found = await service.call("orch_inbox", {"project": "udl", "pulls": False})

        assert isinstance(found, Inbox)
        assert [one.title for one in found.actions] == ["Look at it"]
        assert found.merge == MergeList()
        assert FakeGitHub.asked == []
        assert not {"Link", "Review", "GateJob", "Repo"} & set(kinds)
