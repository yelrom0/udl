"""
--------------
- records.py -
--------------

People records (RecordScope.HUB): the hub's users, their memberships of workspaces and the
invitations that bring them in (32.1). They live in the hub's database, never in a workspace's.
"""

# System Imports
import hashlib
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Final, Literal, Self
from uuid import UUID

# Package Imports
from pydantic import AwareDatetime, Field, StringConstraints, field_validator

# Local Imports
from udl.auth.passwords import hash_password
from udl.auth.recovery import generate_recovery_codes, hash_recovery_code
from udl.db.models import JsonObject, utcnow
from udl.db.records import Name, Record, RecordScope, SyncRule
from udl.hub.records import WorkspaceName
from udl.plugins.secrets.base import SecretRef

USER_HANDLE_PATTERN = r"^[a-z0-9][a-z0-9_-]{1,38}$"
"""A user's handle: 2 to 39 lowercase letters, digits, `_` and `-`."""

type UserHandle = Annotated[str, StringConstraints(pattern=USER_HANDLE_PATTERN)]
"""What a person is called on a hub (lowercase, and unique)."""

INVITE_LIFETIME = timedelta(days=7)
"""How long an invitation works."""

RESET_LIFETIME = timedelta(hours=24)
"""How long a sign-in reset link works."""

OAUTH_ACCESS_PREFIX: Final = "udl_oat_"
"""What every OAuth access token starts with."""

OAUTH_REFRESH_PREFIX: Final = "udl_ort_"
"""What every OAuth refresh token starts with: `udl_ort_<family>.<secret>`."""

PREFERENCE_KEY_PATTERN: Final = r"^[a-z0-9._-]{1,80}$"
"""What a web UI preference is keyed by: lowercase letters, digits, `.`, `_` and `-`."""

type PreferenceKey = Annotated[str, StringConstraints(pattern=PREFERENCE_KEY_PATTERN)]
"""The key of one web UI preference (at most 80 characters)."""

TOKEN_PREFIX: Final = "udl_pat_"  # noqa: S105 - (a prefix, not a key)
"""What every personal access token starts with."""

TOKEN_PREFIX_PATTERN: Final = r"^udl_pat_[A-Za-z0-9_-]{8}$"  # noqa: S105
"""A token's shown prefix: `udl_pat_` and eight characters."""

TOKEN_HASH_PATTERN: Final = r"^[0-9a-f]{64}$"  # noqa: S105
"""A token's stored hash: its SHA-256 in hex."""

DEFAULT_TOKEN_LIFETIME = timedelta(days=90)
"""How long a personal token lasts when its expiry is not given."""

MAX_TOKEN_LIFETIME = timedelta(days=365)
"""The longest a personal token may last unless a hub admin makes it longer."""

type TokenScope = Literal["read", "write", "admin"]
"""What a personal token may do: read, write, or administer."""

_SCOPE_LEVEL: Final[dict[TokenScope, int]] = {"read": 0, "write": 1, "admin": 2}
"""The scope ladder: a wider scope includes the narrower ones."""

type TokenPrefix = Annotated[str, StringConstraints(pattern=TOKEN_PREFIX_PATTERN)]
"""The shown prefix of a personal token (`udl_pat_` and eight characters)."""

type TokenHash = Annotated[str, StringConstraints(pattern=TOKEN_HASH_PATTERN)]
"""The SHA-256 (hex) of a personal token's whole value."""


def _lower_email(value: str | None) -> str | None:
    """An email address as it is stored: trimmed and lowercased (None when empty or absent)."""
    if value is None:
        return None
    return value.strip().lower() or None


class UserStatus(StrEnum):
    """Where a user's account is: invited, serving, locked by failed sign-ins, or disabled."""

    INVITED = "invited"
    ACTIVE = "active"
    LOCKED = "locked"
    DISABLED = "disabled"


class Role(StrEnum):
    """What a member of a workspace may do there."""

    OWNER = "owner"
    ADMIN = "admin"
    MEMBER = "member"
    GUEST = "guest"


class ProjectRole(StrEnum):
    """What a person may do in one orch project."""

    GUEST = "guest"
    VIEWER = "viewer"
    CONTRIBUTOR = "contributor"
    MAINTAINER = "maintainer"


class User(Record):
    """A person with an account on a hub."""

    kind = "user"
    indexed = ("handle", "email", "status", "default_workspace")
    unique = (("handle",), ("email",))
    scope = RecordScope.HUB

    handle: UserHandle
    display_name: str = ""
    email: str | None = None
    status: UserStatus = UserStatus.INVITED
    hub_admin: bool = False
    default_workspace: WorkspaceName | None = None

    @field_validator("email", mode="after")
    @classmethod
    def _normalize_email(cls, value: str | None) -> str | None:
        return _lower_email(value)

    @classmethod
    def example(cls) -> Self:
        return cls(
            handle="alice",
            display_name="Alice",
            email="alice@example.com",
            status=UserStatus.ACTIVE,
            hub_admin=True,
            default_workspace="default",
        )


class Membership(Record):
    """A user's role in a workspace. A workspace always keeps at least one owner."""

    kind = "membership"
    indexed = ("user", "workspace", "role")
    unique = (("user", "workspace"),)
    scope = RecordScope.HUB

    user: UserHandle
    workspace: WorkspaceName
    role: Role

    @classmethod
    def example(cls) -> Self:
        return cls(user="alice", workspace="acme", role=Role.OWNER)


class Invite(Record):
    """An invitation to join a workspace, for an email address; it lasts seven days."""

    kind = "invite"
    indexed = ("workspace", "role", "email", "token_hash", "expires_at", "created_by", "used_by")
    unique = (("token_hash",),)
    scope = RecordScope.HUB

    workspace: WorkspaceName
    role: Role
    email: str
    token_hash: str
    expires_at: AwareDatetime = Field(default_factory=lambda: utcnow() + INVITE_LIFETIME)
    created_by: UserHandle
    used_by: UserHandle | None = None
    hub_admin: bool = False

    @field_validator("email", mode="after")
    @classmethod
    def _normalize_email(cls, value: str) -> str:
        normalized = _lower_email(value)
        if normalized is None:
            raise ValueError("An invite needs an email address")
        return normalized

    @classmethod
    def example(cls) -> Self:
        return cls(
            workspace="acme",
            role=Role.MEMBER,
            email="bob@example.com",
            token_hash=hashlib.sha256(b"example-invite-token").hexdigest(),
            created_by="admin",
        )


class SignInReset(Record):
    """A link that lets a person replace their sign-in methods and sign in (32.16): it lasts
    24 hours, is stored only as a hash, and is refused once used or when its sender loses
    hub.admin."""

    kind = "sign_in_reset"
    indexed = ("user", "user_id", "token_hash", "expires_at", "created_by", "used")
    unique = (("token_hash",),)
    scope = RecordScope.HUB

    user: UserHandle
    user_id: UUID
    token_hash: TokenHash
    expires_at: AwareDatetime = Field(default_factory=lambda: utcnow() + RESET_LIFETIME)
    created_by: UserHandle
    used: bool = False

    @classmethod
    def example(cls) -> Self:
        return cls(
            user="alice",
            user_id=UUID("00000000-0000-0000-0000-000000000001"),
            token_hash=hashlib.sha256(b"example-reset-token").hexdigest(),
            created_by="admin",
        )


class PersonSession(Record):
    """A person's signed-in browser (32.4): the SHA-256 of its 256-bit session token, the
    user it belongs to, and when it was last used and expires. It slides for 12 hours at a
    time and never past 30 days from creation."""

    kind = "person_session"
    indexed = ("user", "user_id", "token_hash", "expires_at")
    unique = (("token_hash",),)
    scope = RecordScope.HUB

    user: UserHandle
    user_id: UUID
    token_hash: TokenHash
    expires_at: AwareDatetime
    last_seen_at: AwareDatetime
    ip: str = Field(default="", max_length=64)
    user_agent: str = Field(default="", max_length=80)
    signed_in_with: str | None = None
    confirmed_at: AwareDatetime | None = None

    @classmethod
    def example(cls) -> Self:
        now = datetime(2026, 1, 1, tzinfo=UTC)
        return cls.model_validate(
            {
                "user": "alice",
                "user_id": "00000000-0000-0000-0000-000000000001",
                "token_hash": hashlib.sha256(b"example-session-token").hexdigest(),
                "expires_at": now + timedelta(hours=12),
                "last_seen_at": now,
                "ip": "203.0.113.5",
                "user_agent": "Firefox on Linux",
            }
        )


class PersonPreference(Record):
    """What one person's browser remembers about the web UI (45.6), kept in the hub's database
    by the person's user_id so it follows them to another browser and workspace."""

    kind = "person_preference"
    indexed = ("user_id", "key")
    unique = (("user_id", "key"),)
    scope = RecordScope.HUB
    sync = SyncRule.NEVER

    user_id: UUID
    key: PreferenceKey
    value: JsonObject = Field(default_factory=dict)

    @classmethod
    def example(cls) -> Self:
        return cls(
            user_id=UUID("00000000-0000-0000-0000-000000000001"),
            key="menu.favourites",
            value={"entries": ["sites"]},
        )


class AccessToken(Record):
    """A personal access token (32.5), stored hashed: only its prefix and SHA-256 are kept, so
    the token itself is shown once, when it is issued. A token may be limited to some of its
    user's workspaces, to some scopes, and expires at `expires_at`; revoking deletes it and it
    stops working at once."""

    kind = "access_token"
    indexed = ("user", "user_id", "prefix", "hash")
    unique = (("hash",),)
    scope = RecordScope.HUB

    user: UserHandle
    user_id: UUID
    name: Name
    prefix: TokenPrefix
    hash: TokenHash
    workspaces: list[WorkspaceName] | None = None
    """The workspaces it may be used in (None: all of its user's)."""
    scopes: list[TokenScope] = Field(min_length=1)
    """What it may do: read, write or admin (a wider scope includes the narrower ones)."""
    expires_at: AwareDatetime = Field(default_factory=lambda: utcnow() + DEFAULT_TOKEN_LIFETIME)
    """When it stops working (90 days after creation by default)."""
    last_used_at: AwareDatetime | None = None
    """When it was last used successfully, if it has been."""

    def allows(
        self,
        *,
        workspace: WorkspaceName | None = None,
        scope: TokenScope | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Whether this token may be used for `workspace` and `scope` at `now` (default: now).

        A workspace or scope of None asks no question about that limit."""
        current = now or utcnow()
        if current >= self.expires_at:
            return False
        if (
            workspace is not None
            and self.workspaces is not None
            and workspace not in self.workspaces
        ):
            return False
        if scope is not None:
            widest = max((_SCOPE_LEVEL[one] for one in self.scopes), default=-1)
            if widest < _SCOPE_LEVEL[scope]:
                return False
        return True

    @classmethod
    def example(cls) -> Self:
        return cls(
            user="alice",
            user_id=UUID("00000000-0000-0000-0000-000000000001"),
            name="laptop",
            prefix="udl_pat_AbCdEfGh",
            hash=hashlib.sha256(b"udl_pat_example").hexdigest(),
            workspaces=["acme"],
            scopes=["read"],
            expires_at=utcnow() + DEFAULT_TOKEN_LIFETIME,
        )


class PasswordCredential(Record):
    """A user's password: only its argon2id hash is stored, never the password itself, and the
    User's id ties it to that user (a handle later reused by someone else does not inherit it)."""

    kind = "password_credential"
    indexed = ("user", "user_id")
    unique = (("user_id",),)
    scope = RecordScope.HUB

    user: UserHandle
    user_id: UUID
    hash: Annotated[str, Field(min_length=1)]

    @classmethod
    def example(cls) -> Self:
        return cls(
            user="alice",
            user_id=UUID("00000000-0000-0000-0000-000000000001"),
            hash=hash_password("example password"),
        )


class PasskeyCredential(Record):
    """A user's WebAuthn passkey (32.3): its credential ID and COSE public key, the RP ID it
    was registered for, its signature counter and the transports it can use. The User's id
    ties it to that user (a handle later reused by someone else does not inherit it)."""

    kind = "passkey_credential"
    indexed = ("user", "user_id", "rp_id", "credential_id")
    unique = (("credential_id",),)
    scope = RecordScope.HUB

    user: UserHandle
    user_id: UUID
    credential_id: Annotated[str, Field(min_length=1, max_length=1364)]
    public_key: Annotated[str, Field(min_length=1, max_length=4096)]
    sign_count: Annotated[int, Field(ge=0)] = 0
    transports: Annotated[list[Annotated[str, Field(max_length=64)]], Field(max_length=16)] = Field(
        default_factory=list
    )
    name: Annotated[str, Field(min_length=1, max_length=100)] = "Passkey"
    rp_id: str
    last_used_at: AwareDatetime | None = None

    @classmethod
    def example(cls) -> Self:
        return cls(
            user="alice",
            user_id=UUID("00000000-0000-0000-0000-000000000001"),
            credential_id="AQIDBA",
            public_key="oWJhZ2Vjb2Rl",
            sign_count=1,
            transports=["internal"],
            name="Laptop",
            rp_id="hub.example.com",
        )


class TotpCredential(Record):
    """A user's TOTP second factor: its secret lives in the hub's secret store, and `confirmed`
    becomes true on the first good code; `last_step` refuses a code used again. The hashes of
    the user's ten recovery codes are kept here too, each removed when it is used."""

    kind = "totp_credential"
    indexed = ("user", "user_id", "confirmed")
    unique = (("user_id",),)
    scope = RecordScope.HUB

    user: UserHandle
    user_id: UUID
    secret: SecretRef
    confirmed: bool = False
    last_step: int | None = None
    recovery_hashes: list[str] = Field(default_factory=list)

    @classmethod
    def example(cls) -> Self:
        return cls(
            user="alice",
            user_id=UUID("00000000-0000-0000-0000-000000000001"),
            secret=SecretRef.of("hub", "auth", "alice", "totp"),
            confirmed=True,
            last_step=1,
            recovery_hashes=[hash_recovery_code(code) for code in generate_recovery_codes()],
        )


class OAuthClientSource(StrEnum):
    """Where an OAuth client's metadata came from."""

    DOCUMENT = "document"
    REGISTERED = "registered"


class OAuthClient(Record):
    """An OAuth client (32.9): a document client (CIMD) or one registered through
    `/oauth/register`, with its redirect addresses and whether an admin has allowed it."""

    kind = "oauth_client"
    indexed = ("client_id", "source", "approved", "last_used_at")
    unique = (("client_id",),)
    scope = RecordScope.HUB

    client_id: Annotated[str, Field(min_length=1, max_length=2048)]
    name: Annotated[str, Field(max_length=80)] = ""
    redirect_uris: Annotated[list[str], Field(min_length=1, max_length=20)]
    source: OAuthClientSource
    approved: bool = False
    last_used_at: AwareDatetime | None = None

    @classmethod
    def example(cls) -> Self:
        return cls(
            client_id="https://client.example/oauth/client.json",
            name="Example client",
            redirect_uris=["http://localhost:12345/callback"],
            source=OAuthClientSource.DOCUMENT,
            approved=True,
        )


class OAuthGrant(Record):
    """An OAuth grant (32.9): one person, client, workspace and MCP resource, with the hashes
    of its current access token and its rotating refresh token's family and secret."""

    kind = "oauth_grant"
    indexed = (
        "user_id",
        "client_id",
        "workspace",
        "family_hash",
        "access_hash",
        "refresh_hash",
        "access_expires_at",
        "refresh_expires_at",
    )
    unique = (("family_hash",), ("access_hash",), ("refresh_hash",))
    scope = RecordScope.HUB

    user_id: UUID
    client_id: Annotated[str, Field(min_length=1, max_length=2048)]
    workspace: WorkspaceName
    scopes: Annotated[list[TokenScope], Field(min_length=1)]
    resource: Annotated[str, Field(min_length=1, max_length=2048)]
    access_hash: TokenHash
    access_expires_at: AwareDatetime
    refresh_hash: TokenHash
    refresh_expires_at: AwareDatetime
    family_hash: TokenHash
    last_used_at: AwareDatetime | None = None

    @classmethod
    def example(cls) -> Self:
        now = datetime(2026, 1, 1, tzinfo=UTC)
        return cls(
            user_id=UUID("00000000-0000-0000-0000-000000000001"),
            client_id="https://client.example/oauth/client.json",
            workspace="acme",
            scopes=["read", "write"],
            resource="https://hub.example.com/w/acme/mcp",
            access_hash=hashlib.sha256(b"example-access").hexdigest(),
            access_expires_at=now + timedelta(hours=1),
            refresh_hash=hashlib.sha256(b"example-refresh").hexdigest(),
            refresh_expires_at=now + timedelta(days=30),
            family_hash=hashlib.sha256(b"example-family").hexdigest(),
        )


class AccessNoticeKind(StrEnum):
    """What kind of change to a person's access a notice is about."""

    PASSKEY_ADDED = "passkey_added"
    PASSKEY_REMOVED = "passkey_removed"
    SIGN_IN_RESET = "sign_in_reset"
    MEMBER_ADDED = "member_added"
    ROLE_CHANGED = "role_changed"
    MEMBER_REMOVED = "member_removed"
    HUB_ADMIN_GIVEN = "hub_admin_given"
    HUB_ADMIN_TAKEN = "hub_admin_taken"


class AccessNotice(Record):
    """A change somebody else made to a person's access, for them to see in udl (32.28)."""

    kind = "access_notice"
    indexed = ("user_id", "what", "workspace", "seen_at", "at")
    scope = RecordScope.HUB

    user_id: UUID
    what: AccessNoticeKind
    workspace: WorkspaceName | None = None
    by: str
    at: AwareDatetime = Field(default_factory=utcnow)
    seen_at: AwareDatetime | None = None

    @classmethod
    def example(cls) -> Self:
        return cls(
            user_id=UUID("00000000-0000-0000-0000-000000000001"),
            what=AccessNoticeKind.MEMBER_ADDED,
            workspace="acme",
            by="admin",
        )
