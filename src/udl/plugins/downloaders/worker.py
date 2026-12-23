"""Running a downloader in a worker process of its own (61.7).

yt-dlp and gallery-dl run as child processes with a memory limit and a chosen environment, so a
website cannot fill udl's memory and the child does not inherit a hub's secrets. The protocol is
one JSON object per line on stdout; the request (with any cookies) goes over stdin, never argv.
"""

# System Imports
import asyncio
import contextlib
import json
import logging
import os
import sys
from collections.abc import Callable, Mapping
from typing import Final

# Package Imports
from pydantic import JsonValue, ValidationError

# Local Imports
from udl.errors import Cancelled, DownloadError, ErrorInfo, error_from_info
from udl.plugins.downloaders.base import CancelToken, DownloadProgress
from udl.process import close_pipes, stop_process, wait_ended

log = logging.getLogger(__name__)

WORKER_MODULE: Final[str] = "udl.plugins.downloaders._worker"
# One protocol line may be at most this large; a longer one is refused without reading it all.
WORKER_LINE_LIMIT: Final[int] = 16 * 1024 * 1024
# The worker's soft memory limit (RLIMIT_DATA), in bytes. The hard limit is left as it was.
# 512 MB broke deno (yt-dlp's JavaScript runtime reserves more virtual memory), so 1 GB.
WORKER_MEMORY_LIMIT: Final[int] = 1024 * 1024 * 1024
_GRACE: Final[float] = 3.0
_TAIL_LIMIT: Final[int] = 64 * 1024

# The child's environment is chosen, not inherited: a hub's own environment holds its database
# password and API key.
_ENV_KEYS: Final[frozenset[str]] = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TMPDIR",
        "TEMP",
        "TMP",
        "TZ",
        "LANG",
        "LANGUAGE",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "NODE_EXTRA_CA_CERTS",
        "DENO_DIR",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
    }
)
_ENV_PREFIXES: Final[tuple[str, ...]] = ("LC_",)


def worker_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment a worker process gets: only the variables it needs."""
    source = os.environ if environ is None else environ
    return {
        key: value
        for key, value in source.items()
        if key in _ENV_KEYS or key.startswith(_ENV_PREFIXES)
    }


class WorkerApiFailed(Exception):
    """gallery-dl's Python API failed inside the worker; its command line may be used instead."""


async def spawn_worker_process(
    module: str, *, env: Mapping[str, str], line_limit: int
) -> asyncio.subprocess.Process:
    """Start a worker module with udl's chosen environment and a bounded line reader."""
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        module,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=dict(env),
        limit=line_limit,
    )


async def run_worker(
    tool: str,
    request: dict[str, JsonValue],
    *,
    cancel: CancelToken,
    on_progress: Callable[[DownloadProgress], None] | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, JsonValue]:
    """Run one probe or download in a worker process; return its result (or raise its error)."""
    if not hasattr(os, "kill"):
        # (Windows has no create_subprocess_exec signal handling this way; udl runs on POSIX.)
        raise DownloadError(f"{tool} workers need a POSIX system", tool=tool)
    payload: dict[str, JsonValue] = {
        "tool": tool,
        "request": request,
        "limits": {"memory_bytes": WORKER_MEMORY_LIMIT},
    }
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    process = await spawn_worker_process(
        WORKER_MODULE, env=worker_env(), line_limit=WORKER_LINE_LIMIT + 2
    )
    if process.stdin is None or process.stdout is None or process.stderr is None:
        await stop_process(process, _GRACE)
        close_pipes(process)
        raise RuntimeError("the worker process has no pipes")
    stdin, stdout, stderr = process.stdin, process.stdout, process.stderr
    tail = bytearray()

    async def drain_stderr() -> None:
        while chunk := await stderr.read(65536):
            tail.extend(chunk)
            if len(tail) > _TAIL_LIMIT:
                del tail[: len(tail) - _TAIL_LIMIT]

    stderr_task = asyncio.create_task(drain_stderr())
    try:
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            stdin.write(line)
            await stdin.drain()
        while True:
            if cancel.cancelled:
                raise Cancelled("The download was cancelled")
            reader = asyncio.create_task(stdout.readline())
            while not reader.done():
                if cancel.cancelled:
                    reader.cancel()
                    await asyncio.gather(reader, return_exceptions=True)
                    raise Cancelled("The download was cancelled")
                await asyncio.wait({reader}, timeout=0.05)
            try:
                raw = reader.result()
            except ValueError as exc:
                raise DownloadError(
                    f"{tool} sent a line longer than {WORKER_LINE_LIMIT} bytes", tool=tool
                ) from exc
            if not raw:
                code = await wait_ended(process, 5.0)
                if code is None:
                    await stop_process(process, _GRACE)
                    code = process.returncode
                detail = _tail_text(tail)
                if code is not None and code < 0:
                    why = f"{tool} worker was killed by signal {-code}"
                else:
                    why = f"{tool} worker ended without a result (exit code {code})"
                raise DownloadError(f"{why}{detail}", tool=tool)
            if len(raw) > WORKER_LINE_LIMIT + 1:
                raise DownloadError(
                    f"{tool} sent a line longer than {WORKER_LINE_LIMIT} bytes", tool=tool
                )
            try:
                found: JsonValue = json.loads(raw)
            except ValueError as exc:
                raise DownloadError(f"{tool} worker sent invalid output", tool=tool) from exc
            if not isinstance(found, dict):
                raise DownloadError(f"{tool} worker sent invalid output", tool=tool)
            message: dict[str, JsonValue] = found
            kind = message.get("type")
            if kind == "progress":
                try:
                    update = DownloadProgress.model_validate(message.get("progress"))
                except ValidationError as exc:
                    raise DownloadError(f"{tool} worker sent invalid progress", tool=tool) from exc
                if on_progress is not None:
                    on_progress(update)
            elif kind == "log":
                level = message.get("level")
                text = message.get("message")
                if isinstance(text, str):
                    target = logger if logger is not None else log
                    if level == "warning":
                        target.warning("%s", text)
                    elif level == "info":
                        target.info("%s", text)
                    else:
                        target.debug("%s", text)
            elif kind == "result":
                result = message.get("result")
                if not isinstance(result, dict):
                    raise DownloadError(f"{tool} worker sent an invalid result", tool=tool)
                result_dict: dict[str, JsonValue] = result
                code = await wait_ended(process, 5.0)
                if code is None:
                    await stop_process(process, _GRACE)
                return result_dict
            elif kind == "error":
                try:
                    info = ErrorInfo.model_validate(message.get("info"))
                except ValidationError as exc:
                    raise DownloadError(f"{tool} worker sent an invalid error", tool=tool) from exc
                raise error_from_info(info)
            elif kind == "api_failed":
                raise WorkerApiFailed(str(message.get("message", "gallery-dl's API failed")))
            else:
                raise DownloadError(f"{tool} worker sent an unknown message", tool=tool)
    finally:
        with contextlib.suppress(OSError):
            stdin.close()
        if process.returncode is None:
            await stop_process(process, _GRACE)
        if not stderr_task.done():
            stderr_task.cancel()
        await asyncio.gather(stderr_task, return_exceptions=True)
        close_pipes(process)


def _tail_text(tail: bytearray) -> str:
    text = bytes(tail).decode(errors="replace").strip()
    if not text:
        return ""
    return f": {text[-2000:]}"
