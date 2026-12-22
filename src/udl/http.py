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
from collections.abc import AsyncGenerator, Iterable, Mapping, Sequence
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


class _Settling(httpcore.AsyncNetworkBackend):
    """httpcore's network backend (anyio's), with each TCP connect in a task of its own: a request
    cancelled as it connects waits for the connect to finish and closes the stream it opened.
    anyio's happy-eyeballs connect opens the socket in a child task and returns it to the awaiting
    task; cancelled at that moment, the awaiting task loses the stream and the socket stays open
    until garbage collection (the `::1` socket leak in 12.6's CI)."""

    def __init__(self, inner: httpcore.AsyncNetworkBackend) -> None:
        self._inner = inner

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - (httpcore's backend interface)
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        task = asyncio.create_task(
            self._inner.connect_tcp(
                host,
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )
        )
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            while not task.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.shield(task)
            if not task.cancelled() and task.exception() is None:
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.shield(task.result().aclose())
            raise

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109 - (httpcore's backend interface)
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        return await self._inner.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options
        )

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class SafeHTTPTransport(httpx.AsyncHTTPTransport):
    """httpx's async transport, whose connects settle and close what they opened when a request
    is cancelled as the connection is made (see _Settling)."""

    def __init__(self, *, retries: int = 0) -> None:
        super().__init__(retries=retries)
        self._pool._network_backend = _Settling(  # pyright: ignore[reportPrivateUsage] - (httpx has no public way to give its pool a backend)
            self._pool._network_backend  # pyright: ignore[reportPrivateUsage]
        )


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
        async with httpx.AsyncClient(
            headers=with_user_agent(headers, user_agent),
            cookies=jar,
            follow_redirects=True,
            timeout=seconds,
            transport=SafeHTTPTransport(retries=retries),
        ) as client:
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
