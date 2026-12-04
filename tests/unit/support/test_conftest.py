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


def child_pytest(
    *args: str, env: dict[str, str] | None = None, coverage_in: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the repo's pytest on `args` in a child process, as a run of the suite has it.

    With `coverage_in`, it runs with coverage, as `make check` does (its report and its floor left
    out), and keeps its data there: in the repo's own `.coverage` it would erase and combine the
    data of the run it is part of."""
    flags = ["--cov", "--cov-report=", "--cov-fail-under=0"] if coverage_in else ["--no-cov"]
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


LEAKS_TRACE = "tests/unit/support/probes/leaks_trace.py"
"""A module whose test leaves an open socket, with the fixture `test_fetch.py` has."""
LEAKS_PLAIN = "tests/unit/support/probes/leaks_plain.py"
"""The same leak, with no fixture."""


def test_a_leaked_socket_names_its_opener_under_the_fixture() -> None:
    """(fetch-leak-trace: the fixture `test_fetch.py` has — tracemalloc, and a look for unclosed
    sockets as the module ends — reports where a leaked socket was allocated and the asyncio call
    graph that opened it, so the next CI failure says where it was opened. The child still fails:
    the fixture reports the socket without keeping it alive, so the collector finds it too. The
    socket is opened in a TaskGroup child task, as anyio's connect is: the udl caller awaits the
    group in the parent task, so only the call graph's "Awaited by" chain names it.)"""
    done = child_pytest("--log-cli-level=WARNING", LEAKS_TRACE)

    out = done.stdout + done.stderr
    assert done.returncode == pytest.ExitCode.TESTS_FAILED, out
    assert "ERROR at teardown of test_a_socket_is_left_open" in out, out
    assert "ResourceWarning: unclosed <socket.socket" in out, out
    assert "UNCLOSED SOCKET" in out, out
    assert "socket.socket()" in out, out
    # (The udl caller: the parent coroutine that awaits the group while the socket is opened in a
    # child task. It is not on the allocation stack at any depth — the allocation is the child's —
    # so only the asyncio call graph's "Awaited by" chain names it.)
    assert "Awaited by" in out, out
    assert "in async _open" in out, out


def test_a_leaked_socket_names_nothing_without_the_fixture() -> None:
    """(Without the fixture nothing says where it was opened: the fixture is what makes the
    difference.)"""
    done = child_pytest(LEAKS_PLAIN)

    out = done.stdout + done.stderr
    assert done.returncode == pytest.ExitCode.TESTS_FAILED, out
    assert "ERROR at teardown of test_a_socket_is_left_open" in out, out
    assert "ResourceWarning: unclosed <socket.socket" in out, out
    assert "UNCLOSED SOCKET" not in out


def test_the_trace_report_drops_the_test_runner_s_frames() -> None:
    """(12.6-leak-deeper-trace: a real leak's stack is full of asyncio/pluggy/_pytest frames, and
    the udl caller sits far back among them. The report drops that noise so the udl frames show;
    the library frames that name the connect — anyio, pytest_asyncio — are kept.)"""
    import tracemalloc

    from support import trace_sockets

    frames = [
        tracemalloc.Frame(("/x/_pytest/python.py", 10)),
        tracemalloc.Frame(("/x/pluggy/_hooks.py", 20)),
        tracemalloc.Frame(("/x/asyncio/tasks.py", 30)),
        tracemalloc.Frame(("/x/pytest_asyncio/plugin.py", 35)),
        tracemalloc.Frame(("/x/anyio/_sockets.py", 36)),
        tracemalloc.Frame(("/udl/fetch/ladder.py", 40)),
        tracemalloc.Frame(("tests/support/probes/leaks_trace.py", 50)),
    ]

    said = trace_sockets.frames_text(frames)

    assert "/_pytest/python.py" not in said
    assert "/pluggy/_hooks.py" not in said
    assert "/asyncio/tasks.py" not in said
    # (Kept: pytest_asyncio's path is not /asyncio/, and anyio names the connect.)
    assert "pytest_asyncio/plugin.py" in said
    assert "anyio/_sockets.py" in said
    assert "udl/fetch/ladder.py" in said
    assert "leaks_trace.py" in said


def test_a_stale_graph_is_dropped_before_a_new_one_is_recorded() -> None:
    """(12.6-leak-deeper-trace: `graphs` is keyed by `id()`, which a freed socket's successor
    can reuse. A socket created outside a task has no graph, so without the pop the old entry
    would name the wrong opener. `record` runs outside a loop here, so the new graph fails —
    the stale one must still be gone.)"""
    from support import trace_sockets

    class _Fake:
        pass

    fake = _Fake()
    trace_sockets.graphs[id(fake)] = "stale graph"
    trace_sockets.active = True
    try:
        trace_sockets.record("socket.__new__", (fake,))
    finally:
        trace_sockets.active = False
    assert id(fake) not in trace_sockets.graphs


def test_a_test_s_temporary_folders_stay_in_the_run_s_own_folder(tmp_path: Path) -> None:
    """(30 Nov: test_hosts.py's folder strategy made a `mkdtemp` folder for every example and never
    removed one, and 146,049 of them filled most of /tmp's inodes. A test's temporary folders,
    and its child processes' through `TMPDIR`, are under the run's own temporary folder, which
    pytest prunes to its last few runs, and none is left in the shared one.)"""
    shared = tmp_path / "shared"
    shared.mkdir()

    done = child_pytest(LEAVES_TEMP, env={**os.environ, "TMPDIR": str(shared)})

    assert done.returncode == 0, done.stdout + done.stderr
    left = sorted(one.name for one in shared.iterdir() if one.name.startswith("udl-probe-left-"))
    assert left == [], f"left in the shared temporary folder: {left}"
    # (Under a run's numbered folder, `pytest-of-<user>/pytest-<N>`, which is what pytest prunes:
    # a fixed folder beside it would never be cleared.)
    kept = sorted(
        one.relative_to(shared).as_posix()
        for one in shared.glob("pytest-of-*/pytest-[0-9]*/**/udl-probe-left-*")
    )
    assert len(kept) == 2, f"both are in the run's numbered folder, which pytest prunes: {kept}"
