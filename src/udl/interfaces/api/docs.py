"""The API's own documentation pages, served from udl's bundle (32.22)."""

# System Imports
from pathlib import Path
from typing import Final

# Package Imports
from fastapi import FastAPI, Request
from starlette.responses import HTMLResponse, Response
from starlette.routing import Route

# Local Imports
from udl.interfaces.web.app import DIST, file_response

DOCS_DIST: Final = DIST / "api-docs"

# (style-src needs 'unsafe-inline' for Redoc's styled-components and the page's own logo hide.)
DOCS_HEADERS: Final[dict[str, str]] = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
        "worker-src 'self' blob:; base-uri 'none'; object-src 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}

_PAGE_HEADERS: Final[dict[str, str]] = {**DOCS_HEADERS, "Cache-Control": "no-cache"}

NO_DOCS: Final = """\
<!doctype html>
<html lang="en">
\t<head>
\t\t<meta charset="utf-8" />
\t\t<title>udl</title>
\t\t<link rel="icon" href="/ui/favicon.svg" type="image/svg+xml" />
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
\t\t<link rel="icon" href="/ui/favicon.svg" type="image/svg+xml" />
\t\t<link rel="stylesheet" href="/api-docs/font.css" />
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
\t\t<link rel="icon" href="/ui/favicon.svg" type="image/svg+xml" />
\t\t<link rel="stylesheet" href="/api-docs/font.css" />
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
            return HTMLResponse(NO_DOCS, headers=_PAGE_HEADERS)
        return HTMLResponse(SWAGGER_PAGE, headers=_PAGE_HEADERS)

    async def redoc(_request: Request) -> Response:
        if not (root / "redoc.standalone.js").is_file():
            return HTMLResponse(NO_DOCS, headers=_PAGE_HEADERS)
        return HTMLResponse(REDOC_PAGE, headers=_PAGE_HEADERS)

    async def asset(request: Request) -> Response:
        return file_response(
            root,
            request.path_params["path"],
            cache="no-cache",
            if_none_match=request.headers.get("if-none-match"),
            headers=DOCS_HEADERS,
        )

    app.router.routes.append(Route("/docs", docs, methods=["GET"]))
    app.router.routes.append(Route("/redoc", redoc, methods=["GET"]))
    app.router.routes.append(Route("/api-docs/{path:path}", asset, methods=["GET"]))
