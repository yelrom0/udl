"""The child side of a downloader worker (61.7): stdlib only at import time, so the memory
limit is in place before yt-dlp or gallery-dl (or udl) is imported. Its protocol is JSON lines
on the real stdout; sys.stdout is pointed at stderr so a library's prints cannot corrupt it."""

# System Imports
from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import traceback
from typing import TYPE_CHECKING, BinaryIO, Final

if TYPE_CHECKING:
    from pydantic import JsonValue

DEFAULT_MEMORY_BYTES: Final[int] = 1024 * 1024 * 1024
_GROUP_GRACE: Final[float] = 1.0


def _emit(proto: BinaryIO, message: dict[str, object]) -> None:
    data = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    try:
        proto.write(data)
        proto.flush()
    except BrokenPipeError, OSError:
        os._exit(0)


def _watch_stdin() -> None:
    """When the parent goes (its stdin write end closes, even after SIGKILL), end our group."""
    try:
        while os.read(0, 65536):
            pass
    except OSError, ValueError:
        pass
    pgid = os.getpgrp()
    # A detached helper finishes what SIGTERM starts, in case a child ignores it and the
    # worker itself exits first.
    helper = (
        "import os, signal, sys, time\n"
        "pgid = int(sys.argv[1]); time.sleep(float(sys.argv[2]))\n"
        "try:\n    os.killpg(pgid, signal.SIGKILL)\n"
        "except OSError:\n    pass\n"
    )
    with contextlib.suppress(OSError):
        subprocess.Popen(  # noqa: S603 - (our own interpreter and helper text)
            [sys.executable, "-c", helper, str(pgid), str(_GROUP_GRACE)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    with contextlib.suppress(OSError):
        os.killpg(pgid, signal.SIGTERM)
    os._exit(0)


def _set_limit(memory_bytes: int) -> int:
    """Set the soft RLIMIT_DATA limit (the hard limit stays as it was); return the bytes set."""
    if memory_bytes <= 0:
        return 0
    try:
        import resource
    except ImportError:
        return 0
    limit_name = getattr(resource, "RLIMIT_DATA", None)
    if limit_name is None:
        return 0
    try:
        _soft, hard = resource.getrlimit(limit_name)
        new_soft = memory_bytes if hard == resource.RLIM_INFINITY else min(memory_bytes, hard)
        resource.setrlimit(limit_name, (new_soft, hard))
        return new_soft
    except OSError, ValueError:
        return 0


def main() -> int:
    # Keep the real stdout for the protocol; point fd 1 (and sys.stdout) at stderr, so a
    # library's print or a child process (ffmpeg) cannot corrupt it.
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    proto: BinaryIO = os.fdopen(proto_fd, "wb", buffering=0)
    sys.stdout = sys.stderr
    raw = sys.stdin.buffer.readline()
    if not raw:
        return 0
    try:
        envelope: JsonValue = json.loads(raw)
    except ValueError:
        return 1
    if not isinstance(envelope, dict):
        return 1
    tool = envelope.get("tool")
    request = envelope.get("request")
    limits = envelope.get("limits")
    memory_bytes = DEFAULT_MEMORY_BYTES
    if isinstance(limits, dict):
        value = limits.get("memory_bytes")
        if isinstance(value, int) and not isinstance(value, bool):
            memory_bytes = value
    set_limit = _set_limit(memory_bytes)
    threading.Thread(target=_watch_stdin, daemon=True).start()

    # Imported only after the memory limit is in place.
    from udl.errors import ErrorCode, ErrorInfo, UDLError
    from udl.plugins.downloaders.worker import WorkerApiFailed

    def fail(message: str, code: ErrorCode = ErrorCode.DOWNLOAD_ERROR) -> None:
        info = ErrorInfo(code=code, message=message, tool=tool if isinstance(tool, str) else None)
        _emit(proto, {"type": "error", "info": info.model_dump(mode="json")})

    if not isinstance(tool, str) or not isinstance(request, dict):
        fail("the worker request is invalid")
        return 0

    def emit_log(level: str, message: str) -> None:
        _emit(proto, {"type": "log", "level": level, "message": message})

    def emit_progress(progress: object) -> None:
        dump = getattr(progress, "model_dump", None)
        if callable(dump):
            _emit(proto, {"type": "progress", "progress": dump(mode="json")})

    try:
        if tool == "yt-dlp":
            from udl.plugins.downloaders import ytdlp

            result = ytdlp.run_worker_request(
                request, emit_progress=emit_progress, emit_log=emit_log
            )
        elif tool == "gallery-dl":
            from udl.plugins.downloaders import gallerydl

            try:
                result = gallerydl.run_worker_request(
                    request, emit_progress=emit_progress, emit_log=emit_log
                )
            except WorkerApiFailed as exc:
                _emit(proto, {"type": "api_failed", "message": str(exc)})
                return 0
        else:
            fail(f"unknown downloader {tool!r}")
            return 0
        _emit(proto, {"type": "result", "result": result})
    except UDLError as exc:
        _emit(proto, {"type": "error", "info": exc.to_info().model_dump(mode="json")})
    except MemoryError:
        limit_mb = set_limit // (1024 * 1024) if set_limit else 0
        fail(f"{tool} ran out of memory (its limit is {limit_mb} MB)", ErrorCode.DOWNLOAD_ERROR)
    except BaseException as exc:  # noqa: BLE001 - report every worker failure to the parent
        traceback.print_exc(file=sys.stderr)
        fail(f"{tool} worker failed: {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
