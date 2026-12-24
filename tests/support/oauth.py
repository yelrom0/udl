"""OAuth sign-in helpers shared by interface tests: a client is registered, approved and its
code exchanged for an access token and a refresh token."""

# System Imports
import base64
import hashlib
import secrets
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

# Package Imports
import httpx
from fastapi import FastAPI

# Local Imports
from support.api import BASE_URL
from udl.db.records import RecordQuery
from udl.interfaces.web.sessions import CSRF_HEADER, SESSION_COOKIE
from udl.people.records import OAuthGrant, User

ORIGIN = BASE_URL


@dataclass(frozen=True)
class OAuthGranted:
    """An OAuth client signed in for a person: its tokens, client and grant."""

    client_id: str
    access_token: str
    refresh_token: str
    grant: OAuthGrant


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
    registered = await client.post(
        "/oauth/register",
        json={
            "client_name": "Test app",
            "redirect_uris": [redirect_uri],
            "token_endpoint_auth_method": "none",
        },
    )
    assert registered.status_code == 201, registered.text
    client_id = str(registered.json()["client_id"])
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    public = str(app.state.settings.hub.public_url or ORIGIN).rstrip("/")
    resource = f"{public}/mcp"
    chosen = scopes or ["read", "write"]
    started = await client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": "abc",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": resource,
            "scope": " ".join(chosen),
        },
        follow_redirects=False,
    )
    assert started.status_code == 302, started.text
    location = started.headers["location"]
    assert location.startswith("/ui/authorize#"), location
    request_id = location.split("#", 1)[1]
    session = await app.state.person_sessions.sign_in(user)
    answered = await client.post(
        f"/auth/oauth/requests/{request_id}",
        json={"allow": True, "workspace": workspace, "scopes": chosen},
        headers={
            "Cookie": f"{SESSION_COOKIE}={session}",
            "Origin": ORIGIN,
            CSRF_HEADER: "1",
        },
    )
    assert answered.status_code == 200, answered.text
    redirect = str(answered.json()["redirect_to"])
    code = str(parse_qs(urlsplit(redirect).query)["code"][0])
    exchanged = await client.post(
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
