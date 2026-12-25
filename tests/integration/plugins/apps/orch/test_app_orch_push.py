"""62.2 Done when: with an app account and no key, `orch_push` puts the branch on the server and opens the pull request."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from integration.plugins.apps.orch.test_app_push import _git
from starlette.applications import Starlette
from starlette.routing import Mount
from support.engine import registry, settings
from support.github import FakeGitHub
from support.git_server import GitServer
from support.integrations import http_to
from udl.core.service import UDLService
from udl.hosts import Host
from udl.integrations.models import ConnectAccountRequest, SetAccountRequest
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import IN_PROGRESS, PushResult
from udl.plugins.apps.orch.models import Principal as Who
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Feature,
    FeatureRecords,
    Project,
    ProjectRecords,
    Repo,
    RepoRecords,
    Task,
    TaskRecords,
)
from udl.plugins.apps.orch.workspace import prepare
from udl.plugins.integrations.base import AccountStatus, ConnectMethod
from udl.plugins.integrations.github.plugin import GitHubIntegration
from udl.plugins.registry import APPS, INTEGRATIONS, PluginRegistry

AGENT = "deepseek-b"
REPO = "acme/widgets"


@pytest.fixture
def fake() -> FakeGitHub:
    return FakeGitHub()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[GitServer]:
    root = tmp_path / "remote"
    (root / "acme").mkdir(parents=True)
    bare = root / "acme" / "widgets.git"
    bare.mkdir()
    _git(bare, "init", "--bare", "-b", "main")
    _git(bare, "config", "http.receivepack", "true")
    seed = tmp_path / "seed"
    _git(tmp_path, "init", "-b", "main", "seed")
    _git(seed, "config", "user.email", "a@b.test")
    _git(seed, "config", "user.name", "A")
    (seed / "README.md").write_text("hello\n")
    _git(seed, "add", "README.md")
    _git(seed, "commit", "-m", "first")
    _git(seed, "push", str(bare), "main")
    found = GitServer(root)
    yield found
    found.close()


def _plugins() -> PluginRegistry:
    found = registry()
    found.register(APPS, Orch)
    found.register(INTEGRATIONS, GitHubIntegration)
    return found


@pytest.fixture
async def service(
    tmp_path: Path, server: GitServer, fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[UDLService]:
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    fake.now = None
    server._token = lambda: next(reversed(fake.installation_tokens), "")  # pyright: ignore[reportPrivateUsage]
    config = settings(tmp_path)
    found = UDLService(
        config,
        registry=_plugins(),
        http=http_to((server.base, Starlette(routes=[Mount("/api/v3", app=fake.app())]))),
    )
    async with found:
        found.accounts.callback_url = "http://127.0.0.1:8765/accounts/callback"
        connection = await found.connect_account(
            ConnectAccountRequest(
                integration="github",
                name="work",
                method=ConnectMethod.APP,
                options={"api_url": f"{server.base}/api/v3", "app_name": "udl-test"},
            )
        )
        assert connection.authorization_url is not None
        assert connection.manifest is not None
        state = parse_qs(urlsplit(connection.authorization_url).query)["state"][0]
        fake.manifest("code-1", connection.manifest)
        done = await found.accounts.complete({"code": "code-1", "state": state})
        assert done.account.status is AccountStatus.CONNECTED
        app_id = next(iter(fake.apps))
        fake.install_app(app_id, 42, "acme", [REPO])
        await found.set_account(SetAccountRequest(account="github:work", options={"repos": [REPO]}))
        (tmp_path / "work").mkdir(exist_ok=True)
        _git(
            tmp_path, "clone", str(server.root / "acme" / "widgets.git"), str(tmp_path / "checkout")
        )
        await found.db.upsert_record(Host.local(str(tmp_path / "work")))
        records = AppRecords(found.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await FeatureRecords(records).save_feature(Feature(project="udl", key="F-1", title="It"))
        await RepoRecords(records).save_repo(
            Repo(
                project="udl",
                name="udl",
                github=REPO,
                account="github:work",
                base_branch="main",
                gate=["true"],
                checkouts={"local": str(tmp_path / "checkout")},
            )
        )
        await AgentRecords(records).save_agent(
            Agent(name=AGENT, title=AGENT, runner="opencode", host="local")
        )
        task = Task(
            project="udl", feature="F-1", key="F-1.1", title="It", repo="udl", assignee=AGENT
        )
        tasks = TaskRecords(records)
        await tasks.save_task(task)
        await tasks.move(task, IN_PROGRESS, by=Who(kind="system", role="start"))
        started = await tasks.task("udl", "F-1.1")
        assert started is not None
        repo = await RepoRecords(records).repo("udl", "udl")
        assert repo is not None
        worktree = await prepare(
            started,
            repo=repo,
            host=Host.local(str(tmp_path / "work")),
            shell=await found.hosts.shell("local"),
            service=found,
        )
        await tasks.save_task(
            started.model_copy(update={"branch": worktree.branch, "worktree": worktree.path})
        )
        yield found


@pytest.fixture
def as_agent() -> Iterator[None]:
    token = current_principal.set(
        Principal(kind=PrincipalKind.AGENT, name=AGENT, role="implementer")
    )
    try:
        yield
    finally:
        current_principal.reset(token)


@pytest.mark.anyio
async def test_the_worktree_is_prepared_without_a_key(service: UDLService, as_agent: None) -> None:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    assert found.worktree is not None
    assert Path(found.worktree).exists()


@pytest.mark.anyio
async def test_orch_push_puts_the_branch_on_the_server_and_opens_the_pull_request(
    service: UDLService, server: GitServer, fake: FakeGitHub, as_agent: None
) -> None:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None and found.worktree is not None
    path = Path(found.worktree)
    _git(path, "config", "user.name", "A")
    _git(path, "config", "user.email", "a@b.test")
    _git(path, "config", "commit.gpgsign", "false")
    (path / "work.txt").write_text("the work\n")
    _git(path, "add", "work.txt")
    _git(path, "commit", "-m", "feat: the work")
    sha = _git(path, "rev-parse", "HEAD")
    result = PushResult.model_validate(
        await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    )
    assert result.branch
    bare = server.root / "acme" / "widgets.git"
    branch = found.branch or ""
    assert _git(bare, "rev-parse", f"refs/heads/{branch}") == sha
    assert fake.pulls.get(REPO), result
    import base64

    seen_tokens = [
        base64.b64decode(auth.split(" ", 1)[1]).decode().split(":", 1)[1]
        for auth in server.seen_auth
        if auth
    ]
    assert seen_tokens
    assert all(token in fake.installation_tokens for token in seen_tokens)
