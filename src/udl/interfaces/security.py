"""
---------------
- security.py -
---------------

Who the servers (the API, and the MCP server it serves) answer: when api.api_key is set, only
requests that send it. (What they may ask for, such as an output dir under
api.allowed_output_roots, the operations check: udl.core.paths.)

Since 27.2 there is a second kind of caller: an agent with its own token (udl_agent_…, issued by
`udl orch issue-token`), which authenticate() resolves through a book of udl's agent tokens
(orch's OrchTokens) into a Principal. Who a request is is set in current_principal, beside
current_caller, and udl.core.service holds an agent to its role's operations.
"""

# System Imports
import functools
import hmac
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Final, Protocol, runtime_checkable

# Package Imports
from starlette.requests import Request
from starlette.responses import Response

# Local Imports
from udl.config import Settings
from udl.errors import NotAllowed, Unauthorized
from udl.people.principals import OWNER, Principal

API_KEY_HEADER = "X-API-Key"
"""The header a request sends udl's key in (an agent's token goes in it too, or in a bearer)."""

WORKSPACE_HEADER = "X-UDL-Workspace"
"""The header a request sends the workspace it asks for in, on a hub."""

_WORKSPACE_PATH: Final = re.compile(r"^/w/([^/]+)/mcp/?$")


def workspace_in_path(path: str) -> str | None:
    """The workspace an MCP request path names: `/w/<name>/mcp` names one, `/mcp` is the
    default workspace, and another path names none."""
    found = _WORKSPACE_PATH.match(path)
    if found is not None:
        return found.group(1)
    if path.rstrip("/") == "/mcp":
        return "default"
    return None


def api_key_of(headers: Mapping[str, str]) -> str | None:
    """The API key a request sends: `X-API-Key`, or `Authorization: Bearer …`.

    The bearer form is what a client that can only send one header uses (Codex's
    `bearer_token_env_var`); it is the same key — udl's own or an agent's — so the same rules
    hold, and the header wins when both are sent."""
    # (Both headers case-insensitively: a request's own headers are, and a plain mapping a test
    # passes may spell either as it is written.)
    given = header_value(headers, API_KEY_HEADER)
    if given:
        return given
    scheme, _, token = (header_value(headers, "Authorization") or "").partition(" ")
    if scheme.lower() == "bearer" and token.strip():
        return token.strip()
    return None


def header_value(headers: Mapping[str, str], name: str) -> str | None:
    """A header's value, whatever case it is spelled in (None when it is not there)."""
    given = headers.get(name)
    if given is not None:
        return given
    return next((value for key, value in headers.items() if key.lower() == name.lower()), None)


AGENT_PREFIX: Final = "udl_agent_"
"""What an agent's token starts with, so a key of udl's own is never taken for one."""

CHAT_PREFIX: Final = "udl_chat_"
"""What a chat's own token starts with (27.11): it reaches one chat, and nothing else."""


def is_token_credential(given: str | None) -> bool:
    """Whether `given` is one of udl's own tokens (personal, agent or chat), not a key."""
    if given is None:
        return False
    from udl.people.records import OAUTH_ACCESS_PREFIX, TOKEN_PREFIX

    return given.startswith((TOKEN_PREFIX, OAUTH_ACCESS_PREFIX, AGENT_PREFIX, CHAT_PREFIX))


def token_credential(headers: Mapping[str, str]) -> str | None:
    """The udl token a request sends, if it sends one (ignoring any other scheme)."""
    given = api_key_of(headers)
    return given if is_token_credential(given) else None


def refuse_token_headers(headers: Mapping[str, str]) -> None:
    """Refuse a token on a route that is not an operation or its stream: a token calls
    operations and their streams, nothing else (a web sign-in or account route is a session's)."""
    if token_credential(headers) is not None:
        raise NotAllowed(
            "A token may only call operations and their streams",
            hint="Sign in with your account for the web UI, or use the owner's API key.",
        )


def no_tokens(
    endpoint: Callable[[Request], Awaitable[Response]],
) -> Callable[[Request], Awaitable[Response]]:
    """A Starlette route that refuses token headers before `endpoint` runs."""

    @functools.wraps(endpoint)
    async def guarded(request: Request) -> Response:
        refuse_token_headers(request.headers)
        return await endpoint(request)

    return guarded


@runtime_checkable
class AgentTokens(Protocol):
    """Where a token is looked up: orch's AgentToken records, through its book."""

    async def principal_for(self, token: str, *, touch: bool = True) -> Principal | None:
        """The agent whose token this is, or None when no token of udl's is it. `touch=False`
        only checks: it notes no use."""
        ...


def credentialless_is_owner(settings: Settings) -> bool:
    """Whether a request with no credential would be the owner: only on a standalone udl with no
    `api.api_key` (a hub always needs a credential)."""
    return settings.api.api_key is None and not settings.hub.enabled


async def authenticate(
    settings: Settings,
    given: str | None,
    tokens: AgentTokens | None = None,
    *,
    touch: bool = True,
) -> Principal:
    """Who a request is: the server's owner (its API key, or nothing when it has none), or an
    agent with its own token. `touch=False` only checks: no token use is noted.

    Raises Unauthorized for a key that is not the server's, and for a token udl does not know
    (one it rotated, or never issued)."""
    if given is not None and given.startswith((AGENT_PREFIX, CHAT_PREFIX)):
        if tokens is None:
            raise Unauthorized(
                "That is a token udl issues, and this udl keeps none",
                hint="An owner issues one with `udl orch issue-token <agent>`.",
            )
        found = await tokens.principal_for(given, touch=touch)
        if found is None:
            # (Which kind it was, from its prefix: a person reading it can tell what to do.)
            if given.startswith(CHAT_PREFIX):
                raise Unauthorized(
                    "This udl does not know that chat token",
                    hint="Its chat may have been stopped or deleted: start it again.",
                )
            raise Unauthorized(
                "This udl does not know that agent token",
                hint="It may have been rotated: ask for a new one.",
            )
        return found
    expected = settings.api.api_key
    if expected is None:
        if not credentialless_is_owner(settings):
            raise Unauthorized(
                "This hub needs a credential: sign in, or send a token or API key",
                hint="Sign in at /ui/login, send a personal token or agent token, or the API key.",
            )
        return OWNER
    if given is None or not hmac.compare_digest(
        given.encode(), expected.get_secret_value().encode()
    ):
        raise Unauthorized(
            f"This udl server needs its API key, in the {API_KEY_HEADER} header",
            hint="The key is api.api_key in the server's config.",
        )
    return OWNER
