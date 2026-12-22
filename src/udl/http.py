"""
-----------
- http.py -
-----------

udl's HTTP client (httpx), for every kind of plugin that talks to servers (downloaders, the
webhook action, integrations): it sends a browser's User-Agent unless told another, a site's
cookies, follows redirects, and raises httpx's errors as the UDLErrors they mean.

An integration is given an HttpClientFactory, which makes its clients (api_client(), unless a
test gives clients of its fake servers).
"""

# System Imports
import asyncio
import contextlib
import http.cookiejar
import importlib.metadata
import ssl
from collections.abc import AsyncGenerator, Coroutine, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Final, Protocol

# Package Imports
import httpcore
import httpx

# Local Imports
from udl.plugins.downloaders.base import Cookie
from udl.plugins.downloaders.errors import httpx_error

# The User-Agent udl's own requests send (unless a download has one): a browser's, since many
# sites refuse others (a library's, curl's, wget's), as yt-dlp and gallery-dl know.
USER_AGENT: Final = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/141.0.0.0 Safari/537.36"
)


def with_user_agent(headers: Mapping[str, str], user_agent: str) -> dict[str, str]:
    """`headers`, with `user_agent` as the User-Agent unless they have one."""
    if any(name.lower() == "user-agent" for name in headers):
        return dict(headers)
    return {"User-Agent": user_agent, **headers}


CLOSE_GRACE: Final = 0.25
"""How long closing a client lets abandoned connects finish by themselves (seconds), before
cancelling what still hangs. Cancelling anyio's connect just as its socket opens loses the
stream (the original socket leak); a connect that finishes in this time closes its stream
through `_abandoned`. Only a host that does not answer costs a close this wait."""


class _SettlingStream(httpcore.AsyncNetworkStream):
    """The stream `_Settling` returns: if a TLS handshake (or a proxy's CONNECT) is cancelled,
    closes the underlying TCP stream first. httpcore's AnyIOStream.start_tls closes only on
    Exception, so a CancelledError during the handshake would otherwise leave the socket open
    until garbage collection."""

    def __init__(self, stream: httpcore.AsyncNetworkStream) -> None:
        self._stream = stream

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:  # noqa: ASYNC109
        return await self._stream.read(max_bytes, timeout=timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:  # noqa: ASYNC109
        await self._stream.write(buffer, timeout=timeout)

    async def aclose(self) -> None:
        await self._stream.aclose()

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> httpcore.AsyncNetworkStream:
        try:
            tls = await self._stream.start_tls(
                ssl_context, server_hostname=server_hostname, timeout=timeout
            )
        except BaseException:
            with contextlib.suppress(BaseException):
                await self._stream.aclose()
            raise
        return _SettlingStream(tls)

    def get_extra_info(self, info: str) -> object:
        return self._stream.get_extra_info(info)


class _Settling(httpcore.AsyncNetworkBackend):
    """httpcore's network backend (anyio's), with each connect in a task of its own: a request
    cancelled as it connects gets its CancelledError at once, and the connect is left to finish
    in the background — closing the stream it opened, or taking the error it failed with, so
    neither is lost (a reference to it is kept until it ends). anyio's happy-eyeballs connect
    opens the socket in a child task and returns it to the awaiting task; cancelled at that
    moment, the awaiting task lost the stream and the socket stayed open until garbage
    collection (the `::1` socket leak in 12.6's CI). A connect abandoned by a cancelled request
    gets CLOSE_GRACE to finish by itself when the client closes (so its stream is closed, not
    lost), and is cancelled and awaited only after that (aclose()): an abandoned connect must
    not outlive its client. A connect a live request still awaits is not abandoned and is left
    alone by a close."""

    def __init__(self, inner: httpcore.AsyncNetworkBackend) -> None:
        self._inner = inner
        self._connecting: set[asyncio.Task[httpcore.AsyncNetworkStream]] = set()
        self._abandoned: set[asyncio.Task[httpcore.AsyncNetworkStream]] = set()
        self._closing: set[asyncio.Task[None]] = set()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - (httpcore's backend interface)
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        return _SettlingStream(
            await self._connect(
                self._inner.connect_tcp(
                    host,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            )
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109 - (httpcore's backend interface)
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        return _SettlingStream(
            await self._connect(
                self._inner.connect_unix_socket(
                    path, timeout=timeout, socket_options=socket_options
                )
            )
        )

    async def _connect(
        self, connect: Coroutine[object, object, httpcore.AsyncNetworkStream]
    ) -> httpcore.AsyncNetworkStream:
        """`connect` in a task of its own: awaited, or abandoned at once on cancel (see the
        class's docstring)."""
        task = asyncio.create_task(connect)
        self._connecting.add(task)
        task.add_done_callback(self._done)
        try:
            await asyncio.wait({task})
            return task.result()
        except asyncio.CancelledError:
            self._abandoned.add(task)
            task.add_done_callback(self._abandoned_done)
            raise

    def _done(self, task: asyncio.Task[httpcore.AsyncNetworkStream]) -> None:
        self._connecting.discard(task)

    def _abandoned_done(self, task: asyncio.Task[httpcore.AsyncNetworkStream]) -> None:
        self._connecting.discard(task)
        self._abandoned.discard(task)
        if task.cancelled() or task.exception() is not None:
            return  # (the error is taken: the loop does not log "exception was never retrieved")
        stream = task.result()
        closing = asyncio.create_task(self._close(stream))
        self._closing.add(closing)
        closing.add_done_callback(self._closing_done)

    def _closing_done(self, task: asyncio.Task[None]) -> None:
        self._closing.discard(task)

    async def aclose(self) -> None:
        """Let the abandoned connects finish for CLOSE_GRACE first (cancelling one just as its
        socket opens loses the stream), then cancel what still hangs and wait for their streams
        to close. Connects a live request still awaits are left alone."""
        if self._abandoned:
            await asyncio.wait(list(self._abandoned), timeout=CLOSE_GRACE)
        while self._abandoned or self._closing:
            for task in list(self._abandoned):
                task.cancel()
            if self._abandoned:
                await asyncio.gather(*list(self._abandoned), return_exceptions=True)
            if self._closing:
                await asyncio.gather(*list(self._closing), return_exceptions=True)
            await asyncio.sleep(0)

    async def _close(self, stream: httpcore.AsyncNetworkStream) -> None:
        with contextlib.suppress(Exception):
            await stream.aclose()

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def _hook_close(pool: httpcore.AsyncConnectionPool, one: _Settling) -> None:
    """Make `pool.aclose()` wait for `one`'s connects to end (after closing the pool's own
    connections). The transport closes through `pool.aclose()` — whether the client is closed
    by `aclose()` or by leaving its `async with` — and the pool's `__aexit__` calls it too."""
    close = pool.aclose

    async def aclose() -> None:
        try:
            await close()
        finally:
            await one.aclose()

    pool.aclose = aclose


def settled(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """`client`, with each of its HTTP transports' connects settling (see _Settling): its own
    and every proxy mount httpx made from the environment (HTTP_PROXY, HTTPS_PROXY, ALL_PROXY,
    NO_PROXY). httpx reads those variables only when it makes its transports itself (given no
    `transport=`), so a client that is to honour them is made without one and settled here.
    Closing a transport (by `aclose()` or by leaving `async with`) also cancels and waits for
    any connect still running in the background."""
    for transport in (client._transport, *client._mounts.values()):  # pyright: ignore[reportPrivateUsage] - (httpx has no public way to give its transports a backend)
        if isinstance(transport, httpx.AsyncHTTPTransport):
            pool = transport._pool  # pyright: ignore[reportPrivateUsage]
            one = _Settling(pool._network_backend)  # pyright: ignore[reportPrivateUsage]
            pool._network_backend = one  # pyright: ignore[reportPrivateUsage]
            _hook_close(pool, one)
    return client


@asynccontextmanager
async def http_client(
    *,
    headers: Mapping[str, str],
    cookies: Sequence[Cookie] = (),
    seconds: float,
    retries: int,
    tool: str,
    user_agent: str = USER_AGENT,
) -> AsyncGenerator[httpx.AsyncClient]:
    """An httpx client that sends `headers` (with `user_agent`, unless they have a User-Agent),
    and `cookies` to their sites, follows redirects, waits `seconds` to connect or for more
    data, and retries a failed connection `retries` times. httpx's errors are raised as the
    DownloadErrors they mean (from `tool`: NetworkError, for one)."""
    jar = http.cookiejar.CookieJar()
    for cookie in cookies:
        jar.set_cookie(cookie.to_http_cookie())
    try:
        client = settled(
            httpx.AsyncClient(
                headers=with_user_agent(headers, user_agent),
                cookies=jar,
                follow_redirects=True,
                timeout=seconds,
                transport=httpx.AsyncHTTPTransport(retries=retries),
            )
        )
        async with client:
            yield client
    except httpx.HTTPError as e:
        raise httpx_error(e, tool=tool) from e


class HttpClientFactory(Protocol):
    """What makes the HTTP clients an integration (or OAuth) talks to its service with."""

    def __call__(self, *, tool: str) -> AbstractAsyncContextManager[httpx.AsyncClient]:
        """A client, for the time a block takes; httpx's errors are raised as the UDLErrors
        they mean, from `tool` (the integration's name)."""
        ...


def api_client(*, tool: str) -> AbstractAsyncContextManager[httpx.AsyncClient]:
    """udl's client of a service's API (an integration's, an OAuth provider's): as
    http_client(), saying it is udl."""
    version = importlib.metadata.version("udl")
    return http_client(headers={}, seconds=30, retries=2, tool=tool, user_agent=f"udl/{version}")
