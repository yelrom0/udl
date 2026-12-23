"""
----------------
- test_http.py -
----------------

udl's client of a service's API (what integrations are given by default): it says it is udl,
and httpx's errors are the UDLErrors they mean, from the integration

Also the network backend that settles a connect a cancelled request abandoned: the cancel
returns at once, the connect finishes in the background, and its stream is closed (or its
error taken) when it does.
"""

# System Imports
import asyncio
import gc
import ssl
import subprocess
import sys
import warnings
from collections.abc import Iterable

# Package Imports
import anyio
import httpcore
import httpx
import pytest
import respx

# Local Imports
from udl.errors import NetworkError
from udl.http import _Settling, api_client, http_client, settled  # pyright: ignore[reportPrivateUsage]

API = "https://api.example.com/v1/things"


class _Stream(httpcore.AsyncNetworkStream):
    """A network stream that says when it is closed."""

    def __init__(self) -> None:
        self.closed = asyncio.Event()

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:  # noqa: ASYNC109
        return b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:  # noqa: ASYNC109
        return None

    async def aclose(self) -> None:
        self.closed.set()


class _TlsStream(_Stream):
    """A stream whose TLS handshake waits for `release`, and (like httpcore's AnyIOStream)
    does not close itself when the handshake is cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.tls_started = asyncio.Event()
        self.tls_release = asyncio.Event()

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> httpcore.AsyncNetworkStream:
        self.tls_started.set()
        try:
            await self.tls_release.wait()
        except asyncio.CancelledError:
            raise
        return self


class _Stuck(httpcore.AsyncNetworkBackend):
    """A network backend whose connects wait for `release`, then give `stream` or raise `error`."""

    def __init__(
        self,
        *,
        stream: _Stream | None = None,
        error: BaseException | None = None,
    ) -> None:
        self.stream = stream
        self.error = error
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - (httpcore's backend interface)
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        if self.error is not None:
            raise self.error
        assert self.stream is not None
        return self.stream

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109 - (httpcore's backend interface)
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        return await self.connect_tcp(path, 0)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


async def _turns(count: int = 3) -> None:
    """Let the event loop run `count` turns (for callbacks scheduled by finished tasks)."""
    for _ in range(count):
        await asyncio.sleep(0)


async def test_a_cancel_as_a_connect_waits_returns_at_once() -> None:
    """(A request cancelled while its connect never finishes gets CancelledError at once: the
    connect is left running in the background, not waited for.)"""
    inner = _Stuck(stream=_Stream())
    settling = _Settling(inner)
    task = asyncio.create_task(settling.connect_tcp("host", 80))
    await inner.started.wait()

    task.cancel()
    try:
        done, _ = await asyncio.wait({task}, timeout=1)
        assert task in done
        assert task.cancelled()
    finally:
        inner.release.set()
        await asyncio.wait({task}, timeout=1)


async def test_a_cancel_in_an_anyio_scope_returns_at_once() -> None:
    """(Inside an anyio cancel scope — the MCP server's — the scope cancels again on every loop
    turn; a cancel that returned at once exits the scope instead of spinning.)"""
    inner = _Stuck(stream=_Stream())
    settling = _Settling(inner)
    caught: list[bool] = []

    async def connect() -> None:
        with anyio.move_on_after(0) as scope:
            await settling.connect_tcp("host", 80)
        caught.append(scope.cancelled_caught)

    task = asyncio.create_task(connect())
    try:
        done, _ = await asyncio.wait({task}, timeout=1)
        assert task in done
        assert caught == [True]
    finally:
        inner.release.set()
        await asyncio.wait({task}, timeout=1)


async def test_a_connect_that_fails_after_the_cancel_still_gives_cancelled_error() -> None:
    """(A connect that fails while a cancelled request is abandoned gives the request
    CancelledError, not the connect's error, and the loop logs nothing: the abandoned task's
    exception is taken.)"""
    loop = asyncio.get_running_loop()
    problems: list[object] = []

    def record(loop: asyncio.AbstractEventLoop, context: object) -> None:
        problems.append(context)

    previous = loop.get_exception_handler()
    loop.set_exception_handler(record)
    try:
        inner = _Stuck(error=httpcore.ConnectError("refused"))
        settling = _Settling(inner)
        task = asyncio.create_task(settling.connect_tcp("host", 80))
        await inner.started.wait()

        task.cancel()
        inner.release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await _turns()
        del task
        gc.collect()

        assert problems == []
    finally:
        loop.set_exception_handler(previous)


async def test_a_connect_that_finishes_after_the_cancel_closes_its_stream() -> None:
    """(A connect that succeeds after its request was cancelled closes the stream it opened.)"""
    stream = _Stream()
    inner = _Stuck(stream=stream)
    settling = _Settling(inner)
    task = asyncio.create_task(settling.connect_tcp("host", 80))
    await inner.started.wait()

    task.cancel()
    try:
        done, _ = await asyncio.wait({task}, timeout=1)
        assert task in done
        assert not stream.closed.is_set()
    finally:
        inner.release.set()
    await asyncio.wait_for(stream.closed.wait(), timeout=1)

    assert stream.closed.is_set()


@pytest.mark.parametrize("way", ["aclose", "async with"])
async def test_closing_the_client_cancels_a_connect_a_cancelled_request_left_running(
    way: str,
) -> None:
    """(A cancelled request returns at once and leaves its connect running in the background;
    closing the client — by aclose() or by leaving its async with — cancels that connect and
    waits for it to end, so it never outlives the client.)"""
    inner = _Stuck(stream=_Stream())
    transport = httpx.AsyncHTTPTransport()
    transport._pool._network_backend = inner  # pyright: ignore[reportPrivateUsage]
    client = settled(httpx.AsyncClient(transport=transport))

    async def cancelled_request() -> None:
        request = asyncio.create_task(client.get("http://host/"))
        await inner.started.wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert not inner.cancelled.is_set()  # (the request did not wait for the connect)

    if way == "aclose":
        await cancelled_request()
        await asyncio.wait_for(client.aclose(), timeout=1)
    else:
        async with client:
            await cancelled_request()

    assert inner.cancelled.is_set()


async def test_closing_lets_a_connect_finish_in_the_grace_before_cancelling() -> None:
    """(A connect that answers during the close's short grace finishes and closes its stream;
    it is not cancelled just as its socket opens, which can lose the stream.)"""
    inner = _Stuck(stream=_Stream())
    transport = httpx.AsyncHTTPTransport()
    transport._pool._network_backend = inner  # pyright: ignore[reportPrivateUsage]
    client = settled(httpx.AsyncClient(transport=transport))
    request = asyncio.create_task(client.get("http://host/"))
    await inner.started.wait()
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request

    closing = asyncio.create_task(client.aclose())
    await asyncio.sleep(0.05)  # (the close is waiting through the grace)
    inner.release.set()
    await asyncio.wait_for(closing, timeout=1)

    assert inner.stream is not None
    assert inner.stream.closed.is_set()
    assert not inner.cancelled.is_set()


_SERVER = """\
import asyncio

async def serve(reader, writer):
    try:
        await reader.read(1)
    except Exception:
        pass
    finally:
        writer.close()

async def main():
    server = await asyncio.start_server(serve, "localhost", 0, backlog=512)
    print(server.sockets[0].getsockname()[1], flush=True)
    await asyncio.sleep(55)

asyncio.run(main())
"""


async def test_cancelling_a_tls_handshake_closes_its_stream() -> None:
    """(httpcore's AnyIOStream closes only on Exception, so a cancelled handshake leaves the
    TCP stream open unless the stream `_Settling` returns closes it on BaseException.)"""
    stream = _TlsStream()
    inner = _Stuck(stream=stream)
    settling = _Settling(inner)
    connecting = asyncio.create_task(settling.connect_tcp("host", 443))
    await inner.started.wait()
    inner.release.set()
    connected = await connecting

    handshake = asyncio.create_task(connected.start_tls(ssl.create_default_context(), "host"))
    await stream.tls_started.wait()
    handshake.cancel()
    with pytest.raises(asyncio.CancelledError):
        await handshake

    assert stream.closed.is_set()
    await settling.aclose()


async def test_closing_the_backend_does_not_cancel_a_live_connect() -> None:
    """(A close cancels only abandoned connects: a connect a live request still awaits is not
    sent a CancelledError it never asked for.)"""
    inner = _Stuck(stream=_Stream())
    settling = _Settling(inner)
    live = asyncio.create_task(settling.connect_tcp("host", 80))
    await inner.started.wait()

    await settling.aclose()

    assert not live.cancelled()
    assert not live.done()
    inner.release.set()
    stream = await asyncio.wait_for(live, timeout=1)
    await stream.aclose()


def test_a_request_cancelled_as_a_real_socket_opens_leaves_no_unclosed_socket() -> None:
    """(Against a real localhost server in its own process, a request cancelled at each of the
    first 40 event-loop steps and closed by `async with` leaves no ResourceWarning: closing
    waits out the grace so a connect whose socket just opened closes its stream.)"""
    server = subprocess.Popen(  # noqa: S603 - (this test's own Python and script)
        [sys.executable, "-W", "ignore", "-c", _SERVER],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert server.stdout is not None
        port = int(server.stdout.readline())
        leaks: list[str] = []
        gc.collect()
        gc.freeze()

        async def run(wait: int, extra: int) -> None:
            client = settled(httpx.AsyncClient(timeout=5))
            async with client:
                request = asyncio.create_task(client.get(f"http://localhost:{port}/"))
                for _ in range(wait):
                    await asyncio.sleep(0)
                request.cancel()
                with pytest.raises((asyncio.CancelledError, httpx.HTTPError)):
                    await request
                for _ in range(extra):
                    await asyncio.sleep(0)

        for wait in range(1, 41):
            for extra in (0, 1, 2, 3, 5):
                with warnings.catch_warnings(record=True) as seen:
                    warnings.simplefilter("always")
                    asyncio.run(run(wait, extra))
                    gc.collect()
                for warning in seen:
                    text = str(warning.message)
                    if "unclosed" in text or "never awaited" in text:
                        leaks.append(f"{wait}/{extra}: {text[:60]}")
        assert leaks == []
    finally:
        gc.unfreeze()
        server.terminate()
        server.wait(timeout=5)
        if server.stdout is not None:
            server.stdout.close()


async def test_http_client_closing_cancels_a_connect_a_cancelled_request_left_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(The same, through http_client(): what udl's own requests use, and the way they close it
    is `async with`.)"""
    inner = _Stuck(stream=_Stream())

    class _StuckTransport(httpx.AsyncHTTPTransport):
        def __init__(self, **kwargs: object) -> None:
            super().__init__(**kwargs)  # pyright: ignore[reportArgumentType]
            self._pool._network_backend = inner  # pyright: ignore[reportPrivateUsage]

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", _StuckTransport)
    async with http_client(headers={}, seconds=30, retries=0, tool="things") as client:
        request = asyncio.create_task(client.get("http://host/"))
        await inner.started.wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert not inner.cancelled.is_set()

    assert inner.cancelled.is_set()


@respx.mock
async def test_the_api_client_says_it_is_udl() -> None:
    route = respx.get(API).mock(return_value=httpx.Response(200, json=[]))

    async with api_client(tool="things") as client:
        await client.get(API)

    assert route.calls.last.request.headers["user-agent"].startswith("udl/")


@respx.mock
async def test_the_api_client_s_errors_are_udl_s() -> None:
    respx.get(API).mock(side_effect=httpx.ConnectError("refused"))

    with pytest.raises(NetworkError) as raised:
        async with api_client(tool="things") as client:
            await client.get(API)

    assert raised.value.tool == "things"
