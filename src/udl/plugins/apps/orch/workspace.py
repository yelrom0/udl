"""
-------------------
- workspace.py -
-------------------

A task's worktree on its agent's host (27.5): where its work is done, and the branch it is done
on, made off the repo's base (or the branch of the task it is stacked on).

Every git command goes through the host's `HostShell`, so nothing here knows whether the host is
this machine or another: `prepare()` fetches, makes the worktree and answers it; `remove()` takes
it and its branch away once it is merged. A worktree the task already has is reused, never
remade: an agent's uncommitted work is never thrown away by asking where it works.
"""

# System Imports
import asyncio
import contextlib
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from typing import Final, Literal, Protocol, runtime_checkable
from uuid import uuid4

# Package Imports
from pydantic import BaseModel, ConfigDict, ValidationError

# Local Imports
from udl.clock import Clock, pause
from udl.config import data_dir
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.errors import (
    ConfigError,
    DoesNotExist,
    NotAllowed,
    PluginFailed,
    ToolUnavailable,
)
from udl.hosts import Host, HostName, HostShell, HostTransport
from udl.hosts.container import (
    ContainerShell,
    cache_mounts,
    choose_engine,
    docker_user,
    make_copy,
    remember_container_host,
    remove_copy,
    udl_id,
)
from udl.hosts.images import ensure_built_image, resolve_image
from udl.hosts.services import ServiceLike, start_services, stop_services
from udl.hosts.shell import LocalShell, ResourceLimits, enforces, scope_of, unit_name
from udl.people.principals import current_principal
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import appgit, job_tmp
from udl.plugins.apps.orch.guard_runs import GuardResult
from udl.plugins.apps.orch.links import pull_ref
from udl.plugins.apps.orch.models import (
    CANCELLED,
    DONE,
    MERGED,
    GateRun,
    Guard,
    OwnerKind,
    PushResult,
    render_branch,
)
from udl.plugins.apps.orch.reaper import JobLike
from udl.plugins.apps.orch.records import LinkRecords, RepoRecords, Task, TaskRecords
from udl.plugins.apps.orch.sshsig import sign_range
from udl.plugins.integrations.github import signing
from udl.process import ProcessResult

__all__ = [
    "GateLane",
    "Worktree",
    "check_checks",
    "check_push",
    "prepare",
    "push",
    "remove",
    "session_folder",
]

GATE_MARGIN: Final = timedelta(minutes=10)
"""How long a gate's lane lease outlasts the gate itself, so a lane never runs out while the
gate it holds for is still running (it is renewed as well: this is the first lease's ttl)."""


@runtime_checkable
class PullLike(Protocol):
    """What a pull has to be for a push (the github integration's `PullInfo`, or a fake's): where
    it is on github.com."""

    html_url: str


class RepoLike(Protocol):
    """What a repo has to be for a worktree and a push (its record, or the models' shape of it):
    where it is, what its gate is, and how its branches are named."""

    project: str
    name: str
    github: str
    account: str
    sign_commits: bool | None
    base_branch: str
    checkouts: dict[str, str]

    @property
    def guards(self) -> Mapping[str, Guard | Literal["off"]]: ...

    branch_pattern: str


SESSIONS: Final = "udl/sessions"
"""Where a session with no worktree works, under the host's data dir (27.8's fix): a manager's
or a merger's standing task has no repo, so its session works in a folder of its own — never in
the person's checkout, and never at the filesystem's root."""

_MAKE_SESSION_FOLDER: Final = (
    f'folder="${{XDG_DATA_HOME:-$HOME/.local/share}}/{SESSIONS}/$1"'
    ' && mkdir -p "$folder" && printf %s "$folder"'
)
"""The shell's part of `session_folder`: the agent is `$1`, so a name needs no quoting, and the
path is printed once it is there."""

GIT: timedelta = timedelta(minutes=5)
"""How long one git command gets: a fetch of a big repo is the slow one."""

GIT_QUIET: timedelta = timedelta(minutes=1)
"""How long a git command that reads one thing gets (a branch's name, a path's existence)."""


class Worktree(BaseModel):
    """A task's worktree: on which host, at which path, on which branch, off which base."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: HostName
    """The host it is on (an agent's own: the work never leaves it)."""
    path: str
    """Its path there (`<host.work_dir>/<project>/<key>-<repo>`)."""
    branch: str
    """The branch it is on: the task's, from the repo's `branch_pattern`."""
    base: str
    """What it was made off: the repo's base branch, or the stacked task's."""


async def prepare(
    task: Task,
    *,
    repo: RepoLike,
    host: Host,
    shell: HostShell,
    stacked_on: str | None = None,
    tasks: TaskRecords | None = None,
    service: UDLService | None = None,
) -> Worktree:
    """`task`'s worktree on `host`, made off `stacked_on` (or the repo's base branch).

    The task's branch is its own (`task.branch`), or the repo's pattern with the task's key and
    title in it. An existing worktree of the task's is reused as it is. With `tasks`, the branch
    and the path are saved on the task (what a push then reads). Raises ConfigError when the
    repo has no checkout on `host`, and NotAllowed when the branch is already there without the
    task's worktree (its commits are not the task's, so udl does not take it over)."""
    checkout = repo.checkouts.get(host.name)
    if checkout is None:
        raise ConfigError(
            f"the repo {repo.name!r} has no checkout on {host.name!r}",
            hint=f"Its checkouts are on: {', '.join(sorted(repo.checkouts)) or 'no host yet'}.",
        )
    branch = task.branch or render_branch(
        repo.branch_pattern, type="feat", key=task.key, slug=task.title
    )
    base = stacked_on or repo.base_branch
    path = f"{host.work_dir.rstrip('/')}/{task.project}/{task.key}-{repo.name}"
    found = Worktree(host=host.name, path=path, branch=branch, base=base)
    if await _branch_of(shell, path) == branch:
        await _configure_signing(shell, checkout, path, signs=await _signs(service, repo))
        return await _saved(found, task=task, tasks=tasks)
    if service is not None and await appgit.is_app_repo(service, repo):
        await appgit.fetch_to_host(service, repo, shell, checkout, within=GIT)
    else:
        await _git(shell, ["-C", checkout, "fetch", "origin"])
    if await _has_branch(shell, checkout, branch):
        raise NotAllowed(
            f"there is already a branch {branch!r} in {repo.github}",
            hint="A branch udl did not make is not the task's: move it, or name the task's.",
        )
    await _git(
        shell, ["-C", checkout, "worktree", "add", path, "-b", branch, _off(stacked_on, base)]
    )
    await _configure_signing(shell, checkout, path, signs=await _signs(service, repo))
    return await _saved(found, task=task, tasks=tasks)


async def _signs(service: UDLService | None, repo: RepoLike) -> bool:
    """Whether udl signs this repo's commits: a service, signing not off, and a key."""
    if service is None or repo.sign_commits is False:
        return False
    try:
        account = await service.accounts.get(repo.account)
    except DoesNotExist:
        return False
    handle = await service.accounts.handle(account)
    return await signing.private_half(handle) is not None


async def _configure_signing(shell: HostShell, checkout: str, path: str, *, signs: bool) -> None:
    """Turn the worktree's own commit signing off when udl signs, or take it away when not."""
    if signs:
        await _git(shell, ["-C", checkout, "config", "extensions.worktreeConfig", "true"])
        await _git(shell, ["-C", path, "config", "--worktree", "commit.gpgsign", "false"])
    else:
        with suppress(PluginFailed):
            await shell.run(
                ["git", "-C", path, "config", "--worktree", "--unset", "commit.gpgsign"],
                within=GIT_QUIET,
            )


async def session_folder(agent: str, *, host: Host, shell: HostShell) -> str:
    """The folder a session of `agent` works in when its task has no worktree (27.8's fix):
    `<the host's data dir>/udl/sessions/<agent>`, made there, and answered as the absolute path
    the session is given.

    On this machine that is udl's own `data_dir()`; on another host it is made through its shell
    (`$XDG_DATA_HOME`, or `~/.local/share`), so the folder is the one that host's udl would use —
    never the person's checkout, and never the filesystem's root."""
    if host.transport is HostTransport.LOCAL:
        folder = data_dir() / "sessions" / agent
        folder.mkdir(parents=True, exist_ok=True)
        return str(folder)
    made = await shell.run(["sh", "-lc", _MAKE_SESSION_FOLDER, "sh", agent], within=GIT_QUIET)
    # (A login shell may say something before the folder — a greeting, a warning: the folder is
    # the last line it prints, and it is the only one that is a path.)
    lines = [line.strip() for line in made.stdout.splitlines() if line.strip()]
    folder = lines[-1] if lines else ""
    if not folder.startswith("/"):
        raise ConfigError(
            f"a session of {agent!r} has no folder to work in",
            hint="The host's shell gave no home: set HOME (or XDG_DATA_HOME) on it.",
        )
    return folder


async def _saved(found: Worktree, *, task: Task, tasks: TaskRecords | None) -> Worktree:
    """`found`, saved on `task` when the records are given (a push reads them there)."""
    if tasks is not None and (task.branch, task.worktree) != (found.branch, found.path):
        await tasks.save_task(
            task.model_copy(update={"branch": found.branch, "worktree": found.path})
        )
    return found


async def remove(found: Worktree, *, repo: RepoLike, shell: HostShell) -> None:
    """Take `found`'s worktree and its branch away (after a merge), and what its pushes wrote
    about the branch: nothing when it is already gone, so removing twice is what removing once
    is."""
    checkout = repo.checkouts.get(found.host)
    if checkout is None:
        raise ConfigError(f"the repo {repo.name!r} has no checkout on {found.host!r}")
    if await _branch_of(shell, found.path) is not None:
        await _git(shell, ["-C", checkout, "worktree", "remove", "--force", found.path])
    if await _has_branch(shell, checkout, found.branch):
        await _git(shell, ["-C", checkout, "branch", "-D", found.branch])
    if await _sha_of(shell, checkout, _pushed(found.branch)):
        await _git(shell, ["-C", checkout, "update-ref", "-d", _pushed(found.branch)])


def _off(stacked_on: str | None, base: str) -> str:
    """What a new branch is made off: `origin/<base>` for the repo's own, `origin/<branch>` for a
    stacked task's (the fetch just brought it in, and another host's checkout has no local
    branch to offer)."""
    return f"origin/{stacked_on}" if stacked_on else f"origin/{base}"


async def _git(shell: HostShell, args: list[str], *, within: timedelta = GIT) -> str:
    """Run `git <args>` on the host and answer what it printed."""
    done = await shell.run(["git", *args], within=within)
    return done.stdout.strip()


async def _succeeds(shell: HostShell, args: list[str], *, within: timedelta = GIT_QUIET) -> bool:
    """Whether `git <args>` succeeds (a question git answers with its exit code, not its
    output)."""
    try:
        await shell.run(["git", *args], within=within)
    except PluginFailed:
        return False
    return True


async def _branch_of(shell: HostShell, path: str) -> str | None:
    """The branch checked out at `path`, or None when there is no worktree there."""
    try:
        return await _git(
            shell, ["-C", path, "rev-parse", "--abbrev-ref", "HEAD"], within=GIT_QUIET
        )
    except PluginFailed:
        return None


async def _has_branch(shell: HostShell, checkout: str, branch: str) -> bool:
    """Whether the checkout has a local branch called `branch`."""
    return await _succeeds(
        shell, ["-C", checkout, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"]
    )


class GateLane:
    """The gate runs of a host: `slots` of them at once (`gates_per_host`, 1 by default), each a
    `Lease` named `orch-gate:<host>:<n>`, so two agents' test runs on one machine never fight for
    a slot (and a run that dies still lets the next in, once its lease expires).

    The lane is taken with `take()` (which waits for a free slot) and given back with
    `release()`, or both with `held()`, which gives it back however the gate ends."""

    RETRY: Final = timedelta(seconds=2)
    """How long to wait before asking for a slot again (a gate is minutes long: twice a second
    would be noise on the database)."""

    def __init__(
        self,
        database: DBManager,
        *,
        host: str,
        holder: str,
        clock: Clock,
        ttl: timedelta = timedelta(minutes=5),
        slots: int = 1,
    ) -> None:
        if slots < 1:
            raise ValueError(f"{slots!r} is not one slot or more")
        self._db = database
        self._names = [f"orch-gate:{host}:{number}" for number in range(slots)]
        self._taken: str | None = None
        self._holder = holder
        self._clock = clock
        self._ttl = ttl

    @property
    def names(self) -> list[str]:
        """The leases its slots are (what a stuck gate's lane is, when it is looked for)."""
        return list(self._names)

    @property
    def name(self) -> str:
        """The lease it holds (the first slot's, before it holds one)."""
        return self._taken or self._names[0]

    @property
    def holder(self) -> str:
        """Who holds it (unique to this lane: two lanes of one name are two different runs, so
        neither may be taken for the other)."""
        return self._holder

    async def take(self) -> None:
        """Wait until a slot of this lane is the holder's (however long the gates before it
        run)."""
        while True:
            for name in self._names:
                if await self._db.claim_lease(name, self._holder, self._ttl) is not None:
                    self._taken = name
                    return
            await pause(self._clock, self.RETRY)

    async def release(self) -> None:
        """Give the slot back (nothing when it is not the holder's any more)."""
        if self._taken is not None:
            await self._db.release_lease(self._taken, self._holder)
            self._taken = None

    async def _renew(self) -> None:
        """Keep the slot while a gate runs: a gate may take longer than the lease's ttl, and a
        slot whose lease ran out is a slot another gate can take (27.5)."""
        every = self._ttl / 3
        while True:
            await pause(self._clock, every)
            if self._taken is not None:
                await self._db.claim_lease(self._taken, self._holder, self._ttl)

    @asynccontextmanager
    async def held(self) -> AsyncGenerator[None]:
        """The lane, for as long as the block runs: renewed while it runs, and given back
        however it ends."""
        await self.take()
        keeping = asyncio.create_task(self._renew())
        try:
            yield
        finally:
            keeping.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await keeping
            await self.release()


@dataclass(frozen=True)
class PushCheck:
    """What a push has checked before its gate: the worktree, branch and the commit it is on."""

    path: str
    branch: str
    origin_sha: str
    """Origin's tip of the branch when we looked ("" when the branch is not there yet)."""
    sha: str
    """The head after any rebase: what the gate must run on and what a push sends."""
    base: str = ""
    """The commit the branch is built on when we looked (63.2: a passed gate's base)."""


async def check_push(
    task: Task,
    *,
    repo: RepoLike,
    shell: HostShell,
    records: AppRecords,
    service: UDLService | None = None,
) -> PushCheck:
    """Check `task` is ready to push: no uncommitted work, no commits on the branch this task did
    not push, and rebase on what it is built on when that has moved (27.5). This is the quick
    part: it refuses with today's words before a gate is queued."""
    if not task.worktree or not task.branch:
        raise NotAllowed(
            f"{task.key!r} has no worktree yet",
            hint="The dispatcher makes one before an agent works on it (27.7).",
        )
    path, branch = task.worktree, task.branch
    dirty = await _git(shell, ["-C", path, "status", "--porcelain"], within=GIT_QUIET)
    if dirty:
        raise NotAllowed(
            f"{task.key!r} has uncommitted work",
            hint=_summary(dirty),
        )
    # (Whatever is on the branch now, against what this task last pushed (`refs/udl/pushed`, which
    # only its own pushes write: the tracking ref is shared by every worktree of the checkout and
    # any fetch moves it). Its own rewritten commits are its own to replace; anyone else's are
    # refused rather than overwritten, and the lease pinned to origin's tip means the same holds
    # for a push to the branch while the gate runs, 27.5.)
    seen = await _sha_of(shell, path, _pushed(branch))
    app_repo = service is not None and await appgit.is_app_repo(service, repo)
    if app_repo:
        if service is None:
            raise NotAllowed("An app repository needs a service")
        await appgit.fetch_to_host(service, repo, shell, path, within=GIT)
        moved = await appgit.remote_branch_sha(service, repo, branch, within=GIT) or ""
    else:
        await _git(shell, ["-C", path, "fetch", "origin"])
        moved = await _sha_of(shell, path, f"origin/{branch}")
    if moved and moved != seen and not await _contains(shell, path, moved):
        rebase = f"git rebase origin/{branch}" if app_repo else f"git pull --rebase origin {branch}"
        raise NotAllowed(
            f"{branch!r} has commits this worktree does not",
            hint=f"Someone else pushed to it: `{rebase}` in the worktree, then push again.",
        )
    if task.stacked_on:
        base = await _rebase_stacked(task, repo=repo, shell=shell, path=path, records=records)
        await _sign(task, repo, shell, service, path, branch, base)
        sha = await _git(shell, ["-C", path, "rev-parse", "HEAD"], within=GIT_QUIET)
        return PushCheck(path=path, branch=branch, origin_sha=moved, sha=sha, base=base)
    onto = await _built_on(task, repo=repo, records=records)
    if not await _contains(shell, path, onto):
        await _rebase(shell, path, onto, key=task.key)
    base = await _git(shell, ["-C", path, "rev-parse", onto], within=GIT_QUIET)
    await _sign(task, repo, shell, service, path, branch, base)
    sha = await _git(shell, ["-C", path, "rev-parse", "HEAD"], within=GIT_QUIET)
    return PushCheck(path=path, branch=branch, origin_sha=moved, sha=sha, base=base)


async def _sign(
    task: Task,
    repo: RepoLike,
    shell: HostShell,
    service: UDLService | None,
    path: str,
    branch: str,
    base: str,
) -> None:
    """Sign the branch's commits with its account's key, when it has one and signing is on."""
    if service is None or not await _signs(service, repo):
        return
    account = await service.accounts.get(repo.account)
    handle = await service.accounts.handle(account)
    key = await signing.private_half(handle)
    if key is None:
        return
    head = await _git(shell, ["-C", path, "rev-parse", "HEAD"], within=GIT_QUIET)
    if head != base:
        await sign_range(shell, path, f"refs/heads/{branch}", base, head, key)


async def _rebase_stacked(
    task: Task,
    *,
    repo: RepoLike,
    shell: HostShell,
    path: str,
    records: AppRecords,
) -> str:
    """Move a stacked task onto what its below task is now (or onto the base after a merge),
    keeping only its own commits (`git rebase --onto <new base> <base_sha>`); answer the new base
    commit. A below task that is cancelled or whose pull is closed refuses before any rebase."""
    below = await TaskRecords(records).task(task.project, task.stacked_on or "")
    if below is None:
        raise NotAllowed(f"{task.key!r} is stacked on {task.stacked_on!r}, which is not a task")
    if below.state == CANCELLED:
        await TaskRecords(records).block_stacked_above(below, f"{below.key} was cancelled")
        raise NotAllowed(
            f"{task.key!r} is blocked: {below.key} was cancelled",
            hint="A task stacked on a cancelled one is not rebased by guess.",
        )
    links = await LinkRecords(records).for_owner(below.project, OwnerKind.TASK, below.key)
    pull = next((link for link in links if link.link_kind == "pull"), None)
    if pull is not None and pull.state.state == "closed":
        await TaskRecords(records).block_stacked_above(below, f"the pull of {below.key} was closed")
        raise NotAllowed(
            f"{task.key!r} is blocked: the pull of {below.key} was closed",
            hint="A task stacked on a closed pull is not rebased by guess.",
        )
    merged = pull is not None and pull.state.state == "merged"
    if below.state in (MERGED, DONE) or merged or not below.branch:
        onto = f"origin/{repo.base_branch}"
    else:
        onto = f"origin/{below.branch}"
    new_base = await _git(shell, ["-C", path, "rev-parse", onto], within=GIT_QUIET)
    old_base = task.base_sha or ""
    if old_base and old_base != new_base:
        if await _contains(shell, path, new_base):
            await TaskRecords(records).save_task(task.model_copy(update={"base_sha": new_base}))
        else:
            await _rebase_onto(shell, path, new_base, old_base, key=task.key)
            await TaskRecords(records).save_task(task.model_copy(update={"base_sha": new_base}))
    elif not old_base:
        await TaskRecords(records).save_task(task.model_copy(update={"base_sha": new_base}))
    return new_base


async def _rebase_onto(shell: HostShell, path: str, onto: str, old_base: str, *, key: str) -> None:
    """Rebase `path` onto `onto`, dropping the commits before `old_base`; a conflict is the
    agent's to fix, so nothing is pushed and git's words are the refusal."""
    try:
        await shell.run(["git", "-C", path, "rebase", "--onto", onto, old_base], within=GIT)
    except PluginFailed as failed:
        raise NotAllowed(
            f"{key!r} does not rebase onto {onto}: fix the conflict and push again",
            hint=failed.hint,
        ) from failed


async def check_checks(
    task: Task,
    *,
    repo: RepoLike,
    shell: HostShell,
    records: AppRecords,
    service: UDLService | None = None,
) -> PushCheck:
    """Check `task` is ready for a named check (63.2): its worktree, its branch, no uncommitted
    work, and the head and base commit the check belongs to."""
    if not task.worktree or not task.branch:
        raise NotAllowed(
            f"{task.key!r} has no worktree yet",
            hint="The dispatcher makes one before an agent works on it (27.7).",
        )
    path, branch = task.worktree, task.branch
    dirty = await _git(shell, ["-C", path, "status", "--porcelain"], within=GIT_QUIET)
    if dirty:
        raise NotAllowed(
            f"{task.key!r} has uncommitted work",
            hint=_summary(dirty),
        )
    if service is not None and await appgit.is_app_repo(service, repo):
        await appgit.fetch_to_host(service, repo, shell, path, within=GIT)
    else:
        await _git(shell, ["-C", path, "fetch", "origin"])
    origin_sha = await _sha_of(shell, path, f"origin/{branch}")
    onto = await _built_on(task, repo=repo, records=records)
    base = await _git(shell, ["-C", path, "rev-parse", onto], within=GIT_QUIET)
    sha = await _git(shell, ["-C", path, "rev-parse", "HEAD"], within=GIT_QUIET)
    return PushCheck(path=path, branch=branch, origin_sha=origin_sha, sha=sha, base=base)


async def worktree_problem(
    task: Task,
    *,
    shell: HostShell,
    sha: str,
) -> str:
    """Why `task`'s worktree is not ready for a gate job on `sha` (empty: it is).

    Before and after a gate, HEAD must be the job's commit and there must be no uncommitted
    work: anything else makes the job void and pushes nothing (AW-C3)."""
    if not task.worktree:
        return "the task has no worktree"
    path = task.worktree
    head = await _git(shell, ["-C", path, "rev-parse", "HEAD"], within=GIT_QUIET)
    if head != sha:
        return f"the worktree is at {head[:7]}, not the job's commit {sha[:7]}"
    dirty = await _git(shell, ["-C", path, "status", "--porcelain"], within=GIT_QUIET)
    if dirty:
        return "the worktree has uncommitted work"
    return ""


async def stop_gate_unit(
    shell: HostShell,
    *,
    job: JobLike | None,
    cleanup: Sequence[str] | None = None,
    path: str = "",
) -> str:
    """Stop a job's own unit (when the same invocation still runs) and run the repo's clean-up."""
    return await _stopped_gate(shell, job, cleanup=cleanup, path=path)


class GateCapped(NotAllowed):
    """A gate hit its time or memory cap: it ran and was stopped by its limit."""


async def run_gate(
    task: Task,
    *,
    repo: RepoLike,
    host: Host,
    shell: HostShell,
    service: UDLService,
    within: timedelta,
    memory: int | None = None,
    cleanup: Sequence[str] | None = None,
    slots: int = 1,
    unit: str | None = None,
    holder: str | None = None,
    lane: GateLane | None = None,
    argv: Sequence[str] | None = None,
    job: JobLike | None = None,
    job_provider: Callable[[], Awaitable[JobLike | None]] | None = None,
    on_invocation: Callable[[str], Awaitable[None]] | None = None,
    tmp_dir: str | None = None,
    env: Mapping[str, str] | None = None,
    run_in: str = "host",
    image: str | None = None,
    containerfile: str | None = None,
    services: Mapping[str, ServiceLike] | None = None,
    sha: str | None = None,
    network: str = "open",
) -> GateRun:
    """Run `task`'s repo gate in its host's lane, with the memory cap and clean-up (27.12).

    A failing gate, a timeout or a memory cap is NotAllowed with today's words; a pass is the
    GateRun to finish the push with. With `lane` already held by the caller, it runs in it."""
    chosen = lane or GateLane(
        service.db,
        host=host.name,
        holder=holder or f"{task.assignee or 'owner'}:{task.key}:{uuid4().hex[:8]}",
        clock=service.clock,
        ttl=within + GATE_MARGIN,
        slots=slots,
    )
    unit = unit or (
        job.unit
        if job is not None and job.unit
        else unit_name("udl-gate", task.project, task.key, uuid4().hex[:8])
    )
    limits = ResourceLimits(memory=memory, runtime_max=int(within.total_seconds()))
    started = service.clock.now()

    if argv is not None:
        chosen_argv = list(argv)
    else:
        gate_guard = repo.guards.get("gate")
        chosen_argv = list(gate_guard.command) if isinstance(gate_guard, Guard) else []
    created: str | None = None
    copy_path: str | None = None
    run_key = uuid4().hex[:8]
    service_containers: list[str] = []
    service_network: str | None = None
    engine_binary: str | None = None
    temp_job_id = job.id if job is not None else uuid4()
    try:
        if tmp_dir is None and task.worktree:
            created = await job_tmp.create(
                shell,
                job_id=temp_job_id,
                project=task.project,
                task=task.key,
                now=service.clock.now(),
                same_task_cleanup=False,
            )
            tmp_dir = created

        run_shell: HostShell = shell
        cache_note: str | None = None
        resolved_image: str | None = None
        build_log = ""
        if run_in == "container":
            if not image and not containerfile:
                raise NotAllowed("A guard that runs in a container needs an image")
            if sha is None:
                raise NotAllowed("A container guard needs the job's commit")
            engine = await choose_engine(shell, host.container_engine)
            engine_binary = engine.binary
            remember_container_host(host.name)
            if tmp_dir is None:
                raise NotAllowed("A container guard needs the job's own folder")
            copy_path = f"{tmp_dir}/copy-{run_key}"
            await make_copy(shell, source=task.worktree or "", sha=sha, dest=copy_path)
            chosen_image = image
            if containerfile is not None:
                chosen_image, build_log = await ensure_built_image(
                    shell,
                    engine=engine.binary,
                    copy=copy_path,
                    sha=sha,
                    containerfile=containerfile,
                    tmp_dir=tmp_dir,
                    labels=[f"udl-guard={temp_job_id}"],
                )
            if not chosen_image:
                raise NotAllowed("A guard that runs in a container needs an image")
            resolved_image = await resolve_image(shell, engine=engine.binary, image=chosen_image)
            if engine.name == "docker":
                user = await docker_user(shell, engine=engine.binary)
                if user is None:
                    raise NotAllowed(
                        "Could not tell this host user's uid and gid, so the container will not "
                        "run as root",
                        hint="Give the guard a user on the host, or use Podman.",
                    )
            else:
                user = None
            guard_env = dict(env or {})
            job_network = "none" if network == "none" else "open"
            if services:
                svc_env, service_containers, service_network = await start_services(
                    shell,
                    engine=engine.binary,
                    job_id=str(temp_job_id),
                    services=services,
                    network=network,
                    internal=network == "none",
                    user=user,
                    owner_id=udl_id(),
                    labels=[f"udl-guard={temp_job_id}"],
                    run_key=run_key,
                )
                guard_env.update(svc_env)
                job_network = service_network
                started = service.clock.now()
            mounts = await cache_mounts(
                shell,
                engine=engine.binary,
                image=resolved_image,
                project=task.project,
                repo_name=repo.name,
                task=task.key,
                branch=task.branch or "",
                base_branch=repo.base_branch,
                owner=user,
                job_id=str(temp_job_id),
            )
            cache_note = mounts.note
            container_shell = ContainerShell(
                shell,
                engine=engine.binary,
                engine_name=engine.name,
                image=resolved_image,
                job_id=str(temp_job_id),
                copy=copy_path,
                mounts=mounts,
                env=guard_env,
                network=job_network,
                memory=memory,
                user=user,
                source_cwd=task.worktree,
                owner_id=udl_id(),
            )
            run_shell = container_shell

    except BaseException:
        if service_network is not None and engine_binary is not None:
            await stop_services(
                shell,
                engine=engine_binary,
                containers=service_containers,
                network=service_network,
            )
        if copy_path is not None:
            await remove_copy(shell, copy_path)
        if created is not None:
            with contextlib.suppress(Exception):
                await job_tmp.remove(shell, created, temp_job_id)
        raise

    async def run() -> ProcessResult:
        return await _gate(
            run_shell,
            chosen_argv,
            task.worktree or "",
            within=within,
            key=task.key,
            limits=limits,
            unit=unit,
            cleanup=cleanup,
            job=job,
            job_provider=job_provider,
            on_invocation=on_invocation,
            tmp_dir=None if run_in == "container" else tmp_dir,
            env=env,
        )

    try:
        if lane is not None:
            gate = await run()
        else:
            async with chosen.held():
                gate = await run()
    except BaseException:
        if service_network is not None and engine_binary is not None:
            await stop_services(
                shell,
                engine=engine_binary,
                containers=service_containers,
                network=service_network,
            )
        if copy_path is not None:
            await remove_copy(shell, copy_path)
        if created is not None:
            with contextlib.suppress(Exception):
                await job_tmp.remove(shell, created, temp_job_id)
        raise
    if service_network is not None and engine_binary is not None:
        await stop_services(
            shell,
            engine=engine_binary,
            containers=service_containers,
            network=service_network,
        )
    if copy_path is not None:
        await remove_copy(shell, copy_path)
    capped = over_cap(gate, limits)
    if created is not None and (capped is not None or gate.returncode == 0):
        await job_tmp.remove(shell, created, temp_job_id)
    output = _tails(gate.stdout, gate.stderr)
    if build_log.strip():
        output = _said(build_log, output)
    if cache_note:
        output = _said(output, cache_note)
    if capped is not None and cleanup:
        output = _said(output, await _cleanup(shell, cleanup, task.worktree or ""))
    ran = GateRun(
        image=resolved_image,
        exit_code=gate.returncode,
        output=output,
        seconds=round((service.clock.now() - started).total_seconds(), 1),
        ended_at=service.clock.now(),
    )
    if capped is not None:
        raise GateCapped(
            f"the gate passed its memory cap of {capped.words}",
            hint=_stopped_hint("memory", ran.output),
            exit_code=ran.exit_code,
        )
    if gate.returncode != 0:
        raise NotAllowed(
            f"the gate failed with exit code {gate.returncode}",
            hint=ran.output or None,
            exit_code=gate.returncode,
        )
    return ran


LOCAL_GATES_START = "<!-- udl:local-gates:start -->"
LOCAL_GATES_END = "<!-- udl:local-gates:end -->"


def strip_local_gates(text: str) -> str:
    """Remove every Local gates block and lone marker from text a person or an agent wrote."""
    cleaned = text
    while True:
        start = cleaned.find(LOCAL_GATES_START)
        if start == -1:
            break
        end = cleaned.find(LOCAL_GATES_END, start)
        if end == -1:
            cleaned = cleaned[:start] + cleaned[start + len(LOCAL_GATES_START) :]
            continue
        cleaned = cleaned[:start] + cleaned[end + len(LOCAL_GATES_END) :]
    cleaned = cleaned.replace(LOCAL_GATES_END, "")
    return cleaned.strip("\n")


def _guard_text(text: str) -> str:
    """Guard text as one safe line: no line break, markup, block marker or @mention."""
    cleaned = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    for bad in "`*_~<>[]()#|":
        cleaned = cleaned.replace(bad, "")
    cleaned = cleaned.replace("@", " at ")
    return " ".join(cleaned.split())


def local_gates(guards: Sequence[GuardResult], guard_files: Sequence[str]) -> str:
    """The pull request's Local gates block, one safe line per guard in plan order."""
    lines = [LOCAL_GATES_START, "### Local gates", ""]
    for one in guards:
        title = _guard_text(one.title or one.name)
        state = one.state.value.replace("_", " ")
        parts = [state]
        if one.exit_code is not None:
            parts.append(f"exit {one.exit_code}")
        if one.seconds is not None:
            parts.append(f"{one.seconds:.1f}s")
        if one.used_again:
            parts.append("used again")
        if not one.required:
            parts.append("not required")
        if one.why:
            parts.append(_guard_text(one.why))
        lines.append(f"- **{title}** — {', '.join(parts)}")
    if guard_files:
        names = ", ".join(_guard_text(file) for file in guard_files)
        lines.extend(["", f"Changes its own checks: {names}"])
    lines.append(LOCAL_GATES_END)
    return "\n".join(lines)


async def finish_push(
    task: Task,
    *,
    check: PushCheck,
    repo: RepoLike,
    shell: HostShell,
    service: UDLService,
    records: AppRecords,
    title: str | None,
    body: str | None,
    ran: GateRun,
    max_mib: int = 512,
    guards: Sequence[GuardResult] | None = None,
    guard_files: Sequence[str] | None = None,
) -> PushResult:
    """Finish a push after its gate passed: git push with the lease pinned to origin's tip,
    `refs/udl/pushed`, the pull request and its link on the task (27.5)."""
    path, branch = check.path, check.branch
    if await appgit.is_app_repo(service, repo):
        await appgit.push_from_host(
            service,
            repo,
            shell,
            worktree=path,
            branch=branch,
            sha=check.sha,
            base=check.base,
            origin_sha=check.origin_sha,
            within=GIT,
            max_mib=max_mib,
        )
    else:
        await _git(
            shell,
            [
                "-C",
                path,
                "push",
                *_lease(branch, check.origin_sha),
                "origin",
                f"{check.sha}:refs/heads/{branch}",
            ],
        )
    await _git(
        shell,
        ["-C", path, "update-ref", _pushed(branch), check.sha],
        within=GIT_QUIET,
    )
    first = not await _has_pull(task, records=records)
    account = await RepoRecords(records).account_for(repo.project, repo.github, service=service)
    existing: str | None = None
    if not first and guards is not None and body is None:
        number = await _pull_number(task, records=records)
        if number is not None:
            request: dict[str, object] = {"repo": repo.github, "number": number}
            if account is not None:
                request["account"] = account
            try:
                detail = await _as_udl(service, "github_get_pull", request)
            except DoesNotExist, PluginFailed, NotAllowed, ValidationError:
                detail = None
            if detail is not None:
                raw = detail.model_dump().get("body")
                existing = raw if isinstance(raw, str) else ""
    clean_body = None if body is None else strip_local_gates(body)
    text = await _body(task, clean_body, records=records) if body or first else None
    if text is None and existing is not None:
        text = strip_local_gates(existing)
    if text is not None and guards is not None:
        block = local_gates(guards, guard_files or ())
        if block:
            text = f"{text}\n\n{block}" if text else block
    open_request: dict[str, object] = {
        "repo": repo.github,
        "head": branch,
        "title": title or (task.title if first else None),
        "base": repo.base_branch,
        "body": text,
    }
    if account is not None:
        open_request["account"] = account
    pull = await _as_udl(service, "github_open_pull", open_request)
    url = pull.html_url if isinstance(pull, PullLike) else ""
    if url:
        await LinkRecords(records).add(
            project=task.project,
            owner_kind=OwnerKind.TASK,
            owner=task.key,
            kind="pull",
            url=url,
            added_by=task.assignee or "",
        )
    return PushResult(project=task.project, key=task.key, branch=branch, gate=ran, pull=url)


async def push(
    task: Task,
    *,
    repo: RepoLike,
    host: Host,
    shell: HostShell,
    service: UDLService,
    records: AppRecords,
    title: str | None,
    body: str | None,
    within: timedelta,
    memory: int | None = None,
    cleanup: Sequence[str] | None = None,
    slots: int = 1,
    job: JobLike | None = None,
) -> PushResult:
    """Push `task`'s work: its branch to origin, then its pull request (27.5).

    Nothing uncommitted (else NotAllowed with `git status`'s summary), nothing on the branch this
    task did not push and the worktree does not have (else NotAllowed: someone else's commits are
    not overwritten — what the task pushed last is kept under `refs/udl/pushed/<branch>`), rebased
    on what it is built on when that has moved, the repo's gate run in its host's lane (one at a
    time, 27.5), and on a pass `git push --force-with-lease=<branch>:<origin's tip when we looked>`,
    then `github_open_pull` and a `pull` link on the task. A gate that fails, a rebase that
    conflicts or a push git refuses is NotAllowed: nothing is pushed, and the agent is told why.

    `title` and `body` are the pull's, and None leaves them as they are on a second push: what a
    person wrote in the description is not a push's to wipe.

    `memory` caps the gate's memory and `slots` is how many gates the host runs at once (27.12):
    a gate the kernel stops at the cap, or one udl stops at its time, pushes nothing and says
    which it was; `cleanup` (the repo's own argv) runs in the worktree after either, and what it
    says is added to the refusal."""
    check = await check_push(task, repo=repo, shell=shell, records=records, service=service)
    ran = await run_gate(
        task,
        repo=repo,
        host=host,
        shell=shell,
        service=service,
        within=within,
        memory=memory,
        cleanup=cleanup,
        slots=slots,
        job=job,
    )
    return await finish_push(
        task,
        check=check,
        repo=repo,
        shell=shell,
        service=service,
        records=records,
        title=title,
        body=body,
        ran=ran,
    )


def _pushed(branch: str) -> str:
    """The ref a task's own pushes write with the sha they pushed: what tells its own earlier
    commits (rewritten by a rebase, an amend or a squash, and its own to replace) from someone
    else's on the same branch (27.5)."""
    return f"refs/udl/pushed/{branch}"


def _lease(branch: str, at: str) -> list[str]:
    """`--force-with-lease` for `branch`, pinned to the sha the remote had when we looked: the
    plain form compares against a tracking ref that the fetch just before the push has moved,
    and it would protect nothing (27.5). A branch that is not there yet has nothing to lease."""
    return [f"--force-with-lease={branch}:{at}"] if at else []


async def _built_on(task: Task, *, repo: RepoLike, records: AppRecords) -> str:
    """What the task's branch is built on: the pull of the task it is stacked on, while that
    pull is open (its branch is still there), else the repo's base branch on origin."""
    base = f"origin/{repo.base_branch}"
    if not task.needs:
        return base
    links = LinkRecords(records)
    tasks = TaskRecords(records)
    for key in task.needs:
        needed = await tasks.task(task.project, key)
        found = [
            link
            for link in await links.for_owner(task.project, OwnerKind.TASK, key)
            if link.link_kind == "pull"
        ]
        if needed is None or needed.state == MERGED or not found:
            continue
        if any(link.state.state == "merged" for link in found):
            continue
        if needed.branch:
            return f"origin/{needed.branch}"
    return base


async def _has_pull(task: Task, *, records: AppRecords) -> bool:
    """Whether the task already has a pull (so a push updates it, rather than opening one)."""
    links = await LinkRecords(records).for_owner(task.project, OwnerKind.TASK, task.key)
    return any(link.link_kind == "pull" for link in links)


async def _pull_number(task: Task, *, records: AppRecords) -> int | None:
    """The number of the task's pull, when it has one."""
    links = await LinkRecords(records).for_owner(task.project, OwnerKind.TASK, task.key)
    for link in links:
        if link.link_kind == "pull":
            ref = pull_ref(link.url)
            if ref is not None:
                return ref[1]
    return None


async def _as_udl(service: UDLService, name: str, request: dict[str, object]) -> BaseModel:
    """Call an operation as udl itself, not as the agent whose push it is: opening the pull is
    udl's, on the agent's behalf (an agent may not call it itself)."""
    token = current_principal.set(None)
    try:
        return await service.call(name, request)
    finally:
        current_principal.reset(token)


async def _body(task: Task, body: str | None, *, records: AppRecords) -> str:
    """What the pull says: `body` (when there is one), then the task it is for, and what it
    merges after when it is stacked on another task's pull."""
    text = (body or "").strip()
    lines = [text, "", f"Task: `{task.key}`"] if text else [f"Task: `{task.key}`"]
    lines += await _merge_after(task, records=records)
    return "\n".join(lines)


async def _merge_after(task: Task, *, records: AppRecords) -> list[str]:
    """`Merge after #N` for each task `task` needs that has a pull (an empty list when it needs
    none, or none of them has one yet)."""
    links = LinkRecords(records)
    found: list[str] = []
    for key in task.needs:
        urls = [
            link.url
            for link in await links.for_owner(task.project, OwnerKind.TASK, key)
            if link.link_kind == "pull"
        ]
        ref = pull_ref(urls[0]) if urls else None
        if ref is not None:
            found.append(f"Merge after #{ref[1]}")
    return found


def _summary(dirty: str) -> str:
    """`git status --porcelain`'s lines, as a refusal's hint (the first few of them)."""
    lines = [line for line in dirty.splitlines() if line.strip()]
    return "\n".join(lines[:10])


def _last(output: str, lines: int = 200) -> str:
    """The end of a program's output: what a failure says, and what a gate is read by."""
    found = output.strip().splitlines()
    return "\n".join(found[-lines:])


def _tails(stdout: str, stderr: str, lines: int = 100) -> str:
    """The end of each of a gate's two streams (half the card's 200 lines each, so neither one
    pushes the other's tail out: a suite's summary is on stdout, a compiler's error on stderr)."""
    found = [
        *(_last(stdout, lines).splitlines() if stdout.strip() else []),
        *(_last(stderr, lines).splitlines() if stderr.strip() else []),
    ]
    return "\n".join(found[-2 * lines :])


async def _contains(shell: HostShell, path: str, commit: str) -> bool:
    """Whether the worktree at `path` already has `commit` in it (nothing to rebase onto)."""
    return await _succeeds(shell, ["-C", path, "merge-base", "--is-ancestor", commit, "HEAD"])


async def _rebase(shell: HostShell, path: str, onto: str, *, key: str) -> None:
    """Rebase the worktree on `onto`, or refuse: a conflict is the agent's to fix, so nothing is
    pushed and the files git left are what it fixes."""
    try:
        await shell.run(["git", "-C", path, "rebase", onto], within=GIT)
    except PluginFailed as failed:
        raise NotAllowed(
            f"{key!r} does not rebase onto {onto}: fix the conflict and push again",
            hint=failed.hint,
        ) from failed


async def _gate(
    shell: HostShell,
    gate: list[str],
    path: str,
    *,
    within: timedelta,
    key: str,
    limits: ResourceLimits | None = None,
    unit: str | None = None,
    cleanup: Sequence[str] | None = None,
    job: JobLike | None = None,
    job_provider: Callable[[], Awaitable[JobLike | None]] | None = None,
    on_invocation: Callable[[str], Awaitable[None]] | None = None,
    tmp_dir: str | None = None,
    env: Mapping[str, str] | None = None,
) -> ProcessResult:
    """Run the repo's gate in the worktree, and answer how it ended: a failing gate is an
    answer, not an error (its exit code and the end of its output are what the agent is told),
    and one that runs past its time or is not installed is NotAllowed with what happened.

    A capped run (27.12) is a transient scope named `unit`, which is what udl stops when the
    gate runs past its time (so the suite's own children go with it, rather than being left
    running on a host nobody is watching); `cleanup` runs after either kind of stop."""
    if gate:
        present = await shell.run(
            ["sh", "-c", 'command -v -- "$1"', "sh", gate[0]],
            cwd=path,
            within=timedelta(seconds=10),
            check=False,
        )
        if present.returncode != 0:
            raise ToolUnavailable(f"{gate[0]} is not installed")
    try:
        gate_env: dict[str, str] | None = None
        if env or tmp_dir:
            gate_env = dict(env or {})
            if tmp_dir:
                gate_env["TMPDIR"] = tmp_dir
        running: asyncio.Future[ProcessResult] = asyncio.ensure_future(
            shell.run(
                gate,
                cwd=path,
                env=gate_env,
                within=within,
                check=False,
                tail=True,
                limits=limits,
                unit=unit,
            )
        )
        watcher: asyncio.Task[None] | None = None
        if unit is not None and on_invocation is not None and await enforces(shell):
            watcher = asyncio.create_task(watch_invocation(shell, unit, on_invocation))
        try:
            return await running
        finally:
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
    except TimeoutError as slow:
        fresh = await job_provider() if job_provider is not None else job
        said = await _stopped_gate(shell, fresh, cleanup=cleanup, path=path)
        raise NotAllowed(
            f"the gate ran past the {within} it gets",
            hint=_said(
                _stopped_hint("timeout", ""),
                _said(
                    "Run it yourself, and fix what hangs, or raise [apps.orch] gate_minutes.",
                    said,
                ),
            ),
        ) from slow
    except ToolUnavailable as missing:
        raise NotAllowed(
            f"the gate is not installed here: {missing.message}",
            hint="Install it on the host that runs the gate.",
        ) from missing
    except PluginFailed as failed:
        # (An ssh that could not reach the host: the gate never ran.)
        raise NotAllowed(f"the gate did not run: {failed.message}", hint=failed.hint) from failed


STOP_GRACE: Final = timedelta(minutes=1)
"""How long stopping a gate's unit gets: it is one call, but a host under a suite's load is
slow to answer."""

CLEANUP_GRACE: Final = timedelta(minutes=5)
"""How long a repo's cleanup gets after a stopped gate (27.12): a container teardown, not a
suite."""


def over_cap(gate: ProcessResult, limits: ResourceLimits | None) -> ResourceLimits | None:
    """The cap a gate ended at, when the kernel stopped it there: SIGKILL (137, or -9 from a
    shell) on a run whose cap the host enforced, which udl did not stop itself (a timeout stops
    the unit and says so, 27.12). None: it ended on its own, or the cap was not enforced."""
    if (
        limits is None
        or gate.limits != "enforced"
        or gate.returncode not in (137, -9)
        or not gate.oom
    ):
        return None
    return limits


INVOCATION_WATCH_ATTEMPTS: Final = 120
"""How many times watching a unit's InvocationID asks before giving up (63.8)."""
INVOCATION_WATCH_MAX_DELAY: Final = 2.0
"""The longest pause between two InvocationID asks, in seconds (63.8)."""


async def watch_invocation(
    shell: HostShell, unit: str, on_invocation: Callable[[str], Awaitable[None]]
) -> None:
    """Ask for the unit's InvocationID for as long as the run lasts, until it answers.

    Backs off from 0.1 s to 2 s so a host without user systemd is not polled ten times a second,
    and gives up after `INVOCATION_WATCH_ATTEMPTS` (63.8)."""
    delay = 0.1
    for _ in range(INVOCATION_WATCH_ATTEMPTS):
        try:
            shown = await shell.run(
                [
                    "systemctl",
                    "--user",
                    "show",
                    "--property=InvocationID",
                    "--value",
                    scope_of(unit),
                ],
                within=timedelta(seconds=10),
                check=False,
            )
        except PluginFailed, ToolUnavailable, TimeoutError:
            pass
        else:
            invocation = (shown.stdout or "").strip()
            if invocation:
                await on_invocation(invocation)
                return
        await asyncio.sleep(delay)
        delay = min(delay * 2, INVOCATION_WATCH_MAX_DELAY)


async def _stopped_gate(
    shell: HostShell,
    job: JobLike | None,
    *,
    cleanup: Sequence[str] | None,
    path: str,
) -> str:
    """Stop the job's own unit (when the same invocation still runs) and run the repo's cleanup."""
    said = ""
    if job is not None:
        try:
            from udl.plugins.apps.orch import reaper

            if not await reaper.end_run(shell, job):
                if isinstance(shell, LocalShell) and not await shell.probe.there():
                    said = "the run was not ended: udl no longer holds its process group"
                else:
                    said = "the run was not ended: its unit is no longer the same"
        except (PluginFailed, ToolUnavailable, TimeoutError, NotAllowed) as failed:
            said = f"stopping it: {failed}"
    if cleanup is None:
        return said
    return _said(said, await _cleanup(shell, cleanup, path))


async def cleanup_worktree(shell: HostShell, cleanup: Sequence[str], path: str) -> str:
    """Run the repo's clean-up once in the worktree and answer the end of what it said."""
    return await _cleanup(shell, cleanup, path)


async def _cleanup(shell: HostShell, cleanup: Sequence[str], path: str) -> str:
    """Run the repo's cleanup argv in the worktree, and answer the end of what it said (a
    cleanup that fails is said, not raised: the gate's stop is what the agent is told)."""
    try:
        result = await shell.run(
            list(cleanup), cwd=path, within=CLEANUP_GRACE, check=False, tail=True
        )
    except (TimeoutError, PluginFailed, ToolUnavailable) as failed:
        return f"cleanup: {failed}"
    return _tails(result.stdout, result.stderr)


def _stopped_hint(reason: Literal["memory", "timeout"], said: str) -> str:
    """What a stopped gate's refusal says first: which stop it was (`stopped: memory`, or
    `stopped: timeout`), so an agent and a person read the same two words the result's field
    has — then what the gate, or the cleanup, said."""
    return _said(f"stopped: {reason}", said)


def _said(first: str, second: str) -> str:
    """Two things to say, the second only when it has something in it."""
    return f"{first}\n{second}" if second.strip() else first


async def _sha_of(shell: HostShell, path: str, ref: str) -> str:
    """The commit `ref` points at, or "" when there is no such ref (a branch not pushed yet)."""
    if not await _succeeds(shell, ["-C", path, "rev-parse", "--verify", f"{ref}^{{commit}}"]):
        return ""
    return await _git(shell, ["-C", path, "rev-parse", ref], within=GIT_QUIET)
