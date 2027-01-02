"""
---------------------------
- test_repo_account.py -
---------------------------

When a project's repo has an account, orch asks GitHub through that account — not with no
account, which is ambiguous as soon as a second GitHub account is connected (62.1).
"""

# System Imports
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

# Package Imports
import pytest
from pydantic import SecretStr
from starlette.requests import Request

# Local Imports
from support.accounts import connected
from support.git import git
from support.github import BASE, FakeGitHub
from support.interfaces import Harness
from udl.core.service import UDLService
from udl.hosts import Host
from udl.integrations.models import ConnectAccountRequest, SetAccountRequest
from udl.plugins.apps.base import AppEvent, AppRecords
from udl.plugins.apps.orch.models import (
    IN_PROGRESS,
    READY,
    GateRun,
    OwnerKind,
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
from udl.plugins.apps.orch.workspace import PushCheck, finish_push
from udl.plugins.integrations.base import AccountStatus, ConnectMethod
from udl.plugins.integrations.github.models import GhCheckOutput, GhCheckRun, GhUser
from udl.plugins.integrations.github.plugin import GitHubIntegration
from udl.plugins.registry import APPS, INTEGRATIONS

REPO: str = "acme/widgets"
PULL: str = "https://github.com/acme/widgets/pull/7"
WORK: str = "token-work"
OTHER: str = "token-other"


class TwoAccountsGitHub(FakeGitHub):
    """A fake GitHub that accepts either of two tokens (the test's two accounts)."""

    def _app_token_ok(self, request: Request) -> bool:
        auth = request.headers.get("Authorization", "")
        if auth in (f"Bearer {WORK}", f"Bearer {OTHER}"):
            return True
        return super()._app_token_ok(request)


def asked_with(fake: FakeGitHub) -> set[str]:
    """The Authorization headers GitHub saw since the last call, asserting there was one."""
    seen = [str(headers["authorization"]) for headers in fake.sent if "authorization" in headers]
    fake.sent.clear()
    assert seen, "GitHub was not asked"
    return set(seen)


async def connect(service: UDLService, name: str, token: str) -> None:
    await service.connect_account(
        ConnectAccountRequest(
            integration="github",
            name=name,
            method=ConnectMethod.TOKENS,
            options={"api_url": BASE, "repos": [REPO]},
            tokens={"token": SecretStr(token)},
        )
    )


@pytest.fixture
async def repo_service(tmp_path: Path) -> AsyncIterator[tuple[UDLService, FakeGitHub]]:
    fake = TwoAccountsGitHub(token=WORK)
    harness = Harness(tmp_path)
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    harness.registry.register(APPS, Orch)
    harness.http = fake.http()
    async with harness.service() as service:
        await service.db.upsert_record(Host.local(str(tmp_path)))
        records = AppRecords(service.db)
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
        task = Task(project="udl", feature="F-1", key="F-1.1", title="It", repo="widgets")
        await tasks.save_task(task)
        started = await tasks.task("udl", "F-1.1")
        assert started is not None
        await tasks.move(started, IN_PROGRESS, by=Who(kind="system", role="start"))
        working = await tasks.task("udl", "F-1.1")
        assert working is not None
        await tasks.move(working, READY, by=Who(kind="system", role="ready"))
        await LinkRecords(records).add(
            project="udl",
            owner_kind=OwnerKind.TASK,
            owner="F-1.1",
            kind="pull",
            url=PULL,
        )
        yield service, fake


async def test_two_accounts_use_the_repo_s_own_account(
    repo_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = repo_service
    await connect(service, "work", WORK)
    await connect(service, "other", OTHER)
    records = AppRecords(service.db)
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)

    # refresh
    link = (await LinkRecords(records).for_url(PULL))[0]
    fake.sent.clear()
    await LinkRecords(records).refresh(link, github=service, service=service)
    assert asked_with(fake) == {f"Bearer {WORK}"}

    # readiness
    fake.sent.clear()
    await service.call("orch_readiness", {"project": "udl", "key": "F-1.1"})
    assert asked_with(fake) == {f"Bearer {WORK}"}

    # closing comment (a pull closed without merging)
    fake.sent.clear()
    await app.pull_happened(
        AppEvent(
            type="github.pr.closed",
            data={"html_url": PULL},
            occurred_at=datetime.now(UTC),
        ),
        PULL,
        service=service,
    )
    assert asked_with(fake) == {f"Bearer {WORK}"}
    tasks = TaskRecords(records)
    closed = await tasks.task("udl", "F-1.1")
    assert closed is not None
    if closed.state != READY:
        await tasks.move(closed, READY, by=Who(kind="system", role="ready"))

    # suggestion row (merge list: what was read a moment ago will do for it, 45.56)
    github = await service.integrations.get("github")
    assert isinstance(github, GitHubIntegration)
    github.kept.forget("github:work", REPO, 7)
    fake.sent.clear()
    await service.call("orch_merge_list", {"project": "udl"})
    assert asked_with(fake) == {f"Bearer {WORK}"}

    # merge
    fake.sent.clear()
    await service.call(
        "orch_merge",
        {"project": "udl", "key": "F-1.1", "confirm": f"{REPO}#7", "sha": "abc1234"},
    )
    assert asked_with(fake) == {f"Bearer {WORK}"}

    # open (push)
    repo = await RepoRecords(records).repo("udl", "widgets")
    assert repo is not None
    work = service.settings.download_dir.parent / "work"
    work.mkdir(exist_ok=True)
    bare = work / "origin.git"
    checkout = work / "checkout"
    checkout.mkdir()
    git("init", "--bare", "-b", "main", str(bare), cwd=work)
    git("init", "-b", "main", cwd=checkout)
    (checkout / "README.md").write_text("udl\n")
    git("add", "README.md", cwd=checkout)
    git("commit", "-m", "the first commit", cwd=checkout)
    git("remote", "add", "origin", str(bare), cwd=checkout)
    git("push", "-u", "origin", "main", cwd=checkout)
    git("checkout", "-b", "feat/it", cwd=checkout)
    (checkout / "work.txt").write_text("the work\n")
    git("add", "work.txt", cwd=checkout)
    git("commit", "-m", "feat: the work", cwd=checkout)
    head = git("rev-parse", "HEAD", cwd=checkout)
    found = await tasks.task("udl", "F-1.1")
    assert found is not None
    shell = await service.hosts.shell("local")
    fake.sent.clear()
    await finish_push(
        found,
        check=PushCheck(path=str(checkout), branch="feat/it", origin_sha="", sha=head),
        repo=repo,
        shell=shell,
        service=service,
        records=records,
        title="It",
        body=None,
        ran=GateRun(exit_code=0, output="", seconds=0.1),
    )
    assert asked_with(fake) == {f"Bearer {WORK}"}


async def test_an_unconnected_repo_account_goes_without_one(
    repo_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = repo_service
    await connect(service, "other", OTHER)

    fake.sent.clear()
    await service.call("orch_readiness", {"project": "udl", "key": "F-1.1"})

    assert asked_with(fake) == {f"Bearer {OTHER}"}


async def test_an_unfinished_repo_account_goes_without_one(
    repo_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = repo_service
    await connected(
        service,
        "work",
        integration="github",
        method=ConnectMethod.APP,
        status=AccountStatus.PENDING,
        connected_at=None,
        options={"api_url": BASE},
    )
    await connect(service, "other", OTHER)

    fake.sent.clear()
    await service.call("orch_readiness", {"project": "udl", "key": "F-1.1"})

    assert asked_with(fake) == {f"Bearer {OTHER}"}


async def _connect_app(service: UDLService, fake: FakeGitHub) -> None:
    service.accounts.callback_url = "http://127.0.0.1:8765/accounts/callback"
    connection = await service.connect_account(
        ConnectAccountRequest(
            integration="github",
            name="work",
            method=ConnectMethod.APP,
            options={"api_url": BASE, "app_name": "udl-test", "app_workflows": False},
        )
    )
    assert connection.authorization_url is not None
    assert connection.manifest is not None
    state = parse_qs(urlsplit(connection.authorization_url).query)["state"][0]
    fake.manifest("code-1", connection.manifest)
    done = await service.accounts.complete({"code": "code-1", "state": state})
    assert done.account.status is AccountStatus.CONNECTED
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO])
    await service.set_account(SetAccountRequest(account="github:work", options={"repos": [REPO]}))


def _failed_check_for_no_author(fake: FakeGitHub) -> None:
    fake.pulls[REPO] = [
        pull.model_copy(update={"user": GhUser(login="", id=0)}) if pull.number == 7 else pull
        for pull in fake.pulls[REPO]
    ]
    fake.set_checks(
        "abc1234",
        GhCheckRun(
            id=1,
            name="claude-review",
            status="completed",
            conclusion="failure",
            output=GhCheckOutput(
                summary=(
                    "Claude Code is not allowed to create pull requests for this repository; "
                    "add the bot to allowed_bots."
                )
            ),
        ),
        repo=REPO,
    )


async def test_readiness_names_the_apps_bot_from_the_accounts_slug(
    repo_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = repo_service
    await _connect_app(service, fake)
    _failed_check_for_no_author(fake)

    answer = await service.call("orch_readiness", {"project": "udl", "key": "F-1.1"})
    assert isinstance(answer, Readiness)

    assert any("add udl-test[bot] to allowed_bots" in blocker for blocker in answer.blockers)


async def test_readiness_without_an_app_slug_names_the_apps_bot_user(
    repo_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = repo_service
    await _connect_app(service, fake)
    account = await service.accounts.get("github:work")
    options = {key: value for key, value in account.options.items() if key != "app_slug"}
    await service.accounts.save(account.model_copy(update={"options": options}))
    _failed_check_for_no_author(fake)

    answer = await service.call("orch_readiness", {"project": "udl", "key": "F-1.1"})
    assert isinstance(answer, Readiness)

    assert any(
        "the app's bot user is not named in allowed_bots" in blocker for blocker in answer.blockers
    )


async def test_readiness_with_a_gone_app_account_names_the_apps_bot_user(
    repo_service: tuple[UDLService, FakeGitHub],
) -> None:
    service, fake = repo_service
    await _connect_app(service, fake)
    await service.accounts.disconnect("github:work")
    await connect(service, "other", OTHER)
    _failed_check_for_no_author(fake)

    answer = await service.call("orch_readiness", {"project": "udl", "key": "F-1.1"})
    assert isinstance(answer, Readiness)

    assert any(
        "the app's bot user is not named in allowed_bots" in blocker for blocker in answer.blockers
    )


async def test_app_slug_handles_missing_pieces(
    repo_service: tuple[UDLService, FakeGitHub], monkeypatch: pytest.MonkeyPatch
) -> None:
    service, fake = repo_service
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    records = AppRecords(service.db)
    project = await ProjectRecords(records).project("udl")
    assert project is not None

    async def slugs() -> dict[str, str]:
        """The slug of each repo's app, as a pull is judged by it."""
        known = await app._known(project, [], of=[])  # pyright: ignore[reportPrivateUsage]
        return dict(known.slugs)

    assert await slugs() == {}, "its account is not connected"

    await _connect_app(service, fake)
    assert list(await slugs()) == ["widgets"]
    account = await service.accounts.get("github:work")
    await service.accounts.save(
        account.model_copy(update={"options": {**account.options, "app_slug": 123}})
    )
    assert await slugs() == {}, "what is kept there is no slug"

    monkeypatch.setattr(app, "service", None)
    assert await slugs() == {}
