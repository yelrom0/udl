"""The hub's OAuth authorization server (32.9): clients, authorization codes, grants, refresh
rotation, revocation, and the device grant for `udl login`."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import re
import secrets
import socket
import ssl
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Protocol, TypeGuard
from urllib.parse import SplitResult, parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID, uuid4

import httpcore
from httpcore import SOCKET_OPTION, AnyIOBackend, AsyncNetworkStream
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from udl.auth.addresses import address_key
from udl.clock import Clock, SystemClock
from udl.config import Settings
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import DoesNotExist, NotAllowed, Unauthorized
from udl.hub.config import OAuthRegistration
from udl.hub.names import current_name
from udl.hub.records import Workspace, WorkspaceName, WorkspaceStatus
from udl.people.access_changes import notify_access_changed
from udl.people.permissions import connect_refusal_message, connect_refused, may_connect
from udl.people.principals import Principal, PrincipalKind
from udl.people.records import (
    OAUTH_ACCESS_PREFIX,
    OAUTH_REFRESH_PREFIX,
    Membership,
    OAuthClient,
    OAuthClientSource,
    OAuthGrant,
    TokenScope,
    User,
    UserStatus,
)
from udl.people.tokens import AccessTokens, hash_token

ACCESS_LIFETIME: Final = timedelta(hours=1)
REFRESH_LIFETIME: Final = timedelta(days=30)
CODE_LIFETIME: Final = timedelta(seconds=60)
LOOPBACK_CODE_LIFETIME: Final = timedelta(minutes=10)
"""How long a code lives when its redirect address is on this computer (32.33): long enough
to copy the address into a terminal on another computer over SSH (the most OAuth advises)."""
REQUEST_LIFETIME: Final = timedelta(minutes=10)
DEVICE_LIFETIME: Final = timedelta(minutes=10)
DEVICE_INTERVAL: Final = 5.0
DOCUMENT_LIMIT: Final = 10 * 1024
DOCUMENT_TTL: Final = timedelta(minutes=5)
DOCUMENT_MAX_TTL: Final = timedelta(hours=24)
DOCUMENT_CACHE_MAX: Final = 256
DOCUMENT_FETCH_LIMIT: Final = 10
DOCUMENT_FETCH_WINDOW: Final = timedelta(minutes=1)
DOCUMENT_CONCURRENCY: Final = 5
FETCH_TIMEOUT: Final = 5.0
REQUEST_CAPACITY: Final = 1024
REGISTERED_MAX: Final = 1000
REGISTERED_LOW_WATER: Final = 900
REDIRECT_URI_MAX: Final = 2048
PER_ADDRESS_REQUESTS: Final = 20
CLIENT_SWEEP: Final = timedelta(hours=24)
SWEEP_INTERVAL: Final = timedelta(hours=1)
EXPIRED_DEVICE_MEMORY: Final = 1024
DEVICE_CLIENT: Final = "udl-cli"
PUBLIC_AUTH_METHOD: Final = "none"
ALLOWED_SCOPES: Final[tuple[TokenScope, ...]] = ("read", "write")
NAME_LENGTH: Final = 80
NAT64: Final = ipaddress.ip_network("64:ff9b::/96")
LOCAL_NAT64: Final = ipaddress.ip_network("64:ff9b:1::/48")
RELAY_ANYCAST: Final = ipaddress.ip_network("192.88.99.0/24")
_WORKSPACE_PATH = re.compile(r"^/w/([^/]+)/mcp$")


def _oldest_of_busiest[Item](
    entries: Sequence[tuple[str, Item, datetime]],
    *,
    protected: Callable[[Item], bool] | None = None,
) -> Item | None:
    """The oldest item in the address group holding the most items (ties: the older group)."""
    groups: dict[str, list[tuple[datetime, Item]]] = {}
    for key, item, oldest in entries:
        groups.setdefault(key, []).append((oldest, item))
    if not groups:
        return None
    ordered = sorted(
        groups,
        key=lambda key: (-len(groups[key]), min(at for at, _item in groups[key])),
    )
    for key in ordered:
        candidates = [pair for pair in groups[key] if protected is None or not protected(pair[1])]
        if candidates:
            return min(candidates, key=lambda pair: pair[0])[1]
    return None


class OAuthError(Exception):
    """An OAuth token-endpoint refusal, as RFC 6749 error codes."""

    def __init__(self, error: str, description: str = "", status: int = 400) -> None:
        super().__init__(description or error)
        self.error = error
        self.description = description
        self.status = status


class OAuthClientError(Exception):
    """An authorization request whose client or redirect address cannot be trusted: shown in the
    page, never redirected."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class OAuthFetchError(Exception):
    """A client's metadata document could not be loaded safely."""


@dataclass(frozen=True)
class AuthorizeStart:
    """The outcome of a valid authorization request: a page to redirect to, or an error to
    redirect back to the client."""

    redirect_url: str
    request_id: UUID | None = None
    error: OAuthError | None = None


@dataclass
class AuthorizationAnswer:
    """What answering an authorization request gives the page: where the program waits, and
    how long its code works from now (0 when refused: there is no code)."""

    redirect_to: str
    expires_in: int = 0


@dataclass
class AuthorizationRequest:
    id: UUID
    client_id: str
    client_name: str
    redirect_uri: str
    state: str | None
    code_challenge: str
    resource: str
    scopes: tuple[TokenScope, ...]
    expires_at: datetime
    address: str = ""
    answered: bool = False
    user_id: UUID | None = None
    user_handle: str | None = None


@dataclass
class AuthorizationCode:
    code_hash: str
    client_id: str
    redirect_uri: str
    resource: str
    scopes: tuple[TokenScope, ...]
    workspace: WorkspaceName
    user_id: UUID
    user_handle: str
    code_challenge: str
    expires_at: datetime
    used: bool = False
    reused: bool = False
    grant_id: UUID | None = None


@dataclass
class DevicePending:
    device_hash: str
    user_code: str
    client_id: str
    name: str
    scopes: tuple[TokenScope, ...]
    expires_at: datetime
    address: str = ""
    interval: float = DEVICE_INTERVAL
    last_poll: datetime | None = None
    approved: bool = False
    denied: bool = False
    user_id: UUID | None = None
    user_handle: str | None = None
    workspace: WorkspaceName | None = None
    granted_scopes: tuple[TokenScope, ...] | None = None
    issued: bool = False


@dataclass(frozen=True)
class _CachedDocument:
    name: str
    redirect_uris: tuple[str, ...]
    expires_at: datetime


class DocumentFetcher(Protocol):
    """Loads a client's metadata document, safely."""

    async def fetch(self, url: str) -> tuple[bytes, Mapping[str, str]]: ...


def _is_public_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether `address` is a public unicast address, looking inside IPv4-mapped and NAT64
    IPv6 addresses."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return _is_public_ip(address.ipv4_mapped)
        if address in NAT64 or address in LOCAL_NAT64:
            return _is_public_ip(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
    if address.is_multicast:
        return False
    if isinstance(address, ipaddress.IPv4Address) and address in RELAY_ANYCAST:
        return False
    return address.is_global


def is_public_address(value: str) -> bool:
    """Whether a literal IP address (or hostname that resolves only to public addresses, not
    checked here) is public. A hostname is resolved by the fetcher before connecting."""
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return _is_public_ip(address)


async def resolve_public_addresses(host: str, port: int) -> list[str]:
    """The addresses of `host`; raises OAuthFetchError when any is not public."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as error:
        raise OAuthFetchError("The client document's host could not be resolved") from error
    addresses: list[str] = []
    for family, _type, _proto, _canonname, sockaddr in infos:
        if family not in (socket.AF_INET, socket.AF_INET6):
            continue
        raw = sockaddr[0]
        if not isinstance(raw, str):
            raise OAuthFetchError("The client document's host resolved strangely")
        try:
            parsed = ipaddress.ip_address(raw)
        except ValueError as error:
            raise OAuthFetchError("The client document's host resolved strangely") from error
        if not _is_public_ip(parsed):
            raise OAuthFetchError("The client document's host is not a public address")
        if raw not in addresses:
            addresses.append(raw)
    if not addresses:
        raise OAuthFetchError("The client document's host has no address")
    return addresses


class _PinnedBackend(AnyIOBackend):
    """Connects to one address that was already checked, never resolving the host again."""

    def __init__(self, address: str) -> None:
        self._address = address

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - (httpcore's signature)
        local_address: str | None = None,
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> AsyncNetworkStream:
        return await AnyIOBackend.connect_tcp(
            self,
            self._address,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )


class HttpDocumentFetcher:
    """Fetches a client metadata document over HTTPS from a public address only: it resolves the
    host, checks every address, pins the connection to one checked address, ignores proxy
    settings in the environment, and stops reading after 10 KB."""

    async def fetch(self, url: str) -> tuple[bytes, Mapping[str, str]]:
        try:
            async with asyncio.timeout(FETCH_TIMEOUT):
                return await self._fetch(url)
        except TimeoutError as error:
            raise OAuthFetchError("The client document could not be loaded") from error

    async def _fetch(self, url: str) -> tuple[bytes, Mapping[str, str]]:
        try:
            parts = urlsplit(url)
            port = parts.port or 443
        except ValueError as error:
            raise OAuthFetchError("A client document must be an HTTPS URL") from error
        if parts.scheme != "https" or not parts.hostname:
            raise OAuthFetchError("A client document must be an HTTPS URL")
        if parts.username or parts.password or parts.fragment:
            raise OAuthFetchError("A client document URL has a credential or fragment")
        host = parts.hostname
        addresses = await resolve_public_addresses(host, port)
        last: OAuthFetchError | None = None
        for address in addresses:
            try:
                return await self._fetch_at(address, host, port, url)
            except (
                OSError,
                httpcore.NetworkError,
                httpcore.TimeoutException,
                httpcore.ProtocolError,
            ) as error:
                last = OAuthFetchError("The client document could not be loaded")
                last.__cause__ = error
        raise last or OAuthFetchError("The client document could not be loaded")

    async def _fetch_at(
        self, address: str, host: str, port: int, url: str
    ) -> tuple[bytes, Mapping[str, str]]:
        pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(),
            proxy=None,
            max_connections=1,
            network_backend=_PinnedBackend(address),
        )
        try:
            async with asyncio.timeout(FETCH_TIMEOUT):
                async with pool.stream(
                    "GET",
                    url,
                    headers={
                        "Accept": "application/json",
                        "User-Agent": "udl-oauth/1",
                    },
                    extensions={
                        "timeout": {
                            "connect": FETCH_TIMEOUT,
                            "read": FETCH_TIMEOUT,
                            "write": FETCH_TIMEOUT,
                            "pool": FETCH_TIMEOUT,
                        }
                    },
                ) as response:
                    if response.status != 200:
                        raise OAuthFetchError("The client document answered with an error")
                    body = bytearray()
                    async for chunk in response.aiter_stream():
                        if len(body) + len(chunk) > DOCUMENT_LIMIT:
                            raise OAuthFetchError("The client document is larger than 10 KB")
                        body.extend(chunk)
                    headers: dict[str, str] = {}
                    for name, value in response.headers:
                        key = name.decode("latin-1").lower()
                        text = value.decode("latin-1")
                        headers[key] = f"{headers[key]}, {text}" if key in headers else text
                    return bytes(body), headers
        except (
            httpcore.NetworkError,
            httpcore.TimeoutException,
            httpcore.ProtocolError,
        ) as error:
            raise OAuthFetchError("The client document could not be loaded") from error
        finally:
            await pool.aclose()


def _query(url: str, params: Mapping[str, str | None]) -> str:
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    for key, value in params.items():
        if value is not None:
            pairs.append((key, value))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), parts.fragment))


def _valid_name(name: object) -> TypeGuard[str]:
    if not isinstance(name, str) or not 1 <= len(name) <= NAME_LENGTH:
        return False
    return all(ord(char) >= 32 and ord(char) != 127 for char in name)


def _host_of(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def is_loopback_host(host: str) -> bool:
    """Whether `host` is a loopback name or address (the only place a plain-HTTP redirect is
    allowed)."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def code_lifetime(redirect_uri: str) -> timedelta:
    """How long a code for a program at `redirect_uri` lives: ten minutes when the address is
    on this computer (it may be copied into a terminal on another computer over SSH), and one
    minute for every other program (32.33)."""
    return LOOPBACK_CODE_LIFETIME if is_loopback_host(_host_of(redirect_uri)) else CODE_LIFETIME


def redirect_uri_problem(value: object) -> str | None:
    """Why `value` is not an acceptable OAuth redirect address, or None when it is: HTTPS, or
    plain HTTP on a loopback host, with a host, no fragment, and no embedded credentials."""
    if not isinstance(value, str) or not value:
        return "A redirect address must be a non-empty string"
    if len(value) > REDIRECT_URI_MAX:
        return "A redirect address must be at most 2048 characters"
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError:
        return "A redirect address is not a valid URL"
    if parts.fragment:
        return "A redirect address cannot have a fragment"
    if _has_credentials(parts):
        return "A redirect address cannot have credentials in it"
    if not parts.hostname:
        return "A redirect address needs a host"
    if parts.scheme == "https":
        return None
    if parts.scheme == "http" and is_loopback_host(parts.hostname):
        return None
    return "A redirect address must use HTTPS, or plain HTTP on localhost"


def _has_credentials(parts: SplitResult) -> bool:
    return parts.username is not None or parts.password is not None


def _effective_port(parts: SplitResult) -> int | None:
    try:
        port = parts.port
    except ValueError:
        return None
    if port is not None:
        return port
    return 443 if parts.scheme == "https" else 80 if parts.scheme == "http" else None


def redirect_matches(registered: str, requested: str) -> bool:
    """Whether `requested` is the registered redirect address (or, for a loopback plain-HTTP
    address, the same path and query on another port)."""
    if registered == requested:
        return True
    try:
        reg = urlsplit(registered)
        req = urlsplit(requested)
    except ValueError:
        return False
    if _has_credentials(req) or _has_credentials(reg):
        return False
    if not (reg.scheme == "http" and req.scheme == "http"):
        return False
    if not is_loopback_host(reg.hostname or "") or not is_loopback_host(req.hostname or ""):
        return False
    if (reg.hostname or "") != (req.hostname or ""):
        return False
    return (reg.path, reg.query) == (req.path, req.query)


class OAuthServer:
    """The hub's OAuth authorization server and its in-memory short-lived requests."""

    def __init__(
        self,
        hub: DBManager,
        settings: Settings,
        *,
        clock: Clock | None = None,
        fetcher: DocumentFetcher | None = None,
    ) -> None:
        self._hub = hub
        self._settings = settings
        self._clock = clock or SystemClock()
        self._fetcher: DocumentFetcher = fetcher or HttpDocumentFetcher()
        self._requests: dict[UUID, AuthorizationRequest] = {}
        self._codes: dict[str, AuthorizationCode] = {}
        self._devices: dict[str, DevicePending] = {}
        self._device_codes: dict[str, str] = {}
        self._expired_devices: dict[str, None] = {}
        self._documents: dict[str, _CachedDocument] = {}
        self._document_fetch_times: dict[str, list[datetime]] = {}
        self._document_in_flight = 0
        self._last_sweep: datetime | None = None
        self._registration = settings.hub.oauth.registration
        self._register_lock = asyncio.Lock()
        self._client_addresses: dict[str, str] = {}

    def forget_client(self, client_id: str) -> None:
        """Drop this client's address and its open requests, codes and device sign-ins."""
        self._client_addresses.pop(client_id, None)
        self._requests = {
            request_id: request
            for request_id, request in self._requests.items()
            if request.client_id != client_id
        }
        self._codes = {
            digest: code for digest, code in self._codes.items() if code.client_id != client_id
        }
        self._devices = {
            digest: device
            for digest, device in self._devices.items()
            if device.client_id != client_id
        }
        self._device_codes = {
            user_code: digest
            for user_code, digest in self._device_codes.items()
            if digest in self._devices
        }

    def forget_workspace(self, workspace: str) -> None:
        """Drop this server's in-memory requests, codes and approved devices for `workspace`."""
        self._requests = {
            request_id: request
            for request_id, request in self._requests.items()
            if self.workspace_of_resource(request.resource) != workspace
        }
        self._codes = {
            digest: code for digest, code in self._codes.items() if code.workspace != workspace
        }
        self._devices = {
            digest: device
            for digest, device in self._devices.items()
            if device.workspace != workspace
        }
        self._device_codes = {
            user_code: digest
            for user_code, digest in self._device_codes.items()
            if digest in self._devices
        }

    # -- metadata -----------------------------------------------------------------------------

    @property
    def issuer(self) -> str:
        if self._settings.hub.public_url is None:
            raise NotAllowed("A hub's OAuth server needs a public URL")
        return str(self._settings.hub.public_url).rstrip("/")

    def root_resource(self) -> str:
        return f"{self.issuer}/mcp"

    def workspace_resource(self, workspace: str) -> str:
        return f"{self.issuer}/w/{workspace}/mcp"

    def protected_resource_metadata(self, workspace: str | None = None) -> dict[str, object]:
        resource = (
            self.workspace_resource(workspace) if workspace is not None else self.root_resource()
        )
        return {
            "resource": resource,
            "authorization_servers": [self.issuer],
            "scopes_supported": list(ALLOWED_SCOPES),
            "bearer_methods_supported": ["header"],
        }

    def authorization_server_metadata(self) -> dict[str, object]:
        base = self.issuer
        metadata: dict[str, object] = {
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token",
            "revocation_endpoint": f"{base}/oauth/revoke",
            "device_authorization_endpoint": f"{base}/oauth/device_authorization",
            "response_types_supported": ["code"],
            "grant_types_supported": [
                "authorization_code",
                "refresh_token",
                "urn:ietf:params:oauth:grant-type:device_code",
            ],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "scopes_supported": list(ALLOWED_SCOPES),
            "client_id_metadata_document_supported": True,
            "authorization_response_iss_parameter_supported": True,
        }
        if self._registration is not OAuthRegistration.CLOSED:
            metadata["registration_endpoint"] = f"{base}/oauth/register"
        return metadata

    def canonical_resource(self, value: str | None) -> str | None:
        """The canonical MCP resource URL `value` names on this hub, or None when it is not one
        of this hub's MCP endpoints."""
        if not value:
            return None
        try:
            parts = urlsplit(value)
            issuer = urlsplit(self.issuer)
        except ValueError:
            return None
        if parts.scheme.lower() != issuer.scheme.lower():
            return None
        if (parts.hostname or "").lower() != (issuer.hostname or "").lower():
            return None
        if _effective_port(parts) != _effective_port(issuer):
            return None
        if parts.fragment or parts.query:
            return None
        path = parts.path.rstrip("/")
        if path == "/mcp":
            return self.root_resource()
        match = _WORKSPACE_PATH.match(path)
        if match is None:
            return None
        return self.workspace_resource(match.group(1))

    def resource_for_path(self, path: str) -> tuple[str | None, str | None]:
        """The canonical resource and the workspace a request path names (`None` for the root
        `/mcp`)."""
        clean = path.rstrip("/")
        if clean == "/mcp":
            return self.root_resource(), None
        match = _WORKSPACE_PATH.match(clean)
        if match is None:
            return None, None
        workspace = match.group(1)
        return self.workspace_resource(workspace), workspace

    def workspace_of_resource(self, resource: str) -> str | None:
        match = _WORKSPACE_PATH.match(urlsplit(resource).path.rstrip("/"))
        return match.group(1) if match else None

    # -- clients ------------------------------------------------------------------------------

    def _now(self) -> datetime:
        return self._clock.now()

    async def resolve_client(
        self, client_id: str, *, address: str = "", persist: bool = True
    ) -> OAuthClient:
        if _is_cimd_url(client_id):
            return await self._document_client(client_id, address=address, persist=persist)
        if not 1 <= len(client_id) <= 2048:
            raise OAuthError("invalid_client", "Unknown client", 401)
        found = await self._hub.list_records(
            OAuthClient, RecordQuery(where={"client_id": client_id}, limit=1)
        )
        if not found:
            raise OAuthError("invalid_client", "Unknown client", 401)
        return found[0]

    def _document_fetch_allowed(self, address: str) -> bool:
        now = self._now()
        since = now - DOCUMENT_FETCH_WINDOW
        for other, times in list(self._document_fetch_times.items()):
            kept = [at for at in times if at > since]
            if kept:
                self._document_fetch_times[other] = kept
            else:
                del self._document_fetch_times[other]
        recent = self._document_fetch_times.get(address, [])
        if len(recent) >= DOCUMENT_FETCH_LIMIT:
            return False
        self._document_fetch_times.setdefault(address, []).append(now)
        return True

    async def _document_client(
        self, url: str, *, address: str = "", persist: bool = True
    ) -> OAuthClient:
        problem = _cimd_problem(url)
        if problem is not None:
            raise OAuthError("invalid_client", problem, 401)
        now = self._now()
        cached = self._documents.get(url)
        if cached is None or cached.expires_at <= now:
            if self._document_in_flight >= DOCUMENT_CONCURRENCY:
                raise OAuthError(
                    "temporarily_unavailable",
                    "Too many client document fetches at once",
                    429,
                )
            if not self._document_fetch_allowed(address):
                raise OAuthError(
                    "temporarily_unavailable",
                    "Too many client document fetches: try again in a minute",
                    429,
                )
            self._document_in_flight += 1
            try:
                body, headers = await self._fetcher.fetch(url)
                metadata = _parse_document(body, url, headers, now)
            except OAuthFetchError as error:
                raise OAuthError(
                    "invalid_client", "The client document could not be loaded", 401
                ) from error
            finally:
                self._document_in_flight -= 1
            if url not in self._documents and len(self._documents) >= DOCUMENT_CACHE_MAX:
                oldest = min(self._documents, key=lambda key: self._documents[key].expires_at)
                del self._documents[oldest]
            self._documents[url] = metadata
            cached = metadata
        found = await self._hub.list_records(
            OAuthClient, RecordQuery(where={"client_id": url}, limit=1)
        )
        approved = (
            found[0].approved
            if found
            else self._registration is not OAuthRegistration.ADMIN_APPROVAL
        )
        record = OAuthClient(
            id=found[0].id if found else uuid4(),
            client_id=url,
            name=cached.name,
            redirect_uris=list(cached.redirect_uris),
            source=OAuthClientSource.DOCUMENT,
            approved=approved,
            last_used_at=found[0].last_used_at if found else None,
        )
        if found:
            if (
                found[0].name != record.name
                or found[0].redirect_uris != record.redirect_uris
                or found[0].approved != record.approved
            ):
                stored = await self._hub.swap_record(found[0], record)
                if not stored:
                    again = await self._hub.list_records(
                        OAuthClient, RecordQuery(where={"client_id": url}, limit=1)
                    )
                    if again:
                        return again[0]
                    return await self._hub.upsert_record(record)
            return await self._hub.get_record(OAuthClient, record.id) or record
        if not persist:
            return record
        return await self._hub.upsert_record(record)

    async def _delete_grant(self, grant: OAuthGrant) -> bool:
        deleted = await self._hub.delete_record(OAuthGrant, grant.id)
        if deleted:
            notify_access_changed(user_id=grant.user_id, credential=grant.client_id)
        return deleted

    async def note_client_used(self, client: OAuthClient) -> OAuthClient:
        """Note when a client was last used, never undoing a newer write."""
        now = self._now()
        if client.last_used_at is not None and now - client.last_used_at < timedelta(seconds=60):
            return client
        updated = client.model_copy(update={"last_used_at": now})
        if await self._hub.swap_record(client, updated):
            return await self._hub.get_record(OAuthClient, client.id) or updated
        return client

    async def sweep_unused_clients(self) -> int:
        """Delete expired grants, and registered clients nobody has used within 24 hours unless
        a grant still uses them."""
        now = self._now()
        cutoff = now - CLIENT_SWEEP
        granted: set[str] = set()
        for grant in await self._hub.list_records(OAuthGrant, RecordQuery()):
            if grant.refresh_expires_at <= now:
                await self._delete_grant(grant)
            else:
                granted.add(grant.client_id)
        removed = 0
        for client in await self._hub.list_records(
            OAuthClient, RecordQuery(where={"source": OAuthClientSource.REGISTERED})
        ):
            last = client.last_used_at or client.created_at
            if (
                client.client_id not in granted
                and last <= cutoff
                and await self._hub.delete_record(OAuthClient, client.id)
            ):
                self._client_addresses.pop(client.client_id, None)
                removed += 1
        return removed

    async def register_client(
        self, body: Mapping[str, object], *, address: str
    ) -> dict[str, object]:
        if self._registration is OAuthRegistration.CLOSED:
            raise OAuthError("invalid_client_metadata", "Registration is closed", 403)
        raw_uris = _string_list(body.get("redirect_uris"))
        if raw_uris is None or not 1 <= len(raw_uris) <= 20:
            raise OAuthError(
                "invalid_client_metadata", "redirect_uris must be one to twenty addresses"
            )
        redirect_uris: list[str] = []
        for raw_uri in raw_uris:
            problem = redirect_uri_problem(raw_uri)
            if problem is not None:
                raise OAuthError("invalid_client_metadata", problem)
            redirect_uris.append(raw_uri)
        method = body.get("token_endpoint_auth_method", PUBLIC_AUTH_METHOD)
        if method != PUBLIC_AUTH_METHOD:
            raise OAuthError(
                "invalid_client_metadata",
                "Only public clients (token_endpoint_auth_method=none) are supported",
            )
        grant_types = _string_list(body.get("grant_types", ["authorization_code", "refresh_token"]))
        if grant_types is None or not set(grant_types) <= {
            "authorization_code",
            "refresh_token",
        }:
            raise OAuthError(
                "invalid_client_metadata", "Only authorization_code and refresh_token are supported"
            )
        response_types = _string_list(body.get("response_types", ["code"]))
        if response_types is None or not set(response_types) <= {"code"}:
            raise OAuthError("invalid_client_metadata", "Only response_type=code is supported")
        name = body.get("client_name", "Unnamed client")
        if not _valid_name(name):
            raise OAuthError(
                "invalid_client_metadata", "client_name must be 1 to 80 printable characters"
            )
        async with self._register_lock:
            now = self._now()
            if self._last_sweep is None or now - self._last_sweep >= SWEEP_INTERVAL:
                self._last_sweep = now
                await self.sweep_unused_clients()
            client_id = f"udl_oc_{secrets.token_urlsafe(24)}"
            client = OAuthClient(
                client_id=client_id,
                name=name,
                redirect_uris=redirect_uris,
                source=OAuthClientSource.REGISTERED,
                approved=self._registration is OAuthRegistration.OPEN,
                last_used_at=self._now(),
            )
            await self._hub.upsert_record(client)
            self._client_addresses[client_id] = address
            await self._evict_registered(keep=client_id)
            return {
                "client_id": client_id,
                "client_name": name,
                "redirect_uris": redirect_uris,
                "token_endpoint_auth_method": PUBLIC_AUTH_METHOD,
                "grant_types": grant_types,
                "response_types": response_types,
                "client_id_issued_at": int(self._now().timestamp()),
            }

    async def _evict_registered(self, *, keep: str | None = None) -> None:
        """Keep registered clients without a grant at most `REGISTERED_MAX`, evicting down to
        `REGISTERED_LOW_WATER` when over it (32.21).

        Clients with a live grant are never evicted, and neither are clients named by an open
        request, authorization code or device sign-in, or the client just registered (`keep`).
        Eviction picks the busiest address group (by `address_key`) and its oldest client
        (`last_used_at or created_at`). A client registered before a restart has no known
        address, so those count as one group and their oldest goes first; that is intended."""
        over = await self._hub.list_records(
            OAuthClient,
            RecordQuery(
                where={"source": OAuthClientSource.REGISTERED},
                offset=REGISTERED_MAX,
                limit=1,
            ),
        )
        if not over:
            return
        now = self._now()
        granted: set[str] = set()
        for grant in await self._hub.list_records(OAuthGrant, RecordQuery()):
            if grant.refresh_expires_at > now:
                granted.add(grant.client_id)
        found = await self._hub.list_records(
            OAuthClient, RecordQuery(where={"source": OAuthClientSource.REGISTERED})
        )
        evictable: list[OAuthClient] = [one for one in found if one.client_id not in granted]
        if len(evictable) <= REGISTERED_MAX:
            return
        while len(evictable) > REGISTERED_LOW_WATER:
            busy = {one.client_id for one in self._requests.values()}
            busy.update(one.client_id for one in self._codes.values())
            busy.update(one.client_id for one in self._devices.values())
            victim = _oldest_of_busiest(
                [
                    (
                        self._client_addresses.get(one.client_id, ""),
                        one,
                        one.last_used_at or one.created_at,
                    )
                    for one in evictable
                ],
                protected=lambda one, busy=busy: one.client_id == keep or one.client_id in busy,
            )
            if victim is None:
                return
            await self._hub.delete_record(OAuthClient, victim.id)
            self._client_addresses.pop(victim.client_id, None)
            evictable = [one for one in evictable if one.id != victim.id]

    # -- authorization code flow --------------------------------------------------------------

    async def authorize(self, params: Mapping[str, str], *, address: str = "") -> AuthorizeStart:
        client_id = params.get("client_id", "")
        redirect_uri = params.get("redirect_uri", "")
        state = params.get("state")
        try:
            client = await self.resolve_client(client_id, address=address, persist=False)
        except OAuthError as error:
            if error.status == 429:
                raise
            raise OAuthClientError("This application is not known to this hub.") from error
        if not any(redirect_matches(one, redirect_uri) for one in client.redirect_uris):
            raise OAuthClientError("This redirect address is not registered for the application.")

        def fail(code: str, description: str) -> AuthorizeStart:
            return AuthorizeStart(
                redirect_url=self._error_redirect(redirect_uri, code, state, description),
                error=OAuthError(code, description),
            )

        if params.get("response_type") != "code":
            return fail("invalid_request", "response_type must be code")
        challenge = params.get("code_challenge", "")
        if params.get("code_challenge_method") != "S256" or not _valid_code_challenge(challenge):
            return fail("invalid_request", "PKCE with S256 is required")
        resource = self.canonical_resource(params.get("resource"))
        if resource is None:
            return fail("invalid_target", "The resource must be this hub's MCP address")
        scopes = _parse_scopes(params.get("scope"))
        if scopes is None:
            return fail("invalid_scope", "Unknown scope; use read and/or write")
        now = self._now()
        self._prune()
        own = [
            one
            for one in self._requests.values()
            if address_key(one.address) == address_key(address) and not one.answered
        ]
        if len(own) >= PER_ADDRESS_REQUESTS:
            oldest = min(own, key=lambda one: one.expires_at)
            del self._requests[oldest.id]
        if len(self._requests) >= REQUEST_CAPACITY:
            victim = _oldest_of_busiest(
                [
                    (address_key(one.address), one.id, one.expires_at)
                    for one in self._requests.values()
                ]
            )
            if victim is not None:
                del self._requests[victim]
        request = AuthorizationRequest(
            id=uuid4(),
            client_id=client.client_id,
            client_name=client.name,
            redirect_uri=redirect_uri,
            state=state,
            code_challenge=challenge,
            resource=resource,
            scopes=scopes,
            expires_at=now + REQUEST_LIFETIME,
            address=address,
        )
        self._requests[request.id] = request
        await self.note_client_used(client)
        return AuthorizeStart(redirect_url=f"/ui/authorize#{request.id}", request_id=request.id)

    def _error_redirect(
        self, redirect_uri: str, error: str, state: str | None, description: str = ""
    ) -> str:
        return _query(
            redirect_uri,
            {
                "error": error,
                "error_description": description or None,
                "state": state,
                "iss": self.issuer,
            },
        )

    def _success_redirect(self, redirect_uri: str, code: str, state: str | None) -> str:
        return _query(redirect_uri, {"code": code, "state": state, "iss": self.issuer})

    async def _memberships(self, user: User) -> list[Membership]:
        return await self._hub.list_records(
            Membership, RecordQuery(where={"user": str(user.handle)})
        )

    async def _active_workspaces(self, user: User) -> list[str]:
        return sorted({str(one.workspace) for one in await self._memberships(user)})

    async def _connect_workspaces(
        self, user: User, memberships: Sequence[Membership] | None = None
    ) -> list[str]:
        """The person's workspaces where they may connect MCP clients."""
        rows = await self._memberships(user) if memberships is None else memberships
        return sorted(
            {
                str(one.workspace)
                for one in rows
                if may_connect(one.role.value, hub_admin=user.hub_admin)
            }
        )

    async def _membership(self, user: User, workspace: str) -> Membership | None:
        found = await self._hub.list_records(
            Membership,
            RecordQuery(where={"user": str(user.handle), "workspace": workspace}, limit=1),
        )
        return found[0] if found else None

    def _request(self, request_id: UUID) -> AuthorizationRequest:
        self._prune()
        request = self._requests.get(request_id)
        if request is None or request.answered or request.expires_at <= self._now():
            raise DoesNotExist(
                "This authorization request is no longer valid",
                hint="Start the sign-in again from the program.",
            )
        return request

    async def page_request(
        self, request_id: UUID, user: User, *, address: str = ""
    ) -> dict[str, object]:
        request = self._request(request_id)
        request.user_id = user.id
        request.user_handle = str(user.handle)
        client = await self._client(request.client_id, address=address, persist=True)
        memberships = await self._memberships(user)
        workspaces = await self._connect_workspaces(user, memberships)
        asked = self.workspace_of_resource(request.resource)
        named = await current_name(self._hub, asked) if asked is not None else None
        refusal: str | None = None
        if named is not None:
            if named in workspaces:
                workspaces = [named]
            else:
                workspaces = []
                if any(str(one.workspace) == named for one in memberships):
                    refusal = connect_refusal_message(named)
                else:
                    refusal = f"You are not a member of workspace {asked!r}."
                    named = asked  # (the new name of a renamed one is its members' to know)
        elif not workspaces:
            if not memberships:
                refusal = (
                    "You are not a member of any workspace. Ask a hub admin to invite you to one."
                )
            else:
                refusal = connect_refusal_message()
        host = _host_of(request.redirect_uri)
        return {
            "client_name": request.client_name,
            "redirect_host": host,
            "local": is_loopback_host(host),
            "workspaces": workspaces,
            "scopes": list(request.scopes),
            "approved": client.approved,
            "workspace": named,
            "refusal": refusal,
        }

    async def _client(
        self, client_id: str, *, address: str = "", persist: bool = False
    ) -> OAuthClient:
        try:
            return await self.resolve_client(client_id, address=address, persist=persist)
        except OAuthError as error:
            if error.status == 429:
                raise
            raise OAuthClientError("This application is not known to this hub.") from error

    async def answer_request(
        self,
        request_id: UUID,
        user: User,
        *,
        allow: bool,
        workspace: str | None = None,
        scopes: Sequence[str] | None = None,
        address: str = "",
    ) -> AuthorizationAnswer:
        request = self._request(request_id)
        request.user_id = user.id
        request.user_handle = str(user.handle)
        client = await self._client(request.client_id, address=address, persist=True)
        if not allow:
            request.answered = True
            self._requests.pop(request.id, None)
            return AuthorizationAnswer(
                self._error_redirect(
                    request.redirect_uri,
                    "access_denied",
                    request.state,
                    "The request was refused",
                )
            )
        if not client.approved:
            raise NotAllowed(
                "An admin must allow this program first",
                hint="Ask a hub admin to approve this OAuth client, then try again.",
            )
        asked = self.workspace_of_resource(request.resource)
        if workspace is None:
            raise NotAllowed("Choose a workspace", hint="Pick one of your workspaces.")
        given = workspace
        workspace = await current_name(self._hub, given)
        if asked is not None and workspace != await current_name(self._hub, asked):
            raise NotAllowed(
                "This program asked for another workspace",
                hint=f"It can only be allowed for {asked!r}.",
            )
        membership = await self._membership(user, workspace)
        if membership is None:
            raise NotAllowed(
                f"You are not a member of workspace {given!r}",
                hint="Ask a hub admin to add you to it.",
            )
        if not may_connect(membership.role.value, hub_admin=user.hub_admin):
            raise connect_refused(workspace)
        chosen = self._choose_scopes(scopes, request.scopes)
        if chosen is None:
            raise NotAllowed(
                "The allowed scopes must be a subset of the requested ones",
                hint="Choose one or more of: read, write.",
            )
        request.answered = True
        self._requests.pop(request.id, None)
        raw_code = secrets.token_urlsafe(32)
        now = self._now()
        self._prune()
        if len(self._codes) >= 1024:
            oldest = min(self._codes.values(), key=lambda one: one.expires_at)
            del self._codes[oldest.code_hash]
        lifetime = code_lifetime(request.redirect_uri)
        self._codes[hash_token(raw_code)] = AuthorizationCode(
            code_hash=hash_token(raw_code),
            client_id=request.client_id,
            redirect_uri=request.redirect_uri,
            resource=request.resource,
            scopes=chosen,
            workspace=workspace,
            user_id=user.id,
            user_handle=str(user.handle),
            code_challenge=request.code_challenge,
            expires_at=now + lifetime,
        )
        return AuthorizationAnswer(
            self._success_redirect(request.redirect_uri, raw_code, request.state),
            int(lifetime.total_seconds()),
        )

    async def list_grants(self, user: User) -> list[dict[str, object]]:
        """The OAuth grants a person has made, newest first, with their client's name."""
        now = self._now()
        grants = await self._hub.list_records(OAuthGrant, RecordQuery(where={"user_id": user.id}))
        live = [grant for grant in grants if grant.refresh_expires_at > now]
        live.sort(key=lambda grant: grant.created_at, reverse=True)
        names: dict[str, str] = {}
        shown: list[dict[str, object]] = []
        for grant in live:
            if grant.client_id not in names:
                clients = await self._hub.list_records(
                    OAuthClient, RecordQuery(where={"client_id": grant.client_id}, limit=1)
                )
                names[grant.client_id] = (
                    clients[0].name if clients and clients[0].name else grant.client_id
                )
            shown.append(
                {
                    "id": str(grant.id),
                    "client_name": names[grant.client_id],
                    "workspace": grant.workspace,
                    "scopes": list(grant.scopes),
                    "created_at": grant.created_at.isoformat(),
                    "last_used_at": (
                        grant.last_used_at.isoformat() if grant.last_used_at is not None else None
                    ),
                }
            )
        return shown

    async def revoke_grant(self, user: User, grant_id: UUID) -> bool:
        """Disconnect one of a person's OAuth grants. False when it is not theirs or is gone."""
        grant = await self._hub.get_record(OAuthGrant, grant_id)
        if grant is None or grant.user_id != user.id:
            return False
        return await self._delete_grant(grant)

    def forget_person(self, user_id: UUID, handle: str) -> None:
        """Drop a person's in-memory OAuth requests, codes and approved devices (32.16): after
        their sign-in is reset, nothing approved before can be exchanged for a new grant."""
        self._codes = {
            key: code
            for key, code in self._codes.items()
            if code.user_id != user_id and code.user_handle != handle
        }
        self._requests = {
            key: request
            for key, request in self._requests.items()
            if request.user_id != user_id and request.user_handle != handle
        }
        for digest, pending in list(self._devices.items()):
            if pending.user_id == user_id or pending.user_handle == handle:
                self._devices.pop(digest, None)
                self._device_codes.pop(pending.user_code, None)

    def _choose_scopes(
        self, requested: Sequence[str] | None, allowed: Sequence[TokenScope]
    ) -> tuple[TokenScope, ...] | None:
        if requested is None:
            return tuple(allowed)
        chosen: list[TokenScope] = []
        for scope in requested:
            known = _known_scope(scope)
            if known is None or known not in allowed:
                return None
            if known not in chosen:
                chosen.append(known)
        return tuple(chosen) if chosen else None

    def _prune(self) -> None:
        now = self._now()
        self._requests = {key: one for key, one in self._requests.items() if one.expires_at > now}
        self._codes = {key: one for key, one in self._codes.items() if one.expires_at > now}
        for key in [key for key, one in self._devices.items() if one.expires_at <= now]:
            pending = self._devices.pop(key)
            self._device_codes.pop(pending.user_code, None)
            self._remember_expired_device(key)

    def _remember_expired_device(self, digest: str) -> None:
        self._expired_devices[digest] = None
        while len(self._expired_devices) > EXPIRED_DEVICE_MEMORY:
            self._expired_devices.pop(next(iter(self._expired_devices)))

    async def exchange_code(
        self,
        *,
        code: str,
        client_id: str,
        redirect_uri: str,
        code_verifier: str,
        resource: str | None,
        address: str = "",
    ) -> dict[str, object]:
        found = self._codes.get(hash_token(code))
        if found is None:
            raise OAuthError("invalid_grant", "Unknown authorization code")
        if found.used:
            found.reused = True
            if found.grant_id is not None:
                await self._hub.delete_record(OAuthGrant, found.grant_id)
                notify_access_changed(user_id=found.user_id, credential=found.client_id)
            raise OAuthError("invalid_grant", "This authorization code was already used")
        if found.expires_at <= self._now():
            raise OAuthError(
                "invalid_grant", "This sign-in took too long. Start it again in the program."
            )
        if found.client_id != client_id:
            raise OAuthError("invalid_grant", "The authorization code belongs to another client")
        if found.redirect_uri != redirect_uri:
            raise OAuthError("invalid_grant", "The redirect address does not match")
        if self.canonical_resource(resource) != found.resource:
            raise OAuthError("invalid_grant", "The resource does not match")
        if not _pkce_matches(code_verifier, found.code_challenge):
            raise OAuthError("invalid_grant", "The PKCE verifier does not match")
        found.used = True
        try:
            client = await self.resolve_client(client_id, address=address)
        except OAuthError as error:
            if error.status == 429:
                raise
            raise OAuthError("invalid_client", error.description, 401) from error
        if not client.approved:
            raise OAuthError("invalid_client", "An admin must allow this program first", 401)
        user = await self._hub.get_record(User, found.user_id)
        if (
            user is None
            or user.status is not UserStatus.ACTIVE
            or str(user.handle) != found.user_handle
        ):
            raise OAuthError("invalid_grant", "The person is no longer active")
        membership = await self._membership(user, str(found.workspace))
        if membership is None:
            raise OAuthError("invalid_grant", "The person is no longer a member of that workspace")
        if not may_connect(membership.role.value, hub_admin=user.hub_admin):
            raise OAuthError("invalid_grant", connect_refusal_message(str(found.workspace)))
        grant, response = await self._new_grant(
            user=user,
            client_id=client_id,
            workspace=found.workspace,
            scopes=found.scopes,
            resource=found.resource,
        )
        found.grant_id = grant.id
        if found.reused:
            await self._delete_grant(grant)
            raise OAuthError("invalid_grant", "This authorization code was already used")
        await self.note_client_used(client)
        return response

    async def _new_grant(
        self,
        *,
        user: User,
        client_id: str,
        workspace: WorkspaceName,
        scopes: Sequence[TokenScope],
        resource: str,
    ) -> tuple[OAuthGrant, dict[str, object]]:
        now = self._now()
        access = f"{OAUTH_ACCESS_PREFIX}{secrets.token_urlsafe(32)}"
        family = secrets.token_urlsafe(18)
        secret = secrets.token_urlsafe(32)
        refresh = f"{OAUTH_REFRESH_PREFIX}{family}.{secret}"
        grant = OAuthGrant(
            user_id=user.id,
            client_id=client_id,
            workspace=workspace,
            scopes=list(scopes),
            resource=resource,
            access_hash=hash_token(access),
            access_expires_at=now + ACCESS_LIFETIME,
            refresh_hash=hash_token(refresh),
            refresh_expires_at=now + REFRESH_LIFETIME,
            family_hash=hash_token(family),
            last_used_at=now,
        )
        stored = await self._hub.upsert_record(grant)
        return stored, {
            "access_token": access,
            "token_type": "Bearer",
            "expires_in": int(ACCESS_LIFETIME.total_seconds()),
            "refresh_token": refresh,
            "scope": " ".join(scopes),
        }

    async def refresh_grant(
        self,
        *,
        refresh_token: str,
        client_id: str,
        resource: str | None = None,
        address: str = "",
    ) -> dict[str, object]:
        parsed = _parse_refresh(refresh_token)
        if parsed is None:
            raise OAuthError("invalid_grant", "Unknown refresh token")
        family, _secret = parsed
        family_hash = hash_token(family)
        found = await self._hub.list_records(
            OAuthGrant, RecordQuery(where={"family_hash": family_hash}, limit=1)
        )
        if not found:
            raise OAuthError("invalid_grant", "Unknown refresh token")
        grant = found[0]
        if grant.client_id != client_id:
            raise OAuthError("invalid_grant", "This refresh token belongs to another client")
        try:
            client = await self.resolve_client(client_id, address=address)
        except OAuthError as error:
            if error.status == 429:
                raise
            raise OAuthError("invalid_client", error.description, 401) from error
        if not client.approved:
            raise OAuthError("invalid_client", "An admin must allow this program first", 401)
        if not secrets.compare_digest(hash_token(refresh_token), grant.refresh_hash):
            await self._delete_grant(grant)
            raise OAuthError(
                "invalid_grant", "This refresh token was already used; the grant is revoked"
            )
        if grant.refresh_expires_at <= self._now():
            await self._delete_grant(grant)
            raise OAuthError("invalid_grant", "This refresh token has expired")
        if resource is not None and self.canonical_resource(resource) != grant.resource:
            raise OAuthError("invalid_grant", "The resource does not match")
        user = await self._hub.get_record(User, grant.user_id)
        if user is None or user.status is not UserStatus.ACTIVE:
            await self._delete_grant(grant)
            raise OAuthError("invalid_grant", "The person is no longer active")
        membership = await self._membership(user, str(grant.workspace))
        if membership is None:
            await self._delete_grant(grant)
            raise OAuthError("invalid_grant", "The person is no longer a member of that workspace")
        if not may_connect(membership.role.value, hub_admin=user.hub_admin):
            await self._delete_grant(grant)
            raise OAuthError("invalid_grant", connect_refusal_message(str(grant.workspace)))
        now = self._now()
        access = f"{OAUTH_ACCESS_PREFIX}{secrets.token_urlsafe(32)}"
        secret = secrets.token_urlsafe(32)
        refresh = f"{OAUTH_REFRESH_PREFIX}{family}.{secret}"
        old_hash = grant.refresh_hash
        for _attempt in range(5):
            updated = grant.model_copy(
                update={
                    "access_hash": hash_token(access),
                    "access_expires_at": now + ACCESS_LIFETIME,
                    "refresh_hash": hash_token(refresh),
                    "refresh_expires_at": now + REFRESH_LIFETIME,
                    "last_used_at": now,
                }
            )
            if await self._hub.swap_record(grant, updated):
                await self.note_client_used(client)
                return {
                    "access_token": access,
                    "token_type": "Bearer",
                    "expires_in": int(ACCESS_LIFETIME.total_seconds()),
                    "refresh_token": refresh,
                    "scope": " ".join(grant.scopes),
                }
            again = await self._hub.list_records(
                OAuthGrant, RecordQuery(where={"family_hash": family_hash}, limit=1)
            )
            if not again:
                raise OAuthError("invalid_grant", "This refresh token is no longer valid")
            current = again[0]
            if current.refresh_hash != old_hash:
                await self._delete_grant(current)
                raise OAuthError(
                    "invalid_grant", "This refresh token was already used; the grant is revoked"
                )
            grant = current
        raise OAuthError("invalid_grant", "This refresh token could not be rotated; try again")

    async def revoke(self, token: str) -> None:
        """Revoke the grant that issued `token` (an access or refresh token); unknown tokens
        are ignored."""
        if not token:
            return
        if token.startswith(OAUTH_ACCESS_PREFIX):
            found = await self._hub.list_records(
                OAuthGrant, RecordQuery(where={"access_hash": hash_token(token)}, limit=1)
            )
            if found:
                await self._delete_grant(found[0])
            return
        parsed = _parse_refresh(token)
        if parsed is not None:
            family, _secret = parsed
            found = await self._hub.list_records(
                OAuthGrant, RecordQuery(where={"family_hash": hash_token(family)}, limit=1)
            )
            if found:
                await self._delete_grant(found[0])

    async def access_principal(
        self,
        token: str,
        *,
        resource: str,
        workspace_header: str | None,
    ) -> Principal:
        """The principal an OAuth access token proves at `resource`, or Unauthorized/NotAllowed."""
        found = await self._hub.list_records(
            OAuthGrant, RecordQuery(where={"access_hash": hash_token(token)}, limit=1)
        )
        if not found:
            raise Unauthorized(
                "This OAuth access token is not valid",
                hint="Ask the program to sign in again.",
            )
        grant = found[0]
        canonical = self.canonical_resource(resource)
        if canonical is None:
            raise Unauthorized("This is not a hub MCP address")
        if grant.resource != canonical:
            raise NotAllowed(
                "This token is for another resource",
                hint="Use the token only with the MCP address it was issued for.",
            )
        if workspace_header is not None and await current_name(self._hub, workspace_header) != str(
            grant.workspace
        ):
            raise NotAllowed(
                f"This token is for workspace {grant.workspace!r}",
                hint="Choose that workspace, or sign in to another one.",
            )
        if grant.access_expires_at <= self._now():
            raise Unauthorized(
                "This OAuth access token has expired",
                hint="Refresh it, or sign in again.",
            )
        found_client = await self._hub.list_records(
            OAuthClient, RecordQuery(where={"client_id": grant.client_id}, limit=1)
        )
        client = found_client[0] if found_client else None
        if client is None or not client.approved:
            raise Unauthorized(
                "An admin must allow this program first",
                hint="Ask a hub admin to approve this OAuth client.",
            )
        user = await self._hub.get_record(User, grant.user_id)
        if user is None or user.status is not UserStatus.ACTIVE:
            raise Unauthorized("The person this token belongs to is no longer active")
        membership = await self._membership(user, str(grant.workspace))
        if membership is None:
            raise NotAllowed(f"You are not a member of workspace {grant.workspace!r}")
        if not may_connect(membership.role.value, hub_admin=user.hub_admin):
            raise connect_refused(str(grant.workspace))
        await self._note_grant_used(grant)
        return Principal(
            kind=PrincipalKind.USER,
            name=str(user.handle),
            role=str(membership.role),
            user_id=user.id,
            hub_admin=user.hub_admin,
            scopes=frozenset(grant.scopes),
            workspaces=frozenset({str(grant.workspace)}),
            workspace=str(grant.workspace),
            via=None,
            credential=grant.client_id,
        )

    async def _note_grant_used(self, grant: OAuthGrant) -> None:
        now = self._now()
        if grant.last_used_at is not None and now - grant.last_used_at < timedelta(seconds=60):
            return
        updated = grant.model_copy(update={"last_used_at": now})
        await self._hub.swap_record(grant, updated)

    # -- device grant -------------------------------------------------------------------------

    async def device_authorization(
        self, *, client_id: str, scope: str | None, name: str | None, address: str = ""
    ) -> dict[str, object]:
        if client_id != DEVICE_CLIENT:
            raise OAuthError("invalid_client", "Unknown client", 401)
        scopes = _parse_scopes(scope)
        if scopes is None:
            raise OAuthError("invalid_scope", "Unknown scope; use read and/or write")
        token_name = name if name is not None else "udl CLI"
        if not _valid_name(token_name):
            raise OAuthError("invalid_request", "name must be 1 to 80 printable characters")
        self._prune()
        now = self._now()
        own = [
            one
            for one in self._devices.values()
            if address_key(one.address) == address_key(address)
        ]
        if len(own) >= PER_ADDRESS_REQUESTS:
            oldest = min(own, key=lambda one: one.expires_at)
            self._devices.pop(oldest.device_hash, None)
            self._device_codes.pop(oldest.user_code, None)
        if len(self._devices) >= REQUEST_CAPACITY:
            victim = _oldest_of_busiest(
                [
                    (address_key(one.address), one.device_hash, one.expires_at)
                    for one in self._devices.values()
                ]
            )
            if victim is not None:
                dropped = self._devices.pop(victim)
                self._device_codes.pop(dropped.user_code, None)
        user_code = _new_user_code()
        while user_code in self._device_codes:
            user_code = _new_user_code()
        device_code = secrets.token_urlsafe(32)
        digest = hash_token(device_code)
        pending = DevicePending(
            device_hash=digest,
            user_code=user_code,
            client_id=client_id,
            name=token_name,
            scopes=scopes,
            expires_at=now + DEVICE_LIFETIME,
            address=address,
        )
        self._devices[digest] = pending
        self._device_codes[user_code] = digest
        base = f"{self.issuer}/ui/device"
        return {
            "device_code": device_code,
            "user_code": user_code,
            "verification_uri": base,
            "expires_in": int(DEVICE_LIFETIME.total_seconds()),
            "interval": int(DEVICE_INTERVAL),
        }

    def _device(self, code: str) -> DevicePending:
        self._prune()
        normalized = _normalize_user_code(code)
        digest = self._device_codes.get(normalized)
        pending = self._devices.get(digest) if digest is not None else None
        if pending is None or pending.approved or pending.denied:
            raise DoesNotExist(
                "This device code is not valid or has expired",
                hint="Run `udl login` again for a new code.",
            )
        return pending

    async def device_page(self, code: str, user: User) -> dict[str, object]:
        pending = self._device(code)
        return {
            "client_name": "udl CLI",
            "name": pending.name,
            "scopes": list(pending.scopes),
            "workspaces": await self._active_workspaces(user),
        }

    async def answer_device(
        self,
        code: str,
        user: User,
        *,
        allow: bool,
        workspace: str | None = None,
        scopes: Sequence[str] | None = None,
    ) -> str:
        pending = self._device(code)
        if not allow:
            pending.denied = True
            self._device_codes.pop(pending.user_code, None)
            return "denied"
        if workspace is None:
            raise NotAllowed("Choose a workspace", hint="Pick one of your workspaces.")
        if workspace not in await self._active_workspaces(user):
            raise NotAllowed(
                f"You are not a member of workspace {workspace!r}",
                hint="Ask a hub admin to add you to it.",
            )
        chosen = self._choose_scopes(scopes, pending.scopes)
        if chosen is None:
            raise NotAllowed(
                "The allowed scopes must be a subset of the requested ones",
                hint="Choose one or more of: read, write.",
            )
        pending.approved = True
        pending.user_id = user.id
        pending.user_handle = str(user.handle)
        pending.workspace = workspace
        pending.granted_scopes = chosen
        self._device_codes.pop(pending.user_code, None)
        return "approved"

    async def device_token(self, *, device_code: str, client_id: str) -> dict[str, object]:
        if client_id != DEVICE_CLIENT:
            raise OAuthError("invalid_client", "Unknown client", 401)
        self._prune()
        digest = hash_token(device_code)
        pending = self._devices.get(digest)
        if pending is None:
            if digest in self._expired_devices:
                raise OAuthError("expired_token", "This device code has expired")
            raise OAuthError("invalid_grant", "Unknown device code")
        if pending.denied:
            self._devices.pop(digest, None)
            self._device_codes.pop(pending.user_code, None)
            raise OAuthError("access_denied", "The request was refused")
        now = self._now()
        if not pending.approved:
            if (
                pending.last_poll is not None
                and (now - pending.last_poll).total_seconds() < pending.interval
            ):
                pending.interval += 5.0
                pending.last_poll = now
                raise OAuthError("slow_down", "Poll more slowly")
            pending.last_poll = now
            raise OAuthError("authorization_pending", "The person has not answered yet")
        if pending.issued or pending.user_handle is None or pending.workspace is None:
            raise OAuthError("expired_token", "This device code was already used")
        if pending.granted_scopes is None:
            raise OAuthError("expired_token", "This device code was already used")
        pending.issued = True
        user = (
            await self._hub.get_record(User, pending.user_id)
            if pending.user_id is not None
            else None
        )
        workspaces = await self._hub.list_records(
            Workspace, RecordQuery(where={"name": pending.workspace}, limit=1)
        )
        if (
            user is None
            or user.status is not UserStatus.ACTIVE
            or await self._membership(user, pending.workspace) is None
            or not workspaces
            or workspaces[0].status is not WorkspaceStatus.ACTIVE
        ):
            raise OAuthError(
                "access_denied",
                "The person is no longer an active member of that workspace",
            )
        self._devices.pop(digest, None)
        self._device_codes.pop(pending.user_code, None)
        self._remember_expired_device(digest)
        tokens = AccessTokens(self._hub, clock=self._clock)
        try:
            issued = await tokens.issue(
                pending.user_handle,
                pending.name,
                scopes=pending.granted_scopes,
                workspaces=[pending.workspace],
                allow_long=False,
            )
        except NotAllowed as error:
            raise OAuthError("access_denied", str(error)) from error
        return {
            "access_token": issued.token,
            "token_type": "Bearer",
            "scope": " ".join(pending.granted_scopes),
            "workspace": pending.workspace,
        }


_STRINGS: TypeAdapter[list[str]] = TypeAdapter(list[str])


def _string_list(value: object) -> list[str] | None:
    try:
        return _STRINGS.validate_python(value)
    except ValidationError:
        return None


def _is_cimd_url(value: str) -> bool:
    return value.startswith("https://")


def _cimd_problem(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        return "A client metadata address must be a valid HTTPS URL"
    if parts.scheme != "https" or not parts.hostname:
        return "A client metadata address must be HTTPS"
    if parts.username or parts.password or parts.fragment:
        return "A client metadata address cannot have credentials or a fragment"
    if parts.path in ("", "/"):
        return "A client metadata address needs a path"
    return None


class _ClientDocument(BaseModel):
    model_config = ConfigDict(extra="ignore")

    client_id: str
    client_name: str
    redirect_uris: list[str]
    token_endpoint_auth_method: str = PUBLIC_AUTH_METHOD
    token_endpoint_auth_methods_supported: list[str] | None = None

    def auth_methods(self) -> list[str]:
        """How the client can authenticate at the token endpoint. The list says it when the
        document has one; the single method is then only the client's preference (ChatGPT
        prefers `private_key_jwt` and also offers `none`)."""
        if self.token_endpoint_auth_methods_supported is not None:
            return self.token_endpoint_auth_methods_supported
        return [self.token_endpoint_auth_method]


def _parse_document(
    body: bytes, url: str, headers: Mapping[str, str], now: datetime
) -> _CachedDocument:
    content_type = headers.get("content-type", "")
    if "json" not in content_type.lower():
        raise OAuthFetchError("The client document must be JSON")
    try:
        parsed = _ClientDocument.model_validate_json(body)
    except ValidationError as error:
        raise OAuthFetchError("The client document is not a valid client document") from error
    if parsed.client_id != url:
        raise OAuthFetchError("The client document's client_id must equal its address")
    if not _valid_name(parsed.client_name):
        raise OAuthFetchError("The client document needs a client_name of 1 to 80 characters")
    if PUBLIC_AUTH_METHOD not in parsed.auth_methods():
        raise OAuthFetchError("Only public clients (token_endpoint_auth_method=none) are supported")
    if not 1 <= len(parsed.redirect_uris) <= 20:
        raise OAuthFetchError("The client document needs one to twenty redirect_uris")
    for uri in parsed.redirect_uris:
        problem = redirect_uri_problem(uri)
        if problem is not None:
            raise OAuthFetchError(f"The client document has a bad redirect address: {problem}")
    ttl = DOCUMENT_TTL
    cache_control = headers.get("cache-control", "")
    for part in cache_control.split(","):
        key, _, value = part.strip().partition("=")
        if key.lower() in ("max-age", "s-maxage") and value.isdigit():
            seconds = max(
                int(DOCUMENT_TTL.total_seconds()),
                min(int(DOCUMENT_MAX_TTL.total_seconds()), int(value)),
            )
            ttl = timedelta(seconds=seconds)
    return _CachedDocument(
        name=parsed.client_name,
        redirect_uris=tuple(parsed.redirect_uris),
        expires_at=now + ttl,
    )


def _known_scope(value: str) -> TokenScope | None:
    if value == "read":
        return "read"
    if value == "write":
        return "write"
    return None


def _parse_scopes(value: str | None) -> tuple[TokenScope, ...] | None:
    if value is None or not value.strip():
        return ALLOWED_SCOPES
    scopes: list[TokenScope] = []
    for scope in value.split():
        known = _known_scope(scope)
        if known is None:
            return None
        if known not in scopes:
            scopes.append(known)
    return tuple(scopes) if scopes else None


def _valid_code_challenge(challenge: str) -> bool:
    return len(challenge) == 43 and re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge) is not None


def _pkce_matches(verifier: str, challenge: str) -> bool:
    if not 43 <= len(verifier) <= 128:
        return False
    if not verifier.isascii() or not re.fullmatch(r"[A-Za-z0-9\-._~]+", verifier):
        return False
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return secrets.compare_digest(computed, challenge)


def _parse_refresh(token: str) -> tuple[str, str] | None:
    if not token.startswith(OAUTH_REFRESH_PREFIX):
        return None
    rest = token[len(OAUTH_REFRESH_PREFIX) :]
    family, dot, secret = rest.partition(".")
    if not dot or not family or not secret or "." in secret:
        return None
    return family, secret


def _new_user_code() -> str:
    alphabet = "BCDFGHJKLMNPQRSTVWXYZ23456789"
    raw = "".join(secrets.choice(alphabet) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def _normalize_user_code(value: str) -> str:
    cleaned = "".join(char for char in value.upper() if char.isalnum())
    if len(cleaned) != 8:
        return value.strip().upper()
    return f"{cleaned[:4]}-{cleaned[4:]}"
