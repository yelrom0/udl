"""62.2 Done when: with an app account and no key, `orch_push` puts the branch on the server and opens the pull request."""  # noqa: E501

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import subprocess
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.applications import Starlette
from starlette.routing import Mount

from support.clock import FakeClock
from support.engine import registry, settings
from support.git_server import GitServer
from support.git_server import git as _git
from support.github import FakeGitHub
from support.integrations import http_to
from support.orch import roomy_health
from udl.core.service import UDLService
from udl.errors import NotAllowed, PluginFailed
from udl.hosts import Host
from udl.integrations.models import ConnectAccountRequest, SetAccountRequest
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import appgit
from udl.plugins.apps.orch.models import IN_PROGRESS, Guard, PushResult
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
from udl.plugins.apps.orch.sshsig import verify_commit
from udl.plugins.apps.orch.workspace import check_checks, check_push, prepare
from udl.plugins.integrations.base import AccountHandle, AccountStatus, ConnectMethod
from udl.plugins.integrations.github import signing
from udl.plugins.integrations.github.plugin import GitHubIntegration, GitHubOptions
from udl.plugins.registry import APPS, INTEGRATIONS, PluginRegistry

AGENT = "deepseek-b"
REPO = "acme/widgets"


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def fake() -> FakeGitHub:
    return FakeGitHub()


@pytest.fixture
def server(tmp_path: Path, fake: FakeGitHub) -> Iterator[GitServer]:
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
    _git(seed, "push", "--force", str(bare), "main")
    hook = bare / "hooks" / "pre-receive"
    hook.write_text(
        """#!/bin/sh
while read old new ref; do
  if [ "$old" = "0000000000000000000000000000000000000000" ]; then
    files=$(git ls-tree -r --name-only "$new")
  else
    files=$(git diff --name-only "$old" "$new")
  fi
  if echo "$files" | grep -q '^\\.github/workflows/'; then
    if [ ! -f workflows-allowed ]; then
      echo "refusing to allow a GitHub App to create or update workflow" \
        "'.github/workflows/x.yml' without 'workflows' permission" >&2
      exit 1
    fi
  fi
done
exit 0
"""
    )
    hook.chmod(0o755)

    def accepts(token: str) -> bool:
        ok = token in fake.installation_tokens
        if ok:
            perms = fake.installation_tokens[token][2]
            marker = bare / "workflows-allowed"
            if perms.get("workflows") == "write":
                marker.write_text("yes\n")
            elif marker.exists():
                marker.unlink()
        return ok

    found = GitServer(root, accepts=accepts)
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
    config = settings(tmp_path)
    found = UDLService(
        config,
        registry=_plugins(),
        http=http_to((server.base, Starlette(routes=[Mount("/api/v3", app=fake.app())]))),
    )
    async with found:
        await roomy_health(found)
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
                guards={"gate": Guard(command=["true"])},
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
    assert Path(found.worktree).exists()  # noqa: ASYNC240


@pytest.mark.anyio
async def test_orch_push_puts_the_branch_on_the_server_and_opens_the_pull_request(
    service: UDLService, server: GitServer, fake: FakeGitHub, as_agent: None
) -> None:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None and found.worktree is not None  # noqa: PT018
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
    seen_tokens = [
        base64.b64decode(auth.split(" ", 1)[1]).decode().split(":", 1)[1]
        for auth in server.seen_auth
        if auth
    ]
    assert seen_tokens
    assert all(token in fake.installation_tokens for token in seen_tokens)
    asked = [body.get("permissions") for body in fake.token_requests]
    assert any(
        isinstance(perms, dict)
        and perms.get("contents") == "write"
        and perms.get("workflows") == "write"
        for perms in asked
    )


async def _commit_again(service: UDLService, name: str) -> tuple[Path, str, str]:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    assert found.worktree
    assert found.branch
    path = Path(found.worktree)
    (path / name).write_text(name)
    _git(path, "add", name)
    _git(path, "commit", "-m", f"feat: {name}")
    return path, found.branch, _git(path, "rev-parse", "HEAD")


async def test_a_second_push(
    service: UDLService, server: GitServer, fake: FakeGitHub, as_agent: None
) -> None:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    assert found.worktree
    path = Path(found.worktree)
    for key, value in (("user.name", "A"), ("user.email", "a@b.test"), ("commit.gpgsign", "false")):
        _git(path, "config", key, value)
    _, branch, first = await _commit_again(service, "one.txt")
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    bare = server.root / "acme" / "widgets.git"
    assert _git(bare, "rev-parse", f"refs/heads/{branch}") == first
    _, branch, second = await _commit_again(service, "two.txt")
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    assert _git(bare, "rev-parse", f"refs/heads/{branch}") == second


async def test_somebody_else_pushed(
    service: UDLService, server: GitServer, fake: FakeGitHub, as_agent: None, tmp_path: Path
) -> None:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    assert found.worktree
    path = Path(found.worktree)
    for key, value in (("user.name", "A"), ("user.email", "a@b.test"), ("commit.gpgsign", "false")):
        _git(path, "config", key, value)
    _, branch, _ = await _commit_again(service, "one.txt")
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    bare = server.root / "acme" / "widgets.git"
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-b", branch, str(bare), str(other))
    for key, value in (("user.name", "B"), ("user.email", "b@b.test"), ("commit.gpgsign", "false")):
        _git(other, "config", key, value)
    (other / "theirs.txt").write_text("x")
    _git(other, "add", "theirs.txt")
    _git(other, "commit", "-m", "theirs")
    _git(other, "push", "origin", branch)
    theirs = _git(other, "rev-parse", "HEAD")
    await _commit_again(service, "two.txt")
    with pytest.raises(NotAllowed) as refused:
        await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    assert _git(bare, "rev-parse", f"refs/heads/{branch}") == theirs
    assert "has commits this worktree does not" in refused.value.message


async def test_a_deleted_branch_is_pushed_again_as_a_new_one(
    service: UDLService, server: GitServer, fake: FakeGitHub, as_agent: None
) -> None:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    assert found.worktree
    path = Path(found.worktree)
    for key, value in (("user.name", "A"), ("user.email", "a@b.test"), ("commit.gpgsign", "false")):
        _git(path, "config", key, value)
    _, branch, _ = await _commit_again(service, "one.txt")
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    bare = server.root / "acme" / "widgets.git"
    _git(bare, "update-ref", "-d", f"refs/heads/{branch}")
    _, branch, second = await _commit_again(service, "two.txt")
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    assert _git(bare, "rev-parse", f"refs/heads/{branch}") == second


async def _pieces(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


@pytest.mark.anyio
async def test_receive_joins_pieces_cut_in_the_middle_of_a_line(tmp_path: Path) -> None:
    raw = b"hello bundle\n" * 100
    text = base64.b64encode(raw)
    framed = b"size " + str(len(raw)).encode() + b"\n" + text[:8] + b"\n" + text[8:] + b"\nend 0\n"
    into = tmp_path / "out.bundle"
    total = await appgit.receive(
        _pieces(framed[:5], framed[5:31], framed[31:80], framed[80:]), into, max_mib=1
    )
    assert total == len(raw)
    assert into.read_bytes() == raw


@pytest.mark.anyio
async def test_receive_refuses_a_missing_end_line(tmp_path: Path) -> None:
    raw = b"abc"
    text = base64.b64encode(raw)
    with pytest.raises(NotAllowed):
        await appgit.receive(
            _pieces(b"size 3\n" + text + b"\n"), tmp_path / "out.bundle", max_mib=1
        )


@pytest.mark.anyio
async def test_receive_refuses_a_wrong_size(tmp_path: Path) -> None:
    text = base64.b64encode(b"abc")
    with pytest.raises(NotAllowed):
        await appgit.receive(
            _pieces(b"size 10\n" + text + b"\nend 0\n"), tmp_path / "out.bundle", max_mib=1
        )


@pytest.mark.anyio
async def test_receive_reports_gits_words_on_an_error(tmp_path: Path) -> None:
    with pytest.raises(PluginFailed) as caught:
        await appgit.receive(
            _pieces(b"fatal: not a git repository\nend 128\n"), tmp_path / "out.bundle", max_mib=1
        )
    assert "not a git repository" in (caught.value.hint or "")


@pytest.mark.parametrize("size", [20_000, 200_000, 3_000_000])
@pytest.mark.anyio
async def test_a_push_of(
    size: int, service: UDLService, server: GitServer, fake: FakeGitHub, as_agent: None
) -> None:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None and found.worktree and found.branch  # noqa: PT018
    path = Path(found.worktree)
    for key, value in (("user.name", "A"), ("user.email", "a@b.test"), ("commit.gpgsign", "false")):
        _git(path, "config", key, value)
    (path / "big.bin").write_bytes(os.urandom(size))
    _git(path, "add", "big.bin")
    _git(path, "commit", "-m", "feat: big")
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    bare = server.root / "acme" / "widgets.git"
    assert _git(bare, "rev-parse", f"refs/heads/{found.branch}") == _git(path, "rev-parse", "HEAD")


@pytest.mark.anyio
async def test_many_branches_with_one_new_commit(
    service: UDLService, server: GitServer, fake: FakeGitHub, tmp_path: Path
) -> None:
    bare = server.root / "acme" / "widgets.git"
    one = _git(bare, "rev-parse", "refs/heads/main")
    seed = tmp_path / "seed-many"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    _git(seed, "config", "user.email", "a@b.test")
    _git(seed, "config", "user.name", "A")
    (seed / "n.txt").write_text("n")
    _git(seed, "add", "n.txt")
    _git(seed, "commit", "-m", "new")
    _git(seed, "push", "--force", str(bare), "main")
    names = [f"feat/a-branch-with-a-usual-name-{n:04}" for n in range(1500)]
    git = shutil.which("git") or "git"
    await asyncio.to_thread(
        subprocess.run,
        [git, "-C", str(bare), "update-ref", "--stdin"],
        input="".join(f"create refs/heads/{name} {one}\n" for name in names).encode(),
        check=True,
    )
    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    checkout = tmp_path / "checkout-many"
    checkout.mkdir()
    _git(checkout, "init")
    await appgit.fetch_to_host(
        service,
        repo,
        await service.hosts.shell("local"),
        str(checkout),
        within=timedelta(minutes=2),
    )
    there = _git(
        checkout, "for-each-ref", "--format=%(refname)", "refs/remotes/origin/"
    ).splitlines()
    assert len(there) >= len(names)


@pytest.mark.anyio
async def test_receive_stops_a_stream_that_never_ends_and_passes_its_limit(tmp_path: Path) -> None:
    from udl.plugins.apps.orch import appgit

    async def endless() -> AsyncIterator[bytes]:
        yield b"size 5\n"
        while True:
            yield b"AAAA\n"

    with pytest.raises(NotAllowed):
        await appgit.receive(endless(), tmp_path / "out.bundle", max_mib=1)


@pytest.mark.anyio
async def test_a_branch_that_stands_on_its_base_is_pushed_as_it_is(
    service: UDLService, server: GitServer, fake: FakeGitHub
) -> None:
    from datetime import timedelta

    from udl.plugins.apps.orch import appgit
    from udl.plugins.apps.orch.records import RepoRecords

    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    bare = server.root / "acme" / "widgets.git"
    base = _git(bare, "rev-parse", "refs/heads/main")
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None and found.worktree and found.branch  # noqa: PT018
    await appgit.push_from_host(
        service,
        repo,
        await service.hosts.shell("local"),
        worktree=found.worktree,
        branch=found.branch,
        sha=base,
        base=base,
        origin_sha=None,
        within=timedelta(minutes=1),
    )
    assert _git(bare, "rev-parse", f"refs/heads/{found.branch}") == base


@pytest.mark.anyio
async def test_an_empty_push_of_a_commit_not_in_udls_copy_is_refused(
    service: UDLService, server: GitServer, fake: FakeGitHub
) -> None:
    from datetime import timedelta

    from udl.plugins.apps.orch import appgit
    from udl.plugins.apps.orch.records import RepoRecords

    repo = await RepoRecords(AppRecords(service.db)).repo("udl", "udl")
    assert repo is not None
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None and found.worktree and found.branch  # noqa: PT018
    bare = server.root / "acme" / "widgets.git"
    base = _git(bare, "rev-parse", "refs/heads/main")
    with pytest.raises(NotAllowed):
        await appgit.push_from_host(
            service,
            repo,
            await service.hosts.shell("local"),
            worktree=found.worktree,
            branch=found.branch,
            sha="0" * 40,
            base=base,
            origin_sha=None,
            within=timedelta(minutes=1),
        )


def _commit_workflow(path: Path) -> None:
    (path / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    (path / ".github" / "workflows" / "x.yml").write_text("name: x\non: push\n")
    _git(path, "add", ".github/workflows/x.yml")
    _git(path, "commit", "-m", "ci: workflow")


async def _forget_github_permissions(service: UDLService) -> None:
    integration = await service.integrations.get("github")
    assert isinstance(integration, GitHubIntegration)
    for tokens in integration.app_tokens.values():
        tokens.refresh_repo(REPO)


def _prepare_commit(path: Path) -> None:
    for key, value in (("user.name", "A"), ("user.email", "a@b.test"), ("commit.gpgsign", "false")):
        _git(path, "config", key, value)


@pytest.mark.anyio
async def test_a_push_with_a_workflow_file_is_refused_without_the_permission(
    service: UDLService,
    fake: FakeGitHub,
    as_agent: None,
) -> None:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    assert found.worktree
    path = Path(found.worktree)
    _prepare_commit(path)
    app_id = next(iter(fake.apps))
    fake.apps[app_id]["permissions"]["workflows"] = "read"
    await _forget_github_permissions(service)
    _commit_workflow(path)
    with pytest.raises(NotAllowed) as caught:
        await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    assert "May change workflow files" in str(caught.value)


@pytest.mark.anyio
async def test_a_push_with_a_workflow_file_arrives_with_the_permission(
    service: UDLService,
    server: GitServer,
    fake: FakeGitHub,
    as_agent: None,
) -> None:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    assert found.worktree
    assert found.branch
    path = Path(found.worktree)
    _prepare_commit(path)
    app_id = next(iter(fake.apps))
    fake.apps[app_id]["permissions"]["workflows"] = "write"
    await _forget_github_permissions(service)
    _commit_workflow(path)
    sha = _git(path, "rev-parse", "HEAD")
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    bare = server.root / "acme" / "widgets.git"
    assert _git(bare, "rev-parse", f"refs/heads/{found.branch}") == sha


@pytest.mark.anyio
async def test_permission_switched_on_after_a_refusal_lets_the_next_push_arrive(
    service: UDLService,
    server: GitServer,
    fake: FakeGitHub,
    as_agent: None,
) -> None:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    assert found.worktree
    assert found.branch
    path = Path(found.worktree)
    _prepare_commit(path)
    app_id = next(iter(fake.apps))
    fake.apps[app_id]["permissions"]["workflows"] = "read"
    await _forget_github_permissions(service)
    _commit_workflow(path)
    with pytest.raises(NotAllowed):
        await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    fake.apps[app_id]["permissions"]["workflows"] = "write"
    sha = _git(path, "rev-parse", "HEAD")
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    bare = server.root / "acme" / "widgets.git"
    assert _git(bare, "rev-parse", f"refs/heads/{found.branch}") == sha


@pytest.mark.anyio
async def test_permission_taken_away_after_a_push_still_allows_a_push_without_workflows(
    service: UDLService,
    server: GitServer,
    fake: FakeGitHub,
    clock: FakeClock,
    as_agent: None,
) -> None:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    assert found.worktree
    assert found.branch
    path = Path(found.worktree)
    _prepare_commit(path)
    app_id = next(iter(fake.apps))
    fake.apps[app_id]["permissions"]["workflows"] = "write"
    await _forget_github_permissions(service)
    _commit_workflow(path)
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    fake.apps[app_id]["permissions"]["workflows"] = "read"
    await clock.advance(timedelta(hours=2))
    (path / "plain.txt").write_text("plain\n")
    _git(path, "add", "plain.txt")
    _git(path, "commit", "-m", "plain")
    sha = _git(path, "rev-parse", "HEAD")
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    bare = server.root / "acme" / "widgets.git"
    assert _git(bare, "rev-parse", f"refs/heads/{found.branch}") == sha


async def _with_key(service: UDLService) -> bytes:
    """Give the repo's account a signing key (as the server's own key does); its private half."""
    token = current_principal.set(None)
    try:
        await service.call("github_make_signing_key", {"account": "github:work"})
        account = await service.accounts.get("github:work")
        kept = await service.accounts.kept_secret(account, "signing-key")
    finally:
        current_principal.reset(token)
    assert kept is not None
    return str(json.loads(kept)["private_key"]).encode()


def _raw(repo: Path, sha: str) -> bytes:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "cat-file", "commit", sha],  # noqa: S607
        check=True,
        capture_output=True,
    ).stdout


def _facts(repo: Path, sha: str) -> str:
    """What signing must leave as it is: the tree, who wrote it and when, and the message."""
    return _git(repo, "show", "-s", "--format=%T%n%an <%ae> %ad%n%cn <%ce> %cd%n%B", sha)


async def _two_commits(service: UDLService) -> tuple[Path, str, list[str]]:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None
    assert found.worktree
    _prepare_commit(Path(found.worktree))
    _, _, first = await _commit_again(service, "one.txt")
    path, branch, second = await _commit_again(service, "two.txt")
    return path, branch, [first, second]


async def test_check_checks_reads_the_remote_tip_from_the_bare_repository(
    service: UDLService, server: GitServer, as_agent: None
) -> None:
    found = await TaskRecords(AppRecords(service.db)).task("udl", "F-1.1")
    assert found is not None and found.worktree is not None and found.branch is not None  # noqa: PT018
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    bare = server.root / "acme" / "widgets.git"
    main = _git(bare, "rev-parse", "refs/heads/main")
    _git(bare, "update-ref", f"refs/heads/{found.branch}", main)
    shell = await service.hosts.shell("local")

    checked = await check_checks(found, repo=repo, shell=shell, records=records, service=service)
    assert checked.origin_sha == main

    _git(bare, "update-ref", "-d", f"refs/heads/{found.branch}")
    checked = await check_checks(found, repo=repo, shell=shell, records=records, service=service)
    assert checked.origin_sha == ""


async def test_prepare_with_a_key_turns_signing_off_in_a_new_worktree(
    service: UDLService, tmp_path: Path
) -> None:
    checkout = tmp_path / "checkout"
    for key, value in (
        ("commit.gpgsign", "true"),
        ("gpg.format", "ssh"),
        ("gpg.ssh.program", "/bin/false"),
        ("user.signingkey", "/nowhere/key.pub"),
    ):
        _git(checkout, "config", key, value)
    await _with_key(service)
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    task = Task(project="udl", feature="F-1", key="F-1.2", title="A new one", repo="udl")
    made = await prepare(
        task,
        repo=repo,
        host=Host.local(str(tmp_path / "work")),
        shell=await service.hosts.shell("local"),
        service=service,
    )
    assert _signs(Path(made.path)) == "false"
    assert _git(checkout, "config", "--get", "extensions.worktreeConfig") == "true"
    assert _signs(checkout) == "true"


async def test_prepare_with_a_key_turns_signing_off_in_a_reused_worktree(
    service: UDLService, tmp_path: Path
) -> None:
    checkout = tmp_path / "checkout"
    for key, value in (
        ("commit.gpgsign", "true"),
        ("gpg.format", "ssh"),
        ("gpg.ssh.program", "/bin/false"),
        ("user.signingkey", "/nowhere/key.pub"),
    ):
        _git(checkout, "config", key, value)
    await _with_key(service)
    path = await _prepared_again(service, tmp_path)
    assert _signs(path) == "false"
    assert _signs(checkout) == "true"


async def test_prepare_without_a_key_leaves_the_persons_signing_alone(
    service: UDLService, tmp_path: Path
) -> None:
    checkout = tmp_path / "checkout"
    _git(checkout, "config", "commit.gpgsign", "true")
    records = AppRecords(service.db)
    repo = await RepoRecords(records).repo("udl", "udl")
    assert repo is not None
    task = Task(project="udl", feature="F-1", key="F-1.3", title="No key", repo="udl")
    made = await prepare(
        task,
        repo=repo,
        host=Host.local(str(tmp_path / "work")),
        shell=await service.hosts.shell("local"),
        service=service,
    )
    assert _signs(Path(made.path)) == "true"


async def test_prepare_with_sign_commits_off_leaves_the_persons_signing_alone(
    service: UDLService, tmp_path: Path
) -> None:
    checkout = tmp_path / "checkout"
    _git(checkout, "config", "commit.gpgsign", "true")
    await _with_key(service)
    records = AppRecords(service.db)
    repos = RepoRecords(records)
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    await repos.save_repo(repo.model_copy(update={"sign_commits": False}))
    path = await _prepared_again(service, tmp_path)
    assert _signs(path) == "true"


async def test_check_push_signs_the_commits_with_the_accounts_key(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    private = await _with_key(service)
    reads = 0
    real = signing.private_half

    async def counted(account: AccountHandle[GitHubOptions]) -> bytes | None:
        nonlocal reads
        reads += 1
        return await real(account)

    monkeypatch.setattr(signing, "private_half", counted)
    path, branch, mine = await _two_commits(service)
    facts = [_facts(path, sha) for sha in mine]
    records = AppRecords(service.db)
    task = await TaskRecords(records).task("udl", "F-1.1")
    repo = await RepoRecords(records).repo("udl", "udl")
    assert task is not None
    assert repo is not None
    checked = await check_push(
        task,
        repo=repo,
        shell=await service.hosts.shell("local"),
        records=records,
        service=service,
    )
    assert reads == 1
    assert checked.sha != mine[-1]
    signed = _git(path, "rev-list", "--reverse", f"origin/main..refs/heads/{branch}").split()
    assert signed[-1] == checked.sha
    assert all(verify_commit(_raw(path, sha), private) for sha in signed)
    assert [_facts(path, sha) for sha in signed] == facts


async def test_check_push_without_a_key_leaves_the_commits_unsigned(
    service: UDLService,
) -> None:
    _path, _branch, mine = await _two_commits(service)
    records = AppRecords(service.db)
    task = await TaskRecords(records).task("udl", "F-1.1")
    repo = await RepoRecords(records).repo("udl", "udl")
    assert task is not None
    assert repo is not None
    checked = await check_push(
        task,
        repo=repo,
        shell=await service.hosts.shell("local"),
        records=records,
        service=service,
    )
    assert checked.sha == mine[-1]


async def test_check_push_with_sign_commits_off_leaves_the_commits_unsigned(
    service: UDLService,
) -> None:
    await _with_key(service)
    records = AppRecords(service.db)
    repos = RepoRecords(records)
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    repo = await repos.save_repo(repo.model_copy(update={"sign_commits": False}))
    _path, _branch, mine = await _two_commits(service)
    task = await TaskRecords(records).task("udl", "F-1.1")
    assert task is not None
    checked = await check_push(
        task,
        repo=repo,
        shell=await service.hosts.shell("local"),
        records=records,
        service=service,
    )
    assert checked.sha == mine[-1]


async def test_a_push_signs_every_commit_of_the_task(
    service: UDLService, server: GitServer, as_agent: None
) -> None:
    private = await _with_key(service)
    path, branch, mine = await _two_commits(service)
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})

    bare = server.root / "acme" / "widgets.git"
    pushed = _git(bare, "rev-list", "--reverse", f"main..refs/heads/{branch}").split()
    assert len(pushed) == 2
    assert not set(pushed) & set(mine)
    assert all(verify_commit(_raw(bare, sha), private) for sha in pushed)
    assert [_facts(bare, sha) for sha in pushed] == [_facts(path, sha) for sha in mine]
    assert _git(path, "rev-parse", "HEAD") == pushed[-1]
    assert _git(path, "status", "--porcelain") == ""


async def test_a_second_push_leaves_the_signed_commits_as_they_are(
    service: UDLService, server: GitServer, as_agent: None
) -> None:
    private = await _with_key(service)
    _, branch, _mine = await _two_commits(service)
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    bare = server.root / "acme" / "widgets.git"
    before = _git(bare, "rev-list", "--reverse", f"main..refs/heads/{branch}").split()

    await _commit_again(service, "three.txt")
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})

    after = _git(bare, "rev-list", "--reverse", f"main..refs/heads/{branch}").split()
    assert after[:2] == before
    assert len(after) == 3
    assert verify_commit(_raw(bare, after[-1]), private)


async def test_without_a_key_the_commits_arrive_as_they_are(
    service: UDLService, server: GitServer, as_agent: None
) -> None:
    _, branch, mine = await _two_commits(service)
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    bare = server.root / "acme" / "widgets.git"
    assert _git(bare, "rev-list", "--reverse", f"main..refs/heads/{branch}").split() == mine


async def test_a_repo_that_signs_nothing_gets_the_commits_as_they_are(
    service: UDLService, server: GitServer, as_agent: None
) -> None:
    await _with_key(service)
    repos = RepoRecords(AppRecords(service.db))
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    await repos.save_repo(repo.model_copy(update={"sign_commits": False}))
    _, branch, mine = await _two_commits(service)
    await service.call("orch_push", {"key": "F-1.1", "title": "It"})
    bare = server.root / "acme" / "widgets.git"
    assert _git(bare, "rev-list", "--reverse", f"main..refs/heads/{branch}").split() == mine


def _signs(path: Path) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(path), "config", "--get", "commit.gpgsign"],  # noqa: S607
        check=False,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


async def _prepared_again(service: UDLService, tmp_path: Path) -> Path:
    records = AppRecords(service.db)
    task = await TaskRecords(records).task("udl", "F-1.1")
    repo = await RepoRecords(records).repo("udl", "udl")
    assert task is not None
    assert repo is not None
    made = await prepare(
        task,
        repo=repo,
        host=Host.local(str(tmp_path / "work")),
        shell=await service.hosts.shell("local"),
        service=service,
    )
    return Path(made.path)


async def test_with_a_key_an_agent_commits_without_the_persons_own(
    service: UDLService, tmp_path: Path
) -> None:
    """(The person's git signs with a program that is locked: only udl's own signature counts.)"""
    checkout = tmp_path / "checkout"
    _git(checkout, "config", "commit.gpgsign", "true")
    _git(checkout, "config", "gpg.format", "ssh")
    _git(checkout, "config", "gpg.ssh.program", "/bin/false")
    _git(checkout, "config", "user.signingkey", "/nowhere/key.pub")
    path = await _prepared_again(service, tmp_path)
    assert _signs(path) == "true"  # (no key of udl's: nothing is changed)

    await _with_key(service)
    path = await _prepared_again(service, tmp_path)

    assert _signs(path) == "false"
    assert _signs(checkout) == "true"  # (the person's own checkout still signs)
    _git(path, "config", "--worktree", "user.name", "A")
    _git(path, "config", "--worktree", "user.email", "a@b.test")
    await _commit_again(service, "one.txt")

    await service.call("github_remove_signing_key", {"account": "github:work"})
    path = await _prepared_again(service, tmp_path)
    assert _signs(path) == "true"


async def test_a_task_starts_without_a_github_account(service: UDLService, tmp_path: Path) -> None:
    """(The person pushes such a repo themselves, or over SSH: nothing to sign with, no error.)"""
    repos = RepoRecords(AppRecords(service.db))
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    await repos.save_repo(repo.model_copy(update={"account": "github:nobody"}))

    assert (await _prepared_again(service, tmp_path)).exists()
