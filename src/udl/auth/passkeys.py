"""
-------------
- passkeys.py -
-------------

WebAuthn passkeys (32.3): registration and sign-in verified with `webauthn` (py_webauthn), with
one-use challenges, `user_verification = "required"`, no attestation, and credentials tied to
the RP ID and origin of `public_url` (localhost without one).
"""

# System Imports
import asyncio
import base64
import contextlib
import hashlib
import hmac
import logging
import secrets
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal
from urllib.parse import urlsplit
from uuid import UUID
from weakref import WeakValueDictionary

# Package Imports
from pydantic import SecretStr, TypeAdapter
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import parse_client_data_json
from webauthn.helpers.exceptions import (
    InvalidAuthenticationResponse,
    InvalidRegistrationResponse,
)
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

# Local Imports
from udl.auth.addresses import address_key
from udl.clock import Clock, SystemClock
from udl.config import Settings
from udl.db.manager import DBManager
from udl.db.models import JsonObject
from udl.db.records import RecordQuery
from udl.errors import (
    ConfigError,
    DoesNotExist,
    DuplicateKey,
    NotAllowed,
    SecretStoreError,
    Unauthorized,
)
from udl.people.notices import make_access_notice, record_access_notice
from udl.people.records import (
    AccessNoticeKind,
    PasskeyCredential,
    PasswordCredential,
    User,
    UserHandle,
    UserStatus,
)
from udl.plugins.secrets.base import SecretRef, SecretStore

CHALLENGE_LIFETIME: Final = timedelta(minutes=5)
"""How long a passkey challenge works."""

MAX_CHALLENGES: Final = 1024
"""The most pending sign-in challenges kept at once: a new one past this is refused."""

MAX_CLIENT_CHALLENGES: Final = 32
"""The most pending sign-in challenges one client (an IPv6 /64) may have; its oldest goes."""

log = logging.getLogger(__name__)

_JSON: Final = TypeAdapter(JsonObject)
_FAKE_KEY_REF: Final = SecretRef.of("hub", "passkeys", "fake_key")
# (Used only when the hub's secret store is unavailable; one per process.)
_FALLBACK_KEY: Final = secrets.token_bytes(32)

Kind = Literal["registration", "authentication"]

# One lock per (hub database, user), shared by every Passkeys in this process, so two concurrent
# removals cannot both see two passkeys and each remove one.
_LOCKS: WeakValueDictionary[tuple[tuple[tuple[str, str, str], ...], str], asyncio.Lock] = (
    WeakValueDictionary()
)


def b64url(data: bytes) -> str:
    """`data` as unpadded base64url (what WebAuthn's JSON uses)."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64url(text: str) -> bytes:
    """The bytes of unpadded (or padded) base64url `text`."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def origin(settings: Settings) -> str:
    """The origin passkeys must come from: `public_url`'s, or localhost's default."""
    public = settings.public_url
    if public is None:
        return f"http://localhost:{settings.api.port}"
    parts = urlsplit(public)
    return f"{parts.scheme}://{parts.netloc}"


def rp_id(settings: Settings) -> str:
    """The RP ID passkeys are tied to: `public_url`'s host, or `localhost`."""
    public = settings.public_url
    if public is None:
        return "localhost"
    host = urlsplit(public).hostname
    if not host:
        raise ValueError(f"public_url has no host: {public!r}")
    return host


@dataclass(frozen=True)
class _Pending:
    """A challenge waiting for its answer."""

    challenge: bytes
    user: str | None
    kind: Kind
    expires_at: datetime
    client: str | None = None
    session: UUID | None = None


def _client_key(client: str | None) -> str:
    """The pool key for a client address, from `address_key`: IPv6 counts by its /64 and an
    IPv4-mapped IPv6 address as its IPv4 address."""
    if not client:
        return "unknown"
    return address_key(client)


class Passkeys:
    """The hub's passkeys: registration and sign-in options, verification and removal."""

    def __init__(
        self,
        hub: DBManager,
        settings: Settings,
        *,
        clock: Clock | None = None,
        secrets: Callable[[], SecretStore],
    ) -> None:
        self._hub = hub
        self._settings = settings
        self._clock = clock or SystemClock()
        self._secrets = secrets
        self._registration: dict[str, _Pending] = {}
        self._invitations: dict[str, _Pending] = {}
        self._sign_in: dict[str, _Pending] = {}
        self._sign_in_by_client: dict[str, deque[str]] = {}
        self._fake_key_value: bytes | None = None
        self._fake_key_lock = asyncio.Lock()
        self._fake_key_warned = False

    def _database_key(self) -> tuple[tuple[str, str, str], ...]:
        """What identifies the hub's database across managers and Passkeys."""
        connections = self._hub.connections
        if any(connection.plugin == "memory" for connection in connections):
            return (("memory", str(id(self._hub)), ""),)
        return tuple(
            (connection.name, connection.plugin, connection.url) for connection in connections
        )

    def _lock_for(self, user: UserHandle) -> asyncio.Lock:
        key = (self._database_key(), user)
        lock = _LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _LOCKS[key] = lock
        return lock

    @property
    def rp_id(self) -> str:
        return rp_id(self._settings)

    @property
    def origin(self) -> str:
        return origin(self._settings)

    def _prune(self) -> None:
        now = self._clock.now()
        for user, pending in list(self._registration.items()):
            if pending.expires_at <= now:
                del self._registration[user]
        for key, pending in list(self._invitations.items()):
            if pending.expires_at <= now:
                del self._invitations[key]
        for key, pending in list(self._sign_in.items()):
            if pending.expires_at <= now:
                del self._sign_in[key]
        for client, queue in list(self._sign_in_by_client.items()):
            kept = deque(key for key in queue if key in self._sign_in)
            if kept:
                self._sign_in_by_client[client] = kept
            else:
                del self._sign_in_by_client[client]

    def _remember_registration(self, challenge: bytes, user: str) -> None:
        """Keep one pending registration challenge per user; a new one replaces the old."""
        self._prune()
        self._registration[user] = _Pending(
            challenge=challenge,
            user=user,
            kind="registration",
            expires_at=self._clock.now() + CHALLENGE_LIFETIME,
        )

    def _remember_sign_in(
        self, challenge: bytes, user: str | None, client: str, session: UUID | None = None
    ) -> None:
        """Keep a sign-in challenge for `client`; at the pool's cap drop the oldest challenge
        of the client holding the most."""
        self._prune()
        if len(self._sign_in) >= MAX_CHALLENGES and self._sign_in_by_client:
            busiest = max(
                self._sign_in_by_client,
                key=lambda one: len(self._sign_in_by_client[one]),
            )
            queue = self._sign_in_by_client[busiest]
            oldest = queue.popleft()
            self._sign_in.pop(oldest, None)
            if not queue:
                del self._sign_in_by_client[busiest]
        key = b64url(challenge)
        queue = self._sign_in_by_client.setdefault(client, deque())
        while len(queue) >= MAX_CLIENT_CHALLENGES:
            oldest = queue.popleft()
            self._sign_in.pop(oldest, None)
        self._sign_in[key] = _Pending(
            challenge=challenge,
            user=user,
            kind="authentication",
            expires_at=self._clock.now() + CHALLENGE_LIFETIME,
            client=client,
            session=session,
        )
        queue.append(key)

    @staticmethod
    def _credential_challenge(credential: JsonObject) -> bytes:
        try:
            response = credential["response"]
            if not isinstance(response, dict):
                raise ValueError("the response is not an object")
            client_data_json = response["clientDataJSON"]
            if not isinstance(client_data_json, str):
                raise ValueError("clientDataJSON is not a string")
            client_data = parse_client_data_json(unb64url(client_data_json))
            return client_data.challenge
        except Exception as exc:
            raise Unauthorized(
                "The passkey challenge is invalid", hint="Start the passkey flow again."
            ) from exc

    def _take(
        self, credential: JsonObject, kind: Kind, user: str | None, *, session: UUID | None = None
    ) -> _Pending:
        """The pending challenge the credential answers, consumed so it works only once."""
        challenge = self._credential_challenge(credential)
        challenge_key = b64url(challenge)
        pending: _Pending | None = None
        if kind == "registration":
            if user is not None:
                candidate = self._registration.get(user)
                if candidate is not None and candidate.challenge == challenge:
                    pending = self._registration.pop(user, None)
        else:
            pending = self._sign_in.pop(challenge_key, None)
            if pending is not None and pending.client is not None:
                queue = self._sign_in_by_client.get(pending.client)
                if queue is not None:
                    with contextlib.suppress(ValueError):
                        queue.remove(challenge_key)
                    if not queue:
                        self._sign_in_by_client.pop(pending.client, None)
        if pending is None or pending.kind != kind:
            raise Unauthorized(
                "The passkey challenge is unknown or was already used",
                hint="Start the passkey flow again.",
            )
        if pending.expires_at <= self._clock.now():
            raise Unauthorized(
                "The passkey challenge has expired", hint="Start the passkey flow again."
            )
        if user is not None and pending.user is not None and pending.user != user:
            raise Unauthorized(
                "The passkey belongs to another user",
                hint="Sign in as the user this passkey was registered to.",
            )
        if kind == "authentication" and pending.session != session:
            raise Unauthorized(
                "The passkey challenge belongs to another session",
                hint="Start the passkey flow again.",
            )
        return pending

    async def _require_user(self, user: str) -> User:
        found = await self._hub.list_records(User, RecordQuery(where={"handle": user}, limit=1))
        if not found:
            raise DoesNotExist(f"Unknown user {user!r}")
        return found[0]

    async def _require_active_user(self, user: str) -> User:
        found = await self._require_user(user)
        if found.status is not UserStatus.ACTIVE:
            raise NotAllowed("Only an active user can register a passkey")
        return found

    async def _require_signer(self, user: str) -> User:
        try:
            found = await self._require_user(user)
        except DoesNotExist as error:
            raise Unauthorized(f"Unknown user {user!r}") from error
        if found.status is not UserStatus.ACTIVE:
            raise NotAllowed("Only an active user can sign in with a passkey")
        return found

    async def _credentials(
        self, user: str, *, rp: str | None = None, user_id: UUID | None = None
    ) -> list[PasskeyCredential]:
        where: JsonObject = {"user": user}
        if rp is not None:
            where["rp_id"] = rp
        if user_id is not None:
            where["user_id"] = str(user_id)
        return await self._hub.list_records(PasskeyCredential, RecordQuery(where=where))

    async def for_user(
        self,
        user: UserHandle,
        *,
        rp_id: str | None = None,
        user_id: UUID | None = None,
    ) -> list[PasskeyCredential]:
        """The active user's passkeys, optionally only those of one RP ID (or one User id).

        A handle later reused by another person never shows the removed person's passkeys."""
        if user_id is None:
            found = await self._hub.list_records(User, RecordQuery(where={"handle": user}, limit=1))
            if not found:
                return []
            user_id = found[0].id
        return await self._credentials(user, rp=rp_id, user_id=user_id)

    async def get(self, credential_id: str) -> PasskeyCredential | None:
        """The passkey with `credential_id`, if one is stored."""
        found = await self._hub.list_records(
            PasskeyCredential,
            RecordQuery(where={"credential_id": credential_id}, limit=1),
        )
        return found[0] if found else None

    @staticmethod
    def _descriptor(credential: PasskeyCredential) -> PublicKeyCredentialDescriptor:
        transports: list[AuthenticatorTransport] = []
        for value in credential.transports:
            try:
                transports.append(AuthenticatorTransport(value))
            except ValueError:
                continue
        return PublicKeyCredentialDescriptor(
            id=unb64url(credential.credential_id),
            transports=transports or None,
        )

    async def registration_options(self, user: UserHandle) -> JsonObject:
        """The WebAuthn registration options for `user`."""
        found = await self._require_active_user(user)
        challenge = secrets.token_bytes(32)
        existing = await self._credentials(user, rp=self.rp_id, user_id=found.id)
        options = generate_registration_options(
            rp_id=self.rp_id,
            rp_name="udl",
            user_name=user,
            user_id=found.id.bytes,
            user_display_name=user,
            challenge=challenge,
            attestation=AttestationConveyancePreference.NONE,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.PREFERRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=[self._descriptor(credential) for credential in existing],
        )
        self._remember_registration(challenge, user)
        return _JSON.validate_json(options_to_json(options))

    @staticmethod
    def _transports(credential: JsonObject) -> list[str]:
        response = credential.get("response")
        if not isinstance(response, dict):
            return []
        raw = response.get("transports", [])
        if not isinstance(raw, list):
            return []
        return [value for value in raw if isinstance(value, str)]

    async def verify_registration(
        self,
        user: UserHandle,
        credential: JsonObject,
        *,
        name: str = "Passkey",
    ) -> PasskeyCredential:
        """Verify a registration response and store the new passkey."""
        found = await self._require_active_user(user)
        if not 1 <= len(name) <= 100:
            raise ValueError("A passkey's name must be 1 to 100 characters")
        pending = self._take(credential, "registration", user)
        try:
            verified = verify_registration_response(
                credential=credential,
                expected_challenge=pending.challenge,
                expected_rp_id=self.rp_id,
                expected_origin=self.origin,
                require_user_verification=True,
            )
        except InvalidRegistrationResponse as exc:
            raise Unauthorized(f"Passkey registration refused: {exc}") from exc
        if len(verified.credential_id) > 1023:
            raise ValueError("The passkey's credential ID is too long")
        credential_id = b64url(verified.credential_id)
        if await self.get(credential_id) is not None:
            raise DuplicateKey("A passkey with this credential ID is already registered")
        public_key = b64url(verified.credential_public_key)
        if len(public_key) > 4096:
            raise ValueError("The passkey's public key is too long")
        transports = self._transports(credential)
        if len(transports) > 16 or any(len(value) > 64 for value in transports):
            raise ValueError("The passkey's transports are not valid")
        record = PasskeyCredential(
            user=user,
            user_id=found.id,
            credential_id=credential_id,
            public_key=public_key,
            sign_count=verified.sign_count,
            transports=transports,
            name=name,
            rp_id=self.rp_id,
        )
        notice = make_access_notice(
            user=user,
            user_id=found.id,
            what=AccessNoticeKind.PASSKEY_ADDED,
            at=self._clock.now(),
        )
        stored = await self._hub.upsert_records([record, *([notice] if notice is not None else [])])
        created = stored[0]
        if not isinstance(created, PasskeyCredential):
            raise RuntimeError("the created record is not a passkey")
        return created

    async def invitation_registration_options(
        self,
        key: str,
        user_id: UUID,
        handle: str,
        display_name: str,
    ) -> JsonObject:
        """WebAuthn registration options for an invited person, before their user exists.

        The challenge is kept under `key` (the invitation's id), with the prospective user's id."""
        self._prune()
        challenge = secrets.token_bytes(32)
        options = generate_registration_options(
            rp_id=self.rp_id,
            rp_name="udl",
            user_name=handle,
            user_id=user_id.bytes,
            user_display_name=display_name or handle,
            challenge=challenge,
            attestation=AttestationConveyancePreference.NONE,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.PREFERRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=[],
        )
        self._invitations[key] = _Pending(
            challenge=challenge,
            user=None,
            kind="registration",
            expires_at=self._clock.now() + CHALLENGE_LIFETIME,
        )
        return _JSON.validate_json(options_to_json(options))

    async def verify_invitation_registration(
        self,
        key: str,
        user_id: UUID,
        handle: str,
        credential: JsonObject,
        *,
        name: str = "Passkey",
    ) -> PasskeyCredential:
        """Verify an invited person's registration response and return their passkey record
        (not stored: the caller creates the user and passkey together)."""
        if not 1 <= len(name) <= 100:
            raise ValueError("A passkey's name must be 1 to 100 characters")
        pending = self._take_invitation(credential, key)
        try:
            verified = verify_registration_response(
                credential=credential,
                expected_challenge=pending.challenge,
                expected_rp_id=self.rp_id,
                expected_origin=self.origin,
                require_user_verification=True,
            )
        except InvalidRegistrationResponse as exc:
            raise Unauthorized(f"Passkey registration refused: {exc}") from exc
        if len(verified.credential_id) > 1023:
            raise ValueError("The passkey's credential ID is too long")
        credential_id = b64url(verified.credential_id)
        if await self.get(credential_id) is not None:
            raise DuplicateKey("A passkey with this credential ID is already registered")
        public_key = b64url(verified.credential_public_key)
        if len(public_key) > 4096:
            raise ValueError("The passkey's public key is too long")
        transports = self._transports(credential)
        if len(transports) > 16 or any(len(value) > 64 for value in transports):
            raise ValueError("The passkey's transports are not valid")
        return PasskeyCredential(
            user=handle,
            user_id=user_id,
            credential_id=credential_id,
            public_key=public_key,
            sign_count=verified.sign_count,
            transports=transports,
            name=name,
            rp_id=self.rp_id,
        )

    def _take_invitation(self, credential: JsonObject, key: str) -> _Pending:
        challenge = self._credential_challenge(credential)
        pending = self._invitations.get(key)
        if pending is None or pending.challenge != challenge:
            raise Unauthorized(
                "The passkey challenge is unknown or was already used",
                hint="Start the passkey flow again.",
            )
        self._invitations.pop(key, None)
        if pending.expires_at <= self._clock.now():
            raise Unauthorized(
                "The passkey challenge has expired", hint="Start the passkey flow again."
            )
        return pending

    async def _fake_key(self) -> bytes:
        """The hub's own fake-credential key, kept in its secret store so it survives a restart.

        If the store cannot be read or written, use a key for this process instead (so sign-in
        options never fail for that reason) and try the store again next time."""
        if self._fake_key_value is not None:
            return self._fake_key_value
        async with self._fake_key_lock:
            if self._fake_key_value is None:
                try:
                    store = self._secrets()
                    stored = await store.get(_FAKE_KEY_REF)
                    if stored is None:
                        raw = secrets.token_bytes(32)
                        await store.set(_FAKE_KEY_REF, SecretStr(b64url(raw)))
                        self._fake_key_value = raw
                    else:
                        self._fake_key_value = unb64url(stored.get_secret_value())
                except (SecretStoreError, ConfigError) as error:
                    if not self._fake_key_warned:
                        log.warning(
                            "Could not use the hub's secret store for made-up passkeys; "
                            "using a key for this process: %s",
                            error,
                        )
                        self._fake_key_warned = True
                    return _FALLBACK_KEY
        return self._fake_key_value

    def _fake_credential_id(self, user: str, key: bytes) -> str:
        """A stable made-up credential ID for a handle with no passkey (an HMAC of the handle)."""
        return b64url(hmac.new(key, user.encode("utf-8"), hashlib.sha256).digest())

    async def authentication_options(
        self,
        user: UserHandle | None = None,
        *,
        client: str | None = None,
        session: UUID | None = None,
    ) -> JsonObject:
        """The WebAuthn sign-in options, offering only the current host's passkeys.

        A named handle with no passkey here (unknown, inactive, or only passkeys of another host)
        gets a stable made-up credential instead, so an anonymous caller cannot tell whether the
        handle exists."""
        self._prune()
        challenge = secrets.token_bytes(32)
        fake_key = await self._fake_key()
        allow: list[PublicKeyCredentialDescriptor] = []
        if user is not None:
            found = await self._hub.list_records(User, RecordQuery(where={"handle": user}, limit=1))
            active = bool(found) and found[0].status is UserStatus.ACTIVE
            existing = (
                await self._credentials(user, rp=self.rp_id, user_id=found[0].id) if active else []
            )
            if existing:
                allow = [self._descriptor(credential) for credential in existing]
            else:
                allow = [
                    PublicKeyCredentialDescriptor(
                        id=unb64url(self._fake_credential_id(user, fake_key)),
                        transports=[AuthenticatorTransport.INTERNAL],
                    )
                ]
        options = generate_authentication_options(
            rp_id=self.rp_id,
            challenge=challenge,
            allow_credentials=allow,
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        self._remember_sign_in(challenge, user, _client_key(client), session=session)
        return _JSON.validate_json(options_to_json(options))

    async def verify_authentication(
        self, credential: JsonObject, *, session: UUID | None = None
    ) -> PasskeyCredential:
        """Verify a sign-in response, advancing the passkey's signature counter."""
        raw_id = credential.get("id")
        if not isinstance(raw_id, str):
            raise Unauthorized("The passkey response has no credential ID")
        credential_id = raw_id
        record = await self.get(credential_id)
        if record is None or record.rp_id != self.rp_id:
            raise Unauthorized("Unknown passkey", hint="Register this passkey on this hub first.")
        signer = await self._require_signer(record.user)
        if signer.id != record.user_id:
            raise Unauthorized("Unknown passkey", hint="Register this passkey on this hub first.")
        pending = self._take(credential, "authentication", record.user, session=session)
        async with self._lock_for(record.user):
            current = await self.get(credential_id)
            if (
                current is None
                or current.user != record.user
                or current.user_id != signer.id
                or current.rp_id != self.rp_id
            ):
                raise Unauthorized(
                    "Unknown passkey", hint="Register this passkey on this hub first."
                )
            try:
                verified = verify_authentication_response(
                    credential=credential,
                    expected_challenge=pending.challenge,
                    expected_rp_id=self.rp_id,
                    expected_origin=self.origin,
                    credential_public_key=unb64url(current.public_key),
                    credential_current_sign_count=current.sign_count,
                    require_user_verification=True,
                )
            except InvalidAuthenticationResponse as exc:
                raise Unauthorized(f"Passkey sign-in refused: {exc}") from exc
            updated = current.model_copy(
                update={
                    "sign_count": verified.new_sign_count,
                    "last_used_at": self._clock.now(),
                }
            )
            return await self._hub.upsert_record(updated)

    async def _owned(
        self, user: UserHandle, credential_id: str
    ) -> tuple[PasskeyCredential, User] | None:
        """The passkey and its owner when `credential_id` is one of `user`'s."""
        record = await self.get(credential_id)
        found_user = await self._hub.list_records(
            User, RecordQuery(where={"handle": user}, limit=1)
        )
        if (
            record is None
            or record.user != user
            or not found_user
            or record.user_id != found_user[0].id
        ):
            return None
        return record, found_user[0]

    async def rename(self, user: UserHandle, credential_id: str, name: str) -> bool:
        """Rename one of a user's passkeys: False when it is not theirs or not there."""
        if not 1 <= len(name) <= 100:
            raise ValueError("A passkey's name must be 1 to 100 characters")
        async with self._lock_for(user):
            owned = await self._owned(user, credential_id)
            if owned is None:
                return False
            record, _owner = owned
            await self._hub.upsert_record(record.model_copy(update={"name": name}))
            return True

    async def remove(self, user: UserHandle, credential_id: str) -> bool:
        """Remove one of a user's passkeys, refusing to remove their last way to sign in."""
        async with self._lock_for(user):
            owned = await self._owned(user, credential_id)
            if owned is None:
                return False
            record, owner = owned
            passkeys = await self._credentials(user, rp=self.rp_id, user_id=owner.id)
            password = await self._hub.list_records(
                PasswordCredential,
                RecordQuery(where={"user": user, "user_id": owner.id}, limit=1),
            )
            if len(passkeys) <= 1 and not password:
                raise NotAllowed(
                    "A user must keep a way to sign in: this is their last passkey and they "
                    "have no password",
                    hint="Add another passkey or a password before removing this one.",
                )
            removed = await self._hub.delete_record(PasskeyCredential, record.id)
            if removed:
                try:
                    await record_access_notice(
                        self._hub,
                        user=user,
                        user_id=owner.id,
                        what=AccessNoticeKind.PASSKEY_REMOVED,
                        at=self._clock.now(),
                    )
                except Exception:
                    log.exception("Writing an access notice for %r failed", user)
            return removed
