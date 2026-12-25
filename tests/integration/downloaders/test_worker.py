"""
----------------
- test_worker.py -
----------------

The downloader worker (61.7): its chosen environment, its bounded protocol, cookies over the
pipe, and that it ends when its parent does.
"""

# System Imports
import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
import time
from collections.abc import Mapping
from pathlib import Path

# Package Imports
import pytest
from pydantic import JsonValue, SecretStr

# Local Imports
from support.fixture_site import COOKIE_NAME, COOKIE_VALUE, FixtureSite, Page
from udl.errors import Cancelled, DownloadError
from udl.plugins.downloaders import worker
from udl.plugins.downloaders.base import CancelToken, Cookie, DownloadContext, ProbeContext
from udl.plugins.downloaders.gallerydl import GalleryDlDownloader
from udl.plugins.downloaders.worker import (
    WORKER_LINE_LIMIT,
    WORKER_MEMORY_LIMIT,
    run_worker,
    spawn_worker_process,
    worker_env,
)
from udl.plugins.downloaders.ytdlp import YtDlpDownloader


def _fake_worker(tmp_path: Path, body: str) -> None:
    (tmp_path / "fake_worker.py").write_text(body)


def test_the_workers_environment_is_chosen_not_inherited() -> None:
    env = worker_env(
        {
            "PATH": "/usr/bin",
            "HOME": "/home/alice",
            "LANG": "en_AU.UTF-8",
            "LC_ALL": "en_AU.UTF-8",
            "HTTP_PROXY": "http://proxy:8080",
            "SSL_CERT_FILE": "/etc/certs",
            "UDL_DATABASE_PASSWORD": "db-secret",
            "UDL_API_KEY": "api-secret",
            "OPENCODE_SESSION_ID": "ses-secret",
            "PYTHONPATH": "/somewhere",
            "AWS_SECRET_ACCESS_KEY": "aws-secret",
        }
    )
    assert env == {
        "PATH": "/usr/bin",
        "HOME": "/home/alice",
        "LANG": "en_AU.UTF-8",
        "LC_ALL": "en_AU.UTF-8",
        "HTTP_PROXY": "http://proxy:8080",
        "SSL_CERT_FILE": "/etc/certs",
    }


async def test_a_worker_gets_the_chosen_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_worker(
        tmp_path,
        """
import json, os, sys
sys.stdin.buffer.readline()
result = {"env": dict(os.environ)}
sys.stdout.write(json.dumps({"type": "result", "result": result}) + "\\n")
""",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(worker, "WORKER_MODULE", "fake_worker")
    monkeypatch.setenv("UDL_DATABASE_PASSWORD", "db-secret")
    monkeypatch.setenv("UDL_API_KEY", "api-secret")
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses-secret")
    result = await run_worker("yt-dlp", {"x": 1}, cancel=CancelToken())
    env = result["env"]
    assert isinstance(env, dict)
    assert "PATH" in env
    assert "UDL_DATABASE_PASSWORD" not in env
    assert "UDL_API_KEY" not in env
    assert "OPENCODE_SESSION_ID" not in env


async def test_a_worker_line_larger_than_the_limit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_worker(
        tmp_path,
        f"""
import sys
sys.stdin.buffer.readline()
sys.stdout.write("x" * ({WORKER_LINE_LIMIT} + 100) + "\\n")
sys.stdout.flush()
""",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(worker, "WORKER_MODULE", "fake_worker")
    with pytest.raises(DownloadError, match="longer than"):
        await run_worker("yt-dlp", {"x": 1}, cancel=CancelToken())


async def test_cookies_go_over_the_pipe_never_argv_or_the_log(
    fixture_site: FixtureSite,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    async def record(
        module: str, *, env: Mapping[str, str], line_limit: int
    ) -> asyncio.subprocess.Process:
        calls.append((module, dict(env)))
        return await spawn_worker_process(module, env=env, line_limit=line_limit)

    monkeypatch.setattr(worker, "spawn_worker_process", record)
    cookie = Cookie(
        name=COOKIE_NAME,
        value=SecretStr(COOKIE_VALUE),
        domain="localhost",
    )
    ctx = DownloadContext(
        url=fixture_site.url(Page.PRIVATE_FILE),
        output_dir=tmp_path,
        cookies=[cookie],
    )
    with caplog.at_level(logging.DEBUG, logger="udl"):
        result = await YtDlpDownloader().download(ctx)
    assert [file.read_bytes() for file in result.files] == [fixture_site.content(Page.PRIVATE_FILE)]
    assert calls
    for module, env in calls:
        assert COOKIE_VALUE not in module
        assert COOKIE_VALUE not in repr(env)
    assert COOKIE_VALUE not in caplog.text


async def test_gallery_dl_cookies_go_over_the_pipe_never_argv_or_the_log(
    fixture_site: FixtureSite,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    async def record(
        module: str, *, env: Mapping[str, str], line_limit: int
    ) -> asyncio.subprocess.Process:
        calls.append((module, dict(env)))
        return await spawn_worker_process(module, env=env, line_limit=line_limit)

    monkeypatch.setattr(worker, "spawn_worker_process", record)
    cookie = Cookie(
        name=COOKIE_NAME,
        value=SecretStr(COOKIE_VALUE),
        domain="localhost",
    )
    ctx = DownloadContext(
        url=fixture_site.url(Page.PRIVATE_FILE),
        output_dir=tmp_path,
        cookies=[cookie],
    )
    with caplog.at_level(logging.DEBUG, logger="udl"):
        result = await GalleryDlDownloader().download(ctx)
    assert [file.read_bytes() for file in result.files] == [fixture_site.content(Page.PRIVATE_FILE)]
    assert calls
    for module, env in calls:
        assert COOKIE_VALUE not in module
        assert COOKIE_VALUE not in repr(env)
    assert COOKIE_VALUE not in caplog.text


async def test_a_worker_ends_when_its_stdin_closes(
    fixture_site: FixtureSite, tmp_path: Path
) -> None:
    envelope: dict[str, JsonValue] = {
        "tool": "yt-dlp",
        "request": {
            "action": "download",
            "url": fixture_site.url(Page.SLOW_FILE),
            "headers": {},
            "cookies": [],
            "options": {},
            "output_dir": str(tmp_path),
        },
        "limits": {"memory_bytes": WORKER_MEMORY_LIMIT},
    }
    process = await spawn_worker_process(
        "udl.plugins.downloaders._worker", env=worker_env(), line_limit=WORKER_LINE_LIMIT + 2
    )
    assert process.stdin is not None
    process.stdin.write(json.dumps(envelope).encode() + b"\n")
    await process.stdin.drain()
    start = time.monotonic()
    process.stdin.close()
    try:
        await asyncio.wait_for(process.wait(), timeout=5)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode is not None
    assert time.monotonic() - start < 5


async def _wait_for_pid(path: Path) -> int:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if await asyncio.to_thread(path.exists):
            text = await asyncio.to_thread(path.read_text)
            if text.strip():
                return int(text)
        await asyncio.sleep(0.05)
    raise AssertionError(f"no child pid written to {path}")


async def _wait_gone(pid: int, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        await asyncio.sleep(0.05)
    return False


async def test_cancelling_a_worker_ends_its_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "child.pid"
    _fake_worker(
        tmp_path,
        f"""
import subprocess, sys, time
sys.stdin.buffer.readline()
child = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
open({str(pid_file)!r}, "w").write(str(child.pid))
time.sleep(60)
""",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(worker, "WORKER_MODULE", "fake_worker")
    cancel = CancelToken()
    task = asyncio.create_task(run_worker("yt-dlp", {"x": 1}, cancel=cancel))
    child_pid = await _wait_for_pid(pid_file)
    try:
        cancel.cancel()
        with pytest.raises(Cancelled):
            await task
        assert await _wait_gone(child_pid), "the worker's child outlived the cancelled worker"
    finally:
        if not await _wait_gone(child_pid, 0.1):
            os.kill(child_pid, signal.SIGKILL)


async def test_cancelling_a_worker_gives_its_children_time_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "child.pid"
    marker = tmp_path / "finished"
    child_script = tmp_path / "child.py"
    child_script.write_text(
        "import os, pathlib, signal, time\n"
        "def stop(*_):\n"
        "    time.sleep(0.2)\n"
        f"    pathlib.Path({str(marker)!r}).write_text('done')\n"
        "    raise SystemExit(0)\n"
        "signal.signal(signal.SIGTERM, stop)\n"
        f"tmp = pathlib.Path({str(pid_file) + '.tmp'!r})\n"
        "tmp.write_text(str(os.getpid()))\n"
        f"os.replace(tmp, {str(pid_file)!r})\n"
        "time.sleep(60)\n"
    )
    _fake_worker(
        tmp_path,
        f"""
import subprocess, sys, time
sys.stdin.buffer.readline()
child = subprocess.Popen(
    [sys.executable, {str(child_script)!r}],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
time.sleep(60)
""",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(worker, "WORKER_MODULE", "fake_worker")
    cancel = CancelToken()
    task = asyncio.create_task(run_worker("yt-dlp", {"x": 1}, cancel=cancel))
    child_pid = await _wait_for_pid(pid_file)
    try:
        cancel.cancel()
        with pytest.raises(Cancelled):
            await task
        assert marker.read_text() == "done", "the child was killed before its grace"
        assert await _wait_gone(child_pid)
    finally:
        if not await _wait_gone(child_pid, 0.1):
            os.kill(child_pid, signal.SIGKILL)


async def test_a_sigkilled_parents_worker_ends_its_children(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    worker_pid_file = tmp_path / "worker.pid"
    child_script = tmp_path / "child.py"
    child_script.write_text(
        "import os, pathlib, signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"tmp = pathlib.Path({str(pid_file) + '.tmp'!r})\n"
        "tmp.write_text(str(os.getpid()))\n"
        f"os.replace(tmp, {str(pid_file)!r})\n"
        "time.sleep(60)\n"
    )
    _fake_worker(
        tmp_path,
        f"""
import os, signal, subprocess, sys, threading, time
from udl.plugins.downloaders import _worker
signal.signal(signal.SIGTERM, lambda *_: None)
child = subprocess.Popen(
    [sys.executable, {str(child_script)!r}],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
threading.Thread(target=_worker._watch_stdin, daemon=True).start()
open({str(worker_pid_file)!r}, "w").write(str(os.getpid()))
while True:
    time.sleep(1)
""",
    )
    parent = tmp_path / "parent.py"
    parent.write_text(
        """
import asyncio
from udl.plugins.downloaders.worker import (
    WORKER_LINE_LIMIT, spawn_worker_process, worker_env,
)

async def main():
    await spawn_worker_process(
        "fake_worker", env=worker_env(), line_limit=WORKER_LINE_LIMIT + 2
    )
    await asyncio.Event().wait()

asyncio.run(main())
"""
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        str(parent),
        cwd=tmp_path,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    child_pid = 0
    worker_pid = 0
    try:
        worker_pid = await _wait_for_pid(worker_pid_file)
        child_pid = await _wait_for_pid(pid_file)
        proc.kill()
        await proc.wait()
        assert await _wait_gone(worker_pid), "the worker outlived its killed parent"
        assert await _wait_gone(child_pid), "the worker's child outlived the killed parent"
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        for pid in (worker_pid, child_pid):
            if pid and not await _wait_gone(pid, 0.1):
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)


async def test_a_workers_long_log_line_is_clipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _fake_worker(
        tmp_path,
        """
import json, sys
sys.stdin.buffer.readline()
sys.stdout.write(json.dumps({"type": "log", "level": "warning", "message": "x" * 5000}) + "\\n")
sys.stdout.write(json.dumps({"type": "result", "result": {}}) + "\\n")
sys.stdout.flush()
""",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(worker, "WORKER_MODULE", "fake_worker")
    with caplog.at_level(logging.DEBUG, logger="udl"):
        await run_worker("yt-dlp", {"x": 1}, cancel=CancelToken())
    assert caplog.records
    assert all(len(record.getMessage()) <= 2000 for record in caplog.records)


async def test_an_invalid_ytdlp_result_is_a_download_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_worker(
        tmp_path,
        """
import json, sys
sys.stdin.buffer.readline()
sys.stdout.write(json.dumps({"type": "result", "result": {"unexpected": 1}}) + "\\n")
sys.stdout.flush()
""",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(worker, "WORKER_MODULE", "fake_worker")
    result = await YtDlpDownloader().probe(ProbeContext(url="http://localhost/x"))
    assert not result.ok
    assert result.error is not None
    assert "invalid result" in result.error.message


async def test_the_worker_memory_limit_is_soft_and_inherited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_worker(
        tmp_path,
        """
import json, resource, subprocess, sys
sys.stdin.buffer.readline()
from udl.plugins.downloaders._worker import _set_limit
_set_limit(512 * 1024 * 1024)
code = "import json, resource; print(json.dumps(resource.getrlimit(resource.RLIMIT_DATA)))"
soft, hard = json.loads(subprocess.check_output([sys.executable, "-c", code], text=True))
message = {"type": "result", "result": {"soft": soft, "hard": str(hard)}}
sys.stdout.write(json.dumps(message) + "\\n")
""",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(worker, "WORKER_MODULE", "fake_worker")
    result = await run_worker("yt-dlp", {"x": 1}, cancel=CancelToken())
    assert result["soft"] == 512 * 1024 * 1024
    assert result["hard"] != str(512 * 1024 * 1024)


async def test_a_workers_children_end_after_a_normal_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "child.pid"
    child_script = tmp_path / "child.py"
    child_script.write_text(
        "import os, pathlib, signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"tmp = pathlib.Path({str(pid_file) + '.tmp'!r})\n"
        "tmp.write_text(str(os.getpid()))\n"
        f"os.replace(tmp, {str(pid_file)!r})\n"
        "time.sleep(60)\n"
    )
    _fake_worker(
        tmp_path,
        f"""
import json, os, subprocess, sys, time
sys.stdin.buffer.readline()
subprocess.Popen(
    [sys.executable, {str(child_script)!r}],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
deadline = time.monotonic() + 5
while not os.path.exists({str(pid_file)!r}) and time.monotonic() < deadline:
    time.sleep(0.01)
sys.stdout.write(json.dumps({{"type": "result", "result": {{}}}}) + "\\n")
sys.stdout.flush()
""",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(worker, "WORKER_MODULE", "fake_worker")
    child_pid = 0
    try:
        result = await run_worker("yt-dlp", {"x": 1}, cancel=CancelToken())
        assert result == {}
        child_pid = await _wait_for_pid(pid_file)
        assert await _wait_gone(child_pid), "the worker's child outlived a normal result"
    finally:
        if child_pid and not await _wait_gone(child_pid, 0.1):
            with contextlib.suppress(ProcessLookupError):
                os.kill(child_pid, signal.SIGKILL)


async def _send_to_real_worker(line: bytes) -> tuple[int, str, str]:
    process = await spawn_worker_process(
        "udl.plugins.downloaders._worker", env=worker_env(), line_limit=WORKER_LINE_LIMIT + 2
    )
    assert process.stdin is not None
    assert process.stdout is not None
    assert process.stderr is not None
    process.stdin.write(line)
    await process.stdin.drain()
    first = await process.stdout.readline()
    rest, err = await asyncio.gather(process.stdout.read(), process.stderr.read())
    await process.wait()
    process.stdin.close()
    return process.returncode or 0, (first + rest).decode(), err.decode()


@pytest.mark.parametrize("args", [(), ("other",)])
async def test_the_worker_run_refuses_other_modules(args: tuple[str, ...]) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "udl.plugins.downloaders._worker",
        "--run",
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=worker_env(),
        start_new_session=True,
    )
    out, err = await asyncio.wait_for(process.communicate(), timeout=10)
    assert process.returncode == 2
    assert out == b""
    assert b"only gallery_dl may be run this way" in err


async def test_the_worker_refuses_malformed_input() -> None:
    assert (await _send_to_real_worker(b"not json\n"))[0] == 1
    assert (await _send_to_real_worker(b"[]\n"))[0] == 1


async def test_the_worker_reports_an_invalid_request() -> None:
    code, out, _err = await _send_to_real_worker(b'{"tool":"yt-dlp","request":[]}\n')
    assert code == 0
    answer = json.loads(out)
    assert answer["type"] == "error"
    assert "invalid" in answer["info"]["message"]


async def test_the_worker_reports_an_unknown_downloader_and_honours_zero_memory() -> None:
    code, out, _err = await _send_to_real_worker(
        b'{"tool":"nope","request":{},"limits":{"memory_bytes":0}}\n'
    )
    assert code == 0
    answer = json.loads(out)
    assert answer["type"] == "error"
    assert "unknown downloader 'nope'" in answer["info"]["message"]


async def test_the_worker_reports_a_failed_downloader_setup() -> None:
    code, out, err = await _send_to_real_worker(
        b'{"tool":"gallery-dl","request":{"action":"probe","url":"http://localhost/x",'
        b'"options":{"mode":"nonsense"}}}\n'
    )
    assert code == 0
    answer = json.loads(out)
    assert answer["type"] == "error"
    assert "worker failed" in answer["info"]["message"]
    assert "ValidationError" in err
