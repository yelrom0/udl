"""
---------------------------
- test_people_operations.py -
---------------------------

The hub's people operations (32.10): who you are, a workspace's users and invitations,
memberships, your sessions and personal tokens, through HubOperations.call.
"""

# System Imports
import asyncio
import hashlib
import logging
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, overload
from uuid import UUID, uuid4

# Package Imports
import pytest
from pydantic import BaseModel

# Local Imports
from support.clock import FakeClock
from support.databases import BatchRecordingSQLite
from support.engine import settings
from support.orch import orch_registry
from support.people import BROWSER_ONLY_OPERATIONS
from udl.config import Settings
from udl.core.jobs import InstanceLock
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.records import Record, RecordQuery
from udl.errors import (
    AlreadyExists,
    ConfigError,
    ConfirmationRequired,
    DatabaseError,
    DoesNotExist,
    NotAllowed,
)
from udl.hub.config import HubSettings
from udl.hub.operations import DeleteWorkspaceRequest, HubOperations
from udl.hub.records import Workspace
from udl.hub.services import WorkspaceServices
from udl.people.operations import (
    AccessNoticeList,
    AccessNoticesSeen,
    CreateTokenRequest,
    DeleteOAuthClientRequest,
    DisableUserRequest,
    EnableUserRequest,
    GetMeRequest,
    GetUserRequest,
    InviteLink,
    InviteList,
    InviteRevoked,
    InviteUserRequest,
    ListAccessNoticesRequest,
    ListInvitesRequest,
    ListMySessionsRequest,
    ListOAuthClientsRequest,
    ListOAuthGrantsRequest,
    ListTokensRequest,
    ListUsersRequest,
    MarkAccessNoticesSeenRequest,
    Me,
    MemberRemoved,
    OAuthClientDeleted,
    OAuthClientList,
    OAuthClientSummary,
    OAuthGrantList,
    OAuthGrantRevoked,
    RemoveMemberRequest,
    ResetSignInRequest,
    RevokeInviteRequest,
    RevokeOAuthGrantRequest,
    RevokeSessionRequest,
    RevokeTokenRequest,
    SessionList,
    SessionRevoked,
    SetHubAdminRequest,
    SetMembershipRequest,
    SetOAuthClientRequest,
    SignInResetLink,
    TokenIssued,
    TokenList,
    TokenRevoked,
    UserList,
    UserSummary,
)
from udl.people.principals import OWNER, Principal, PrincipalKind, current_principal
from udl.people.records import (
    RESET_LIFETIME,
    AccessNotice,
    AccessNoticeKind,
    AccessToken,
    Invite,
    Membership,
    OAuthClient,
    OAuthClientSource,
    OAuthGrant,
    PersonSession,
    ProjectRole,
    Role,
    SignInReset,
    User,
    UserStatus,
)
from udl.people.sessions import PersonSessions
from udl.people.tokens import AccessTokens
from udl.plugins.apps.orch.records import Project, ProjectMember
from udl.plugins.registry import DATABASES, PluginRegistry


def plugins() -> PluginRegistry:
    found = orch_registry()
    found.register(DATABASES, BatchRecordingSQLite)
    return found


def hub_config(tmp_path: Path) -> Settings:
    hub = HubSettings.model_validate(
        {
            "enabled": True,
            "public_url": "https://hub.example",
            "db": [
                {
                    "name": "hub",
                    "plugin": "sqlite",
                    "url": f"sqlite:///{tmp_path / 'hub.db'}",
                    "primary": True,
                }
            ],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
            "max_active_runtimes": 10,
        }
    )
    return settings(tmp_path, hub=hub)


class Hub:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.clock = FakeClock()
        self.registry = plugins()
        self.settings = hub_config(tmp_path)
        self.calls = 0
        self.services: WorkspaceServices | None = None
        self.ops: HubOperations | None = None

    def make_service(self, config: Settings) -> UDLService:
        self.calls += 1
        return UDLService(
            config,
            registry=self.registry,
            clock=self.clock,
            lock=InstanceLock(self.tmp_path / f"lock-{self.calls}"),
            progress_interval=0,
        )

    async def open(self) -> HubOperations:
        services = WorkspaceServices(
            self.settings,
            registry=self.registry,
            clock=self.clock,
            make_service=self.make_service,
        )
        await services.hub.connect()
        for name in ("default", "a", "b"):
            await services.hub.upsert_record(Workspace(name=name))
        self.services = services
        self.ops = HubOperations(services)
        return self.ops

    @property
    def db(self) -> DBManager:
        assert self.services is not None
        return self.services.hub

    @property
    def plugin(self) -> BatchRecordingSQLite:
        found = self.db.database(self.db.primary)
        assert isinstance(found, BatchRecordingSQLite)
        return found

    async def close(self) -> None:
        if self.services is not None:
            await self.services.close_all()
            await self.services.hub.close()


@pytest.fixture
def hub(tmp_path: Path) -> Iterator[Hub]:
    found = Hub(tmp_path)
    asyncio.run(found.open())
    yield found
    asyncio.run(found.close())


@contextmanager
def as_who(who: Principal) -> Generator[None]:
    token = current_principal.set(who)
    try:
        yield
    finally:
        current_principal.reset(token)


def user_who(name: str, workspace: str | None = "a", **fields: object) -> Principal:
    return Principal.model_validate(
        {"kind": PrincipalKind.USER, "name": name, "workspace": workspace, **fields}
    )


async def add_user(hub: Hub, handle: str, role: Role | None = None, **fields: object) -> User:
    assert hub.ops is not None
    user = await hub.db.upsert_record(
        User.model_validate(
            {
                "handle": handle,
                "email": f"{handle}@example.com",
                "status": UserStatus.ACTIVE,
                **fields,
            }
        )
    )
    if role is not None:
        await hub.db.upsert_record(Membership(user=handle, workspace="a", role=role))
    return user


@overload
async def call(
    hub: Hub, name: Literal["get_me"], request: GetMeRequest, who: Principal | None = None
) -> Me: ...


@overload
async def call(
    hub: Hub,
    name: Literal["list_users"],
    request: ListUsersRequest,
    who: Principal | None = None,
) -> UserList: ...


@overload
async def call(
    hub: Hub, name: Literal["get_user"], request: GetUserRequest, who: Principal | None = None
) -> UserSummary: ...


@overload
async def call(
    hub: Hub,
    name: Literal["invite_user"],
    request: InviteUserRequest,
    who: Principal | None = None,
) -> InviteLink: ...


@overload
async def call(
    hub: Hub,
    name: Literal["list_invites"],
    request: ListInvitesRequest,
    who: Principal | None = None,
) -> InviteList: ...


@overload
async def call(
    hub: Hub,
    name: Literal["revoke_invite"],
    request: RevokeInviteRequest,
    who: Principal | None = None,
) -> InviteRevoked: ...


@overload
async def call(
    hub: Hub,
    name: Literal["reset_sign_in"],
    request: ResetSignInRequest,
    who: Principal | None = None,
) -> SignInResetLink: ...


@overload
async def call(
    hub: Hub,
    name: Literal["set_membership"],
    request: SetMembershipRequest,
    who: Principal | None = None,
) -> Membership: ...


@overload
async def call(
    hub: Hub,
    name: Literal["remove_member"],
    request: RemoveMemberRequest,
    who: Principal | None = None,
) -> MemberRemoved: ...


@overload
async def call(
    hub: Hub,
    name: Literal["disable_user"],
    request: DisableUserRequest,
    who: Principal | None = None,
) -> UserSummary: ...


@overload
async def call(
    hub: Hub,
    name: Literal["enable_user"],
    request: EnableUserRequest,
    who: Principal | None = None,
) -> UserSummary: ...


@overload
async def call(
    hub: Hub,
    name: Literal["set_hub_admin"],
    request: SetHubAdminRequest,
    who: Principal | None = None,
) -> UserSummary: ...


@overload
async def call(
    hub: Hub,
    name: Literal["list_my_sessions"],
    request: ListMySessionsRequest,
    who: Principal | None = None,
) -> SessionList: ...


@overload
async def call(
    hub: Hub,
    name: Literal["list_access_notices"],
    request: ListAccessNoticesRequest,
    who: Principal | None = None,
) -> AccessNoticeList: ...


@overload
async def call(
    hub: Hub,
    name: Literal["mark_access_notices_seen"],
    request: MarkAccessNoticesSeenRequest,
    who: Principal | None = None,
) -> AccessNoticesSeen: ...


@overload
async def call(
    hub: Hub,
    name: Literal["revoke_session"],
    request: RevokeSessionRequest,
    who: Principal | None = None,
) -> SessionRevoked: ...


@overload
async def call(
    hub: Hub,
    name: Literal["list_tokens"],
    request: ListTokensRequest,
    who: Principal | None = None,
) -> TokenList: ...


@overload
async def call(
    hub: Hub,
    name: Literal["create_token"],
    request: CreateTokenRequest,
    who: Principal | None = None,
) -> TokenIssued: ...


@overload
async def call(
    hub: Hub,
    name: Literal["revoke_token"],
    request: RevokeTokenRequest,
    who: Principal | None = None,
) -> TokenRevoked: ...


@overload
async def call(
    hub: Hub, name: str, request: BaseModel, who: Principal | None = None
) -> BaseModel: ...


async def _confirmed_session(hub: Hub, who: Principal) -> Principal:
    """Give a synthetic browser caller a confirmed session, as a real browser has (32.27)."""
    now = hub.clock.now()
    session = await hub.db.upsert_record(
        PersonSession(
            user=who.name,
            user_id=who.user_id or uuid4(),
            token_hash=hashlib.sha256(str(uuid4()).encode()).hexdigest(),
            expires_at=now + timedelta(hours=12),
            last_seen_at=now,
            confirmed_at=now,
            signed_in_with="password",
        )
    )
    return who.model_copy(update={"credential": str(session.id)})


async def call(hub: Hub, name: str, request: BaseModel, who: Principal | None = None) -> BaseModel:
    assert hub.ops is not None
    caller = who or OWNER
    from udl.hub.operations import hub_operations

    if (
        hub_operations()[name].hints.browser_only
        and caller.kind is PrincipalKind.USER
        and caller.scopes is None
        and caller.credential is None
    ):
        caller = await _confirmed_session(hub, caller)
    with as_who(caller):
        return await hub.ops.call(name, request)


async def test_the_owner_gets_me_and_has_no_personal_account(hub: Hub) -> None:
    me = await call(hub, "get_me", GetMeRequest())
    assert me.kind is PrincipalKind.OWNER
    assert me.name == "owner"
    assert me.hub_admin

    with pytest.raises(NotAllowed, match="personal account"):
        await call(hub, "create_token", CreateTokenRequest(name="laptop"))
    listed = await call(hub, "list_tokens", ListTokensRequest())
    assert listed.tokens == []


async def test_a_workspace_admin_manages_users_and_invites_in_their_workspace_only(
    hub: Hub,
) -> None:
    await add_user(hub, "alice", Role.ADMIN)
    await add_user(hub, "bob", Role.OWNER)
    await add_user(hub, "carol", Role.MEMBER)
    alice = user_who("alice", "a")

    listed = await call(hub, "list_users", ListUsersRequest(workspace="a"), alice)
    assert [one.handle for one in listed.users] == ["alice", "bob", "carol"]
    root = user_who("root", "a", hub_admin=True)
    shown = await call(hub, "get_user", GetUserRequest(user="carol"), root)
    assert shown.email == "carol@example.com"
    with pytest.raises(NotAllowed):
        await call(hub, "get_user", GetUserRequest(user="carol"), alice)

    # (Alice is not a member of b, so b is a workspace she cannot see.)
    with pytest.raises(DoesNotExist):
        await call(
            hub,
            "invite_user",
            InviteUserRequest(workspace="b", email="new@example.com"),
            alice,
        )

    invited = await call(
        hub,
        "invite_user",
        InviteUserRequest(workspace="a", email="New@Example.com", role=Role.MEMBER),
        alice,
    )
    assert invited.email == "new@example.com"
    assert invited.link.startswith("https://hub.example/ui/invite#")
    token = invited.link.split("#", 1)[1]
    assert hub.ops is not None
    invites = await hub.db.list_records(Invite, RecordQuery())
    assert len(invites) == 1
    assert invites[0].token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert invites[0].created_by == "alice"

    # (A plain member cannot invite or list invitations.)
    with pytest.raises(NotAllowed):
        await call(
            hub,
            "invite_user",
            InviteUserRequest(workspace="a", email="other@example.com"),
            user_who("carol", "a"),
        )
    with pytest.raises(NotAllowed):
        await call(hub, "list_invites", ListInvitesRequest(workspace="a"), user_who("carol", "a"))

    listed_invites = await call(hub, "list_invites", ListInvitesRequest(workspace="a"), alice)
    assert [one.email for one in listed_invites.invites] == ["new@example.com"]
    revoked = await call(
        hub,
        "revoke_invite",
        RevokeInviteRequest(workspace="a", invite_id=invited.id),
        alice,
    )
    assert revoked.revoked is True
    assert await call(hub, "list_invites", ListInvitesRequest(workspace="a"), alice) == type(
        listed_invites
    )(invites=[])


async def test_only_a_workspace_owner_may_invite_or_change_an_owner(hub: Hub) -> None:
    await add_user(hub, "alice", Role.ADMIN)
    await add_user(hub, "bob", Role.OWNER)
    await add_user(hub, "carol", Role.MEMBER)
    alice = user_who("alice", "a")

    with pytest.raises(NotAllowed):
        await call(
            hub,
            "invite_user",
            InviteUserRequest(workspace="a", email="owner@example.com", role=Role.OWNER),
            alice,
        )
    with pytest.raises(NotAllowed):
        await call(
            hub,
            "set_membership",
            SetMembershipRequest(workspace="a", user="carol", role=Role.OWNER),
            alice,
        )
    with pytest.raises(NotAllowed, match=r"hub\.admin"):
        await call(
            hub,
            "invite_user",
            InviteUserRequest(
                workspace="a", email="root2@example.com", role=Role.MEMBER, hub_admin=True
            ),
            alice,
        )
    with pytest.raises(NotAllowed):
        await call(
            hub,
            "remove_member",
            RemoveMemberRequest(workspace="a", user="bob"),
            alice,
        )

    # (A hub admin may do all of these in any workspace.)
    root = user_who("root", "a", hub_admin=True)
    invited = await call(
        hub,
        "invite_user",
        InviteUserRequest(workspace="a", email="owner@example.com", role=Role.OWNER),
        root,
    )
    assert invited.role is Role.OWNER
    updated = await call(
        hub,
        "set_membership",
        SetMembershipRequest(workspace="a", user="carol", role=Role.ADMIN),
        root,
    )
    assert updated.role is Role.ADMIN


async def test_removing_a_member_forgets_their_project_roles(hub: Hub) -> None:
    await add_user(hub, "alice", Role.MEMBER)
    await add_user(hub, "bob", Role.OWNER)
    assert hub.services is not None
    service = await hub.services.get("a")
    await service.db.upsert_record(Project(name="p", title="P"))
    await service.db.upsert_record(
        ProjectMember(project="p", user="alice", role=ProjectRole.CONTRIBUTOR)
    )

    removed = await call(
        hub, "remove_member", RemoveMemberRequest(workspace="a", user="alice"), user_who("bob")
    )
    assert removed.removed is True
    assert await service.db.list_records(ProjectMember, RecordQuery()) == []
    assert hub.ops is not None
    assert await hub.db.list_records(Membership, RecordQuery(where={"user": "alice"})) == []


async def test_inviting_an_existing_email_is_refused(hub: Hub) -> None:
    await add_user(hub, "alice", Role.ADMIN)
    with pytest.raises(AlreadyExists):
        await call(
            hub,
            "invite_user",
            InviteUserRequest(workspace="a", email="alice@example.com"),
            user_who("alice"),
        )


async def test_reset_sign_in_makes_a_one_use_link_that_replaces_the_previous(
    hub: Hub,
) -> None:
    await add_user(hub, "alice", Role.MEMBER)
    root = user_who("root", "a", hub_admin=True)
    first = await call(hub, "reset_sign_in", ResetSignInRequest(user="alice"), root)
    assert first.user == "alice"
    assert first.link.startswith("https://hub.example/ui/reset#")
    token = first.link.split("#", 1)[1]
    reset = (await hub.db.list_records(SignInReset, RecordQuery()))[0]
    assert reset.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert reset.created_by == "root"
    assert reset.expires_at == hub.clock.now() + RESET_LIFETIME
    assert reset.used is False

    second = await call(hub, "reset_sign_in", ResetSignInRequest(user="alice"), root)
    resets = await hub.db.list_records(SignInReset, RecordQuery())
    assert [one.id for one in resets] == [second.id]
    assert resets[0].token_hash != reset.token_hash

    # (A new link replaces every earlier one, used or not.)
    await hub.db.upsert_record(resets[0].model_copy(update={"used": True}))
    third = await call(hub, "reset_sign_in", ResetSignInRequest(user="alice"), root)
    assert [one.id for one in await hub.db.list_records(SignInReset, RecordQuery())] == [third.id]

    with pytest.raises(NotAllowed):
        await call(hub, "reset_sign_in", ResetSignInRequest(user="alice"), user_who("alice", "a"))

    owner = await call(hub, "reset_sign_in", ResetSignInRequest(user="alice"))
    assert owner.user == "alice"

    await add_user(hub, "bob", Role.MEMBER)
    await call(hub, "disable_user", DisableUserRequest(user="bob"), root)
    with pytest.raises(NotAllowed, match="active"):
        await call(hub, "reset_sign_in", ResetSignInRequest(user="bob"), root)
    with pytest.raises(DoesNotExist):
        await call(hub, "reset_sign_in", ResetSignInRequest(user="nobody"), root)

    # (No account that is not active can be given a reset link.)
    for status in (UserStatus.INVITED, UserStatus.LOCKED):
        await add_user(hub, f"user-{status}", Role.MEMBER, status=status)
        with pytest.raises(NotAllowed, match="active"):
            await call(hub, "reset_sign_in", ResetSignInRequest(user=f"user-{status}"), root)

    # (A personal token or connected program cannot make one; a browser session can.)
    token_who = user_who("root", "a", hub_admin=True, scopes=frozenset({"read"}))
    with pytest.raises(NotAllowed, match="browser"):
        await call(hub, "reset_sign_in", ResetSignInRequest(user="alice"), token_who)
    session_who = user_who("root", "a", hub_admin=True)
    assert (
        await call(hub, "reset_sign_in", ResetSignInRequest(user="alice"), session_who)
    ).user == "alice"

    # (The operation is done in a browser only, so it is no MCP tool.)
    from udl.hub.operations import hub_operations

    assert hub_operations()["reset_sign_in"].hints.browser_only is True


async def test_disabling_a_user_deletes_their_open_reset_links(hub: Hub) -> None:
    await add_user(hub, "alice", Role.MEMBER)
    await add_user(hub, "admin", Role.MEMBER, hub_admin=True)
    root = user_who("admin", "a", hub_admin=True)
    await call(hub, "reset_sign_in", ResetSignInRequest(user="alice"), root)
    assert len(await hub.db.list_records(SignInReset, RecordQuery())) == 1
    await call(hub, "disable_user", DisableUserRequest(user="alice"), root)
    assert await hub.db.list_records(SignInReset, RecordQuery()) == []
    await call(hub, "enable_user", EnableUserRequest(user="alice"), root)
    assert await hub.db.list_records(SignInReset, RecordQuery()) == []


async def test_reset_stands_follows_unused_expiry_and_sender(hub: Hub) -> None:
    assert hub.ops is not None
    alice = await add_user(hub, "alice", Role.MEMBER)
    admin = await add_user(hub, "admin", Role.MEMBER, hub_admin=True)
    reset = await hub.db.upsert_record(
        SignInReset(
            user="alice",
            user_id=alice.id,
            token_hash=hashlib.sha256(b"reset-token").hexdigest(),
            expires_at=hub.clock.now() + RESET_LIFETIME,
            created_by="admin",
        )
    )
    assert await hub.ops.reset_stands(reset) is True
    await hub.db.upsert_record(admin.model_copy(update={"hub_admin": False}))
    assert await hub.ops.reset_stands(reset) is False
    await hub.db.upsert_record(admin.model_copy(update={"hub_admin": True}))
    assert await hub.ops.reset_stands(reset) is True
    await hub.db.upsert_record(admin.model_copy(update={"status": UserStatus.DISABLED}))
    assert await hub.ops.reset_stands(reset) is False
    await hub.db.delete_record(SignInReset, reset.id)

    owner_reset = await hub.db.upsert_record(
        SignInReset(
            user="alice",
            user_id=alice.id,
            token_hash=hashlib.sha256(b"owner-token").hexdigest(),
            expires_at=hub.clock.now() + RESET_LIFETIME,
            created_by="owner",
        )
    )
    assert await hub.ops.reset_stands(owner_reset) is True
    used = owner_reset.model_copy(update={"used": True})
    assert await hub.ops.reset_stands(used) is False
    expired = owner_reset.model_copy(update={"expires_at": hub.clock.now() - timedelta(seconds=1)})
    assert await hub.ops.reset_stands(expired) is False
    missing_sender = owner_reset.model_copy(update={"created_by": "nobody"})
    assert await hub.ops.reset_stands(missing_sender) is False


async def test_hub_admin_operations_need_hub_admin(hub: Hub) -> None:
    await add_user(hub, "alice", Role.OWNER)
    await add_user(hub, "bob", Role.MEMBER)
    alice = user_who("alice", "a")
    for name, request in (
        ("disable_user", DisableUserRequest(user="bob")),
        ("enable_user", EnableUserRequest(user="bob")),
        ("set_hub_admin", SetHubAdminRequest(user="bob", hub_admin=True)),
    ):
        with pytest.raises(NotAllowed):
            await call(hub, name, request, alice)

    root = user_who("root", "a", hub_admin=True)
    disabled = await call(hub, "disable_user", DisableUserRequest(user="bob"), root)
    assert disabled.status is UserStatus.DISABLED
    enabled = await call(hub, "enable_user", EnableUserRequest(user="bob"), root)
    assert enabled.status is UserStatus.ACTIVE
    promoted = await call(
        hub, "set_hub_admin", SetHubAdminRequest(user="bob", hub_admin=True), root
    )
    assert promoted.hub_admin is True
    demoted = await call(
        hub, "set_hub_admin", SetHubAdminRequest(user="bob", hub_admin=False), root
    )
    assert demoted.hub_admin is False


async def test_browser_only_operations_allow_only_a_session_or_the_server_key(hub: Hub) -> None:
    from udl.core.operations import Caller

    alice = await add_user(hub, "alice", Role.ADMIN, hub_admin=True)
    await add_user(hub, "bob", Role.MEMBER)
    session = user_who("alice", "a", user_id=alice.id, hub_admin=True)
    token_who = user_who(
        "alice",
        "a",
        user_id=alice.id,
        hub_admin=True,
        scopes=frozenset({"admin"}),
        credential="udl_pat_test",
    )
    callers: dict[str, tuple[Principal, bool]] = {
        "session": (session, True),
        "token_read": (
            user_who("alice", "a", hub_admin=True, scopes=frozenset({"read"})),
            False,
        ),
        "token_write": (
            user_who("alice", "a", hub_admin=True, scopes=frozenset({"write"})),
            False,
        ),
        "token_admin": (token_who, False),
        "mcp_client": (
            user_who(
                "alice",
                "a",
                hub_admin=True,
                scopes=frozenset({"read"}),
                via=Caller.MCP,
            ),
            False,
        ),
        "agent": (Principal(kind=PrincipalKind.AGENT, name="bot", on_behalf_of=OWNER), False),
        "chat": (Principal(kind=PrincipalKind.CHAT, name="bot", on_behalf_of=OWNER), False),
        "device": (Principal(kind=PrincipalKind.DEVICE, name="device", on_behalf_of=OWNER), False),
        "server_key": (OWNER, True),
    }
    names = BROWSER_ONLY_OPERATIONS
    now = hub.clock.now()
    unconfirmed = await hub.db.upsert_record(
        PersonSession(
            user="alice",
            user_id=alice.id,
            token_hash=hashlib.sha256(b"unconfirmed-session").hexdigest(),
            expires_at=now + timedelta(hours=12),
            last_seen_at=now,
            confirmed_at=None,
            signed_in_with="password",
        )
    )
    unconfirmed_who = session.model_copy(update={"credential": str(unconfirmed.id)})
    await hub.db.upsert_record(
        OAuthClient(
            client_id="https://app.example/client.json",
            name="App",
            redirect_uris=["http://localhost/callback"],
            source=OAuthClientSource.REGISTERED,
            approved=True,
        )
    )
    for name in names:
        for caller, (who, allowed) in callers.items():
            if name == "create_token":
                request: BaseModel = CreateTokenRequest(user="alice", name=f"{caller}-token")
            elif name == "revoke_token":
                issued = await AccessTokens(hub.db, clock=hub.clock).issue(
                    "alice", f"victim-{caller}", scopes=["read"], workspaces=["a"]
                )
                request = RevokeTokenRequest(token_id=issued.access_token.id)
            elif name == "reset_sign_in":
                request = ResetSignInRequest(user="alice")
            elif name == "revoke_oauth_grant":
                grant = await hub.db.upsert_record(
                    _oauth_grant(alice, "https://app.example/client.json")
                )
                request = RevokeOAuthGrantRequest(grant_id=grant.id)
            elif name == "invite_user":
                request = InviteUserRequest(
                    workspace="a", email=f"{caller}-{name}@example.com", role=Role.MEMBER
                )
            elif name == "set_hub_admin":
                request = SetHubAdminRequest(user="bob", hub_admin=False)
            else:
                request = EnableUserRequest(user="bob")
            if caller == "session":
                with pytest.raises(ConfirmationRequired):
                    await call(hub, name, request, unconfirmed_who)
            if allowed and name == "revoke_oauth_grant" and caller == "server_key":
                with pytest.raises(DoesNotExist):
                    await call(hub, name, request, who)
            elif allowed:
                result = await call(hub, name, request, who)
                assert result is not None, (name, caller)
            else:
                with pytest.raises(NotAllowed) as caught:
                    await call(hub, name, request, who)
                assert "browser" in (caught.value.hint or "").lower(), (name, caller, caught.value)
                assert "/ui/p/" in (caught.value.hint or ""), (name, caller, caught.value)


async def test_an_agent_or_chat_is_refused_even_for_its_owner(hub: Hub) -> None:
    await add_user(hub, "alice", Role.OWNER)
    for kind in (PrincipalKind.AGENT, PrincipalKind.CHAT):
        who = Principal(kind=kind, name="bot", on_behalf_of=OWNER)
        me = await call(hub, "get_me", GetMeRequest(), who)
        assert me.kind is kind
        for name, request in (
            ("list_users", ListUsersRequest(workspace="a")),
            ("set_hub_admin", SetHubAdminRequest(user="alice", hub_admin=True)),
        ):
            with pytest.raises(NotAllowed):
                await call(hub, name, request, who)


async def test_a_person_creates_lists_and_revokes_their_own_tokens(hub: Hub) -> None:
    alice = await add_user(hub, "alice", Role.MEMBER)
    who = user_who("alice", "a", user_id=alice.id)
    issued = await call(
        hub,
        "create_token",
        CreateTokenRequest(name="laptop", scopes=["read"], workspaces=["a"]),
        who,
    )
    assert issued.token.startswith("udl_pat_")
    assert issued.access_token.user == "alice"
    listed = await call(hub, "list_tokens", ListTokensRequest(), who)
    assert [one.id for one in listed.tokens] == [issued.access_token.id]

    # (A personal token cannot make another token, nor use a wider scope.)
    token_who = user_who(
        "alice", "a", user_id=alice.id, scopes=frozenset({"read"}), credential=issued.token
    )
    with pytest.raises(NotAllowed):
        await call(hub, "create_token", CreateTokenRequest(name="other"), token_who)
    with pytest.raises(NotAllowed, match="browser"):
        await call(
            hub,
            "revoke_token",
            RevokeTokenRequest(token_id=issued.access_token.id),
            token_who,
        )
    assert await call(hub, "list_tokens", ListTokensRequest(), token_who) == listed
    me = await call(hub, "get_me", GetMeRequest(), token_who)
    assert me.scopes == ["read"]

    revoked = await call(
        hub,
        "revoke_token",
        RevokeTokenRequest(token_id=issued.access_token.id),
        who,
    )
    assert revoked.revoked is True
    assert hub.ops is not None
    assert await hub.db.list_records(AccessToken, RecordQuery()) == []


async def test_only_a_hub_admin_manages_another_users_tokens(hub: Hub) -> None:
    alice = await add_user(hub, "alice", Role.MEMBER)
    await add_user(hub, "bob", Role.OWNER)
    alice_who = user_who("alice", "a", user_id=alice.id)

    with pytest.raises(NotAllowed):
        await call(hub, "list_tokens", ListTokensRequest(user="bob"), alice_who)
    with pytest.raises(NotAllowed):
        await call(
            hub,
            "create_token",
            CreateTokenRequest(name="x", user="bob"),
            alice_who,
        )

    root = user_who("root", "a", hub_admin=True)
    issued = await call(
        hub,
        "create_token",
        CreateTokenRequest(name="bobs", user="bob", scopes=["read"]),
        root,
    )
    assert issued.access_token.user == "bob"
    listed = await call(hub, "list_tokens", ListTokensRequest(user="bob"), root)
    assert [one.id for one in listed.tokens] == [issued.access_token.id]
    # (The owner's own account has no tokens, so listing without a user lists them all.)
    all_listed = await call(hub, "list_tokens", ListTokensRequest())
    assert [one.id for one in all_listed.tokens] == [issued.access_token.id]

    # (Alice cannot revoke Bob's token by id either.)
    with pytest.raises(DoesNotExist):
        await call(
            hub,
            "revoke_token",
            RevokeTokenRequest(token_id=issued.access_token.id),
            user_who("alice", "a", user_id=alice.id),
        )
    revoked = await call(
        hub, "revoke_token", RevokeTokenRequest(token_id=issued.access_token.id), root
    )
    assert revoked.revoked is True


async def test_token_workspace_limits_must_be_workspaces_they_belong_to(hub: Hub) -> None:
    alice = await add_user(hub, "alice", Role.MEMBER)
    who = user_who("alice", "a", user_id=alice.id)
    with pytest.raises(NotAllowed, match="not a member"):
        await call(
            hub,
            "create_token",
            CreateTokenRequest(name="x", workspaces=["b"]),
            who,
        )


async def test_sessions_list_and_revoke_only_the_callers_own(hub: Hub) -> None:
    alice = await add_user(hub, "alice", Role.MEMBER)
    bob = await add_user(hub, "bob", Role.MEMBER)
    assert hub.ops is not None
    sessions = PersonSessions(hub.db, clock=hub.clock)
    first_token = await sessions.sign_in(
        alice, ip="203.0.113.1", user_agent="Firefox", signed_in_with="password"
    )
    second_token = await sessions.sign_in(
        alice, ip="203.0.113.2", user_agent="Chrome", signed_in_with="password"
    )
    other_token = await sessions.sign_in(
        bob, ip="203.0.113.3", user_agent="Safari", signed_in_with="password"
    )
    first = await sessions.check(first_token, slide=False)
    second = await sessions.check(second_token, slide=False)
    other = await sessions.check(other_token, slide=False)
    assert first is not None
    assert second is not None
    assert other is not None
    who = user_who("alice", "a", user_id=alice.id, credential=str(first.id))

    listed = await call(hub, "list_my_sessions", ListMySessionsRequest(), who)
    assert {one.id for one in listed.sessions} == {first.id, second.id}
    assert [one.id for one in listed.sessions if one.current] == [first.id]

    with pytest.raises(DoesNotExist):
        await call(hub, "revoke_session", RevokeSessionRequest(session_id=other.id), who)
    revoked = await call(hub, "revoke_session", RevokeSessionRequest(session_id=second.id), who)
    assert revoked.revoked is True
    assert hub.ops is not None
    assert await hub.db.get_record(PersonSession, second.id) is None
    assert await hub.db.get_record(PersonSession, first.id) is not None


async def test_the_owner_lists_no_sessions(hub: Hub) -> None:
    listed = await call(hub, "list_my_sessions", ListMySessionsRequest())
    assert listed.sessions == []
    with pytest.raises(DoesNotExist):
        await call(hub, "revoke_session", RevokeSessionRequest(session_id=uuid4()))


async def test_list_users_without_a_workspace_is_for_hub_admins_only(hub: Hub) -> None:
    await add_user(hub, "alice", Role.ADMIN)
    await add_user(hub, "bob", Role.MEMBER)
    await add_user(hub, "carol", Role.MEMBER, email="carol@example.com")
    root = user_who("root", "a", hub_admin=True)
    listed = await call(hub, "list_users", ListUsersRequest(), root)
    assert [one.handle for one in listed.users] == ["alice", "bob", "carol"]
    assert all(one.email and one.status and one.hub_admin is not None for one in listed.users)
    with pytest.raises(NotAllowed):
        await call(hub, "list_users", ListUsersRequest(), user_who("alice", "a"))


async def test_a_member_sees_handles_and_roles_but_not_email_status_or_hub_admin(
    hub: Hub,
) -> None:
    await add_user(hub, "alice", Role.ADMIN)
    await add_user(hub, "bob", Role.MEMBER)
    await add_user(hub, "carol", Role.MEMBER)
    member = user_who("bob", "a")
    listed = await call(hub, "list_users", ListUsersRequest(workspace="a"), member)
    by_handle = {one.handle: one for one in listed.users}
    assert by_handle["alice"].role is Role.ADMIN
    assert by_handle["bob"].email is None
    assert by_handle["bob"].status is None
    assert by_handle["bob"].hub_admin is None

    admin = user_who("alice", "a")
    admin_listed = await call(hub, "list_users", ListUsersRequest(workspace="a"), admin)
    by_handle = {one.handle: one for one in admin_listed.users}
    assert by_handle["bob"].email == "bob@example.com"
    assert by_handle["bob"].status is UserStatus.ACTIVE
    assert by_handle["bob"].hub_admin is False


async def test_a_workspace_limited_token_cannot_leave_its_workspaces(hub: Hub) -> None:
    await add_user(hub, "alice", Role.ADMIN)
    await add_user(hub, "bob", Role.MEMBER)
    await add_user(hub, "root", Role.ADMIN, hub_admin=True)
    assert hub.ops is not None
    await hub.db.upsert_record(Membership(user="alice", workspace="b", role=Role.ADMIN))
    limited = user_who(
        "alice",
        "a",
        hub_admin=True,
        scopes=frozenset({"admin"}),
        workspaces=frozenset({"a"}),
    )
    with pytest.raises(NotAllowed):
        await call(
            hub,
            "invite_user",
            InviteUserRequest(workspace="b", email="new@example.com"),
            limited,
        )
    with pytest.raises(NotAllowed):
        await call(
            hub,
            "set_hub_admin",
            SetHubAdminRequest(user="bob", hub_admin=True),
            limited,
        )
    with pytest.raises(NotAllowed):
        await call(hub, "delete_workspace", DeleteWorkspaceRequest(name="a", confirm="a"), limited)
    with pytest.raises(NotAllowed):
        await call(hub, "list_users", ListUsersRequest(), limited)
    # (A limited token cannot revoke another user's token by its id.)
    bob_token = await AccessTokens(hub.db, clock=hub.clock).issue(
        "bob", "bob-laptop", scopes=["read"]
    )
    with pytest.raises(NotAllowed):
        await call(
            hub,
            "revoke_token",
            RevokeTokenRequest(token_id=bob_token.access_token.id),
            limited,
        )
    assert await AccessTokens(hub.db, clock=hub.clock).verify(bob_token.token) is not None
    # (A limited token can still work in a.)
    allowed = await call(hub, "list_users", ListUsersRequest(workspace="a"), limited)
    assert [one.handle for one in allowed.users] == ["alice", "bob", "root"]


async def test_invite_replaces_an_earlier_invite_and_needs_a_public_url(
    hub: Hub, tmp_path: Path
) -> None:
    await add_user(hub, "alice", Role.ADMIN)
    alice = user_who("alice", "a")
    first = await call(
        hub,
        "invite_user",
        InviteUserRequest(workspace="a", email="new@example.com"),
        alice,
    )
    second = await call(
        hub,
        "invite_user",
        InviteUserRequest(workspace="a", email="new@example.com"),
        alice,
    )
    assert first.link != second.link
    assert hub.ops is not None
    invites = await hub.db.list_records(Invite, RecordQuery(where={"email": "new@example.com"}))
    assert len(invites) == 1
    assert invites[0].id == second.id
    listed = await call(hub, "list_invites", ListInvitesRequest(workspace="a"), alice)
    assert [one.id for one in listed.invites] == [second.id]

    # (A used invitation is history and stays when another is made.)
    used = await hub.db.upsert_record(
        Invite(
            workspace="a",
            role=Role.MEMBER,
            email="old@example.com",
            token_hash=hashlib.sha256(b"used-invite-hash").hexdigest(),
            created_by="alice",
            used_by="bob",
        )
    )
    replaced = await call(
        hub,
        "invite_user",
        InviteUserRequest(workspace="a", email="old@example.com"),
        alice,
    )
    assert replaced.id != used.id
    found = await hub.db.list_records(Invite, RecordQuery(where={"email": "old@example.com"}))
    assert {one.id for one in found} == {used.id, replaced.id}

    (tmp_path / "bare").mkdir()
    bare = Hub(tmp_path / "bare")
    bare.settings = hub_config(tmp_path / "bare").model_copy(
        update={"hub": hub_config(tmp_path / "bare").hub.model_copy(update={"public_url": None})}
    )
    await bare.open()
    try:
        await add_user(bare, "alice", Role.ADMIN)
        with pytest.raises(ConfigError, match="public"):
            await call(
                bare,
                "invite_user",
                InviteUserRequest(workspace="a", email="x@example.com"),
                user_who("alice", "a"),
            )
    finally:
        await bare.close()


async def test_disabling_a_user_ends_their_sessions_and_tokens_and_cannot_be_self(
    hub: Hub,
) -> None:
    alice = await add_user(hub, "alice", Role.ADMIN, hub_admin=True)
    bob = await add_user(hub, "bob", Role.MEMBER)
    assert hub.ops is not None
    sessions = PersonSessions(hub.db, clock=hub.clock)
    session_token = await sessions.sign_in(bob, signed_in_with="password")
    issued = await AccessTokens(hub.db, clock=hub.clock).issue("bob", "laptop", scopes=["read"])
    root = user_who("alice", "a", hub_admin=True, user_id=alice.id)
    with pytest.raises(NotAllowed):
        await call(hub, "disable_user", DisableUserRequest(user="alice"), root)
    disabled = await call(hub, "disable_user", DisableUserRequest(user="bob"), root)
    assert disabled.status is UserStatus.DISABLED
    assert await sessions.check(session_token, slide=False) is None
    assert await AccessTokens(hub.db).verify(issued.token) is None
    enabled = await call(hub, "enable_user", EnableUserRequest(user="bob"), root)
    assert enabled.status is UserStatus.ACTIVE
    assert await sessions.check(session_token, slide=False) is None
    assert await AccessTokens(hub.db).verify(issued.token) is None


async def test_nobody_changes_their_own_hub_admin_rights(hub: Hub) -> None:
    alice = await add_user(hub, "alice", Role.ADMIN, hub_admin=True)
    root = user_who("alice", "a", hub_admin=True, user_id=alice.id)
    with pytest.raises(NotAllowed):
        await call(
            hub,
            "set_hub_admin",
            SetHubAdminRequest(user="alice", hub_admin=False),
            root,
        )


def _oauth_grant(user: User, client_id: str, workspace: str = "a") -> OAuthGrant:
    now = user.created_at
    return OAuthGrant(
        user_id=user.id,
        client_id=client_id,
        workspace=workspace,
        scopes=["read"],
        resource=f"https://hub.example/w/{workspace}/mcp",
        access_hash=hashlib.sha256(f"access-{uuid4()}".encode()).hexdigest(),
        access_expires_at=now + timedelta(hours=1),
        refresh_hash=hashlib.sha256(f"refresh-{uuid4()}".encode()).hexdigest(),
        refresh_expires_at=now + timedelta(days=30),
        family_hash=hashlib.sha256(f"family-{uuid4()}".encode()).hexdigest(),
    )


async def test_a_person_lists_and_revokes_only_their_own_oauth_grants(hub: Hub) -> None:
    alice = await add_user(hub, "alice", Role.ADMIN)
    bob = await add_user(hub, "bob", Role.MEMBER)
    await hub.db.upsert_record(
        OAuthClient(
            client_id="https://app.example/client.json",
            name="App",
            redirect_uris=["http://localhost/callback"],
            source=OAuthClientSource.REGISTERED,
            approved=True,
        )
    )
    alice_grant = await hub.db.upsert_record(_oauth_grant(alice, "https://app.example/client.json"))
    bob_grant = await hub.db.upsert_record(_oauth_grant(bob, "https://other.example/client.json"))
    alice_who = user_who("alice", "a", user_id=alice.id)
    listed = await call(hub, "list_oauth_grants", ListOAuthGrantsRequest(), alice_who)
    assert isinstance(listed, OAuthGrantList)
    assert [grant.id for grant in listed.grants] == [alice_grant.id]
    assert listed.grants[0].client_name == "App"
    with pytest.raises(DoesNotExist):
        await call(
            hub,
            "revoke_oauth_grant",
            RevokeOAuthGrantRequest(grant_id=bob_grant.id),
            alice_who,
        )
    revoked = await call(
        hub, "revoke_oauth_grant", RevokeOAuthGrantRequest(grant_id=alice_grant.id), alice_who
    )
    assert isinstance(revoked, OAuthGrantRevoked)
    assert revoked.revoked is True
    assert await hub.db.get_record(OAuthGrant, alice_grant.id) is None
    with pytest.raises(DoesNotExist):
        await call(
            hub,
            "revoke_oauth_grant",
            RevokeOAuthGrantRequest(grant_id=alice_grant.id),
            alice_who,
        )
    # A workspace-limited token may not list or revoke the account's grants.
    limited = user_who(
        "alice",
        "a",
        user_id=alice.id,
        scopes=frozenset({"read"}),
        workspaces=frozenset({"a"}),
    )
    with pytest.raises(NotAllowed):
        await call(hub, "list_oauth_grants", ListOAuthGrantsRequest(), limited)
    with pytest.raises(NotAllowed):
        await call(
            hub,
            "revoke_oauth_grant",
            RevokeOAuthGrantRequest(grant_id=bob_grant.id),
            limited,
        )
    for kind in (PrincipalKind.AGENT, PrincipalKind.CHAT):
        outsider = Principal(kind=kind, name="fake-a")
        with pytest.raises(NotAllowed):
            await call(hub, "list_oauth_grants", ListOAuthGrantsRequest(), outsider)


async def test_the_admin_programs_list_shows_waiting_clients_first(hub: Hub) -> None:
    root = await add_user(hub, "root", Role.ADMIN, hub_admin=True)
    root_who = user_who("root", "a", user_id=root.id, hub_admin=True)
    for client_id, approved in (
        ("https://a-approved.example/client.json", True),
        ("https://z-waiting.example/client.json", False),
    ):
        await hub.db.upsert_record(
            OAuthClient(
                client_id=client_id,
                name="App",
                redirect_uris=["http://localhost/callback"],
                source=OAuthClientSource.REGISTERED,
                approved=approved,
            )
        )
    listed = await call(hub, "list_oauth_clients", ListOAuthClientsRequest(), root_who)
    assert isinstance(listed, OAuthClientList)
    assert [found.client_id for found in listed.clients] == [
        "https://z-waiting.example/client.json",
        "https://a-approved.example/client.json",
    ]


async def test_only_a_hub_admin_lists_and_deletes_oauth_clients(hub: Hub) -> None:
    alice = await add_user(hub, "alice", Role.ADMIN)
    root = await add_user(hub, "root", Role.ADMIN, hub_admin=True)
    client = await hub.db.upsert_record(
        OAuthClient(
            client_id="https://app.example/client.json",
            name="App",
            redirect_uris=["http://localhost/callback"],
            source=OAuthClientSource.REGISTERED,
            approved=True,
        )
    )
    await hub.db.upsert_record(_oauth_grant(alice, client.client_id))
    alice_who = user_who("alice", "a", user_id=alice.id)
    root_who = user_who("root", "a", user_id=root.id, hub_admin=True)
    with pytest.raises(NotAllowed):
        await call(hub, "list_oauth_clients", ListOAuthClientsRequest(), alice_who)
    with pytest.raises(NotAllowed):
        await call(
            hub,
            "delete_oauth_client",
            DeleteOAuthClientRequest(client_id=client.client_id),
            alice_who,
        )
    limited = user_who(
        "root",
        "a",
        user_id=root.id,
        hub_admin=True,
        scopes=frozenset({"admin"}),
        workspaces=frozenset({"a"}),
    )
    with pytest.raises(NotAllowed):
        await call(hub, "list_oauth_clients", ListOAuthClientsRequest(), limited)
    listed = await call(hub, "list_oauth_clients", ListOAuthClientsRequest(), root_who)
    assert isinstance(listed, OAuthClientList)
    assert [found.client_id for found in listed.clients] == [client.client_id]
    deleted = await call(
        hub,
        "delete_oauth_client",
        DeleteOAuthClientRequest(client_id=client.client_id),
        root_who,
    )
    assert isinstance(deleted, OAuthClientDeleted)
    assert deleted.deleted is True
    assert await hub.db.get_record(OAuthClient, client.id) is None
    assert (
        await hub.db.list_records(OAuthGrant, RecordQuery(where={"client_id": client.client_id}))
        == []
    )
    with pytest.raises(DoesNotExist):
        await call(
            hub,
            "delete_oauth_client",
            DeleteOAuthClientRequest(client_id=client.client_id),
            root_who,
        )


async def test_only_a_hub_admin_approves_or_refuses_an_oauth_client(hub: Hub) -> None:
    alice = await add_user(hub, "alice", Role.ADMIN)
    root = await add_user(hub, "root", Role.ADMIN, hub_admin=True)
    client = await hub.db.upsert_record(
        OAuthClient(
            client_id="https://app.example/client.json",
            name="App",
            redirect_uris=["http://localhost/callback"],
            source=OAuthClientSource.REGISTERED,
            approved=False,
        )
    )
    await hub.db.upsert_record(_oauth_grant(alice, client.client_id))
    alice_who = user_who("alice", "a", user_id=alice.id)
    root_who = user_who("root", "a", user_id=root.id, hub_admin=True)
    with pytest.raises(NotAllowed):
        await call(
            hub,
            "set_oauth_client",
            SetOAuthClientRequest(client_id=client.client_id, approved=True),
            alice_who,
        )
    await hub.clock.advance(timedelta(hours=25))
    approved = await call(
        hub,
        "set_oauth_client",
        SetOAuthClientRequest(client_id=client.client_id, approved=True),
        root_who,
    )
    assert isinstance(approved, OAuthClientSummary)
    assert approved.approved is True
    # (Approving counts as a use: the client is not swept as unused right after.)
    assert approved.last_used_at == hub.clock.now()
    refused = await call(
        hub,
        "set_oauth_client",
        SetOAuthClientRequest(client_id=client.client_id, approved=False),
        root_who,
    )
    assert isinstance(refused, OAuthClientSummary)
    assert refused.approved is False
    assert (
        await hub.db.list_records(OAuthGrant, RecordQuery(where={"client_id": client.client_id}))
        == []
    )
    with pytest.raises(DoesNotExist):
        await call(
            hub,
            "set_oauth_client",
            SetOAuthClientRequest(client_id="udl_oc_nope", approved=True),
            root_who,
        )


async def test_set_oauth_client_retries_a_lost_swap(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = await add_user(hub, "root", Role.ADMIN, hub_admin=True)
    root_who = user_who("root", "a", user_id=root.id, hub_admin=True)
    client = await hub.db.upsert_record(
        OAuthClient(
            client_id="https://app.example/client.json",
            name="App",
            redirect_uris=["http://localhost/callback"],
            source=OAuthClientSource.REGISTERED,
            approved=False,
        )
    )
    original = hub.db.swap_record
    calls = 0

    async def swap_record(old: Record, new: Record) -> bool:
        nonlocal calls
        if isinstance(old, OAuthClient):
            calls += 1
            if calls == 1:
                return False
        return await original(old, new)

    monkeypatch.setattr(hub.db, "swap_record", swap_record)
    approved = await call(
        hub,
        "set_oauth_client",
        SetOAuthClientRequest(client_id=client.client_id, approved=True),
        root_who,
    )
    assert isinstance(approved, OAuthClientSummary)
    assert approved.approved is True
    assert calls == 2


async def test_set_oauth_client_refuses_when_deleted_during_a_lost_swap(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = await add_user(hub, "root", Role.ADMIN, hub_admin=True)
    root_who = user_who("root", "a", user_id=root.id, hub_admin=True)
    client = await hub.db.upsert_record(
        OAuthClient(
            client_id="https://app.example/client.json",
            name="App",
            redirect_uris=["http://localhost/callback"],
            source=OAuthClientSource.REGISTERED,
            approved=False,
        )
    )
    original = hub.db.swap_record
    calls = 0

    async def swap_record(old: Record, new: Record) -> bool:
        nonlocal calls
        if isinstance(old, OAuthClient):
            calls += 1
            await hub.db.delete_record(OAuthClient, old.id)
            return False
        return await original(old, new)

    monkeypatch.setattr(hub.db, "swap_record", swap_record)
    with pytest.raises(DoesNotExist):
        await call(
            hub,
            "set_oauth_client",
            SetOAuthClientRequest(client_id=client.client_id, approved=True),
            root_who,
        )
    assert calls == 1


async def test_set_oauth_client_gives_up_after_five_lost_swaps(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = await add_user(hub, "root", Role.ADMIN, hub_admin=True)
    root_who = user_who("root", "a", user_id=root.id, hub_admin=True)
    client = await hub.db.upsert_record(
        OAuthClient(
            client_id="https://app.example/client.json",
            name="App",
            redirect_uris=["http://localhost/callback"],
            source=OAuthClientSource.REGISTERED,
            approved=False,
        )
    )
    original = hub.db.swap_record
    calls = 0

    async def swap_record(old: Record, new: Record) -> bool:
        nonlocal calls
        if isinstance(old, OAuthClient):
            calls += 1
            return False
        return await original(old, new)

    monkeypatch.setattr(hub.db, "swap_record", swap_record)
    with pytest.raises(AlreadyExists):
        await call(
            hub,
            "set_oauth_client",
            SetOAuthClientRequest(client_id=client.client_id, approved=True),
            root_who,
        )
    assert calls == 5


async def test_invite_stands_follows_its_sender_rights_in_the_list(hub: Hub) -> None:
    await add_user(hub, "alice", Role.ADMIN)
    await add_user(hub, "bob", Role.OWNER)
    await add_user(hub, "dave", Role.ADMIN, status=UserStatus.DISABLED)
    await add_user(hub, "erin", Role.ADMIN)
    await add_user(hub, "frank", Role.ADMIN)
    await add_user(hub, "grace", Role.OWNER)
    heidi = await add_user(hub, "heidi", Role.ADMIN, hub_admin=True)
    assert hub.ops is not None

    erin_membership = (
        await hub.db.list_records(
            Membership, RecordQuery(where={"user": "erin", "workspace": "a"}, limit=1)
        )
    )[0]
    await hub.db.delete_record(Membership, erin_membership.id)
    frank_membership = (
        await hub.db.list_records(
            Membership, RecordQuery(where={"user": "frank", "workspace": "a"}, limit=1)
        )
    )[0]
    await hub.db.upsert_record(frank_membership.model_copy(update={"role": Role.MEMBER}))
    grace_membership = (
        await hub.db.list_records(
            Membership, RecordQuery(where={"user": "grace", "workspace": "a"}, limit=1)
        )
    )[0]
    await hub.db.upsert_record(grace_membership.model_copy(update={"role": Role.ADMIN}))
    await hub.db.upsert_record(heidi.model_copy(update={"hub_admin": False}))
    await add_user(hub, "ivan", Role.ADMIN, hub_admin=True)

    def invite(
        email: str,
        created_by: str,
        *,
        role: Role = Role.MEMBER,
        hub_admin: bool = False,
        used_by: str | None = None,
        expires_at: object = None,
    ) -> Invite:
        fields: dict[str, object] = {
            "workspace": "a",
            "role": role,
            "email": email,
            "token_hash": hashlib.sha256(email.encode()).hexdigest(),
            "created_by": created_by,
            "hub_admin": hub_admin,
            "used_by": used_by,
        }
        if expires_at is not None:
            fields["expires_at"] = expires_at
        return Invite.model_validate(fields)

    await hub.db.upsert_record(invite("owner@example.com", "owner"))
    await hub.db.upsert_record(invite("alice@example.com", "alice"))
    await hub.db.upsert_record(invite("bob@example.com", "bob"))
    await hub.db.upsert_record(invite("dave@example.com", "dave"))
    await hub.db.upsert_record(invite("erin@example.com", "erin"))
    await hub.db.upsert_record(invite("frank@example.com", "frank"))
    await hub.db.upsert_record(invite("grace@example.com", "grace", role=Role.OWNER))
    await hub.db.upsert_record(invite("heidi@example.com", "heidi", hub_admin=True))
    await hub.db.upsert_record(invite("ivan@example.com", "ivan", hub_admin=True))
    await hub.db.upsert_record(invite("alice-owner@example.com", "alice", role=Role.OWNER))
    await hub.db.upsert_record(invite("alice-admin@example.com", "alice", role=Role.ADMIN))
    await hub.db.upsert_record(invite("dave-owner@example.com", "dave", role=Role.OWNER))
    await hub.db.upsert_record(invite("used@example.com", "alice", used_by="bob"))
    await hub.db.upsert_record(
        invite("expired@example.com", "alice", expires_at=hub.clock.now() - timedelta(days=1))
    )
    await hub.db.upsert_record(invite("ghost@example.com", "ghost"))

    listed = await call(
        hub, "list_invites", ListInvitesRequest(workspace="a"), user_who("alice", "a")
    )
    stands = {one.email: one.stands for one in listed.invites}
    assert stands == {
        "owner@example.com": True,
        "alice@example.com": True,
        "bob@example.com": True,
        "dave@example.com": False,
        "erin@example.com": False,
        "frank@example.com": False,
        "grace@example.com": False,
        "heidi@example.com": False,
        "ivan@example.com": True,
        "alice-owner@example.com": False,
        "alice-admin@example.com": True,
        "dave-owner@example.com": False,
        "used@example.com": False,
        "expired@example.com": False,
        "ghost@example.com": False,
    }

    # (Nothing was deleted: giving the sender the right back makes the link stand again.)
    await hub.db.upsert_record(frank_membership.model_copy(update={"role": Role.ADMIN}))
    await hub.db.upsert_record(heidi.model_copy(update={"hub_admin": True}))
    listed_again = await call(
        hub, "list_invites", ListInvitesRequest(workspace="a"), user_who("alice", "a")
    )
    stands_again = {one.email: one.stands for one in listed_again.invites}
    assert stands_again["frank@example.com"] is True
    assert stands_again["heidi@example.com"] is True
    assert stands_again["dave@example.com"] is False
    assert stands_again["erin@example.com"] is False
    assert stands_again["grace@example.com"] is False
    assert stands_again["ivan@example.com"] is True


async def test_invite_stands_is_false_when_its_workspace_is_gone(hub: Hub) -> None:
    await add_user(hub, "alice", Role.ADMIN)
    assert hub.ops is not None
    invite = Invite(
        workspace="gone",
        role=Role.MEMBER,
        email="gone@example.com",
        token_hash=hashlib.sha256(b"gone").hexdigest(),
        created_by="alice",
    )
    await hub.db.upsert_record(invite)
    assert await hub.ops.invite_stands(invite) is False


async def test_invite_stands_can_reuse_a_sender_check_within_one_list(hub: Hub) -> None:
    await add_user(hub, "alice", Role.ADMIN)
    assert hub.ops is not None
    invites = [
        Invite(
            workspace="a",
            role=Role.MEMBER,
            email=f"one{number}@example.com",
            token_hash=hashlib.sha256(f"one{number}".encode()).hexdigest(),
            created_by="alice",
        )
        for number in range(2)
    ]
    for invite in invites:
        await hub.db.upsert_record(invite)
    cache: dict[tuple[str, str, Role, bool], bool] = {}
    assert await hub.ops.invite_stands(invites[0], cache=cache) is True
    membership = (
        await hub.db.list_records(
            Membership, RecordQuery(where={"user": "alice", "workspace": "a"}, limit=1)
        )
    )[0]
    await hub.db.delete_record(Membership, membership.id)
    assert await hub.ops.invite_stands(invites[0]) is False
    assert await hub.ops.invite_stands(invites[1], cache=cache) is True


async def test_each_change_by_an_admin_leaves_a_notice_and_own_changes_leave_none(
    hub: Hub,
) -> None:
    from udl.people.notices import record_access_notice

    alice = await add_user(hub, "alice", Role.OWNER, hub_admin=True)
    bob = await add_user(hub, "bob")
    carol = await add_user(hub, "carol", Role.MEMBER)
    owner = OWNER

    # (member_added)
    await call(
        hub,
        "set_membership",
        SetMembershipRequest(workspace="a", user="bob", role=Role.MEMBER),
        owner,
    )
    # (role_changed)
    await call(
        hub,
        "set_membership",
        SetMembershipRequest(workspace="a", user="bob", role=Role.ADMIN),
        owner,
    )
    # (hub_admin_given and hub_admin_taken)
    await call(hub, "set_hub_admin", SetHubAdminRequest(user="bob", hub_admin=True), owner)
    await call(hub, "set_hub_admin", SetHubAdminRequest(user="bob", hub_admin=False), owner)
    # (sign_in_reset)
    await call(hub, "reset_sign_in", ResetSignInRequest(user="bob"), owner)
    # (member_removed)
    await call(hub, "remove_member", RemoveMemberRequest(workspace="a", user="bob"), owner)

    found = await hub.db.list_records(AccessNotice, RecordQuery(where={"user_id": bob.id}))
    assert sorted(notice.what for notice in found) == sorted(
        [
            AccessNoticeKind.MEMBER_ADDED,
            AccessNoticeKind.ROLE_CHANGED,
            AccessNoticeKind.HUB_ADMIN_GIVEN,
            AccessNoticeKind.HUB_ADMIN_TAKEN,
            AccessNoticeKind.SIGN_IN_RESET,
            AccessNoticeKind.MEMBER_REMOVED,
        ]
    )
    assert all(notice.by == "owner" for notice in found)
    by_kind = {notice.what: notice.workspace for notice in found}
    assert by_kind[AccessNoticeKind.MEMBER_ADDED] == "a"
    assert by_kind[AccessNoticeKind.MEMBER_REMOVED] == "a"
    assert by_kind[AccessNoticeKind.HUB_ADMIN_GIVEN] is None
    assert by_kind[AccessNoticeKind.SIGN_IN_RESET] is None

    # (passkeys: by an admin is a notice, by the person themselves is none)
    await record_access_notice(
        hub.db,
        user="bob",
        user_id=bob.id,
        what=AccessNoticeKind.PASSKEY_ADDED,
        by=user_who("alice", "a", user_id=alice.id),
    )
    assert (
        await record_access_notice(
            hub.db,
            user="bob",
            user_id=bob.id,
            what=AccessNoticeKind.PASSKEY_REMOVED,
            by=user_who("bob", "a", user_id=bob.id),
        )
        is None
    )
    # (the person changing their own access: no notice)
    carol_who = user_who("carol", "a", user_id=carol.id)
    await call(
        hub,
        "set_membership",
        SetMembershipRequest(workspace="a", user="carol", role=Role.ADMIN),
        owner,
    )
    assert (
        await record_access_notice(
            hub.db,
            user="carol",
            user_id=carol.id,
            what=AccessNoticeKind.ROLE_CHANGED,
            by=carol_who,
        )
        is None
    )
    assert carol_who.name == "carol"
    kinds = [
        notice.what
        for notice in await hub.db.list_records(
            AccessNotice, RecordQuery(where={"user_id": bob.id})
        )
    ]
    assert kinds.count(AccessNoticeKind.PASSKEY_ADDED) == 1
    assert kinds.count(AccessNoticeKind.PASSKEY_REMOVED) == 0


async def test_signing_in_on_another_device_leaves_a_notice_even_for_oneself(
    hub: Hub,
) -> None:
    from udl.people.notices import record_access_notice

    bob = await add_user(hub, "bob", Role.MEMBER)
    bob_who = user_who("bob", "a", user_id=bob.id)
    notice = await record_access_notice(
        hub.db,
        user="bob",
        user_id=bob.id,
        what=AccessNoticeKind.SIGNED_IN_ELSEWHERE,
        by=bob_who,
        even_own=True,
        actor="Firefox on Linux",
    )
    assert notice is not None
    assert notice.what is AccessNoticeKind.SIGNED_IN_ELSEWHERE
    assert notice.by == "Firefox on Linux"
    assert (
        await record_access_notice(
            hub.db,
            user="bob",
            user_id=bob.id,
            what=AccessNoticeKind.PASSKEY_REMOVED,
            by=bob_who,
        )
        is None
    )


async def test_a_person_changing_their_own_role_leaves_no_notice(hub: Hub) -> None:
    bob = await add_user(hub, "bob", Role.MEMBER, hub_admin=True)
    await call(
        hub,
        "set_membership",
        SetMembershipRequest(workspace="a", user="bob", role=Role.ADMIN),
        user_who("bob", "a", hub_admin=True, user_id=bob.id),
    )
    assert await hub.db.list_records(AccessNotice, RecordQuery(where={"user_id": bob.id})) == []


async def test_adding_a_password_leaves_a_notice_even_for_oneself(hub: Hub) -> None:
    from udl.people.notices import record_access_notice

    bob = await add_user(hub, "bob", Role.MEMBER)
    bob_who = user_who("bob", "a", user_id=bob.id)
    notice = await record_access_notice(
        hub.db,
        user="bob",
        user_id=bob.id,
        what=AccessNoticeKind.PASSWORD_ADDED,
        by=bob_who,
        even_own=True,
    )
    assert notice is not None
    assert notice.what is AccessNoticeKind.PASSWORD_ADDED
    assert notice.by == "bob"
    assert (
        await record_access_notice(
            hub.db,
            user="bob",
            user_id=bob.id,
            what=AccessNoticeKind.PASSKEY_REMOVED,
            by=bob_who,
        )
        is None
    )


async def test_a_change_that_fails_leaves_no_notice(hub: Hub) -> None:
    await add_user(hub, "bob", Role.OWNER)
    await add_user(hub, "carol", Role.ADMIN)
    # (carol is not an owner: changing bob's owner role is refused)
    with pytest.raises(NotAllowed):
        await call(
            hub,
            "set_membership",
            SetMembershipRequest(workspace="a", user="bob", role=Role.MEMBER),
            user_who("carol", "a"),
        )
    # (removing the workspace's only owner is refused)
    with pytest.raises(NotAllowed):
        await call(
            hub,
            "remove_member",
            RemoveMemberRequest(workspace="a", user="bob"),
            user_who("carol", "a", hub_admin=True),
        )
    assert await hub.db.list_records(AccessNotice, RecordQuery()) == []


async def test_marking_notices_leaves_those_that_came_after_the_ones_shown(hub: Hub) -> None:
    """The page marks what it showed (45.46): a sign-in that came meanwhile stays unread."""
    from udl.db.models import utcnow
    from udl.people.notices import record_access_notice

    bob = await add_user(hub, "bob")
    shown = utcnow() - timedelta(minutes=5)
    for at, kind in (
        (shown - timedelta(minutes=1), AccessNoticeKind.ROLE_CHANGED),
        (shown, AccessNoticeKind.MEMBER_ADDED),
        (shown + timedelta(microseconds=1), AccessNoticeKind.SIGNED_IN_ELSEWHERE),
    ):
        await record_access_notice(
            hub.db, user="bob", user_id=bob.id, what=kind, workspace=None, by=OWNER, at=at
        )
    who = user_who("bob", "a", user_id=bob.id)

    marked = await call(
        hub, "mark_access_notices_seen", MarkAccessNoticesSeenRequest(until=shown), who
    )
    assert (marked.marked, marked.unseen) == (2, 1)
    listed = await call(hub, "list_access_notices", ListAccessNoticesRequest(), who)
    assert [(one.what, one.seen) for one in listed.notices] == [
        (AccessNoticeKind.SIGNED_IN_ELSEWHERE, False),
        (AccessNoticeKind.MEMBER_ADDED, True),
        (AccessNoticeKind.ROLE_CHANGED, True),
    ]

    rest = await call(hub, "mark_access_notices_seen", MarkAccessNoticesSeenRequest(), who)
    assert (rest.marked, rest.unseen) == (1, 0)


async def test_another_persons_notices_are_neither_listed_nor_marked(hub: Hub) -> None:
    from udl.people.notices import mark_access_notices_seen, record_access_notice

    bob = await add_user(hub, "bob")
    alice = await add_user(hub, "alice", hub_admin=True)
    await record_access_notice(
        hub.db,
        user="bob",
        user_id=bob.id,
        what=AccessNoticeKind.MEMBER_ADDED,
        workspace="a",
        by=OWNER,
    )
    listed = await call(
        hub,
        "list_access_notices",
        ListAccessNoticesRequest(),
        user_who("alice", "a", user_id=alice.id),
    )
    assert listed.notices == []
    assert listed.unseen == 0
    marked = await call(
        hub,
        "mark_access_notices_seen",
        MarkAccessNoticesSeenRequest(),
        user_who("alice", "a", user_id=alice.id),
    )
    assert marked.marked == 0
    bob_notices = await hub.db.list_records(AccessNotice, RecordQuery(where={"user_id": bob.id}))
    assert len(bob_notices) == 1
    assert bob_notices[0].seen_at is None
    assert await mark_access_notices_seen(hub.db, alice.id) == 0


async def test_two_changes_at_once_both_leave_notices(hub: Hub) -> None:
    bob = await add_user(hub, "bob")
    await call(
        hub,
        "set_membership",
        SetMembershipRequest(workspace="a", user="bob", role=Role.MEMBER),
        OWNER,
    )
    await call(
        hub,
        "set_membership",
        SetMembershipRequest(workspace="b", user="bob", role=Role.MEMBER),
        OWNER,
    )
    found = await hub.db.list_records(AccessNotice, RecordQuery(where={"user_id": bob.id}))
    assert sorted(notice.workspace or "" for notice in found) == ["a", "b"]


async def test_the_unseen_count_goes_when_the_notices_are_seen(hub: Hub) -> None:
    bob = await add_user(hub, "bob", Role.MEMBER)
    await call(
        hub,
        "set_membership",
        SetMembershipRequest(workspace="a", user="bob", role=Role.ADMIN),
        OWNER,
    )
    bob_who = user_who("bob", "a", user_id=bob.id)
    listed = await call(hub, "list_access_notices", ListAccessNoticesRequest(), bob_who)
    assert listed.unseen == 1
    assert [notice.what for notice in listed.notices] == [AccessNoticeKind.ROLE_CHANGED]
    assert listed.notices[0].seen is False
    marked = await call(hub, "mark_access_notices_seen", MarkAccessNoticesSeenRequest(), bob_who)
    assert marked.marked == 1
    assert marked.unseen == 0
    again = await call(hub, "list_access_notices", ListAccessNoticesRequest(), bob_who)
    assert again.unseen == 0
    assert again.notices[0].seen is True
    assert (
        await call(hub, "mark_access_notices_seen", MarkAccessNoticesSeenRequest(), bob_who)
    ).marked == 0


async def test_listing_notices_keeps_old_ones_for_the_hubs_cleanup(hub: Hub) -> None:
    from udl.people.notices import list_access_notices, record_access_notice

    bob = await add_user(hub, "bob")
    notice = await record_access_notice(
        hub.db,
        user="bob",
        user_id=bob.id,
        what=AccessNoticeKind.MEMBER_ADDED,
        workspace="a",
        by=OWNER,
        at=hub.clock.now(),
    )
    assert notice is not None
    await hub.clock.advance(timedelta(days=366))
    later = hub.clock.now()
    assert await list_access_notices(hub.db, bob.id, now=later) == []
    assert len(await hub.db.list_records(AccessNotice, RecordQuery(where={"user_id": bob.id}))) == 1
    assert hub.services is not None
    await hub.services.clean_up(now=later)
    assert await hub.db.list_records(AccessNotice, RecordQuery(where={"user_id": bob.id})) == []


async def test_a_notice_is_in_the_same_write_as_the_change(hub: Hub) -> None:
    await add_user(hub, "bob")
    hub.plugin.batches.clear()
    await call(
        hub,
        "set_membership",
        SetMembershipRequest(workspace="a", user="bob", role=Role.MEMBER),
        OWNER,
    )
    await call(
        hub,
        "set_membership",
        SetMembershipRequest(workspace="a", user="bob", role=Role.ADMIN),
        OWNER,
    )
    await call(hub, "reset_sign_in", ResetSignInRequest(user="bob"), OWNER)

    assert len(hub.plugin.batches) == 3
    for batch, kind in zip(hub.plugin.batches, [Membership, Membership, SignInReset], strict=True):
        assert any(isinstance(record, kind) for record in batch)
        assert sum(isinstance(record, AccessNotice) for record in batch) == 1


async def test_a_failed_batch_write_leaves_neither_the_change_nor_a_notice(hub: Hub) -> None:
    await add_user(hub, "bob")
    hub.plugin.batch_error = lambda records: (
        RuntimeError("disk full")
        if any(isinstance(record, AccessNotice) for record in records)
        else None
    )
    with pytest.raises(DatabaseError, match="disk full"):
        await call(
            hub,
            "set_membership",
            SetMembershipRequest(workspace="a", user="bob", role=Role.MEMBER),
            OWNER,
        )
    assert await hub.db.list_records(Membership, RecordQuery(where={"user": "bob"})) == []
    assert await hub.db.list_records(AccessNotice, RecordQuery()) == []
    with pytest.raises(DatabaseError, match="disk full"):
        await call(hub, "reset_sign_in", ResetSignInRequest(user="bob"), OWNER)
    assert await hub.db.list_records(SignInReset, RecordQuery()) == []
    assert await hub.db.list_records(AccessNotice, RecordQuery()) == []


async def test_a_notice_that_cannot_be_written_does_not_undo_a_removal(
    hub: Hub, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await add_user(hub, "bob")
    await call(
        hub,
        "set_membership",
        SetMembershipRequest(workspace="a", user="bob", role=Role.MEMBER),
        OWNER,
    )
    original = hub.db.upsert_record

    async def fail_notice(record: Record) -> Record:
        if isinstance(record, AccessNotice):
            raise RuntimeError("disk full")
        return await original(record)

    monkeypatch.setattr(hub.db, "upsert_record", fail_notice)
    with caplog.at_level(logging.ERROR):
        result = await call(
            hub, "remove_member", RemoveMemberRequest(workspace="a", user="bob"), OWNER
        )
    assert result.removed is True
    assert await hub.db.list_records(Membership, RecordQuery(where={"user": "bob"})) == []
    assert "notice" in caplog.text.lower()


async def test_setting_hub_admin_keeps_another_field_changed_in_between(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    bob = await add_user(hub, "bob")
    plugin = hub.db.database(hub.db.primary)
    original_list = plugin.list_records
    original_upsert = hub.db.upsert_record
    changed = False

    async def list_then_change(kind: type[Record], query: RecordQuery) -> list[Record]:
        nonlocal changed
        found = await original_list(kind, query)
        if kind is User and not changed and found:
            changed = True
            await hub.clock.advance(timedelta(seconds=1))
            await original_upsert(found[0].model_copy(update={"email": "new@example.com"}))
        return found

    monkeypatch.setattr(plugin, "list_records", list_then_change)
    result = await call(hub, "set_hub_admin", SetHubAdminRequest(user="bob", hub_admin=True), OWNER)
    assert result.hub_admin is True
    stored = await hub.db.list_records(User, RecordQuery(where={"handle": "bob"}))
    assert stored[0].hub_admin is True
    assert stored[0].email == "new@example.com"
    notices = await original_list(AccessNotice, RecordQuery(where={"user_id": bob.id}))
    assert [notice.what for notice in notices] == [AccessNoticeKind.HUB_ADMIN_GIVEN]


async def test_two_hub_admins_at_once_leave_one_notice(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    bob = await add_user(hub, "bob")
    plugin = hub.db.database(hub.db.primary)
    original = plugin.swap_record
    arrived = 0
    both = asyncio.Event()

    async def swap(old: Record, new: Record) -> bool:
        nonlocal arrived
        arrived += 1
        if arrived >= 2:
            both.set()
        await asyncio.wait_for(both.wait(), timeout=2)
        return await original(old, new)

    monkeypatch.setattr(plugin, "swap_record", swap)
    results = await asyncio.gather(
        call(hub, "set_hub_admin", SetHubAdminRequest(user="bob", hub_admin=True), OWNER),
        call(hub, "set_hub_admin", SetHubAdminRequest(user="bob", hub_admin=True), OWNER),
    )
    assert all(result.hub_admin is True for result in results)
    notices = await hub.db.list_records(AccessNotice, RecordQuery(where={"user_id": bob.id}))
    assert [notice.what for notice in notices] == [AccessNoticeKind.HUB_ADMIN_GIVEN]


async def test_removing_a_member_reads_the_user_before_removal(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    bob = await add_user(hub, "bob", Role.MEMBER)
    plugin = hub.db.database(hub.db.primary)
    original = plugin.delete_record

    async def delete_and_remove_user(kind: type[Record], record_id: UUID) -> bool:
        removed = await original(kind, record_id)
        if removed and kind is Membership:
            await original(User, bob.id)
        return removed

    monkeypatch.setattr(plugin, "delete_record", delete_and_remove_user)
    result = await call(hub, "remove_member", RemoveMemberRequest(workspace="a", user="bob"), OWNER)
    assert result.removed is True
    notices = await hub.db.list_records(AccessNotice, RecordQuery(where={"user_id": bob.id}))
    assert [notice.what for notice in notices] == [AccessNoticeKind.MEMBER_REMOVED]


async def test_a_hub_admin_notice_that_cannot_be_written_is_logged_and_keeps_the_change(
    hub: Hub, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await add_user(hub, "bob")
    original = hub.db.upsert_record

    async def fail_notice(record: Record) -> Record:
        if isinstance(record, AccessNotice):
            raise RuntimeError("disk full")
        return await original(record)

    monkeypatch.setattr(hub.db, "upsert_record", fail_notice)
    with caplog.at_level(logging.ERROR):
        result = await call(
            hub, "set_hub_admin", SetHubAdminRequest(user="bob", hub_admin=True), OWNER
        )
    assert result.hub_admin is True
    stored = await hub.db.list_records(User, RecordQuery(where={"handle": "bob"}))
    assert stored[0].hub_admin is True
    assert "notice" in caplog.text.lower()


async def test_a_notice_names_the_kind_of_a_non_person_caller(hub: Hub) -> None:
    from udl.people.notices import record_access_notice

    bob = await add_user(hub, "bob")
    for who, expected in [
        (Principal(kind=PrincipalKind.AGENT, name="bob"), "agent: bob"),
        (Principal(kind=PrincipalKind.DEVICE, name="bob"), "device: bob"),
        (OWNER, "owner"),
    ]:
        notice = await record_access_notice(
            hub.db,
            user="bob",
            user_id=bob.id,
            what=AccessNoticeKind.MEMBER_ADDED,
            by=who,
        )
        assert notice is not None
        assert notice.by == expected
    other = Principal(kind=PrincipalKind.USER, name="bob", user_id=uuid4())
    notice = await record_access_notice(
        hub.db,
        user="bob",
        user_id=bob.id,
        what=AccessNoticeKind.ROLE_CHANGED,
        by=other,
    )
    assert notice is not None
    assert notice.by == "bob"
    same = Principal(kind=PrincipalKind.USER, name="somebody-else", user_id=bob.id)
    assert (
        await record_access_notice(
            hub.db,
            user="bob",
            user_id=bob.id,
            what=AccessNoticeKind.ROLE_CHANGED,
            by=same,
        )
        is None
    )


async def test_marking_seen_counts_a_notice_that_arrived_meanwhile(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    import udl.people.notices as notices

    bob = await add_user(hub, "bob", Role.MEMBER)
    await call(
        hub,
        "set_membership",
        SetMembershipRequest(workspace="a", user="bob", role=Role.ADMIN),
        OWNER,
    )
    original = notices.mark_access_notices_seen

    async def mark_and_add(
        hub_db: DBManager,
        user_id: UUID,
        *,
        now: datetime | None = None,
        until: datetime | None = None,
    ) -> int:
        marked = await original(hub_db, user_id, now=now, until=until)
        await notices.record_access_notice(
            hub_db,
            user="bob",
            user_id=bob.id,
            what=AccessNoticeKind.ROLE_CHANGED,
            workspace="a",
            by=OWNER,
        )
        return marked

    monkeypatch.setattr(notices, "mark_access_notices_seen", mark_and_add)
    bob_who = user_who("bob", "a", user_id=bob.id)
    marked = await call(hub, "mark_access_notices_seen", MarkAccessNoticesSeenRequest(), bob_who)
    assert marked.marked == 1
    assert marked.unseen == 1
