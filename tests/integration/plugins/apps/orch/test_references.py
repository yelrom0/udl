"""
-----------------------
- test_references.py -
-----------------------

45.22: what the references in a text point at — `orch_references` resolves each one against udl
and GitHub, in the order asked, and leaves out the ones that are missing.
"""

# System Imports
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.github import BASE, FakeGitHub
from support.interfaces import Harness
from udl.core.service import UDLService
from udl.hosts import Host
from udl.integrations.models import ConnectAccountRequest
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import actions as acted
from udl.plugins.apps.orch.models import Feature as FeatureShape
from udl.plugins.apps.orch.models import References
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
TOKEN: str = "token-work"


@pytest.fixture
async def references_service(tmp_path: Path) -> AsyncIterator[tuple[UDLService, FakeGitHub]]:
    fake = FakeGitHub(token=TOKEN)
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
                options={"api_url": BASE, "repos": [REPO]},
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
    assert (pull.checks, pull.review) == ("none", "none")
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

    answer = await service.call("orch_references", {"project": "udl", "refs": asked})

    assert [one.ref for one in answer.refs] == ["udl:task/udl/F-1.1"]


async def test_a_bare_key_is_a_task_and_a_file_address_can_be_a_github_url(
    references_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, _fake = references_service

    answer = await service.call(
        "orch_references",
        {
            "project": "udl",
            "refs": [
                "F-1.1",
                "https://github.com/acme/widgets/blob/main/src/udl/hub/app.py#L10",
            ],
        },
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

    answer = await service.call("orch_references", {"project": "udl", "refs": ["45"]})

    assert [(one.ref, one.kind, one.key, one.title, one.url) for one in answer.refs] == [
        ("45", "feature", "45", "A numbered feature", "udl:feature/udl/45")
    ]
