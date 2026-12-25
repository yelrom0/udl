"""Which guards a push runs (62.4): pure planning, and the changed files it matches."""

# System Imports
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Final, Literal, Protocol

from udl.plugins.apps.orch.models import Guard

# Local Imports
from udl.process import ProcessResult

__all__ = [
    "GuardPlan",
    "LeftOut",
    "PlacedGuard",
    "Step",
    "changed_files",
    "guards_of",
    "plan",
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


class _RepoGuards(Protocol):
    @property
    def guards(self) -> Mapping[str, Guard | Literal["off"]]: ...


class GitShell(Protocol):
    """The part of a host's shell this module needs: one command run to completion."""

    async def run(
        self, argv: Sequence[str], *, within: timedelta | None = None
    ) -> ProcessResult: ...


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


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """A git-like glob as a full-match regex (`**` crosses folders, `*` does not, a folder's
    trailing `/` means everything under it; a pattern with no `/` matches a file's name)."""
    pattern = pattern.removeprefix("./")
    if pattern.endswith("/"):
        pattern += "**"
    anywhere = "/" not in pattern
    if pattern.startswith("/"):
        pattern = pattern[1:]
    out: list[str] = []
    at = 0
    while at < len(pattern):
        char = pattern[at]
        if char == "*":
            if pattern.startswith("**", at):
                at += 2
                if at < len(pattern) and pattern[at] == "/":
                    at += 1
                    out.append("(?:.*/)?")
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[":
            end = pattern.find("]", at + 1)
            if end == -1:
                out.append(re.escape(char))
            else:
                body = pattern[at + 1 : end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"[{body}]")
                at = end + 1
                continue
        else:
            out.append(re.escape(char))
        at += 1
    prefix = "(?:.*/)?" if anywhere else ""
    return re.compile(f"{prefix}{''.join(out)}$")


def _matches(paths: Sequence[str], changed: Sequence[str]) -> bool:
    if not paths:
        return True
    patterns = [_glob_regex(pattern) for pattern in paths]
    return any(pattern.match(file) for pattern in patterns for file in changed)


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
        ["git", "-C", worktree, "diff", "--name-status", "-z", f"{base}...HEAD"],
        within=_GIT,
    )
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
