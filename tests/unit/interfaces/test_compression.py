"""
---------------
- test_compression.py -
---------------

45.15 step 4: JSON, HTML, JS and CSS over 1 KB are compressed when the client accepts gzip or
zstd; small answers, no-store answers and event streams are left alone; the ETag differs per
encoding and a 304 answers for each one.
"""

# System Imports
import gzip
import threading
from collections.abc import Iterator

# Package Imports
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.testclient import TestClient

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

    @app.get("/tagged")
    def tagged(request: Request) -> Response:
        etag = '"raw"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
        return Response(
            BIG,
            media_type="application/json",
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
