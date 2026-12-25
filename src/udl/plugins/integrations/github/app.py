"""GitHub App credentials, manifests and installation tokens (62.1)."""

# System Imports
import asyncio
import base64
import json
import logging
import re
from collections.abc import AsyncIterator, Mapping
from datetime import datetime, timedelta

# Package Imports
import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr, TypeAdapter

# Local Imports
from udl.clock import Clock
from udl.db.models import JsonObject
from udl.errors import ConfigError, NotAllowed, PluginError, ReauthRequired
from udl.http import HttpClientFactory
from udl.plugins.integrations.github.client import (
    ACCEPT,
    API_VERSION,
    TOOL,
    next_link,
    repo_name,
    user_agent,
)

_JSON: TypeAdapter[JsonValue] = TypeAdapter[JsonValue](JsonValue)
_OBJECT: TypeAdapter[JsonObject] = TypeAdapter[JsonObject](JsonObject)
_LIST: TypeAdapter[list[JsonObject]] = TypeAdapter[list[JsonObject]](list[JsonObject])


class _MaskManifestCodes(logging.Filter):
    """Hide an app-manifest conversion code from every log line that names its address."""

    _CODE = re.compile(r"/app-manifests/[^/\s\"']+/conversions")

    def _mask(self, value: object) -> object:
        text = str(value)
        if self._CODE.search(text):
            return self._CODE.sub("/app-manifests/<code>/conversions", text)
        return value

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._mask(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(self._mask(arg) for arg in record.args)
        elif isinstance(record.args, dict):
            record.args = {key: self._mask(arg) for key, arg in record.args.items()}
        return True


_FILTER = _MaskManifestCodes()


def _install_log_filter() -> None:
    for name in list(logging.Logger.manager.loggerDict):
        if name == "httpx" or name.startswith(("httpx.", "httpcore", "httpcore.")):
            logging.getLogger(name).addFilter(_FILTER)
    for name in (
        "httpx",
        "httpcore",
        "httpcore.connection",
        "httpcore.http11",
        "httpcore.http2",
        "httpcore.proxy",
    ):
        logging.getLogger(name).addFilter(_FILTER)


_install_log_filter()


class GitHubAppCredentials(BaseModel):
    """A GitHub App's own credentials (the private key is never shown or stored in a record)."""

    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)

    app_id: int
    """The app's numeric id on GitHub."""
    client_id: str = ""
    """The app's OAuth client id (public)."""
    slug: str
    """The app's slug on GitHub (used in its install and settings links)."""
    private_key: SecretStr
    """The app's PEM private key, kept only in the secret store."""


class GitHubInstallation(BaseModel):
    """One installation of a GitHub App, with the repositories it may use."""

    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)

    id: int
    """The installation's id."""
    account: str
    """The GitHub account (user or organisation) it is installed on."""
    repos: list[str] = Field(default_factory=list[str])
    """The repositories (owner/name) it may use."""
    suspended: bool = False
    """Whether GitHub has suspended it."""


class GitHubInstallations(BaseModel):
    """The installations of a GitHub App account."""

    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)

    installations: list[GitHubInstallation] = Field(default_factory=list[GitHubInstallation])
    """The installations, own account and organisations."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _jwt(credentials: GitHubAppCredentials, now: datetime) -> str:
    """An RS256 JWT for the app (iat 60 s back, exp 9 min ahead), as GitHub asks."""
    try:
        key = load_pem_private_key(
            credentials.private_key.get_secret_value().encode(), password=None
        )
    except Exception as e:
        raise ConfigError(
            "The GitHub App's private key is not a valid PEM key",
            hint="Create the app again, or set a new private key on GitHub.",
        ) from e
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ConfigError("The GitHub App's private key is not an RSA key")
    stamp = int(now.timestamp())
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64(
        json.dumps(
            {"iat": stamp - 60, "exp": stamp + 540, "iss": str(credentials.app_id)},
            separators=(",", ":"),
        ).encode()
    )
    signing_input = f"{header}.{payload}".encode()
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{_b64(signature)}"


class AppTokens:
    """Installation access tokens of a GitHub App, one repository and permission set each.

    Tokens are kept in memory only until five minutes before they end; never stored, logged
    or shown. Two calls at once ask GitHub once."""

    def __init__(
        self,
        credentials: GitHubAppCredentials,
        *,
        http: HttpClientFactory,
        clock: Clock,
        api_url: str,
    ) -> None:
        self.credentials = credentials
        self._http = http
        self._clock = clock
        self.api_url = api_url.rstrip("/")
        self._cache: dict[
            tuple[int, str, tuple[tuple[str, str], ...]], tuple[SecretStr, datetime]
        ] = {}
        self._installations: dict[str, int] = {}
        self._lock = asyncio.Lock()
        self.issued = 0

    def _headers(self, token: str) -> dict[str, str]:
        return {
            "Accept": ACCEPT,
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": user_agent(),
            "Authorization": f"Bearer {token}",
        }

    async def _request_page(
        self,
        method: str,
        path: str,
        *,
        token: str,
        body: Mapping[str, object] | None = None,
    ) -> tuple[JsonValue, str | None]:
        url = path if path.startswith(("http://", "https://")) else f"{self.api_url}{path}"
        async with self._http(tool=TOOL) as client:
            response = await client.request(method, url, headers=self._headers(token), json=body)
        if response.status_code >= 400:
            self._error(response, url)
        nxt = next_link(response, url)
        next_url: str | None = (
            f"{nxt[0]}?{httpx.QueryParams(nxt[1])}"
            if nxt is not None and nxt[1]
            else (nxt[0] if nxt is not None else None)
        )
        if not response.content:
            return None, next_url
        try:
            return _JSON.validate_json(response.text), next_url
        except ValueError as e:
            raise PluginError(f"GitHub answered {url} with something that is not JSON") from e

    async def _request(
        self,
        method: str,
        path: str,
        *,
        token: str,
        body: Mapping[str, object] | None = None,
    ) -> JsonValue:
        value, _ = await self._request_page(method, path, token=token, body=body)
        return value

    async def _pages(self, path: str, *, token: str) -> AsyncIterator[JsonValue]:
        """Every page of a GET, following GitHub's Link header; `next_link` refuses another host."""
        url: str | None = path
        while url is not None:
            if url.startswith(self.api_url):
                value, nxt = await self._request_page("GET", url[len(self.api_url) :], token=token)
            else:
                value, nxt = await self._request_page("GET", url, token=token)
            yield value
            url = nxt

    async def _paged(self, path: str, *, token: str) -> list[JsonObject]:
        """All pages of a GET list, following GitHub's Link header."""
        out: list[JsonObject] = []
        async for value in self._pages(path, token=token):
            out.extend(_LIST.validate_python(value or []))
        return out

    async def _all_installations(self, jwt: str) -> list[JsonObject]:
        return await self._paged("/app/installations?per_page=100", token=jwt)

    async def _all_repositories(self, token: str) -> list[JsonObject]:
        out: list[JsonObject] = []
        async for value in self._pages("/installation/repositories?per_page=100", token=token):
            page = _OBJECT.validate_python(value or {})
            found = page.get("repositories")
            if isinstance(found, list):
                out.extend(_LIST.validate_python(found))
        return out

    def _error(self, response: httpx.Response, url: str) -> None:
        status = response.status_code
        try:
            message = str(response.json().get("message", ""))
        except ValueError:
            message = ""
        message = message or f"GitHub answered {status} for {url}"
        if status == 401:
            raise ReauthRequired(f"GitHub refused the app's credentials ({message})")
        if status == 403 and "suspend" in message.lower():
            raise ReauthRequired(f"The GitHub App installation is suspended ({message})")
        if status == 422 or status == 404:
            raise NotAllowed(f"GitHub refused this repository for the app ({message})")
        if status == 403:
            raise NotAllowed(f"GitHub refused the app's request ({message})")
        raise PluginError(message)

    async def installations(self) -> GitHubInstallations:
        """The app's installations and each one's repositories (GET /app/installations)."""
        jwt = _jwt(self.credentials, self._clock.now())
        found = await self._all_installations(jwt)
        result: list[GitHubInstallation] = []
        for item in found:
            installation_id = int(str(item["id"]))
            account_info = _OBJECT.validate_python(item.get("account") or {})
            account = str(account_info.get("login") or "")
            suspended = bool(item.get("suspended_at"))
            repos: list[str] = []
            if not suspended:
                token = await self.token(installation_id, None, {"metadata": "read"})
                listed_repos = await self._all_repositories(token.get_secret_value())
                repos = [str(repo["full_name"]) for repo in listed_repos]
            result.append(
                GitHubInstallation(
                    id=installation_id,
                    account=account,
                    repos=repos,
                    suspended=suspended,
                )
            )
        return GitHubInstallations(installations=result)

    async def _installation_for(self, repo: str) -> int:
        if repo in self._installations:
            return self._installations[repo]
        jwt = _jwt(self.credentials, self._clock.now())
        owner, _, name = repo_name(repo).partition("/")
        answer = _OBJECT.validate_python(
            await self._request("GET", f"/repos/{owner}/{name}/installation", token=jwt)
        )
        installation_id = int(str(answer["id"]))
        self._installations[repo] = installation_id
        return installation_id

    async def token(
        self,
        installation_id: int | None,
        repo: str | None,
        permissions: Mapping[str, str] | None = None,
    ) -> SecretStr:
        """An installation access token for `repo` (None: all repositories) with `permissions`."""
        wanted = tuple(sorted((permissions or {"metadata": "read"}).items()))
        if installation_id is None:
            if repo is None:
                raise ConfigError("An installation token needs an installation or a repository")
            installation_id = await self._installation_for(repo)
        key = (installation_id, repo or "", wanted)
        now = self._clock.now()
        cached = self._cache.get(key)
        if cached is not None and cached[1] - now > timedelta(minutes=5):
            return cached[0]
        async with self._lock:
            cached = self._cache.get(key)
            if cached is not None and cached[1] - self._clock.now() > timedelta(minutes=5):
                return cached[0]
            jwt = _jwt(self.credentials, self._clock.now())
            body: dict[str, object] = {"permissions": dict(wanted)}
            if repo is not None:
                body["repositories"] = [repo_name(repo).split("/")[1]]
            try:
                answer = _OBJECT.validate_python(
                    await self._request(
                        "POST",
                        f"/app/installations/{installation_id}/access_tokens",
                        token=jwt,
                        body=body,
                    )
                )
            except ReauthRequired, NotAllowed:
                if repo is None:
                    raise
                self._installations.pop(repo, None)
                self.invalidate(installation_id, repo)
                fresh = await self._installation_for(repo)
                if fresh == installation_id:
                    raise
                installation_id = fresh
                answer = _OBJECT.validate_python(
                    await self._request(
                        "POST",
                        f"/app/installations/{installation_id}/access_tokens",
                        token=jwt,
                        body=body,
                    )
                )
            self.issued += 1
            token = SecretStr(str(answer["token"]))
            expires = datetime.fromisoformat(str(answer["expires_at"]).replace("Z", "+00:00"))
            self._cache[key] = (token, expires)
            return token

    def invalidate(self, installation_id: int, repo: str | None) -> None:
        """Forget the cached tokens for one installation and repository (after a 401)."""
        for key in list(self._cache):
            if key[0] == installation_id and key[1] == (repo or ""):
                del self._cache[key]

    def invalidate_repo(self, repo: str) -> None:
        """Forget every cached token for `repo` (after a 401)."""
        for key in list(self._cache):
            if key[1] == repo:
                del self._cache[key]
        self._installations.pop(repo, None)

    async def _installation_for(self, repo: str) -> int:
        if repo in self._installations:
            return self._installations[repo]
        jwt = _jwt(self.credentials, self._clock.now())
        owner, _, name = repo_name(repo).partition("/")
        answer = _OBJECT.validate_python(
            await self._request("GET", f"/repos/{owner}/{name}/installation", token=jwt)
        )
        installation_id = int(str(answer["id"]))
        self._installations[repo] = installation_id
        return installation_id

    async def token(
        self,
        installation_id: int | None,
        repo: str | None,
        permissions: Mapping[str, str] | None = None,
    ) -> SecretStr:
        """An installation access token for `repo` (None: all repositories) with `permissions`."""
        wanted = tuple(sorted((permissions or {"metadata": "read"}).items()))
        if installation_id is None:
            if repo is None:
                raise ConfigError("An installation token needs an installation or a repository")
            installation_id = await self._installation_for(repo)
        key = (installation_id, repo or "", wanted)
        now = self._clock.now()
        cached = self._cache.get(key)
        if cached is not None and cached[1] - now > timedelta(minutes=5):
            return cached[0]
        async with self._lock:
            cached = self._cache.get(key)
            if cached is not None and cached[1] - self._clock.now() > timedelta(minutes=5):
                return cached[0]
            jwt = _jwt(self.credentials, self._clock.now())
            body: dict[str, object] = {"permissions": dict(wanted)}
            if repo is not None:
                body["repositories"] = [repo_name(repo).split("/")[1]]
            try:
                answer = _OBJECT.validate_python(
                    await self._request(
                        "POST",
                        f"/app/installations/{installation_id}/access_tokens",
                        token=jwt,
                        body=body,
                    )
                )
            except ReauthRequired, NotAllowed:
                if repo is None:
                    raise
                self._installations.pop(repo, None)
                self.invalidate(installation_id, repo)
                fresh = await self._installation_for(repo)
                if fresh == installation_id:
                    raise
                installation_id = fresh
                answer = _OBJECT.validate_python(
                    await self._request(
                        "POST",
                        f"/app/installations/{installation_id}/access_tokens",
                        token=jwt,
                        body=body,
                    )
                )
            self.issued += 1
            token = SecretStr(str(answer["token"]))
            expires = datetime.fromisoformat(str(answer["expires_at"]).replace("Z", "+00:00"))
            self._cache[key] = (token, expires)
            return token

    def invalidate(self, installation_id: int, repo: str | None) -> None:
        """Forget the cached tokens for one installation and repository (after a 401)."""
        for key in list(self._cache):
            if key[0] == installation_id and key[1] == (repo or ""):
                del self._cache[key]

    def invalidate_repo(self, repo: str) -> None:
        """Forget every cached token for `repo` (after a 401)."""
        for key in list(self._cache):
            if key[1] == repo:
                del self._cache[key]
        self._installations.pop(repo, None)

    def clear(self) -> None:
        """Forget every cached token and installation (when the account is forgotten)."""
        self._cache.clear()
        self._installations.clear()


async def convert_manifest(
    http: HttpClientFactory,
    api_url: str,
    code: str,
) -> tuple[GitHubAppCredentials, dict[str, str]]:
    """Exchange a manifest code for the app's credentials (POST /app-manifests/...)."""
    if not code:
        raise ConfigError("GitHub returned no manifest code")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", code):
        raise ConfigError("GitHub returned a manifest code with characters it never has")
    url = f"{api_url.rstrip('/')}/app-manifests/{code}/conversions"
    shown = f"{api_url.rstrip('/')}/app-manifests/<code>/conversions"
    headers = {
        "Accept": ACCEPT,
        "X-GitHub-Api-Version": API_VERSION,
        "User-Agent": user_agent(),
    }
    async with http(tool=TOOL) as client:
        response = await client.post(url, headers=headers)
    if response.status_code >= 400:
        if response.status_code in (404, 410, 422):
            raise NotAllowed(
                "That GitHub App code is expired or was already used",
                hint="Create the app again.",
            )
        raise PluginError(f"GitHub answered {response.status_code} for {shown}")
    try:
        answer = _OBJECT.validate_json(response.text)
    except ValueError as e:
        raise PluginError(f"GitHub answered {shown} with something that is not JSON") from e
    try:
        credentials = GitHubAppCredentials(
            app_id=int(str(answer["id"])),
            client_id=str(answer.get("client_id", "")),
            slug=str(answer["slug"]),
            private_key=SecretStr(str(answer["pem"])),
        )
    except (KeyError, ValueError, TypeError) as e:
        raise PluginError("GitHub's manifest answer is missing the app's id, slug or key") from e
    return credentials, {
        "app_id": str(credentials.app_id),
        "client_id": credentials.client_id,
        "app_slug": credentials.slug,
    }
