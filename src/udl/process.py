"""
--------------
- process.py -
--------------

Running a program (a downloader's tool, curl, a script action, notify-send): its exit code and
output, a tick while it runs, cancellation, and what it is given (its input, environment and
folder). Also how work is asked to stop: a CancelToken, which cancellable() stops anything that
awaits on.
"""

# System Imports
import asyncio
import contextlib
import logging
import os
import signal
import threading
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final, Literal, overload

# Package Imports
from pydantic import BaseModel, ConfigDict

# Local Imports
from udl.errors import Cancelled, ToolUnavailable

log = logging.getLogger(__name__)

# Seconds a program gets to exit after being asked to, before it is killed.
GRACE: Final[float] = 2.0
_DOWNLOAD_CANCELLED: Final = "The download was cancelled"
_CHUNK: Final = 64 * 1024


class CancelToken:
    """Asks a download (a probe, a run) to stop. Safe to use from any thread: threaded tools
    check it in their progress hooks."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self, message: str = _DOWNLOAD_CANCELLED) -> None:
        """Raise Cancelled (saying `message`) if the token has been cancelled."""
        if self.cancelled:
            raise Cancelled(message)


_BACKGROUND: set[asyncio.Future[Any]] = set()
"""Tasks left behind after their cleanup grace, held until they end."""


def _finished_in_background[T](task: asyncio.Future[T]) -> None:
    """Log what a cancelled task that outlived its cleanup grace ended with."""
    _BACKGROUND.discard(task)
    if task.cancelled():
        return
    failure = task.exception()
    if failure is not None:
        log.warning("cancelled work failed while finishing in the background", exc_info=failure)


async def cancellable[T](
    awaitable: Awaitable[T],
    cancel: CancelToken,
    *,
    interval: float = 0.1,
    grace: float | None = None,
    message: str = _DOWNLOAD_CANCELLED,
) -> T:
    """Await `awaitable`, stopping it (and raising Cancelled, saying `message`) within `interval`
    seconds of `cancel` being cancelled, even if it is stuck waiting (e.g. on a stalled server).
    With `grace`, it waits at most that many seconds for the cancelled work to clean up; work
    still going after that is logged and left to finish in the background (held in
    `_BACKGROUND` until it ends). With no `grace`, it waits for the clean-up as before. If the
    awaiting task is cancelled, `cancel` is cancelled too."""
    task = asyncio.ensure_future(awaitable)
    try:
        while not cancel.cancelled:
            if (await asyncio.wait([task], timeout=interval))[0]:
                return task.result()
        task.cancel()  # (before its first step, if it never started)
        await _stop_within(task, grace)
    except asyncio.CancelledError:
        cancel.cancel()
        task.cancel()
        await _stop_within(task, grace)
        raise
    raise Cancelled(message)


async def _stop_within[T](task: asyncio.Future[T], grace: float | None) -> None:
    """Wait for a cancelled task to finish, up to `grace` seconds when one is given; log and
    leave it behind if it does not."""
    if grace is None:
        await asyncio.wait({task})
        if not task.cancelled():
            task.exception()  # (consumed: a cancelled work's own failure is not the caller's)
        return
    done, _ = await asyncio.wait({task}, timeout=grace)
    if done:
        if not task.cancelled():
            task.exception()  # (consumed: a cancelled work's own failure is not the caller's)
        return
    log.warning(
        "cancelled work is still cleaning up after %.1f seconds: left in the background", grace
    )
    _BACKGROUND.add(task)
    task.add_done_callback(_finished_in_background)


class ProcessResult(BaseModel):
    """How a program ended, and what it printed."""

    model_config = ConfigDict(frozen=True)

    returncode: int
    stdout: str
    stderr: str
    truncated: bool = False  # (its output was more than it was let keep: see run_process())
    limits: Literal["enforced", "unenforced"] | None = None
    """Whether the run was under a memory cap the host enforces (`enforced`), asked for but not
    enforced (`unenforced`: no user systemd there), or not asked for (None, 27.12)."""
    oom: bool = False
    """Whether the kernel ended it at its memory cap (`OOMKilled` in a container)."""


def close_pipes(process: asyncio.subprocess.Process) -> None:
    """Close a process's pipes once it has ended: a child it started can still hold the write
    end of its output, so asyncio would never see EOF and would leave the pipe's transport open
    until garbage collection (a ResourceWarning, 23.8)."""
    process._transport.close()  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType] - (Process has no public close for its pipes)


@overload
async def wait_ended(process: asyncio.subprocess.Process, limit: None = None) -> int: ...


@overload
async def wait_ended(process: asyncio.subprocess.Process, limit: float) -> int | None: ...


async def wait_ended(process: asyncio.subprocess.Process, limit: float | None = None) -> int | None:
    """Wait up to `limit` seconds (None: no limit) for the program to end: its return code once
    its `returncode` is set or `wait()` returns, whichever says so first; None if `limit` passes
    first.

    Python 3.14.4 wakes wait() only when the pipes close, which a child holding the output puts
    off, though `returncode` is already set when the program exits (23.9)."""
    if process.returncode is not None:
        return process.returncode
    waiter = asyncio.ensure_future(process.wait())
    loop = asyncio.get_running_loop()
    deadline = None if limit is None else loop.time() + limit
    poll = 0.05
    try:
        while process.returncode is None:
            if deadline is None:
                wait_for = poll
            else:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return None
                wait_for = min(remaining, poll)
            done, _ = await asyncio.wait({waiter}, timeout=wait_for)
            if waiter in done or process.returncode is not None:
                break
            poll = min(poll * 2, 0.5)
        return process.returncode
    finally:
        if not waiter.done():
            waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


async def stop_process(
    process: asyncio.subprocess.Process,
    grace: float,
    *,
    terminate: bool = True,
    group: bool = False,
) -> None:
    """End the program: ask it to exit (SIGTERM) when `terminate` is set, wait up to `grace`
    seconds, kill it if it has not ended, and wait again; warn when even a killed program does
    not end."""
    if process.returncode is not None:
        return
    if terminate:
        with contextlib.suppress(ProcessLookupError):
            if group:
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
    if await wait_ended(process, grace) is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        if group:
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    # (SIGKILL ends it at once; the limit is only a guard against a stuck process, so the wait
    # cannot hang on a transport whose waiters are not woken.)
    if await wait_ended(process, grace) is None:
        log.warning("The program (pid %d) did not end after being killed", process.pid)


async def _stop(process: asyncio.subprocess.Process, grace: float, *, group: bool = False) -> None:
    """Ask the program to exit (SIGTERM), then kill it if it has not within `grace` seconds, and
    close its pipes once it has ended (see close_pipes)."""
    try:
        await stop_process(process, grace, group=group)
    finally:
        close_pipes(process)


async def _settled[T](task: asyncio.Task[T]) -> T:
    """Wait for `task` to finish, even when the caller is cancelled meanwhile; answer its result."""
    while not task.done():
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.shield(task)
    return task.result()


async def start_process(
    make: Callable[[], Awaitable[asyncio.subprocess.Process]],
    *,
    grace: float = GRACE,
    group: bool = False,
) -> asyncio.subprocess.Process:
    """Start a program with `make`, and if the caller is cancelled while it is starting, wait for
    it to be made, end it and close its pipes (a transport left behind warns at collection)."""
    start = asyncio.ensure_future(make())
    try:
        return await asyncio.shield(start)
    except asyncio.CancelledError:
        process: asyncio.subprocess.Process | None = None
        with contextlib.suppress(OSError):
            process = await _settled(start)
        if process is not None:
            cleanup = asyncio.ensure_future(_stop(process, grace, group=group))
            try:
                await _settled(cleanup)
            except Exception as error:  # noqa: BLE001 - a failed stop must not hide the cancel
                log.warning("Stopping a program that was starting when cancelled failed: %s", error)
        raise


async def _first(stream: asyncio.StreamReader | None, limit: int | None) -> tuple[bytes, bool]:
    """What `stream` gives (its first `limit` bytes), and whether it gave more."""
    kept = bytearray()
    more = False
    while stream is not None and (chunk := await stream.read(_CHUNK)):
        room = len(chunk) if limit is None else max(limit - len(kept), 0)
        kept += chunk[:room]
        more = more or room < len(chunk)
    return bytes(kept), more


async def _last(stream: asyncio.StreamReader | None, limit: int | None) -> tuple[bytes, bool]:
    """What `stream` gives (its last `limit` bytes), and whether it gave more."""
    kept = bytearray()
    more = False
    while stream is not None and (chunk := await stream.read(_CHUNK)):
        kept += chunk
        if limit is not None and len(kept) > limit:
            del kept[:-limit]
            more = True
    return bytes(kept), more


async def _feed(process: asyncio.subprocess.Process, data: bytes | None) -> None:
    """Give the program `data` on its stdin, then close it."""
    if process.stdin is None:
        return
    try:
        if data:
            process.stdin.write(data)
            await process.stdin.drain()
    except BrokenPipeError, ConnectionResetError:  # (it stopped reading)
        pass
    finally:
        process.stdin.close()


async def run_process(
    args: Sequence[str],
    *,
    cancel: CancelToken,
    on_tick: Callable[[], None] | None = None,
    interval: float = 0.25,
    grace: float = GRACE,
    stdin: bytes | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    max_output: int | None = None,
    cancelled: str = _DOWNLOAD_CANCELLED,
    tail: bool = False,
    new_group: bool = False,
    on_started: Callable[[asyncio.subprocess.Process], None] | None = None,
) -> ProcessResult:
    """Run a program to completion, calling `on_tick` every `interval` seconds while it runs.

    It is given `stdin` (or no input), `env` as its whole environment (else udl's) and `cwd` as
    its folder. With `max_output`, the first `max_output` bytes of its stdout and the last of its
    stderr are kept (the rest is read and dropped); with `tail`, the last of its stdout is kept
    instead of the first (a failing gate says what went wrong at the end, 27.5). Raises
    Cancelled (saying `cancelled`, once it has stopped) when `cancel` is cancelled; if the
    awaiting task is cancelled, the program is stopped too. A program that is not installed is
    ToolUnavailable.
    """
    cancel.check(cancelled)
    log.debug("Running %s", " ".join(args))
    try:
        process = await start_process(
            lambda: asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=None if env is None else dict(env),
                cwd=cwd,
                start_new_session=new_group,
            ),
            grace=grace,
            group=new_group,
        )
    except FileNotFoundError as e:
        raise ToolUnavailable(f"{args[0]} is not installed") from e
    if on_started is not None:
        on_started(process)
    output = asyncio.ensure_future(
        asyncio.gather(
            _feed(process, stdin),
            (_last if tail else _first)(process.stdout, max_output),
            _last(process.stderr, max_output),
        )
    )

    # (Until the program has ended, not only its output: a program can close its output and run
    # on, and one that is exiting has closed it a moment before it is reaped. A cancel in that
    # moment stops it too, rather than leaving it running past its caller with its transport
    # outliving the loop.)
    ended = asyncio.ensure_future(asyncio.gather(output, process.wait()))

    async def stop() -> None:
        await _stop(process, grace, group=new_group)
        await ended  # its pipes close as it exits

    stop_task: asyncio.Task[None] | None = None

    def stop_failed(task: asyncio.Task[None]) -> None:
        """Log a stop that failed, once, when it ends."""
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            log.warning("Stopping %s failed: %s", args[0], error)

    def stopping() -> asyncio.Task[None]:
        nonlocal stop_task
        if stop_task is None:
            stop_task = asyncio.ensure_future(stop())
            stop_task.add_done_callback(stop_failed)
        return stop_task

    async def wait_stopping() -> None:
        """Wait for the program to end, however often the caller is cancelled meanwhile."""
        task = stopping()
        interrupted: asyncio.CancelledError | None = None
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError as error:
                interrupted = error
        if interrupted is not None:
            raise interrupted

    try:
        while not (await asyncio.wait([ended], timeout=interval))[0]:
            if cancel.cancelled:
                await wait_stopping()
                raise Cancelled(cancelled)
            if on_tick is not None:
                on_tick()
    except asyncio.CancelledError:
        cancel.cancel()
        await wait_stopping()
        raise
    (_, (stdout, cut_out), (stderr, cut_err)), returncode = ended.result()
    return ProcessResult(
        returncode=returncode,
        stdout=stdout.decode(errors="replace"),
        stderr=stderr.decode(errors="replace"),
        truncated=cut_out or cut_err,
    )
