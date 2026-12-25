"""Which guards a push runs (62.4 step 3): pure planning and changed-file matching."""

# System Imports
from collections.abc import Sequence
from datetime import timedelta
from typing import Literal

# Package Imports
import pytest

# Local Imports
from udl.plugins.apps.orch.guard_plan import (
    PlacedGuard,
    changed_files,
    guards_of,
    plan,
)
from udl.plugins.apps.orch.models import Guard, Project, Repo
from udl.process import ProcessResult


def a_guard(command: list[str] | None = None, **values: object) -> Guard:
    return Guard.model_validate({"command": command or ["true"], **values})


def _from_values(values: dict[str, object]) -> Guard:
    data: dict[str, object] = dict(values)
    data.setdefault("command", ["true"])
    return Guard.model_validate(data)


def a_repo(**guards: dict[str, object] | str) -> Repo:
    built: dict[str, Guard | Literal["off"]] = {}
    for name, value in guards.items():
        built[name] = _from_values(value) if isinstance(value, dict) else "off"
    return Repo(project="p", name="r", github="a/b", account="github:work", guards=built)


def test_guards_of_replaces_project_guards_by_repo_ones() -> None:
    project = Project(
        name="p",
        title="P",
        guards={
            "format": a_guard(["ruff", "format"], step=1),
            "lint": a_guard(["ruff", "check"], step=2),
        },
    )
    repo = a_repo(lint={"command": ["make", "lint"], "step": 3}, types={"command": ["pyright"]})
    found = guards_of(project, repo)
    assert [one.name for one in found] == ["format", "lint", "types"]
    by_name = {one.name: one for one in found}
    assert by_name["format"].source == "project"
    assert by_name["lint"].source == "repo"
    assert by_name["lint"].guard.command == ["make", "lint"]
    assert by_name["types"].source == "repo"


def test_guards_of_leaves_out_off_and_disabled_ones() -> None:
    project = Project(
        name="p",
        title="P",
        guards={"format": a_guard(["true"]), "lint": a_guard(["true"])},
    )
    repo = a_repo(format="off", extra={"command": ["true"], "enabled": False})
    found = guards_of(project, repo)
    assert [(one.name, one.source) for one in found] == [("lint", "project")]


def test_plan_puts_guards_in_steps_in_order() -> None:
    guards = [
        PlacedGuard("format", a_guard(["true"], step=1), "repo"),
        PlacedGuard("test", a_guard(["true"], step=3), "repo"),
        PlacedGuard("lint", a_guard(["true"], step=2), "project"),
        PlacedGuard("types", a_guard(["true"], step=2), "project"),
    ]
    found = plan(guards, ["src/a.py"])
    assert [step.number for step in found.steps] == [1, 2, 3]
    assert [one.name for one in found.steps[1].guards] == ["lint", "types"]
    assert found.left_out == ()


@pytest.mark.parametrize(
    ("paths", "changed", "matches"),
    [
        ([], ["anything"], True),
        (["src/*.py"], ["src/a.py"], True),
        (["src/*.py"], ["src/sub/a.py"], False),
        (["src/**"], ["src/a/b.py"], True),
        (["src/**/*.py"], ["src/a.py"], True),
        (["src/**/*.py"], ["src/x/y/a.py"], True),
        (["*.md"], ["docs/readme.md"], True),
        (["docs/"], ["docs/a/b.txt"], True),
        (["docs/"], ["src/a.txt"], False),
    ],
)
def test_plan_matches_git_like_paths(paths: list[str], changed: list[str], matches: bool) -> None:
    guard = PlacedGuard("g", a_guard(["true"], paths=paths), "repo")
    found = plan([guard], changed)
    if matches:
        assert found.steps
        assert [one.name for one in found.steps[0].guards] == ["g"]
        assert found.left_out == ()
    else:
        assert found.steps == ()
        assert len(found.left_out) == 1
        assert found.left_out[0].reason == "no file of its paths changed"


def test_plan_keeps_request_guards_out() -> None:
    guard = PlacedGuard("unit", a_guard(["true"], on="request"), "repo")
    found = plan([guard], ["src/a.py"])
    assert found.steps == ()
    assert len(found.left_out) == 1
    assert found.left_out[0].guard.name == "unit"


class FakeShell:
    def __init__(self, stdout: str) -> None:
        self.stdout = stdout
        self.calls: list[list[str]] = []

    async def run(self, argv: Sequence[str], *, within: timedelta | None = None) -> ProcessResult:
        del within
        self.calls.append(list(argv))
        return ProcessResult(returncode=0, stdout=self.stdout, stderr="")


async def test_changed_files_takes_both_names_of_a_rename_and_a_deleted_file() -> None:
    shell = FakeShell("M\0src/a.py\0R100\0old.py\0new.py\0D\0gone.txt\0")
    found = await changed_files(shell, "/work/t", "origin/other")
    assert found == ["src/a.py", "old.py", "new.py", "gone.txt"]
    assert shell.calls[0][:5] == ["git", "-C", "/work/t", "diff", "--name-status"]
    assert shell.calls[0][-1] == "origin/other...HEAD"
