"""
-----------
- people.py -
-----------

People's web sign-in and account routes (32.4): password + TOTP (or a recovery code) sign-in,
invitation acceptance, the account's password, second factor, sessions, personal tokens and
passkeys. They are hub-only Starlette routes (the sign-in routes cannot need the API key), and
a signed-in person who is not a hub admin may reach only these (closed by default).
"""

# System Imports
import hashlib
from datetime import datetime
from typing import Final
from uuid import UUID

# Package Imports
from fastapi import FastAPI
from pydantic import AwareDatetime, BaseModel, Field, SecretStr
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

# Local Imports
from udl.auth.passkeys import Passkeys
from udl.auth.passwords import hash_password, verify_password
from udl.auth.recovery import generate_recovery_codes, hash_recovery_code
from udl.auth.totp import generate_secret
from udl.clock import Clock
from udl.config import Settings
from udl.db.manager import DBManager
from udl.db.models import JsonObject
from udl.db.records import RecordQuery
from udl.errors import (
    ConfigError,
    DoesNotExist,
    NotAllowed,
    RateLimited,
    SecretStoreError,
    Unauthorized,
)
from udl.hub.records import WorkspaceName
from udl.interfaces.web.sessions import (
    authenticate,
    browser_label,
    check_write_origin,
    renew_session_cookie,
    set_person_session_cookie,
)
from udl.people.credentials import consume_recovery_code, consume_totp
from udl.people.lockout import Lockout
from udl.people.records import (
    AccessToken,
    Invite,
    Membership,
    PasskeyCredential,
    PasswordCredential,
    PersonSession,
    TokenScope,
    TotpCredential,
    User,
    UserHandle,
    UserStatus,
)
from udl.people.sessions import PersonSessions
from udl.people.tokens import AccessTokens
from udl.plugins.secrets.base import SecretRef

_NO_STORE: Final = {"Cache-Control": "no-store"}
_DUMMY_HASH: Final = hash_password("not-a-real-password")
"""A valid argon2id hash an unknown name is checked against, so it costs the same work."""

BAD_SIGN_IN: Final = "That handle or email, password, or second-factor code is not right"
BAD_SIGN_IN_HINT: Final = "Check your details, or use a recovery code if you lost your device."
BAD_INVITE: Final = "This invitation is not valid or has expired"
BAD_INVITE_HINT: Final = "Ask a hub admin for a new invitation."


class SignInBody(BaseModel):
    """A person signing in with their handle or email, password and second factor."""

    user: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=1024)
    code: str | None = Field(default=None, max_length=64)


class InviteTokenBody(BaseModel):
    """An invitation's secret token, sent in the body (never in the URL)."""

    token: str = Field(min_length=1, max_length=256)


class InvitePasswordBody(InviteTokenBody):
    """Accepting an invitation with a password and a new second factor."""

    handle: str = Field(min_length=1, max_length=64)
    display_name: str = Field(default="", max_length=100)
    password: str = Field(min_length=8, max_length=1024)


class InvitePasskeyOptionsBody(InviteTokenBody):
    """Starting a passkey acceptance of an invitation."""

    handle: str = Field(min_length=1, max_length=64)
    display_name: str = Field(default="", max_length=100)


class InvitePasskeyVerifyBody(BaseModel):
    """Finishing a passkey acceptance of an invitation."""

    user: UserHandle
    credential: JsonObject
    name: str = Field(default="Passkey", max_length=80)


class PasswordChangeBody(BaseModel):
    """Changing a signed-in person's password."""

    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=8, max_length=1024)


class PasswordBody(BaseModel):
    """A password confirmation for a sensitive account change."""

    password: str = Field(min_length=1, max_length=1024)


class CodeBody(BaseModel):
    """A TOTP or recovery code."""

    code: str = Field(min_length=1, max_length=64)


class TotpSetupBody(BaseModel):
    """Replacing a confirmed second factor asks for its current code."""

    code: str | None = Field(default=None, max_length=64)


class TokenCreateBody(BaseModel):
    """A new personal access token."""

    name: str = Field(min_length=1, max_length=100)
    scopes: list[TokenScope] = Field(default_factory=lambda: ["read"])
    workspaces: list[WorkspaceName] | None = None
    expires_at: AwareDatetime | None = None


def _bad_body(detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, 400, headers=_NO_STORE)


def _invite_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _session_json(record: PersonSession, current_id: UUID) -> JsonObject:
    return {
        "id": str(record.id),
        "ip": record.ip,
        "user_agent": record.user_agent,
        "created_at": record.created_at.isoformat(),
        "last_seen_at": record.last_seen_at.isoformat(),
        "expires_at": record.expires_at.isoformat(),
        "current": record.id == current_id,
    }


def _passkey_json(record: PasskeyCredential) -> JsonObject:
    return {
        "id": str(record.id),
        "credential_id": record.credential_id,
        "name": record.name,
        "transports": list(record.transports),
        "rp_id": record.rp_id,
        "sign_count": record.sign_count,
        "created_at": record.created_at.isoformat(),
        "last_used_at": record.last_used_at.isoformat() if record.last_used_at else None,
    }


def _token_json(record: AccessToken) -> JsonObject:
    return {
        "id": str(record.id),
        "name": record.name,
        "prefix": record.prefix,
        "scopes": list(record.scopes),
        "workspaces": list(record.workspaces) if record.workspaces is not None else None,
        "created_at": record.created_at.isoformat(),
        "expires_at": record.expires_at.isoformat(),
        "last_used_at": record.last_used_at.isoformat() if record.last_used_at else None,
    }


def add_people_routes(app: FastAPI, settings: Settings) -> None:
    """Add the hub's people sign-in and account routes to `app`."""
    services = app.state.workspace_services
    if services is None:
        return
    hub: DBManager = services.hub
    clock: Clock = app.state.service.clock
    lockout = Lockout(settings.hub.auth, clock)
    app.state.lockout = lockout

    def person_sessions() -> PersonSessions:
        store: PersonSessions | None = getattr(app.state, "person_sessions", None)
        if store is None:
            raise NotAllowed("This hub has no people sessions")
        return store

    def passkeys() -> Passkeys:
        found: Passkeys | None = getattr(app.state, "passkeys", None)
        if found is None:
            raise NotAllowed("This hub has no passkeys")
        return found

    def answer(request: Request, data: object, status: int = 200) -> Response:
        response = JSONResponse(data, status_code=status, headers=_NO_STORE)
        renew_session_cookie(request, response, settings)
        return response

    async def current_person(request: Request) -> tuple[User, PersonSession]:
        service = request.app.state.service
        from udl.plugins.apps.orch.tokens import tokens_for

        principal = await authenticate(settings, request, tokens=tokens_for(service))
        if not principal.is_user or principal.user_id is None:
            raise Unauthorized(
                "Sign in with a hub account",
                hint="Use the hub's sign-in page, or send the API key as the owner.",
            )
        user = await hub.get_record(User, principal.user_id)
        session: PersonSession | None = getattr(request.state, "person_session", None)
        if user is None or user.status is not UserStatus.ACTIVE or session is None:
            raise Unauthorized(
                "This account's session is no longer valid",
                hint="Sign in again.",
            )
        return user, session

    async def password_credential(user: User) -> PasswordCredential | None:
        found = await hub.list_records(
            PasswordCredential,
            RecordQuery(where={"user": user.handle, "user_id": user.id}, limit=1),
        )
        return found[0] if found else None

    async def totp_credential(user: User) -> TotpCredential | None:
        found = await hub.list_records(
            TotpCredential,
            RecordQuery(where={"user": user.handle, "user_id": user.id}, limit=1),
        )
        return found[0] if found else None

    async def user_tokens(user: User) -> list[AccessToken]:
        tokens = await AccessTokens(hub, clock=clock).list(user.handle)
        return [token for token in tokens if token.user_id == user.id]

    async def lookup_user(identifier: str) -> User | None:
        wanted = identifier.strip().lower()
        if not wanted:
            return None
        if "@" in wanted:
            found = await hub.list_records(User, RecordQuery(where={"email": wanted}, limit=1))
        else:
            found = await hub.list_records(User, RecordQuery(where={"handle": wanted}, limit=1))
        return found[0] if found else None

    async def live_invite(token: str) -> Invite:
        found = await hub.list_records(
            Invite, RecordQuery(where={"token_hash": _invite_hash(token)}, limit=1)
        )
        if not found:
            raise DoesNotExist(BAD_INVITE, hint=BAD_INVITE_HINT)
        invite = found[0]
        if invite.used_by is not None or invite.expires_at <= clock.now():
            raise DoesNotExist(BAD_INVITE, hint=BAD_INVITE_HINT)
        return invite

    async def claim_invite(invite: Invite, handle: str, display_name: str) -> User:
        candidate = User(
            handle=handle,
            display_name=display_name,
            email=invite.email,
            status=UserStatus.ACTIVE,
            default_workspace=invite.workspace,
        )
        existing_handle = await hub.list_records(
            User, RecordQuery(where={"handle": candidate.handle}, limit=1)
        )
        if existing_handle:
            raise NotAllowed("That handle is already taken", hint="Choose another handle.")
        existing_email = await hub.list_records(
            User, RecordQuery(where={"email": invite.email}, limit=1)
        )
        if existing_email:
            raise NotAllowed(
                "An account with that email already exists",
                hint="Ask a hub admin to add you to the workspace instead.",
            )
        claimed = invite.model_copy(update={"used_by": candidate.handle})
        if not await hub.swap_record(invite, claimed):
            raise NotAllowed("This invitation has already been used", hint=BAD_INVITE_HINT)
        created_user: User | None = None
        created_membership: Membership | None = None
        try:
            created_user = await hub.upsert_record(candidate)
            created_membership = await hub.upsert_record(
                Membership(
                    user=candidate.handle,
                    workspace=invite.workspace,
                    role=invite.role,
                )
            )
        except Exception:
            if created_membership is not None:
                await hub.delete_record(Membership, created_membership.id)
            if created_user is not None:
                await hub.delete_record(User, created_user.id)
            await hub.swap_record(claimed, invite)
            raise
        return created_user

    async def setup_totp(user: User) -> tuple[str, list[str]]:
        secret = generate_secret()
        ref = SecretRef.of("hub", "auth", user.handle, "totp")
        await app.state.service.secrets.set(ref, SecretStr(secret))
        codes = generate_recovery_codes()
        existing = await totp_credential(user)
        hashes = [hash_recovery_code(code) for code in codes]
        if existing is None:
            await hub.upsert_record(
                TotpCredential(
                    user=user.handle,
                    user_id=user.id,
                    secret=ref,
                    confirmed=False,
                    recovery_hashes=hashes,
                )
            )
        else:
            await hub.upsert_record(
                existing.model_copy(
                    update={
                        "secret": ref,
                        "confirmed": False,
                        "last_step": None,
                        "recovery_hashes": hashes,
                    }
                )
            )
        return secret, codes

    async def check_totp(
        credential: TotpCredential, code: str, *, at: datetime | None = None
    ) -> bool:
        if not code.strip():
            return False
        try:
            stored = await app.state.service.secrets.get(credential.secret)
        except SecretStoreError, ConfigError:
            return False
        if stored is None:
            return False
        updated = await consume_totp(
            hub,
            credential,
            stored.get_secret_value(),
            code,
            at=at if at is not None else clock.now(),
        )
        return updated is not None

    async def check_totp_or_recovery(
        credential: TotpCredential, code: str, *, at: datetime | None = None
    ) -> bool:
        if await check_totp(credential, code, at=at):
            return True
        return await consume_recovery_code(hub, credential, code) is not None

    async def sign_in(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = SignInBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A sign-in is {"user", "password", "code"}')
        client = request.client.host if request.client else "unknown"
        identifier = body.user.strip().lower()
        if lockout.is_locked(identifier, client):
            raise RateLimited(
                "Too many sign-in attempts: try again later",
                hint="Wait for the lock to end before trying again.",
            )
        user = await lookup_user(identifier)
        lockout_key = user.handle if user is not None else identifier
        if lockout_key != identifier and lockout.is_locked(lockout_key, client):
            raise RateLimited(
                "Too many sign-in attempts: try again later",
                hint="Wait for the lock to end before trying again.",
            )
        credential = await password_credential(user) if user is not None else None
        stored_hash = credential.hash if credential is not None else _DUMMY_HASH
        checked = verify_password(body.password, stored_hash)
        if (
            user is None
            or user.status is not UserStatus.ACTIVE
            or credential is None
            or not checked.matches
        ):
            lockout.fail(lockout_key, client, known=user is not None)
            raise Unauthorized(BAD_SIGN_IN, hint=BAD_SIGN_IN_HINT)
        if checked.rehashed is not None:
            await hub.swap_record(
                credential,
                credential.model_copy(update={"hash": checked.rehashed}),
            )
        totp = await totp_credential(user)
        if totp is None or not await check_totp_or_recovery(totp, body.code or ""):
            lockout.fail(lockout_key, client, known=True)
            raise Unauthorized(BAD_SIGN_IN, hint=BAD_SIGN_IN_HINT)
        lockout.succeeded(lockout_key, client)
        token = await person_sessions().sign_in(
            user,
            ip=client,
            user_agent=browser_label(request.headers.get("user-agent")),
        )
        response = JSONResponse({"user": user.handle}, headers=_NO_STORE)
        set_person_session_cookie(response, token, settings)
        return response

    async def invite_lookup(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = InviteTokenBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('An invitation lookup is {"token"}')
        invite = await live_invite(body.token)
        return JSONResponse(
            {
                "workspace": invite.workspace,
                "role": str(invite.role),
                "email": invite.email,
                "expires_at": invite.expires_at.isoformat(),
            },
            headers=_NO_STORE,
        )

    async def invite_accept_password(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = InvitePasswordBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('An invitation acceptance is {"token", "handle", "password"}')
        invite = await live_invite(body.token)
        try:
            user = await claim_invite(invite, body.handle, body.display_name)
        except ValueError as error:
            return _bad_body(str(error))
        await hub.upsert_record(
            PasswordCredential(user=user.handle, user_id=user.id, hash=hash_password(body.password))
        )
        secret, codes = await setup_totp(user)
        return JSONResponse(
            {
                "user": user.handle,
                "workspace": invite.workspace,
                "role": str(invite.role),
                "totp_secret": secret,
                "recovery_codes": codes,
            },
            headers=_NO_STORE,
        )

    async def invite_passkey_options(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = InvitePasskeyOptionsBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('Passkey invitation options are {"token", "handle"}')
        invite = await live_invite(body.token)
        try:
            user = await claim_invite(invite, body.handle, body.display_name)
        except ValueError as error:
            return _bad_body(str(error))
        options = await passkeys().registration_options(user.handle)
        return JSONResponse({"user": user.handle, "options": options}, headers=_NO_STORE)

    async def invite_passkey_verify(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = InvitePasskeyVerifyBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A passkey invitation finish is {"user", "credential", "name"}')
        await passkeys().verify_registration(body.user, body.credential, name=body.name)
        found = await hub.list_records(User, RecordQuery(where={"handle": body.user}, limit=1))
        if not found or found[0].status is not UserStatus.ACTIVE:
            raise NotAllowed("Only an active user can sign in with a passkey")
        user = found[0]
        token = await person_sessions().sign_in(
            user,
            ip=request.client.host if request.client else "unknown",
            user_agent=browser_label(request.headers.get("user-agent")),
        )
        response = JSONResponse(
            {"user": user.handle, "workspace": user.default_workspace},
            headers=_NO_STORE,
        )
        set_person_session_cookie(response, token, settings)
        return response

    async def account(request: Request) -> Response:
        user, session = await current_person(request)
        memberships = await hub.list_records(Membership, RecordQuery(where={"user": user.handle}))
        credentials = await passkeys().for_user(user.handle, user_id=user.id)
        totp = await totp_credential(user)
        sessions = await person_sessions().for_user(user.id)
        tokens = await user_tokens(user)
        return answer(
            request,
            {
                "user": {
                    "handle": user.handle,
                    "display_name": user.display_name,
                    "email": user.email,
                    "status": str(user.status),
                    "hub_admin": user.hub_admin,
                    "default_workspace": user.default_workspace,
                },
                "memberships": [item.model_dump(mode="json") for item in memberships],
                "passkeys": [_passkey_json(item) for item in credentials],
                "totp": {
                    "configured": totp is not None,
                    "confirmed": bool(totp and totp.confirmed),
                },
                "sessions": [_session_json(item, session.id) for item in sessions],
                "tokens": [_token_json(item) for item in tokens],
            },
        )

    async def change_password(request: Request) -> Response:
        user, session = await current_person(request)
        try:
            body = PasswordChangeBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A password change is {"current_password", "new_password"}')
        credential = await password_credential(user)
        if credential is None:
            raise DoesNotExist(
                "This account has no password",
                hint="Sign in with your passkey, or ask a hub admin to reset it.",
            )
        if not verify_password(body.current_password, credential.hash).matches:
            raise Unauthorized(
                "The current password is wrong",
                hint="Enter your current password to change it.",
            )
        new_hash = hash_password(body.new_password)
        updated = credential.model_copy(update={"hash": new_hash})
        if not await hub.swap_record(credential, updated):
            current = await password_credential(user)
            if current is None:
                raise DoesNotExist(
                    "This account has no password",
                    hint="Sign in with your passkey, or ask a hub admin to reset it.",
                )
            updated = current.model_copy(update={"hash": new_hash})
            if not await hub.swap_record(current, updated):
                raise NotAllowed(
                    "The password was changed by another request",
                    hint="Try changing it again.",
                )
        ended = await person_sessions().sign_out_others(user.id, keep=session.id)
        return answer(request, {"changed": True, "ended_sessions": ended})

    async def totp_setup(request: Request) -> Response:
        user, _session = await current_person(request)
        raw = await request.body()
        try:
            body = TotpSetupBody.model_validate_json(raw) if raw.strip() else TotpSetupBody()
        except ValueError:
            return _bad_body('A second-factor setup is {"code"} or {}')
        existing = await totp_credential(user)
        if (
            existing is not None
            and existing.confirmed
            and (body.code is None or not await check_totp_or_recovery(existing, body.code))
        ):
            raise Unauthorized(
                "A current second-factor code is needed to replace it",
                hint="Enter the code from your authenticator app.",
            )
        secret, codes = await setup_totp(user)
        return answer(request, {"secret": secret, "recovery_codes": codes})

    async def totp_confirm(request: Request) -> Response:
        user, _session = await current_person(request)
        try:
            body = CodeBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A second-factor confirmation is {"code"}')
        credential = await totp_credential(user)
        if credential is None:
            raise DoesNotExist("No second factor is set up")
        if not await check_totp(credential, body.code):
            raise Unauthorized(
                "That second-factor code is not valid",
                hint="Check the code and your device's clock, then try again.",
            )
        updated = await totp_credential(user)
        return answer(request, {"confirmed": bool(updated and updated.confirmed)})

    async def list_sessions(request: Request) -> Response:
        user, session = await current_person(request)
        sessions = await person_sessions().for_user(user.id)
        return answer(request, {"sessions": [_session_json(item, session.id) for item in sessions]})

    async def sign_out_others(request: Request) -> Response:
        user, session = await current_person(request)
        ended = await person_sessions().sign_out_others(user.id, keep=session.id)
        return answer(request, {"ended_sessions": ended})

    async def revoke_session(request: Request) -> Response:
        user, _session = await current_person(request)
        try:
            target_id = UUID(request.path_params["session_id"])
        except ValueError as error:
            raise DoesNotExist("No such session") from error
        target = await person_sessions().get(target_id)
        if target is None or target.user_id != user.id:
            raise DoesNotExist("No such session")
        await person_sessions().revoke(target.id)
        return answer(request, {"revoked": True})

    async def list_tokens(request: Request) -> Response:
        user, _session = await current_person(request)
        tokens = await user_tokens(user)
        return answer(request, {"tokens": [_token_json(item) for item in tokens]})

    async def create_token(request: Request) -> Response:
        user, _session = await current_person(request)
        try:
            body = TokenCreateBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A personal token is {"name", "scopes", "workspaces", "expires_at"}')
        if body.workspaces is not None:
            memberships = await hub.list_records(
                Membership, RecordQuery(where={"user": user.handle})
            )
            member_of = {membership.workspace for membership in memberships}
            if any(workspace not in member_of for workspace in body.workspaces):
                raise NotAllowed(
                    "You are not a member of that workspace",
                    hint="Ask a hub admin to add you to the workspace first.",
                )
        issued = await AccessTokens(hub, clock=clock).issue(
            user.handle,
            body.name,
            scopes=body.scopes,
            workspaces=body.workspaces,
            expires_at=body.expires_at,
            allow_long=user.hub_admin,
        )
        return answer(
            request,
            {"token": issued.token, "access_token": _token_json(issued.access_token)},
            status=201,
        )

    async def revoke_token(request: Request) -> Response:
        user, _session = await current_person(request)
        try:
            token_id = UUID(request.path_params["token_id"])
        except ValueError as error:
            raise DoesNotExist("No such personal token") from error
        found = await AccessTokens(hub, clock=clock).get(token_id)
        if found is None or found.user_id != user.id:
            raise DoesNotExist("No such personal token")
        await AccessTokens(hub, clock=clock).revoke(token_id)
        return answer(request, {"revoked": True})

    async def list_passkeys(request: Request) -> Response:
        user, _session = await current_person(request)
        credentials = await passkeys().for_user(user.handle, user_id=user.id)
        return answer(request, {"passkeys": [_passkey_json(item) for item in credentials]})

    async def remove_passkey(request: Request) -> Response:
        user, _session = await current_person(request)
        removed = await passkeys().remove(user.handle, request.path_params["credential_id"])
        if not removed:
            raise DoesNotExist("No such passkey")
        return answer(request, {"removed": True})

    for route in (
        Route("/auth/sign-in", sign_in, methods=["POST"]),
        Route("/auth/invite/lookup", invite_lookup, methods=["POST"]),
        Route("/auth/invite/accept", invite_accept_password, methods=["POST"]),
        Route("/auth/invite/passkey/options", invite_passkey_options, methods=["POST"]),
        Route("/auth/invite/passkey/verify", invite_passkey_verify, methods=["POST"]),
        Route("/auth/account", account, methods=["GET"]),
        Route("/auth/account/password", change_password, methods=["POST"]),
        Route("/auth/account/totp/setup", totp_setup, methods=["POST"]),
        Route("/auth/account/totp/confirm", totp_confirm, methods=["POST"]),
        Route("/auth/account/sessions", list_sessions, methods=["GET"]),
        Route("/auth/account/sessions/sign-out-others", sign_out_others, methods=["POST"]),
        Route("/auth/account/sessions/{session_id}", revoke_session, methods=["DELETE"]),
        Route("/auth/account/tokens", list_tokens, methods=["GET"]),
        Route("/auth/account/tokens", create_token, methods=["POST"]),
        Route("/auth/account/tokens/{token_id}", revoke_token, methods=["DELETE"]),
        Route("/auth/account/passkeys", list_passkeys, methods=["GET"]),
        Route(
            "/auth/account/passkeys/{credential_id}",
            remove_passkey,
            methods=["DELETE"],
        ),
    ):
        app.router.routes.insert(0, route)
