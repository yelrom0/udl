"""The hub's OAuth routes (32.9): discovery, dynamic registration, authorize, token, revoke,
device authorization and the device-code page's own endpoints."""

from __future__ import annotations

import html
from datetime import timedelta
from typing import Final
from uuid import UUID

from fastapi import FastAPI
from pydantic import TypeAdapter, ValidationError
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from udl.auth.addresses import address_key
from udl.config import Settings
from udl.errors import DoesNotExist, RateLimited, UDLError, Unauthorized
from udl.interfaces.security import no_tokens
from udl.interfaces.web.sessions import (
    Attempts,
    authenticate,
    client_of,
    tokens_for_request,
)
from udl.people.oauth_server import OAuthClientError, OAuthError, OAuthServer
from udl.people.records import User, UserStatus

_NO_STORE: Final = {"Cache-Control": "no-store"}
_JSON_OBJECT: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])
_STRING_LIST: TypeAdapter[list[str]] = TypeAdapter(list[str])
_DEVICE_LIMIT: Final = 10
_DEVICE_WINDOW: Final = timedelta(minutes=1)


def _oauth_error(error: OAuthError) -> JSONResponse:
    body: dict[str, str] = {"error": error.error}
    if error.description:
        body["error_description"] = error.description
    return JSONResponse(body, error.status, headers=_NO_STORE)


async def _person(request: Request) -> User:
    settings: Settings = request.app.state.settings
    principal = await authenticate(settings, request, tokens=tokens_for_request(request))
    if not principal.is_user or principal.user_id is None:
        raise Unauthorized(
            "Sign in with a hub account",
            hint="Use the hub's sign-in page, or send the API key as the owner.",
        )
    hub = request.app.state.workspace_services.hub
    user = await hub.get_record(User, principal.user_id)
    if user is None or user.status is not UserStatus.ACTIVE:
        raise Unauthorized("This account's session is no longer valid", hint="Sign in again.")
    return user


def add_oauth_routes(app: FastAPI, settings: Settings) -> None:
    """Add the OAuth routes to `app` when this is a hub with a public URL."""
    if (
        not settings.hub.enabled
        or not settings.hub.oauth.enabled
        or settings.hub.public_url is None
    ):
        return
    server: OAuthServer | None = getattr(app.state, "oauth_server", None)
    if server is None:
        return
    device_by_person = Attempts(
        limit=_DEVICE_LIMIT, window=_DEVICE_WINDOW, now=app.state.service.clock.now
    )
    device_by_address = Attempts(
        limit=_DEVICE_LIMIT, window=_DEVICE_WINDOW, now=app.state.service.clock.now
    )
    registration_by_address = Attempts(
        limit=20, window=timedelta(minutes=1), now=app.state.service.clock.now
    )
    authorize_by_address = Attempts(
        limit=30, window=timedelta(minutes=1), now=app.state.service.clock.now
    )
    device_start_by_address = Attempts(
        limit=30, window=timedelta(minutes=1), now=app.state.service.clock.now
    )

    async def protected_resource(request: Request) -> Response:
        path = request.path_params.get("rest", "")
        clean = path.strip("/")
        if clean == "mcp":
            workspace = None
        elif clean.startswith("w/") and clean.endswith("/mcp"):
            workspace = clean[2:-4]
            if not workspace or "/" in workspace:
                return JSONResponse({"detail": "Not Found"}, 404)
        else:
            return JSONResponse({"detail": "Not Found"}, 404)
        return JSONResponse(server.protected_resource_metadata(workspace), headers=_NO_STORE)

    async def authorization_server(_request: Request) -> Response:
        return JSONResponse(server.authorization_server_metadata(), headers=_NO_STORE)

    async def register(request: Request) -> Response:
        address = address_key(client_of(request))
        if not registration_by_address.allowed(address):
            raise RateLimited("Too many registrations: try again in a minute")
        registration_by_address.record(address)
        try:
            body = _JSON_OBJECT.validate_json(await request.body())
        except ValidationError:
            return _oauth_error(
                OAuthError("invalid_client_metadata", "The body must be a JSON object")
            )
        try:
            answer = await server.register_client(body, address=address)
        except OAuthError as error:
            return _oauth_error(error)
        return JSONResponse(answer, 201, headers=_NO_STORE)

    async def authorize(request: Request) -> Response:
        address = address_key(client_of(request))
        if not authorize_by_address.allowed(address):
            raise RateLimited("Too many authorization requests: try again in a minute")
        authorize_by_address.record(address)
        params = {key: str(value) for key, value in request.query_params.items()}
        try:
            start = await server.authorize(params, address=address)
        except OAuthClientError as error:
            return HTMLResponse(
                f"<!doctype html><html><body><p>{html.escape(error.message)}</p></body></html>",
                400,
                headers=_NO_STORE,
            )
        except OAuthError as error:
            return _oauth_error(error)
        return RedirectResponse(start.redirect_url, 302)

    def _request_id(request: Request) -> UUID | None:
        raw = request.path_params.get("request_id", "")
        try:
            return UUID(raw)
        except ValueError:
            return None

    async def page_request(request: Request) -> Response:
        user = await _person(request)
        request_id = _request_id(request)
        if request_id is None:
            return JSONResponse({"detail": "Not Found"}, 404, headers=_NO_STORE)
        try:
            answer = await server.page_request(
                request_id, user, address=address_key(client_of(request))
            )
        except OAuthClientError as error:
            return JSONResponse({"detail": error.message}, 400, headers=_NO_STORE)
        except OAuthError as error:
            return _oauth_error(error)
        except UDLError as error:
            return JSONResponse(error.to_info().model_dump(mode="json"), 404, headers=_NO_STORE)
        return JSONResponse(answer, headers=_NO_STORE)

    async def answer_request(request: Request) -> Response:
        user = await _person(request)
        request_id = _request_id(request)
        if request_id is None:
            return JSONResponse({"detail": "Not Found"}, 404, headers=_NO_STORE)
        try:
            body = _JSON_OBJECT.validate_json(await request.body())
        except ValidationError:
            return JSONResponse({"detail": "The body must be a JSON object"}, 400)
        allow = body.get("allow")
        if not isinstance(allow, bool):
            return JSONResponse({"detail": "allow must be true or false"}, 400)
        workspace = body.get("workspace")
        if workspace is not None and not isinstance(workspace, str):
            return JSONResponse({"detail": "workspace must be a string"}, 400)
        scopes_raw = body.get("scopes")
        scopes: list[str] | None = None
        if scopes_raw is not None:
            try:
                scopes = _STRING_LIST.validate_python(scopes_raw)
            except ValidationError:
                return JSONResponse({"detail": "scopes must be a list of strings"}, 400)
        try:
            answered = await server.answer_request(
                request_id,
                user,
                allow=allow,
                workspace=workspace,
                scopes=scopes,
                address=address_key(client_of(request)),
            )
        except OAuthClientError as error:
            return JSONResponse({"detail": error.message}, 400, headers=_NO_STORE)
        except OAuthError as error:
            return _oauth_error(error)
        except UDLError as error:
            return JSONResponse(error.to_info().model_dump(mode="json"), 400, headers=_NO_STORE)
        return JSONResponse(
            {"redirect_to": answered.redirect_to, "expires_in": answered.expires_in},
            headers=_NO_STORE,
        )

    async def token(request: Request) -> Response:
        form = await request.form()
        data = {key: str(value) for key, value in form.items()}
        grant_type = data.get("grant_type", "")
        try:
            if grant_type == "authorization_code":
                result = await server.exchange_code(
                    code=data.get("code", ""),
                    client_id=data.get("client_id", ""),
                    redirect_uri=data.get("redirect_uri", ""),
                    code_verifier=data.get("code_verifier", ""),
                    resource=data.get("resource"),
                    address=address_key(client_of(request)),
                )
            elif grant_type == "refresh_token":
                result = await server.refresh_grant(
                    refresh_token=data.get("refresh_token", ""),
                    client_id=data.get("client_id", ""),
                    resource=data.get("resource"),
                    address=address_key(client_of(request)),
                )
            elif grant_type == "urn:ietf:params:oauth:grant-type:device_code":
                result = await server.device_token(
                    device_code=data.get("device_code", ""),
                    client_id=data.get("client_id", ""),
                )
            else:
                raise OAuthError("unsupported_grant_type", "Unsupported grant_type")
        except OAuthError as error:
            return _oauth_error(error)
        return JSONResponse(result, headers=_NO_STORE)

    async def revoke(request: Request) -> Response:
        form = await request.form()
        token_value = str(form.get("token", ""))
        await server.revoke(token_value)
        return JSONResponse({}, headers=_NO_STORE)

    async def device_authorization(request: Request) -> Response:
        address = address_key(client_of(request))
        if not device_start_by_address.allowed(address):
            raise RateLimited("Too many device authorization requests: try again in a minute")
        device_start_by_address.record(address)
        form = await request.form()
        try:
            answer = await server.device_authorization(
                client_id=str(form.get("client_id", "")),
                scope=str(form["scope"]) if "scope" in form else None,
                name=str(form["name"]) if "name" in form else None,
                address=address,
            )
        except OAuthError as error:
            return _oauth_error(error)
        return JSONResponse(answer, headers=_NO_STORE)

    def _check_device_attempt(user: User, request: Request) -> tuple[str, str]:
        person_key = str(user.id)
        address = address_key(client_of(request))
        if not device_by_person.allowed(person_key) or not device_by_address.allowed(address):
            raise RateLimited("Too many wrong device codes: try again in a minute")
        return person_key, address

    def _record_device_wrong(keys: tuple[str, str]) -> None:
        device_by_person.record(keys[0])
        device_by_address.record(keys[1])

    async def device_page(request: Request) -> Response:
        user = await _person(request)
        keys = _check_device_attempt(user, request)
        try:
            code = request.query_params.get("user_code", "")
            answer = await server.device_page(code, user)
        except DoesNotExist:
            _record_device_wrong(keys)
            raise
        return JSONResponse(answer, headers=_NO_STORE)

    async def answer_device(request: Request) -> Response:
        user = await _person(request)
        keys = _check_device_attempt(user, request)
        try:
            body = _JSON_OBJECT.validate_json(await request.body())
        except ValidationError:
            return JSONResponse({"detail": "The body must be a JSON object"}, 400)
        allow = body.get("allow")
        if not isinstance(allow, bool):
            return JSONResponse({"detail": "allow must be true or false"}, 400)
        workspace = body.get("workspace")
        if workspace is not None and not isinstance(workspace, str):
            return JSONResponse({"detail": "workspace must be a string"}, 400)
        scopes_raw = body.get("scopes")
        scopes: list[str] | None = None
        if scopes_raw is not None:
            try:
                scopes = _STRING_LIST.validate_python(scopes_raw)
            except ValidationError:
                return JSONResponse({"detail": "scopes must be a list of strings"}, 400)
        try:
            code = request.query_params.get("user_code", "")
            if not code:
                body_code = body.get("user_code")
                code = body_code if isinstance(body_code, str) else ""
            status = await server.answer_device(
                code,
                user,
                allow=allow,
                workspace=workspace,
                scopes=scopes,
            )
        except DoesNotExist:
            _record_device_wrong(keys)
            raise
        except UDLError as error:
            return JSONResponse(error.to_info().model_dump(mode="json"), 400, headers=_NO_STORE)
        return JSONResponse({"status": status}, headers=_NO_STORE)

    routes = [
        Route(
            "/.well-known/oauth-protected-resource", no_tokens(protected_resource), methods=["GET"]
        ),
        Route(
            "/.well-known/oauth-protected-resource/{rest:path}",
            no_tokens(protected_resource),
            methods=["GET"],
        ),
        Route(
            "/.well-known/oauth-authorization-server",
            no_tokens(authorization_server),
            methods=["GET"],
        ),
        Route("/oauth/register", no_tokens(register), methods=["POST"]),
        Route("/oauth/authorize", no_tokens(authorize), methods=["GET"]),
        Route(
            "/auth/oauth/requests/{request_id}",
            no_tokens(page_request),
            methods=["GET"],
        ),
        Route(
            "/auth/oauth/requests/{request_id}",
            no_tokens(answer_request),
            methods=["POST"],
        ),
        Route("/oauth/token", no_tokens(token), methods=["POST"]),
        Route("/oauth/revoke", no_tokens(revoke), methods=["POST"]),
        Route(
            "/oauth/device_authorization",
            no_tokens(device_authorization),
            methods=["POST"],
        ),
        Route("/auth/oauth/device", no_tokens(device_page), methods=["GET"]),
        Route("/auth/oauth/device", no_tokens(answer_device), methods=["POST"]),
    ]
    for route in routes:
        app.router.routes.insert(0, route)
