"""
----------------
- test_worker.py -
----------------

The downloader worker (61.7): its chosen environment, its bounded protocol, cookies over the
pipe, and that it ends when its parent does.
"""

# System Imports
import asyncio
import json
import logging
import time
from collections.abc import Mapping
from pathlib import Path

# Package Imports
import pytest
from pydantic import JsonValue, SecretStr

# Local Imports
from support.fixture_site import COOKIE_NAME, COOKIE_VALUE, FixtureSite, Page
from udl.errors import DownloadError
from udl.plugins.downloaders import worker
from udl.plugins.downloaders.base import CancelToken, Cookie, DownloadContext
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
        code = await asyncio.wait_for(process.wait(), timeout=5)
    finally:
        if process.returncode is None:
            process.terminate()
            await process.wait()
    assert code == 0
    assert time.monotonic() - start < 5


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
