"""Remote MCP authorization (32.9): pure rules for redirects, addresses and client documents."""

# System Imports
import asyncio
import socket
import time
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

# Package Imports
import httpcore
import pytest
from hypothesis import given
from hypothesis import strategies as st

# Local Imports
from udl.people.oauth_server import (
    HttpDocumentFetcher,
    OAuthFetchError,
    is_public_address,
    redirect_matches,
    redirect_uri_problem,
    resolve_public_addresses,
)

# Tests
LOCALHOSTS = ["localhost", "127.0.0.1", "[::1]"]


@given(
    port=st.integers(min_value=1, max_value=65535),
    other_port=st.integers(min_value=1, max_value=65535),
    path=st.from_regex(r"/[A-Za-z0-9._~/-]*", fullmatch=True),
)
def test_a_loopback_redirect_matches_another_port_only_with_the_same_path(
    port: int, other_port: int, path: str
) -> None:
    registered = f"http://localhost:{port}{path}"
    same_port = f"http://localhost:{port}{path}"
    other = f"http://localhost:{other_port}{path}"
    assert redirect_matches(registered, same_port)
    assert redirect_matches(registered, other)
    assert not redirect_matches(registered, f"http://localhost:{other_port}{path}/x")


def test_redirect_uri_rules_allow_https_and_loopback_http_only() -> None:
    for good in (
        "https://example.com/cb",
        "https://example.com:8443/cb?x=1",
        "http://localhost/cb",
        "http://localhost:1234/cb",
        "http://127.0.0.1/cb",
        "http://[::1]:9999/cb",
    ):
        assert redirect_uri_problem(good) is None, good
    for bad in (
        "",
        "http://example.com/cb",
        "http://10.0.0.1/cb",
        "https://example.com/cb#frag",
        "https://user:pass@example.com/cb",
        "ftp://example.com/cb",
        "https:///cb",
        None,
    ):
        assert redirect_uri_problem(bad) is not None, bad


def test_redirect_uri_has_a_2048_character_limit() -> None:
    base = "https://example.com/"
    at_limit = base + "a" * (2048 - len(base))
    assert redirect_uri_problem(at_limit) is None
    assert redirect_uri_problem(at_limit + "a") is not None


def test_redirect_matches_is_exact_for_https_and_hosts() -> None:
    assert redirect_matches("https://example.com/cb", "https://example.com/cb")
    assert not redirect_matches("https://example.com/cb", "https://example.com:8443/cb")
    assert not redirect_matches("https://example.com/cb", "https://example.com/other")
    assert not redirect_matches("http://localhost/cb", "http://127.0.0.1/cb")
    assert not redirect_matches("https://example.com/cb", "http://example.com/cb")


def test_public_address_looks_inside_mapped_and_nat64_addresses() -> None:
    for public in (
        "8.8.8.8",
        "2001:4860:4860::8888",
        "::ffff:8.8.8.8",
        "64:ff9b::808:808",
    ):
        assert is_public_address(public), public
    for private in (
        "10.0.0.1",
        "127.0.0.1",
        "169.254.1.1",
        "::1",
        "fc00::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "64:ff9b::7f00:1",
        "64:ff9b::a00:1",
        "224.0.0.1",
        "ff02::1",
        "192.88.99.1",
        "not-an-address",
    ):
        assert not is_public_address(private), private


async def test_resolve_public_addresses_refuses_a_private_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = __import__("asyncio").get_running_loop()

    async def fake_getaddrinfo(*args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
        ]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(OAuthFetchError):
        await resolve_public_addresses("client.example", 443)


async def test_resolve_public_addresses_returns_only_public_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = __import__("asyncio").get_running_loop()

    async def fake_getaddrinfo(*args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:4860:4860::8888", 443, 0, 0)),
        ]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
    assert await resolve_public_addresses("client.example", 443) == [
        "8.8.8.8",
        "2001:4860:4860::8888",
    ]


class _FakeResponse:
    def __init__(
        self, status: int, chunks: list[bytes], headers: list[tuple[bytes, bytes]] | None = None
    ) -> None:
        self.status = status
        self._chunks = chunks
        self.headers = headers if headers is not None else [(b"content-type", b"application/json")]

    async def aiter_stream(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk


class _FakePool:
    def __init__(self, response: _FakeResponse, **_kwargs: Any) -> None:
        self._response = response

    @asynccontextmanager
    async def stream(self, *_args: Any, **_kwargs: Any) -> AsyncGenerator[_FakeResponse]:
        yield self._response

    async def aclose(self) -> None:
        pass


async def _public_fetch(
    monkeypatch: pytest.MonkeyPatch, response: _FakeResponse
) -> tuple[bytes, Mapping[str, str]]:
    import httpcore

    import udl.people.oauth_server as module

    async def addresses(host: str, port: int) -> list[str]:
        return ["8.8.8.8"]

    monkeypatch.setattr(module, "resolve_public_addresses", addresses)

    def make_pool(**kwargs: Any) -> _FakePool:
        return _FakePool(response, **kwargs)

    monkeypatch.setattr(httpcore, "AsyncConnectionPool", make_pool)
    return await HttpDocumentFetcher().fetch("https://client.example/meta.json")


async def test_a_redirecting_document_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(OAuthFetchError, match="answered with an error"):
        await _public_fetch(monkeypatch, _FakeResponse(302, [b""]))


async def test_a_document_over_ten_kb_is_refused_while_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(OAuthFetchError, match="larger than 10 KB"):
        await _public_fetch(monkeypatch, _FakeResponse(200, [b"x" * 6000, b"y" * 5000]))


async def test_http_fetcher_combines_repeated_headers_and_wraps_network_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpcore

    import udl.people.oauth_server as module

    response = _FakeResponse(
        200,
        [b"{}"],
        [(b"content-type", b"application/json"), (b"x-note", b"a"), (b"x-note", b"b")],
    )
    _body, headers = await _public_fetch(monkeypatch, response)
    assert headers["x-note"] == "a, b"

    class BadPool(_FakePool):
        @asynccontextmanager
        async def stream(self, *_args: Any, **_kwargs: Any) -> AsyncGenerator[_FakeResponse]:
            raise httpcore.ConnectError("no route")
            yield self._response

    async def addresses(host: str, port: int) -> list[str]:
        return ["8.8.8.8"]

    monkeypatch.setattr(module, "resolve_public_addresses", addresses)

    def make_bad_pool(**kwargs: Any) -> BadPool:
        return BadPool(response, **kwargs)

    monkeypatch.setattr(httpcore, "AsyncConnectionPool", make_bad_pool)
    with pytest.raises(OAuthFetchError, match="could not be loaded"):
        await HttpDocumentFetcher().fetch("https://client.example/meta.json")


async def _serve(handler: Any) -> tuple[asyncio.Server, int]:
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port


async def test_the_real_fetcher_reads_a_small_document_from_a_local_server() -> None:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 300\r\n\r\n"
            + b"x" * 300
        )
        await writer.drain()
        writer.close()

    server, port = await _serve(serve)
    try:
        body, headers = await HttpDocumentFetcher()._fetch_at(  # pyright: ignore[reportPrivateUsage]
            "127.0.0.1", "client.example", port, f"http://client.example:{port}/m.json"
        )
        assert body == b"x" * 300
        assert headers["content-type"] == "application/json"
    finally:
        server.close()
        await server.wait_closed()


async def test_the_real_fetcher_ignores_proxy_settings_in_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}"
        )
        await writer.drain()
        writer.close()

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    server, port = await _serve(serve)
    try:
        body, _headers = await HttpDocumentFetcher()._fetch_at(  # pyright: ignore[reportPrivateUsage]
            "127.0.0.1", "client.example", port, f"http://client.example:{port}/m.json"
        )
        assert body == b"{}"
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.parametrize(
    "answer",
    [
        b"hello there\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nabc",
        b"",
    ],
)
async def test_the_real_fetcher_treats_a_garbage_answer_as_a_fetch_error(answer: bytes) -> None:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(answer)
        await writer.drain()
        writer.close()

    server, port = await _serve(serve)
    try:
        with pytest.raises(OAuthFetchError, match="could not be loaded"):
            await HttpDocumentFetcher()._fetch_at(  # pyright: ignore[reportPrivateUsage]
                "127.0.0.1", "client.example", port, f"http://client.example:{port}/m.json"
            )
    finally:
        server.close()
        await server.wait_closed()


async def test_the_fetch_deadline_covers_the_lookup_and_every_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import udl.people.oauth_server as module

    async def slow_lookup(host: str, port: int) -> list[str]:
        await asyncio.sleep(0.2)
        return ["8.8.8.8", "8.8.4.4", "1.1.1.1", "9.9.9.9"]

    async def slow_fetch(
        self: HttpDocumentFetcher, address: str, host: str, port: int, url: str
    ) -> tuple[bytes, Mapping[str, str]]:
        await asyncio.sleep(0.2)
        raise httpcore.ConnectError("no route")

    monkeypatch.setattr(module, "resolve_public_addresses", slow_lookup)
    monkeypatch.setattr(HttpDocumentFetcher, "_fetch_at", slow_fetch)
    monkeypatch.setattr(module, "FETCH_TIMEOUT", 0.3)
    started = time.monotonic()
    with pytest.raises(OAuthFetchError, match="could not be loaded"):
        await HttpDocumentFetcher().fetch("https://client.example/meta.json")
    assert time.monotonic() - started < 0.7


async def test_the_real_fetcher_stops_reading_a_large_document() -> None:
    sent = 0

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal sent
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n")
        try:
            for _ in range(30000):
                writer.write(b"x" * 100)
                await writer.drain()
                sent += 100
        except ConnectionError, OSError:
            pass
        writer.close()

    server, port = await _serve(serve)
    try:
        with pytest.raises(OAuthFetchError, match="larger than 10 KB"):
            await HttpDocumentFetcher()._fetch_at(  # pyright: ignore[reportPrivateUsage]
                "127.0.0.1", "client.example", port, f"http://client.example:{port}/m.json"
            )
    finally:
        server.close()
        await server.wait_closed()


async def test_the_real_fetcher_stops_an_endless_document() -> None:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n")
        try:
            while True:
                writer.write(b"x" * 1000)
                await writer.drain()
        except ConnectionError, OSError:
            pass
        writer.close()

    server, port = await _serve(serve)
    try:
        with pytest.raises(OAuthFetchError, match="larger than 10 KB"):
            await asyncio.wait_for(
                HttpDocumentFetcher()._fetch_at(  # pyright: ignore[reportPrivateUsage]
                    "127.0.0.1", "client.example", port, f"http://client.example:{port}/m.json"
                ),
                timeout=2,
            )
    finally:
        server.close()
        await server.wait_closed()


async def test_the_real_fetcher_gives_up_on_a_slow_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import udl.people.oauth_server as module

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n"
        )
        await writer.drain()
        await asyncio.sleep(5)
        writer.close()

    monkeypatch.setattr(module, "FETCH_TIMEOUT", 0.1)
    server, port = await _serve(serve)
    try:
        with pytest.raises((TimeoutError, OSError)):
            await asyncio.wait_for(
                HttpDocumentFetcher()._fetch_at(  # pyright: ignore[reportPrivateUsage]
                    "127.0.0.1", "client.example", port, f"http://client.example:{port}/m.json"
                ),
                timeout=2,
            )
    finally:
        server.close()
        await server.wait_closed()


def test_a_loopback_redirect_with_a_user_name_or_password_does_not_match() -> None:
    registered = "http://localhost:3000/cb"
    assert redirect_matches(registered, "http://localhost:4000/cb")
    assert not redirect_matches(registered, "http://user@localhost:4000/cb")
    assert not redirect_matches(registered, "http://user:password@localhost:4000/cb")
    assert not redirect_matches(registered, "http://localhost:3000/cb?user=a")


def test_redirect_matches_refuses_a_requested_address_with_an_empty_user_name() -> None:
    assert not redirect_matches("http://localhost:8000/", "http://@localhost:1/")
