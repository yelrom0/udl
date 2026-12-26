"""
---------------------
- oauth_clients.py -
---------------------

OAuth client sign-in in the interface tests: a client is registered, approved for a person
and its code exchanged for an access token and a refresh token, with the steps the OAuth
flows tests also use.
"""

# System Imports
import base64
import hashlib
import secrets
from dataclasses import dataclass
from typing import Final
from urllib.parse import parse_qs, urlsplit

# Package Imports
import httpx
from fastapi import FastAPI

# Local Imports
from udl.db.records import RecordQuery
from udl.interfaces.web.sessions import CSRF_HEADER, SESSION_COOKIE
from udl.people.records import OAuthGrant, User

ORIGIN: Final = "http://localhost:8765"


@dataclass(frozen=True)
class OAuthGranted:
    """An OAuth client signed in for a person: its tokens, client and grant."""

    client_id: str
    access_token: str
    refresh_token: str
    grant: OAuthGrant


async def cookie_for(app: FastAPI, user: User) -> dict[str, str]:
    token = await app.state.person_sessions.sign_in(user, signed_in_with="password")

    return {"Cookie": f"{SESSION_COOKIE}={token}"}


def page_headers(cookie: dict[str, str]) -> dict[str, str]:
    return {**cookie, "Origin": ORIGIN, CSRF_HEADER: "1"}


async def register(
    client: httpx.AsyncClient,
    *,
    redirect_uri: str = "http://localhost:12345/callback",
    name: str = "Test app",
) -> str:
    answer = await client.post(
        "/oauth/register",
        json={
            "client_name": name,
            "redirect_uris": [redirect_uri],
            "token_endpoint_auth_method": "none",
        },
    )
    assert answer.status_code == 201, answer.text
    return str(answer.json()["client_id"])


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    return verifier, challenge


async def authorize(
    client: httpx.AsyncClient,
    *,
    client_id: str,
    resource: str = f"{ORIGIN}/w/acme/mcp",
    redirect_uri: str = "http://localhost:12345/callback",
    scope: str = "read write",
    verifier: str,
    challenge: str,
    method: str = "S256",
    response_type: str = "code",
    state: str = "abc",
) -> httpx.Response:
    return await client.get(
        "/oauth/authorize",
        params={
            "response_type": response_type,
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": method,
            "resource": resource,
            "scope": scope,
        },
        follow_redirects=False,
    )


async def approve(
    client: httpx.AsyncClient,
    app: FastAPI,
    user: User,
    *,
    request_id: str,
    workspace: str = "acme",
    scopes: list[str] | None = None,
    allow: bool = True,
) -> httpx.Response:
    cookie = await cookie_for(app, user)
    return await client.post(
        f"/auth/oauth/requests/{request_id}",
        json={"allow": allow, "workspace": workspace, "scopes": scopes or ["read", "write"]},
        headers=page_headers(cookie),
    )


async def issue_code(
    client: httpx.AsyncClient,
    app: FastAPI,
    user: User,
    *,
    client_id: str,
    verifier: str,
    challenge: str,
    resource: str = f"{ORIGIN}/w/acme/mcp",
    redirect_uri: str = "http://localhost:12345/callback",
    scope: str = "read write",
    workspace: str = "acme",
    allowed_scopes: list[str] | None = None,
) -> tuple[str, str]:
    start = await authorize(
        client,
        client_id=client_id,
        resource=resource,
        redirect_uri=redirect_uri,
        scope=scope,
        verifier=verifier,
        challenge=challenge,
    )
    assert start.status_code == 302, start.text
    location = start.headers["location"]
    if not location.startswith("/ui/authorize#"):
        return "", location
    request_id = location.split("#", 1)[1]
    answered = await approve(
        client, app, user, request_id=request_id, workspace=workspace, scopes=allowed_scopes
    )
    assert answered.status_code == 200, answered.text
    redirect = str(answered.json()["redirect_to"])
    query = parse_qs(urlsplit(redirect).query)
    return str(query["code"][0]), redirect


async def exchange(
    client: httpx.AsyncClient,
    *,
    code: str,
    client_id: str,
    verifier: str,
    resource: str = f"{ORIGIN}/w/acme/mcp",
    redirect_uri: str = "http://localhost:12345/callback",
) -> httpx.Response:
    return await client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
            "resource": resource,
        },
    )


async def sign_in_client(
    client: httpx.AsyncClient,
    app: FastAPI,
    user: User,
    *,
    workspace: str = "default",
    scopes: list[str] | None = None,
) -> OAuthGranted:
    """Register a client, approve it for `user` in `workspace`, and exchange the code."""
    redirect_uri = "http://localhost:12345/callback"
    client_id = await register(client, redirect_uri=redirect_uri)
    verifier, challenge = pkce()
    public = str(app.state.settings.hub.public_url or ORIGIN).rstrip("/")
    resource = f"{public}/mcp"
    chosen = scopes or ["read", "write"]
    code, _redirect = await issue_code(
        client,
        app,
        user,
        client_id=client_id,
        verifier=verifier,
        challenge=challenge,
        resource=resource,
        redirect_uri=redirect_uri,
        scope=" ".join(chosen),
        workspace=workspace,
        allowed_scopes=chosen,
    )
    exchanged = await exchange(
        client,
        code=code,
        client_id=client_id,
        verifier=verifier,
        resource=resource,
        redirect_uri=redirect_uri,
    )
    assert exchanged.status_code == 200, exchanged.text
    body = exchanged.json()
    hub = app.state.workspace_services.hub
    grants = await hub.list_records(OAuthGrant, RecordQuery(where={"client_id": client_id}))
    return OAuthGranted(
        client_id=client_id,
        access_token=str(body["access_token"]),
        refresh_token=str(body["refresh_token"]),
        grant=grants[-1],
    )
