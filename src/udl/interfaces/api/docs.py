"""The API's own documentation pages, served from udl's bundle (32.22)."""

# System Imports
from pathlib import Path
from typing import Final

# Package Imports
from fastapi import FastAPI, Request
from starlette.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from starlette.routing import Route

# Local Imports
from udl.interfaces.web.app import DIST

DOCS_DIST: Final = DIST / "api-docs"

DOCS_HEADERS: Final[dict[str, str]] = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
        "worker-src 'self' blob:; base-uri 'none'; object-src 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}

NO_DOCS: Final = """\
<!doctype html>
<html lang="en">
\t<head>
\t\t<meta charset="utf-8" />
\t\t<title>udl</title>
\t</head>
\t<body>
\t\t<h1>udl</h1>
\t\t<p>The API documentation is not built.</p>
\t\t<p>Run <code>make web</code>, then load this page again.</p>
\t</body>
</html>
"""

SWAGGER_PAGE: Final = """\
<!doctype html>
<html lang="en">
\t<head>
\t\t<meta charset="utf-8" />
\t\t<title>udl — Swagger UI</title>
\t\t<link rel="stylesheet" href="/api-docs/swagger-ui.css" />
\t</head>
\t<body>
\t\t<div id="swagger-ui"></div>
\t\t<script src="/api-docs/swagger-ui-bundle.js"></script>
\t\t<script src="/api-docs/swagger-ui-standalone-preset.js"></script>
\t\t<script src="/api-docs/swagger-initializer.js"></script>
\t</body>
</html>
"""

REDOC_PAGE: Final = """\
<!doctype html>
<html lang="en">
\t<head>
\t\t<meta charset="utf-8" />
\t\t<title>udl — ReDoc</title>
\t\t<style>
\t\t\timg[alt="redocly logo"] { display: none !important; }
\t\t</style>
\t</head>
\t<body>
\t\t<div id="redoc"></div>
\t\t<script type="module" src="/api-docs/redoc-initializer.js"></script>
\t</body>
</html>
"""


def add_docs_routes(app: FastAPI, *, dist: Path | None = None) -> None:
    """Serve /docs and /redoc and their bundled assets, with the pages' own CSP."""
    root = DOCS_DIST if dist is None else dist

    async def docs(_request: Request) -> Response:
        if not (root / "swagger-ui-bundle.js").is_file():
            return HTMLResponse(NO_DOCS, headers={**DOCS_HEADERS, "Cache-Control": "no-cache"})
        return HTMLResponse(SWAGGER_PAGE, headers={**DOCS_HEADERS, "Cache-Control": "no-cache"})

    async def redoc(_request: Request) -> Response:
        if not (root / "redoc.standalone.js").is_file():
            return HTMLResponse(NO_DOCS, headers={**DOCS_HEADERS, "Cache-Control": "no-cache"})
        return HTMLResponse(REDOC_PAGE, headers={**DOCS_HEADERS, "Cache-Control": "no-cache"})

    async def asset(request: Request) -> Response:
        relative = request.path_params["path"]
        if not relative or relative.startswith(".") or "/" in relative or "\\" in relative:
            return PlainTextResponse("not found", 404, headers=DOCS_HEADERS)
        path = root / relative
        if not path.is_file():
            return PlainTextResponse("not found", 404, headers=DOCS_HEADERS)
        answer = FileResponse(
            path,
            headers={**DOCS_HEADERS, "Cache-Control": "no-cache"},
            stat_result=path.stat(),
        )
        etag = answer.headers["etag"]
        if_none_match = request.headers.get("if-none-match")
        if if_none_match is not None and etag in {
            part.strip() for part in if_none_match.split(",")
        }:
            return Response(
                status_code=304,
                headers={**DOCS_HEADERS, "Cache-Control": "no-cache", "ETag": etag},
            )
        return answer

    app.router.routes.append(Route("/docs", docs, methods=["GET"]))
    app.router.routes.append(Route("/redoc", redoc, methods=["GET"]))
    app.router.routes.append(Route("/api-docs/{path:path}", asset, methods=["GET"]))
