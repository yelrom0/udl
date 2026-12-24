"""
-----------------
- test_ports.py -
-----------------

`tests/support/ports.py`: a free port for a test server is picked below the kernel's own range
and kept for this process with a lock file, so no other worker, test run or outgoing connection
can take it before the server binds it.
"""

# System Imports
import json
import os
import re
import socket
import subprocess
import sys
from collections import Counter
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support import ports

TESTS_DIR = Path(__file__).resolve().parents[2]
WEB_DIR = TESTS_DIR.parent / "web"
RANGE_FILE = Path("/proc/sys/net/ipv4/ip_local_port_range")
DEFAULT_RANGE_START = 32768
BIND_ZERO = re.compile(r"\.bind\(\s*\([^)]*,\s*0\s*\)")
LISTEN_ZERO = re.compile(r"\blisten\(\s*0\b")
WEB_SOURCE_SUFFIXES = {".ts", ".tsx", ".js", ".mjs", ".cjs", ".html"}
WEB_SKIP_PARTS = {"node_modules", "dist", "test-results", "playwright-report"}


def _bindable(port: int) -> bool:
    return True


def _never_bindable(port: int) -> bool:
    return False


def _all_but_21000(port: int) -> bool:
    return port != 21000


# (The sockets that are kept bound for the whole test are the ones this rule allows: a port
# closed before the server binds it is the race 23.20 removes. The marker is enough to find the
# allowed line without writing a port-0 bind here for the rule to catch.)
ALLOWED_BINDS: dict[tuple[str, str], str] = {
    (
        "tests/integration/downloaders/test_ytdlp_memory.py",
        "self._socket.bind",
    ): "RawSite keeps its socket bound and listening for the test's whole life",
    (
        "tests/support/antibot.py",
        "ipv4.bind",
    ): "_loopback_sockets keeps its listening sockets bound for the server's life",
    (
        "tests/unit/support/test_e2e.py",
        "sock.bind",
    ): "taken_port keeps its socket bound and listening while the test holds it",
}


def test_the_lock_folder_is_this_user_s_own() -> None:
    expected = Path("/tmp") / f"udl-test-ports-{os.getuid()}"  # noqa: S108
    assert expected == ports.LOCK_DIR


def test_a_child_with_another_tmpdir_does_not_get_the_port_this_process_holds(
    tmp_path: Path,
) -> None:
    script = (
        "import sys\n"
        "from support import ports\n"
        "print(ports.free_port(), flush=True)\n"
        "sys.stdin.read()\n"
    )
    (tmp_path / "parent").mkdir()
    (tmp_path / "child").mkdir()
    base_env = {"PYTHONPATH": str(TESTS_DIR), "PATH": "/usr/bin:/bin"}
    parent = subprocess.Popen(  # noqa: S603 - the interpreter running the tests
        [sys.executable, "-c", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**base_env, "TMPDIR": str(tmp_path / "parent")},
    )
    try:
        assert parent.stdout is not None
        held = int(parent.stdout.readline())
        child = subprocess.run(  # noqa: S603 - the interpreter running the tests
            [sys.executable, "-c", script],
            input="",
            capture_output=True,
            text=True,
            timeout=30,
            env={**base_env, "TMPDIR": str(tmp_path / "child")},
            check=False,
        )
        assert child.returncode == 0, child.stderr
        assert int(child.stdout.strip()) != held
    finally:
        if parent.stdin is not None:
            parent.stdin.close()
        _, err = parent.communicate(timeout=30)
        assert parent.returncode == 0, err


def test_a_port_is_below_the_kernel_range() -> None:
    start = DEFAULT_RANGE_START
    if RANGE_FILE.exists():
        start = int(RANGE_FILE.read_text().split()[0])

    port = ports.free_port()

    assert 20000 <= port < start
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))


def test_without_the_range_file_it_uses_the_default_range(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(ports, "LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(ports, "_RANGE_FILE", tmp_path / "no-such-range-file")

    port = ports.free_port()

    assert 20000 <= port < DEFAULT_RANGE_START


def test_two_processes_asking_200_times_never_get_the_same_port(tmp_path: Path) -> None:
    locks = tmp_path / "locks"
    script = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from support import ports\n"
        "ports.LOCK_DIR = Path(sys.argv[1])\n"
        "print(json.dumps([ports.free_port() for _ in range(200)]), flush=True)\n"
        "sys.stdin.read()\n"
    )
    env = {"PYTHONPATH": str(TESTS_DIR), "PATH": "/usr/bin:/bin"}
    children = [
        subprocess.Popen(  # noqa: S603 - the interpreter running the tests
            [sys.executable, "-c", script, str(locks)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        for _ in range(2)
    ]
    answers: list[list[int]] = []
    try:
        for child in children:
            assert child.stdout is not None
            answers.append(json.loads(child.stdout.readline()))
    finally:
        for child in children:
            if child.stdin is not None:
                child.stdin.close()
        for child in children:
            _, err = child.communicate(timeout=60)
            assert child.returncode == 0, err

    first, second = answers
    assert len(set(first)) == 200
    assert len(set(second)) == 200
    assert not (set(first) & set(second))


def test_a_port_in_use_is_skipped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    range_file = tmp_path / "range"
    range_file.write_text("21002 21010\n")
    monkeypatch.setattr(ports, "_LOWEST", 21000)
    monkeypatch.setattr(ports, "_RANGE_FILE", range_file)
    monkeypatch.setattr(ports, "LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(ports, "_can_bind", _all_but_21000)

    port = ports.free_port()

    assert port == 21001


def test_the_same_port_is_never_given_twice_in_one_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    range_file = tmp_path / "range"
    range_file.write_text("24002 24010\n")
    monkeypatch.setattr(ports, "_LOWEST", 24000)
    monkeypatch.setattr(ports, "_RANGE_FILE", range_file)
    monkeypatch.setattr(ports, "LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(ports, "_can_bind", _bindable)

    first = ports.free_port()
    second = ports.free_port()

    assert {first, second} == {24000, 24001}


def test_a_lock_of_a_process_that_ended_is_free_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    range_file = tmp_path / "range"
    range_file.write_text("22001 22010\n")
    locks = tmp_path / "locks"
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from support import ports\n"
        "ports._LOWEST = 22000\n"
        "ports._RANGE_FILE = Path(sys.argv[1])\n"
        "ports.LOCK_DIR = Path(sys.argv[2])\n"
        "ports._can_bind = lambda port: True\n"
        "print(ports.free_port())\n"
    )
    env = {"PYTHONPATH": str(TESTS_DIR), "PATH": "/usr/bin:/bin"}
    finished = subprocess.run(  # noqa: S603 - the interpreter running the tests
        [sys.executable, "-c", script, str(range_file), str(locks)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert finished.returncode == 0, finished.stderr
    child_port = int(finished.stdout.strip())
    monkeypatch.setattr(ports, "_LOWEST", 22000)
    monkeypatch.setattr(ports, "_RANGE_FILE", range_file)
    monkeypatch.setattr(ports, "LOCK_DIR", locks)
    monkeypatch.setattr(ports, "_can_bind", _bindable)

    assert ports.free_port() == child_port


def test_none_left_is_an_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    range_file = tmp_path / "range"
    range_file.write_text("25001 25010\n")
    monkeypatch.setattr(ports, "_LOWEST", 25000)
    monkeypatch.setattr(ports, "_RANGE_FILE", range_file)
    monkeypatch.setattr(ports, "LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(ports, "_can_bind", _never_bindable)

    with pytest.raises(RuntimeError, match="no free port"):
        ports.free_port()


def _helper(count: int) -> subprocess.Popen[str]:
    env = {"PYTHONPATH": str(TESTS_DIR), "PATH": "/usr/bin:/bin"}
    return subprocess.Popen(  # noqa: S603 - the interpreter running the tests
        [sys.executable, "-m", "support.ports", str(count)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def test_the_helper_prints_four_ports_and_holds_them_until_it_ends() -> None:
    first = _helper(4)
    second = _helper(4)
    try:
        assert first.stdout is not None
        assert second.stdout is not None
        one = [int(first.stdout.readline()) for _ in range(4)]
        two = [int(second.stdout.readline()) for _ in range(4)]
        assert len(set(one + two)) == 8
        start = DEFAULT_RANGE_START
        if RANGE_FILE.exists():
            start = int(RANGE_FILE.read_text().split()[0])
        assert all(20000 <= port < start for port in one + two)
        assert first.poll() is None
        assert second.poll() is None
    finally:
        for child in (first, second):
            if child.stdin is not None:
                child.stdin.close()
        for child in (first, second):
            _, err = child.communicate(timeout=30)
            assert child.returncode == 0, err


def test_the_helper_refuses_the_wrong_number_of_arguments(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert ports.main([]) == 2
    assert "usage:" in capsys.readouterr().err
    assert ports.main(["1", "2"]) == 2
    assert "usage:" in capsys.readouterr().err


def test_the_helper_refuses_a_count_that_is_not_a_whole_number(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert ports.main(["many"]) == 2
    assert "whole number" in capsys.readouterr().err


def test_the_helper_refuses_a_count_below_one(capsys: pytest.CaptureFixture[str]) -> None:
    assert ports.main(["0"]) == 2
    assert "at least 1" in capsys.readouterr().err


def test_the_helper_reports_when_no_port_is_left(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def none() -> int:
        raise RuntimeError("no free port left")

    monkeypatch.setattr(ports, "free_port", none)

    assert ports.main(["1"]) == 1
    assert "no free port left" in capsys.readouterr().err


def test_no_test_closes_a_port_zero_socket_and_hands_the_port_on() -> None:
    found: list[str] = []
    counts: Counter[tuple[str, str]] = Counter()
    for path in sorted(TESTS_DIR.rglob("*.py")):
        relative = path.relative_to(TESTS_DIR.parent).as_posix()
        text = path.read_text()
        for match in BIND_ZERO.finditer(text):
            line_no = text.count("\n", 0, match.start()) + 1
            line = text.splitlines()[line_no - 1].strip()
            key = next(
                (
                    candidate
                    for candidate in ALLOWED_BINDS
                    if candidate[0] == relative and candidate[1] in line
                ),
                None,
            )
            if key is None:
                found.append(f"{relative}:{line_no}: {line}")
            else:
                counts[key] += 1
    assert not found, (
        "tests bind port 0 and close the socket before using the port; "
        "use support.ports.free_port() (or keep the socket bound):\n" + "\n".join(found)
    )
    unexpected = {key: count for key, count in counts.items() if count != 1}
    assert not unexpected, "an allowed port-0 bind appears more than once: " + ", ".join(
        f"{path}: {marker} ({count}x)" for (path, marker), count in unexpected.items()
    )
    missing = [key for key in ALLOWED_BINDS if key not in counts]
    assert not missing, "an allowed port-0 bind is no longer in the tests: " + ", ".join(
        f"{path}: {marker}" for path, marker in missing
    )
    web_found: list[str] = []
    for path in sorted(WEB_DIR.rglob("*")):
        if not path.is_file() or path.suffix not in WEB_SOURCE_SUFFIXES:
            continue
        relative_path = path.relative_to(WEB_DIR)
        if any(part in WEB_SKIP_PARTS for part in relative_path.parts):
            continue
        text = path.read_text()
        for match in LISTEN_ZERO.finditer(text):
            line_no = text.count("\n", 0, match.start()) + 1
            line = text.splitlines()[line_no - 1].strip()
            web_found.append(f"web/{relative_path.as_posix()}:{line_no}: {line}")
    assert not web_found, (
        "web files listen on port 0 and hand the port on; "
        "ask tests/support/ports.py instead:\n" + "\n".join(web_found)
    )
