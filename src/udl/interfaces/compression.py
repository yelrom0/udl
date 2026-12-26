"""
------------------
- compression.py -
------------------

HTTP response compression (45.15): JSON, HTML, JavaScript and CSS answers over 1 KB are sent
compressed when the client accepts `gzip` or `zstd` (Python 3.14's own `compression.zstd`). A
small answer, an answer marked `Cache-Control: no-store`, a download, a range answer and an
event stream are left as they are. `Vary: Accept-Encoding` is added to compressible answers,
and an ETag gains a `-gzip` or `-zstd` suffix so each encoding has its own validator. Compressed
built assets are kept, keyed by their path, ETag and encoding, so they are compressed once.
"""

# System Imports
import asyncio
import gzip
import re
from compression import zstd
from pathlib import Path
from typing import Final

# Package Imports
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

COMPRESSIBLE: Final = frozenset(
    {
        "application/json",
        "application/javascript",
        "application/x-javascript",
        "text/html",
        "text/css",
        "text/javascript",
    }
)
THRESHOLD: Final = 1024
_THREAD_THRESHOLD: Final = 100_000
_CACHE_MAX: Final = 256
_CACHE: dict[tuple[str, str, str], bytes] = {}
_ENCODED_ETAG: Final = re.compile(r'"([^"]*)-(gzip|zstd)"')


def choose_encoding(header: str | None) -> str | None:
    """The compression the client accepts best: `zstd` or `gzip`, or None."""
    if not header:
        return None
    weights: dict[str, float] = {}
    for part in header.split(","):
        pieces = [one.strip() for one in part.split(";")]
        name = pieces[0].lower()
        if not name:
            continue
        quality = 1.0
        for param in pieces[1:]:
            key, _, value = param.partition("=")
            if key.strip().lower() == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
        weights[name] = quality if quality > 0 else 0.0
    choices: list[tuple[float, int, str]] = []
    for encoding, rank in (("zstd", 1), ("gzip", 0)):
        quality = weights.get(encoding, weights.get("*"))
        if quality is not None and quality > 0:
            choices.append((quality, rank, encoding))
    if not choices:
        return None
    choices.sort(reverse=True)
    return choices[0][2]


def compress_body(body: bytes, encoding: str) -> bytes:
    """Compress `body` with `encoding` (`gzip` or `zstd`)."""
    if encoding == "gzip":
        return gzip.compress(body, compresslevel=6, mtime=0)
    if encoding == "zstd":
        return zstd.compress(body, level=3)
    raise ValueError(f"unsupported encoding: {encoding}")


def _media_type(headers: Headers) -> str:
    return headers.get("content-type", "").split(";", 1)[0].strip().lower()


def _encode_etag(etag: str, encoding: str) -> str:
    prefix = ""
    rest = etag
    if rest.startswith("W/"):
        prefix, rest = "W/", rest[2:]
    if rest.endswith('"'):
        return f'{prefix}{rest[:-1]}-{encoding}"'
    return f"{prefix}{rest}-{encoding}"


def _normalise_if_none_match(value: str) -> str:
    return _ENCODED_ETAG.sub(r'"\1"', value)


def _vary(headers: list[tuple[bytes, bytes]]) -> None:
    for index, (name, value) in enumerate(headers):
        if name.lower() == b"vary":
            present = [one.strip().lower() for one in value.decode("latin-1").split(",")]
            if "accept-encoding" not in present:
                headers[index] = (name, value + b", Accept-Encoding")
            return
    headers.append((b"vary", b"Accept-Encoding"))


def _set_header(headers: list[tuple[bytes, bytes]], name: bytes, value: bytes) -> None:
    lowered = name.lower()
    for index, (key, _) in enumerate(headers):
        if key.lower() == lowered:
            headers[index] = (key, value)
            return
    headers.append((name, value))


def _get_header(headers: list[tuple[bytes, bytes]], name: bytes) -> str | None:
    lowered = name.lower()
    for key, value in headers:
        if key.lower() == lowered:
            return value.decode("latin-1")
    return None


def _cache_put(key: tuple[str, str, str], body: bytes) -> None:
    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = body


class Compression:
    """An ASGI middleware that compresses eligible responses, leaving streams and small answers
    alone."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Headers(scope=scope)
        encoding = choose_encoding(request.get("accept-encoding"))
        raw_scope = scope
        if encoding is not None and request.get("if-none-match") is not None:
            normalised = _normalise_if_none_match(request.get("if-none-match", ""))
            if normalised != request.get("if-none-match"):
                headers = [
                    (name, value)
                    for name, value in scope.get("headers", [])
                    if name.lower() != b"if-none-match"
                ]
                headers.append((b"if-none-match", normalised.encode("latin-1")))
                raw_scope = {**scope, "headers": headers}
        await self.app(raw_scope, receive, _sender(send, scope, encoding))


def _sender(send: Send, scope: Scope, encoding: str | None) -> Send:
    """The send that buffers a compressible answer and sends it compressed (or plain)."""
    started = False
    buffering = False
    status = 0
    headers: list[tuple[bytes, bytes]] = []
    chunks: list[bytes] = []

    async def send_start() -> None:
        nonlocal started
        started = True
        await send({"type": "http.response.start", "status": status, "headers": headers})

    async def finish(body: bytes, *, file: bool) -> None:
        nonlocal buffering
        buffering = False
        _vary(headers)
        path = str(scope.get("path", ""))
        cacheable = file or path.startswith("/ui/")
        if encoding is not None and len(body) >= THRESHOLD:
            etag = _get_header(headers, b"etag")
            key = (path, etag or "", encoding)
            compressed = _CACHE.get(key) if etag and cacheable else None
            if compressed is None:
                if len(body) > _THREAD_THRESHOLD:
                    compressed = await asyncio.to_thread(compress_body, body, encoding)
                else:
                    compressed = compress_body(body, encoding)
                if etag and cacheable:
                    _cache_put(key, compressed)
            _set_header(headers, b"content-encoding", encoding.encode("latin-1"))
            _set_header(headers, b"content-length", str(len(compressed)).encode("latin-1"))
            if etag is not None:
                _set_header(headers, b"etag", _encode_etag(etag, encoding).encode("latin-1"))
            await send_start()
            await send({"type": "http.response.body", "body": compressed, "more_body": False})
            return
        await send_start()
        await send({"type": "http.response.body", "body": body, "more_body": False})

    async def wrapped(message: Message) -> None:
        nonlocal started, buffering, status, headers
        kind = message["type"]
        if kind == "http.response.start":
            status = int(message["status"])
            headers = list(message.get("headers", []))
            if status == 304:
                etag = _get_header(headers, b"etag")
                if etag is not None:
                    sent = Headers(scope=scope).get("if-none-match")
                    if sent is not None:
                        for candidate in (one.strip() for one in sent.split(",")):
                            if _normalise_if_none_match(candidate) == etag:
                                _set_header(headers, b"etag", candidate.encode("latin-1"))
                                break
                    if encoding is not None:
                        _vary(headers)
                started = True
                await send({**message, "headers": headers})
                return
            media = _media_type(Headers(raw=headers))
            cache_control = (_get_header(headers, b"cache-control") or "").lower()
            existing = _get_header(headers, b"content-encoding")
            disposition = (_get_header(headers, b"content-disposition") or "").lower()
            request_headers = Headers(scope=scope)
            range_requested = request_headers.get("range") is not None
            compressible = (
                media in COMPRESSIBLE
                and "no-store" not in cache_control
                and existing is None
                and "attachment" not in disposition
                and not range_requested
                and status != 206
                and 200 <= status < 300
            )
            if compressible and encoding is not None:
                buffering = True
                return
            if compressible:
                _vary(headers)
            started = True
            await send({**message, "headers": headers})
            return
        if kind == "http.response.body":
            if buffering:
                chunks.append(message.get("body", b""))
                if message.get("more_body", False):
                    return
                await finish(b"".join(chunks), file=False)
                return
            await send(message)
            return
        if kind == "http.response.pathsend":
            if buffering:
                file_path = str(message.get("path", ""))
                body = await asyncio.to_thread(Path(file_path).read_bytes)
                await finish(body, file=True)
                return
            if not started:
                await send_start()
            await send(message)
            return
        if buffering:
            if not started:
                await send_start()
            buffering = False
            await send(message)
            return
        if not started:
            await send_start()
        await send(message)

    return wrapped
