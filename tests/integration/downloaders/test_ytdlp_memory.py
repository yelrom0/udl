"""
------------------------
- test_ytdlp_memory.py -
------------------------

A website cannot fill udl's memory through yt-dlp (61.7): yt-dlp and gallery-dl run in workers
of their own, with a memory limit and with only the chosen environment.
"""

# System Imports
import asyncio
import socket
import threading
import time
import zlib
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.fixture_site import SITE_DIR, FixtureSite, Page
from support.gallerydl_extractors import EXTRACTORS
from udl.errors import Cancelled, DownloadError
from udl.plugins.downloaders.base import (
    CancelToken,
    DownloadContext,
    DownloadProgress,
    ProbeContext,
)
from udl.plugins.downloaders.gallerydl import (
    GalleryDlDownloader,
    GalleryDlMode,
    GalleryDlOptions,
)
from udl.plugins.downloaders.worker import WorkerApiFailed
from udl.plugins.downloaders.ytdlp import YtDlpDownloader

_NEGATIVE_CHUNK_MB = 200
_NEGATIVE_CHUNK = b"x" * (1024 * 1024)


def _rss_mb() -> float:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024
    raise AssertionError("VmRSS is missing")


@contextmanager
def _peak_rss() -> Generator[list[float]]:
    """The highest RSS rise (MB) seen while the block runs (Linux only)."""
    if not Path("/proc/self/status").exists():
        pytest.skip("no /proc/self/status on this platform")
    start = _rss_mb()
    peak = [0.0]
    stop = threading.Event()

    def sample() -> None:
        while not stop.is_set():
            peak[0] = max(peak[0], _rss_mb() - start)
            time.sleep(0.005)

    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    try:
        yield peak
    finally:
        stop.set()
        thread.join(timeout=1)


class RawSite:
    """A raw HTTP server for answers that are not polite (bad chunks, endless pages)."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(8)
        self.port = int(self._socket.getsockname()[1])
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def close(self) -> None:
        self._stop.set()
        self._socket.close()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._socket.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        with conn:
            try:
                request = b""
                while b"\r\n\r\n" not in request:
                    part = conn.recv(4096)
                    if not part:
                        return
                    request += part
                method, path_bytes, _ = request.split(b" ", 2)
                path = path_bytes.decode()
                if path == "/negative-chunk":
                    self._negative_chunk(conn)
                elif path == "/endless-page":
                    self._endless_page(conn)
                elif path == "/gzip-parts":
                    self._gzip_parts(conn)
                elif path == "/udltest/hostile":
                    self._endless_page(conn)
                elif path == "/playlist":
                    self._playlist(conn, method)
                elif path == "/media/sample.mp4":
                    self._sample(conn, method)
                else:
                    conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass

    def _playlist(self, conn: socket.socket, method: bytes) -> None:
        body = (
            b"<html><body>" + b'<video src="/media/sample.mp4"></video>' * 2000 + b"</body></html>"
        )
        self._respond(conn, "text/html", body, method)

    def _sample(self, conn: socket.socket, method: bytes) -> None:
        data = (SITE_DIR / "media" / "sample.mp4").read_bytes()
        self._respond(conn, "video/mp4", data, method)

    def _respond(self, conn: socket.socket, content_type: str, body: bytes, method: bytes) -> None:
        conn.sendall(
            f"HTTP/1.1 200 OK\r\nContent-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        )
        if method != b"HEAD":
            conn.sendall(body)

    def _headers(self, conn: socket.socket, content_type: str) -> None:
        conn.sendall(
            f"HTTP/1.1 200 OK\r\nContent-Type: {content_type}\r\n"
            "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n".encode()
        )

    def _negative_chunk(self, conn: socket.socket) -> None:
        self._headers(conn, "text/html")
        conn.sendall(b"-1\r\n")
        for _ in range(_NEGATIVE_CHUNK_MB):
            if self._stop.is_set():
                return
            conn.sendall(_NEGATIVE_CHUNK)

    def _endless_page(self, conn: socket.socket) -> None:
        self._headers(conn, "text/html")
        start = b"<html><head><title>endless</title></head><body>"
        conn.sendall(f"{len(start):x}\r\n".encode() + start + b"\r\n")
        chunk = b"a" * 65536
        frame = f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n"
        while not self._stop.is_set():
            conn.sendall(frame)

    def _gzip_parts(self, conn: socket.socket) -> None:
        # A gzip bomb: a small compressed answer that expands to hundreds of megabytes.
        conn.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
            b"Content-Encoding: gzip\r\nTransfer-Encoding: chunked\r\n"
            b"Connection: close\r\n\r\n"
        )
        compressor = zlib.compressobj(wbits=16 + zlib.MAX_WBITS)
        chunk = (b"<div>" + b"x" * 100 + b"</div>") * 1000
        for _ in range(6000):
            if self._stop.is_set():
                return
            data = compressor.compress(chunk)
            if data:
                conn.sendall(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        tail = compressor.flush()
        conn.sendall(f"{len(tail):x}\r\n".encode() + tail + b"\r\n0\r\n\r\n")


@pytest.fixture
def raw_site() -> Generator[RawSite]:
    site = RawSite()
    yield site
    site.close()


async def test_a_negative_chunk_size_cannot_fill_udls_memory(
    raw_site: RawSite, tmp_path: Path
) -> None:
    ctx = DownloadContext(url=raw_site.url("/negative-chunk"), output_dir=tmp_path)
    with _peak_rss() as peak, pytest.raises(DownloadError):
        await YtDlpDownloader().download(ctx)
    assert peak[0] < 100, f"udl's RSS rose by {peak[0]:.0f} MB"


async def test_an_endless_page_cannot_fill_udls_memory(raw_site: RawSite, tmp_path: Path) -> None:
    ctx = DownloadContext(url=raw_site.url("/endless-page"), output_dir=tmp_path)
    with _peak_rss() as peak, pytest.raises(DownloadError, match="ran out of memory"):
        await asyncio.wait_for(YtDlpDownloader().download(ctx), timeout=30)
    assert peak[0] < 100, f"udl's RSS rose by {peak[0]:.0f} MB"


async def test_a_gzip_page_of_many_parts_cannot_fill_udls_memory(
    raw_site: RawSite, tmp_path: Path
) -> None:
    ctx = DownloadContext(url=raw_site.url("/gzip-parts"), output_dir=tmp_path)
    with _peak_rss() as peak, pytest.raises(DownloadError, match="ran out of memory"):
        await YtDlpDownloader().download(ctx)
    assert peak[0] < 100, f"udl's RSS rose by {peak[0]:.0f} MB"


async def test_a_normal_large_file_downloads_with_progress_and_can_be_cancelled(
    fixture_site: FixtureSite, tmp_path: Path
) -> None:
    progress: list[DownloadProgress] = []
    token = CancelToken()

    def report(update: DownloadProgress) -> None:
        progress.append(update)
        if update.downloaded_bytes > 0:
            token.cancel()

    ctx = DownloadContext(
        url=fixture_site.url(Page.SLOW_FILE),
        output_dir=tmp_path,
        cancel=token,
        progress=report,
    )
    with pytest.raises(Cancelled):
        await asyncio.wait_for(YtDlpDownloader().download(ctx), timeout=30)
    assert progress, "the download reported no progress"


async def test_a_probe_runs_in_a_worker_too(fixture_site: FixtureSite) -> None:
    result = await YtDlpDownloader().probe(ProbeContext(url=fixture_site.url(Page.VIDEO)))
    assert result.ok


async def test_a_playlist_of_2000_entries_probes_in_the_worker(
    raw_site: RawSite,
) -> None:
    with _peak_rss() as peak:
        result = await asyncio.wait_for(
            YtDlpDownloader().probe(ProbeContext(url=raw_site.url("/playlist"))), timeout=30
        )
    assert result.ok
    assert len(result.media) == 2000
    assert peak[0] < 100, f"udl's RSS rose by {peak[0]:.0f} MB"


def _gallery_dl(mode: GalleryDlMode) -> GalleryDlDownloader:
    return GalleryDlDownloader(
        GalleryDlOptions(mode=mode, config={"extractor": {"module-sources": [str(EXTRACTORS)]}})
    )


async def test_gallery_dl_api_hostile_answer_cannot_fill_udls_memory(
    raw_site: RawSite,
) -> None:
    with _peak_rss() as peak:
        result = await asyncio.wait_for(
            _gallery_dl(GalleryDlMode.IN_PROCESS).probe(
                ProbeContext(url=raw_site.url("/udltest/hostile"))
            ),
            timeout=60,
        )
    assert not result.ok
    assert result.error is not None
    assert "ran out of memory" in result.error.message
    assert peak[0] < 100, f"udl's RSS rose by {peak[0]:.0f} MB"


async def test_gallery_dl_subprocess_hostile_answer_cannot_fill_udls_memory(
    raw_site: RawSite, tmp_path: Path
) -> None:
    ctx = DownloadContext(url=raw_site.url("/udltest/hostile"), output_dir=tmp_path)
    with _peak_rss() as peak, pytest.raises(DownloadError):
        await asyncio.wait_for(_gallery_dl(GalleryDlMode.SUBPROCESS).download(ctx), timeout=60)
    assert peak[0] < 100, f"udl's RSS rose by {peak[0]:.0f} MB"


async def test_gallery_dl_api_error_then_hostile_command_line_stays_limited(
    raw_site: RawSite, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail_worker(*_args: object, **_kwargs: object) -> None:
        raise WorkerApiFailed("boom")

    monkeypatch.setattr("udl.plugins.downloaders.gallerydl.run_worker", fail_worker)
    ctx = DownloadContext(url=raw_site.url("/udltest/hostile"), output_dir=tmp_path)
    with _peak_rss() as peak, pytest.raises(DownloadError):
        await asyncio.wait_for(_gallery_dl(GalleryDlMode.IN_PROCESS).download(ctx), timeout=60)
    assert peak[0] < 100, f"udl's RSS rose by {peak[0]:.0f} MB"


async def test_gallery_dl_too_long_output_is_a_download_error(
    fixture_site: FixtureSite,
) -> None:
    with _peak_rss() as peak:
        result = await asyncio.wait_for(
            _gallery_dl(GalleryDlMode.SUBPROCESS).probe(
                ProbeContext(url=fixture_site.url("/udltest/long"))
            ),
            timeout=60,
        )
    assert not result.ok
    assert result.error is not None
    assert "longer than" in result.error.message
    assert peak[0] < 100, f"udl's RSS rose by {peak[0]:.0f} MB"


async def test_gallery_dl_command_line_has_no_secret_environment(
    fixture_site: FixtureSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UDL_SECRET_TEST", "a-secret")
    result = await _gallery_dl(GalleryDlMode.SUBPROCESS).probe(
        ProbeContext(url=fixture_site.url("/udltest/env"))
    )
    assert result.ok
    assert result.title == "missing"
