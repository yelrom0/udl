"""API documentation pages (32.22): bundled assets, CSP, ETag and the not-built answer."""

# System Imports
import json
import re
from pathlib import Path

# Package Imports
import httpx
from fastapi import FastAPI

# Local Imports
from udl.interfaces.api.docs import REDOC_PAGE, SWAGGER_PAGE, add_docs_routes

FILES = (
    Path(__file__).resolve().parents[3] / "web" / "packages" / "shell" / "api-docs" / "files.json"
)


def _make(root: Path) -> FastAPI:
    for name in (
        "swagger-ui-bundle.js",
        "swagger-ui-standalone-preset.js",
        "swagger-ui.css",
        "redoc.standalone.js",
        "swagger-initializer.js",
        "redoc-initializer.js",
        "font.css",
    ):
        (root / name).write_text("// " + name)
    app = FastAPI(docs_url=None, redoc_url=None)
    add_docs_routes(app, dist=root)
    return app


async def test_docs_pages_use_bundled_assets_and_their_own_csp(tmp_path: Path) -> None:
    app = _make(tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for page, addresses in (
            (
                "/docs",
                [
                    "/api-docs/swagger-ui.css",
                    "/api-docs/swagger-ui-bundle.js",
                    "/api-docs/swagger-ui-standalone-preset.js",
                    "/api-docs/swagger-initializer.js",
                ],
            ),
            ("/redoc", ["/api-docs/redoc-initializer.js"]),
        ):
            answer = await client.get(page)
            assert answer.status_code == 200
            policy = answer.headers["content-security-policy"]
            assert "script-src 'self'" in policy
            assert "base-uri 'none'" in policy
            assert "object-src 'none'" in policy
            assert "font-src 'self'" in policy
            for address in addresses:
                assert address in answer.text
            assert '<link rel="icon" href="/ui/favicon.svg" type="image/svg+xml" />' in answer.text
            assert "img-src 'self'" in policy
        asset = await client.get("/api-docs/swagger-ui-bundle.js")
        assert asset.status_code == 200
        etag = asset.headers["etag"]
        again = await client.get("/api-docs/swagger-ui-bundle.js", headers={"If-None-Match": etag})
        assert again.status_code == 304
        listed = await client.get(
            "/api-docs/swagger-ui-bundle.js", headers={"If-None-Match": f'"other", {etag}'}
        )
        assert listed.status_code == 304
        stale = await client.get(
            "/api-docs/swagger-ui-bundle.js", headers={"If-None-Match": '"stale"'}
        )
        assert stale.status_code == 200
        assert (await client.get("/api-docs/..%2Fsecret")).status_code == 404
        assert (await client.get("/api-docs/nope.js")).status_code == 404
        assert (await client.get("/api-docs/")).status_code == 404
        outside = tmp_path.parent / "outside.txt"
        outside.write_text("secret")
        link = tmp_path / "link.js"
        link.symlink_to(outside)
        assert (await client.get("/api-docs/link.js")).status_code == 404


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
            assert '<link rel="icon" href="/ui/favicon.svg" type="image/svg+xml" />' in answer.text
            policy = answer.headers["content-security-policy"]
            assert "base-uri 'none'" in policy
            assert "object-src 'none'" in policy
            assert "img-src 'self'" in policy


async def test_every_file_both_pages_name_is_in_the_build_list(tmp_path: Path) -> None:
    listed = json.loads(FILES.read_text())
    copied = set(listed["swagger"]) | set(listed["redoc"]) | set(listed["starts"])
    names = {
        address
        for address in re.findall(r'(?:src|href)="([^"]+)"', SWAGGER_PAGE + REDOC_PAGE)
        if not address.startswith("/ui/")
    }
    assert names
    for address in names:
        assert "://" not in address
        assert address.startswith("/api-docs/")
        assert address.removeprefix("/api-docs/") in copied
    starts = FILES.parent
    redoc_start = (starts / "redoc-initializer.js").read_text()
    assert "/api-docs/redoc.standalone.js" in redoc_start
    assert "redoc.standalone.js" in copied
    app = _make(tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for address in names:
            assert (await client.get(address)).status_code == 200
