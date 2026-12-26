"""appgit on a machine without git: the plain sentence, with its hint."""

# System Imports
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from udl.core.service import UDLService
from udl.errors import PluginFailed, ToolUnavailable
from udl.hosts import Host
from udl.hosts.shell import LocalShell
from udl.plugins.apps.orch import appgit


@dataclass
class Repo:
    project: str
    github: str
    account: str


async def test_appgit_says_plainly_when_git_is_missing(
    service: UDLService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "no-git"))
    shell = LocalShell(Host.local(str(tmp_path)))
    repo = Repo(project="p", github="acme/widgets", account="github:work")
    with pytest.raises(ToolUnavailable, match=appgit.GIT_MISSING) as caught:
        await appgit.fetch_to_host(service, repo, shell, str(tmp_path), within=timedelta(seconds=5))
    assert caught.value.hint == appgit.GIT_MISSING_HINT


async def test_fetch_refuses_before_making_a_folder_without_git(
    service: UDLService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "no-git"))
    data = tmp_path / "data"
    monkeypatch.setattr(appgit, "data_dir", lambda: data)
    shell = LocalShell(Host.local(str(tmp_path)))
    repo = Repo(project="p", github="acme/widgets", account="github:work")
    with pytest.raises(ToolUnavailable, match=appgit.GIT_MISSING):
        await appgit.fetch_to_host(service, repo, shell, str(tmp_path), within=timedelta(seconds=5))
    assert not data.exists()


async def test_local_does_not_read_an_exit_code_from_the_error_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(appgit, "require_git", lambda: None)

    shell = LocalShell(Host.local(str(tmp_path)))

    async def fail(*_args: object, **_kwargs: object) -> object:
        raise PluginFailed("git failed: exit code 127")

    monkeypatch.setattr(shell, "run", fail)
    with pytest.raises(PluginFailed, match="exit code 127"):
        await appgit._local(  # pyright: ignore[reportPrivateUsage]  (the helper itself, tested here)
            shell, ["status"], token="", within=timedelta(seconds=5)
        )


async def test_ensure_bare_and_remote_branch_sha_do_not_ask_for_git_themselves(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def local(*_args: object, **_kwargs: object) -> str:
        return ""

    monkeypatch.setattr(appgit, "_local", local)
    calls: list[int] = []
    monkeypatch.setattr(appgit, "require_git", lambda: calls.append(1))
    shell = LocalShell(Host.local(str(tmp_path)))
    repo = Repo(project="p", github="acme/widgets", account="github:work")
    await appgit._ensure_bare(  # pyright: ignore[reportPrivateUsage]  (the helper itself, tested here)
        shell, tmp_path / "bare", timedelta(seconds=5)
    )
    found = await appgit.remote_branch_sha(service, repo, "main", within=timedelta(seconds=5))
    assert found is None
    assert calls == []
