"""
---------------
- test_compression.py -
---------------

45.15 step 4: JSON, HTML, JS and CSS over 1 KB are compressed when the client accepts gzip or
zstd; small answers, no-store answers and event streams are left alone; the ETag differs per
encoding and a 304 answers for each one.
"""

# System Imports
import asyncio
import gzip
import threading
from collections.abc import Iterator
from pathlib import Path

# Package Imports
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

# Local Imports
from udl.interfaces.compression import Compression

BIG = "x" * 3000


def app_for() -> FastAPI:
    app = FastAPI()
    app.add_middleware(Compression)

    @app.get("/big")
    def big() -> JSONResponse:
        return JSONResponse({"text": BIG})

    @app.get("/small")
    def small() -> JSONResponse:
        return JSONResponse({"text": "small"})

    @app.get("/no-store")
    def no_store() -> JSONResponse:
        return JSONResponse({"text": BIG}, headers={"Cache-Control": "no-store"})

    @app.api_route("/tagged", methods=["GET", "HEAD"])
    def tagged(request: Request) -> Response:
        etag = '"raw"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
        return Response(
            BIG,
            media_type="application/json",
            headers={"ETag": etag, "Cache-Control": "no-cache"},
        )

    @app.api_route("/small-tagged", methods=["GET", "HEAD"])
    def small_tagged(request: Request) -> Response:
        etag = '"small"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
        return Response(
            '{"text":"small"}',
            media_type="application/json",
            headers={"ETag": etag, "Cache-Control": "no-cache"},
        )

    @app.get("/image")
    def image(request: Request) -> Response:
        etag = '"img"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
        return Response(
            b"\x89PNG\r\n\x1a\n" + b"x" * 3000,
            media_type="image/png",
            headers={"ETag": etag, "Cache-Control": "no-cache"},
        )

    app.state.release = threading.Event()

    @app.get("/stream")
    def stream(request: Request) -> StreamingResponse:
        release: threading.Event = request.app.state.release

        def events() -> Iterator[bytes]:
            yield b"data: one\n\n"
            release.wait(timeout=5)
            yield b"data: two\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    return app


@pytest.mark.parametrize("encoding", ["gzip", "zstd"])
def test_a_large_json_answer_is_compressed_when_accepted(encoding: str) -> None:
    with TestClient(app_for()) as client:
        answer = client.get("/big", headers={"Accept-Encoding": encoding})
    assert answer.status_code == 200
    assert answer.headers["content-encoding"] == encoding
    assert "Accept-Encoding" in answer.headers["vary"]
    assert int(answer.headers["content-length"]) < len(BIG.encode())
    assert answer.json() == {"text": BIG}


def test_a_small_answer_is_not_compressed() -> None:
    with TestClient(app_for()) as client:
        answer = client.get("/small", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in answer.headers
    assert answer.json() == {"text": "small"}


def test_a_client_without_accept_encoding_gets_the_plain_answer() -> None:
    with TestClient(app_for()) as client:
        answer = client.get("/big", headers={"Accept-Encoding": ""})
    assert "content-encoding" not in answer.headers
    assert answer.content == ('{"text":"' + BIG + '"}').encode()


def test_a_no_store_answer_is_not_compressed() -> None:
    with TestClient(app_for()) as client:
        answer = client.get("/no-store", headers={"Accept-Encoding": "gzip"})
    assert answer.headers["cache-control"] == "no-store"
    assert "content-encoding" not in answer.headers
    assert answer.json() == {"text": BIG}


@pytest.mark.parametrize("encoding", ["gzip", "zstd"])
def test_each_encoding_has_its_own_etag_and_304(encoding: str) -> None:
    with TestClient(app_for()) as client:
        first = client.get("/tagged", headers={"Accept-Encoding": encoding})
        again = client.get(
            "/tagged",
            headers={"Accept-Encoding": encoding, "If-None-Match": first.headers["etag"]},
        )
    assert first.status_code == 200
    assert first.headers["etag"].endswith(f'-{encoding}"')
    assert again.status_code == 304
    assert again.headers["etag"] == first.headers["etag"]
    assert "Accept-Encoding" in again.headers["vary"]


def test_an_uncompressed_answer_has_its_own_etag_and_304() -> None:
    with TestClient(app_for()) as client:
        first = client.get("/tagged", headers={"Accept-Encoding": ""})
        again = client.get(
            "/tagged",
            headers={"Accept-Encoding": "", "If-None-Match": first.headers["etag"]},
        )
    assert first.headers["etag"] == '"raw"'
    assert again.status_code == 304
    assert again.headers["etag"] == '"raw"'


def test_an_event_stream_arrives_line_by_line_and_is_not_compressed() -> None:
    app = app_for()
    with (
        TestClient(app) as client,
        client.stream("GET", "/stream", headers={"Accept-Encoding": "gzip"}) as answer,
    ):
        assert "content-encoding" not in answer.headers
        lines = answer.iter_lines()
        assert next(lines) == "data: one"
        assert next(lines) == ""
        app.state.release.set()
        assert next(lines) == "data: two"


def test_a_gzip_body_decompresses_to_the_plain_body() -> None:
    from udl.interfaces import compression

    raw = compression.compress_body(BIG.encode(), "gzip")
    assert gzip.decompress(raw) == BIG.encode()


def test_a_pathsend_answer_is_compressed_without_losing_its_start(tmp_path: Path) -> None:
    body = b"console.log('big');\n" * 300
    path = tmp_path / "big.js"
    path.write_bytes(body)
    sent: list[Message] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/javascript"),
                    (b"etag", b'"abc"'),
                ],
            }
        )
        await send({"type": "http.response.pathsend", "path": str(path)})

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    scope: Scope = {
        "type": "http",
        "method": "GET",
        "path": "/ui/big.js",
        "headers": [(b"accept-encoding", b"gzip")],
        "extensions": {"http.response.pathsend": {}},
    }
    asyncio.run(Compression(app)(scope, receive, send))
    start = next(one for one in sent if one["type"] == "http.response.start")
    assert start["status"] == 200
    headers = dict(start.get("headers", []))
    assert headers[b"content-encoding"] == b"gzip"
    assert headers[b"etag"] == b'"abc-gzip"'
    assert int(headers[b"content-length"]) < len(body)
    answer = next(one for one in sent if one["type"] == "http.response.body")
    raw = answer.get("body")
    assert isinstance(raw, bytes)
    assert gzip.decompress(raw) == body


def test_a_client_without_an_encoding_gets_the_plain_file_with_vary() -> None:
    with TestClient(app_for()) as client:
        answer = client.get("/big", headers={"Accept-Encoding": ""})
    assert "content-encoding" not in answer.headers
    assert "Accept-Encoding" in answer.headers["vary"]


def test_an_operations_answer_with_an_etag_is_not_kept_in_the_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from udl.interfaces import compression

    calls = 0
    original = compression.compress_body

    def counting(body: bytes, encoding: str) -> bytes:
        nonlocal calls
        calls += 1
        return original(body, encoding)

    monkeypatch.setattr(compression, "compress_body", counting)
    app = FastAPI()
    app.add_middleware(Compression)

    @app.get("/api/big")
    def api_big() -> JSONResponse:
        return JSONResponse({"text": BIG}, headers={"ETag": '"op"'})

    with TestClient(app) as client:
        client.get("/api/big", headers={"Accept-Encoding": "gzip"})
        client.get("/api/big", headers={"Accept-Encoding": "gzip"})
    assert calls == 2


def test_a_big_body_is_compressed_in_a_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    from udl.interfaces import compression

    main_thread = threading.get_ident()
    seen: list[int] = []
    original = compression.compress_body

    def recording(body: bytes, encoding: str) -> bytes:
        seen.append(threading.get_ident())
        return original(body, encoding)

    monkeypatch.setattr(compression, "compress_body", recording)
    app = FastAPI()
    app.add_middleware(Compression)

    @app.get("/huge")
    def huge() -> JSONResponse:
        return JSONResponse({"text": "x" * 150_000})

    with TestClient(app) as client:
        answer = client.get("/huge", headers={"Accept-Encoding": "gzip"})
    assert answer.status_code == 200
    assert seen
    assert seen[0] != main_thread


def test_a_zero_weight_beats_the_wildcard() -> None:
    from udl.interfaces.compression import choose_encoding

    assert choose_encoding("gzip;q=0, *") == "zstd"
    assert choose_encoding("gzip;q=0, zstd;q=0, *") is None


def test_a_304_keeps_the_etag_the_client_sent() -> None:
    with TestClient(app_for()) as client:
        small = client.get("/small-tagged", headers={"Accept-Encoding": "gzip"})
        assert small.headers["etag"] == '"small"'
        again = client.get(
            "/small-tagged",
            headers={"Accept-Encoding": "gzip", "If-None-Match": '"small"'},
        )
        assert again.status_code == 304
        assert again.headers["etag"] == '"small"'
        image = client.get("/image", headers={"Accept-Encoding": "gzip"})
        assert image.headers["etag"] == '"img"'
        image_again = client.get(
            "/image",
            headers={"Accept-Encoding": "gzip", "If-None-Match": '"img"'},
        )
        assert image_again.status_code == 304
        assert image_again.headers["etag"] == '"img"'
        head = client.head(
            "/small-tagged",
            headers={"Accept-Encoding": "gzip", "If-None-Match": '"small"'},
        )
        assert head.status_code == 304
        assert head.headers["etag"] == '"small"'


def test_a_304_for_a_compressed_answer_keeps_its_encoding_suffix() -> None:
    with TestClient(app_for()) as client:
        first = client.get("/tagged", headers={"Accept-Encoding": "gzip"})
        again = client.head(
            "/tagged",
            headers={"Accept-Encoding": "gzip", "If-None-Match": first.headers["etag"]},
        )
    assert again.status_code == 304
    assert again.headers["etag"] == first.headers["etag"]
