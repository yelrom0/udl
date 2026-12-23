"""
-------------------
- test_servers.py -
-------------------

udl's servers for real, each in its own process, as a user (or an AI agent) runs them: `udl
serve` (Granian, with the MCP server at /mcp) and `udl mcp` (stdio), downloading from the local
fixture site
"""

# System Imports
import asyncio
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

# Package Imports
import httpx
import pytest
from mcp import Client, StdioServerParameters

# Local Imports
from support.fixture_site import FixtureSite, Page
from udl.config import Settings
from udl.core.models import ConfigInfo, DownloadBatch, DownloadList, ProbeReport
from udl.core.operations import Operation
from udl.db.models import JobStatus
from udl.interfaces.api.app import create_app
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.records import AgentSession, Chat, SessionRecords
from udl.plugins.runners.base import SessionRef


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def write_config(tmp_path: Path, port: int) -> Path:
    config = tmp_path / "config.toml"
    config.write_text(
        f'download_dir = "{tmp_path / "downloads"}"\n'
        'probe_order = ["http", "yt-dlp", "gallery-dl", "scraper"]\n'
        f'[api]\nport = {port}\nallowed_output_roots = ["{tmp_path}"]\n'
        '[[db.connections]]\nname = "local"\nplugin = "memory"\nurl = "memory://"\n'
    )
    return config


@dataclass
class Served:
    url: str
    process: subprocess.Popen[bytes]
    log: Path


@pytest.fixture
def served(tmp_path: Path) -> Iterator[Served]:
    """`udl serve` on a free port, until the test ends (then stopped with Ctrl-C)."""
    port = free_port()
    log = tmp_path / "serve.log"
    with log.open("wb") as output:
        process = subprocess.Popen(  # noqa: S603 - the interpreter running the tests
            [sys.executable, "-m", "udl", "--config", str(write_config(tmp_path, port)), "serve"],
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 30
    while True:
        try:
            httpx.get(f"{url}/openapi.json", timeout=1).raise_for_status()
            break
        except httpx.HTTPError:
            if process.poll() is not None or time.monotonic() > deadline:
                process.kill()
                pytest.fail(f"udl serve did not start:\n{log.read_text()}")
            time.sleep(0.1)
    yield Served(url, process, log)
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        pytest.fail(f"udl serve did not stop on Ctrl-C:\n{log.read_text()}")


def test_udl_serve_serves_the_api(served: Served) -> None:
    response = httpx.get(f"{served.url}/config")

    assert response.status_code == 200
    assert ConfigInfo.model_validate(response.json()).settings.api.port == int(
        served.url.rsplit(":", 1)[1]
    )


def test_udl_serve_downloads(served: Served, fixture_site: FixtureSite, tmp_path: Path) -> None:
    response = httpx.post(
        f"{served.url}/downloads",
        params={"wait": True},
        json={"urls": [fixture_site.url(Page.DIRECT_FILE)], "output_dir": str(tmp_path / "out")},
        timeout=30,
    )

    assert response.status_code == 200, response.text
    [job] = DownloadBatch.model_validate(response.json()).jobs
    assert job.status is JobStatus.FINISHED, job.error
    assert [p.read_bytes() for p in job.files] == [fixture_site.content(Page.DIRECT_FILE)]


def test_udl_serve_stops_on_ctrl_c(served: Served) -> None:
    served.process.send_signal(signal.SIGINT)

    assert served.process.wait(timeout=30) == 0


class _StreamClient:
    """A client on a live stream, in its own thread, until the server ends it."""

    def __init__(self, url: str, path: str, *, headers: dict[str, str] | None = None) -> None:
        self.url = url
        self.path = path
        self.headers = headers or {}
        self.ready = threading.Event()
        self.ended = threading.Event()
        self.lines: list[str] = []
        self.status: int | None = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self.thread.start()
        assert self.ready.wait(10), f"the stream {self.path} never answered"

    def _run(self) -> None:
        try:
            with httpx.stream(
                "GET", f"{self.url}{self.path}", headers=self.headers, timeout=60
            ) as response:
                self.status = response.status_code
                self.ready.set()
                for line in response.iter_lines():
                    if line:
                        self.lines.append(line)
        finally:
            self.ended.set()


def _wait_heard(client: _StreamClient, what: str) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if any(what in line for line in client.lines):
            return
        time.sleep(0.02)
    raise AssertionError(f"the stream never heard {what}: {client.lines!r}")


def test_a_client_on_the_events_stream_does_not_hold_up_stopping(served: Served) -> None:
    client = _StreamClient(served.url, "/events/stream")
    client.start()
    assert client.status == 200
    httpx.post(
        f"{served.url}/events",
        json={"type": "custom.ping", "data": {}, "dedupe_key": "one"},
        timeout=5,
    ).raise_for_status()
    _wait_heard(client, "custom.ping")

    served.process.send_signal(signal.SIGTERM)
    code = served.process.wait(timeout=20)

    assert code == 0
    assert client.ended.wait(2), "the live stream did not end"


def _seed_stream_records(config: Path) -> tuple[uuid.UUID, uuid.UUID]:
    """A session and a chat in the config's SQLite database, so both streams answer 200."""
    settings = Settings.load(config)
    app = create_app(settings)

    async def seed() -> tuple[uuid.UUID, uuid.UUID]:
        async with app.router.lifespan_context(app):
            service = app.state.service
            records = AppRecords(service.db)
            session = await SessionRecords(records).save_session(
                AgentSession(
                    agent="boss",
                    ref=SessionRef(runner="fake", id="one", cwd="/work/udl", host="local"),
                )
            )
            chat = await records.save(Chat(owner="human:owner", runner="fake"))
            return session.id, chat.id

    return asyncio.run(seed())


@pytest.fixture
def served_with_streams(tmp_path: Path) -> Iterator[tuple[Served, uuid.UUID, uuid.UUID]]:
    port = free_port()
    db_path = tmp_path / "udl.db"
    config = tmp_path / "config.toml"
    config.write_text(
        f'download_dir = "{tmp_path / "downloads"}"\n'
        'probe_order = ["http", "yt-dlp", "gallery-dl", "scraper"]\n'
        f'[api]\nport = {port}\nallowed_output_roots = ["{tmp_path}"]\n'
        '[[db.connections]]\nname = "local"\nplugin = "sqlite"\n'
        f'url = "sqlite+aiosqlite:///{db_path}"\n'
        "[automations]\nenabled = false\n"
    )
    session, chat = _seed_stream_records(config)
    log = tmp_path / "serve.log"
    with log.open("wb") as output:
        process = subprocess.Popen(  # noqa: S603 - the interpreter running the tests
            [sys.executable, "-m", "udl", "--config", str(config), "serve"],
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                httpx.get(f"{url}/openapi.json", timeout=1).raise_for_status()
                break
            except httpx.HTTPError:
                if process.poll() is not None or time.monotonic() > deadline:
                    process.kill()
                    pytest.fail(f"udl serve did not start:\n{log.read_text()}")
                time.sleep(0.1)
        yield Served(url, process, log), session, chat
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                pytest.fail(f"udl serve did not stop on Ctrl-C:\n{log.read_text()}")


def test_every_live_stream_ends_before_shutdown(
    served_with_streams: tuple[Served, uuid.UUID, uuid.UUID],
) -> None:
    served, session, chat = served_with_streams
    clients = [
        _StreamClient(served.url, "/events/stream"),
        _StreamClient(served.url, "/events/stream"),
        _StreamClient(served.url, f"/orch/sessions/{session}/stream"),
        _StreamClient(served.url, f"/orch/chats/{chat}/stream"),
    ]
    for client in clients:
        client.start()
    httpx.post(
        f"{served.url}/events",
        json={"type": "custom.ping", "data": {}, "dedupe_key": "every-stream"},
        timeout=5,
    ).raise_for_status()
    _wait_heard(clients[0], "custom.ping")
    time.sleep(0.2)  # (the orch streams have taken their bus listeners)

    served.process.send_signal(signal.SIGTERM)

    assert served.process.wait(timeout=20) == 0
    assert all(client.status == 200 for client in clients)
    assert all(client.ended.wait(2) for client in clients)


def test_a_download_events_stream_does_not_hold_up_stopping(
    served: Served, fixture_site: FixtureSite, tmp_path: Path
) -> None:
    response = httpx.post(
        f"{served.url}/downloads",
        json={"urls": [fixture_site.url(Page.SLOW_FILE)], "output_dir": str(tmp_path / "out")},
        timeout=5,
    )
    assert response.status_code == 202, response.text
    job = DownloadBatch.model_validate(response.json()).jobs[0]
    client = _StreamClient(served.url, f"/downloads/{job.id}/events")
    client.start()
    assert client.status == 200

    served.process.send_signal(signal.SIGTERM)
    code = served.process.wait(timeout=20)

    assert code == 0
    assert client.ended.wait(2), "the download stream did not end"


def test_a_waiting_download_request_gets_a_503_when_stopping(
    served: Served, fixture_site: FixtureSite, tmp_path: Path
) -> None:
    result: dict[str, object] = {}

    def wait_for_download() -> None:
        response = httpx.post(
            f"{served.url}/downloads",
            params={"wait": "true"},
            json={"urls": [fixture_site.url(Page.SLOW_FILE)], "output_dir": str(tmp_path / "out")},
            timeout=60,
        )
        result["status"] = response.status_code
        result["body"] = response.json()

    waiting = threading.Thread(target=wait_for_download, daemon=True)
    waiting.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        listed = httpx.get(f"{served.url}/downloads", timeout=5)
        if listed.status_code == 200:
            downloads = DownloadList.model_validate(listed.json()).downloads
            if any(download.status is JobStatus.RUNNING for download in downloads):
                break
        time.sleep(0.05)
    else:
        pytest.fail("the slow download never started")

    served.process.send_signal(signal.SIGTERM)
    code = served.process.wait(timeout=20)
    waiting.join(timeout=2)

    assert code == 0
    assert result.get("status") == 503
    assert "stopping" in str(result.get("body"))


def test_the_lifespan_shutdown_runs_when_stopping_with_a_download_running(
    tmp_path: Path, fixture_site: FixtureSite
) -> None:
    port = free_port()
    db_path = tmp_path / "udl.db"
    config = tmp_path / "config.toml"
    config.write_text(
        f'download_dir = "{tmp_path / "downloads"}"\n'
        'probe_order = ["http", "yt-dlp", "gallery-dl", "scraper"]\n'
        f'[api]\nport = {port}\nallowed_output_roots = ["{tmp_path}"]\n'
        '[[db.connections]]\nname = "local"\nplugin = "sqlite"\n'
        f'url = "sqlite+aiosqlite:///{db_path}"\n'
    )
    log = tmp_path / "serve.log"
    with log.open("wb") as output:
        process = subprocess.Popen(  # noqa: S603 - the interpreter running the tests
            [sys.executable, "-m", "udl", "--config", str(config), "serve"],
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                httpx.get(f"{url}/openapi.json", timeout=1).raise_for_status()
                break
            except httpx.HTTPError:
                if process.poll() is not None or time.monotonic() > deadline:
                    pytest.fail(f"udl serve did not start:\n{log.read_text()}")
                time.sleep(0.1)
        response = httpx.post(
            f"{url}/downloads",
            json={"urls": [fixture_site.url(Page.SLOW_FILE)], "output_dir": str(tmp_path / "out")},
            timeout=5,
        )
        assert response.status_code == 202, response.text
        job = DownloadBatch.model_validate(response.json()).jobs[0]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            listed = httpx.get(f"{url}/downloads", timeout=5)
            if listed.status_code == 200:
                downloads = DownloadList.model_validate(listed.json()).downloads
                if any(
                    download.id == job.id and download.status is JobStatus.RUNNING
                    for download in downloads
                ):
                    break
            time.sleep(0.05)
        else:
            pytest.fail("the slow download never started")
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=20) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=20)
    import sqlite3

    connection = sqlite3.connect(db_path)
    try:
        rows = connection.execute(
            "select status from download_record where id = ?", (job.id.hex,)
        ).fetchall()
    finally:
        connection.close()
    assert rows, "the download record was not saved"
    assert rows[0][0] == JobStatus.CANCELLED


def test_with_nobody_listening_stopping_stays_fast_and_a_second_sigterm_changes_nothing(
    served: Served,
) -> None:
    served.process.send_signal(signal.SIGTERM)
    served.process.send_signal(signal.SIGTERM)

    assert served.process.wait(timeout=20) == 0


def test_an_open_mcp_stream_does_not_hold_up_stopping(served: Served) -> None:
    initialized = httpx.post(
        f"{served.url}/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
        headers={"Accept": "application/json, text/event-stream"},
        timeout=5,
    )
    initialized.raise_for_status()
    session = initialized.headers["mcp-session-id"]
    stream = _StreamClient(
        served.url,
        "/mcp",
        headers={"Accept": "text/event-stream", "Mcp-Session-Id": session},
    )
    stream.start()
    assert stream.status == 200

    served.process.send_signal(signal.SIGTERM)

    assert served.process.wait(timeout=20) == 0
    assert stream.ended.wait(2), "the MCP stream did not end"


def served_operations() -> list[Operation]:
    """Every operation a udl on the installed plugins has (its own, and each plugin's)."""
    return [op for op in create_app(Settings()).state.service.operations if op.hints.mcp]


async def test_udl_serve_serves_the_mcp_server_at_mcp(
    served: Served, fixture_site: FixtureSite
) -> None:
    async with Client(f"{served.url}/mcp") as client:
        tools = await client.list_tools()
        result = await client.call_tool("probe_url", {"url": fixture_site.url(Page.VIDEO)})

    assert {tool.name for tool in tools.tools} == {op.name for op in served_operations()}
    assert not result.is_error, result.content
    report = ProbeReport.model_validate(result.structured_content)
    assert [(r.tool, r.ok) for r in report.results] == [("http", False), ("yt-dlp", True)]


async def test_udl_mcp_serves_an_agent_on_stdio(tmp_path: Path, fixture_site: FixtureSite) -> None:
    config = write_config(tmp_path, free_port())
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "udl", "--config", str(config), "mcp"],
        env=dict(os.environ),  # (the tests' own dirs, not the user's)
    )

    async with Client(server) as client:
        result = await client.call_tool("download", {"urls": [fixture_site.url(Page.DIRECT_FILE)]})

    assert not result.is_error, result.content
    [job] = DownloadBatch.model_validate(result.structured_content).jobs
    assert job.status is JobStatus.FINISHED, job.error
    assert [p.read_bytes() for p in job.files] == [fixture_site.content(Page.DIRECT_FILE)]
