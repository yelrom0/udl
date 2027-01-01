"""
-----------------
- operations.py -
-----------------

The hub's people operations (32.10): their request and response models. The methods live on
HubOperations (udl.hub.operations), but the models are here so the permission catalogue sees
them in the people area.
"""

# System Imports
from typing import Annotated, Final, Literal
from uuid import UUID

# Package Imports
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from udl.audit.keys import AuditAcceptedKey
from udl.audit_choices import AuditChoices
from udl.auth.addresses import locked_address

# Local Imports
from udl.core.markdown import Markdown
from udl.core.operations import ui_field
from udl.hub.records import WorkspaceName
from udl.people.policy import Statement
from udl.people.principals import PrincipalKind
from udl.people.records import (
    AccessNoticeKind,
    GroupMemberName,
    GroupName,
    GroupProvider,
    OAuthClientSource,
    Role,
    RoleName,
    RoleSubject,
    TokenScope,
    UserHandle,
    UserStatus,
)

_CONFIG: Final = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)


class _Frozen(BaseModel):
    model_config = _CONFIG


class GetMeRequest(_Frozen):
    """Who the caller is."""


class Me(_Frozen):
    """The caller: the server's owner, or a person with their workspace, role and scopes."""

    kind: PrincipalKind = Field(description="What kind of caller: owner or user.")
    name: str = Field(description="The caller's handle, or owner.")
    workspace: str | None = Field(default=None, description="The workspace, on a hub.")
    role: str | None = Field(default=None, description="The caller's role in the workspace.")
    scopes: list[str] | None = Field(
        default=None, description="A personal token's scopes (None: a session or the owner)."
    )
    hub_admin: bool = Field(default=False, description="Whether the caller is a hub admin.")
    public_url: str | None = Field(
        default=None, description="The hub's public address, when it has one."
    )


class ListUsersRequest(_Frozen):
    """The users who are members of a workspace, or every user on the hub."""

    workspace: WorkspaceName | None = Field(
        default=None,
        description="The workspace to list members of (None: every hub user).",
        json_schema_extra=ui_field(
            widget="workspace",
            label="Workspace",
            placeholder="default",
            help="Leave empty for every user on the hub (hub admins only).",
        ),
    )


class UserSummary(_Frozen):
    """A person on the hub, and their role in the workspace asked about."""

    id: UUID = Field(description="The user's id.")
    handle: UserHandle = Field(description="The user's handle.")
    display_name: str = Field(default="", description="The user's display name.")
    email: str | None = Field(
        default=None, description="The user's email address (only to people.admin)."
    )
    status: UserStatus | None = Field(
        default=None, description="Where the account is (only to people.admin)."
    )
    hub_admin: bool | None = Field(
        default=None, description="Whether the user is a hub admin (only to people.admin)."
    )
    role: Role | None = Field(default=None, description="Their role in the workspace, if a member.")


class UserList(_Frozen):
    """A workspace's members."""

    users: list[UserSummary] = Field(description="The users, by handle.")


class GetUserRequest(_Frozen):
    """One user on the hub."""

    user: UserHandle = Field(
        description="The user's handle.",
        json_schema_extra=ui_field(label="User", placeholder="alice"),
    )


class InviteUserRequest(_Frozen):
    """Invite somebody to a workspace."""

    workspace: WorkspaceName = Field(
        description="The workspace to invite them to.",
        json_schema_extra=ui_field(
            widget="workspace",
            label="Workspace",
            placeholder="default",
            help="The workspace they are invited to join.",
        ),
    )
    email: str = Field(
        min_length=1,
        max_length=320,
        description="Their email address.",
        json_schema_extra=ui_field(label="Email address", placeholder="name@example.com"),
    )
    role: Role = Field(
        default=Role.MEMBER,
        description="Their role in the workspace.",
        json_schema_extra=ui_field(label="Role", widget="select"),
    )
    hub_admin: bool = Field(
        default=False,
        description="Whether they become a hub admin.",
        json_schema_extra=ui_field(
            label="Hub admin",
            widget="switch",
            help="Give them admin rights over the whole hub.",
            advanced=True,
        ),
    )


class InviteLink(_Frozen):
    """An invitation, and the link that accepts it."""

    id: UUID = Field(description="The invitation's id.")
    workspace: WorkspaceName = Field(description="The workspace it invites to.")
    email: str = Field(description="The email address invited.")
    role: Role = Field(description="Their role in the workspace.")
    hub_admin: bool = Field(default=False, description="Whether they become a hub admin.")
    link: str = Field(description="The link to send them: its secret is in the fragment.")
    expires_at: AwareDatetime = Field(description="When the invitation stops working.")


class ListInvitesRequest(_Frozen):
    """A workspace's invitations."""

    workspace: WorkspaceName = Field(
        description="The workspace to list invitations of.",
        json_schema_extra=ui_field(
            widget="workspace",
            label="Workspace",
            placeholder="default",
            help="The workspace whose invitations to list.",
        ),
    )


class InviteSummary(_Frozen):
    """One invitation to a workspace (never its secret)."""

    id: UUID = Field(description="The invitation's id.")
    workspace: WorkspaceName = Field(description="The workspace it invites to.")
    email: str = Field(description="The email address invited.")
    role: Role = Field(description="Their role in the workspace.")
    hub_admin: bool = Field(default=False, description="Whether they become a hub admin.")
    created_by: UserHandle = Field(description="Who made the invitation.")
    used_by: UserHandle | None = Field(default=None, description="Who accepted it, if used.")
    expires_at: AwareDatetime = Field(description="When the invitation stops working.")
    stands: bool = Field(
        description=(
            "Whether the link still works: not used, not expired, and its sender may still make it."
        )
    )


class InviteList(_Frozen):
    """A workspace's invitations."""

    invites: list[InviteSummary] = Field(description="The invitations, newest first.")


class RevokeInviteRequest(_Frozen):
    """Revoke an invitation."""

    workspace: WorkspaceName = Field(
        description="The workspace the invitation is for.",
        json_schema_extra=ui_field(widget="workspace", label="Workspace", placeholder="default"),
    )
    invite_id: UUID = Field(
        description="The invitation's id.",
        json_schema_extra=ui_field(label="Invitation ID"),
    )


class InviteRevoked(_Frozen):
    """Whether an invitation was revoked."""

    revoked: bool = Field(description="True when the invitation existed and was revoked.")


class ResetSignInRequest(_Frozen):
    """Give a person a new way in."""

    user: UserHandle = Field(
        description="The user's handle.",
        json_schema_extra=ui_field(label="User", placeholder="alice"),
    )


class SignInResetLink(_Frozen):
    """A new way in, and the link that opens it."""

    id: UUID = Field(description="The reset's id.")
    user: UserHandle = Field(description="The user whose sign-in will be reset.")
    link: str = Field(description="The link to send them: its secret is in the fragment.")
    expires_at: AwareDatetime = Field(description="When the link stops working.")


class ListSignInLocksRequest(_Frozen):
    """The sign-in locks held now."""


class LockedAccount(_Frozen):
    """An account whose sign-in is locked now."""

    user: UserHandle = Field(description="The account's handle.")
    until: AwareDatetime = Field(description="When its lock ends.")


class LockedAddress(_Frozen):
    """A client address whose sign-in is locked now."""

    address: str = Field(description="The address, as the lockout counts it.")
    until: AwareDatetime = Field(description="When its lock ends.")


class SignInLocks(_Frozen):
    """The accounts and addresses whose sign-in is locked now."""

    accounts: list[LockedAccount] = Field(description="Locked accounts, by handle.")
    addresses: list[LockedAddress] = Field(description="Locked client addresses.")


class ResetSignInLockRequest(_Frozen):
    """Clear one account's or one address's sign-in failures and lock."""

    user: UserHandle | None = Field(
        default=None,
        description="The account to clear.",
        json_schema_extra=ui_field(label="User", placeholder="alice"),
    )
    address: str | None = Field(
        default=None,
        description="The client address to clear.",
        json_schema_extra=ui_field(label="Address", placeholder="203.0.113.1"),
    )

    @field_validator("address")
    @classmethod
    def _address(cls, value: str | None) -> str | None:
        return None if value is None else locked_address(value)


class SignInLockCleared(_Frozen):
    """Which account or address was cleared."""

    user: UserHandle | None = Field(default=None, description="The account cleared, if one was.")
    address: str | None = Field(default=None, description="The address cleared, if one was.")


class SetMembershipRequest(_Frozen):
    """Give a user a role in a workspace."""

    workspace: WorkspaceName = Field(
        description="The workspace.",
        json_schema_extra=ui_field(widget="workspace", label="Workspace", placeholder="default"),
    )
    user: UserHandle = Field(
        description="The user's handle.",
        json_schema_extra=ui_field(label="User", placeholder="alice"),
    )
    role: Role = Field(
        description="The role to give them.",
        json_schema_extra=ui_field(label="Role", widget="select"),
    )


class RemoveMemberRequest(_Frozen):
    """Remove a user from a workspace."""

    workspace: WorkspaceName = Field(
        description="The workspace.",
        json_schema_extra=ui_field(widget="workspace", label="Workspace", placeholder="default"),
    )
    user: UserHandle = Field(
        description="The user's handle.",
        json_schema_extra=ui_field(label="User", placeholder="alice"),
    )


class MemberRemoved(_Frozen):
    """Whether a member was removed."""

    removed: bool = Field(description="True when they were a member and were removed.")


class DisableUserRequest(_Frozen):
    """Disable a user's account on the hub."""

    user: UserHandle = Field(
        description="The user's handle.",
        json_schema_extra=ui_field(label="User", placeholder="alice"),
    )


class EnableUserRequest(_Frozen):
    """Enable a user's account on the hub."""

    user: UserHandle = Field(
        description="The user's handle.",
        json_schema_extra=ui_field(label="User", placeholder="alice"),
    )


class SetHubAdminRequest(_Frozen):
    """Make a user a hub admin, or take it away."""

    user: UserHandle = Field(
        description="The user's handle.",
        json_schema_extra=ui_field(label="User", placeholder="alice"),
    )
    hub_admin: bool = Field(
        description="Whether they are a hub admin.",
        json_schema_extra=ui_field(label="Hub admin", widget="switch"),
    )


class ListMySessionsRequest(_Frozen):
    """The caller's own browser sessions."""


class SessionSummary(_Frozen):
    """One of a person's browser sessions (never its token)."""

    id: UUID = Field(description="The session's id.")
    ip: str = Field(default="", description="The address it signed in from.")
    user_agent: str = Field(default="", description="The browser it signed in from.")
    created_at: AwareDatetime = Field(description="When it was created.")
    last_seen_at: AwareDatetime = Field(description="When it was last used.")
    expires_at: AwareDatetime = Field(description="When it expires.")
    current: bool = Field(default=False, description="Whether this is the session asking.")


class SessionList(_Frozen):
    """The caller's browser sessions."""

    sessions: list[SessionSummary] = Field(description="The sessions, newest first.")


class RevokeSessionRequest(_Frozen):
    """End one of the caller's own browser sessions."""

    session_id: UUID = Field(
        description="The session's id.",
        json_schema_extra=ui_field(label="Session ID"),
    )


class SessionRevoked(_Frozen):
    """Whether a session was ended."""

    revoked: bool = Field(description="True when the session existed and was ended.")


class ListAccessNoticesRequest(_Frozen):
    """The caller's own access notices."""


class AccessNoticeSummary(_Frozen):
    """One change somebody else made to the caller's access."""

    id: UUID = Field(description="The notice's id.")
    what: AccessNoticeKind = Field(description="What changed.")
    workspace: str | None = Field(default=None, description="The workspace, when it was one.")
    by: str = Field(description="Who made the change.")
    at: AwareDatetime = Field(description="When the change was made.")
    seen: bool = Field(default=False, description="Whether the caller has seen it.")


class AccessNoticeList(_Frozen):
    """The caller's access notices and how many are unseen."""

    notices: list[AccessNoticeSummary] = Field(description="The notices, newest first.")
    unseen: int = Field(description="How many notices have not been seen yet.")


class MarkAccessNoticesSeenRequest(_Frozen):
    """Mark the caller's access notices as seen."""

    until: AwareDatetime | None = Field(
        default=None,
        description=(
            "The time of the newest notice that was shown: one that came after it stays unseen. "
            "None marks them all."
        ),
    )


class AccessNoticesSeen(_Frozen):
    """How many access notices were marked seen."""

    marked: int = Field(description="How many notices were marked seen.")
    unseen: int = Field(default=0, description="How many are still unseen.")


class ListTokensRequest(_Frozen):
    """A person's personal access tokens."""

    user: UserHandle | None = Field(
        default=None,
        description="Another user (a hub admin only; default: yourself).",
        json_schema_extra=ui_field(
            label="User",
            help="Another user (hub admins only; leave empty for yourself).",
            advanced=True,
        ),
    )


class TokenSummary(_Frozen):
    """A personal access token (never its secret or hash)."""

    id: UUID = Field(description="The token's id.")
    user: UserHandle = Field(description="Who it belongs to.")
    name: str = Field(description="Its name.")
    prefix: str = Field(description="The first characters shown when it was issued.")
    scopes: list[TokenScope] = Field(description="What it may do.")
    workspaces: list[WorkspaceName] | None = Field(
        default=None, description="The workspaces it may be used in (None: all of its user's)."
    )
    created_at: AwareDatetime = Field(description="When it was issued.")
    expires_at: AwareDatetime = Field(description="When it stops working.")
    last_used_at: AwareDatetime | None = Field(default=None, description="When it was last used.")


class TokenList(_Frozen):
    """A person's personal access tokens."""

    tokens: list[TokenSummary] = Field(description="The tokens, oldest first.")


class CreateTokenRequest(_Frozen):
    """Issue a new personal access token."""

    name: str = Field(
        min_length=1,
        max_length=100,
        description="A name for the token.",
        json_schema_extra=ui_field(
            label="Name", placeholder="e.g. laptop-cli", help="A name for the token."
        ),
    )
    scopes: list[TokenScope] = Field(
        default_factory=lambda: ["read"],
        description="What it may do.",
        json_schema_extra=ui_field(label="Scopes", widget="multiselect"),
    )
    workspaces: list[WorkspaceName] | None = Field(
        default=None,
        description="The workspaces it may be used in (None: all of its user's).",
        json_schema_extra=ui_field(
            label="Workspaces",
            widget="workspaces",
            help="Leave empty for all your workspaces.",
        ),
    )
    expires_at: AwareDatetime | None = Field(
        default=None,
        description="When it stops working (default: 90 days).",
        json_schema_extra=ui_field(
            label="Expires",
            widget="datetime",
            help="When it stops working (default: 90 days).",
        ),
    )
    user: UserHandle | None = Field(
        default=None,
        description="Another user (a hub admin only; default: yourself).",
        json_schema_extra=ui_field(
            label="User",
            help="Another user (hub admins only; leave empty for yourself).",
            advanced=True,
        ),
    )


class TokenIssued(_Frozen):
    """A newly issued personal token: `token` is shown once and never stored."""

    token: str = Field(description="The token: copy it now, it is never shown again.")
    access_token: TokenSummary = Field(description="The stored token's details.")


class RevokeTokenRequest(_Frozen):
    """Revoke a personal access token."""

    token_id: UUID = Field(
        description="The token's id.",
        json_schema_extra=ui_field(label="Token ID"),
    )
    user: UserHandle | None = Field(
        default=None,
        description="The user it belongs to (a hub admin only).",
        json_schema_extra=ui_field(label="User", advanced=True),
    )


class TokenRevoked(_Frozen):
    """Whether a token was revoked."""

    revoked: bool = Field(description="True when the token existed and was revoked.")


class ListOAuthGrantsRequest(_Frozen):
    """The caller's own OAuth grants."""


class OAuthGrantSummary(_Frozen):
    """One OAuth grant (never its token hashes)."""

    id: UUID = Field(description="The grant's id.")
    client_id: str = Field(description="The OAuth client's id.")
    client_name: str = Field(default="", description="The client's name.")
    workspace: WorkspaceName = Field(description="The workspace the grant is for.")
    scopes: list[TokenScope] = Field(description="What the program may do.")
    resource: str = Field(description="The MCP address the grant is for.")
    created_at: AwareDatetime = Field(description="When it was granted.")
    access_expires_at: AwareDatetime = Field(description="When the access token expires.")
    refresh_expires_at: AwareDatetime = Field(description="When the refresh token expires.")
    last_used_at: AwareDatetime | None = Field(default=None, description="When it was last used.")


class OAuthGrantList(_Frozen):
    """The caller's OAuth grants."""

    grants: list[OAuthGrantSummary] = Field(description="The grants, newest first.")


class RevokeOAuthGrantRequest(_Frozen):
    """Revoke one of the caller's own OAuth grants."""

    grant_id: UUID = Field(
        description="The grant's id.",
        json_schema_extra=ui_field(label="Grant ID"),
    )


class OAuthGrantRevoked(_Frozen):
    """Whether an OAuth grant was revoked."""

    revoked: bool = Field(description="True when the grant existed and was revoked.")


class ListOAuthClientsRequest(_Frozen):
    """Every OAuth client on the hub."""


class OAuthClientSummary(_Frozen):
    """One OAuth client on the hub."""

    client_id: str = Field(description="The client's id.")
    name: str = Field(default="", description="The client's name.")
    redirect_uris: list[str] = Field(description="Its redirect addresses.")
    source: OAuthClientSource = Field(description="Where its metadata came from.")
    approved: bool = Field(description="Whether an admin has allowed it.")
    created_at: AwareDatetime = Field(description="When udl first saw it.")
    last_used_at: AwareDatetime | None = Field(default=None, description="When it was last used.")


class OAuthClientList(_Frozen):
    """Every OAuth client on the hub."""

    clients: list[OAuthClientSummary] = Field(description="The clients, by id.")


class DeleteOAuthClientRequest(_Frozen):
    """Delete an OAuth client and its grants."""

    client_id: str = Field(
        min_length=1,
        max_length=2048,
        description="The client's id.",
        json_schema_extra=ui_field(label="Client ID"),
    )


class OAuthClientDeleted(_Frozen):
    """Whether an OAuth client was deleted."""

    deleted: bool = Field(description="True when the client existed and was deleted.")


class SetOAuthClientRequest(_Frozen):
    """Approve or refuse an OAuth client."""

    client_id: str = Field(
        min_length=1,
        max_length=2048,
        description="The client's id.",
        json_schema_extra=ui_field(label="Client ID"),
    )
    approved: bool = Field(
        description="True to allow the program; False refuses it and deletes its grants.",
        json_schema_extra=ui_field(
            label="Approved",
            widget="switch",
            help="Allow the program; turning it off refuses it and deletes its grants.",
        ),
    )


class GetAuditStatusRequest(_Frozen):
    """Ask whether the audit log is on."""


class AuditStatus(_Frozen):
    """Whether the audit log is on, whether the config file decides it, and whether its
    checkpoints can be signed."""

    enabled: bool
    configured: bool | None = None
    signed: bool | None = None
    """Whether checkpoints can be signed: None while the log is off; False when the secret
    store cannot be used, so no checkpoints are written."""
    warning: str | None = None
    """What is wrong with the signing key, when the store's key is not the published one."""
    accepted: list[AuditAcceptedKey] = Field(default_factory=list[AuditAcceptedKey])
    """Public keys accepted for imported logs, with the log, when and by whom."""
    choices: AuditChoices = Field(default_factory=AuditChoices.standard)
    """What is recorded now: every kind and every detail."""
    configured_choices: list[str] = Field(default_factory=list)
    """The choices the config file sets (they cannot be changed from the page)."""
    sets: dict[str, AuditChoices] = Field(default_factory=dict)
    """The three named sets (least, standard, everything), as the server defines them."""


class SetAuditEnabledRequest(_Frozen):
    """Turn the audit log on or off."""

    enabled: bool


class AuditEnabledChanged(_Frozen):
    """The audit log's new state, and whether the change was recorded in it."""

    enabled: bool
    recorded: bool = True


class SetAuditChoicesRequest(_Frozen):
    """Change what the audit log records: a set to start from, and/or single choices."""

    set: Literal["least", "standard", "everything"] | None = None
    changes: bool | None = None
    automations: bool | None = None
    ai_changes: bool | None = None
    ai_reads: bool | None = None
    reads: bool | None = None
    sensitive_reads: bool | None = None
    refused: bool | None = None
    streams: bool | None = None
    sign_ins: bool | None = None
    request: bool | None = None
    ai_contents: bool | None = None
    address: bool | None = None
    program: bool | None = None
    credential: bool | None = None
    links: bool | None = None
    changed: bool | None = None


class AuditChoicesChanged(_Frozen):
    """The choices in force now, and whether the change was recorded in the log."""

    choices: AuditChoices
    recorded: bool = True
    changed_on: list[str] = Field(default_factory=list)
    changed_off: list[str] = Field(default_factory=list)


class ListGroupsRequest(_Frozen):
    """A workspace's groups."""


class GroupSummary(_Frozen):
    """A group of people and agents in a workspace."""

    id: UUID = Field(description="The group's id.")
    workspace: WorkspaceName = Field(description="The workspace it belongs to.")
    name: GroupName = Field(description="Its name, unique in the workspace.")
    title: str = Field(default="", description="Its title.")
    description: Markdown = Field(default="", description="What it is for.")
    managed_by: GroupProvider = Field(description="Who manages it: people or `provider:<name>`.")
    members: list[GroupMemberName] = Field(
        default_factory=list, description="Its members: `user:<handle>` or `agent:<name>`."
    )


class GroupList(_Frozen):
    """A workspace's groups."""

    groups: list[GroupSummary] = Field(description="The groups, by name.")


class GetGroupRequest(_Frozen):
    """One group of a workspace."""

    name: GroupName = Field(
        description="The group's name.", json_schema_extra=ui_field(label="Group")
    )


class SetGroupRequest(_Frozen):
    """Create a group, or change its title and description."""

    name: GroupName = Field(
        description="The group's name.", json_schema_extra=ui_field(label="Group")
    )
    title: str | None = Field(
        default=None, description="Its title.", json_schema_extra=ui_field(label="Title")
    )
    description: Markdown | None = Field(
        default=None, description="What it is for.", json_schema_extra=ui_field(label="Description")
    )


class DeleteGroupRequest(_Frozen):
    """Delete a group of a workspace."""

    name: GroupName = Field(
        description="The group's name.", json_schema_extra=ui_field(label="Group")
    )
    force: bool = Field(
        default=False,
        description="Also remove the role bindings that name the group.",
        json_schema_extra=ui_field(label="Force", widget="switch"),
    )


class GroupDeleted(_Frozen):
    """Whether a group was deleted."""

    deleted: bool = Field(description="True when the group existed and was deleted.")


type _GroupMemberInput = Annotated[str, StringConstraints(pattern=r"^(user|agent|group):\S+$")]
"""A member named in a request: user:<handle>, agent:<name> or group:<name> (refused with a
clear reason by the operation, since groups do not nest)."""


class AddToGroupRequest(_Frozen):
    """Add a person or agent to a group."""

    name: GroupName = Field(
        description="The group's name.", json_schema_extra=ui_field(label="Group")
    )
    member: _GroupMemberInput = Field(
        description="The member to add: `user:<handle>` or `agent:<name>`.",
        json_schema_extra=ui_field(label="Member", placeholder="user:alice"),
    )


class RemoveFromGroupRequest(_Frozen):
    """Remove a person or agent from a group."""

    name: GroupName = Field(
        description="The group's name.", json_schema_extra=ui_field(label="Group")
    )
    member: _GroupMemberInput = Field(
        description="The member to remove: `user:<handle>` or `agent:<name>`.",
        json_schema_extra=ui_field(label="Member", placeholder="user:alice"),
    )


class GroupMemberRemoved(_Frozen):
    """Whether a member was removed from a group."""

    removed: bool = Field(description="True when they were in the group and were removed.")


class ListRolesRequest(_Frozen):
    """A workspace's roles."""


class RoleSummary(_Frozen):
    """A role a workspace may give: one of udl's built-in ones, or its own."""

    name: RoleName = Field(description="The role's name.")
    title: str = Field(default="", description="Its title.")
    description: Markdown = Field(default="", description="What it is for.")
    built_in: bool = Field(description="Whether it is one of udl's built-in roles.")
    statements: list[Statement] = Field(
        default_factory=lambda: list[Statement](),
        description="What the role allows or denies.",
    )


class RoleList(_Frozen):
    """A workspace's roles: the built-in ones, then its own."""

    roles: list[RoleSummary] = Field(description="The roles, built-in ones first.")


class SetRoleRequest(_Frozen):
    """Create a workspace's own role, or change one."""

    name: RoleName = Field(
        description="The role's name.",
        json_schema_extra=ui_field(label="Role", placeholder="reviewer"),
    )
    title: str | None = Field(
        default=None, description="Its title.", json_schema_extra=ui_field(label="Title")
    )
    description: Markdown | None = Field(
        default=None, description="What it is for.", json_schema_extra=ui_field(label="Description")
    )
    statements: list[Statement] = Field(
        default_factory=lambda: list[Statement](),
        description="What the role allows or denies (at most 50 statements).",
    )


class DeleteRoleRequest(_Frozen):
    """Delete a workspace's own role."""

    name: RoleName = Field(description="The role's name.", json_schema_extra=ui_field(label="Role"))


class RoleDeleted(_Frozen):
    """Whether a role was deleted."""

    deleted: bool = Field(description="True when the role existed and was deleted.")


class RoleBindingSummary(_Frozen):
    """A role given to a person, agent or group in a workspace."""

    id: UUID = Field(description="The binding's id.")
    workspace: WorkspaceName = Field(description="The workspace it is in.")
    subject: RoleSubject = Field(description="Who it is for: user:, agent: or group:.")
    role: RoleName = Field(description="The role given.")
    resource: str = Field(description="Where the role applies (workspace, or e.g. project:udl).")
    expires_at: AwareDatetime | None = Field(
        default=None, description="When the binding stops giving anything."
    )
    created_by: str = Field(default="", description="Who made the binding.")


class RoleBindingList(_Frozen):
    """Role bindings, filtered as asked."""

    bindings: list[RoleBindingSummary] = Field(description="The bindings, by subject and role.")


class ListBindingsRequest(_Frozen):
    """Role bindings, filtered by subject, role or resource."""

    subject: RoleSubject | None = Field(default=None, description="Only this subject's bindings.")
    role: RoleName | None = Field(default=None, description="Only bindings of this role.")
    resource: str | None = Field(default=None, description="Only bindings on this resource.")


class BindRoleRequest(_Frozen):
    """Give a person, agent or group a role, optionally limited to a resource and an expiry."""

    subject: RoleSubject = Field(
        description="Who it is for: `user:<handle>`, `agent:<name>` or `group:<name>`.",
        json_schema_extra=ui_field(label="Subject", placeholder="group:reviewers"),
    )
    role: RoleName = Field(
        description="The role given.",
        json_schema_extra=ui_field(label="Role", placeholder="reviewer"),
    )
    resource: str = Field(
        default="workspace",
        min_length=1,
        max_length=200,
        description="Where the role applies: workspace, or e.g. project:udl.",
        json_schema_extra=ui_field(label="Resource", placeholder="project:udl"),
    )
    expires_at: AwareDatetime | None = Field(
        default=None, description="When the binding stops giving anything."
    )


class UnbindRoleRequest(_Frozen):
    """Take away a role binding."""

    subject: RoleSubject = Field(description="Who it was for.")
    role: RoleName = Field(description="The role given.")
    resource: str = Field(
        default="workspace", min_length=1, max_length=200, description="Where it applied."
    )


class RoleBindingRemoved(_Frozen):
    """Whether a role binding was removed."""

    removed: bool = Field(description="True when the binding existed and was removed.")


class AccessRuleSummary(_Frozen):
    """One statement for one person, agent or group."""

    id: UUID = Field(description="The rule's id.")
    workspace: WorkspaceName = Field(description="The workspace it is in.")
    subject: RoleSubject = Field(description="Who it is for: user:, agent: or group:.")
    statement: Statement = Field(description="The statement it adds.")
    reason: Markdown = Field(default="", description="Why it exists (required for a deny).")
    expires_at: AwareDatetime | None = Field(
        default=None, description="When the rule stops applying."
    )
    created_by: str = Field(default="", description="Who made the rule.")


class SetAccessRuleRequest(_Frozen):
    """Add a statement for one person, agent or group."""

    subject: RoleSubject = Field(
        description="Who it is for: `user:<handle>`, `agent:<name>` or `group:<name>`.",
        json_schema_extra=ui_field(label="Subject", placeholder="user:alice"),
    )
    statement: Statement = Field(description="The statement to add.")
    reason: Markdown = Field(
        default="",
        max_length=500,
        description="Why it exists: required for a deny, and shown to the person it denies.",
        json_schema_extra=ui_field(label="Reason"),
    )
    expires_at: AwareDatetime | None = Field(
        default=None, description="When the rule stops applying."
    )


class DeleteAccessRuleRequest(_Frozen):
    """Delete an access rule."""

    rule_id: UUID = Field(description="The rule's id.")


class AccessRuleDeleted(_Frozen):
    """Whether an access rule was deleted."""

    deleted: bool = Field(description="True when the rule existed and was deleted.")
