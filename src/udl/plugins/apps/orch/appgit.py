"""GitHub App git access for orch: udl's own bare repository on this machine, and bundles to and
from a host's checkout. The access stays here: never in a remote URL, argv, file or log line."""

from __future__ import annotations

import base64
import binascii
import os
import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol

from udl.config import data_dir
from udl.errors import ConfigError, NotAllowed, PluginFailed
from udl.plugins.integrations.base import ConnectMethod

if TYPE_CHECKING:
    from datetime import timedelta

    from udl.core.service import UDLService
    from udl.hosts.shell import HostShell


class RepoLike(Protocol):
    project: str
    github: str


_CREDENTIAL: Final = (
    "-c",
    "credential.helper=",
    "-c",
    "credential.helper=!f() { echo username=x-access-token; echo password=$UDL_GIT_TOKEN; }; f",
)
_SAFE_ENV: Final = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ASKPASS": "true",
    "SSH_ASKPASS": "true",
    "GIT_SSH_COMMAND": "false",
}
_HOST_BUNDLE: Final = (
    "f=$(mktemp) || exit 1; "
    'git -C "$1" bundle create "$f" "$2" "^$3" >/dev/null 2>&1 && base64 -w0 "$f"; '
    'rc=$?; rm -f "$f"; exit $rc'
)
_HOST_FETCH: Final = (
    'f=$(mktemp) || exit 1; cat > "$f"; '
    'git -C "$1" fetch "$f" "+refs/heads/*:refs/remotes/origin/*"; rc=$?; rm -f "$f"; exit $rc'
)


def bare_path(project: str, github: str) -> Path:
    """The bare repository udl keeps for `github` (owner/repo) of `project`."""
    owner, name = github.split("/", 1)
    return data_dir() / "orch" / "git" / project / owner / f"{name}.git"


def app_url(repo: RepoLike) -> str:
    """The address of `repo` on GitHub, built from the record (never from origin)."""
    base = os.environ.get("UDL_GITHUB_GIT_BASE", "https://github.com").rstrip("/")
    return f"{base}/{repo.github}.git"


def _bare_env() -> dict[str, str]:
    return dict(_SAFE_ENV)


async def _local(shell: HostShell, args: list[str], *, token: str, within: timedelta) -> str:
    done = await shell.run(
        ["git", *_CREDENTIAL, *args],
        env=_bare_env(),
        secret_env={"UDL_GIT_TOKEN": token},
        within=within,
    )
    return done.stdout.strip()


async def is_app_repo(service: UDLService, repo: RepoLike) -> bool:
    """Whether `repo`'s account is connected as a GitHub App."""
    name = getattr(repo, "account", "")
    if not name:
        return False
    try:
        account = await service.accounts.get(name)
    except Exception:
        return False
    return account.method is ConnectMethod.APP


async def _token(service: UDLService, repo: RepoLike) -> str:
    from udl.plugins.integrations.github.app import GitHubAppCredentials
    from udl.plugins.integrations.github.plugin import GitHubIntegration, GitHubOptions

    name = getattr(repo, "account", "")
    account = await service.accounts.get(name)
    integration = await service.integrations.get(account.integration)
    if not isinstance(integration, GitHubIntegration):
        raise ConfigError(f"{name} is not a github account")
    options = integration.account_model.model_validate(account.options)
    credentials = await service.accounts.credentials(account, integration)
    if not isinstance(options, GitHubOptions) or not isinstance(credentials, GitHubAppCredentials):
        raise ConfigError(f"{name} is not a github app account")
    found = await integration.app_git_token(credentials, options, repo.github)
    return found.get_secret_value()


async def _ensure_bare(local: HostShell, path: Path, within: timedelta) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not (path / "HEAD").exists():
        await _local(local, ["init", "--bare", str(path)], token="", within=within)
    await _local(
        local, ["-C", str(path), "config", "core.hooksPath", "/dev/null"], token="", within=within
    )
    await _local(
        local, ["-C", str(path), "config", "transfer.fsckObjects", "true"], token="", within=within
    )


async def fetch_to_host(
    service: UDLService,
    repo: RepoLike,
    shell: HostShell,
    checkout: str,
    *,
    within: timedelta,
) -> None:
    """Fetch `repo` on this machine with its app, then hand the branches to `checkout` as
    refs/remotes/origin/* through a bundle."""
    token = await _token(service, repo)
    local = await service.hosts.shell("local")
    path = bare_path(repo.project, repo.github)
    await _ensure_bare(local, path, within)
    url = app_url(repo)
    await _local(
        local,
        ["-C", str(path), "fetch", "--prune", "--no-tags", url, "+refs/heads/*:refs/heads/*"],
        token=token,
        within=within,
    )
    with tempfile.NamedTemporaryFile(prefix="udl-bundle-", suffix=".bundle", delete=False) as made:
        bundle = Path(made.name)
    try:
        await _local(
            local,
            ["-C", str(path), "bundle", "create", str(bundle), "--all"],
            token="",
            within=within,
        )
        data = base64.b64encode(bundle.read_bytes()).decode("ascii")
    finally:
        bundle.unlink(missing_ok=True)
    await shell.run(
        ["sh", "-c", _HOST_FETCH, "sh", checkout],
        stdin=data.encode("ascii"),
        within=within,
    )


async def push_from_host(
    service: UDLService,
    repo: RepoLike,
    shell: HostShell,
    *,
    worktree: str,
    branch: str,
    sha: str,
    base: str,
    origin_sha: str | None,
    within: timedelta,
) -> None:
    """Take the commits `base..sha` out of `worktree` as a bundle, verify them in udl's bare
    repository and push exactly `sha` to `branch` with the lease `origin_sha`."""
    token = await _token(service, repo)
    local = await service.hosts.shell("local")
    path = bare_path(repo.project, repo.github)
    await _ensure_bare(local, path, within)
    made = await shell.run(
        ["sh", "-c", _HOST_BUNDLE, "sh", worktree, f"refs/heads/{branch}", base],
        within=within,
    )
    try:
        raw = base64.b64decode(made.stdout.strip(), validate=True)
    except (binascii.Error, ValueError) as error:
        raise NotAllowed(
            "The commits could not be put into a bundle for udl",
            hint=str(error),
        ) from error
    max_mib = 512
    if len(raw) > max_mib * 1024 * 1024:
        raise NotAllowed(
            f"The push is larger than {max_mib} MiB",
            hint="Push fewer commits at once, or raise [apps.orch] push_max_mib.",
        )
    with tempfile.NamedTemporaryFile(prefix="udl-push-", suffix=".bundle", delete=False) as file:
        file.write(raw)
        bundle = Path(file.name)
    try:
        try:
            await _local(
                local,
                ["-C", str(path), "bundle", "verify", str(bundle)],
                token="",
                within=within,
            )
        except PluginFailed as failed:
            raise NotAllowed(
                "The bundle of commits is not valid",
                hint=failed.hint or failed.message,
            ) from failed
        heads = await _local(
            local,
            ["-C", str(path), "bundle", "list-heads", str(bundle)],
            token="",
            within=within,
        )
        lines = [line for line in heads.splitlines() if line.strip()]
        wanted = f"refs/heads/{branch}"
        if len(lines) != 1:
            raise NotAllowed("The bundle names more than the one branch it may")
        head_sha, _, ref = lines[0].partition(" ")
        if ref != wanted or head_sha != sha:
            raise NotAllowed("The bundle names another commit or ref than the push asked for")
        incoming = f"refs/udl/incoming/{branch}"
        await _local(
            local,
            ["-C", str(path), "fetch", "--no-tags", str(bundle), f"{wanted}:{incoming}"],
            token="",
            within=within,
        )
        got = await _local(local, ["-C", str(path), "rev-parse", incoming], token="", within=within)
        if got != sha:
            raise NotAllowed("The bundle's commits are not the commit the push asked for")
        lease = f"--force-with-lease=refs/heads/{branch}:{origin_sha or ''}"
        try:
            await _local(
                local,
                ["-C", str(path), "push", lease, app_url(repo), f"{sha}:refs/heads/{branch}"],
                token=token,
                within=within,
            )
        except PluginFailed as failed:
            raise NotAllowed(_refusal(failed)) from failed
        await _local(
            local,
            ["-C", str(path), "update-ref", f"refs/heads/{branch}", sha],
            token="",
            within=within,
        )
    finally:
        bundle.unlink(missing_ok=True)


def _refusal(failed: PluginFailed) -> str:
    """GitHub's refusal of an app's push, in plain words when its message is known."""
    text = f"{failed.message}\n{failed.hint or ''}"
    low = text.lower()
    if "workflow" in low and ("scope" in low or "permission" in low or "refusing" in low):
        return "The app may not change workflow files: grant it Workflows permission."
    if "protected branch" in low or "protected branch hook declined" in low:
        return "The branch is protected: the app may not push to it."
    if "not found" in low or "does not have" in low or "repository not found" in low:
        return "The app has no access to this repository."
    return "GitHub refused the push: " + (failed.hint or failed.message)


async def is_safe_ref(value: str) -> bool:
    """Whether `value` looks like a plain git branch name."""
    return bool(re.fullmatch(r"[A-Za-z0-9._/-]+", value))
