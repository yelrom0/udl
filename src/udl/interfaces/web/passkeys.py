"""
------------------
- passkeys.py -
------------------

The passkey routes (32.3): registration options and verification for a signed-in caller, and
sign-in options and verification for a browser. A successful sign-in answers with the same
session cookie `/session` gives; the browser's next request is signed in with it.

These are Starlette routes, not operations: the sign-in routes cannot ask for the key they are
replacing, and the challenge/credential JSON is WebAuthn's own shape, not udl's API schema.
"""

# System Imports
from typing import Final

# Package Imports
from fastapi import FastAPI
from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

# Local Imports
from udl.auth.passkeys import Passkeys
from udl.config import Settings
from udl.db.models import JsonObject
from udl.errors import NotAllowed
from udl.interfaces.security import no_tokens
from udl.interfaces.web.sessions import (
    browser_label,
    check_write_origin,
    client_of,
    require_confirmed,
    set_person_session_cookie,
)
from udl.people.records import PasskeyCredential, User, UserHandle
from udl.people.sessions import PersonSessions

_NO_STORE: Final = {"Cache-Control": "no-store"}


class RegisterOptionsRequest(BaseModel):
    """A signed-in caller asking to register a passkey for a user."""

    user: UserHandle


class RegisterVerifyRequest(BaseModel):
    """A registration response for `user`, with the passkey's display name."""

    user: UserHandle
    credential: JsonObject
    name: str = Field(default="Passkey", min_length=1, max_length=100)


class SignInOptionsRequest(BaseModel):
    """A sign-in's options request; a user offers only their own passkeys."""

    user: UserHandle | None = None


class SignInVerifyRequest(BaseModel):
    """A browser's WebAuthn assertion."""

    credential: JsonObject


def _bad_request(detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, 400)


def _record_json(record: PasskeyCredential) -> JsonObject:
    return record.model_dump(mode="json")


def add_passkey_routes(app: FastAPI, settings: Settings) -> None:
    """Add the hub's passkey routes to `app` (when this is a hub with workspace services)."""
    services = app.state.workspace_services
    if services is None:
        return
    passkeys = Passkeys(
        services.hub,
        settings,
        clock=app.state.service.clock,
        secrets=lambda: app.state.service.secrets,
    )
    app.state.passkeys = passkeys
    person_sessions: PersonSessions | None = getattr(app.state, "person_sessions", None)

    async def require_signed_in(request: Request) -> User | None:
        signed_in, _session = await require_confirmed(settings, request, allow_key=True)
        return signed_in

    def ensure_manages(signed_in: User | None, user: UserHandle) -> None:
        if signed_in is not None and not signed_in.hub_admin and signed_in.handle != user:
            raise NotAllowed(
                "A signed-in user may only manage their own passkeys",
                hint="A hub admin may manage another user's passkeys.",
            )

    async def register_options(request: Request) -> Response:
        signed_in = await require_signed_in(request)
        try:
            body = RegisterOptionsRequest.model_validate_json(await request.body())
        except ValueError:
            return _bad_request('Passkey registration options are {"user": "handle"}')
        ensure_manages(signed_in, body.user)
        options = await passkeys.registration_options(body.user)
        return JSONResponse(options, headers=_NO_STORE)

    async def register_verify(request: Request) -> Response:
        signed_in = await require_signed_in(request)
        try:
            body = RegisterVerifyRequest.model_validate_json(await request.body())
        except ValueError:
            return _bad_request('A passkey registration is {"user", "credential", "name"}')
        ensure_manages(signed_in, body.user)
        try:
            record = await passkeys.verify_registration(body.user, body.credential, name=body.name)
        except ValueError as error:
            return _bad_request(str(error))
        return JSONResponse(_record_json(record), headers=_NO_STORE)

    async def sign_in_options(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        raw = await request.body()
        try:
            body = (
                SignInOptionsRequest.model_validate_json(raw)
                if raw.strip()
                else SignInOptionsRequest()
            )
        except ValueError:
            return _bad_request('Passkey sign-in options are {"user": "handle"} or {}')
        client = client_of(request)
        options = await passkeys.authentication_options(body.user, client=client)
        return JSONResponse(options, headers=_NO_STORE)

    async def sign_in_verify(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = SignInVerifyRequest.model_validate_json(await request.body())
        except ValueError:
            return _bad_request('A passkey sign-in is {"credential": {...}}')
        if person_sessions is None:
            raise NotAllowed("This hub has no people sessions")
        record = await passkeys.verify_authentication(body.credential)
        found = await services.hub.get_record(User, record.user_id)
        if found is None:
            raise NotAllowed("Only an active user can sign in with a passkey")
        token = await person_sessions.sign_in(
            found,
            ip=client_of(request),
            user_agent=browser_label(request.headers.get("user-agent")),
            signed_in_with=f"passkey:{record.credential_id}",
        )
        answer = JSONResponse(_record_json(record), headers=_NO_STORE)
        set_person_session_cookie(answer, token, settings)
        return answer

    for route in (
        Route("/auth/passkeys/register/options", no_tokens(register_options), methods=["POST"]),
        Route("/auth/passkeys/register/verify", no_tokens(register_verify), methods=["POST"]),
        Route("/auth/passkeys/sign-in/options", no_tokens(sign_in_options), methods=["POST"]),
        Route("/auth/passkeys/sign-in/verify", no_tokens(sign_in_verify), methods=["POST"]),
    ):
        app.router.routes.insert(0, route)
