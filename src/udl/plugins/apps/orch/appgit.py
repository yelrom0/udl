"""GitHub App git access for orch: udl's own bare repository on this machine, and bundles to and
from a host's checkout. The access stays here: never in a remote URL, argv, file or log line."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import shutil
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol

from udl.config import data_dir
from udl.errors import ConfigError, NotAllowed, PluginFailed, ToolUnavailable
from udl.plugins.integrations.base import ConnectMethod
from udl.plugins.integrations.github.client import web_base

if TYPE_CHECKING:
    from datetime import timedelta

    from udl.core.service import UDLService
    from udl.hosts.shell import HostShell


class RepoLike(Protocol):
    project: str
    github: str
    account: str


GIT_MISSING: Final = (
    "git is not installed on this machine, so udl cannot fetch or push through a "
    "GitHub App account."
)
GIT_MISSING_HINT: Final = (
    "Install git on the machine udl runs on, or use a token account for this repository."
)


def require_git() -> None:
    """Refuse plainly when git is not on this machine's PATH."""
    if shutil.which("git") is None:
        raise ToolUnavailable(GIT_MISSING, hint=GIT_MISSING_HINT)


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
_UNSET_GIT: Final = (
    "unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY "
    "GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_CONFIG GIT_CONFIG_COUNT GIT_CONFIG_PARAMETERS "
    "GIT_CEILING_DIRECTORIES GIT_DISCOVERY_ACROSS_FILESYSTEM GIT_PROXY_COMMAND; "
)
_SAFE_GIT: Final = (
    "git -c core.hooksPath=/dev/null -c core.fsmonitor=false -c credential.helper= "
    "-c core.sshCommand=false -c http.proxy= -c core.askPass=true"
)
_HOST_BUNDLE: Final = (
    _UNSET_GIT + "f=$(mktemp) || exit 1; trap 'rm -f \"$f\"' EXIT; trap 'exit 143' HUP INT TERM; "
    f'out=$({_SAFE_GIT} -C "$1" bundle create "$f" "$2" "^$3" 2>&1); rc=$?; '
    'if [ $rc -eq 0 ]; then size=$(wc -c < "$f"); echo "size $size"; '
    'if [ "$size" -gt "$4" ]; then echo "end 9"; rm -f "$f"; exit 0; fi; '
    'base64 < "$f"; echo "end 0"; '
    'elif echo "$out" | grep -q "Refusing to create empty bundle"; then '
    'echo "size 0"; echo "end 0"; '
    'else echo "$out" >&2; echo "end $rc"; fi; '
    'rm -f "$f"; exit 0'
)
_HOST_FETCH: Final = (
    _UNSET_GIT + "f=$(mktemp) || exit 1; trap 'rm -f \"$f\"' EXIT; rc=0; "
    'base64 -d > "$f"; '
    'if [ -s "$f" ]; then '
    f'{_SAFE_GIT} -C "$1" fetch "$f" "+refs/heads/*:refs/remotes/origin/*" || rc=$?; fi; '
    'rm -f "$f"; exit $rc'
)
_HOST_REFS: Final = (
    _UNSET_GIT
    + 'r=$(mktemp) || exit 1; trap \'rm -f "$r"\' EXIT; cat > "$r"; '
    + _SAFE_GIT
    + ' -C "$1" update-ref --stdin < "$r"'
)

_LOCKS: dict[Path, asyncio.Lock] = {}


def lock_for(path: Path) -> asyncio.Lock:
    lock = _LOCKS.get(path)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[path] = lock
    return lock


def bare_path(service: UDLService, repo: RepoLike) -> Path:
    """The bare repository udl keeps for `repo` in the service's workspace."""
    owner, name = repo.github.split("/", 1)
    workspace = service.workspace or "default"
    return data_dir() / "orch" / "git" / workspace / repo.project / owner / f"{name}.git"


async def app_url(service: UDLService, repo: RepoLike) -> str:
    """The web address of `repo`, from the account's api_url (never from origin)."""
    from udl.plugins.integrations.github.plugin import GitHubIntegration, GitHubOptions

    account = await service.accounts.get(repo.account)
    integration = await service.integrations.get(account.integration)
    if not isinstance(integration, GitHubIntegration):
        raise ConfigError(f"{repo.account} is not a github account")
    options = integration.account_model.model_validate(account.options)
    api = "https://api.github.com"
    if isinstance(options, GitHubOptions) and options.api_url:
        api = str(options.api_url).rstrip("/")
    return f"{web_base(api)}/{repo.github}.git"


def _bare_env() -> dict[str, str]:
    return dict(_SAFE_ENV)


async def _local(
    shell: HostShell,
    args: list[str],
    *,
    token: str,
    within: timedelta,
    url: str = "",
    stdin: str | None = None,
) -> str:
    helper = _CREDENTIAL
    if url:
        from urllib.parse import urlsplit

        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        helper = (
            "-c",
            "credential.helper=",
            "-c",
            f"credential.{base}.helper=!f() {{ echo username=x-access-token; "
            "echo password=$UDL_GIT_TOKEN; }; f",
            "-c",
            "http.followRedirects=false",
        )
    require_git()
    done = await shell.run(
        [
            "env",
            "-u",
            "GIT_DIR",
            "-u",
            "GIT_WORK_TREE",
            "-u",
            "GIT_INDEX_FILE",
            "-u",
            "GIT_OBJECT_DIRECTORY",
            "-u",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            "-u",
            "GIT_CONFIG",
            "-u",
            "GIT_CONFIG_COUNT",
            "-u",
            "GIT_CONFIG_PARAMETERS",
            "-u",
            "GIT_CEILING_DIRECTORIES",
            "-u",
            "GIT_DISCOVERY_ACROSS_FILESYSTEM",
            "-u",
            "GIT_PROXY_COMMAND",
            "git",
            *helper,
            *args,
        ],
        env=_bare_env(),
        secret_env={"UDL_GIT_TOKEN": token},
        stdin=stdin.encode("utf-8") if stdin is not None else None,
        within=within,
    )
    return done.stdout.strip()


async def is_app_repo(service: UDLService, repo: RepoLike) -> bool:
    """Whether `repo`'s account is connected as a GitHub App."""
    from udl.errors import DoesNotExist

    try:
        account = await service.accounts.get(repo.account)
    except DoesNotExist:
        return False
    return account.method is ConnectMethod.APP


async def _token(service: UDLService, repo: RepoLike, *, write: bool = True) -> str:
    from udl.plugins.integrations.github.app import GitHubAppCredentials
    from udl.plugins.integrations.github.plugin import GitHubIntegration, GitHubOptions

    name = repo.account
    account = await service.accounts.get(name)
    integration = await service.integrations.get(account.integration)
    if not isinstance(integration, GitHubIntegration):
        raise ConfigError(f"{name} is not a github account")
    options = integration.account_model.model_validate(account.options)
    credentials = await service.accounts.credentials(account, integration)
    if not isinstance(options, GitHubOptions) or not isinstance(credentials, GitHubAppCredentials):
        raise ConfigError(f"{name} is not a github app account")
    found = await integration.app_git_token(credentials, options, repo.github, write=write)
    return found.get_secret_value()


async def _refresh_token(service: UDLService, repo: RepoLike) -> None:
    """Forget what udl read about the repository's installation, so permissions are asked again."""
    from udl.plugins.integrations.github.app import GitHubAppCredentials
    from udl.plugins.integrations.github.plugin import GitHubIntegration, GitHubOptions

    account = await service.accounts.get(repo.account)
    integration = await service.integrations.get(account.integration)
    if not isinstance(integration, GitHubIntegration):
        return
    options = integration.account_model.model_validate(account.options)
    credentials = await service.accounts.credentials(account, integration)
    if isinstance(options, GitHubOptions) and isinstance(credentials, GitHubAppCredentials):
        integration.refresh_app_repo(credentials, options.api_url, repo.github)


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


async def _lines(pieces: AsyncIterator[bytes]) -> AsyncIterator[str]:
    """Whole lines out of a program's output stream."""
    buffer = b""
    async for piece in pieces:
        buffer += piece
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            yield line.decode("utf-8", "replace")
    if buffer:
        yield buffer.decode("utf-8", "replace")


async def receive(pieces: AsyncIterator[bytes], into: Path, *, max_mib: int) -> int:
    """Write the base64 stream of a host's bundle into `into`, checking the framed size and end.

    Stops at once when the announced size or what has arrived passes the limit or the size."""
    import re

    limit = max_mib * 1024 * 1024
    size: int | None = None
    ended: list[int | None] = [None]
    total = 0
    said: list[str] = []
    buffer = b""
    b64 = bytearray()
    pending = bytearray()
    with into.open("wb") as out:

        async def write_pending() -> None:
            if pending:
                await asyncio.to_thread(out.write, bytes(pending))
                pending.clear()

        async def feed(raw: bytes, *, final: bool) -> None:
            nonlocal total
            cleaned = bytes(c for c in raw if c not in b" \t\r\n")
            b64.extend(cleaned)
            take = len(b64) if final else (len(b64) // 4) * 4
            if final and len(b64) % 4 != 0:
                raise NotAllowed("The bundle sent by the host is not valid base64")
            if take:
                try:
                    decoded = base64.b64decode(bytes(b64[:take]), validate=True)
                except (binascii.Error, ValueError) as error:
                    raise NotAllowed(
                        "The bundle sent by the host is not valid base64", hint=str(error)
                    ) from error
                del b64[:take]
                total += len(decoded)
                if total > limit or (size is not None and size > limit):
                    raise NotAllowed(
                        f"The push is larger than {max_mib} MiB",
                        hint="Push fewer commits at once, or raise [apps.orch] push_max_mib.",
                    )
                if size is not None and total > size:
                    raise NotAllowed(
                        "The bundle sent by the host is larger than it announced",
                        hint=f"announced {size}, got at least {total} bytes",
                    )
                pending.extend(decoded)
                if len(pending) >= 1024 * 1024:
                    await write_pending()

        async def data(final: bool) -> None:
            nonlocal buffer
            found = re.search(rb"(?:^|\n)end (\d+)(?:\n|$)", buffer)
            if found is not None:
                piece = buffer[: found.start()]
                ended[0] = int(found.group(1))
                buffer = b""
                await feed(piece, final=True)
                return
            if final:
                piece = buffer
                buffer = b""
                await feed(piece, final=True)
                return
            keep = 64
            if len(buffer) > keep:
                piece = buffer[:-keep]
                buffer = buffer[-keep:]
                await feed(piece, final=False)

        async for chunk in pieces:
            if ended[0] is not None:
                break
            buffer += chunk
            if size is None:
                while b"\n" in buffer and size is None and ended[0] is None:
                    line, buffer = buffer.split(b"\n", 1)
                    match = re.match(rb"^size (\d+)$", line)
                    if match is not None:
                        size = int(match.group(1))
                        if size > limit:
                            raise NotAllowed(
                                f"The push is larger than {max_mib} MiB",
                                hint="Push fewer commits at once, or raise [apps.orch] "
                                "push_max_mib.",
                            )
                        await data(False)
                        break
                    match = re.match(rb"^end (\d+)$", line)
                    if match is not None:
                        ended[0] = int(match.group(1))
                        break
                    said.append(line.decode("utf-8", "replace"))
                if size is None:
                    continue
            else:
                await data(False)
        if size is not None:
            await data(True)
            if len(b64) % 4 != 0:
                raise NotAllowed("The bundle sent by the host is not valid base64")
            if b64:
                await feed(b"", final=True)
            await write_pending()
    if ended[0] == 9:
        raise NotAllowed(
            f"The push is larger than {max_mib} MiB",
            hint="Push fewer commits at once, or raise [apps.orch] push_max_mib.",
        )
    if ended[0] is None:
        raise NotAllowed("The bundle sent by the host ended without its end line")
    if ended[0] != 0:
        raise PluginFailed(
            f"sh failed with exit code {ended[0]}",
            hint="\n".join(said[-5:]) or None,
        )
    if size is None or total != size:
        raise NotAllowed(
            "The bundle sent by the host is not the size it announced",
            hint=f"announced {size}, got {total} bytes",
        )
    return total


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
    import re

    require_git()
    token = await _token(service, repo, write=False)
    local = await service.hosts.shell("local")
    path = bare_path(service, repo)
    url = await app_url(service, repo)
    hex_sha = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    async with lock_for(path):
        await _ensure_bare(local, path, within)
        await _local(
            local,
            ["-C", str(path), "fetch", "--prune", "--no-tags", url, "+refs/heads/*:refs/heads/*"],
            token=token,
            within=within,
            url=url,
        )
        known_lines = [
            line.strip()
            async for line in _lines(
                shell.stream(
                    [
                        "sh",
                        "-c",
                        _UNSET_GIT
                        + _SAFE_GIT
                        + ' -C "$1" for-each-ref --format="%(objectname) %(refname)" '
                        "refs/remotes/origin/",
                        "sh",
                        checkout,
                    ],
                    env=_bare_env(),
                    within=within,
                )
            )
        ]
        known = [line.split(" ", 1)[0] for line in known_lines if " " in line]
        known_refs = {
            line.split(" ", 1)[1]
            for line in known_lines
            if " " in line and line.split(" ", 1)[1] != "refs/remotes/origin/HEAD"
        }
        candidates = [line for line in known if hex_sha.match(line)]
        negatives: list[str] = []
        if candidates:
            checked = await _local(
                local,
                ["-C", str(path), "cat-file", "--batch-check"],
                token="",
                within=within,
                stdin="\n".join(candidates) + "\n",
            )
            for line in checked.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "commit" and hex_sha.match(parts[0]):
                    negatives.append(f"^{parts[0]}")
        with tempfile.NamedTemporaryFile(
            prefix="udl-bundle-", suffix=".bundle", delete=False
        ) as made:
            bundle = Path(made.name)
        data = ""
        try:
            try:
                await _local(
                    local,
                    ["-C", str(path), "bundle", "create", str(bundle), "--branches", "--stdin"],
                    token="",
                    within=within,
                    stdin=("\n".join(negatives) + "\n") if negatives else "",
                )
                data = base64.b64encode(await asyncio.to_thread(bundle.read_bytes)).decode("ascii")
            except PluginFailed as failed:
                if (
                    "Refusing to create empty bundle"
                    not in f"{failed.message}\n{failed.hint or ''}"
                ):
                    raise
        finally:
            await asyncio.to_thread(bundle.unlink, missing_ok=True)
        heads = [
            line
            async for line in _lines(
                local.stream(
                    [
                        "sh",
                        "-c",
                        _UNSET_GIT
                        + _SAFE_GIT
                        + ' -C "$1" for-each-ref --format="%(refname) %(objectname)" '
                        "refs/heads/",
                        "sh",
                        str(path),
                    ],
                    env=_bare_env(),
                    within=within,
                )
            )
        ]
        wanted_refs = {
            f"refs/remotes/origin/{line.split(' ', 1)[0].removeprefix('refs/heads/')}"
            for line in heads
            if " " in line
        }
        refs = [
            f"update refs/remotes/origin/{line.split(' ', 1)[0].removeprefix('refs/heads/')} "
            f"{line.split(' ', 1)[1]}"
            for line in heads
            if " " in line
        ]
        stale = [f"delete {ref}" for ref in sorted(known_refs - wanted_refs)]
        if stale:
            await shell.run(
                ["sh", "-c", _HOST_REFS, "sh", checkout],
                env=_bare_env(),
                stdin=("\n".join(stale) + "\n").encode("ascii"),
                within=within,
            )
        if data:
            await shell.run(
                ["sh", "-c", _HOST_FETCH, "sh", checkout],
                env=_bare_env(),
                stdin=data.encode("ascii"),
                within=within,
            )
        if refs:
            await shell.run(
                ["sh", "-c", _HOST_REFS, "sh", checkout],
                env=_bare_env(),
                stdin=("\n".join(refs) + "\n").encode("ascii"),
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
    max_mib: int = 512,
) -> None:
    """Take the commits `base..sha` out of `worktree` as a bundle, verify them in udl's bare
    repository and push exactly `sha` to `branch` with the lease `origin_sha`."""
    require_git()
    token = await _token(service, repo, write=True)
    local = await service.hosts.shell("local")
    path = bare_path(service, repo)
    url = await app_url(service, repo)
    async with lock_for(path):
        await _ensure_bare(local, path, within)
    async with lock_for(path):
        with tempfile.NamedTemporaryFile(
            prefix="udl-push-", suffix=".bundle", delete=False
        ) as file:
            bundle = Path(file.name)
        try:
            total = await receive(
                shell.stream(
                    [
                        "sh",
                        "-c",
                        _HOST_BUNDLE,
                        "sh",
                        worktree,
                        f"refs/heads/{branch}",
                        base,
                        str(max_mib * 1024 * 1024),
                    ],
                    env=_bare_env(),
                    within=within,
                ),
                bundle,
                max_mib=max_mib,
            )
            wanted = f"refs/heads/{branch}"
            incoming = f"refs/udl/incoming/{branch}"
            if total == 0:
                await asyncio.to_thread(bundle.unlink, missing_ok=True)
                try:
                    await _local(
                        local,
                        ["-C", str(path), "cat-file", "-e", f"{sha}^{{commit}}"],
                        token="",
                        within=within,
                    )
                except PluginFailed as failed:
                    raise NotAllowed(
                        "The branch is not where the check saw it",
                        hint="Nothing new to push, and that commit is not in udl's copy.",
                    ) from failed
            else:
                try:
                    await _local(
                        local,
                        [
                            "-C",
                            str(path),
                            "-c",
                            "transfer.fsckObjects=true",
                            "bundle",
                            "verify",
                            str(bundle),
                        ],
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
                if len(lines) != 1:
                    raise NotAllowed("The bundle names more than the one branch it may")
                head_sha, _, ref = lines[0].partition(" ")
                if ref != wanted or head_sha != sha:
                    raise NotAllowed(
                        "The bundle names another commit or ref than the push asked for"
                    )
                try:
                    await _local(
                        local,
                        [
                            "-C",
                            str(path),
                            "-c",
                            "transfer.fsckObjects=true",
                            "fetch",
                            "--no-tags",
                            str(bundle),
                            f"{wanted}:{incoming}",
                        ],
                        token="",
                        within=within,
                    )
                except PluginFailed as failed:
                    raise NotAllowed(
                        "The bundle contains an object that is not valid",
                        hint=failed.hint or failed.message,
                    ) from failed
                got = await _local(
                    local, ["-C", str(path), "rev-parse", incoming], token="", within=within
                )
                if got != sha:
                    raise NotAllowed("The bundle's commits are not the commit the push asked for")
            lease_value = origin_sha or ""
            lease = f"--force-with-lease=refs/heads/{branch}:{lease_value}"
            try:
                await _local(
                    local,
                    ["-C", str(path), "push", lease, url, f"{sha}:refs/heads/{branch}"],
                    token=token,
                    within=within,
                    url=url,
                )
            except PluginFailed as failed:
                text = f"{failed.message}\n{failed.hint or ''}".lower()
                if "workflow" in text:
                    await _refresh_token(service, repo)
                    token = await _token(service, repo, write=True)
                    try:
                        await _local(
                            local,
                            ["-C", str(path), "push", lease, url, f"{sha}:refs/heads/{branch}"],
                            token=token,
                            within=within,
                            url=url,
                        )
                    except PluginFailed as again:
                        raise NotAllowed(refusal(again)) from again
                else:
                    raise NotAllowed(refusal(failed)) from failed
            await _local(
                local,
                ["-C", str(path), "update-ref", f"refs/heads/{branch}", sha],
                token="",
                within=within,
            )
        finally:
            await asyncio.to_thread(bundle.unlink, missing_ok=True)
            with contextlib.suppress(PluginFailed):
                await _local(
                    local,
                    ["-C", str(path), "update-ref", "-d", f"refs/udl/incoming/{branch}"],
                    token="",
                    within=within,
                )


def refusal(failed: PluginFailed) -> str:
    """GitHub's refusal of an app's push, in plain words when its message is known."""
    text = f"{failed.message}\n{failed.hint or ''}"
    low = text.lower()
    if "workflow" in low and ("scope" in low or "permission" in low or "refusing" in low):
        return (
            'The app may not change workflow files: switch on "May change workflow files" '
            "for the app on GitHub."
        )
    if "protected branch" in low or "protected branch hook declined" in low:
        return "The branch is protected: the app may not push to it."
    if (
        "not found" in low
        or "does not have" in low
        or "repository not found" in low
        or "permission to" in low
        or "denied to" in low
        or "403" in low
    ):
        return "The app has no access to this repository."
    return "GitHub refused the push: " + (failed.hint or failed.message)


async def remote_branch_sha(
    service: UDLService,
    repo: RepoLike,
    branch: str,
    *,
    within: timedelta,
) -> str | None:
    """The commit udl's bare repository last fetched for `branch` on the app's remote (None: it
    does not exist there)."""
    path = bare_path(service, repo)
    shell = await service.hosts.shell("local")
    found = await _local(
        shell,
        [
            "-C",
            str(path),
            "for-each-ref",
            "--format=%(objectname)",
            f"refs/heads/{branch}",
        ],
        token="",
        within=within,
    )
    return found.strip() or None
