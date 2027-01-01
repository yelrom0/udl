"""
----------
- app.py -
----------

The HTTP API (FastAPI): a route for every operation (planning/archive/01-core.md's Feature
Matrix, and one made for each operation a plugin adds: udl.interfaces.adapters), named after it
(its operationId), and a download's events as server-sent events. The MCP server is at
/mcp (streamable HTTP), on the same service. `udl serve` runs it.

udl's errors are answered as ErrorInfo, with a status that fits (404 for what does not exist,
400 for a tool or options that cannot work...). When api.api_key is set, every route but the
docs (/docs, /redoc, /api-docs/*, /openapi.json) and OAuth's /accounts/callback (checked by its
one-time state) needs it, in the X-API-Key header, /mcp too. Served on localhost (the
default), it answers only requests for localhost: a web page that points its own name at
127.0.0.1 (DNS rebinding) sends that name as the Host, and is refused.
"""

# System Imports
import asyncio
import importlib.metadata
import ipaddress
import json
import logging
import math
import re
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Final, TypeIs
from urllib.parse import parse_qs, quote, urlsplit
from uuid import uuid4

# Package Imports
from fastapi import FastAPI, Request, Response, Security
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import iter_route_contexts
from fastapi.security import APIKeyHeader
from fastapi.sse import EventSourceResponse
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers, MutableHeaders
from starlette.routing import Match, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Local Imports
from udl.audit.context import RequestOrigin, current_origin
from udl.automations.runtime import AutomationRuntime
from udl.config import Settings
from udl.core.operations import Caller, asked_workspace, current_caller, current_workspace
from udl.core.service import ServiceFactory, UDLService
from udl.db.manager import DBManager
from udl.errors import DoesNotExist, ErrorCode, ErrorInfo, NotAllowed, UDLError, Unauthorized
from udl.hub.config import not_a_hub
from udl.hub.operations import HubOperations, hub_operations
from udl.hub.services import WorkspaceRuntimes, WorkspaceServices
from udl.integrations.accounts import CALLBACK_PATH
from udl.interfaces.adapters import add_hub_routes, add_routes
from udl.interfaces.api.docs import add_docs_routes
from udl.interfaces.api.routes import accounts, chains, downloads, events, sites, system
from udl.interfaces.api.stopping import StopRequests
from udl.interfaces.body_limit import BodyLimit
from udl.interfaces.compression import Compression
from udl.interfaces.mcp.server import create_server
from udl.interfaces.proxy import ForwardedHeaders
from udl.interfaces.security import (
    API_KEY_HEADER,
    WORKSPACE_HEADER,
    AgentTokens,
    api_key_of,
    workspace_in_path,
)
from udl.interfaces.streams import McpAccessStream
from udl.interfaces.web.app import add_web_routes
from udl.interfaces.web.oauth import add_oauth_routes
from udl.interfaces.web.passkeys import add_passkey_routes
from udl.interfaces.web.people import add_people_routes
from udl.interfaces.web.sessions import (
    PeopleAuth,
    add_session_routes,
    authenticate,
    caller_known,
    renew_session_cookie,
)
from udl.people.access_changes import AccessWatcher
from udl.people.oauth_server import OAuthServer
from udl.people.permissions import connect_refused, may_connect
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import OAUTH_ACCESS_PREFIX
from udl.people.sessions import PersonSessions

log = logging.getLogger(__name__)

_STATUS: Final[dict[ErrorCode, int]] = {
    ErrorCode.DOES_NOT_EXIST: 404,
    ErrorCode.NOT_ALLOWED: 403,
    ErrorCode.CONFIRMATION_REQUIRED: 403,
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.PLUGIN_ERROR: 400,  # (the request names a tool udl does not have)
    ErrorCode.CONFIG_ERROR: 400,  # (or options the tool does not take)
    ErrorCode.DATABASE_ERROR: 503,
    ErrorCode.DUPLICATE_KEY: 409,  # (a name another record has)
    ErrorCode.SECRET_STORE_ERROR: 503,
    ErrorCode.MISSING_SECRET: 503,
    ErrorCode.TEMPLATE_FAILED: 400,
    ErrorCode.REAUTH_REQUIRED: 409,  # (the account needs connecting again)
    ErrorCode.INVALID_FILTER: 400,
    ErrorCode.ALREADY_EXISTS: 409,
    ErrorCode.IN_USE: 409,  # (an action a subscription runs)
    ErrorCode.AMBIGUOUS_ACCOUNT: 400,  # (which account?)
    ErrorCode.CHALLENGE_REQUIRED: 409,  # (an anti-bot check waits for the user)
    ErrorCode.PROVIDER_UNAVAILABLE: 503,  # (an AI provider does not answer)
    ErrorCode.RATE_LIMITED: 429,  # (too many sign-in attempts)
    ErrorCode.REQUEST_TOO_LARGE: 413,
    ErrorCode.SERVER_BUSY: 503,
}

_LOCAL_HOSTS: Final = frozenset({"localhost"})

MCP_PATH: Final = "/mcp"

READY_TIMEOUT: Final = 2.0
"""How long /readyz waits for each database's health check (the primary, and a hub's) before
answering 503."""

_DESCRIPTION: Final = """\
udl works out how to download a URL (yt-dlp, gallery-dl, a plain HTTP download, the page's
HTML, or a browser) and remembers what worked for the site.

Every operation is also a command (`udl --help`) and an MCP tool (at /mcp, and `udl mcp`).
"""

_api_key = APIKeyHeader(
    name=API_KEY_HEADER,
    auto_error=False,
    description="The server's API key (api.api_key in its config), when it has one.",
)


class _WorkspaceTokens:
    """The agent and chat tokens of the workspace a request names; on a standalone udl, the
    node's own. Only an agent's (or a chat's) token reaches a workspace service."""

    def __init__(self, service: UDLService, workspaces: WorkspaceServices | None) -> None:
        self.service = service
        self.workspaces = workspaces

    async def principal_for(self, token: str, *, touch: bool = True) -> Principal | None:
        from udl.plugins.apps.orch.tokens import tokens_for

        service = self.service
        if self.workspaces is not None:
            try:
                service = await self.workspaces.get(current_workspace.get() or "default")
            except DoesNotExist, NotAllowed:
                return None
        return await tokens_for(service).principal_for(token, touch=touch)


async def require_api_key(
    request: Request, response: Response, key: Annotated[str | None, Security(_api_key)]
) -> None:
    # (The key's header, or a live session's cookie: udl.interfaces.web.sessions. The header is
    # asked for here as well as read there, so the schema documents it.)
    # (Which sets current_principal as well: the operations the request runs are held to it.)
    await authenticate(
        request.app.state.settings,
        request,
        tokens=_WorkspaceTokens(request.app.state.service, request.app.state.workspace_services),
    )
    renew_session_cookie(request, response, request.app.state.settings)


async def _audit_keys(request: Request) -> JSONResponse:
    """The hub's audit signing keys: the one it uses now and every earlier one."""
    from udl.audit.keys import AuditSigningKeys
    from udl.db.records import RecordQuery

    workspaces = request.app.state.workspace_services
    if request.app.state.settings.hub.enabled and workspaces is not None:
        db = workspaces.hub
    else:
        db = request.app.state.service.db
    found = await db.list_records(AuditSigningKeys, RecordQuery(limit=1))
    if not found:
        return JSONResponse({"current": None, "keys": []})
    record = found[0]
    return JSONResponse(
        {
            "current": record.current,
            "keys": [key.model_dump(mode="json") for key in record.keys],
        }
    )


def accounts_callback_url(settings: Settings) -> str:
    """The URL OAuth authorizations send the browser back to: the public URL when one is
    configured, else this server's local address."""
    base = settings.public_url or f"http://127.0.0.1:{settings.api.port}"
    return f"{base.rstrip('/')}{CALLBACK_PATH}"


class _McpRoute(Route):
    """An MCP route: a personal token may call it."""

    allows_tokens: bool = True

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        match, child_scope = super().matches(scope)
        if match is not Match.NONE:
            # (A plain Starlette Route does not put itself in the child scope, so a token
            # could never see allows_tokens; the MCP route must name itself as the route.)
            child_scope["route"] = self
        return match, child_scope


def validation_error_response(error: RequestValidationError) -> JSONResponse:
    """A 422 answer with the fields and messages only, never the request's input."""
    details: list[dict[str, object]] = []
    for one in error.errors():
        item: dict[str, object] = {}
        for key, value in one.items():
            if key == "input":
                continue
            item[str(key)] = value
        details.append(item)
    return JSONResponse(jsonable_encoder({"detail": details}), 422)


def create_app(
    settings: Settings,
    *,
    make_service: ServiceFactory = UDLService,
    stopping: asyncio.Event | None = None,
) -> FastAPI:
    """The API, on a service made from `settings` (started and closed by the app's lifespan).
    The service is made first: the operations its plugins add are routes too. `stopping` is set
    when the server is told to stop, so live streams end before the lifespan shutdown."""
    stopping = stopping if stopping is not None else asyncio.Event()
    service = make_service(settings)
    public = settings.public_url
    public_host = urlsplit(public).hostname if public else None
    callback_url = accounts_callback_url(settings)
    service.accounts.callback_url = callback_url  # (OAuth's answers)
    workspace_services: WorkspaceServices | None = None
    workspace_runtimes: WorkspaceRuntimes | None = None

    async def mcp_service() -> UDLService:
        if workspace_services is None:
            return service
        return await workspace_services.get(current_workspace.get() or "default")

    def hub_operations_for() -> HubOperations | None:
        if workspace_services is None:
            return None
        return HubOperations(
            workspace_services,
            workspace_runtimes,
            lambda: app.state.oauth_server,
            lambda: getattr(app.state, "lockout", None),
        )

    mcp = create_server(
        mcp_service,
        service.operations,
        hub_operations_for if settings.hub.enabled else None,
        auth_service=lambda: service,
        website_url=settings.public_url if settings.web.enabled else None,
    )
    # (Called for its side effect: it creates mcp.session_manager, which the ASGI app below
    # serves with the transport-security settings for host.)
    mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        host=settings.api.host,
        transport_security=_mcp_transport_security(settings, public_host),
    )
    mcp_endpoint = StreamableHTTPASGIApp(mcp.session_manager)
    if settings.hub.enabled:
        workspace_services = WorkspaceServices(
            settings,
            registry=service.registry,
            clock=service.clock,
            make_service=make_service,
            callback_url=callback_url,
        )
        workspace_runtimes = WorkspaceRuntimes(workspace_services)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        # (The MCP sessions end before any database closes: a call that is still running then, and
        # its audit entry, end on an open one.)
        if workspace_services is not None and workspace_runtimes is not None:
            async with service, workspace_services, mcp.session_manager.run(), workspace_runtimes:
                yield
            return
        async with service, mcp.session_manager.run():
            if not settings.automations.enabled:
                yield
                return
            async with AutomationRuntime(service):  # (unless [automations] enabled = false)
                yield

    app = FastAPI(
        title="udl",
        version=importlib.metadata.version("udl"),
        description=_DESCRIPTION,
        lifespan=lifespan,
        dependencies=[Security(require_api_key)],
        docs_url=None,
        redoc_url=None,
    )
    add_docs_routes(app)
    app.state.settings = settings
    app.state.stopping = stopping
    app.state.service = service
    app.state.workspace_services = workspace_services
    app.state.workspace_runtimes = workspace_runtimes
    app.state.sessions = service.sessions
    person_sessions = (
        PersonSessions(workspace_services.hub, clock=service.clock)
        if workspace_services is not None
        else None
    )
    app.state.person_sessions = person_sessions
    app.state.people = (
        PeopleAuth(workspace_services.hub, person_sessions, service.clock)
        if workspace_services is not None and person_sessions is not None
        else None
    )
    app.state.oauth_server = (
        OAuthServer(workspace_services.hub, settings, clock=service.clock)
        if workspace_services is not None
        and settings.hub.enabled
        and settings.hub.oauth.enabled
        and settings.hub.public_url is not None
        else None
    )
    # (Health checks call these by address, with any Host, and need no key: a status and no
    # other detail.)
    app.router.routes.insert(0, Route("/healthz", _health, methods=["GET"]))
    app.router.routes.insert(0, Route("/readyz", _ready, methods=["GET"]))
    app.router.routes.insert(
        0, Route("/.well-known/udl-audit-keys.json", _audit_keys, methods=["GET"])
    )
    # (The event stream before the generated routes: /events/stream is not /events/{id}.)
    for router in (downloads.router, sites.router, chains.router, system.router, events.router):
        app.include_router(router)
    add_routes(app, service.operations)  # (the operations plugins add)
    if settings.hub.enabled:
        add_hub_routes(app, hub_operations())  # (the hub's workspace operations)

    # (A route rather than a mount, which would answer only /mcp/...)
    tokens = _WorkspaceTokens(service, workspace_services)
    people = app.state.people
    for path in (MCP_PATH, "/w/{workspace}/mcp"):
        route = _McpRoute(
            path,
            McpWorkspace(
                KeyRequired(
                    McpConnect(mcp_endpoint, mcp_service, hub_services=lambda: workspace_services),
                    settings,
                    tokens,
                    people=people,
                    service_for=mcp_service,
                )
            ),
        )
        app.router.routes.append(route)
    # (Before /accounts/{account}; and a route of Starlette's, so no API key is asked for: the
    # authorization's one-time state is what it is checked by.)
    app.router.routes.insert(0, Route(CALLBACK_PATH, accounts.callback, methods=["GET"]))
    if settings.hub.enabled:
        add_passkey_routes(app, settings)  # (passkey registration and sign-in on a hub)
    add_people_routes(app, settings)  # (people sign-in, invitations and account; /auth/methods)
    add_oauth_routes(app, settings)  # (remote MCP authorization; hub with a public URL)
    if settings.web.enabled:
        add_web_routes(app, settings)  # (the web UI at /ui, which needs no API key)
        add_session_routes(app, settings)  # (signing in, which cannot need the key)

    @app.exception_handler(RequestValidationError)
    async def request_error(request: Request, error: RequestValidationError) -> JSONResponse:
        return validation_error_response(error)

    @app.exception_handler(UDLError)
    async def udl_error(request: Request, error: UDLError) -> JSONResponse:
        status = _STATUS.get(error.code, 500)
        info = error.to_info()
        headers: dict[str, str] = {}
        if status == 401:
            headers["WWW-Authenticate"] = API_KEY_HEADER
        if info.retry_after is not None:
            headers["Retry-After"] = str(max(1, math.ceil(info.retry_after)))
        return JSONResponse(info.model_dump(mode="json"), status, headers)

    @app.exception_handler(Exception)
    async def bug(request: Request, error: Exception) -> JSONResponse:
        # (The details go to the log, not in the answer.)
        log.error("%s %s failed", request.method, request.url.path, exc_info=error)
        failed = ErrorInfo(code=ErrorCode.UDL_ERROR, message="udl failed; its log says why")
        return JSONResponse(failed.model_dump(mode="json"), 500)

    # (The stream patterns are read once, after every route is there: a route added later is
    # not a stream the middleware knows.)
    stream_patterns = tuple(
        route.path_regex
        for route in iter_route_contexts(app.routes)
        if getattr(route, "response_class", None) is EventSourceResponse
        and hasattr(route, "path_regex")
    )
    app.add_middleware(CalledThroughTheAPI, stream_patterns=stream_patterns)
    app.add_middleware(ForwardedHeaders, trusted_proxies=settings.hub.trusted_proxies)
    if is_local(settings.api.host) or (settings.hub.enabled and public_host is not None):
        app.add_middleware(LocalHostsOnly, public_host=public_host)
    app.add_middleware(StopRequests, stopping=stopping)
    app.add_middleware(Compression)

    async def caller_is_known(scope: Scope) -> bool:
        return await caller_known(settings, Request(scope), tokens=tokens, people=people)

    app.add_middleware(BodyLimit, caller_known=caller_is_known)
    return app


def _mcp_transport_security(
    settings: Settings, public_host: str | None
) -> TransportSecuritySettings | None:
    """What the MCP server's own Host and Origin check allows: the loopback names and, when
    set, `public_url`'s host and origin. On a non-loopback bind it applies on a hub only."""
    if not is_local(settings.api.host) and (not settings.hub.enabled or public_host is None):
        return None
    hosts = [
        "127.0.0.1",
        "127.0.0.1:*",
        "localhost",
        "localhost:*",
        "[::1]",
        "[::1]:*",
    ]
    origins = [
        "http://127.0.0.1",
        "http://127.0.0.1:*",
        "http://localhost",
        "http://localhost:*",
        "http://[::1]",
        "http://[::1]:*",
    ]
    public = settings.public_url
    if public is not None:
        parsed = urlsplit(public)
        netloc = parsed.netloc
        hosts.append(netloc)
        if public_host is not None:
            bracketed = f"[{public_host}]" if ":" in public_host else public_host
            hosts.extend([public_host, bracketed, f"{bracketed}:*"])
        origins.append(f"{parsed.scheme}://{netloc}")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=list(dict.fromkeys(hosts)),
        allowed_origins=list(dict.fromkeys(origins)),
    )


async def _health(request: Request) -> JSONResponse:
    """Liveness: udl is answering; it never touches the database."""
    return JSONResponse({"status": "ok"})


async def _ready(request: Request) -> JSONResponse:
    """Readiness: the service's primary database, and on a hub the hub's own database, answer
    their health checks."""
    service: UDLService = request.app.state.service
    targets: list[tuple[str, DBManager]] = [("primary", service.db)]
    workspaces = request.app.state.workspace_services
    if request.app.state.settings.hub.enabled and workspaces is not None:
        targets.append(("hub", workspaces.hub))
    healthy = True
    for name, manager in targets:
        try:
            async with asyncio.timeout(READY_TIMEOUT):
                ok = await manager.database(manager.primary).health()
        except Exception as error:  # noqa: BLE001 - readiness reports it, never raises
            log.warning(
                "The %s database failed its readiness check: %s", name, type(error).__name__
            )
            healthy = False
        else:
            if not ok:
                log.warning("The %s database failed its readiness check", name)
                healthy = False
    if healthy:
        return JSONResponse({"status": "ok"})
    return JSONResponse({"status": "unavailable"}, 503)


# ---------------------------------------------------------------------------------------------
# Who is answered
# ---------------------------------------------------------------------------------------------


_OF_NO_WORKSPACE: Final = ("/healthz", "/readyz", "/ui/assets/")
"""The paths whose answer is the same for every workspace: no name is looked up for them."""


async def _current_name(scope: Scope, name: str) -> str:
    """What the workspace the request calls `name` is called now: on a hub, a renamed
    workspace's old names still lead to it. `name` as it is when the hub's database cannot be
    read (the request itself says so)."""
    if str(scope.get("path", "")).startswith(_OF_NO_WORKSPACE):
        return name
    state = getattr(scope.get("app"), "state", None)
    workspaces: WorkspaceServices | None = getattr(state, "workspace_services", None)
    if workspaces is None:
        return name
    try:
        return await workspaces.current_name(name)
    except UDLError:
        return name


class McpWorkspace:
    """Sets the workspace an MCP request is for (current_workspace): `/mcp` is the default
    workspace, and `/w/{workspace}/mcp` the workspace its path names."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        name = (workspace_in_path(path) if isinstance(path, str) else None) or "default"
        asked = asked_workspace.set(name)
        chosen = current_workspace.set(await _current_name(scope, name))
        try:
            await self.app(scope, receive, send)
        finally:
            current_workspace.reset(chosen)
            asked_workspace.reset(asked)


def _is_object_dict(value: object) -> TypeIs[dict[object, object]]:
    return isinstance(value, dict)


class McpConnect:
    """Writes an audit entry `mcp.connected` when an MCP client initializes a session, with
    the name and version it calls itself."""

    def __init__(
        self,
        app: ASGIApp,
        service_for: Callable[[], Awaitable[UDLService]],
        *,
        hub_services: Callable[[], WorkspaceServices | None] | None = None,
    ) -> None:
        self.app = app
        self.service_for = service_for
        self.hub_services = hub_services

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        more = True
        while more:
            message = await receive()
            chunks.append(message.get("body", b""))
            more = message.get("more_body", False)
        body = b"".join(chunks)
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        seen: list[int] = []

        async def capture(message: Message) -> None:
            if message["type"] == "http.response.start":
                seen.append(int(message.get("status", 0)))
            await send(message)

        await self.app(scope, replay, capture)
        if seen != [200]:
            return
        try:
            loaded: object = json.loads(body)
        except ValueError, UnicodeDecodeError:
            return
        if not _is_object_dict(loaded) or loaded.get("method") != "initialize":
            return
        params = loaded.get("params")
        info: object = params.get("clientInfo") if _is_object_dict(params) else None
        client: dict[str, object] = {}
        if _is_object_dict(info):
            for key, value in info.items():
                if isinstance(key, str) and (
                    isinstance(value, (str, int, float, bool)) or value is None
                ):
                    client[key] = value
        from udl.audit.writer import audit_mcp_connected, audit_switch

        path = scope.get("path", "")
        hub = self.hub_services() if self.hub_services is not None else None
        if hub is not None and not (isinstance(path, str) and path.startswith("/w/")):
            # (`/mcp` on a hub is not a workspace's: a hub tool must never open the default one.)
            enabled, choices = await audit_switch(hub.audit_state, hub.settings.audit)
            await audit_mcp_connected(
                state=hub.audit_state,
                db=hub.hub,
                log_name="hub",
                audit=hub.settings.audit,
                enabled=enabled,
                clock=hub.clock,
                who=current_principal.get(),
                client=client,
                secret_store=hub.base_store(),
                choices=choices,
            )
            return
        try:
            service = await self.service_for()
        except UDLError:
            return  # (an unknown or suspended workspace: the tool call itself says why)
        enabled, choices = await audit_switch(service.audit_state, service.settings.audit)
        await audit_mcp_connected(
            state=service.audit_state,
            db=service.db,
            log_name=service.audit_log,
            audit=service.settings.audit,
            enabled=enabled,
            clock=service.clock,
            who=current_principal.get(),
            client=client,
            secret_store=service.secrets,
            choices=choices,
        )


class KeyRequired:
    """An ASGI app (the MCP server) behind the API key, when the server has one."""

    def __init__(
        self,
        app: ASGIApp,
        settings: Settings,
        tokens: AgentTokens | None = None,
        *,
        people: PeopleAuth | None = None,
        service_for: Callable[[], Awaitable[UDLService]] | None = None,
    ) -> None:
        self.app = app
        self.settings = settings
        self.tokens = tokens
        self.people = people
        self.service_for = service_for
        """The hub's people stores, so a personal token reaches /mcp as it does the API."""

    def _challenge(self, scope: Scope, *, invalid_token: bool = False) -> str:
        settings = self.settings
        if (
            not settings.hub.enabled
            or not settings.hub.oauth.enabled
            or settings.hub.public_url is None
        ):
            return API_KEY_HEADER
        path = quote(str(scope.get("path", "")), safe="/")
        base = str(settings.hub.public_url).rstrip("/")
        metadata = f"{base}/.well-known/oauth-protected-resource{path}"
        error = 'error="invalid_token", ' if invalid_token else ""
        return f'Bearer {error}resource_metadata="{metadata}", scope="read write"'

    async def _refuse(
        self, scope: Scope, receive: Receive, send: Send, error: Unauthorized | NotAllowed
    ) -> None:
        if isinstance(error, Unauthorized):
            sent = api_key_of(Request(scope).headers) or ""
            refused = JSONResponse(
                error.to_info().model_dump(mode="json"),
                401,
                {
                    "WWW-Authenticate": self._challenge(
                        scope, invalid_token=sent.startswith(OAUTH_ACCESS_PREFIX)
                    )
                },
            )
        else:
            # (A write from another origin: answered here, as the API's own handler would.)
            refused = JSONResponse(error.to_info().model_dump(mode="json"), 403)
        await refused(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def current_principal_for_mcp() -> Principal:
            request = Request(scope)
            principal = await authenticate(
                self.settings,
                request,
                tokens=self.tokens,
                allow_cookie=False,
                via=Caller.MCP,
                people=self.people,
            )
            if principal.kind is PrincipalKind.USER and not may_connect(
                principal.role, hub_admin=principal.hub_admin
            ):
                raise connect_refused(current_workspace.get() or "default")
            return principal

        try:
            # (The key, a token or the owner: no page speaks MCP with a cookie. A write's origin
            # is still checked, as everywhere.)
            principal = await current_principal_for_mcp()
        except (Unauthorized, NotAllowed) as e:
            await self._refuse(scope, receive, send, e)
            return
        name = current_workspace.get() or "default"
        if (
            self.settings.hub.enabled
            and self.settings.hub.public_url is not None
            and principal.workspace is not None
            and (api_key_of(Request(scope).headers) or "").startswith(OAUTH_ACCESS_PREFIX)
        ):
            name = principal.workspace
            current_workspace.set(name)
        if not self.settings.hub.enabled and name != "default":
            refused = JSONResponse(not_a_hub(name).to_info().model_dump(mode="json"), 404)
            await refused(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        if isinstance(state, dict):
            state["workspace"] = name
        called = current_principal.set(principal)

        async def recheck(watcher: AccessWatcher) -> Principal | Unauthorized | NotAllowed:
            watcher.reset()
            try:
                return await current_principal_for_mcp()
            except (Unauthorized, NotAllowed) as error:
                return error

        async def refuse(error: Unauthorized | NotAllowed) -> None:
            await self._refuse(scope, receive, send, error)

        stream = McpAccessStream(
            self.app,
            scope,
            receive,
            str(scope.get("method", "GET")),
            send,
            recheck,
            refuse,
            lambda: current_principal.reset(called),
            service_for=self.service_for,
        )
        await stream.run()


def is_local(host: str) -> bool:
    """Whether `host` (a name or an address, without a port) is this machine's loopback."""
    if host in _LOCAL_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class CalledThroughTheAPI:
    """Marks the operations a request runs as the API's (current_caller), in the request's own
    task (a plain ASGI middleware, unlike Starlette's BaseHTTPMiddleware)."""

    def __init__(self, app: ASGIApp, *, stream_patterns: tuple[re.Pattern[str], ...] = ()) -> None:
        self.app = app
        self.stream_patterns = stream_patterns

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        header_workspace = headers.get(WORKSPACE_HEADER)
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        asked = [value for value in query.get("workspace", []) if value]
        is_stream = any(pattern.match(scope.get("path", "")) for pattern in self.stream_patterns)
        workspace = header_workspace or "default"
        if asked and is_stream:
            if len(set(asked)) > 1 or (
                header_workspace is not None and any(value != header_workspace for value in asked)
            ):
                refused = ErrorInfo(
                    code=ErrorCode.NOT_ALLOWED,
                    message="The workspace in the address and the header are different",
                    hint="Ask for one workspace: choose another from the menu instead.",
                )
                response = JSONResponse(refused.model_dump(mode="json"), 403)
                await response(scope, receive, send)
                return
            workspace = asked[0]
        request_id = headers.get("x-request-id") or uuid4().hex
        client = scope.get("client")
        origin_data = RequestOrigin(
            address=client[0] if client is not None else None,
            user_agent=headers.get("user-agent"),
            request_id=request_id,
        )
        called = current_caller.set(Caller.API)
        named = asked_workspace.set(workspace)
        chosen = current_workspace.set(await _current_name(scope, workspace))
        principal = current_principal.set(None)
        origin = current_origin.set(origin_data)

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                outgoing = MutableHeaders(scope=message)
                if "x-request-id" not in outgoing:
                    outgoing["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            current_origin.reset(origin)
            current_principal.reset(principal)
            current_workspace.reset(chosen)
            asked_workspace.reset(named)
            current_caller.reset(called)


class LocalHostsOnly:
    """Answers only requests whose Host header is a loopback name or address (or the public
    URL's host, when one is set), with 421 otherwise; /healthz and /readyz answer any Host."""

    def __init__(self, app: ASGIApp, *, public_host: str | None = None) -> None:
        self.app = app
        self.public_host = public_host.lower() if public_host else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = scope.get("path", "")
            if path in ("/healthz", "/readyz"):
                await self.app(scope, receive, send)
                return
            host = Headers(scope=scope).get("host", "")
            name = urlsplit(f"//{host}").hostname or ""
            allowed = is_local(name) or (
                self.public_host is not None and name.lower() == self.public_host
            )
            if not allowed:
                ours = (
                    "localhost" if self.public_host is None else f"localhost or {self.public_host}"
                )
                refused = ErrorInfo(
                    code=ErrorCode.NOT_ALLOWED,
                    message=f"This udl answers only requests for {ours}, not {host!r}",
                    hint="To serve other machines, set [hub] public_url (or [web] public_url) "
                    "to the address people use, and an api.api_key.",
                )
                response = JSONResponse(refused.model_dump(mode="json"), 421)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
