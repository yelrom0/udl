"""
--------------------
- test_conftest.py -
--------------------

What tests/conftest.py does for every test. No git hook variable reaches a test: a hook exports
GIT_DIR, GIT_INDEX_FILE and the rest for the repo it runs in, and `make check` runs under the
pre-commit hook; on 23 Nov 28.6's end-to-end test ran `git init --bare` and `git add` with the plain
`subprocess`, and turned the repo bare and wiped a worktree's index. And a leak fails in the module
that made it: an unclosed socket or pipe left in a reference cycle is found when garbage is
collected, which on a busy worker was often inside a later, unrelated test (Q-22). And where
UDL_REQUIRE_SLOT is set (the build agents' service, on jeff-wiggle), a whole suite runs only in one
of rule 9's full-suite slots: one run by hand beside the others' made a fourth on 28 Nov. And the
pytest-xdist workers of a run share its database servers (Q-25): the run is the controller's, and
the controller clears it up as it ends. And Hypothesis never times a test: a loaded machine's
slowness is not what any of them checks. And `$HOME` is the temporary home, as the XDG dirs are: on
30 Nov a test's real local shell wrote `$HOME/.config/opencode/opencode.json` over the person's own
OpenCode config, which stopped every build agent. Only the smoke tests (`network`) keep the real
home, since the harnesses they run read their sign-ins from it. And a test's temporary folders,
and its child processes', are the run's own (`TMPDIR`), which pytest prunes: on 30 Nov 146,049
folders left by test_hosts.py's strategy had filled most of /tmp's inodes.
"""

# System Imports
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Final

# Package Imports
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

# Local Imports
from udl.hosts.shell import REPO_VARIABLES

ROOT = Path(__file__).resolve().parents[3]
"""The repo, where a child pytest finds tests/conftest.py."""
STARTED_HOME: Final = Path(os.environ["HOME"])
SERVICE_ENV: Final = {
    name: value for name, value in os.environ.items() if name.startswith("UDL_SERVICE_")
}
"""A guard container's helper service addresses: the isolated fixture clears `UDL_*`, so a child
pytest started by a test here gets them back."""
"""The `$HOME` the run started with, read as this module is collected: before any fixture runs."""
PROBE = "tests/unit/support/test_conftest.py::test_no_hook_variable_reaches_a_test"
"""The test that says no hook variable is in its environment."""
LEAKS = "tests/unit/support/probes/leaks.py"
"""A module whose test leaves an open socket for a collection to find."""
CLEAN = "tests/unit/support/probes/clean.py"
"""A module that leaks nothing, run after it."""
SHARED_RUN = "tests/unit/support/probes/shared_run.py"
"""A test each worker runs, saying which run it is in."""
SMOKE_HOME = "tests/smoke/test_home.py"
"""A smoke test, marked `network` by tests/conftest.py as it is collected, that checks the home."""
LEAVES_TEMP = "tests/unit/support/probes/leaves_temp.py"
"""A test that makes temporary folders, itself and in a child process, and leaves them."""
RETAINS_TEMP = "tests/unit/support/probes/retains_temp.py"
"""A passed test and a failed test, each with its own temporary folder."""
SLOW = "tests/unit/support/probes/slow.py"
"""Tests that stand still, for the watchdog that names a slow test and its asyncio tasks."""
MONGO_SHARED = "tests/unit/support/probes/mongo_shared.py"
"""A probe that uses the shared MongoDB database and changes its shape, run in one worker."""
MONGO_FAILED = "tests/unit/support/probes/mongo_failed.py"
"""A probe whose MongoDB test fails after writing a document, then checks the next test is empty."""


def child_pytest(
    *args: str, env: dict[str, str] | None = None, coverage_in: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the repo's pytest on `args` in a child process, as a run of the suite has it.

    With `coverage_in`, it runs with coverage, as `make check` does (its report and its floor left
    out), and keeps its data there: in the repo's own `.coverage` it would erase and combine the
    data of the run it is part of."""
    flags = ["--cov", "--cov-report=", "--cov-fail-under=0"] if coverage_in else ["--no-cov"]
    if env is not None:
        env = {**SERVICE_ENV, **env}
    if coverage_in is not None:
        env = {
            **(os.environ if env is None else env),
            "COVERAGE_FILE": str(coverage_in / ".coverage"),
        }
    return subprocess.run(  # noqa: S603 - (this Python, running the repo's own tests)
        [sys.executable, "-m", "pytest", *args, "-q", "-p", "no:cacheprovider", *flags],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_no_hook_variable_reaches_a_test() -> None:
    """(On its own this passes wherever pytest runs without a hook variable; the test below runs it
    with them set, so it says something everywhere.)"""
    assert not REPO_VARIABLES & os.environ.keys()


def test_no_test_reaches_the_person_s_own_home() -> None:
    """(`$HOME`, and so `~` and `Path.home()`, and a shell's `$HOME`, are the temporary home: a path
    a host shell builds from `$HOME` can never reach the person's own files.)"""
    said = subprocess.run(
        ["/bin/sh", "-c", 'printf %s "$HOME"'], capture_output=True, text=True, check=True
    )

    assert Path.home() != STARTED_HOME
    assert Path(said.stdout) == Path.home()


@pytest.mark.parametrize("case", ["one"], ids=["network"])
def test_only_the_marker_keeps_the_real_home(case: str) -> None:
    """(A test whose id, module or class is called `network` is not a smoke test: only the marker
    keeps the real home.)"""
    assert case == "one"
    assert Path.home() != STARTED_HOME


@pytest.mark.network
def test_a_smoke_test_keeps_the_person_s_own_home() -> None:
    """(A smoke test runs the real harnesses, which read their sign-ins from the real home.)"""
    assert Path.home() == STARTED_HOME


def test_a_test_marked_as_it_is_collected_keeps_the_real_home_too() -> None:
    """(tests/conftest.py marks tests/smoke's tests `network` with `add_marker`, which keeps a
    `MarkDecorator` among a test's keywords rather than a `Mark`: that one keeps the home too.)"""
    done = child_pytest(SMOKE_HOME, "-m", "network")

    assert done.returncode == 0, done.stdout + done.stderr


def test_a_suite_run_under_a_git_hook_gives_no_test_its_variables(tmp_path: Path) -> None:
    """(A child pytest started as the pre-commit hook would start it, with GIT_DIR and
    GIT_INDEX_FILE set, runs the probe above: it passes only because tests/conftest.py dropped
    them, so this fails on any machine if that goes.)"""
    hook = {
        "GIT_DIR": str(tmp_path / ".git"),
        "GIT_INDEX_FILE": str(tmp_path / ".git" / "index"),
    }
    done = child_pytest(PROBE, env={**os.environ, **hook})

    assert done.returncode == 0, done.stdout + done.stderr


def test_a_leak_fails_in_the_module_that_made_it() -> None:
    """(The probe's socket is freed only by a collection: the one tests/conftest.py makes as the
    module ends fails the leaking module's test, and the clean module after it passes.)"""
    done = child_pytest(LEAKS, CLEAN, "-rA")

    out = done.stdout + done.stderr
    assert "ERROR at teardown of test_a_socket_is_left_open" in out, out
    assert "ResourceWarning: unclosed <socket.socket" in out, out
    assert f"PASSED {CLEAN}::test_nothing_is_left_open" in out, out
    # (The leaking test's own call passed: it is its teardown, as its module ends, that errors.)
    assert "2 passed, 1 error" in out, out


def without_slots(**names: str) -> dict[str, str]:
    """This run's environment without the slot's two variables (an agent's run has both), and
    `names`."""
    kept = {k: v for k, v in os.environ.items() if k not in {"UDL_REQUIRE_SLOT", "WAIT_SLOT_HELD"}}
    return {**kept, **names}


def test_a_whole_suite_run_outside_a_slot_is_refused_where_one_is_required(tmp_path: Path) -> None:
    """(An agent's `make check` by hand, or a bare `agent-push`, runs pytest with coverage and no
    slot: it stops before any test, saying how to run it.)"""
    done = child_pytest(CLEAN, env=without_slots(UDL_REQUIRE_SLOT="1"), coverage_in=tmp_path)

    out = done.stdout + done.stderr
    assert done.returncode == pytest.ExitCode.USAGE_ERROR, out
    assert "wait-slot" in out, out
    assert "passed" not in out, out


@pytest.mark.parametrize(
    ("names", "cov"),
    [
        ({"UDL_REQUIRE_SLOT": "1", "WAIT_SLOT_HELD": "slot0"}, True),
        ({"UDL_REQUIRE_SLOT": "1"}, False),
        ({}, True),
        ({"UDL_REQUIRE_SLOT": "0"}, True),
    ],
    ids=[
        "in-a-slot",
        "a-few-files-without-coverage",
        "where-no-slot-is-required",
        "where-it-is-turned-off",
    ],
)
def test_a_run_in_a_slot_a_targeted_run_and_a_run_elsewhere_go_ahead(
    names: dict[str, str], cov: bool, tmp_path: Path
) -> None:
    """(Through `wait-slot`, a quick run of a few files, and CI or a person's own run all go on; so
    does a machine whose UDL_REQUIRE_SLOT is anything but `1`.)"""
    done = child_pytest(CLEAN, env=without_slots(**names), coverage_in=tmp_path if cov else None)

    assert done.returncode == 0, done.stdout + done.stderr
    # (A run with coverage keeps its data where it was told, never in the repo's own `.coverage`.)
    assert (tmp_path / ".coverage").exists() == cov


def test_the_workers_of_a_run_are_in_their_controller_s_run(tmp_path: Path) -> None:
    """(Two workers each run the probe: both say the same run, owned by neither of them, so a
    server one of them starts is labelled with the controller's pid and found by the other; and
    the run's directory is gone once the controller has ended.)"""
    said = tmp_path / "said"
    done = child_pytest(
        SHARED_RUN, "-n", "2", "--dist", "each", env={**os.environ, "PROBE_SAID": str(said)}
    )

    assert done.returncode == 0, done.stdout + done.stderr
    lines = [line.split() for line in said.read_text().splitlines()]
    workers = {worker for worker, _, _ in lines}
    [owner] = {owner for _, owner, _ in lines}
    [directory] = {directory for _, _, directory in lines}
    assert len(workers) == 2
    assert owner not in workers
    assert not Path(directory).exists()


def _slowly(drawn: int) -> int:
    """A draw as slow as one on a machine that swaps (29 Nov: 1.1 s for a chain's)."""
    time.sleep(0.6)
    return drawn


@settings(max_examples=2)
@given(st.integers().map(_slowly))
def test_hypothesis_never_holds_the_machine_s_speed_against_a_test(drawn: int) -> None:
    """(Hypothesis times each draw and each example by the clock, and on 29 Nov a docs-only
    commit's gate failed `test_chains_written_and_read_back_are_the_same` because one draw took
    1.1 s while the machine swapped. So the settings every test starts from time neither: this
    one's draws are too slow for the health check, and its body is well past the deadline (200 ms,
    and Hypothesis's 250 ms of slack while it generates).)"""
    time.sleep(0.4)
    assert isinstance(drawn, int)


def test_a_test_s_temporary_folders_stay_in_the_run_s_own_folder(tmp_path: Path) -> None:
    """(30 Nov: test_hosts.py's folder strategy made a `mkdtemp` folder for every example and never
    removed one, and 146,049 of them filled most of /tmp's inodes. A test's temporary folders,
    and its child processes' through `TMPDIR`, are in its own folder, which goes when it ends
    (63.9): none is left in the shared one or in the run's folder.)"""
    shared = tmp_path / "shared"
    shared.mkdir()

    done = child_pytest(LEAVES_TEMP, env={**os.environ, "TMPDIR": str(shared)})

    assert done.returncode == 0, done.stdout + done.stderr
    left = sorted(one.name for one in shared.iterdir() if one.name.startswith("udl-probe-left-"))
    assert left == [], f"left in the shared temporary folder: {left}"
    kept = sorted(one.relative_to(shared).as_posix() for one in shared.rglob("udl-probe-left-*"))
    assert kept == [], f"a passed test's folder stayed: {kept}"


def test_a_passed_test_s_folder_goes_and_a_failed_one_s_stays(tmp_path: Path) -> None:
    """(63.9: a passed test's folder is removed when it ends; a failed test's stays to be read.)"""
    said = tmp_path / "said"
    done = child_pytest(RETAINS_TEMP, env={**os.environ, "PROBE_SAID": str(said)})

    assert done.returncode != 0, done.stdout + done.stderr
    passed = Path(f"{said}-passed").read_text()
    failed = Path(f"{said}-failed").read_text()
    assert not Path(passed).exists(), f"a passed test's folder stayed: {passed}"
    assert Path(failed).exists(), f"a failed test's folder is gone: {failed}"
    assert (Path(failed) / "work.txt").read_text() == "the work"


def test_a_test_s_home_and_tmpdir_are_in_its_own_folder(tmp_path: Path) -> None:
    """(63.9: a test's home and TMPDIR are in a folder of their own from tmp_path_factory, not
    inside tmp_path, so a test that makes tmp_path/'home' itself does not collide.)"""
    temp = Path(os.environ["TMPDIR"])
    assert not temp.is_relative_to(tmp_path)
    assert temp.parent == Path.home().parent
    assert temp.exists()
    assert Path.home().exists()


def test_a_slow_test_names_itself_and_its_asyncio_tasks_on_stderr() -> None:
    """(23.17: GitHub's checks sometimes stand still for minutes, and faulthandler's stack had no
    test name. A test past the limit writes its node id, how long it has run, and every asyncio
    task of its loop with its stack to the real stderr, again every interval until it ends.)"""
    env = {
        **os.environ,
        "PYTEST_SLOW_TEST_AFTER": "0.15",
        "PYTEST_SLOW_TEST_EVERY": "0.2",
        "PROBE_SLEEP": "0.75",
    }
    done = child_pytest(f"{SLOW}::test_an_async_test_that_stands_still", env=env)

    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stderr.count("slow test") >= 2, done.stderr
    assert f"{SLOW}::test_an_async_test_that_stands_still" in done.stderr
    assert "standstill-task" in done.stderr
    assert "_forever" in done.stderr


def test_a_slow_test_is_named_under_xdist_too() -> None:
    """(A worker's real stderr is what CI sees; its pytest capture is not.)"""
    env = {
        **os.environ,
        "PYTEST_SLOW_TEST_AFTER": "0.15",
        "PYTEST_SLOW_TEST_EVERY": "0.2",
        "PROBE_SLEEP": "0.75",
    }
    done = child_pytest(f"{SLOW}::test_an_async_test_that_stands_still", "-n", "2", env=env)

    assert done.returncode == 0, done.stdout + done.stderr
    assert f"{SLOW}::test_an_async_test_that_stands_still" in done.stderr
    assert "standstill-task" in done.stderr
    assert "_forever" in done.stderr


def test_a_quick_test_writes_nothing_for_the_watchdog() -> None:
    env = {
        **os.environ,
        "PYTEST_SLOW_TEST_AFTER": "5",
        "PYTEST_SLOW_TEST_EVERY": "0.1",
        "PROBE_SLEEP": "0",
    }
    done = child_pytest(
        f"{SLOW}::test_a_quick_test",
        f"{SLOW}::test_a_sync_test_that_stands_still",
        env=env,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert "slow test" not in done.stderr
    assert f"{SLOW}::test_a_quick_test" not in done.stderr


def test_a_slow_test_keeps_naming_itself_when_collecting_tasks_raises() -> None:
    """(23.17: an object in gc.get_objects can raise; the watchdog writes the test's name
    first, then what collecting raised in one line, and keeps reporting each interval.)"""
    env = {
        **os.environ,
        "PYTEST_SLOW_TEST_AFTER": "0.15",
        "PYTEST_SLOW_TEST_EVERY": "0.2",
        "PROBE_SLEEP": "0.75",
    }
    done = child_pytest(f"{SLOW}::test_a_slow_test_when_collecting_tasks_raises", env=env)

    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stderr.count("slow test") >= 2, done.stderr
    assert f"{SLOW}::test_a_slow_test_when_collecting_tasks_raises" in done.stderr
    assert "RuntimeError" in done.stderr
    assert done.stderr.index("=== slow test") < done.stderr.index("RuntimeError")


def test_the_mongodb_tests_share_one_database_emptied_after_each(tmp_path: Path) -> None:
    """(Every MongoDB test in a worker uses the same database, emptied after each test; a test
    that adds a collection or drops an index gets a fresh one, and a direct `mongodb_url` still
    gets a new database every time.)"""
    said = tmp_path / "mongo"
    done = child_pytest(MONGO_SHARED, env={**os.environ, "PROBE_SAID": str(said)})

    assert done.returncode == 0, done.stdout + done.stderr
    assert "8 passed" in done.stdout, done.stdout + done.stderr


def test_a_failed_mongodb_use_is_cleaned_up_too(tmp_path: Path) -> None:
    """(A MongoDB test that fails after writing a document leaves the next test in the worker an
    empty database.)"""
    said = tmp_path / "mongo"
    done = child_pytest(MONGO_FAILED, "-rA", env={**os.environ, "PROBE_SAID": str(said)})

    out = done.stdout + done.stderr
    assert "FAILED " + MONGO_FAILED + "::test_a_failed_use_leaves_a_document" in out, out
    assert "1 failed, 1 passed" in out, out
