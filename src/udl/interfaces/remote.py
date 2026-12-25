"""
-----------
- remote.py -
-----------

The CLI against a hub (32.6): a hub connection's name and address are kept in udl's own
database (RemoteHub), and its personal access token in the secret store. RemoteService runs the
same operations over the hub's API as UDLService runs them locally, so every generated CLI
command works against a hub (`udl --hub <name> ...`).
"""

# System Imports
import asyncio
import ipaddress
import json
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Final, TypeGuard, get_args
from urllib.parse import quote, urlsplit
from uuid import UUID

# Package Imports
import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, TypeAdapter, ValidationError

# Local Imports
from udl.clock import Clock, SystemClock
from udl.config import Settings
from udl.core.models import (
    BrowserList,
    ChainFile,
    ChainReport,
    ChainSuggestions,
    ChainTestRequest,
    ConfigInfo,
    DatabaseList,
    Deleted,
    DownloadBatch,
    DownloadList,
    DownloadRequest,
    ForgetBrowserRequest,
    GetConfigRequest,
    ImportChainsRequest,
    ImportedChains,
    JobEvent,
    JobInfo,
    JobRequest,
    ListBrowsersRequest,
    ListDatabasesRequest,
    ListPluginsRequest,
    PairBrowserInfo,
    PairBrowserRequest,
    PluginList,
    PluginSettingsInfo,
    PluginSettingsRequest,
    ProbeReport,
    ProbeRequest,
    SetChainRequest,
    SetPluginSettingsRequest,
    SetStrategyRequest,
    SiteInfo,
    SiteList,
    SiteRequest,
    SuggestChainRequest,
    SyncDatabasesRequest,
    SyncReport,
)
from udl.core.operations import Operation, OperationRegistry, operations
from udl.core.service import ServiceFactory
from udl.db.manager import DBManager
from udl.db.models import DownloadQuery, SiteQuery, Strategy
from udl.db.records import Name, Record, RecordQuery, RecordScope, SyncRule
from udl.errors import (
    ConfigError,
    DoesNotExist,
    ErrorInfo,
    NotAllowed,
    UDLError,
    Unauthorized,
    error_from_info,
)
from udl.fetch.cookies import ImportedCookies
from udl.fetch.models import FetchBatchInfo, FetchRequest, ImportCookiesRequest
from udl.hub.operations import HubStatus, HubStatusRequest
from udl.integrations.accounts import Integrations
from udl.integrations.models import AccountInfo, AccountList, ConnectAccountRequest, Connection
from udl.plugins.integrations.base import AccountStatus
from udl.plugins.secrets.base import SecretRef

# A hub's URL: https anywhere, http only to loopback (a local development hub).
_LOCAL_HOSTS: Final = frozenset({"localhost", "127.0.0.1", "::1"})

# What a hand-written route calls a request field when its path parameter has another name.
_PATH_FIELD_ALIASES: Final[Mapping[str, str]] = {"key": "site"}

_LIST_OF_OBJECTS: Final = TypeAdapter(list[object])


def _computed_field_names(model: type[BaseModel]) -> frozenset[str]:
    """The computed fields anywhere in `model`'s shape: they are in a response's JSON but are
    not accepted back as input (Pydantic forbids unknown fields)."""
    seen: set[type[BaseModel]] = set()
    names: set[str] = set()

    def walk(tp: object) -> None:
        if isinstance(tp, type) and issubclass(tp, BaseModel):
            if tp in seen:
                return
            seen.add(tp)
            names.update(tp.model_computed_fields)
            for field in tp.model_fields.values():
                walk(field.annotation)
            return
        for arg in get_args(tp):
            walk(arg)

    walk(model)
    return frozenset(names)


def _validate_response[M: BaseModel](model: type[M], text: str) -> M:
    """Validate a hub response, ignoring computed fields the hub sends beside the stored ones."""
    data = json.loads(text)
    computed = _computed_field_names(model)
    while True:
        try:
            return model.model_validate(data)
        except ValidationError as error:
            extras = [one for one in error.errors() if one["type"] == "extra_forbidden"]
            if not extras or len(extras) != len(error.errors()):
                raise
            for one in extras:
                path = one["loc"]
                if not path or path[-1] not in computed:
                    raise
                parent = data
                for part in path[:-1]:
                    parent = parent[part]
                del parent[path[-1]]


class RemoteHub(Record):
    """A hub udl logs in to (32.6): its name and address. Its token is in the secret store."""

    kind = "remote_hub"
    indexed = ("name",)
    unique = (("name",),)
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER

    name: Name
    url: str
    workspace: Name | None = None
    """The workspace `udl login` chose for this hub (None for a hub logged in to before 32.32)."""

    @classmethod
    def example(cls) -> RemoteHub:
        return cls(name="hub", url="https://hub.example.com")


def _is_local(host: str) -> bool:
    if host in _LOCAL_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def hub_client(url: str) -> httpx.AsyncClient:
    """An HTTP client for a hub: it never follows a redirect, and does not pick up a proxy
    from the environment for a hub on this machine."""
    host = urlsplit(url).hostname or ""
    return httpx.AsyncClient(
        follow_redirects=False,
        timeout=httpx.Timeout(30.0),
        trust_env=not _is_local(host),
    )


def validate_hub_url(url: str) -> str:
    """The hub's URL, normalised (no trailing slash). Raises ConfigError when it is not https
    (or http to this machine's loopback)."""
    text = url.strip()
    parsed = urlsplit(text)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        raise ConfigError(
            f"{url!r} is not a hub URL",
            hint="Give the hub's address, e.g. https://hub.example.com or http://127.0.0.1:8765.",
        )
    if scheme == "http" and not _is_local(parsed.hostname):
        raise ConfigError(
            "A hub reached over http must be on this machine's loopback",
            hint="Use https:// for a hub on another machine, or http://127.0.0.1:<port> locally.",
        )
    if parsed.username is not None or parsed.password is not None:
        raise ConfigError(
            "A hub URL cannot carry a username or password",
            hint="Give the hub's address alone; the token is kept in the secret store.",
        )
    if parsed.query or parsed.fragment:
        raise ConfigError(
            "A hub URL cannot have a query or fragment",
            hint="Give the hub's address alone, e.g. https://hub.example.com.",
        )
    return text.rstrip("/")


def token_ref(name: str) -> SecretRef:
    """Where a hub's token is kept in the secret store."""
    return SecretRef.of("hubs", name, "token")


async def find_hub(db: DBManager, name: str) -> RemoteHub | None:
    """The hub connection called `name`, if one is stored."""
    found = await db.list_records(RemoteHub, RecordQuery(where={"name": name}, limit=1))
    return found[0] if found else None


async def list_hubs(db: DBManager) -> list[RemoteHub]:
    """Every hub connection stored, by name."""
    return sorted(await db.list_records(RemoteHub, RecordQuery()), key=lambda hub: hub.name)


async def save_hub(db: DBManager, hub: RemoteHub) -> RemoteHub:
    """Store `hub`, replacing a connection with the same name (keeping its id)."""
    existing = await find_hub(db, hub.name)
    if existing is not None:
        hub = hub.model_copy(update={"id": existing.id})
    return await db.upsert_record(hub)


async def delete_hub(db: DBManager, name: str) -> bool:
    """Forget the hub connection called `name`. Returns whether there was one."""
    existing = await find_hub(db, name)
    if existing is None:
        return False
    return await db.delete_record(RemoteHub, existing.id)


def default_hub_name(url: str) -> str:
    """A name for a hub when `udl login` is not given one: its host."""
    host = urlsplit(url).hostname or "hub"
    cleaned = "".join(ch if (ch.isalnum() or ch in "._-") else "-" for ch in host)
    cleaned = cleaned.lstrip("._-") or "hub"
    return cleaned[:100]


def _validation_problems(error: ValidationError, *, field: str = "answer") -> str:
    """A ValidationError's fields and messages, never the values that were sent."""
    return "; ".join(
        f"{'.'.join(map(str, problem['loc'])) or field}: {problem['msg']}"
        for problem in error.errors(include_url=False, include_input=False)
    )


class _RequestProblem(BaseModel):
    loc: list[str | int] = []
    msg: str


class _RequestProblems(BaseModel):
    detail: list[_RequestProblem]


def _request_problems(text: str) -> str | None:
    """A FastAPI 422 answer's fields and messages, never the request it repeats."""
    try:
        body = _RequestProblems.model_validate_json(text)
    except ValidationError:
        return None
    parts = [f"{'.'.join(map(str, item.loc)) or 'request'}: {item.msg}" for item in body.detail]
    return "; ".join(parts) or None


def _error_from_response(response: httpx.Response, hub_name: str) -> UDLError:
    """The UDLError a hub's error answer means, or a plain one naming the hub."""
    try:
        info = ErrorInfo.model_validate_json(response.text)
    except ValidationError:
        if response.status_code == 422:
            problems = _request_problems(response.text)
            if problems:
                return UDLError(
                    f"Hub {hub_name!r} refused the request (422): {problems}",
                    hint="Check the command's arguments.",
                )
        return UDLError(
            f"Hub {hub_name!r} refused the request ({response.status_code})",
            hint="Check that the hub and udl are the same version, and that the token is valid.",
        )
    return error_from_info(info)


class _Parameter(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str | None = None
    in_: str | None = Field(default=None, alias="in")


class _PathOperation(BaseModel):
    model_config = ConfigDict(extra="allow")

    operation_id: str | None = Field(default=None, alias="operationId")
    parameters: list[_Parameter] = []
    request_body: object | None = Field(default=None, alias="requestBody")


class _OpenAPI(BaseModel):
    model_config = ConfigDict(extra="allow")

    paths: dict[str, dict[str, object]] = {}


class RemoteHubOperations:
    """The hub's workspace operations over a RemoteService, as run_hub expects."""

    def __init__(self, remote: RemoteService) -> None:
        self.remote = remote

    async def call(self, name: str, request: BaseModel) -> BaseModel:
        return await self.remote.call(name, request)

    async def get_hub_status(self, request: HubStatusRequest) -> HubStatus:
        return await self.remote.call_as("get_hub_status", request, HubStatus)


class RemoteService:
    """The same `call(operation, request)` as UDLService, over a hub's API with its stored
    token. It talks only to the hub's stored address, never follows a redirect, and reports an
    error the hub answers with as the same UDLError the local service raises."""

    def __init__(
        self,
        hub: RemoteHub,
        token: SecretStr | str,
        *,
        workspace: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        operations: OperationRegistry | None = None,
        integrations: Integrations | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.hub = hub
        self.name = hub.name
        self.url = validate_hub_url(hub.url)
        self.token = token if isinstance(token, SecretStr) else SecretStr(token)
        self.workspace = workspace if workspace is not None else hub.workspace
        self._operations = operations
        self._client = client
        self._owns_client = client is None
        self._transport = transport
        self._openapi: _OpenAPI | None = None
        self.integrations = integrations
        self._clock = clock

    def _make_client(self) -> httpx.AsyncClient:
        if self._client is None:
            host = urlsplit(self.url).hostname or ""
            self._client = httpx.AsyncClient(
                transport=self._transport,
                follow_redirects=False,
                timeout=httpx.Timeout(30.0, read=600.0),
                trust_env=not _is_local(host),
            )
        return self._client

    async def __aenter__(self) -> RemoteService:
        self._make_client()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def clock(self) -> Clock:
        """The clock this service sleeps on (its own, or the system clock)."""
        return self._clock or SystemClock()

    def _headers(self, workspace: str | None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.token.get_secret_value()}"}
        if workspace is not None:
            headers["X-UDL-Workspace"] = workspace
        return headers

    def _request_headers(self, *, auth: bool, workspace: str | None) -> dict[str, str]:
        if auth:
            return self._headers(workspace)
        return {} if workspace is None else {"X-UDL-Workspace": workspace}

    async def _send(
        self,
        method: str,
        path: str,
        *,
        workspace: str | None,
        params: dict[str, str | list[str]] | None = None,
        json_body: object | None = None,
        auth: bool = True,
        limits: httpx.Timeout | None = None,
    ) -> httpx.Response:
        client = self._make_client()
        url = f"{self.url}{path}"
        try:
            response = await client.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=self._request_headers(auth=auth, workspace=workspace),
                follow_redirects=False,
                timeout=httpx.USE_CLIENT_DEFAULT if limits is None else limits,
            )
        except (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.PoolTimeout,
            httpx.ProxyError,
            httpx.UnsupportedProtocol,
        ) as e:
            raise UDLError(
                f"Could not reach hub {self.name!r} at {self.url}: {e}",
                hint="Check that the hub is running and that the address is right.",
            ) from e
        except httpx.HTTPError as e:
            raise UDLError(
                f"Hub {self.name!r} at {self.url} failed after the request was sent "
                f"({type(e).__name__}); it may have done the operation, so check before running "
                "it again",
                hint="Check that the hub is running and what it did, before trying again.",
            ) from e
        if 300 <= response.status_code < 400:
            location = response.headers.get("location", "another address")
            raise UDLError(
                f"Hub {self.name!r} redirected the request to {location}; udl does not follow "
                "redirects with a token",
                hint="Log in to the hub's real address (https://... or a loopback address).",
            )
        return response

    async def _schema(self) -> _OpenAPI:
        if self._openapi is not None:
            return self._openapi
        schema_timeout = httpx.Timeout(30.0)
        response = await self._send(
            "GET",
            "/openapi.json",
            workspace=self.workspace,
            auth=False,
            limits=schema_timeout,
        )
        if response.status_code in (401, 403):
            response = await self._send(
                "GET",
                "/openapi.json",
                workspace=self.workspace,
                limits=schema_timeout,
            )
        if response.status_code != 200:
            raise UDLError(
                f"Hub {self.name!r} did not answer its API description "
                f"({response.status_code}); is it a udl hub?",
                hint="Check the hub's address and version.",
            )
        try:
            document = _OpenAPI.model_validate_json(response.text)
        except ValidationError as e:
            raise UDLError(
                f"Hub {self.name!r} did not answer a readable API description",
                hint="Check the hub's address and version.",
            ) from e
        self._openapi = document
        return document

    def _local_registry(self) -> OperationRegistry:
        if self._operations is None:
            self._operations = OperationRegistry(operations().values())
        return self._operations

    def _operation(self, name: str) -> Operation:
        registry = self._local_registry()
        if name in registry:
            return registry.get(name)
        from udl.hub.operations import hub_operations

        hub_ops = hub_operations()
        if name in hub_ops:
            return hub_ops[name]
        raise DoesNotExist(f"No operation called {name!r}")

    @property
    def operations(self) -> OperationRegistry:
        """The operations this udl's interfaces offer (for MCP and generated commands)."""
        return self._local_registry()

    @property
    def hub_operations(self) -> RemoteHubOperations:
        return RemoteHubOperations(self)

    async def _route(self, name: str) -> tuple[str, str, _PathOperation]:
        document = await self._schema()
        for path, methods in document.paths.items():
            if not path.startswith("/") or path.startswith("//"):
                continue
            for method, details in methods.items():
                if not isinstance(details, dict):
                    continue
                try:
                    operation = _PathOperation.model_validate(details)
                except ValidationError:
                    continue
                if operation.operation_id == name:
                    return path, method.upper(), operation
        raise UDLError(
            f"Hub {self.name!r} does not have the {name!r} operation",
            hint="Upgrade the hub or udl so both have the same operations.",
        )

    async def call(
        self,
        name: str,
        request: BaseModel | Mapping[str, object],
        *,
        on_event: Callable[[JobEvent], Awaitable[None]] | None = None,
    ) -> BaseModel:
        """Run `name` on the hub with `request`, as UDLService.call does."""
        del on_event
        return await self._call(name, request, workspace=self.workspace)

    async def call_as[M: BaseModel](self, name: str, request: BaseModel, response: type[M]) -> M:
        answer = await self.call(name, request)
        if isinstance(answer, response):
            return answer
        return response.model_validate(answer.model_dump())

    async def _call(
        self, name: str, request: BaseModel | Mapping[str, object], *, workspace: str | None
    ) -> BaseModel:
        op = self._operation(name)
        if op.hints.local:
            raise NotAllowed(
                f"The {name!r} operation is local: it needs the machine running udl, "
                f"so it is not sent to hub {self.name!r}",
                hint="Run it on the machine that runs udl, without --hub.",
            )
        if isinstance(request, Mapping):
            request_model = op.request.model_validate(request)
        elif isinstance(request, op.request):
            request_model = request
        else:
            request_model = op.request.model_validate(
                request.model_dump(mode="python", by_alias=True)
            )
        # Validate through the local request model first, as UDLService does.
        data = _body_with_secrets(request_model)
        timeout = _timeout_for(request_model)
        path, method, details = await self._route(name)
        in_path = re.findall(r"{([^}:]+)(?::[^}]+)?}", path)
        query_names = [
            p.name for p in details.parameters if p.in_ == "query" and p.name is not None
        ]
        consumed: set[str] = set()
        rendered = path
        for param in in_path:
            field = param if param in data else _PATH_FIELD_ALIASES.get(param)
            if field is None or field not in data or data[field] is None:
                raise UDLError(
                    f"Hub {self.name!r} needs {param!r} for {name!r}, and it was not given"
                )
            consumed.add(field)
            rendered = rendered.replace("{" + param + "}", quote(str(data[field]), safe=""))
        params: dict[str, str | list[str]] = {}
        for param in query_names:
            if param not in data or data[param] is None:
                continue
            consumed.add(param)
            value = data[param]
            if isinstance(value, list):
                params[param] = [
                    _query_text(item) for item in _LIST_OF_OBJECTS.validate_python(value)
                ]
            else:
                params[param] = _query_text(value)
        body: dict[str, object] | None = None
        if details.request_body is not None:
            body = {key: value for key, value in data.items() if key not in consumed}
        response = await self._send(
            method,
            rendered,
            workspace=workspace,
            params=params or None,
            json_body=body,
            limits=timeout,
        )
        if response.status_code >= 400:
            error = _error_from_response(response, self.name)
            if isinstance(error, Unauthorized):
                if error.hint is not None and "--workspace" in error.hint:
                    raise Unauthorized(error.message, hint=error.hint)
                raise Unauthorized(
                    error.message,
                    hint=(f"Run `udl login {self.url} --name {self.name}` to store a valid token."),
                )
            if isinstance(error, NotAllowed) and error.hint and "Open /ui/" in error.hint:
                raise NotAllowed(
                    error.message,
                    hint=error.hint.replace("Open /ui/", f"Open {self.url}/ui/", 1),
                )
            raise error
        try:
            return _validate_response(op.response, response.text)
        except json.JSONDecodeError as e:
            raise UDLError(
                f"Hub {self.name!r} answered {name!r} with something udl did not expect: "
                "the answer was not JSON",
                hint="Check that the hub and udl are the same version.",
            ) from e
        except ValidationError as e:
            raise UDLError(
                f"Hub {self.name!r} answered {name!r} with something udl did not expect: "
                f"{_validation_problems(e)}",
                hint="Check that the hub and udl are the same version.",
            ) from e

    async def cancel_download(self, request: JobRequest) -> DownloadList:
        return await self.call_as("cancel_download", request, DownloadList)

    async def connect_account(self, request: ConnectAccountRequest) -> Connection:
        return await self.call_as("connect_account", request, Connection)

    async def delete_site(self, request: SiteRequest) -> Deleted:
        return await self.call_as("delete_site", request, Deleted)

    async def download(
        self,
        request: DownloadRequest,
        *,
        on_event: Callable[[JobEvent], Awaitable[None]] | None = None,
    ) -> DownloadBatch:
        del on_event
        return await self.call_as("download", request, DownloadBatch)

    async def export_chain(self, request: SiteRequest) -> ChainFile:
        return await self.call_as("export_chain", request, ChainFile)

    async def fetch_pages(self, request: FetchRequest) -> FetchBatchInfo:
        return await self.call_as("fetch_pages", request, FetchBatchInfo)

    async def forget_browser(self, request: ForgetBrowserRequest) -> Deleted:
        return await self.call_as("forget_browser", request, Deleted)

    async def get_config(self, request: GetConfigRequest) -> ConfigInfo:
        return await self.call_as("get_config", request, ConfigInfo)

    async def get_download(self, request: JobRequest) -> JobInfo:
        return await self.call_as("get_download", request, JobInfo)

    async def get_plugin_settings(self, request: PluginSettingsRequest) -> PluginSettingsInfo:
        return await self.call_as("get_plugin_settings", request, PluginSettingsInfo)

    async def get_site(self, request: SiteRequest) -> SiteInfo:
        return await self.call_as("get_site", request, SiteInfo)

    async def import_chains(self, request: ImportChainsRequest) -> ImportedChains:
        return await self.call_as("import_chains", request, ImportedChains)

    async def import_cookies(self, request: ImportCookiesRequest) -> ImportedCookies:
        return await self.call_as("import_cookies", request, ImportedCookies)

    async def list_browsers(self, request: ListBrowsersRequest) -> BrowserList:
        return await self.call_as("list_browsers", request, BrowserList)

    async def list_databases(self, request: ListDatabasesRequest) -> DatabaseList:
        return await self.call_as("list_databases", request, DatabaseList)

    async def list_downloads(self, request: DownloadQuery) -> DownloadList:
        return await self.call_as("list_downloads", request, DownloadList)

    async def list_plugins(self, request: ListPluginsRequest) -> PluginList:
        return await self.call_as("list_plugins", request, PluginList)

    async def list_sites(self, request: SiteQuery) -> SiteList:
        return await self.call_as("list_sites", request, SiteList)

    async def pair_browser(self, request: PairBrowserRequest) -> PairBrowserInfo:
        return await self.call_as("pair_browser", request, PairBrowserInfo)

    async def probe(self, request: ProbeRequest) -> ProbeReport:
        return await self.call_as("probe_url", request, ProbeReport)

    async def set_plugin_settings(self, request: SetPluginSettingsRequest) -> PluginSettingsInfo:
        return await self.call_as("set_plugin_settings", request, PluginSettingsInfo)

    async def set_site_chain(self, request: SetChainRequest) -> Strategy:
        return await self.call_as("set_site_chain", request, Strategy)

    async def set_site_strategy(self, request: SetStrategyRequest) -> Strategy:
        return await self.call_as("set_site_strategy", request, Strategy)

    async def suggest_chain(self, request: SuggestChainRequest) -> ChainSuggestions:
        return await self.call_as("suggest_chain", request, ChainSuggestions)

    async def sync_databases(self, request: SyncDatabasesRequest) -> SyncReport:
        return await self.call_as("sync_databases", request, SyncReport)

    async def test_chain(self, request: ChainTestRequest) -> ChainReport:
        return await self.call_as("test_chain", request, ChainReport)

    async def wait_for_account(self, account_id: UUID) -> AccountInfo:
        """Wait for an account whose authorization was started on the hub to finish, and
        return it as the hub answers (the remote form of AccountManager.finished)."""
        while True:
            answer = AccountList.model_validate(await self.call("list_accounts", {}))
            found = next((one for one in answer.accounts if one.id == account_id), None)
            if found is None:
                raise DoesNotExist("The hub no longer has that account")
            if found.status is not AccountStatus.PENDING:
                if found.last_error is not None:
                    raise error_from_info(found.last_error)
                return found
            now = self._clock.now() if self._clock is not None else datetime.now(UTC)
            if found.pending_until is not None and found.pending_until <= now:
                raise UDLError(
                    f"The authorization for {found.account} expired",
                    hint="Run the command again to start a new one.",
                )
            if self._clock is not None:
                await self._clock.sleep(timedelta(seconds=0.25))
            else:
                await asyncio.sleep(0.25)

    async def check_token(self) -> None:
        """Ask the hub who the token is before serving anything: a revoked or expired token
        fails here with the `udl login` hint, not on the first tool call. A valid token whose
        role is refused the read operation is still a valid token; its calls get that answer."""
        try:
            await self.call("get_status", {})
        except Unauthorized as refused:
            # (A token may be valid but not for the workspace asked for. Check it against the
            # default workspace too: a revoked or expired token fails both ways, while a valid
            # token for another workspace reaches its own call's refusal.)
            if self.workspace is None:
                raise
            try:
                await self._call("get_status", {}, workspace=None)
            except Unauthorized:
                raise refused from None
        except NotAllowed:
            pass


async def hub_workspace(
    settings: Settings,
    make_service: ServiceFactory,
    name: str,
) -> str | None:
    """The workspace `udl login` chose for the logged-in hub `name`, when there is one."""
    local = make_service(settings)
    await local.db.connect()
    try:
        hub = await find_hub(local.db, name)
        return None if hub is None else hub.workspace
    finally:
        await local.db.close()


@asynccontextmanager
async def open_remote(
    settings: Settings,
    make_service: ServiceFactory,
    name: str,
    workspace: str | None = None,
) -> AsyncGenerator[RemoteService]:
    """Open the logged-in hub called `name`: its record and token from this udl's database and
    secret store, then a RemoteService ready to call its operations."""
    local = make_service(settings)
    await local.db.connect()
    try:
        hub = await find_hub(local.db, name)
        if hub is None:
            raise DoesNotExist(
                f"No hub named {name!r} is logged in",
                hint=f"Run `udl login <hub-url> --name {name}` to log in.",
            )
        token = await local.secrets.get(token_ref(name))
        if token is None:
            raise DoesNotExist(
                f"The token for hub {name!r} is not in the secret store",
                hint=f"Run `udl login {hub.url} --name {name}` to store it again.",
            )
        local_operations = local.operations
    finally:
        await local.db.close()
    remote = RemoteService(
        hub,
        token,
        workspace=workspace,
        operations=local_operations,
        integrations=local.integrations,
        clock=local.clock,
    )
    async with remote:
        yield remote


def _is_object_mapping(value: object) -> TypeGuard[Mapping[str, object]]:
    return isinstance(value, Mapping)


def _is_object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _is_object_tuple(value: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(value, tuple)


def _with_secrets(json_value: object, python_value: object) -> object:
    """`json_value` with each SecretStr the Python value holds put back whole."""
    if isinstance(python_value, SecretStr):
        return python_value.get_secret_value()
    if _is_object_mapping(json_value) and _is_object_mapping(python_value):
        return {key: _with_secrets(item, python_value.get(key)) for key, item in json_value.items()}
    if _is_object_list(json_value) and (
        _is_object_list(python_value) or _is_object_tuple(python_value)
    ):
        return [
            _with_secrets(item, other) for item, other in zip(json_value, python_value, strict=True)
        ]
    return json_value


def _body_with_secrets(model: BaseModel) -> dict[str, object]:
    """The request body as pydantic's JSON, with every SecretStr's real value (never its mask)."""
    raw: object = model.model_dump(mode="json", by_alias=True)
    python: object = model.model_dump(mode="python", by_alias=True)
    restored = _with_secrets(raw, python)
    if not _is_object_mapping(restored):
        raise TypeError("a request body must be a JSON object")
    return dict(restored.items())


def _timeout_for(request: BaseModel) -> httpx.Timeout:
    given = getattr(request, "timeout", None)
    read = 600.0
    if isinstance(given, (int, float)) and not isinstance(given, bool):
        read = float(given) + 30.0
    return httpx.Timeout(connect=30.0, read=read, write=30.0, pool=30.0)


def _query_text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value)
