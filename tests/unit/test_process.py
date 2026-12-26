"""
-------------------
- test_process.py -
-------------------

run_process(): running a program (a tool's, a script action's), with its output, ticks while it
runs, cancellation (from the token or the awaiting task), and what it is given: its input, its
environment, its folder, and how much of its output is kept
"""

# System Imports
import asyncio
import contextlib
import gc
import logging
import os
import signal
import sys
import time
import warnings
from collections.abc import Mapping
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from udl.errors import Cancelled, ToolUnavailable
from udl.process import (
    CancelToken,
    ProcessResult,
    _stop,  # pyright: ignore[reportPrivateUsage]
    run_process,
    stop_process,
    wait_ended,
)


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def wait_for(path: Path) -> None:
    """Wait (up to 10 s) until a program has created `path`."""
    deadline = time.monotonic() + 10
    while not path.exists():
        if time.monotonic() > deadline:
            raise TimeoutError(f"{path} never appeared")
        time.sleep(0.02)


def running(pid: str) -> bool:
    return Path(f"/proc/{pid}").exists()


async def test_it_returns_the_exit_code_and_output() -> None:
    result = await run_process(
        python("import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"),
        cancel=CancelToken(),
    )

    assert result == ProcessResult(returncode=3, stdout="out\n", stderr="err\n")


async def test_it_reads_no_input() -> None:
    result = await run_process(
        python("import sys; print(repr(sys.stdin.read()))"), cancel=CancelToken()
    )

    assert result.stdout == "''\n"


async def test_it_waits_for_a_slow_program() -> None:
    result = await run_process(
        python("import time; time.sleep(0.3)"), cancel=CancelToken(), interval=0.05
    )

    assert result.returncode == 0


async def test_it_ticks_while_the_program_runs() -> None:
    ticks: list[float] = []

    await run_process(
        python("import time; time.sleep(0.5)"),
        cancel=CancelToken(),
        on_tick=lambda: ticks.append(time.monotonic()),
        interval=0.05,
    )

    assert len(ticks) >= 3


async def test_cancelling_the_token_stops_the_program(tmp_path: Path) -> None:
    token = CancelToken()
    marker = tmp_path / "started"
    task = asyncio.create_task(
        run_process(
            python(f"import pathlib, time; pathlib.Path({str(marker)!r}).touch(); time.sleep(30)"),
            cancel=token,
            interval=0.05,
        )
    )
    await asyncio.to_thread(wait_for, marker)

    token.cancel()
    start = time.monotonic()

    with pytest.raises(Cancelled):
        await task
    assert time.monotonic() - start < 2


async def test_a_program_that_ignores_terminate_is_killed(tmp_path: Path) -> None:
    token = CancelToken()
    marker = tmp_path / "started"
    code = (
        "import pathlib, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"pathlib.Path({str(marker)!r}).touch(); time.sleep(30)"
    )
    task = asyncio.create_task(run_process(python(code), cancel=token, interval=0.05, grace=0.2))
    await asyncio.to_thread(wait_for, marker)

    token.cancel()
    start = time.monotonic()

    with pytest.raises(Cancelled):
        await task
    assert time.monotonic() - start < 2


async def test_cancelling_the_task_stops_the_program(tmp_path: Path) -> None:
    token = CancelToken()
    marker = tmp_path / "started"
    pid_file = tmp_path / "pid"
    code = (
        f"import os, pathlib, time; pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); "
        f"pathlib.Path({str(marker)!r}).touch(); time.sleep(30)"
    )
    task = asyncio.create_task(run_process(python(code), cancel=token, interval=0.05))
    await asyncio.to_thread(wait_for, marker)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert token.cancelled
    assert not await asyncio.to_thread(running, pid_file.read_text())


def ignores_terminate(marker: Path, pid_file: Path) -> list[str]:
    """A program that ignores SIGTERM and writes its pid, so stopping it takes the whole grace."""
    code = (
        f"import os, pathlib, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); "
        f"pathlib.Path({str(marker)!r}).touch(); time.sleep(30)"
    )
    return python(code)


def own_tasks() -> set[asyncio.Task[object]]:
    current = asyncio.current_task()
    return {task for task in asyncio.all_tasks() if task is not current}


async def test_cancelling_the_task_twice_still_ends_the_program_first(tmp_path: Path) -> None:
    token = CancelToken()
    marker, pid_file = tmp_path / "started", tmp_path / "pid"
    task = asyncio.create_task(
        run_process(ignores_terminate(marker, pid_file), cancel=token, interval=0.05, grace=0.3)
    )
    await asyncio.to_thread(wait_for, marker)

    task.cancel()
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert not await asyncio.to_thread(running, pid_file.read_text())
    assert own_tasks() == set()


async def test_cancelling_the_task_three_times_still_ends_the_program_first(tmp_path: Path) -> None:
    token = CancelToken()
    marker, pid_file = tmp_path / "started", tmp_path / "pid"
    task = asyncio.create_task(
        run_process(ignores_terminate(marker, pid_file), cancel=token, interval=0.05, grace=0.4)
    )
    await asyncio.to_thread(wait_for, marker)

    for _ in range(3):
        task.cancel()
        await asyncio.sleep(0.05)

    with pytest.raises(asyncio.CancelledError):
        await task
    assert not await asyncio.to_thread(running, pid_file.read_text())
    assert own_tasks() == set()


async def test_cancelling_the_task_during_a_token_stop_ends_the_program_once(
    tmp_path: Path,
) -> None:
    token = CancelToken()
    marker, pid_file = tmp_path / "started", tmp_path / "pid"
    task = asyncio.create_task(
        run_process(ignores_terminate(marker, pid_file), cancel=token, interval=0.05, grace=0.3)
    )
    await asyncio.to_thread(wait_for, marker)

    token.cancel()
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert not await asyncio.to_thread(running, pid_file.read_text())
    assert own_tasks() == set()


async def test_cancelling_the_task_while_the_program_starts_stops_it_and_closes_its_pipes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = asyncio.create_subprocess_exec
    started, release = asyncio.Event(), asyncio.Event()
    created: list[asyncio.subprocess.Process] = []

    async def slow_start(
        program: str,
        *args: str,
        stdin: int | None = None,
        stdout: int | None = None,
        stderr: int | None = None,
        env: Mapping[str, str] | None = None,
        cwd: str | Path | None = None,
        start_new_session: bool = False,
    ) -> asyncio.subprocess.Process:
        process = await real(
            program,
            *args,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            env=env,
            cwd=cwd,
            start_new_session=start_new_session,
        )
        created.append(process)
        started.set()
        await release.wait()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", slow_start)
    task = asyncio.create_task(
        run_process(python("import time; time.sleep(30)"), cancel=CancelToken(), interval=0.05)
    )
    await started.wait()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        del task
        gc.collect()
    ended = bool(created) and created[0].returncode is not None
    for process in created:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert ended
    assert not [w for w in caught if issubclass(w.category, ResourceWarning)]


async def test_a_stop_that_raises_still_closes_the_pipes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = stop_process

    async def failing_stop(
        process: asyncio.subprocess.Process,
        grace: float,
        *,
        terminate: bool = True,
        group: bool = False,
    ) -> None:
        await original(process, grace, terminate=terminate, group=group)
        raise RuntimeError("stop failed")

    monkeypatch.setattr("udl.process.stop_process", failing_stop)
    process = await asyncio.create_subprocess_exec(
        "sh",
        "-c",
        "sleep 2 & wait",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        with pytest.raises(RuntimeError, match="stop failed"):
            await _stop(process, grace=1.0)
        del process
        gc.collect()
    assert not [w for w in caught if issubclass(w.category, ResourceWarning)]


async def test_a_stop_error_is_logged_and_the_caller_is_still_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    original = _stop

    async def failing_stop(
        process: asyncio.subprocess.Process, grace: float, *, group: bool = False
    ) -> None:
        await original(process, grace, group=group)
        raise RuntimeError("stop failed")

    monkeypatch.setattr("udl.process._stop", failing_stop)
    marker, pid_file = tmp_path / "started", tmp_path / "pid"
    task = asyncio.create_task(
        run_process(
            ignores_terminate(marker, pid_file), cancel=CancelToken(), interval=0.05, grace=0.2
        )
    )
    await asyncio.to_thread(wait_for, marker)

    with caplog.at_level(logging.WARNING, logger="udl.process"):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert "stop failed" in caplog.text
    assert not await asyncio.to_thread(running, pid_file.read_text())
    assert own_tasks() == set()


async def test_cancelling_during_a_failing_token_stop_logs_the_stop_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    original = _stop

    async def failing_stop(
        process: asyncio.subprocess.Process, grace: float, *, group: bool = False
    ) -> None:
        await original(process, grace, group=group)
        raise RuntimeError("stop failed")

    monkeypatch.setattr("udl.process._stop", failing_stop)
    token = CancelToken()
    marker, pid_file = tmp_path / "started", tmp_path / "pid"
    task = asyncio.create_task(
        run_process(ignores_terminate(marker, pid_file), cancel=token, interval=0.05, grace=0.3)
    )
    await asyncio.to_thread(wait_for, marker)

    with caplog.at_level(logging.WARNING, logger="udl.process"):
        token.cancel()
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert caplog.text.count("stop failed") == 1
    assert not await asyncio.to_thread(running, pid_file.read_text())
    assert own_tasks() == set()


def closes_its_output(marker: Path, pid_file: Path) -> list[str]:
    """A program that writes its pid, closes its stdout and stderr, and runs on: its output is all
    read, so what is left of run_process is waiting for it to end."""
    return python(
        f"import os, pathlib, time; pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); "
        f"os.close(1); os.close(2); pathlib.Path({str(marker)!r}).touch(); time.sleep(30)"
    )


async def test_cancelling_the_task_stops_a_program_whose_output_has_ended(tmp_path: Path) -> None:
    """(Also once its output is read, while it is waited on: a cancel there used to leave it
    running past its caller, and its transport outlived its loop. On a busy machine a program
    that is just exiting is in that state, which is what CI's four workers saw.)"""
    token = CancelToken()
    marker, pid_file = tmp_path / "started", tmp_path / "pid"
    task = asyncio.create_task(
        run_process(closes_its_output(marker, pid_file), cancel=token, interval=0.05)
    )
    await asyncio.to_thread(wait_for, marker)
    await asyncio.sleep(0.3)  # (its closed output is read to the end)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert token.cancelled
    assert not await asyncio.to_thread(running, pid_file.read_text())


async def test_cancelling_the_task_stops_a_program_whose_child_holds_its_output(
    tmp_path: Path,
) -> None:
    """(A grandchild can hold the write end of the program's output: closing the pipes once the
    program has ended lets the output reach EOF, instead of waiting for the child to exit.)"""
    token = CancelToken()
    pid_file = tmp_path / "child-pid"
    code = f"sleep 30 & echo $! > {pid_file}; wait"
    task = asyncio.create_task(run_process(["/bin/sh", "-c", code], cancel=token, interval=0.05))
    try:
        await asyncio.to_thread(wait_for, pid_file)
        start = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
        elapsed = time.monotonic() - start
        assert elapsed < 2, f"Python {sys.version}; stopping took {elapsed:.3f}s"
    finally:
        if pid_file.exists():
            with contextlib.suppress(ProcessLookupError, ValueError):
                os.kill(int(pid_file.read_text()), signal.SIGKILL)


async def test_stopping_a_program_that_has_already_ended_closes_its_pipes() -> None:
    """(The already-ended branch of _stop: it does not signal, and closes the pipes.)"""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "print('done')",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await process.wait()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        await _stop(process, grace=1.0)
        del process
        gc.collect()
    assert not [w for w in caught if issubclass(w.category, ResourceWarning)]


@pytest.mark.parametrize("limit", [2.0, None])
async def test_wait_ended_sees_returncode_when_wait_is_not_woken(
    monkeypatch: pytest.MonkeyPatch,
    limit: float | None,
) -> None:
    """(On Python 3.14.4, wait() is woken only when the pipes close, so a child holding the
    output leaves a waiter asleep after the program has ended: returncode is set by then.)"""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(0.1)",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )

    async def never_wakes() -> int:
        return await asyncio.Future[int]()

    monkeypatch.setattr(process, "wait", never_wakes)
    start = time.monotonic()
    ended = await wait_ended(process, limit)
    elapsed = time.monotonic() - start

    assert ended == 0
    assert elapsed < 1.5, f"Python {sys.version}; wait_ended took {elapsed:.3f}s"


async def test_a_cancelled_caller_of_wait_ended_is_really_cancelled() -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(30)",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        task = asyncio.create_task(wait_ended(process, 10.0))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()
    finally:
        process.kill()
        await process.wait()


async def test_stop_process_logs_a_warning_when_a_killed_program_still_does_not_end(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(30)",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )

    async def never_ends(
        proc: asyncio.subprocess.Process, limit: float | None = None
    ) -> int | None:
        return None

    monkeypatch.setattr("udl.process.wait_ended", never_ends)
    try:
        with caplog.at_level(logging.WARNING, logger="udl.process"):
            await stop_process(process, grace=0.01)
        assert "did not end after being killed" in caplog.text
    finally:
        process.kill()
        await process.wait()


async def test_wait_ended_waits_without_a_limit_when_none_is_given() -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(0.05)",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )

    assert await wait_ended(process) == 0


async def test_wait_ended_returns_none_after_its_limit() -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(30)",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        start = time.monotonic()
        ended = await wait_ended(process, 0.2)
        elapsed = time.monotonic() - start
        assert ended is None
        assert 0.15 <= elapsed < 1.5
    finally:
        process.kill()
        await process.wait()


async def test_stop_process_waits_by_returncode_when_wait_is_not_woken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(30)",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )

    async def never_wakes() -> int:
        return await asyncio.Future[int]()

    monkeypatch.setattr(process, "wait", never_wakes)
    start = time.monotonic()
    await asyncio.wait_for(stop_process(process, grace=2.0), 3)
    elapsed = time.monotonic() - start

    assert elapsed < 1.5, f"Python {sys.version}; stop_process took {elapsed:.3f}s"


async def test_stopping_a_program_uses_stop_process(monkeypatch: pytest.MonkeyPatch) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(30)",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    calls: list[tuple[float, bool, bool]] = []
    original = stop_process

    async def spy(
        proc: asyncio.subprocess.Process,
        grace: float,
        *,
        terminate: bool = True,
        group: bool = False,
    ) -> None:
        calls.append((grace, terminate, group))
        await original(proc, grace, terminate=terminate, group=group)

    monkeypatch.setattr("udl.process.stop_process", spy)
    await _stop(process, grace=1.0)

    assert calls == [(1.0, True, False)]


async def test_stop_process_leaves_an_ended_program_alone() -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(0.05)",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await process.wait()

    await stop_process(process, grace=0.01)

    assert process.returncode == 0


async def test_cancelling_the_token_stops_a_program_whose_output_has_ended(
    tmp_path: Path,
) -> None:
    """(The token is heard, and the ticks go on, until the program has ended, not only until its
    output has.)"""
    token = CancelToken()
    ticks: list[None] = []
    marker, pid_file = tmp_path / "started", tmp_path / "pid"
    task = asyncio.create_task(
        run_process(
            closes_its_output(marker, pid_file),
            cancel=token,
            on_tick=lambda: ticks.append(None),
            interval=0.05,
        )
    )
    await asyncio.to_thread(wait_for, marker)
    await asyncio.sleep(0.3)  # (its closed output is read to the end)
    ticked = len(ticks)
    await asyncio.sleep(0.3)

    token.cancel()

    with pytest.raises(Cancelled):
        await asyncio.wait_for(task, 10)
    assert len(ticks) > ticked
    assert not await asyncio.to_thread(running, pid_file.read_text())


async def test_a_cancelled_token_never_starts_the_program(tmp_path: Path) -> None:
    token = CancelToken()
    token.cancel()
    marker = tmp_path / "ran"

    with pytest.raises(Cancelled):
        await run_process(python(f"open({str(marker)!r}, 'w')"), cancel=token)

    assert not marker.exists()


async def test_a_missing_program_is_tool_unavailable() -> None:
    with pytest.raises(ToolUnavailable, match="udl-no-such-program"):
        await run_process(["udl-no-such-program", "--version"], cancel=CancelToken())


async def test_it_is_given_its_input() -> None:
    result = await run_process(
        python("import sys; print(sys.stdin.read().upper())"), cancel=CancelToken(), stdin=b"hi"
    )

    assert result.stdout == "HI\n"


async def test_it_may_ignore_its_input() -> None:
    result = await run_process(python("print('ok')"), cancel=CancelToken(), stdin=b"x" * 10**6)

    assert (result.returncode, result.stdout) == (0, "ok\n")


async def test_it_is_given_its_environment_and_folder(tmp_path: Path) -> None:
    code = "import os; print(os.environ.get('UDL_X'), os.environ.get('HOME'), os.getcwd())"

    result = await run_process(python(code), cancel=CancelToken(), env={"UDL_X": "1"}, cwd=tmp_path)

    assert result.stdout.split() == ["1", "None", str(tmp_path)]


async def test_it_keeps_the_first_of_stdout_and_the_last_of_stderr() -> None:
    code = (
        "import sys; sys.stdout.write('a' * 5000 + 'END'); sys.stderr.write('START' + 'b' * 5000)"
    )

    result = await run_process(python(code), cancel=CancelToken(), max_output=1000)

    assert result.stdout == "a" * 1000
    assert result.stderr == "b" * 1000
    assert result.truncated is True


async def test_with_tail_it_keeps_the_end_of_stdout() -> None:
    """(A gate is read by what it said last, 27.5.)"""
    code = "import sys; sys.stdout.write('START' + 'a' * 5000 + 'END')"

    result = await run_process(python(code), cancel=CancelToken(), max_output=1000, tail=True)

    assert result.stdout == "a" * 997 + "END"
    assert result.truncated is True


async def test_output_within_its_limit_is_whole() -> None:
    result = await run_process(python("print('ok')"), cancel=CancelToken(), max_output=1000)

    assert (result.stdout, result.truncated) == ("ok\n", False)


async def test_a_cancelled_program_says_what_was_cancelled(tmp_path: Path) -> None:
    token = CancelToken()
    token.cancel()

    with pytest.raises(Cancelled, match="The run was cancelled"):
        await run_process(python("pass"), cancel=token, cancelled="The run was cancelled")


async def test_an_empty_input_is_no_input() -> None:
    result = await run_process(
        python("import sys; print(repr(sys.stdin.read()))"), cancel=CancelToken(), stdin=b""
    )

    assert result.stdout == "''\n"
