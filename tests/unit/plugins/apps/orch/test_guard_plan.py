"""Which guards a push runs (62.4 step 3): pure planning and changed-file matching."""

# System Imports
from collections.abc import Sequence
from datetime import timedelta
from typing import Literal

# Package Imports
import pytest

# Local Imports
from udl.errors import UDLError
from udl.plugins.apps.orch.guard_plan import (
    PlacedGuard,
    changed_files,
    guards_of,
    plan,
    wait_time,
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
    def __init__(self, stdout: str, returncode: int = 0) -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.calls: list[list[str]] = []

    async def run(self, argv: Sequence[str], *, within: timedelta | None = None) -> ProcessResult:
        del within
        self.calls.append(list(argv))
        return ProcessResult(returncode=self.returncode, stdout=self.stdout, stderr="")


async def test_changed_files_takes_both_names_of_a_rename_and_a_deleted_file() -> None:
    shell = FakeShell("M\0src/a.py\0R100\0old.py\0new.py\0D\0gone.txt\0")
    found = await changed_files(shell, "/work/t", "origin/other")
    assert found == ["src/a.py", "old.py", "new.py", "gone.txt"]
    assert shell.calls[0][:5] == ["git", "-C", "/work/t", "diff", "--name-status"]
    assert shell.calls[0][-2] == "origin/other...HEAD"


@pytest.mark.parametrize(
    ("paths", "changed", "runs"),
    [
        pytest.param(["src"], ["src/a.py"], True, id="a folder without a slash"),
        pytest.param(["web/src"], ["web/src/x/a.ts"], True, id="a deeper folder"),
        pytest.param(["docs/"], ["web/docs/a.md"], True, id="a folder anywhere"),
        pytest.param(["docs/"], ["docs"], False, id="a file is no folder"),
        pytest.param(["/docs/"], ["web/docs/a.md"], False, id="only from the root"),
        pytest.param(["/docs/"], ["docs/a.md"], True, id="from the root"),
        pytest.param(["./src/*.py"], ["src/a.py"], True, id="dot slash"),
        pytest.param(["src/**"], ["src/.hidden/a"], True, id="hidden files count"),
        pytest.param(["**/x.py"], ["x.py"], True, id="any depth, also none"),
        pytest.param(["src/*.py"], ["src/sub/a.py"], False, id="a star stays in its folder"),
        pytest.param(["[ab].py"], ["a.py"], True, id="a set"),
        pytest.param(["[!ab].py"], ["a.py"], False, id="not in a set"),
        pytest.param(["[z-a].py"], ["a.py"], False, id="a range the wrong way round"),
        pytest.param(["a[]b"], ["a[]b"], True, id="an open bracket"),
        pytest.param(["*.py"], ["a.py\n"], False, id="a new line in a name"),
        pytest.param(["*.py"], ["A.PY"], False, id="upper case is another name"),
        pytest.param(["*.md", "src"], ["src/a.py"], True, id="one of several"),
        pytest.param(["src"], [], False, id="nothing changed"),
    ],
)
def test_paths_match_as_in_a_gitignore(paths: list[str], changed: list[str], runs: bool) -> None:
    guard = PlacedGuard("g", Guard(command=["true"], paths=paths), "repo")
    assert bool(plan([guard], changed).steps) is runs


async def test_a_diff_that_fails_is_an_error_and_never_nothing_changed() -> None:
    # (FakeShell takes a `returncode` from now on.)
    shell = FakeShell("", returncode=128)
    with pytest.raises(UDLError, match="changed"):
        await changed_files(shell, "/work/t", "origin/gone")


async def test_the_base_is_never_read_as_an_option() -> None:
    shell = FakeShell("")
    await changed_files(shell, "/work/t", "--output=x")
    argv = shell.calls[0]
    assert argv.index("--end-of-options") < argv.index("--output=x...HEAD")
    assert argv[-1] == "--"


def test_wait_time_adds_each_steps_longest_guard_and_the_margin() -> None:
    margin = timedelta(minutes=10)
    steps = [(1, 60), (1, 5), (2, None), (3, 20)]
    # step 1: 60, step 2: default 30, step 3: 20; plus 10 margin = 120
    assert wait_time(steps, 30, margin) == timedelta(minutes=120)


def test_the_fingerprint_of_a_guard_includes_the_defaults_it_takes_from_its_project() -> None:
    from udl.plugins.apps.orch.guard_plan import guard_fingerprint

    guard = a_guard(["true"])
    project = Project(name="p", title="P")
    repo = a_repo()
    host = guard_fingerprint(guard, project, repo)
    assert host == guard_fingerprint(guard, project.model_copy(update={"title": "Other"}), repo)
    one = project.model_copy(update={"run_in": "container", "image": "one:latest"})
    two = project.model_copy(update={"run_in": "container", "image": "two:latest"})
    other_file = project.model_copy(update={"run_in": "container", "containerfile": "C"})
    assert (
        len({host, guard_fingerprint(guard, one, repo), guard_fingerprint(guard, two, repo)}) == 3
    )
    assert guard_fingerprint(guard, other_file, repo) != guard_fingerprint(guard, one, repo)
    closed = guard.model_copy(update={"network": "none"})
    assert guard_fingerprint(closed, project, repo) != host
