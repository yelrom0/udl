"""
-----------------------
- test_references.py -
-----------------------

45.22: what the references in a text point at — `orch_references` resolves each one against udl
and GitHub, in the order asked, and leaves out the ones that are missing.
"""

# System Imports
import asyncio
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.clock import FakeClock
from support.engine import registry as base_registry
from support.engine import settings
from support.github import BASE, FakeGitHub, repo_body
from support.interfaces import Harness
from udl.core.service import UDLService
from udl.db.records import Record, RecordQuery
from udl.hosts import Host
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.integrations.models import ConnectAccountRequest
from udl.people.policy import Statement
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import (
    CustomRole,
    Membership,
    Role,
    RoleBinding,
    User,
    UserStatus,
)
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import actions as acted
from udl.plugins.apps.orch.links import LinkRecords
from udl.plugins.apps.orch.models import OwnerKind, PullState, References
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Feature,
    FeatureRecords,
    Project,
    ProjectRecords,
    Question,
    QuestionRecords,
    Repo,
    RepoRecords,
    Task,
    TaskRecords,
)
from udl.plugins.integrations.base import ConnectMethod
from udl.plugins.integrations.github.plugin import GitHubIntegration
from udl.plugins.registry import APPS, INTEGRATIONS

REPO: str = "acme/widgets"
OTHER: str = "acme/other"
TOKEN: str = "token-work"  # noqa: S105 - (a fake's own)


@pytest.fixture
async def references_service(tmp_path: Path) -> AsyncIterator[tuple[UDLService, FakeGitHub]]:
    fake = FakeGitHub(token=TOKEN)
    fake.repos.setdefault(OTHER, repo_body(OTHER))
    harness = Harness(tmp_path)
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    harness.registry.register(APPS, Orch)
    harness.http = fake.http()
    async with harness.service() as service:
        await service.db.upsert_record(Host.local(str(tmp_path)))
        await service.connect_account(
            ConnectAccountRequest(
                integration="github",
                name="work",
                method=ConnectMethod.TOKENS,
                options={"api_url": BASE, "repos": [REPO, OTHER]},
                tokens={"token": SecretStr(TOKEN)},
            )
        )
        records = AppRecords(service.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await FeatureRecords(records).save_feature(
            Feature(project="udl", key="F-1", title="Links in text", spec="Build **it**")
        )
        await RepoRecords(records).save_repo(
            Repo(
                project="udl",
                name="widgets",
                github=REPO,
                account="github:work",
                base_branch="main",
            )
        )
        await TaskRecords(records).save_task(
            Task(
                project="udl",
                feature="F-1",
                key="F-1.1",
                title="References",
                spec="The task spec",
                repo="widgets",
            )
        )
        await QuestionRecords(records).save_question(
            Question(
                project="udl",
                key="Q-1",
                title="Which one?",
                text="**Which** one?",
                asked_by="user:me",
            )
        )
        await acted.set_action(
            acted.ActionRecords(records), project="udl", title="Send key", text="The **key**"
        )
        await AgentRecords(records).save_agent(
            Agent(name="deepseek-a", title="DeepSeek A", runner="command", brief="**Builds** it")
        )
        committed = datetime(2026, 12, 24, 8, 0, tzinfo=UTC)
        _seed_github(fake, committed)
        yield service, fake


def _seed_github(fake: FakeGitHub, committed: datetime) -> None:
    fake.add_issue(REPO, 12, title="Something broke", body="It says something.")
    fake.add_commit(
        REPO, "0edfd354", message="First line\n\nBody", author="Dev", committed_at=committed
    )
    fake.set_branch(REPO, "feat/x", "abc123", ["src/udl/hub/app.py"])
    fake.set_branch(REPO, "main", "def456", ["src/udl/hub/app.py", "README.md"])
    fake.open_pull(repo=OTHER, number=70, title="Other pull", head="feat/other", sha="abc1234d")
    fake.add_issue(OTHER, 71, title="Other issue", body="Other body")
    fake.add_commit(OTHER, "abc1234d", message="Other commit")
    fake.set_branch(OTHER, "feat/other", "abc1234d", ["src/other.py"])
    fake.set_branch(OTHER, "main", "abc1234d", ["src/other.py"])


async def test_each_reference_in_a_text_is_resolved_in_order(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, _fake = references_service
    asked = [
        "F-1.1",
        "udl:feature/udl/F-1",
        "F-1",
        "udl:question/udl/Q-1",
        "Q-1",
        "udl:action/udl/A-1",
        "A-1",
        "udl:agent/deepseek-a",
        "https://github.com/acme/widgets/pull/7",
        "https://github.com/acme/widgets/issues/12",
        "https://github.com/acme/widgets/commit/0edfd354",
        "feat/x",
        "src/udl/hub/app.py:40-52",
        "#7",
        "#12",
    ]

    answer = await service.call("orch_references", {"project": "udl", "refs": asked})

    assert isinstance(answer, References)
    assert [one.ref for one in answer.refs] == asked
    by_ref = {one.ref: one for one in answer.refs}
    task = by_ref["F-1.1"]
    assert (task.kind, task.key, task.title, task.state, task.url, task.project) == (
        "task",
        "F-1.1",
        "References",
        "open",
        "udl:task/udl/F-1.1",
        "udl",
    )
    assert (task.summary, task.assignee, task.size) == ("The task spec", None, None)
    feature = by_ref["udl:feature/udl/F-1"]
    assert (feature.kind, feature.key, feature.title, feature.state, feature.url) == (
        "feature",
        "F-1",
        "Links in text",
        "planned",
        "udl:feature/udl/F-1",
    )
    assert feature.summary == "Build it"
    assert by_ref["F-1"] == feature.model_copy(update={"ref": "F-1"})
    question = by_ref["udl:question/udl/Q-1"]
    assert (question.kind, question.key, question.title, question.url) == (
        "question",
        "Q-1",
        "Which one?",
        "udl:question/udl/Q-1",
    )
    assert question.summary == "Which one?"
    assert by_ref["Q-1"] == question.model_copy(update={"ref": "Q-1"})
    action = by_ref["udl:action/udl/A-1"]
    assert (action.kind, action.key, action.title, action.url) == (
        "action",
        "A-1",
        "Send key",
        "udl:action/udl/A-1",
    )
    assert action.summary == "The key"
    assert by_ref["A-1"] == action.model_copy(update={"ref": "A-1"})
    agent = by_ref["udl:agent/deepseek-a"]
    assert (agent.kind, agent.key, agent.title, agent.url, agent.project) == (
        "agent",
        "deepseek-a",
        "DeepSeek A",
        "udl:agent/deepseek-a",
        "",
    )
    assert agent.summary == "Builds it"
    pull = by_ref["https://github.com/acme/widgets/pull/7"]
    assert (pull.kind, pull.key, pull.title, pull.state, pull.url) == (
        "pull",
        "7",
        "Add a widget",
        "open",
        "https://github.com/acme/widgets/pull/7",
    )
    assert pull.summary == "It adds a widget"
    assert (pull.checks, pull.review) == (None, None)
    issue = by_ref["https://github.com/acme/widgets/issues/12"]
    assert (issue.kind, issue.key, issue.title, issue.state, issue.url) == (
        "issue",
        "12",
        "Something broke",
        "open",
        "https://github.com/acme/widgets/issues/12",
    )
    assert issue.summary == "It says something."
    assert issue.updated_at is not None
    commit = by_ref["https://github.com/acme/widgets/commit/0edfd354"]
    assert (commit.kind, commit.key, commit.title, commit.url) == (
        "commit",
        "0edfd354",
        "First line",
        "https://github.com/acme/widgets/commit/0edfd354",
    )
    assert commit.summary == "First line Body"
    branch = by_ref["feat/x"]
    assert (branch.kind, branch.key, branch.title, branch.url) == (
        "branch",
        "feat/x",
        "feat/x",
        "https://github.com/acme/widgets/tree/feat/x",
    )
    file = by_ref["src/udl/hub/app.py:40-52"]
    assert (file.kind, file.key, file.title, file.url) == (
        "file",
        "src/udl/hub/app.py",
        "src/udl/hub/app.py",
        "https://github.com/acme/widgets/blob/main/src/udl/hub/app.py#L40-L52",
    )
    bare_pull = by_ref["#7"]
    assert (bare_pull.kind, bare_pull.key, bare_pull.url) == (
        "pull",
        "7",
        "https://github.com/acme/widgets/pull/7",
    )
    bare_issue = by_ref["#12"]
    assert (bare_issue.kind, bare_issue.key, bare_issue.url) == (
        "issue",
        "12",
        "https://github.com/acme/widgets/issues/12",
    )


async def test_missing_references_are_left_out(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, _fake = references_service
    asked = [
        "udl:task/udl/99.9",
        "udl:feature/udl/F-9",
        "udl:question/udl/Q-9",
        "udl:action/udl/A-9",
        "udl:agent/nobody",
        "https://github.com/acme/widgets/issues/999",
        "https://github.com/acme/widgets/pull/999",
        "https://github.com/acme/widgets/commit/abcdef1",
        "feat/nope",
        "missing/thing.py",
        "#999",
        "not a reference",
        "udl:task/udl/F-1.1",
    ]

    answer = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": asked})
    )

    assert [one.ref for one in answer.refs] == ["udl:task/udl/F-1.1"]


async def test_a_bare_key_is_a_task_and_a_file_address_can_be_a_github_url(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, _fake = references_service

    answer = References.model_validate(
        await service.call(
            "orch_references",
            {
                "project": "udl",
                "refs": [
                    "F-1.1",
                    "https://github.com/acme/widgets/blob/main/src/udl/hub/app.py#L10",
                ],
            },
        )
    )

    assert [(one.kind, one.key) for one in answer.refs] == [
        ("task", "F-1.1"),
        ("file", "src/udl/hub/app.py"),
    ]
    assert answer.refs[1].url == (
        "https://github.com/acme/widgets/blob/main/src/udl/hub/app.py#L10"
    )


async def test_a_bare_number_is_a_feature_key(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, _fake = references_service
    await FeatureRecords(AppRecords(service.db)).save_feature(
        Feature(project="udl", key="45", title="A numbered feature")
    )

    answer = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": ["45"]})
    )

    assert [(one.ref, one.kind, one.key, one.title, one.url) for one in answer.refs] == [
        ("45", "feature", "45", "A numbered feature", "udl:feature/udl/45")
    ]


async def test_a_stored_link_is_used_before_github(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = references_service
    records = AppRecords(service.db)
    tasks = TaskRecords(records)
    task = await tasks.task("udl", "F-1.1")
    assert task is not None
    await tasks.save_task(task.model_copy(update={"assignee": "deepseek-a", "size": "M"}))
    links = LinkRecords(records)
    await links.add(
        project="udl",
        owner_kind=OwnerKind.TASK,
        owner="F-1.1",
        kind="pull",
        url="https://github.com/acme/widgets/pull/7",
        title="Stored pull",
        state=PullState(state="merged", checks="pass", review="approved"),
    )
    await links.add(
        project="udl",
        owner_kind=OwnerKind.TASK,
        owner="F-1.1",
        kind="issue",
        url="https://github.com/acme/widgets/issues/12",
        title="Stored issue",
        state=PullState(state="closed"),
    )
    before = len(fake.calls)

    answer = References.model_validate(
        await service.call(
            "orch_references",
            {
                "project": "udl",
                "refs": [
                    "#7",
                    "https://github.com/acme/widgets/pull/7",
                    "#12",
                    "https://github.com/acme/widgets/issues/12",
                ],
            },
        )
    )

    assert len(fake.calls) == before
    assert [
        (
            one.ref,
            one.kind,
            one.key,
            one.title,
            one.state,
            one.checks,
            one.review,
            one.assignee,
            one.size,
        )
        for one in answer.refs
    ] == [
        ("#7", "pull", "7", "Stored pull", "merged", "pass", "approved", "deepseek-a", "M"),
        (
            "https://github.com/acme/widgets/pull/7",
            "pull",
            "7",
            "Stored pull",
            "merged",
            "pass",
            "approved",
            "deepseek-a",
            "M",
        ),
        ("#12", "issue", "12", "Stored issue", "closed", None, None, "deepseek-a", "M"),
        (
            "https://github.com/acme/widgets/issues/12",
            "issue",
            "12",
            "Stored issue",
            "closed",
            None,
            None,
            "deepseek-a",
            "M",
        ),
    ]


async def test_200_refs_read_udl_in_a_fixed_number_of_queries(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, _fake = references_service
    await service.call("orch_references", {"project": "udl", "refs": ["F-1.1"]})

    async def count(refs: list[str]) -> int:
        seen = 0
        original = service.db.list_records

        async def listing(kind: type[Record], query: RecordQuery) -> list[Record]:
            nonlocal seen
            seen += 1
            return list(await original(kind, query))

        service.db.list_records = listing
        try:
            await service.call("orch_references", {"project": "udl", "refs": refs})
        finally:
            service.db.list_records = original
        return seen

    one = await count(["F-1.1"])
    many = await count(["F-1.1", "F-1", "Q-1", "A-1"] * 50)
    assert many == one


async def test_github_answers_are_cached_and_a_slow_one_is_left_out(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = references_service
    commit = "https://github.com/acme/widgets/commit/0edfd354"
    await service.call("orch_references", {"project": "udl", "refs": [commit]})
    before = len(fake.calls)

    cached = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [commit]})
    )

    assert len(fake.calls) == before
    assert [one.ref for one in cached.refs] == [commit]

    fake.delay = 2.0
    started = time.monotonic()
    slow = References.model_validate(
        await service.call(
            "orch_references",
            {"project": "udl", "refs": ["F-1.1", "https://github.com/acme/widgets/issues/12"]},
        )
    )
    assert time.monotonic() - started < 2.5
    assert [one.ref for one in slow.refs] == ["F-1.1"]
    assert slow.later == ["https://github.com/acme/widgets/issues/12"]

    # (The slow read goes on behind the answer and is remembered; the next ask has it.)
    await asyncio.sleep(2.1)
    before = len(fake.calls)
    again = References.model_validate(
        await service.call(
            "orch_references",
            {"project": "udl", "refs": ["https://github.com/acme/widgets/issues/12"]},
        )
    )
    assert [one.ref for one in again.refs] == ["https://github.com/acme/widgets/issues/12"]
    assert len(fake.calls) == before


async def test_a_brief_pull_answers_at_three_seconds_without_another_request(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = references_service
    url = "https://github.com/acme/widgets/pull/7"
    fake.delay = 3.0
    started = time.monotonic()
    first = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [url]})
    )
    assert time.monotonic() - started < 2.5
    assert first.refs == []
    assert first.later == [url]

    await asyncio.sleep(2.0)
    before = len(fake.calls)
    second = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [url]})
    )
    assert [one.ref for one in second.refs] == [url]
    assert len(fake.calls) == before


async def test_twelve_pulls_are_all_found_after_at_most_two_asks(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = references_service
    numbers = list(range(100, 112))
    for number in numbers:
        fake.open_pull(repo=REPO, number=number, title=f"Pull {number}")
    fake.delay = 0.4
    refs = [f"https://github.com/acme/widgets/pull/{number}" for number in numbers]

    first = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": refs})
    )
    assert len(first.refs) + len(first.later) == 12
    second = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": refs})
    )
    assert {one.ref for one in first.refs} | {one.ref for one in second.refs} == set(refs)
    assert second.later == []
    assert all(one.checks is None and one.review is None for one in first.refs + second.refs)


async def test_a_failure_is_remembered_for_30_seconds(
    references_service: tuple[UDLService, FakeGitHub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, fake = references_service
    clock = FakeClock()
    monkeypatch.setattr(service.memory.github, "_clock", clock)
    url = "https://github.com/acme/widgets/pull/7"
    fake.refuse = True
    first = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [url]})
    )
    assert first.refs == []
    assert first.later == [url]
    calls = len(fake.calls)
    await asyncio.sleep(0.05)
    assert len(fake.calls) == calls

    again = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [url]})
    )
    assert again.refs == []
    assert again.later == [url]
    assert len(fake.calls) == calls

    fake.refuse = False
    await clock.advance(timedelta(seconds=31))
    third = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [url]})
    )
    assert third.refs == []
    assert third.later == [url]
    await asyncio.sleep(0.05)
    fourth = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [url]})
    )
    assert [one.ref for one in fourth.refs] == [url]
    assert len(fake.calls) > calls


async def test_a_known_answer_stays_while_it_renews_and_after_a_failed_renewal(
    references_service: tuple[UDLService, FakeGitHub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, fake = references_service
    clock = FakeClock()
    monkeypatch.setattr(service.memory.github, "_clock", clock)
    url = "https://github.com/acme/widgets/pull/7"
    first = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [url]})
    )
    assert [one.title for one in first.refs] == ["Add a widget"]

    fake.pulls[REPO][0] = fake.pulls[REPO][0].model_copy(update={"title": "Renamed pull"})
    await clock.advance(timedelta(seconds=301))
    stale = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [url]})
    )
    assert [one.title for one in stale.refs] == ["Add a widget"]
    assert stale.later == []
    await asyncio.sleep(0.05)
    renewed = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [url]})
    )
    assert [one.title for one in renewed.refs] == ["Renamed pull"]

    fake.refuse = True
    await clock.advance(timedelta(seconds=301))
    failed = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [url]})
    )
    assert [one.title for one in failed.refs] == ["Renamed pull"]
    assert failed.later == []
    await asyncio.sleep(0.05)
    kept = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [url]})
    )
    assert [one.title for one in kept.refs] == ["Renamed pull"]
    assert kept.later == []


async def test_remembered_answers_cost_no_budget(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = references_service
    refs: list[str] = []
    for index in range(40):
        sha = f"{index:07x}a"
        fake.add_commit(REPO, sha, message=f"Commit {index}")
        refs.append(f"https://github.com/{REPO}/commit/{sha}")
    found: set[str] = set()
    for _ in range(3):
        answer = References.model_validate(
            await service.call("orch_references", {"project": "udl", "refs": refs})
        )
        found.update(one.ref for one in answer.refs)
        if len(found) == 40:
            assert answer.later == []
            break
    assert found == set(refs)


async def test_forty_slow_lookups_at_once_start_sixteen_requests(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = references_service
    urls: list[str] = []
    for number in range(200, 240):
        fake.open_pull(repo=REPO, number=number, title=f"Pull {number}")
        urls.append(f"https://github.com/acme/widgets/pull/{number}")
    fake.delay = 3.0
    fake.calls.clear()

    answers = [
        References.model_validate(one)
        for one in await asyncio.gather(
            *(service.call("orch_references", {"project": "udl", "refs": [url]}) for url in urls)
        )
    ]

    assert all(answer.later == [url] for answer, url in zip(answers, urls, strict=True))
    await asyncio.sleep(2.0)
    assert len(fake.calls) == 16


async def test_many_github_refs_make_at_most_a_few_requests(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = references_service
    refs: list[str] = []
    for index in range(200):
        sha = f"{index:07x}a"
        fake.add_commit(REPO, sha, message=f"Commit {index}")
        refs.append(f"https://github.com/{REPO}/commit/{sha}")
    fake.calls.clear()

    answer = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": refs})
    )

    assert len(fake.calls) <= 18
    assert len(answer.refs) == 16


async def test_a_repository_that_is_not_the_projects_is_not_asked_about(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = references_service
    before = len(fake.calls)
    refs = [
        f"https://github.com/{OTHER}/pull/70",
        f"https://github.com/{OTHER}/issues/71",
        f"https://github.com/{OTHER}/commit/abc1234d",
        f"https://github.com/{OTHER}/tree/feat/other",
        f"https://github.com/{OTHER}/blob/feat/other/src/other.py",
    ]

    answer = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": refs})
    )

    assert answer.refs == []
    assert len(fake.calls) == before


async def test_a_stored_link_to_another_repository_is_kept(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = references_service
    records = AppRecords(service.db)
    url = f"https://github.com/{OTHER}/pull/70"
    await LinkRecords(records).add(
        project="udl",
        owner_kind=OwnerKind.TASK,
        owner="F-1.1",
        kind="pull",
        url=url,
        title="Stored other",
    )
    before = len(fake.calls)

    answer = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [url]})
    )

    assert [(one.ref, one.title, one.url) for one in answer.refs] == [(url, "Stored other", url)]
    assert len(fake.calls) == before


async def test_a_disconnected_account_is_not_asked_about(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = references_service
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(Project(name="otherproj", title="Other"))
    await RepoRecords(records).save_repo(
        Repo(
            project="otherproj",
            name="other",
            github=OTHER,
            account="github:work",
            base_branch="main",
        )
    )
    await service.call("disconnect_account", {"account": "github:work"})
    before = len(fake.calls)
    refs = [
        f"https://github.com/{OTHER}/pull/70",
        f"https://github.com/{OTHER}/issues/71",
        f"https://github.com/{OTHER}/commit/abc1234d",
        f"https://github.com/{OTHER}/tree/feat/other",
        f"https://github.com/{OTHER}/blob/feat/other/src/other.py",
        "#70",
    ]

    answer = References.model_validate(
        await service.call("orch_references", {"project": "otherproj", "refs": refs})
    )

    assert answer.refs == []
    assert len(fake.calls) == before


async def test_three_refs_read_only_what_they_name_in_a_project_of_800_tasks(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, _fake = references_service
    refs = ["F-1.1", "Q-1", "https://github.com/acme/widgets/pull/7"]

    async def count() -> tuple[int, int]:
        queries = 0
        reads = 0
        original = service.db.list_records

        async def listing(kind: type[Record], query: RecordQuery) -> list[Record]:
            nonlocal queries, reads
            queries += 1
            found = list(await original(kind, query))
            reads += len(found)
            return found

        service.db.list_records = listing
        try:
            await service.call("orch_references", {"project": "udl", "refs": refs})
        finally:
            service.db.list_records = original
        return queries, reads

    await service.call("orch_references", {"project": "udl", "refs": refs})
    small_queries, _small_reads = await count()
    records = AppRecords(service.db)
    await TaskRecords(records).save_all(
        [
            Task(project="udl", feature="F-1", key=f"F-1.{100 + index}", title=f"Task {index}")
            for index in range(800)
        ]
    )
    big_queries, big_reads = await count()
    assert big_queries == small_queries
    assert big_reads < 20


async def test_later_names_refs_not_looked_up_for_the_budget(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = references_service
    refs = [f"https://github.com/{REPO}/pull/{number}" for number in range(100, 118)]
    for number in range(100, 118):
        fake.open_pull(repo=REPO, number=number, title=f"Pull {number}")

    answer = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": refs})
    )

    assert len(answer.refs) == 16
    assert answer.later == refs[16:]


async def test_invalid_branches_paths_and_commits_are_not_references(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = references_service
    before = len(fake.calls)
    refs = [
        "feat/../other",
        "feat/a?b",
        "feat/a#b",
        "src/../secret.py",
        "src/a?b.py",
        "src/a#b.py",
        f"https://github.com/{REPO}/blob/feat/x/../secret.py",
        f"https://github.com/{REPO}/blob/feat/x/src/a?b.py",
        f"https://github.com/{REPO}/commit/not-a-sha",
    ]

    answer = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": refs})
    )

    assert answer.refs == []
    assert len(fake.calls) == before


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )


@pytest.fixture
async def guest_references_service(
    tmp_path: Path,
) -> AsyncIterator[tuple[UDLService, User, FakeGitHub]]:
    fake = FakeGitHub(token=TOKEN)
    fake.repos.setdefault(OTHER, repo_body(OTHER))
    plugins = base_registry()
    plugins.register(INTEGRATIONS, GitHubIntegration)
    plugins.register(APPS, Orch)
    async with (
        hub_manager(hub_settings(), plugins) as hub,
        UDLService(
            settings(tmp_path),
            registry=plugins,
            workspace="acme",
            hub_db=hub,
            http=fake.http(),
        ) as service,
    ):
        await service.db.upsert_record(Host.local(str(tmp_path)))
        await service.connect_account(
            ConnectAccountRequest(
                integration="github",
                name="work",
                method=ConnectMethod.TOKENS,
                options={"api_url": BASE, "repos": [REPO, OTHER]},
                tokens={"token": SecretStr(TOKEN)},
            )
        )
        records = AppRecords(service.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        features = FeatureRecords(records)
        await features.save_feature(Feature(project="udl", key="F-1", title="Readable"))
        await features.save_feature(Feature(project="udl", key="F-2", title="Hidden"))
        tasks = TaskRecords(records)
        await tasks.save_task(
            Task(project="udl", feature="F-1", key="F-1.1", title="Readable task")
        )
        await tasks.save_task(Task(project="udl", feature="F-2", key="F-2.1", title="Hidden task"))
        await RepoRecords(records).save_repo(
            Repo(
                project="udl",
                name="widgets",
                github=REPO,
                account="github:work",
                base_branch="main",
            )
        )
        committed = datetime(2026, 12, 24, 8, 0, tzinfo=UTC)
        _seed_github(fake, committed)
        fake.open_pull(number=8, title="Hidden pull", body="Hidden")
        links = LinkRecords(records)
        await links.add(
            project="udl",
            owner_kind=OwnerKind.TASK,
            owner="F-1.1",
            kind="pull",
            url="https://github.com/acme/widgets/pull/7",
            title="Readable pull",
        )
        await links.add(
            project="udl",
            owner_kind=OwnerKind.TASK,
            owner="F-2.1",
            kind="pull",
            url="https://github.com/acme/widgets/pull/8",
            title="Hidden pull",
        )
        await links.add(
            project="udl",
            owner_kind=OwnerKind.TASK,
            owner="F-1.1",
            kind="commit",
            url="https://github.com/acme/widgets/commit/0edfd354",
            title="Readable commit",
        )
        await links.add(
            project="udl",
            owner_kind=OwnerKind.TASK,
            owner="F-1.1",
            kind="branch",
            url="https://github.com/acme/widgets/tree/feat/x",
            title="Readable branch",
        )
        user = await hub.upsert_record(
            User(handle="fay", display_name="Fay", status=UserStatus.ACTIVE)
        )
        await hub.upsert_record(Membership(user="fay", workspace="acme", role=Role.GUEST))
        await hub.upsert_record(
            CustomRole(
                workspace="acme",
                name="feature-reader",
                statements=[
                    Statement(
                        effect="allow",
                        permissions=("orch.read",),
                        resources=("feature:udl/F-1",),
                    )
                ],
            )
        )
        await hub.upsert_record(
            RoleBinding(workspace="acme", subject="user:fay", role="feature-reader")
        )
        yield service, user, fake


async def test_a_partial_caller_sees_only_what_hangs_on_a_task_they_may_read(
    guest_references_service: tuple[UDLService, User, FakeGitHub],
) -> None:
    service, user, _fake = guest_references_service
    token = current_principal.set(
        Principal(
            kind=PrincipalKind.USER,
            name=user.handle,
            user_id=user.id,
            workspace="acme",
            role="guest",
        )
    )
    try:
        answer = References.model_validate(
            await service.call(
                "orch_references",
                {
                    "project": "udl",
                    "refs": [
                        "F-1.1",
                        "F-2.1",
                        "F-1",
                        "F-2",
                        "https://github.com/acme/widgets/pull/7",
                        "#7",
                        "https://github.com/acme/widgets/pull/8",
                        "#8",
                        "https://github.com/acme/widgets/commit/0edfd354",
                        "feat/x",
                        "src/udl/hub/app.py",
                        "udl:agent/deepseek-a",
                    ],
                },
            )
        )
    finally:
        current_principal.reset(token)

    assert [(one.ref, one.kind) for one in answer.refs] == [
        ("F-1.1", "task"),
        ("F-1", "feature"),
        ("https://github.com/acme/widgets/pull/7", "pull"),
        ("#7", "pull"),
        ("https://github.com/acme/widgets/commit/0edfd354", "commit"),
        ("feat/x", "branch"),
    ]


async def test_a_reader_without_the_right_gets_nothing_from_what_is_remembered(
    guest_references_service: tuple[UDLService, User, FakeGitHub],
) -> None:
    service, user, fake = guest_references_service
    url = "https://github.com/acme/widgets/pull/8"
    warmed = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": [url]})
    )
    assert [one.ref for one in warmed.refs] == [url]
    before = len(fake.calls)
    token = current_principal.set(
        Principal(
            kind=PrincipalKind.USER,
            name=user.handle,
            user_id=user.id,
            workspace="acme",
            role="guest",
        )
    )
    try:
        answer = References.model_validate(
            await service.call("orch_references", {"project": "udl", "refs": [url]})
        )
    finally:
        current_principal.reset(token)

    assert answer.refs == []
    assert answer.later == []
    assert len(fake.calls) == before


async def test_a_stored_file_link_keeps_the_lines_of_the_reference(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = references_service
    records = AppRecords(service.db)
    links = LinkRecords(records)
    await links.add(
        project="udl",
        owner_kind=OwnerKind.TASK,
        owner="F-1.1",
        kind="file",
        url="https://github.com/acme/widgets/blob/main/src/x.py",
        title="Stored file",
        state=PullState(state="open"),
    )
    before = len(fake.calls)

    answer = References.model_validate(
        await service.call(
            "orch_references",
            {
                "project": "udl",
                "refs": [
                    "src/x.py:40-52",
                    "https://github.com/acme/widgets/blob/main/src/x.py#L40-L52",
                ],
            },
        )
    )

    assert len(fake.calls) == before
    assert [(one.ref, one.kind, one.url) for one in answer.refs] == [
        (
            "src/x.py:40-52",
            "file",
            "https://github.com/acme/widgets/blob/main/src/x.py#L40-L52",
        ),
        (
            "https://github.com/acme/widgets/blob/main/src/x.py#L40-L52",
            "file",
            "https://github.com/acme/widgets/blob/main/src/x.py#L40-L52",
        ),
    ]


@pytest.mark.parametrize("status", [403, 404])
async def test_a_bare_number_whose_pull_is_missing_and_issue_is_refused_stays_text(
    references_service: tuple[UDLService, FakeGitHub], status: int
) -> None:
    service, fake = references_service
    fake.fail[f"GET /repos/{REPO}/issues/99"] = status

    answer = References.model_validate(
        await service.call("orch_references", {"project": "udl", "refs": ["#99"]})
    )

    assert answer.refs == []
    assert answer.later == []
