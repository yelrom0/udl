"""
------------------
- sessions.py -
------------------

Web sessions and pairing: a browser signs in once (with the API key, or a one-time pairing code
from `udl web pair` / `udl web open`) and keeps a 256-bit token in an HttpOnly cookie. The
session is a WebSession record in the database (its HMAC, not the token), so it outlives a
restart of `udl serve`, and it slides: a use renews it, written at most once an hour.

The cookie alone must not let another site drive udl: a write that comes with the cookie also
needs the CSRF header and an `Origin` naming this server (a browser sends one on every write), and
a write whose `Origin` names another origin is refused, with the key or with the cookie. A sign-in
is origin-checked too, so another site's page cannot post the guesses (a script may send none).
The MCP server takes the key alone: no page speaks MCP with a cookie. A request from loopback
with no cookie is still unauthorized: a session is the person's own, never the address's.
"""

# System Imports
import hashlib
import hmac
import ipaddress
import re
import secrets
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final
from urllib.parse import urlsplit
from uuid import UUID

# Package Imports
from fastapi import FastAPI
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

# Local Imports
from udl.clock import Clock, SystemClock
from udl.config import Settings, normalise_public_url
from udl.core.operations import Caller, asked_workspace
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import (
    WORKSPACE_NOT_ALLOWED_HINT,
    ConfirmationRequired,
    DoesNotExist,
    NotAllowed,
    RateLimited,
    Unauthorized,
)
from udl.interfaces.security import (
    API_KEY_HEADER,
    AgentTokens,
    credentialless_is_owner,
    header_value,
    is_token_credential,
    refuse_token_headers,
)
from udl.interfaces.security import authenticate as authenticate_request
from udl.interfaces.web.records import WebPairing, WebSession
from udl.people.access_changes import notify_access_changed
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import (
    OAUTH_ACCESS_PREFIX,
    TOKEN_PREFIX,
    Membership,
    PersonSession,
    User,
    UserStatus,
)
from udl.people.sessions import PERSON_SESSION_IDLE, PersonSessions, is_confirmed
from udl.people.tokens import AccessTokens

# The cookie the browser keeps, and the header a script must add to a write that uses it.
SESSION_COOKIE: Final = "udl_session"
SESSION_COOKIE_HTTPS: Final = "__Host-udl_session"
DEVICE_WAITING_COOKIE: Final = "udl_device_waiting"
CSRF_HEADER: Final = "X-UDL-CSRF"
CSRF_VALUE: Final = "1"

# A write, which another site's page must not be able to make udl do.
WRITES: Final = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# How many sign-ins one client may try in a minute (a wrong key is a guess at the key).
ATTEMPTS: Final = 10
ATTEMPT_WINDOW: Final = timedelta(minutes=1)

# How often a used session is written again (and its cookie sent again): at most once an hour.
SLIDE_INTERVAL: Final = timedelta(hours=1)

# The one message a spent, expired or unknown pairing code gets.
BAD_PAIRING: Final = "This pairing code is not valid or has expired"


@dataclass(frozen=True)
class SessionCheck:
    """What a request's session cookie is: live or not, and whether this use slid it."""

    live: bool
    slid: bool = False


class SignInRequest(BaseModel):
    """What a browser sends to sign in: exactly one of the API key or a pairing code."""

    model_config = ConfigDict(extra="forbid")

    api_key: SecretStr | None = None
    pairing: str | None = Field(default=None, max_length=43)  # (a real code is 43 chars)

    @model_validator(mode="after")
    def exactly_one(self) -> SignInRequest:
        if (self.api_key is None) == (self.pairing is None):
            raise ValueError('A sign-in is {"api_key": "..."} or {"pairing": "..."}, not both')
        return self


def browser_label(user_agent: str | None) -> str:
    """A short label for a browser, from its User-Agent: "Firefox on Linux", cut to 80
    characters (untrusted text is never stored whole)."""
    if not user_agent:
        return "unknown browser"
    browser = "unknown browser"
    for name, pattern in (
        ("Firefox", r"Firefox/"),
        ("Edge", r"Edg/"),
        ("Chrome", r"Chrome/"),
        ("Safari", r"Version/.*Safari/"),
        ("Chromium", r"Chromium/"),
    ):
        if re.search(pattern, user_agent):
            browser = name
            break
    system = "unknown system"
    for name, pattern in (
        ("Windows", r"Windows NT"),
        ("Android", r"Android"),
        ("iPhone", r"iPhone|iPad"),
        ("macOS", r"Mac OS X|Macintosh"),
        ("Linux", r"Linux|X11"),
    ):
        if re.search(pattern, user_agent):
            system = name
            break
    if browser == "unknown browser" and system == "unknown system":
        return user_agent[:80]
    if system == "unknown system":
        return browser[:80]
    return f"{browser} on {system}"[:80]


def client_of(request: Request) -> str:
    """The address a request comes from, as the lockout and rate limits know it."""
    return request.client.host if request.client else "unknown"


class SessionStore:
    """Web sessions and pairing codes, as records on the database (their HMACs, keyed by
    api.api_key, never the token or code itself)."""

    def __init__(
        self,
        settings: Settings,
        db: DBManager,
        *,
        clock: Clock | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.clock = clock or SystemClock()
        self.ttl = timedelta(hours=settings.web.session_hours)
        self.pairing_ttl = timedelta(minutes=settings.web.pairing_minutes)

    @property
    def _key(self) -> bytes | None:
        key = self.settings.api.api_key
        return None if key is None else key.get_secret_value().encode()

    def _digest(self, token: str) -> str | None:
        key = self._key
        if key is None:
            return None
        return hmac.new(key, token.encode(), hashlib.sha256).hexdigest()

    def _now(self) -> datetime:
        return self.clock.now()

    # -- sessions -----------------------------------------------------------------------------

    async def sign_in(self, label: str = "unknown browser") -> str:
        """A new session token for a browser (and the expired ones are swept)."""
        await self._sweep_sessions()
        token = secrets.token_urlsafe(32)  # (256 bits)
        digest = self._digest(token)
        if digest is None:
            return token
        now = self._now()
        await self.db.upsert_record(
            WebSession(
                hash=digest,
                label=label[:80] or "unknown browser",
                expires_at=now + self.ttl,
                last_seen_at=now,
            )
        )
        return token

    async def _find_session(self, token: str | None) -> WebSession | None:
        if not token:
            return None
        digest = self._digest(token)
        if digest is None:
            return None
        found = await self.db.list_records(WebSession, RecordQuery(where={"hash": digest}))
        return found[0] if found else None

    async def is_live(self, token: str | None) -> bool:
        """Whether `token` is a session that has not expired (dropping it when it has)."""
        return (await self.check(token)).live

    async def record(self, token: str | None) -> WebSession | None:
        """The session record `token` names, or None."""
        return await self._find_session(token)

    async def check(self, token: str | None, *, slide: bool = True) -> SessionCheck:
        """Whether `token` is live, and slide it when it is used after an hour (if `slide`; a
        stream does not, because its own Response would lose the renewed cookie)."""
        record = await self._find_session(token)
        if record is None:
            return SessionCheck(False)
        now = self._now()
        if record.expires_at <= now:
            await self.db.delete_record(WebSession, record.id)
            return SessionCheck(False)
        if not slide or now - record.last_seen_at < SLIDE_INTERVAL:
            return SessionCheck(True, False)
        slid = await self.db.update_record(
            record.model_copy(
                update={
                    "expires_at": now + self.ttl,
                    "last_seen_at": now,
                }
            )
        )
        return SessionCheck(slid, slid)

    async def sign_out(self, token: str | None) -> None:
        """End a session (an unknown token is nothing to do)."""
        record = await self._find_session(token)
        if record is not None:
            await self.db.delete_record(WebSession, record.id)
            notify_access_changed(credential=str(record.id))

    async def live(self) -> int:
        """How many sessions have not expired (the expired ones are dropped first)."""
        return await self.count()

    async def count(self) -> int:
        """How many session records there are (sweeping expired ones first)."""
        await self._sweep_sessions()
        return len(await self.db.list_records(WebSession, RecordQuery()))

    async def browsers(self) -> list[WebSession]:
        """The live sessions, newest first (the expired ones are dropped first)."""
        await self._sweep_sessions()
        return await self.db.list_records(WebSession, RecordQuery())

    async def forget(self, record_id: UUID) -> bool:
        """End the session with this id at once; False when there was none."""
        removed = await self.db.delete_record(WebSession, record_id)
        if removed:
            notify_access_changed(credential=str(record_id))
        return removed

    async def _sweep_sessions(self) -> None:
        now = self._now()
        for record in await self.db.list_records(WebSession, RecordQuery()):
            if record.expires_at <= now:
                await self.db.delete_record(WebSession, record.id)

    # -- pairing ------------------------------------------------------------------------------

    async def new_pairing(self) -> tuple[str, datetime]:
        """A new one-time pairing code, and when it expires."""
        await self._sweep_pairings()
        code = secrets.token_urlsafe(32)  # (256 bits)
        expires = self._now() + self.pairing_ttl
        digest = self._digest(code)
        if digest is not None:
            await self.db.upsert_record(WebPairing(hash=digest, expires_at=expires))
        return code, expires

    async def _find_pairing(self, code: str) -> WebPairing | None:
        digest = self._digest(code)
        if digest is None:
            return None
        found = await self.db.list_records(WebPairing, RecordQuery(where={"hash": digest}))
        return found[0] if found else None

    async def pairing_live(self, code: str) -> bool:
        """Whether `code` is a pairing code that has not been spent or expired."""
        record = await self._find_pairing(code)
        if record is None:
            return False
        if record.expires_at <= self._now():
            await self.db.delete_record(WebPairing, record.id)
            return False
        return True

    async def pair(self, code: str, label: str = "unknown browser") -> str | None:
        """Redeem `code` for a new session token; None when it is spent, expired or unknown.

        The code is spent with delete_record(), whose True only one of two racing requests
        gets."""
        record = await self._find_pairing(code)
        if record is None:
            return None
        if record.expires_at <= self._now():
            await self.db.delete_record(WebPairing, record.id)
            return None
        if not await self.db.delete_record(WebPairing, record.id):
            return None
        return await self.sign_in(label)

    async def _sweep_pairings(self) -> None:
        now = self._now()
        for record in await self.db.list_records(WebPairing, RecordQuery()):
            if record.expires_at <= now:
                await self.db.delete_record(WebPairing, record.id)


class Attempts:
    """How many sign-ins a client may try in a window (by the address it comes from)."""

    def __init__(
        self,
        limit: int = ATTEMPTS,
        window: timedelta = ATTEMPT_WINDOW,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.limit = limit
        self.window = window
        self._now = now
        self._tries: dict[str, list[datetime]] = {}

    def allowed(self, client: str) -> bool:
        """Whether `client` may try another sign-in now."""
        return len(self._recent(client)) < self.limit

    def record(self, client: str) -> None:
        """Count a try by `client` (and forget the clients that have gone quiet)."""
        self._sweep()
        self._tries[client] = [*self._recent(client), self._now()]

    def __len__(self) -> int:
        """How many clients it holds a try for (the quiet ones too, until something sweeps them)."""
        return len(self._tries)

    def _sweep(self) -> None:
        """Drop every client whose newest try is older than the window (they may try again)."""
        since = self._now() - self.window
        for client, tries in list(self._tries.items()):
            if not [at for at in tries if at > since]:
                del self._tries[client]

    def _recent(self, client: str) -> list[datetime]:
        since = self._now() - self.window
        recent = [at for at in self._tries.get(client, []) if at > since]
        if recent:
            self._tries[client] = recent
        else:
            self._tries.pop(client, None)
        return recent


def session_store(settings: Settings, db: DBManager, *, clock: Clock | None = None) -> SessionStore:
    """The store for `settings`: a session lives [web] session_hours."""
    return SessionStore(settings, db, clock=clock)


def _is_loopback(host: str) -> bool:
    if host in {"localhost"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_wildcard(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_unspecified
    except ValueError:
        return False


def local_host(host: str) -> str:
    """The host to reach a udl listening on `host` from this machine: 127.0.0.1 for a loopback
    or wildcard address (except IPv6 loopback, which only listens on ::1), else that one address
    itself (bracketed when it is IPv6)."""
    if host.strip("[]") == "::1":
        return "[::1]"
    if not host or _is_loopback(host) or _is_wildcard(host):
        return "127.0.0.1"
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def _web_bases(settings: Settings) -> list[str]:
    """The base URLs this udl's web UI may be reached at: the public URL if set; else the one
    address the API listens on when api.host names one, or loopback and this machine's host name
    when it listens beyond loopback."""
    if settings.public_url:
        return [settings.public_url.rstrip("/")]
    port = settings.api.port
    host = settings.api.host
    if host and not _is_loopback(host) and not _is_wildcard(host):
        return [f"http://{local_host(host)}:{port}"]
    bases = [f"http://{local_host(host)}:{port}"]
    if not _is_loopback(host):
        bases.append(f"http://{socket.gethostname()}:{port}")
    return bases


def web_links(settings: Settings) -> list[str]:
    """The URLs the web UI is reached at (without a pairing code: the server is open)."""
    return [f"{base}/ui/" for base in _web_bases(settings)]


def pairing_links(settings: Settings, code: str) -> list[str]:
    """The URLs a pairing code may be opened at (see _web_bases)."""
    return [f"{base}/ui/pair#{code}" for base in _web_bases(settings)]


def session_cookie_name(settings: Settings) -> str:
    """The session cookie's name: `__Host-` over HTTPS so a neighbouring subdomain cannot set
    it, and `udl_session` on plain HTTP localhost."""
    return SESSION_COOKIE_HTTPS if is_https(settings) else SESSION_COOKIE


def set_session_cookie(
    answer: Response, token: str, settings: Settings, store: SessionStore
) -> None:
    """Give `answer` a session cookie for `token` (a sign-in by the key, a pairing or a passkey)."""
    answer.set_cookie(
        session_cookie_name(settings),
        token,
        max_age=int(store.ttl.total_seconds()),
        httponly=True,
        samesite="strict",
        secure=is_https(settings),
        path="/",
    )


def set_person_session_cookie(answer: Response, token: str, settings: Settings) -> None:
    """Give `answer` the cookie of a signed-in person's session (12 hours)."""
    answer.set_cookie(
        session_cookie_name(settings),
        token,
        max_age=int(PERSON_SESSION_IDLE.total_seconds()),
        httponly=True,
        samesite="strict",
        secure=is_https(settings),
        path="/",
    )


def clear_session_cookie(answer: Response, settings: Settings) -> None:
    """Tell the browser to drop its session cookie (the same name and `secure` as it was set)."""
    answer.delete_cookie(
        session_cookie_name(settings),
        path="/",
        httponly=True,
        samesite="strict",
        secure=is_https(settings),
    )


async def require_confirmed(
    settings: Settings, request: Request, *, allow_key: bool = False
) -> tuple[User | None, PersonSession | None]:
    """The signed-in person and session after a recent confirmation; an API key has neither."""
    principal = await authenticate(settings, request, tokens=tokens_for_request(request))
    if principal.is_agent or principal.is_chat:
        raise NotAllowed(
            "Only a signed-in person may make this change",
            hint="Sign in with a hub account.",
        )
    if not principal.is_user or principal.user_id is None:
        if allow_key and principal.kind is PrincipalKind.OWNER:
            return None, None
        raise Unauthorized(
            "Sign in with a hub account",
            hint="Use the hub's sign-in page, or send the API key as the owner.",
        )
    services = request.app.state.workspace_services
    if services is None:
        raise NotAllowed("This hub has no people accounts")
    user = await services.hub.get_record(User, principal.user_id)
    session = getattr(request.state, "person_session", None)
    if user is None or user.status is not UserStatus.ACTIVE or session is None:
        raise Unauthorized(
            "This account's session is no longer valid",
            hint="Sign in again.",
        )
    clock: Clock = request.app.state.service.clock
    if not is_confirmed(session, clock.now()):
        raise ConfirmationRequired(
            "Confirm it's you before changing how you sign in",
            hint="Confirm with your password or a passkey.",
        )
    return user, session


def renew_session_cookie(request: Request, answer: Response, settings: Settings) -> None:
    """Send the renewed cookie when `authenticate` slid this request's session."""
    person = getattr(request.state, "slid_person_session", None)
    if person is not None:
        set_person_session_cookie(answer, person, settings)
        return
    owner = getattr(request.state, "slid_session", None)
    if owner is not None:
        set_session_cookie(answer, owner, settings, request.app.state.sessions)


def add_session_routes(app: FastAPI, settings: Settings) -> None:
    """`POST /session` (sign in, or pair) and `DELETE /session` (sign out) on `app`.

    (Starlette routes rather than operations: signing in cannot need the key it is given, and
    these are the page's, not the API's — so they are out of the schema and out of the key's
    dependency.)"""
    store: SessionStore = app.state.sessions
    attempts = Attempts()

    async def sign_in(request: Request) -> Response:
        refuse_token_headers(request.headers)
        check_write_origin(settings, request.method, request.headers)
        client = client_of(request)
        if not attempts.allowed(client):
            raise RateLimited(
                "Too many sign-in attempts: try again in a minute",
                hint="A wrong API key is a guess at it, so udl slows the guesses down.",
            )
        attempts.record(client)
        try:
            given = SignInRequest.model_validate_json(await request.body())
        except ValueError:
            return JSONResponse(
                {"detail": 'A sign-in is {"api_key": "..."} or {"pairing": "..."}'}, 400
            )
        if given.pairing is not None:
            token = await store.pair(
                given.pairing, browser_label(request.headers.get("user-agent"))
            )
            if token is None:
                raise Unauthorized(
                    BAD_PAIRING,
                    hint="Run `udl web pair` again for a new link.",
                )
        else:
            if given.api_key is None:
                return JSONResponse(
                    {"detail": 'A sign-in is {"api_key": "..."} or {"pairing": "..."}'}, 400
                )
            await authenticate_request(settings, given.api_key.get_secret_value())
            # (Without a key the server is open: there is nothing to sign in to, so no cookie.)
            if settings.api.api_key is None:
                return Response(status_code=204)
            token = await store.sign_in(browser_label(request.headers.get("user-agent")))
        answer = Response(status_code=204)
        set_session_cookie(answer, token, settings, store)
        return answer

    async def sign_out(request: Request) -> Response:
        refuse_token_headers(request.headers)
        check_write_origin(settings, request.method, request.headers)
        name = session_cookie_name(settings)
        token = request.cookies.get(name)
        await store.sign_out(token)
        person_store: PersonSessions | None = getattr(request.app.state, "person_sessions", None)
        if person_store is not None:
            await person_store.sign_out(token)
        answer = Response(status_code=204)
        clear_session_cookie(answer, settings)
        return answer

    for route in (
        Route("/session", sign_in, methods=["POST"]),
        Route("/session", sign_out, methods=["DELETE"]),
    ):
        app.router.routes.insert(0, route)
    # (The web UI's own preferences: the same cookie, the same checks for writes.)
    from udl.interfaces.web.preferences import add_preference_routes

    add_preference_routes(app, settings)


def _is_stream(request: Request) -> bool:
    """Whether the matched route is a server-sent-events stream (its own Response, which would
    lose a renewed cookie): decided by the route's kind, not its path."""
    route = request.scope.get("route")
    return getattr(route, "response_class", None) is EventSourceResponse


@dataclass(frozen=True)
class PeopleAuth:
    """The hub's people stores, used to resolve sessions and personal tokens."""

    hub: DBManager
    sessions: PersonSessions
    clock: Clock


def _people_auth(request: Request, people: PeopleAuth | None) -> PeopleAuth | None:
    if people is not None:
        return people
    state = getattr(request.app, "state", None)
    found = getattr(state, "people", None)
    if isinstance(found, PeopleAuth):
        return found
    workspaces = getattr(state, "workspace_services", None)
    store = getattr(state, "person_sessions", None)
    if workspaces is None or store is None:
        return None
    service = getattr(state, "service", None)
    clock = getattr(service, "clock", None) or SystemClock()
    return PeopleAuth(workspaces.hub, store, clock)


def _same_principal(one: Principal, other: Principal) -> bool:
    return (
        one.kind is other.kind
        and one.name == other.name
        and one.user_id == other.user_id
        and one.chat == other.chat
    )


def tokens_for_request(request: Request) -> AgentTokens:
    """The agent and chat tokens of the workspace `request` names (the node's own on a
    standalone udl)."""

    class _RequestTokens:
        async def principal_for(self, token: str, *, touch: bool = True) -> Principal | None:
            from udl.core.operations import current_workspace
            from udl.core.service import UDLService
            from udl.plugins.apps.orch.tokens import tokens_for

            state = getattr(request.app, "state", None)
            found = getattr(state, "service", None)
            if not isinstance(found, UDLService):
                return None
            service = found
            workspaces = getattr(state, "workspace_services", None)
            if workspaces is not None:
                try:
                    service = await workspaces.get(current_workspace.get() or "default")
                except DoesNotExist, NotAllowed:
                    return None
            return await tokens_for(service).principal_for(token, touch=touch)

    return _RequestTokens()


async def authenticate(
    settings: Settings,
    request: Request,
    *,
    tokens: AgentTokens | None = None,
    allow_cookie: bool = True,
    via: Caller | None = None,
    people: PeopleAuth | None = None,
) -> Principal:
    """Who a request is: a session cookie, a personal token, an agent's or a chat's token, or
    the server's API key. Two credentials that disagree are refused, never one quietly winning.
    A write from another origin is refused, whoever it is. Who it is is set in
    current_principal, for the operations it runs."""
    current_principal.set(None)
    check_write_origin(settings, request.method, request.headers)
    if via is None:
        via = Caller.API
    people_auth = _people_auth(request, people)
    workspace = current_workspace_name()
    hub = settings.hub.enabled

    auth_header = header_value(request.headers, "Authorization")
    bearer: str | None = None
    if auth_header is not None:
        scheme, _, rest = auth_header.partition(" ")
        token = rest.strip()
        if scheme.lower() == "bearer":
            if not token:
                raise Unauthorized(
                    "The Authorization header must be a Bearer token",
                    hint="Send `Authorization: Bearer <token>`, or use X-API-Key.",
                )
            bearer = token
        # (Another scheme, such as Basic from a proxy in front of udl, is not udl's credential:
        # it is ignored, as if it were not there.)
    key_header = header_value(request.headers, API_KEY_HEADER)
    if (
        bearer is not None
        and key_header is not None
        and not hmac.compare_digest(bearer.encode(), key_header.encode())
    ):
        raise Unauthorized(
            "Two credentials were sent and they disagree",
            hint="Send one: Authorization: Bearer, or X-API-Key, not two different ones.",
        )
    header_token = key_header if key_header is not None else bearer
    if (
        header_token is not None
        and header_token.startswith(OAUTH_ACCESS_PREFIX)
        and not _is_mcp_path(request)
    ):
        raise NotAllowed(
            "An OAuth access token works only at its MCP address",
            hint="Use the MCP address the token was issued for, or call the API another way.",
        )
    if (
        header_token is not None
        and is_token_credential(header_token)
        and not _token_route_allowed(request)
    ):
        raise NotAllowed(
            "A token may only call operations and their streams",
            hint="Sign in with your account for the web UI, or use the owner's API key.",
        )

    cookie_principal: Principal | None = None
    if allow_cookie:
        cookie_principal = await _cookie_principal(settings, request, people_auth, via=via)

    if header_token is not None:
        principal = await _header_principal(
            settings,
            request,
            header_token,
            tokens=tokens,
            people=people_auth,
            via=via,
            workspace=workspace,
            hub=hub,
        )
        if cookie_principal is not None and not _same_principal(cookie_principal, principal):
            raise Unauthorized(
                "Two credentials were sent and they disagree",
                hint="Sign out, or send only the credential you mean.",
            )
        current_principal.set(principal)
        return principal

    if cookie_principal is not None:
        await _enforce_cookie(settings, request, cookie_principal)
        current_principal.set(cookie_principal)
        return cookie_principal

    if hub:
        raise Unauthorized(
            "This hub needs a credential: sign in, or send a token or API key",
            hint="Sign in at /ui/login, send a personal token or agent token, or the API key.",
        )
    if settings.api.api_key is None:
        principal = Principal(
            kind=PrincipalKind.OWNER,
            name="owner",
            via=via,
            workspace=None,
        )
        current_principal.set(principal)
        return principal
    raise Unauthorized(
        f"This udl server needs its API key, in the {API_KEY_HEADER} header, or a session",
        hint="Sign in at /ui/login, or send the key as api.api_key has it.",
    )


async def caller_known(
    settings: Settings,
    request: Request,
    *,
    tokens: AgentTokens | None = None,
    people: PeopleAuth | None = None,
) -> bool:
    """Whether `request` carries a credential udl knows: the API key, a personal, agent or chat
    token that resolves, or a cookie of a live session (the server's or a person's). It changes
    nothing: no session is slid, no token use is noted and current_principal is left alone. A
    udl without a key and hub knows everybody."""
    if credentialless_is_owner(settings):
        return True
    people_auth = _people_auth(request, people)
    workspace = current_workspace_name()
    hub = settings.hub.enabled
    auth_header = header_value(request.headers, "Authorization")
    bearer: str | None = None
    if auth_header is not None:
        scheme, _, rest = auth_header.partition(" ")
        token = rest.strip()
        if scheme.lower() == "bearer":
            if not token:
                return False
            bearer = token
    key_header = header_value(request.headers, API_KEY_HEADER)
    if (
        bearer is not None
        and key_header is not None
        and not hmac.compare_digest(bearer.encode(), key_header.encode())
    ):
        return False
    header_token = key_header if key_header is not None else bearer
    cookie_principal: Principal | None = None
    try:
        cookie_principal = await _cookie_principal(
            settings, request, people_auth, via=Caller.API, note=False
        )
    except Unauthorized:
        cookie_principal = None
    if header_token is not None:
        try:
            principal = await _header_principal(
                settings,
                request,
                header_token,
                tokens=tokens,
                people=people_auth,
                via=Caller.API,
                workspace=workspace,
                hub=hub,
                note=False,
            )
        except Unauthorized:
            return False
        except NotAllowed:
            return True  # (the credential resolved; the real check says what it may do)
        return cookie_principal is None or _same_principal(cookie_principal, principal)
    return cookie_principal is not None


def current_workspace_name() -> str:
    from udl.core.operations import current_workspace

    return current_workspace.get() or "default"


async def _enforce_cookie(settings: Settings, request: Request, principal: Principal) -> None:
    if request.method in WRITES:
        if request.headers.get(CSRF_HEADER) != CSRF_VALUE:
            raise NotAllowed(
                f"A write with a session's cookie also needs {CSRF_HEADER}: {CSRF_VALUE}",
                hint="The cookie alone is another site's to send: a script says it is udl's own.",
            )
        check_write_origin(settings, request.method, request.headers, required=True)


async def _cookie_principal(
    settings: Settings,
    request: Request,
    people: PeopleAuth | None,
    *,
    via: Caller,
    note: bool = True,
) -> Principal | None:
    token = request.cookies.get(session_cookie_name(settings))
    if not token:
        return None
    if people is not None:
        person, person_slid = await people.sessions.check_and_slide(
            token, slide=note and not _is_stream(request)
        )
        if person is not None:
            user = await people.hub.get_record(User, person.user_id)
            if user is None or user.handle != person.user or user.status is not UserStatus.ACTIVE:
                if note:
                    await people.sessions.revoke(person.id)
                raise Unauthorized(
                    "This account's session is no longer valid",
                    hint="Ask a hub admin to activate the account, or sign in again.",
                )
            if person_slid:
                request.state.slid_person_session = token
            if note:
                request.state.person_session = person
            workspace = current_workspace_name()
            role: str | None = None
            if settings.hub.enabled:
                found = await people.hub.list_records(
                    Membership,
                    RecordQuery(where={"user": user.handle, "workspace": workspace}, limit=1),
                )
                if found:
                    role = str(found[0].role)
            return Principal(
                kind=PrincipalKind.USER,
                name=user.handle,
                user_id=user.id,
                hub_admin=user.hub_admin,
                role=role,
                workspace=workspace if settings.hub.enabled else None,
                via=via,
                credential=str(person.id),
            )
    store: SessionStore | None = getattr(request.app.state, "sessions", None)
    if store is None:
        return None
    checked = await store.check(token, slide=note and not _is_stream(request))
    if not checked.live:
        return None
    if checked.slid:
        request.state.slid_session = token
    record = await store.record(token)
    return Principal(
        kind=PrincipalKind.OWNER,
        name="owner",
        workspace=current_workspace_name() if settings.hub.enabled else None,
        via=via,
        credential=str(record.id) if record is not None else None,
    )


def _is_mcp_path(request: Request) -> bool:
    path = (getattr(getattr(request, "url", None), "path", "") or "").rstrip("/")
    return path == "/mcp" or (path.startswith("/w/") and path.endswith("/mcp"))


def _token_route_allowed(request: Request) -> bool:
    """Whether the matched route may be called with one of udl's tokens: only operations, their
    streams and MCP. Every plain route refuses tokens unless it declares `allows_tokens`, and a
    matched endpoint nobody declared is refused too; a direct Python call (neither a route nor a
    matched endpoint in the scope) is not refused."""
    route = request.scope.get("route")
    if route is None:
        # (Starlette's own routes set `endpoint` and no `route`; a direct Python call sets
        # neither. A matched endpoint nobody declared for tokens is refused.)
        return request.scope.get("endpoint") is None
    if isinstance(getattr(route, "operation_id", None), str):
        return True
    return bool(getattr(route, "allows_tokens", False))


async def _header_principal(
    settings: Settings,
    request: Request,
    token: str,
    *,
    tokens: AgentTokens | None,
    people: PeopleAuth | None,
    via: Caller,
    workspace: str,
    hub: bool,
    note: bool = True,
) -> Principal:
    if token.startswith(OAUTH_ACCESS_PREFIX):
        oauth = getattr(request.app.state, "oauth_server", None)
        if oauth is None:
            raise Unauthorized(
                "This udl has no OAuth authorization server",
                hint="Use the API key, or run a hub with a public URL.",
            )
        canonical, _ = oauth.resource_for_path(request.url.path)
        if canonical is None:
            raise Unauthorized("This is not a hub MCP address")
        header = header_value(request.headers, "X-UDL-Workspace") or None
        found = await oauth.access_principal(token, resource=canonical, workspace_header=header)
        return found.model_copy(update={"via": via})
    if token.startswith(TOKEN_PREFIX):
        if credentialless_is_owner(settings):
            return Principal(kind=PrincipalKind.OWNER, name="owner", via=via, workspace=None)
        if people is None:
            raise Unauthorized(
                "This udl has no people accounts, so a personal token cannot be used",
                hint="Use the API key, or run a hub with accounts.",
            )
        access = AccessTokens(people.hub, clock=people.clock)
        found = (
            await access.use(token, workspace=workspace)
            if note
            else await access.verify(token, workspace=workspace)
        )
        if found is None:
            # A token that is good but limited to other workspaces says so; a revoked or
            # expired one still gets the generic answer (32.23, 32.32).
            if await access.verify(token, workspace=None) is not None:
                asked = asked_workspace.get() or workspace
                raise Unauthorized(
                    f"That personal token is not for workspace {asked!r}",
                    hint=WORKSPACE_NOT_ALLOWED_HINT,
                )
            raise Unauthorized(
                "That personal token is unknown, expired or revoked",
                hint="Issue a new token, or check that it is allowed for this workspace.",
            )
        user = await people.hub.get_record(User, found.user_id)
        if user is None or user.handle != found.user or user.status is not UserStatus.ACTIVE:
            raise Unauthorized(
                "This personal token's account is no longer active",
                hint="Ask a hub admin to activate the account, or issue a token again.",
            )
        memberships = await people.hub.list_records(
            Membership,
            RecordQuery(where={"user": user.handle, "workspace": workspace}, limit=1),
        )
        role = str(memberships[0].role) if memberships else None
        return Principal(
            kind=PrincipalKind.USER,
            name=user.handle,
            user_id=user.id,
            hub_admin=user.hub_admin,
            role=role,
            scopes=frozenset(found.scopes),
            workspaces=(frozenset(found.workspaces) if found.workspaces is not None else None),
            workspace=workspace if hub else None,
            via=via,
            credential=found.prefix,
        )
    found = await authenticate_request(settings, token, tokens, touch=note)
    return found.model_copy(update={"via": via, "workspace": workspace if hub else None})


def check_write_origin(
    settings: Settings, method: str, headers: Mapping[str, str], *, required: bool = False
) -> None:
    """Refuse a write whose `Origin` names another origin: a browser's page from elsewhere.

    (`required`: the write must name one, as a browser's does — a session's cookie needs that.)"""
    if method not in WRITES:
        return
    origin = headers.get("origin")
    if origin is None:
        if required:
            raise NotAllowed(
                "A write with a session's cookie must say where it comes from, in Origin",
                hint="A browser sends it: a request without one is not udl's own page.",
            )
        return
    origin_host = origin_netloc(origin)
    ours: set[str] = set()
    if origin_host is not None:
        scheme = urlsplit(origin.strip()).scheme.lower()
        host = headers.get("host")
        if host:
            host_host = origin_netloc(f"{scheme}://{host}")
            if host_host is not None:
                ours.add(host_host)
        public = settings.public_url
        if public:
            public_host = origin_netloc(public)
            if public_host is not None:
                ours.add(public_host)
    if origin_host is None or origin_host not in ours:
        raise NotAllowed(
            f"A write from {origin} is refused: only udl's own pages may change it",
            hint="Sign in at /ui/login on this server's own address.",
        )


def origin_netloc(origin: str) -> str | None:
    """The normalised host and port of an http(s) origin, or None for anything else."""
    try:
        parts = urlsplit(origin.strip())
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            return None
        return urlsplit(normalise_public_url(origin.strip())).netloc
    except ValueError:
        return None


def is_https(settings: Settings) -> bool:
    """Whether the UI is reached over HTTPS (then the cookie may not travel over plain HTTP)."""
    public = settings.public_url
    return bool(public and public.startswith("https://"))
