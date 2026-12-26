"""Which guards a push runs (62.4): pure planning, and the changed files it matches."""

# System Imports
import hashlib
import json
import re
from collections.abc import Awaitable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from glob import translate
from typing import Final, Literal, Protocol

# Local Imports
from udl.errors import UDLError
from udl.plugins.apps.orch.models import Guard
from udl.process import ProcessResult

__all__ = [
    "GuardPlan",
    "LeftOut",
    "PlacedGuard",
    "Step",
    "changed_files",
    "effective_run_in",
    "guard_fingerprint",
    "guards_of",
    "matches",
    "plan",
    "wait_time",
]

GuardSource = Literal["project", "repo"]


@dataclass(frozen=True)
class PlacedGuard:
    """A guard that applies, and where it came from."""

    name: str
    guard: Guard
    source: GuardSource


@dataclass(frozen=True)
class Step:
    """One step of a push plan: its number and the guards that run side by side."""

    number: int
    guards: tuple[PlacedGuard, ...]


@dataclass(frozen=True)
class LeftOut:
    """A guard that does not run, and why."""

    guard: PlacedGuard
    reason: str


@dataclass(frozen=True)
class GuardPlan:
    """What a push runs: steps in their order, and the guards left out with the reason."""

    steps: tuple[Step, ...]
    left_out: tuple[LeftOut, ...]


class _ProjectGuards(Protocol):
    @property
    def guards(self) -> Mapping[str, Guard]: ...

    @property
    def run_in(self) -> Literal["host", "container"] | None: ...

    @property
    def image(self) -> str | None: ...

    @property
    def containerfile(self) -> str | None: ...


class _RepoGuards(Protocol):
    @property
    def guards(self) -> Mapping[str, Guard | Literal["off"]]: ...

    @property
    def run_in(self) -> Literal["host", "container"] | None: ...

    @property
    def image(self) -> str | None: ...

    @property
    def containerfile(self) -> str | None: ...


class GitShell(Protocol):
    """The part of a host's shell this module needs: one command run to completion."""

    def run(
        self, argv: Sequence[str], *, within: timedelta | None = None
    ) -> Awaitable[ProcessResult]: ...


def guards_of(project: _ProjectGuards, repo: _RepoGuards) -> list[PlacedGuard]:
    """The project's guards, replaced by the repo's of the same name, without those switched
    off or disabled; each says whether it came from the project or the repo."""
    placed: dict[str, PlacedGuard] = {}
    for name, guard in project.guards.items():
        placed[name] = PlacedGuard(name=name, guard=guard, source="project")
    for name, value in repo.guards.items():
        if value == "off":
            placed.pop(name, None)
        else:
            placed[name] = PlacedGuard(name=name, guard=value, source="repo")
    return [one for one in placed.values() if one.guard.enabled]


def effective_containerfile(guard: Guard, project: _ProjectGuards, repo: _RepoGuards) -> str | None:
    """The Containerfile for `guard`: its own, else the repo's, else the project's."""
    if guard.containerfile is not None:
        return guard.containerfile
    for owner in (repo, project):
        value = getattr(owner, "containerfile", None)
        if value is not None:
            return value if isinstance(value, str) else None
    return None


def effective_run_in(
    guard: Guard, project: _ProjectGuards, repo: _RepoGuards
) -> tuple[Literal["host", "container"], str | None]:
    """Where `guard` runs and its image: its own value wins, then the repo's, then the project's,
    else the host."""
    if guard.run_in is not None:
        return guard.run_in, guard.image
    for owner in (repo, project):
        if owner.run_in is not None:
            return owner.run_in, owner.image
    return "host", None


def guard_fingerprint(guard: Guard, project: _ProjectGuards, repo: _RepoGuards) -> str:
    """A stable fingerprint of a guard as it runs: its own fields and the effective run_in,
    image, containerfile and network it takes from its repo or project."""
    run_in, image = effective_run_in(guard, project, repo)
    settings = guard.model_dump(mode="json", exclude={"title"})
    settings.update(
        {
            "run_in": run_in,
            "image": image,
            "containerfile": effective_containerfile(guard, project, repo),
            "network": guard.network,
        }
    )
    text = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def wait_time(
    steps: Iterable[tuple[int, int | None]], default_minutes: int, margin: timedelta
) -> timedelta:
    """How long a whole plan may take: each step's longest limit (its own or the default), plus
    the margin."""
    longest: dict[int, int] = {}
    for step, within in steps:
        longest[step] = max(longest.get(step, 0), within or default_minutes)
    return timedelta(minutes=sum(longest.values())) + margin


def matches(paths: Sequence[str], changed: Sequence[str]) -> bool:
    """Whether any changed file is covered by one of `paths` (git-like globs). Empty: none."""
    if not paths:
        return False
    return _matches(paths, changed)


def _matches(paths: Sequence[str], changed: Sequence[str]) -> bool:
    """Whether a changed file is one of `paths` or lies in a folder that is (as in a .gitignore:
    a pattern without a slash matches at any depth). No paths: always."""
    return not paths or any(_covers(pattern, file) for pattern in paths for file in changed)


def _covers(pattern: str, file: str) -> bool:
    folder_only = pattern.endswith("/")
    wanted = pattern.removeprefix("./").rstrip("/")
    if "/" not in wanted:
        wanted = f"**/{wanted}"
    regex = re.compile(
        translate(wanted.removeprefix("/"), recursive=True, include_hidden=True, seps="/")
    )
    parts = file.split("/")
    ends = range(1, len(parts) + (0 if folder_only else 1))
    return any(regex.match("/".join(parts[:end])) for end in ends)


def plan(guards: Iterable[PlacedGuard], changed: Iterable[str]) -> GuardPlan:
    """The push guards whose paths match a changed file (no paths: always), as steps in their
    order; the rest are kept in `left_out` with why."""
    changed_list = list(changed)
    steps: dict[int, list[PlacedGuard]] = {}
    left_out: list[LeftOut] = []
    for one in guards:
        if one.guard.on != "push":
            left_out.append(LeftOut(one, "only runs when asked for"))
            continue
        if not _matches(one.guard.paths, changed_list):
            left_out.append(LeftOut(one, "no file of its paths changed"))
            continue
        steps.setdefault(one.guard.step, []).append(one)
    return GuardPlan(
        steps=tuple(Step(number=number, guards=tuple(steps[number])) for number in sorted(steps)),
        left_out=tuple(left_out),
    )


_GIT: Final = timedelta(seconds=60)


async def changed_files(shell: GitShell, worktree: str, base: str) -> list[str]:
    """The files changed between `base`'s merge base with HEAD and HEAD, in a worktree: both
    names of a renamed file, and deleted files too."""
    done = await shell.run(
        [
            "git",
            "-C",
            worktree,
            "diff",
            "--name-status",
            "-z",
            "--end-of-options",
            f"{base}...HEAD",
            "--",
        ],
        within=_GIT,
    )
    if done.returncode != 0:
        raise UDLError(f"What changed since {base!r} could not be read")
    tokens = done.stdout.split("\0")
    found: list[str] = []
    seen: set[str] = set()
    at = 0
    while at < len(tokens) and tokens[at]:
        status = tokens[at]
        at += 1
        if at >= len(tokens):
            break
        if status.startswith(("R", "C")):
            if at + 1 >= len(tokens):
                break
            for path in (tokens[at], tokens[at + 1]):
                if path not in seen:
                    seen.add(path)
                    found.append(path)
            at += 2
        else:
            path = tokens[at]
            at += 1
            if path not in seen:
                seen.add(path)
                found.append(path)
    return found
