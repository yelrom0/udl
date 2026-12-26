"""
-----------
- people.py -
-----------

People's web sign-in and account routes (32.4): password + TOTP (or a recovery code) sign-in,
invitation acceptance, the account's password, second factor, sessions, personal tokens and
passkeys. They are hub-only Starlette routes (the sign-in routes cannot need the API key).
"""

# System Imports
import asyncio
import contextlib
import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID, uuid4

# Package Imports
from fastapi import FastAPI
from pydantic import AwareDatetime, BaseModel, Field, SecretStr, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

# Local Imports
from udl.audit.writer import audit_device_sign_in, audit_password_added
from udl.auth.passkeys import Passkeys
from udl.auth.passwords import PasswordCheck, hash_password, verify_password
from udl.auth.recovery import generate_recovery_codes, hash_recovery_code
from udl.auth.totp import generate_secret, verify_totp
from udl.clock import Clock
from udl.config import Settings
from udl.db.manager import DBManager
from udl.db.models import JsonObject
from udl.db.records import Record, RecordQuery
from udl.errors import (
    ConfigError,
    DoesNotExist,
    NotAllowed,
    RateLimited,
    SecretStoreError,
    UDLError,
    Unauthorized,
)
from udl.hub.operations import HubOperations
from udl.hub.records import WorkspaceName
from udl.interfaces.security import no_tokens
from udl.interfaces.web.sessions import (
    DEVICE_WAITING_COOKIE,
    authenticate,
    browser_label,
    check_write_origin,
    clear_session_cookie,
    client_of,
    current_workspace_name,
    is_https,
    renew_session_cookie,
    require_confirmed,
    set_person_session_cookie,
    tokens_for_request,
)
from udl.people.access_changes import notify_access_changed
from udl.people.account import (
    issue_token as issue_account_token,
)
from udl.people.account import (
    list_sessions as list_account_sessions,
)
from udl.people.account import (
    list_tokens as list_account_tokens,
)
from udl.people.account import (
    revoke_own_session,
    revoke_own_token,
)
from udl.people.ai_setup import setup_for
from udl.people.credentials import consume_recovery_code, consume_totp
from udl.people.grants import manageable_areas, readable_areas, statements_for
from udl.people.lockout import Lockout
from udl.people.notices import record_access_notice
from udl.people.oauth_server import OAuthServer
from udl.people.permissions import may_connect
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import (
    AccessNoticeKind,
    AccessToken,
    Invite,
    Membership,
    OAuthGrant,
    PasskeyCredential,
    PasswordCredential,
    PersonSession,
    SignInReset,
    TokenScope,
    TotpCredential,
    User,
    UserStatus,
)
from udl.people.sessions import PERSON_SESSION_MAX, PersonSessions
from udl.plugins.secrets.base import SecretRef

_NO_STORE: Final = {"Cache-Control": "no-store"}
log = logging.getLogger(__name__)
_DUMMY_HASH: Final = hash_password("not-a-real-password")
"""A valid argon2id hash an unknown name is checked against, so it costs the same work."""

BAD_SIGN_IN: Final = "That handle or email, password, or second-factor code is not right"
BAD_SIGN_IN_HINT: Final = "Check your details, or use a recovery code if you lost your device."
BAD_CONFIRM_WITH_CODE: Final = "That password or second-factor code is not right"
BAD_CONFIRM_PASSWORD: Final = "That password is not right"  # noqa: S105 - a message, not a secret
BAD_CONFIRM_PASSKEY: Final = "That passkey could not be checked"
BAD_INVITE: Final = "This invitation is not valid or has expired"
BAD_INVITE_HINT: Final = "Ask a hub admin for a new invitation."
BAD_RESET: Final = "This sign-in reset link is not valid or has expired"
BAD_RESET_HINT: Final = "Ask a hub admin for a new link."
BAD_DEVICE_REQUEST: Final = "This sign-in request is not valid or has expired"
BAD_DEVICE_REQUEST_HINT: Final = "Start again on the device that wants to sign in."
BAD_DEVICE_CODE: Final = "That code is not right"
BAD_DEVICE_CODE_HINT: Final = "Check the code shown on the other device and try again."

DEVICE_SIGN_IN_LIFETIME: Final = timedelta(minutes=5)
"""How long a code shown on a browser waiting to be signed in from another device lasts."""
DEVICE_CODE_ALPHABET: Final = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
DEVICE_SIGN_IN_PER_ADDRESS: Final = 5
"""At most this many device sign-in requests may wait from one address at once."""
DEVICE_SIGN_IN_TOTAL: Final = 500
"""At most this many device sign-in requests may wait in all at once."""
DEVICE_REFUSED: Final = "The sign-in was refused on the other device."

INVITE_PENDING_LIFETIME: Final = timedelta(minutes=15)
RESET_PENDING_LIFETIME: Final = timedelta(minutes=15)
"""How long a pending invitation or sign-in reset acceptance (password setup or passkey prompt)
lasts."""

TOTP_REPLACEMENT_LIFETIME: Final = timedelta(minutes=15)
"""How long a pending replacement second factor lasts before it is discarded."""

PASSWORD_ADDITION_LIFETIME: Final = timedelta(minutes=15)
"""How long a pending password addition to a passkey-only account lasts; nothing is stored
until its first TOTP code is right."""


@dataclass
class _PasswordInvitePending:
    """An invitation acceptance waiting for the first TOTP code."""

    user_id: UUID
    secret: str = field(repr=False)
    ref: SecretRef
    recovery_codes: list[str] = field(repr=False)
    recovery_hashes: list[str]
    expires_at: datetime


@dataclass
class _PasskeyInvitePending:
    """An invitation acceptance waiting for the passkey prompt to finish."""

    user_id: UUID
    handle: str
    display_name: str
    expires_at: datetime


@dataclass
class _PasswordResetPending:
    """A sign-in reset waiting for its new password and first TOTP code."""

    user_id: UUID
    secret: str = field(repr=False)
    ref: SecretRef
    recovery_codes: list[str] = field(repr=False)
    recovery_hashes: list[str]
    expires_at: datetime


@dataclass
class _PasskeyResetPending:
    """A sign-in reset waiting for its new passkey prompt to finish."""

    user_id: UUID
    handle: str
    expires_at: datetime


@dataclass
class _TotpReplacement:
    """A new second factor waiting for its first good code; the old one keeps working."""

    ref: SecretRef
    recovery_hashes: list[str]
    expires_at: datetime


@dataclass
class _PasswordAdditionPending:
    """A password and authenticator app being added to an account that has only a passkey,
    waiting for the first TOTP code. Held in memory only: nothing is stored until then."""

    secret: str = field(repr=False)
    ref: SecretRef
    recovery_codes: list[str] = field(repr=False)
    recovery_hashes: list[str]
    expires_at: datetime


@dataclass
class _DeviceSignInPending:
    """A browser waiting to be signed in from another device (57.11). Held in memory only;
    its waiting secret, link secret and code are kept as hashes, and nothing is stored until
    it is approved."""

    waiting_hash: str
    link_hash: str
    code_hash: str
    browser: str
    address: str
    number: str
    numbers: list[str]
    asked_at: datetime
    expires_at: datetime
    approved_by: UUID | None = None
    approver_session: UUID | None = None
    refused: bool = False


class SignInBody(BaseModel):
    """A person signing in with their handle or email, password and second factor."""

    user: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=1024)
    code: str | None = Field(default=None, max_length=64)


class DeviceLookupBody(BaseModel):
    """Looking up or answering a browser waiting to sign in: its link or its code."""

    link: str | None = Field(default=None, min_length=1, max_length=256)
    code: str | None = Field(default=None, min_length=1, max_length=64)
    number: str | None = Field(default=None, min_length=2, max_length=2)
    allow: bool = True


class InviteTokenBody(BaseModel):
    """An invitation's secret token, sent in the body (never in the URL)."""

    token: str = Field(min_length=1, max_length=256)


class InvitePasswordBody(InviteTokenBody):
    """Accepting an invitation with a password and a new second factor."""

    handle: str = Field(min_length=1, max_length=64)
    display_name: str = Field(default="", max_length=100)
    password: str = Field(min_length=8, max_length=1024)
    code: str = Field(min_length=1, max_length=64)


class InvitePasskeyOptionsBody(InviteTokenBody):
    """Starting a passkey acceptance of an invitation."""

    handle: str = Field(min_length=1, max_length=64)
    display_name: str = Field(default="", max_length=100)


class InvitePasskeyVerifyBody(InviteTokenBody):
    """Finishing a passkey acceptance of an invitation."""

    credential: JsonObject
    name: str = Field(default="Passkey", min_length=1, max_length=100)


class ResetPasswordBody(InviteTokenBody):
    """Using a sign-in reset link with a new password and second factor."""

    password: str = Field(min_length=8, max_length=1024)
    code: str = Field(min_length=1, max_length=64)


class ResetPasskeyVerifyBody(InviteTokenBody):
    """Finishing a sign-in reset link with a new passkey."""

    credential: JsonObject
    name: str = Field(default="Passkey", min_length=1, max_length=100)


class PasswordChangeBody(BaseModel):
    """Changing a signed-in person's password."""

    new_password: str = Field(min_length=8, max_length=1024)


class AddPasswordBody(BaseModel):
    """Adding a password and an authenticator app to a passkey-only account."""

    password: str = Field(min_length=8, max_length=1024)
    code: str = Field(min_length=1, max_length=64)


class PasskeyNameBody(BaseModel):
    """The new name of one of a person's passkeys."""

    name: str = Field(min_length=1, max_length=100)


class ConfirmBody(BaseModel):
    """Confirming it is the signed-in person, with a password or a passkey."""

    password: str | None = Field(default=None, min_length=1, max_length=1024)
    code: str | None = Field(default=None, max_length=64)
    credential: JsonObject | None = None


class PasswordBody(BaseModel):
    """A password confirmation for a sensitive account change."""

    password: str = Field(min_length=1, max_length=1024)


class CodeBody(BaseModel):
    """A TOTP or recovery code."""

    code: str = Field(min_length=1, max_length=64)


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
        "signed_in_with": record.signed_in_with,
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
    """Add the people sign-in and account routes to `app` (and `/auth/methods` everywhere)."""

    async def auth_methods(_request: Request) -> Response:
        return JSONResponse(
            {
                "people": app.state.workspace_services is not None,
                "oauth": getattr(app.state, "oauth_server", None) is not None,
            },
            headers=_NO_STORE,
        )

    app.router.routes.insert(0, Route("/auth/methods", no_tokens(auth_methods), methods=["GET"]))
    services = app.state.workspace_services
    if services is None:
        return
    hub: DBManager = services.hub
    clock: Clock = app.state.service.clock
    lockout = Lockout(settings.hub.auth, clock)
    app.state.lockout = lockout
    hub_ops = HubOperations(services, lockout=lambda: lockout)
    password_invites: dict[UUID, _PasswordInvitePending] = {}
    passkey_invites: dict[UUID, _PasskeyInvitePending] = {}
    password_resets: dict[UUID, _PasswordResetPending] = {}
    passkey_resets: dict[UUID, _PasskeyResetPending] = {}
    totp_replacements: dict[UUID, _TotpReplacement] = {}
    password_additions: dict[UUID, _PasswordAdditionPending] = {}
    device_sign_ins: dict[str, _DeviceSignInPending] = {}
    argon2_slots = asyncio.Semaphore(4)

    async def hash_password_off_loop(password: str) -> str:
        async with argon2_slots:
            return await asyncio.to_thread(hash_password, password)

    async def verify_password_off_loop(password: str, hashed: str) -> PasswordCheck:
        async with argon2_slots:
            return await asyncio.to_thread(verify_password, password, hashed)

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
        principal = await authenticate(settings, request, tokens=tokens_for_request(request))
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

    async def confirmed_person(request: Request) -> tuple[User, PersonSession]:
        user, session = await require_confirmed(settings, request)
        if user is None or session is None:
            raise Unauthorized(
                "Sign in with a hub account",
                hint="Use the hub's sign-in page, or send the API key as the owner.",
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
        return await list_account_tokens(hub, user, clock=clock)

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
        if not await hub_ops.invite_stands(invite):
            raise DoesNotExist(BAD_INVITE, hint=BAD_INVITE_HINT)
        return invite

    async def live_reset(token: str) -> tuple[SignInReset, User]:
        found = await hub.list_records(
            SignInReset, RecordQuery(where={"token_hash": _invite_hash(token)}, limit=1)
        )
        if not found:
            raise DoesNotExist(BAD_RESET, hint=BAD_RESET_HINT)
        reset = found[0]
        if not await hub_ops.reset_stands(reset):
            raise DoesNotExist(BAD_RESET, hint=BAD_RESET_HINT)
        user = await hub.get_record(User, reset.user_id)
        if user is None or user.handle != reset.user or user.status is not UserStatus.ACTIVE:
            raise DoesNotExist(BAD_RESET, hint=BAD_RESET_HINT)
        return reset, user

    async def delete_secret(ref: SecretRef) -> None:
        with contextlib.suppress(SecretStoreError, ConfigError):
            await app.state.service.secrets.delete(ref)

    def make_totp_secret(user_id: UUID) -> tuple[str, SecretRef]:
        secret = generate_secret()
        ref = SecretRef.of("hub", "auth", str(user_id), "totp", secrets.token_hex(8))
        return secret, ref

    async def new_totp_secret(user_id: UUID) -> tuple[str, SecretRef]:
        secret, ref = make_totp_secret(user_id)
        await app.state.service.secrets.set(ref, SecretStr(secret))
        return secret, ref

    def prune_password_invites() -> None:
        now = clock.now()
        for invite_id, pending in list(password_invites.items()):
            if pending.expires_at <= now:
                del password_invites[invite_id]

    def prune_passkey_invites() -> None:
        now = clock.now()
        for invite_id, pending in list(passkey_invites.items()):
            if pending.expires_at <= now:
                del passkey_invites[invite_id]

    def prune_password_resets() -> None:
        now = clock.now()
        for reset_id, pending in list(password_resets.items()):
            if pending.expires_at <= now:
                del password_resets[reset_id]

    def prune_passkey_resets() -> None:
        now = clock.now()
        for reset_id, pending in list(passkey_resets.items()):
            if pending.expires_at <= now:
                del passkey_resets[reset_id]

    async def prune_totp_replacements() -> None:
        now = clock.now()
        for user_id, pending in list(totp_replacements.items()):
            if pending.expires_at <= now:
                del totp_replacements[user_id]
                await delete_secret(pending.ref)

    def prune_password_additions() -> None:
        now = clock.now()
        for user_id, pending in list(password_additions.items()):
            if pending.expires_at <= now:
                del password_additions[user_id]

    def prune_device_sign_ins() -> None:
        now = clock.now()
        for key, pending in list(device_sign_ins.items()):
            if pending.expires_at <= now:
                del device_sign_ins[key]

    def pending_by_waiting(waiting: str) -> _DeviceSignInPending | None:
        prune_device_sign_ins()
        return device_sign_ins.get(_invite_hash(waiting))

    def pending_by_link(link: str) -> _DeviceSignInPending | None:
        prune_device_sign_ins()
        wanted = _invite_hash(link)
        for pending in device_sign_ins.values():
            if hmac.compare_digest(pending.link_hash, wanted):
                return pending
        return None

    def pending_by_code(code: str) -> _DeviceSignInPending | None:
        prune_device_sign_ins()
        normalised = "".join(character for character in code.upper() if character.isalnum())
        wanted = _invite_hash(normalised)
        for pending in device_sign_ins.values():
            if hmac.compare_digest(pending.code_hash, wanted):
                return pending
        return None

    async def pending_from_lookup(
        body: DeviceLookupBody, user: User, client: str
    ) -> tuple[_DeviceSignInPending, bool]:
        if body.link is not None:
            pending = pending_by_link(body.link)
            if pending is None:
                raise DoesNotExist(BAD_DEVICE_REQUEST, hint=BAD_DEVICE_REQUEST_HINT)
            return pending, True
        async with lockout.attempt(user.handle, client) as attempt:
            found = pending_by_code(body.code or "")
            if found is None:
                attempt.failed()
                raise Unauthorized(BAD_DEVICE_CODE, hint=BAD_DEVICE_CODE_HINT)
            attempt.succeeded()
            return found, False

    def draw_numbers(right: str) -> list[str]:
        """The right number and two wrong ones, drawn once and shown in this order."""
        numbers = [right]
        while len(numbers) < 3:
            other = f"{secrets.randbelow(90) + 10}"
            if other not in numbers:
                numbers.append(other)
        for at in range(len(numbers) - 1, 0, -1):
            pick = secrets.randbelow(at + 1)
            numbers[at], numbers[pick] = numbers[pick], numbers[at]
        return numbers

    async def check_invite_available(invite: Invite, handle: str) -> None:
        if handle.casefold() == "owner":
            raise NotAllowed("That handle is reserved", hint="Choose another handle.")
        existing_handle = await hub.list_records(
            User, RecordQuery(where={"handle": handle}, limit=1)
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

    async def create_invited_account(invite: Invite, user: User, extras: list[Record]) -> User:
        """Claim `invite` and create the user, membership and `extras` together, un-claiming
        the invitation only when the single batch write fails."""
        await check_invite_available(invite, user.handle)
        claimed = invite.model_copy(update={"used_by": user.handle})
        if not await hub.swap_record(invite, claimed):
            raise NotAllowed("This invitation has already been used", hint=BAD_INVITE_HINT)
        membership = Membership(user=user.handle, workspace=invite.workspace, role=invite.role)
        try:
            created = await hub.upsert_records([user, membership, *extras])
        except Exception:
            current = await hub.get_record(Invite, invite.id)
            if current is not None and current.used_by == user.handle:
                with contextlib.suppress(Exception):
                    await hub.swap_record(current, invite)
            raise
        created_user = created[0]
        if not isinstance(created_user, User):
            raise RuntimeError("the created record is not a user")
        return created_user

    async def apply_reset(
        reset: SignInReset,
        user: User,
        extras: list[Record],
        *,
        new_totp_secret: str | None = None,
    ) -> None:
        """Claim `reset`, store the new credentials in one write, then remove every old way in.

        Before the write succeeds, any failure deletes a new TOTP secret and gives the link
        back. Once it has succeeded the new sign-in is in place, so a failure in the clean-up
        gives the link back and keeps the pending setup, never deleting the new secret, so
        using the link again finishes the clean-up."""
        claimed = reset.model_copy(update={"used": True})
        if not await hub.swap_record(reset, claimed):
            raise DoesNotExist(BAD_RESET, hint=BAD_RESET_HINT)
        new_totp = next((extra for extra in extras if isinstance(extra, TotpCredential)), None)

        async def unclaim() -> None:
            current = await hub.get_record(SignInReset, reset.id)
            if current is not None and current.used:
                with contextlib.suppress(Exception):
                    await hub.swap_record(current, reset)

        try:
            if new_totp is not None:
                if new_totp_secret is None:
                    raise RuntimeError("a new TOTP credential needs its secret")
                await app.state.service.secrets.set(new_totp.secret, SecretStr(new_totp_secret))
            passkeys = await hub.list_records(
                PasskeyCredential, RecordQuery(where={"user_id": user.id})
            )
            passwords = await hub.list_records(
                PasswordCredential, RecordQuery(where={"user_id": user.id})
            )
            totps = await hub.list_records(TotpCredential, RecordQuery(where={"user_id": user.id}))
            old_password = passwords[0] if passwords else None
            old_totp = totps[0] if totps else None
            replaced: list[Record] = []
            has_password = False
            has_totp = False
            for extra in extras:
                if isinstance(extra, PasswordCredential):
                    has_password = True
                    if old_password is not None:
                        extra = extra.model_copy(update={"id": old_password.id})
                elif isinstance(extra, TotpCredential):
                    has_totp = True
                    if old_totp is not None:
                        extra = extra.model_copy(update={"id": old_totp.id})
                replaced.append(extra)
            if replaced:
                await hub.upsert_records(replaced)
        except Exception:
            if new_totp is not None:
                await delete_secret(new_totp.secret)
            await unclaim()
            raise

        try:
            if (
                has_totp
                and old_totp is not None
                and new_totp is not None
                and old_totp.secret != new_totp.secret
            ):
                await delete_secret(old_totp.secret)
            for passkey in passkeys:
                await hub.delete_record(PasskeyCredential, passkey.id)
            if not has_password:
                for password in passwords:
                    await hub.delete_record(PasswordCredential, password.id)
            if not has_totp:
                for totp in totps:
                    await hub.delete_record(TotpCredential, totp.id)
                    await delete_secret(totp.secret)
            await person_sessions().sign_out_everywhere(user.id)
            server = getattr(app.state, "oauth_server", None)
            if server is not None:
                server.forget_person(user.id, user.handle)
            for token in await hub.list_records(
                AccessToken, RecordQuery(where={"user_id": user.id})
            ):
                await hub.delete_record(AccessToken, token.id)
                notify_access_changed(user_id=token.user_id, credential=token.prefix)
            for grant in await hub.list_records(
                OAuthGrant, RecordQuery(where={"user_id": user.id})
            ):
                await hub.delete_record(OAuthGrant, grant.id)
                notify_access_changed(user_id=grant.user_id, credential=grant.client_id)
            notify_access_changed(user_id=user.id)
            lockout.clear_user(user.handle)
            await hub.delete_record(SignInReset, reset.id)
            password_resets.pop(reset.id, None)
            passkey_resets.pop(reset.id, None)
        except Exception:
            await unclaim()
            raise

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
        client = client_of(request)
        identifier = body.user.strip().lower()
        user = await lookup_user(identifier)
        lockout_key = user.handle if user is not None else identifier
        async with lockout.attempt(lockout_key, client, known=user is not None) as attempt:
            credential = await password_credential(user) if user is not None else None
            stored_hash = credential.hash if credential is not None else _DUMMY_HASH
            checked = await verify_password_off_loop(body.password, stored_hash)
            if (
                user is None
                or user.status is not UserStatus.ACTIVE
                or credential is None
                or not checked.matches
            ):
                attempt.failed()
                raise Unauthorized(BAD_SIGN_IN, hint=BAD_SIGN_IN_HINT)
            if checked.rehashed is not None:
                await hub.swap_record(
                    credential,
                    credential.model_copy(update={"hash": checked.rehashed}),
                )
            totp = await totp_credential(user)
            if totp is None or not await check_totp_or_recovery(totp, body.code or ""):
                attempt.failed()
                raise Unauthorized(BAD_SIGN_IN, hint=BAD_SIGN_IN_HINT)
            attempt.succeeded()
            token = await person_sessions().sign_in(
                user,
                ip=client,
                user_agent=browser_label(request.headers.get("user-agent")),
                signed_in_with="password",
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

    async def invite_password_options(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = InviteTokenBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A password invitation start is {"token"}')
        invite = await live_invite(body.token)
        prune_password_invites()
        password_invites.pop(invite.id, None)
        user_id = uuid4()
        secret, ref = make_totp_secret(user_id)
        codes = generate_recovery_codes()
        expires_at = clock.now() + INVITE_PENDING_LIFETIME
        password_invites[invite.id] = _PasswordInvitePending(
            user_id=user_id,
            secret=secret,
            ref=ref,
            recovery_codes=codes,
            recovery_hashes=[hash_recovery_code(code) for code in codes],
            expires_at=expires_at,
        )
        return JSONResponse(
            {"secret": secret, "expires_at": expires_at.isoformat()}, headers=_NO_STORE
        )

    async def invite_accept_password(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = InvitePasswordBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('An invitation acceptance is {"token", "handle", "password", "code"}')
        invite = await live_invite(body.token)
        prune_password_invites()
        pending = password_invites.get(invite.id)
        if pending is None:
            raise DoesNotExist(
                "This invitation's password setup has expired",
                hint="Start again from the invitation.",
            )
        try:
            candidate = User(
                id=pending.user_id,
                handle=body.handle,
                display_name=body.display_name,
                email=invite.email,
                status=UserStatus.ACTIVE,
                default_workspace=invite.workspace,
                hub_admin=invite.hub_admin,
            )
        except ValueError as error:
            return _bad_body(str(error))
        await check_invite_available(invite, candidate.handle)
        step = verify_totp(pending.secret, body.code, at=clock.now())
        if step is None:
            raise Unauthorized(
                "That second-factor code is not valid",
                hint="Check the code and your device's clock, then try again.",
            )
        password = PasswordCredential(
            user=candidate.handle,
            user_id=candidate.id,
            hash=await hash_password_off_loop(body.password),
        )
        totp = TotpCredential(
            user=candidate.handle,
            user_id=candidate.id,
            secret=pending.ref,
            confirmed=True,
            last_step=step,
            recovery_hashes=pending.recovery_hashes,
        )
        await app.state.service.secrets.set(pending.ref, SecretStr(pending.secret))
        try:
            user = await create_invited_account(invite, candidate, [password, totp])
        except Exception:
            await delete_secret(pending.ref)
            raise
        password_invites.pop(invite.id, None)
        token = await person_sessions().sign_in(
            user,
            ip=client_of(request),
            user_agent=browser_label(request.headers.get("user-agent")),
            signed_in_with="password",
        )
        response = JSONResponse(
            {
                "user": user.handle,
                "workspace": invite.workspace,
                "role": str(invite.role),
                "recovery_codes": pending.recovery_codes,
            },
            headers=_NO_STORE,
        )
        set_person_session_cookie(response, token, settings)
        return response

    async def invite_passkey_options(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = InvitePasskeyOptionsBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('Passkey invitation options are {"token", "handle"}')
        invite = await live_invite(body.token)
        try:
            candidate = User(
                handle=body.handle,
                display_name=body.display_name,
                email=invite.email,
            )
            await check_invite_available(invite, candidate.handle)
        except ValueError as error:
            return _bad_body(str(error))
        prune_passkey_invites()
        user_id = uuid4()
        options = await passkeys().invitation_registration_options(
            str(invite.id), user_id, body.handle, body.display_name
        )
        passkey_invites[invite.id] = _PasskeyInvitePending(
            user_id=user_id,
            handle=body.handle,
            display_name=body.display_name,
            expires_at=clock.now() + INVITE_PENDING_LIFETIME,
        )
        return JSONResponse({"user": body.handle, "options": options}, headers=_NO_STORE)

    async def invite_passkey_verify(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = InvitePasskeyVerifyBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A passkey invitation finish is {"token", "credential", "name"}')
        invite = await live_invite(body.token)
        prune_passkey_invites()
        pending = passkey_invites.get(invite.id)
        if pending is None:
            raise DoesNotExist(
                "This invitation's passkey setup has expired",
                hint="Start again from the invitation.",
            )
        try:
            candidate = User(
                id=pending.user_id,
                handle=pending.handle,
                display_name=pending.display_name,
                email=invite.email,
                status=UserStatus.ACTIVE,
                default_workspace=invite.workspace,
                hub_admin=invite.hub_admin,
            )
        except ValueError as error:
            return _bad_body(str(error))
        try:
            await check_invite_available(invite, candidate.handle)
            passkey = await passkeys().verify_invitation_registration(
                str(invite.id),
                pending.user_id,
                pending.handle,
                body.credential,
                name=body.name,
            )
        except ValueError as error:
            return _bad_body(str(error))
        user = await create_invited_account(invite, candidate, [passkey])
        passkey_invites.pop(invite.id, None)
        token = await person_sessions().sign_in(
            user,
            ip=client_of(request),
            user_agent=browser_label(request.headers.get("user-agent")),
            signed_in_with=f"passkey:{passkey.credential_id}",
        )
        response = JSONResponse(
            {"user": user.handle, "workspace": user.default_workspace},
            headers=_NO_STORE,
        )
        set_person_session_cookie(response, token, settings)
        return response

    async def reset_lookup(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = InviteTokenBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A reset link lookup is {"token"}')
        reset, user = await live_reset(body.token)
        return JSONResponse(
            {
                "user": user.handle,
                "display_name": user.display_name,
                "expires_at": reset.expires_at.isoformat(),
            },
            headers=_NO_STORE,
        )

    async def reset_password_options(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = InviteTokenBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A reset password start is {"token"}')
        reset, user = await live_reset(body.token)
        prune_password_resets()
        password_resets.pop(reset.id, None)
        secret, ref = make_totp_secret(user.id)
        codes = generate_recovery_codes()
        expires_at = clock.now() + RESET_PENDING_LIFETIME
        password_resets[reset.id] = _PasswordResetPending(
            user_id=user.id,
            secret=secret,
            ref=ref,
            recovery_codes=codes,
            recovery_hashes=[hash_recovery_code(code) for code in codes],
            expires_at=expires_at,
        )
        return JSONResponse(
            {"secret": secret, "expires_at": expires_at.isoformat()}, headers=_NO_STORE
        )

    async def reset_accept_password(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = ResetPasswordBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A reset acceptance is {"token", "password", "code"}')
        reset, user = await live_reset(body.token)
        prune_password_resets()
        pending = password_resets.get(reset.id)
        if pending is None or pending.user_id != user.id:
            raise DoesNotExist(
                "This reset's password setup has expired",
                hint="Start again from the reset link.",
            )
        step = verify_totp(pending.secret, body.code, at=clock.now())
        if step is None:
            raise Unauthorized(
                "That second-factor code is not valid",
                hint="Check the code and your device's clock, then try again.",
            )
        password = PasswordCredential(
            user=user.handle,
            user_id=user.id,
            hash=await hash_password_off_loop(body.password),
        )
        totp = TotpCredential(
            user=user.handle,
            user_id=user.id,
            secret=pending.ref,
            confirmed=True,
            last_step=step,
            recovery_hashes=pending.recovery_hashes,
        )
        await apply_reset(reset, user, [password, totp], new_totp_secret=pending.secret)
        token = await person_sessions().sign_in(
            user,
            ip=client_of(request),
            user_agent=browser_label(request.headers.get("user-agent")),
            signed_in_with="password",
        )
        response = JSONResponse(
            {"user": user.handle, "recovery_codes": pending.recovery_codes},
            headers=_NO_STORE,
        )
        set_person_session_cookie(response, token, settings)
        return response

    async def reset_passkey_options(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = InviteTokenBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('Reset passkey options are {"token"}')
        reset, user = await live_reset(body.token)
        prune_passkey_resets()
        options = await passkeys().invitation_registration_options(
            str(reset.id), user.id, user.handle, user.display_name
        )
        passkey_resets[reset.id] = _PasskeyResetPending(
            user_id=user.id,
            handle=user.handle,
            expires_at=clock.now() + RESET_PENDING_LIFETIME,
        )
        return JSONResponse({"user": user.handle, "options": options}, headers=_NO_STORE)

    async def reset_passkey_verify(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        try:
            body = ResetPasskeyVerifyBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A reset passkey finish is {"token", "credential", "name"}')
        reset, user = await live_reset(body.token)
        prune_passkey_resets()
        pending = passkey_resets.get(reset.id)
        if pending is None or pending.user_id != user.id:
            raise DoesNotExist(
                "This reset's passkey setup has expired",
                hint="Start again from the reset link.",
            )
        try:
            passkey = await passkeys().verify_invitation_registration(
                str(reset.id),
                user.id,
                user.handle,
                body.credential,
                name=body.name,
            )
        except ValueError as error:
            return _bad_body(str(error))
        await apply_reset(reset, user, [passkey])
        token = await person_sessions().sign_in(
            user,
            ip=client_of(request),
            user_agent=browser_label(request.headers.get("user-agent")),
            signed_in_with=f"passkey:{passkey.credential_id}",
        )
        response = JSONResponse({"user": user.handle}, headers=_NO_STORE)
        set_person_session_cookie(response, token, settings)
        return response

    async def account(request: Request) -> Response:
        user, session = await current_person(request)
        memberships = await hub.list_records(Membership, RecordQuery(where={"user": user.handle}))
        credentials = await passkeys().for_user(user.handle, user_id=user.id)
        password = await password_credential(user)
        totp = await totp_credential(user)
        sessions = await person_sessions().for_user(user.id)
        tokens = await user_tokens(user)
        principal = current_principal.get()
        workspace_name = current_workspace_name()
        try:
            workspace_service = await services.get(workspace_name)
        except DoesNotExist, NotAllowed:
            workspace_service = None
        statements = (
            await statements_for(
                principal,
                workspace_name,
                hub=hub,
                db=workspace_service.db,
                registry=workspace_service.registry,
            )
            if principal is not None and workspace_service is not None
            else ()
        )
        role = next(
            (
                membership.role
                for membership in memberships
                if membership.workspace == workspace_name
            ),
            None,
        )
        setup = setup_for(
            base_url=settings.public_url,
            workspace=workspace_name,
            hub=True,
            allowed=may_connect(role, hub_admin=user.hub_admin),
        )
        return answer(
            request,
            {
                "ai_setup": setup.model_dump(mode="json"),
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
                "has_password": password is not None,
                "recovery_codes_left": len(totp.recovery_hashes) if totp is not None else 0,
                "totp": {
                    "configured": totp is not None,
                    "confirmed": bool(totp and totp.confirmed),
                },
                "sessions": [_session_json(item, session.id) for item in sessions],
                "tokens": [_token_json(item) for item in tokens],
                "reads": readable_areas(
                    statements,
                    workspace_service.operations
                    if workspace_service is not None
                    else app.state.service.operations,
                ),
                "signed_in_with": session.signed_in_with,
                "manages": manageable_areas(
                    statements,
                    workspace_service.operations
                    if workspace_service is not None
                    else app.state.service.operations,
                ),
            },
        )

    async def confirm_options(request: Request) -> Response:
        user, session = await current_person(request)
        credentials = await passkeys().for_user(user.handle, user_id=user.id)
        has_password = await password_credential(user) is not None
        passkey_options = (
            await passkeys().authentication_options(
                user.handle, client=client_of(request), session=session.id
            )
            if credentials
            else None
        )
        totp = await totp_credential(user)
        return answer(
            request,
            {
                "password": has_password,
                "totp": bool(totp and totp.confirmed),
                "passkeys": [_passkey_json(item) for item in credentials],
                "passkey": passkey_options,
            },
        )

    async def confirm(request: Request) -> Response:
        user, session = await current_person(request)
        try:
            body = ConfirmBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A confirmation is {"password", "code"} or {"credential"}')
        if body.credential is not None:
            if body.code is not None or body.password is not None:
                return _bad_body('A confirmation is {"password", "code"} or {"credential"}')
        elif body.password is None:
            return _bad_body('A confirmation is {"password", "code"} or {"credential"}')
        client = client_of(request)
        async with lockout.attempt(user.handle, client) as attempt:
            if body.credential is not None:
                try:
                    record = await passkeys().verify_authentication(
                        body.credential, session=session.id
                    )
                except Unauthorized, NotAllowed, DoesNotExist:
                    attempt.failed()
                    raise Unauthorized(BAD_CONFIRM_PASSKEY) from None
                if record.user != user.handle or record.user_id != user.id:
                    attempt.failed()
                    raise Unauthorized(BAD_CONFIRM_PASSKEY)
                signed_in_with = f"passkey:{record.credential_id}"
            else:
                credential = await password_credential(user)
                totp = await totp_credential(user)
                has_code = totp is not None and totp.confirmed
                wrong_password = BAD_CONFIRM_WITH_CODE if has_code else BAD_CONFIRM_PASSWORD
                if credential is None or body.password is None:
                    attempt.failed()
                    raise Unauthorized(wrong_password)
                checked = await verify_password_off_loop(body.password, credential.hash)
                if not checked.matches:
                    attempt.failed()
                    raise Unauthorized(wrong_password)
                if (
                    totp is not None
                    and totp.confirmed
                    and not await check_totp_or_recovery(totp, body.code or "")
                ):
                    attempt.failed()
                    raise Unauthorized(BAD_CONFIRM_WITH_CODE)
                signed_in_with = "password"
            attempt.succeeded()
            stored = False
            for _ in range(3):
                current = await person_sessions().get(session.id)
                if current is None:
                    raise Unauthorized("This session is no longer valid")
                updated = current.model_copy(
                    update={
                        "confirmed_at": clock.now(),
                        "signed_in_with": current.signed_in_with or signed_in_with,
                    }
                )
                if await hub.swap_record(current, updated):
                    stored = True
                    break
            if not stored:
                raise NotAllowed(
                    "This session changed by another request",
                    hint="Try confirming again.",
                )
        return answer(request, {"confirmed": True})

    async def change_password(request: Request) -> Response:
        user, session = await confirmed_person(request)
        try:
            body = PasswordChangeBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A password change is {"new_password"}')
        credential = await password_credential(user)
        if credential is None:
            raise DoesNotExist(
                "This account has no password",
                hint="Sign in with your passkey, or ask a hub admin to reset it.",
            )
        new_hash = await hash_password_off_loop(body.new_password)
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

    async def password_setup(request: Request) -> Response:
        """Start adding a password and authenticator app to an account that has only a
        passkey: a fresh TOTP secret, held in memory until the first code is right."""
        user, _session = await confirmed_person(request)
        if await password_credential(user) is not None:
            raise NotAllowed(
                "This account already has a password",
                hint="Change it on the Account page instead.",
            )
        prune_password_additions()
        secret, ref = make_totp_secret(user.id)
        codes = generate_recovery_codes()
        recovery_hashes = [hash_recovery_code(code) for code in codes]
        password_additions[user.id] = _PasswordAdditionPending(
            secret=secret,
            ref=ref,
            recovery_codes=codes,
            recovery_hashes=recovery_hashes,
            expires_at=clock.now() + PASSWORD_ADDITION_LIFETIME,
        )
        return answer(request, {"secret": secret})

    async def password_confirm(request: Request) -> Response:
        """Add the password and confirmed authenticator app once the first code is right.
        Nothing is stored before then; the passkeys and sessions already there stay."""
        user, _session = await confirmed_person(request)
        try:
            body = AddPasswordBody.model_validate_json(await request.body())
        except ValidationError as error:
            short = any(
                one["loc"] == ("password",) and one["type"] == "string_too_short"
                for one in error.errors()
            )
            if short:
                return _bad_body("A password needs at least 8 characters")
            return _bad_body('Adding a password is {"password", "code"}')
        except ValueError:
            return _bad_body('Adding a password is {"password", "code"}')
        if await password_credential(user) is not None:
            raise NotAllowed(
                "This account already has a password",
                hint="Change it on the Account page instead.",
            )
        client = client_of(request)
        async with lockout.attempt(user.handle, client) as attempt:
            prune_password_additions()
            pending = password_additions.get(user.id)
            if pending is None:
                raise DoesNotExist(
                    "Adding a password has expired",
                    hint="Start again from the Account page.",
                )
            step = verify_totp(pending.secret, body.code, at=clock.now())
            if step is None:
                attempt.failed()
                raise Unauthorized(
                    "That second-factor code is not valid",
                    hint="Check the code and your device's clock, then try again.",
                )
            # Take the pending addition in the same step in which the code is found right:
            # hashing waits, so two requests at the same moment would both store a password.
            if password_additions.pop(user.id, None) is not pending:
                raise DoesNotExist(
                    "Adding a password has expired",
                    hint="Start again from the Account page.",
                )
            try:
                password = PasswordCredential(
                    user=user.handle,
                    user_id=user.id,
                    hash=await hash_password_off_loop(body.password),
                )
                existing_totp = await totp_credential(user)
                totp = TotpCredential(
                    user=user.handle,
                    user_id=user.id,
                    secret=pending.ref,
                    confirmed=True,
                    last_step=step,
                    recovery_hashes=pending.recovery_hashes,
                )
                if existing_totp is not None:
                    totp = existing_totp.model_copy(
                        update={
                            "secret": pending.ref,
                            "confirmed": True,
                            "last_step": step,
                            "recovery_hashes": pending.recovery_hashes,
                        }
                    )
                await app.state.service.secrets.set(pending.ref, SecretStr(pending.secret))
                try:
                    await hub.upsert_records([password, totp])
                except Exception:
                    current = None
                    with contextlib.suppress(Exception):
                        current = await password_credential(user)
                    if current is None:
                        await delete_secret(pending.ref)
                    raise
            except Exception:
                password_additions[user.id] = pending
                raise
            attempt.succeeded()
            if existing_totp is not None and existing_totp.secret != pending.ref:
                await delete_secret(existing_totp.secret)
            await audit_password_added(
                state=services.audit_state,
                db=hub,
                log_name="hub",
                audit=settings.audit,
                clock=clock,
                who=current_principal.get(),
            )
            try:
                await record_access_notice(
                    hub,
                    user=user.handle,
                    user_id=user.id,
                    what=AccessNoticeKind.PASSWORD_ADDED,
                    at=clock.now(),
                    even_own=True,
                )
            except Exception:
                log.exception("Writing an access notice for %r failed", user.handle)
            return answer(request, {"added": True, "recovery_codes": pending.recovery_codes})

    async def totp_setup(request: Request) -> Response:
        user, _session = await confirmed_person(request)
        if await password_credential(user) is None:
            raise DoesNotExist(
                "This account has no password",
                hint="Add a password before setting up a second factor.",
            )
        await prune_totp_replacements()
        existing = await totp_credential(user)
        secret, ref = await new_totp_secret(user.id)
        codes = generate_recovery_codes()
        recovery_hashes = [hash_recovery_code(code) for code in codes]
        if existing is not None and existing.confirmed:
            previous = totp_replacements.pop(user.id, None)
            if previous is not None:
                await delete_secret(previous.ref)
            totp_replacements[user.id] = _TotpReplacement(
                ref=ref,
                recovery_hashes=recovery_hashes,
                expires_at=clock.now() + TOTP_REPLACEMENT_LIFETIME,
            )
            return answer(request, {"secret": secret, "recovery_codes": codes})
        if existing is not None:
            updated = existing.model_copy(
                update={
                    "secret": ref,
                    "confirmed": False,
                    "last_step": None,
                    "recovery_hashes": recovery_hashes,
                }
            )
            if not await hub.swap_record(existing, updated):
                await delete_secret(ref)
                raise NotAllowed(
                    "The second factor was changed by another request",
                    hint="Try setting it up again.",
                )
            await delete_secret(existing.secret)
        else:
            try:
                await hub.upsert_record(
                    TotpCredential(
                        user=user.handle,
                        user_id=user.id,
                        secret=ref,
                        confirmed=False,
                        recovery_hashes=recovery_hashes,
                    )
                )
            except Exception:
                await delete_secret(ref)
                raise
        return answer(request, {"secret": secret, "recovery_codes": codes})

    async def totp_confirm(request: Request) -> Response:
        user, _session = await confirmed_person(request)
        try:
            body = CodeBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A second-factor confirmation is {"code"}')
        client = client_of(request)
        async with lockout.attempt(user.handle, client) as attempt:
            await prune_totp_replacements()
            credential = await totp_credential(user)
            if credential is None:
                raise DoesNotExist("No second factor is set up")
            pending = totp_replacements.get(user.id)
            if pending is not None:
                try:
                    stored = await app.state.service.secrets.get(pending.ref)
                except SecretStoreError, ConfigError:
                    stored = None
                step = (
                    verify_totp(stored.get_secret_value(), body.code, at=clock.now())
                    if stored is not None
                    else None
                )
                if step is None:
                    attempt.failed()
                    raise Unauthorized(
                        "That second-factor code is not valid",
                        hint="Check the code and your device's clock, then try again.",
                    )
                old_ref = credential.secret
                updated = credential.model_copy(
                    update={
                        "secret": pending.ref,
                        "confirmed": True,
                        "last_step": step,
                        "recovery_hashes": pending.recovery_hashes,
                    }
                )
                if not await hub.swap_record(credential, updated):
                    current = await totp_credential(user)
                    if current is None:
                        raise DoesNotExist("No second factor is set up")
                    old_ref = current.secret
                    updated = current.model_copy(
                        update={
                            "secret": pending.ref,
                            "confirmed": True,
                            "last_step": step,
                            "recovery_hashes": pending.recovery_hashes,
                        }
                    )
                    if not await hub.swap_record(current, updated):
                        raise NotAllowed(
                            "The second factor was changed by another request",
                            hint="Try replacing it again.",
                        )
                del totp_replacements[user.id]
                attempt.succeeded()
                await delete_secret(old_ref)
                return answer(request, {"confirmed": True})
            if not await check_totp(credential, body.code):
                attempt.failed()
                raise Unauthorized(
                    "That second-factor code is not valid",
                    hint="Check the code and your device's clock, then try again.",
                )
            attempt.succeeded()
            updated = await totp_credential(user)
            return answer(request, {"confirmed": bool(updated and updated.confirmed)})

    async def list_sessions(request: Request) -> Response:
        user, session = await current_person(request)
        sessions = await list_account_sessions(hub, user.id, clock=clock)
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
        await revoke_own_session(hub, user.id, target_id, clock=clock)
        return answer(request, {"revoked": True})

    async def list_tokens(request: Request) -> Response:
        user, _session = await current_person(request)
        tokens = await user_tokens(user)
        return answer(request, {"tokens": [_token_json(item) for item in tokens]})

    async def create_token(request: Request) -> Response:
        user, _session = await confirmed_person(request)
        try:
            body = TokenCreateBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A personal token is {"name", "scopes", "workspaces", "expires_at"}')
        issued = await issue_account_token(
            hub,
            user,
            body.name,
            scopes=body.scopes,
            workspaces=body.workspaces,
            expires_at=body.expires_at,
            allow_long=user.hub_admin,
            clock=clock,
        )
        return answer(
            request,
            {"token": issued.token, "access_token": _token_json(issued.access_token)},
            status=201,
        )

    async def revoke_token(request: Request) -> Response:
        user, _session = await confirmed_person(request)
        try:
            token_id = UUID(request.path_params["token_id"])
        except ValueError as error:
            raise DoesNotExist("No such personal token") from error
        await revoke_own_token(hub, user, token_id, clock=clock)
        return answer(request, {"revoked": True})

    async def list_oauth_grants(request: Request) -> Response:
        user, _session = await current_person(request)
        server: OAuthServer | None = getattr(app.state, "oauth_server", None)
        grants = await server.list_grants(user) if server is not None else []
        return answer(request, {"grants": grants})

    async def revoke_oauth_grant(request: Request) -> Response:
        user, _session = await confirmed_person(request)
        server: OAuthServer | None = getattr(app.state, "oauth_server", None)
        if server is None:
            raise DoesNotExist("No such connected program")
        try:
            grant_id = UUID(request.path_params["grant_id"])
        except ValueError as error:
            raise DoesNotExist("No such connected program") from error
        grant = await hub.get_record(OAuthGrant, grant_id)
        if grant is None:
            raise DoesNotExist("No such connected program")
        if grant.user_id != user.id:
            raise DoesNotExist("No such connected program", hidden=True)
        if not await server.revoke_grant(user, grant_id):
            raise DoesNotExist("No such connected program")
        return answer(request, {"revoked": True})

    async def list_passkeys(request: Request) -> Response:
        user, _session = await current_person(request)
        credentials = await passkeys().for_user(user.handle, user_id=user.id)
        return answer(request, {"passkeys": [_passkey_json(item) for item in credentials]})

    async def remove_passkey(request: Request) -> Response:
        user, session = await confirmed_person(request)
        credential_id = request.path_params["credential_id"]
        removed = await passkeys().remove(user.handle, credential_id)
        if not removed:
            existing = await passkeys().get(credential_id)
            raise DoesNotExist(
                "No such passkey",
                hidden=existing is not None and existing.user_id != user.id,
            )
        ended = await person_sessions().sign_out_with(user.id, f"passkey:{credential_id}")
        signed_out = ended > 0 and session.signed_in_with == f"passkey:{credential_id}"
        response = answer(request, {"removed": True, "signed_out": signed_out})
        if signed_out:
            clear_session_cookie(response, settings)
        return response

    async def rename_passkey(request: Request) -> Response:
        user, _session = await current_person(request)
        try:
            body = PasskeyNameBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A passkey rename is {"name"}')
        credential_id = request.path_params["credential_id"]
        renamed = await passkeys().rename(user.handle, credential_id, body.name)
        if not renamed:
            existing = await passkeys().get(credential_id)
            raise DoesNotExist(
                "No such passkey",
                hidden=existing is not None and existing.user_id != user.id,
            )
        return answer(request, {"renamed": True})

    def clear_waiting_cookie(response: Response) -> None:
        response.delete_cookie(
            DEVICE_WAITING_COOKIE,
            path="/auth/device",
            httponly=True,
            samesite="strict",
            secure=is_https(settings),
        )

    def device_error(error: UDLError, status: int) -> Response:
        response = JSONResponse(
            error.to_info().model_dump(mode="json"), status_code=status, headers=_NO_STORE
        )
        clear_waiting_cookie(response)
        return response

    async def device_start(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        prune_device_sign_ins()
        client = client_of(request)
        # A browser that asks again replaces the request it was already waiting on, so
        # reloading the page does not fill up the address's limit.
        previous = request.cookies.get(DEVICE_WAITING_COOKIE)
        if previous:
            old = pending_by_waiting(previous)
            if old is not None:
                device_sign_ins.pop(old.waiting_hash, None)
        waiting_from_address = sum(
            1 for pending in device_sign_ins.values() if pending.address == client
        )
        if waiting_from_address >= DEVICE_SIGN_IN_PER_ADDRESS:
            raise RateLimited(
                "Too many sign-in requests are waiting from this address",
                hint="Wait for one to finish or expire, then try again.",
            )
        if len(device_sign_ins) >= DEVICE_SIGN_IN_TOTAL:
            raise RateLimited(
                "Too many sign-in requests are waiting right now",
                hint="Wait for one to finish or expire, then try again.",
            )
        waiting = secrets.token_urlsafe(32)
        link = secrets.token_urlsafe(32)
        raw_code = "".join(secrets.choice(DEVICE_CODE_ALPHABET) for _ in range(8))
        code = f"{raw_code[:4]}-{raw_code[4:]}"
        number = f"{secrets.randbelow(90) + 10}"
        waiting_hash = _invite_hash(waiting)
        asked_at = clock.now()
        expires_at = asked_at + DEVICE_SIGN_IN_LIFETIME
        device_sign_ins[waiting_hash] = _DeviceSignInPending(
            waiting_hash=waiting_hash,
            link_hash=_invite_hash(link),
            code_hash=_invite_hash(raw_code),
            browser=browser_label(request.headers.get("user-agent")),
            address=client,
            number=number,
            numbers=draw_numbers(number),
            asked_at=asked_at,
            expires_at=expires_at,
        )
        base = settings.public_url.rstrip("/") if settings.public_url else ""
        response = JSONResponse(
            {
                "link": link,
                "code": code,
                "number": number,
                "expires_at": expires_at.isoformat(),
                "url": f"{base}/ui/another-device#{link}",
            },
            headers=_NO_STORE,
        )
        response.set_cookie(
            DEVICE_WAITING_COOKIE,
            waiting,
            max_age=int(DEVICE_SIGN_IN_LIFETIME.total_seconds()),
            httponly=True,
            samesite="strict",
            secure=is_https(settings),
            path="/auth/device",
        )
        return response

    async def device_status(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        waiting = request.cookies.get(DEVICE_WAITING_COOKIE)
        pending = pending_by_waiting(waiting) if waiting else None
        if pending is None:
            return device_error(DoesNotExist(BAD_DEVICE_REQUEST, hint=BAD_DEVICE_REQUEST_HINT), 404)
        if pending.refused:
            device_sign_ins.pop(pending.waiting_hash, None)
            response = JSONResponse(
                {"state": "refused", "message": DEVICE_REFUSED}, headers=_NO_STORE
            )
            clear_waiting_cookie(response)
            return response
        if pending.approved_by is None:
            return JSONResponse({"state": "pending"}, headers=_NO_STORE)
        if device_sign_ins.pop(pending.waiting_hash, None) is not pending:
            return device_error(DoesNotExist(BAD_DEVICE_REQUEST, hint=BAD_DEVICE_REQUEST_HINT), 404)
        user = await hub.get_record(User, pending.approved_by)
        now = clock.now()
        approver = (
            await person_sessions().get(pending.approver_session)
            if pending.approver_session is not None
            else None
        )
        if (
            user is None
            or user.status is not UserStatus.ACTIVE
            or approver is None
            or approver.user_id != pending.approved_by
            or approver.expires_at <= now
            or approver.created_at + PERSON_SESSION_MAX <= now
        ):
            return device_error(
                Unauthorized(
                    "This account's session is no longer valid",
                    hint="Sign in again.",
                ),
                401,
            )
        token = await person_sessions().sign_in(
            user,
            ip=pending.address,
            user_agent=pending.browser,
            signed_in_with="another_device",
        )
        await audit_device_sign_in(
            state=services.audit_state,
            db=hub,
            log_name="hub",
            audit=settings.audit,
            clock=clock,
            who=Principal(kind=PrincipalKind.USER, name=user.handle, user_id=user.id),
            handle=user.handle,
        )
        try:
            await record_access_notice(
                hub,
                user=user.handle,
                user_id=user.id,
                what=AccessNoticeKind.SIGNED_IN_ELSEWHERE,
                by=Principal(kind=PrincipalKind.USER, name=user.handle, user_id=user.id),
                at=now,
                even_own=True,
                actor=pending.browser,
            )
        except Exception:
            log.exception("Writing an access notice for %r failed", user.handle)
        response = JSONResponse({"state": "signed_in", "user": user.handle}, headers=_NO_STORE)
        set_person_session_cookie(response, token, settings)
        clear_waiting_cookie(response)
        return response

    async def device_inspect(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        user, _session = await current_person(request)
        try:
            body = DeviceLookupBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A device sign-in check is {"link"} or {"code"}')
        if (body.link is None) == (body.code is None):
            return _bad_body('A device sign-in check is {"link"} or {"code"}')
        pending, via_link = await pending_from_lookup(body, user, client_of(request))
        if pending.approved_by is not None or pending.refused:
            raise DoesNotExist(
                "This sign-in request was already answered",
                hint=BAD_DEVICE_REQUEST_HINT,
            )
        found: dict[str, object] = {
            "browser": pending.browser,
            "address": pending.address,
            "asked_at": pending.asked_at.isoformat(),
            "expires_at": pending.expires_at.isoformat(),
        }
        if via_link:
            found["numbers"] = list(pending.numbers)
        return JSONResponse(found, headers=_NO_STORE)

    async def device_approve(request: Request) -> Response:
        check_write_origin(settings, request.method, request.headers)
        user, session = await confirmed_person(request)
        try:
            body = DeviceLookupBody.model_validate_json(await request.body())
        except ValueError:
            return _bad_body('A device sign-in answer is {"link"} or {"code"}')
        if (body.link is None) == (body.code is None):
            return _bad_body('A device sign-in answer is {"link"} or {"code"}')
        client = client_of(request)
        pending, via_link = await pending_from_lookup(body, user, client)
        if pending.approved_by is not None or pending.refused:
            raise DoesNotExist(
                "This sign-in request was already answered",
                hint=BAD_DEVICE_REQUEST_HINT,
            )
        if not body.allow:
            pending.refused = True
            return answer(request, {"approved": False})
        if via_link:
            async with lockout.attempt(user.handle, client) as attempt:
                if body.number is None or not hmac.compare_digest(body.number, pending.number):
                    pending.refused = True
                    attempt.failed()
                    raise Unauthorized(
                        "That number is not the one shown on the other device",
                        hint="The sign-in request has ended; start again on that device.",
                    )
                attempt.succeeded()
        # (Waiting in the lockout above may have let another answer land first.)
        if pending.approved_by is not None or pending.refused:
            raise DoesNotExist(
                "This sign-in request was already answered",
                hint=BAD_DEVICE_REQUEST_HINT,
            )
        pending.approved_by = user.id
        pending.approver_session = session.id
        return answer(
            request,
            {"approved": True, "browser": pending.browser, "address": pending.address},
        )

    for route in (
        Route("/auth/sign-in", no_tokens(sign_in), methods=["POST"]),
        Route("/auth/invite/lookup", no_tokens(invite_lookup), methods=["POST"]),
        Route(
            "/auth/invite/password/options", no_tokens(invite_password_options), methods=["POST"]
        ),
        Route("/auth/invite/accept", no_tokens(invite_accept_password), methods=["POST"]),
        Route("/auth/invite/passkey/options", no_tokens(invite_passkey_options), methods=["POST"]),
        Route("/auth/invite/passkey/verify", no_tokens(invite_passkey_verify), methods=["POST"]),
        Route("/auth/reset/lookup", no_tokens(reset_lookup), methods=["POST"]),
        Route("/auth/reset/password/options", no_tokens(reset_password_options), methods=["POST"]),
        Route("/auth/reset/password/accept", no_tokens(reset_accept_password), methods=["POST"]),
        Route("/auth/reset/passkey/options", no_tokens(reset_passkey_options), methods=["POST"]),
        Route("/auth/reset/passkey/verify", no_tokens(reset_passkey_verify), methods=["POST"]),
        Route("/auth/account", no_tokens(account), methods=["GET"]),
        Route("/auth/account/confirm/options", no_tokens(confirm_options), methods=["POST"]),
        Route("/auth/account/confirm", no_tokens(confirm), methods=["POST"]),
        Route("/auth/account/password", no_tokens(change_password), methods=["POST"]),
        Route("/auth/account/password/setup", no_tokens(password_setup), methods=["POST"]),
        Route("/auth/account/password/confirm", no_tokens(password_confirm), methods=["POST"]),
        Route("/auth/account/totp/setup", no_tokens(totp_setup), methods=["POST"]),
        Route("/auth/account/totp/confirm", no_tokens(totp_confirm), methods=["POST"]),
        Route("/auth/account/sessions", no_tokens(list_sessions), methods=["GET"]),
        Route(
            "/auth/account/sessions/sign-out-others",
            no_tokens(sign_out_others),
            methods=["POST"],
        ),
        Route(
            "/auth/account/sessions/{session_id}",
            no_tokens(revoke_session),
            methods=["DELETE"],
        ),
        Route("/auth/account/tokens", no_tokens(list_tokens), methods=["GET"]),
        Route("/auth/account/tokens", no_tokens(create_token), methods=["POST"]),
        Route(
            "/auth/account/tokens/{token_id}",
            no_tokens(revoke_token),
            methods=["DELETE"],
        ),
        Route("/auth/account/oauth/grants", no_tokens(list_oauth_grants), methods=["GET"]),
        Route(
            "/auth/account/oauth/grants/{grant_id}",
            no_tokens(revoke_oauth_grant),
            methods=["DELETE"],
        ),
        Route("/auth/account/passkeys", no_tokens(list_passkeys), methods=["GET"]),
        Route(
            "/auth/account/passkeys/{credential_id}",
            no_tokens(remove_passkey),
            methods=["DELETE"],
        ),
        Route(
            "/auth/account/passkeys/{credential_id}",
            no_tokens(rename_passkey),
            methods=["PATCH"],
        ),
        Route("/auth/device/start", no_tokens(device_start), methods=["POST"]),
        Route("/auth/device/status", no_tokens(device_status), methods=["POST"]),
        Route("/auth/device/inspect", no_tokens(device_inspect), methods=["POST"]),
        Route("/auth/device/approve", no_tokens(device_approve), methods=["POST"]),
    ):
        app.router.routes.insert(0, route)
