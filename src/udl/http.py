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
from collections.abc import AsyncGenerator, Coroutine, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Final, Protocol

# Package Imports
import anyio
import httpcore
import httpx
from anyio._backends._asyncio import AsyncIOBackend, SocketStream, StreamProtocol
from httpcore._backends.anyio import AnyIOStream
from httpcore._backends.auto import AutoBackend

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


class _DirectBackend(httpcore.AsyncNetworkBackend):
    """httpcore's anyio TCP backend without anyio's happy-eyeballs task group: asyncio's
    loop.create_connection (happy eyeballs, in the event loop) opens the stream in this task, so
    cancelling it leaves no child coroutine unstarted. anyio's task group spawned its
    `try_connect` with start_soon; when a loop closed while an abandoned connect was still
    waiting there, the unstarted coroutine warned "coroutine ... was never awaited"."""

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - (httpcore's backend interface)
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        try:
            with anyio.fail_after(timeout):
                transport, protocol = await asyncio.get_running_loop().create_connection(
                    StreamProtocol,
                    host,
                    port,
                    local_addr=(local_address, 0) if local_address is not None else None,
                    happy_eyeballs_delay=0.25,
                )
                transport.pause_reading()
                stream = SocketStream(transport, protocol)
                for option in socket_options or ():
                    stream._raw_socket.setsockopt(*option)  # pyright: ignore[reportCallIssue, reportArgumentType, reportPrivateUsage] - (httpcore's SOCKET_OPTION)
        except TimeoutError as exc:
            raise httpcore.ConnectTimeout(str(exc)) from exc
        except anyio.BrokenResourceError as exc:
            raise httpcore.ConnectError(str(exc)) from exc
        except OSError as exc:
            raise httpcore.ConnectError(str(exc)) from exc
        return AnyIOStream(stream)

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109 - (httpcore's backend interface)
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        try:
            with anyio.fail_after(timeout):
                stream = await AsyncIOBackend.connect_unix(path)
                for option in socket_options or ():
                    stream._raw_socket.setsockopt(*option)  # pyright: ignore[reportCallIssue, reportArgumentType, reportPrivateUsage] - (httpcore's SOCKET_OPTION)
        except TimeoutError as exc:
            raise httpcore.ConnectTimeout(str(exc)) from exc
        except anyio.BrokenResourceError as exc:
            raise httpcore.ConnectError(str(exc)) from exc
        except OSError as exc:
            raise httpcore.ConnectError(str(exc)) from exc
        return AnyIOStream(stream)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class _Settling(httpcore.AsyncNetworkBackend):
    """httpcore's network backend (anyio's), with each connect in a task of its own: a request
    cancelled as it connects gets its CancelledError at once, and the connect is left to finish
    in the background — closing the stream it opened, or taking the error it failed with, so
    neither is lost (a reference to it is kept until it ends). anyio's happy-eyeballs connect
    opens the socket in a child task and returns it to the awaiting task; cancelled at that
    moment, the awaiting task lost the stream and the socket stayed open until garbage
    collection (the `::1` socket leak in 12.6's CI). A connect still running when the client
    closes is cancelled and awaited (aclose()): an abandoned connect must not outlive its
    client."""

    def __init__(self, inner: httpcore.AsyncNetworkBackend) -> None:
        self._inner = inner
        self._running: set[asyncio.Task[object]] = set()
        self._connecting: set[asyncio.Task[object]] = set()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - (httpcore's backend interface)
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        return await self._connect(
            self._inner.connect_tcp(
                host,
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109 - (httpcore's backend interface)
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        return await self._connect(
            self._inner.connect_unix_socket(path, timeout=timeout, socket_options=socket_options)
        )

    async def _connect(
        self, connect: Coroutine[object, object, httpcore.AsyncNetworkStream]
    ) -> httpcore.AsyncNetworkStream:
        """`connect` in a task of its own: awaited, or abandoned at once on cancel (see the
        class's docstring)."""
        task = asyncio.create_task(connect)
        self._running.add(task)
        self._connecting.add(task)
        task.add_done_callback(self._done)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            task.add_done_callback(self._abandoned)
            raise

    def _done(self, task: asyncio.Task[object]) -> None:
        self._running.discard(task)
        self._connecting.discard(task)

    def _abandoned(self, task: asyncio.Task[httpcore.AsyncNetworkStream]) -> None:
        self._running.discard(task)
        self._connecting.discard(task)
        if task.cancelled() or task.exception() is not None:
            return  # (the error is taken: the loop does not log "exception was never retrieved")
        closing = asyncio.create_task(self._close(task.result()))
        self._running.add(closing)
        closing.add_done_callback(self._done)

    async def aclose(self) -> None:
        """Cancel the connects still running in the background and wait for them to end (a
        cancelled connect ends at once), and wait for the streams they opened to close."""
        while self._running:
            for task in list(self._connecting):
                task.cancel()
            await asyncio.gather(*list(self._running), return_exceptions=True)
            await asyncio.sleep(0)

    async def _close(self, stream: httpcore.AsyncNetworkStream) -> None:
        with contextlib.suppress(Exception):
            await stream.aclose()

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def settled(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """`client`, with each of its HTTP transports' connects settling (see _Settling): its own
    and every proxy mount httpx made from the environment (HTTP_PROXY, HTTPS_PROXY, ALL_PROXY,
    NO_PROXY). httpx reads those variables only when it makes its transports itself (given no
    `transport=`), so a client that is to honour them is made without one and settled here.
    Closing the client also cancels and waits for any connect still running in the background."""
    settling: list[_Settling] = []
    for transport in (client._transport, *client._mounts.values()):  # pyright: ignore[reportPrivateUsage] - (httpx has no public way to give its transports a backend)
        if isinstance(transport, httpx.AsyncHTTPTransport):
            backend = transport._pool._network_backend  # pyright: ignore[reportPrivateUsage]
            if isinstance(backend, (httpcore.AnyIOBackend, AutoBackend)):
                backend = _DirectBackend()
            one = _Settling(backend)
            transport._pool._network_backend = one  # pyright: ignore[reportPrivateUsage]
            settling.append(one)
    if settling:
        close = client.aclose

        async def aclose() -> None:
            try:
                await close()
            finally:
                for one in settling:
                    await one.aclose()

        client.aclose = aclose  # (a close hook for this client)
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
