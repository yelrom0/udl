"""API documentation pages (32.22): bundled assets, CSP, ETag and the not-built answer."""

# System Imports
from pathlib import Path

# Package Imports
import httpx
from fastapi import FastAPI

# Local Imports
from udl.interfaces.api.docs import add_docs_routes


async def test_docs_pages_use_bundled_assets_and_their_own_csp(tmp_path: Path) -> None:
    for name in (
        "swagger-ui-bundle.js",
        "redoc.standalone.js",
        "swagger-initializer.js",
        "redoc-initializer.js",
    ):
        (tmp_path / name).write_text("// " + name)
    app = FastAPI(docs_url=None, redoc_url=None)
    add_docs_routes(app, dist=tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for page in ("/docs", "/redoc"):
            answer = await client.get(page)
            assert answer.status_code == 200
            policy = answer.headers["content-security-policy"]
            assert "script-src 'self'" in policy
            assert "base-uri 'none'" in policy
            assert "object-src 'none'" in policy
            assert "font-src 'self'" in policy
            assert "<script" in answer.text
            assert "src=" in answer.text
        asset = await client.get("/api-docs/swagger-ui-bundle.js")
        assert asset.status_code == 200
        etag = asset.headers["etag"]
        again = await client.get("/api-docs/swagger-ui-bundle.js", headers={"If-None-Match": etag})
        assert again.status_code == 304
        assert (await client.get("/api-docs/..%2Fsecret")).status_code == 404


async def test_docs_pages_say_when_the_bundle_is_not_built(tmp_path: Path) -> None:
    app = FastAPI(docs_url=None, redoc_url=None)
    add_docs_routes(app, dist=tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for page in ("/docs", "/redoc"):
            answer = await client.get(page)
            assert answer.status_code == 200
            assert "make web" in answer.text


async def test_every_file_both_pages_name_is_bundled_and_served(tmp_path: Path) -> None:
    import re

    from udl.interfaces.api.docs import REDOC_PAGE, SWAGGER_PAGE

    names = set(re.findall(r'(?:src|href)="([^"]+)"', SWAGGER_PAGE + REDOC_PAGE))
    assert names
    for address in names:
        assert "://" not in address
        assert address.startswith("/api-docs/")
        (tmp_path / address.removeprefix("/api-docs/")).write_text("// ok")
    app = FastAPI(docs_url=None, redoc_url=None)
    add_docs_routes(app, dist=tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for address in names:
            assert (await client.get(address)).status_code == 200
