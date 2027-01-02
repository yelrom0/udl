"""
-------------------
- operations.py -
-------------------

The hub's own operations (31.7): list, show, create, rename, suspend, resume, delete, export
and import workspaces. They are not a workspace's operations: they have their own registry, and
each interface publishes them beside the workspace operations (the same names and requests
through the CLI, the API and MCP).

An export writes the workspace's primary database to a SQLite file, beside a JSON manifest:
the workspace's name and title, what was copied, and the references of its secrets. The file
never holds a secret's value; importing a workspace copies the records only, and never brings
secrets with it.
"""

# System Imports
import hashlib
import logging
import os
import re
import secrets
import shutil
import tempfile
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Final
from uuid import UUID

# Package Imports
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, NonNegativeInt, ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from udl.audit.chain import AuditLogKeys, AuditPublicKey
from udl.audit.log import move_log

# Local Imports
from udl.audit.models import AuditEntry, AuditEntryView, GetAuditEntryRequest
from udl.audit.operations import audit_operations
from udl.automations.runtime import WorkspaceRuntimeStatus
from udl.clock import Clock
from udl.config import DBConnectionConfig, Settings, data_dir, expand_path
from udl.core.operations import (
    APISpec,
    Operation,
    OperationHints,
    UISpec,
    checks_paths,
    refuse_scopes,
    ui_field,
    valid_name,
)
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.models import DownloadQuery, SiteQuery
from udl.db.records import Record, RecordQuery, RecordScope, record_kinds
from udl.errors import (
    AlreadyExists,
    ConfigError,
    ConfirmationRequired,
    DatabaseError,
    DoesNotExist,
    DuplicateKey,
    NotAllowed,
)
from udl.hub.manager import connections_for
from udl.hub.names import current_name, workspace_called
from udl.hub.records import WORKSPACE_NAME_PATTERN, Workspace, WorkspaceStatus, workspace_not_found
from udl.hub.services import WorkspaceRuntimes, WorkspaceServices
from udl.people.access_changes import notify_access_changed
from udl.people.groups import Groups
from udl.people.leaving import follow_workspace, forget_workspace
from udl.people.lockout import Lockout
from udl.people.memberships import Memberships
from udl.people.notices import make_access_notice, record_access_notice
from udl.people.oauth_server import OAuthServer
from udl.people.operations import (
    AccessNoticeList,
    AccessNoticesSeen,
    AccessNoticeSummary,
    AuditChoicesChanged,
    AuditEnabledChanged,
    AuditStatus,
    CreateTokenRequest,
    DeleteOAuthClientRequest,
    DisableUserRequest,
    EnableUserRequest,
    GetAuditStatusRequest,
    GetMeRequest,
    GetUserRequest,
    InviteLink,
    InviteList,
    InviteRevoked,
    InviteSummary,
    InviteUserRequest,
    ListAccessNoticesRequest,
    ListInvitesRequest,
    ListMySessionsRequest,
    ListOAuthClientsRequest,
    ListOAuthGrantsRequest,
    ListSignInLocksRequest,
    ListTokensRequest,
    ListUsersRequest,
    LockedAccount,
    LockedAddress,
    MarkAccessNoticesSeenRequest,
    Me,
    MemberRemoved,
    OAuthClientDeleted,
    OAuthClientList,
    OAuthClientSummary,
    OAuthGrantList,
    OAuthGrantRevoked,
    OAuthGrantSummary,
    RemoveMemberRequest,
    ResetSignInLockRequest,
    ResetSignInRequest,
    RevokeInviteRequest,
    RevokeOAuthGrantRequest,
    RevokeSessionRequest,
    RevokeTokenRequest,
    SessionList,
    SessionRevoked,
    SessionSummary,
    SetAuditChoicesRequest,
    SetAuditEnabledRequest,
    SetHubAdminRequest,
    SetMembershipRequest,
    SetOAuthClientRequest,
    SignInLockCleared,
    SignInLocks,
    SignInResetLink,
    TokenIssued,
    TokenList,
    TokenRevoked,
    TokenSummary,
    UserList,
    UserSummary,
)
from udl.people.principals import (
    OWNER,
    Principal,
    PrincipalKind,
    browser_caller,
    current_principal,
)
from udl.people.records import (
    INVITE_LIFETIME,
    RESET_LIFETIME,
    AccessNotice,
    AccessNoticeKind,
    AccessToken,
    Group,
    Invite,
    Membership,
    OAuthClient,
    OAuthGrant,
    PersonSession,
    Role,
    SignInReset,
    User,
    UserHandle,
    UserStatus,
)
from udl.people.roles import AccessContext
from udl.people.sessions import PersonSessions, is_confirmed
from udl.people.tokens import AccessTokens
from udl.plugins.databases.base import DatabasePlugin
from udl.plugins.registry import DATABASES
from udl.plugins.secrets.base import SecretRef

log = logging.getLogger(__name__)

_CONFIG: Final = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)

WorkspaceName = Annotated[
    str,
    Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9-]*$",
        description="The workspace's name: lowercase letters, digits and hyphens.",
    ),
]


class _Frozen(BaseModel):
    model_config = _CONFIG


class ListWorkspacesRequest(_Frozen):
    """Every workspace on the hub."""


class WorkspaceList(_Frozen):
    """The hub's workspaces."""

    workspaces: list[Workspace] = Field(description="Every workspace, by name.")


class HubStatusRequest(_Frozen):
    """The hub's own status."""


class HubStatus(_Frozen):
    """The hub's status: each workspace's runtime and any hub database error."""

    workspaces: list[WorkspaceRuntimeStatus] = Field(
        default_factory=list[WorkspaceRuntimeStatus],
        description="Each workspace's runtime, by name.",
    )
    hub_error: str | None = Field(
        default=None,
        description=(
            "What is wrong with the hub's own database, when it cannot be read (no passwords)."
        ),
    )


class WorkspaceRequest(_Frozen):
    """One workspace, by name."""

    name: WorkspaceName = Field(description="The workspace's name.")


class CreateWorkspaceRequest(_Frozen):
    """Create a workspace."""

    name: WorkspaceName = Field(description="The workspace's name.")
    title: str = Field(default="", description="A title for people to read.")


class RenameWorkspaceRequest(_Frozen):
    """Rename a workspace. Nothing it keeps is moved, and its old name still leads to it."""

    name: WorkspaceName = Field(
        description="The workspace's name.",
        json_schema_extra=ui_field(label="Workspace", placeholder="default"),
    )
    new_name: WorkspaceName = Field(
        description="What to call it: lowercase letters, digits and hyphens, at most 40.",
        json_schema_extra=ui_field(label="New name", placeholder="personal"),
    )


class DeleteWorkspaceRequest(_Frozen):
    """Delete a workspace, after confirming its name."""

    name: WorkspaceName = Field(description="The workspace's name.")
    confirm: str = Field(description="The workspace's name again, to confirm the deletion.")


class ExportWorkspaceRequest(_Frozen):
    """Export a workspace's records to a file."""

    name: WorkspaceName = Field(description="The workspace's name.")
    file: Path = Field(description="The SQLite file to write.")


class ImportWorkspaceRequest(_Frozen):
    """Import a workspace's records from an export file."""

    file: Path = Field(description="The SQLite file an export wrote.")
    name: WorkspaceName = Field(description="The name of the new workspace.")


class WorkspaceExportManifest(_Frozen):
    """What an export file holds: the workspace's details, what was copied and its secret
    references (never their values)."""

    workspace: str = Field(description="The exported workspace's name.")
    title: str = Field(default="", description="The exported workspace's title.")
    exported_at: AwareDatetime = Field(description="When the export was made.")
    sites: NonNegativeInt = Field(default=0, description="Sites copied.")
    strategies: NonNegativeInt = Field(default=0, description="Strategies copied.")
    downloads: NonNegativeInt = Field(default=0, description="Downloads copied.")
    records: dict[str, NonNegativeInt] = Field(
        default_factory=dict[str, NonNegativeInt], description="Records copied, by kind."
    )
    secrets: list[SecretRef] = Field(
        default_factory=list[SecretRef],
        description="Secret references the workspace held (not values).",
    )


class ExportWorkspaceResponse(_Frozen):
    """The file an export wrote, and its manifest."""

    file: Path = Field(description="The SQLite file written.")
    manifest: WorkspaceExportManifest = Field(description="What the file holds.")


@dataclass
class _Counts:
    sites: int = 0
    strategies: int = 0
    downloads: int = 0
    records: dict[str, int] = field(default_factory=dict[str, int])


# ---------------------------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------------------------


def _browser_page(name: str) -> str | None:
    """The generated hub page that holds operation `name`, or None (from the one page table)."""
    from udl.interfaces.web.generated import page_for_operation  # (avoids the import circle)

    return page_for_operation(name)


def browser_hint(settings: Settings, name: str) -> str:
    """Where in a browser the operation `name` is done."""
    page = _browser_page(name)
    base = str(settings.hub.public_url or "").rstrip("/")
    if page:
        where = f"{base}/ui/p/{page}/" if base else f"/ui/p/{page}/"
        return f"Open {where} in a browser and sign in to do this."
    return "Sign in to the hub in a browser to do this."


async def _no_agents(_: str) -> bool:
    return False


class HubOperations:
    """The hub's workspace operations, on a started WorkspaceServices (and the runtimes, when
    they are running)."""

    def __init__(
        self,
        services: WorkspaceServices,
        runtimes: WorkspaceRuntimes | None = None,
        oauth_server: Callable[[], OAuthServer | None] | None = None,
        lockout: Callable[[], Lockout | None] | None = None,
    ) -> None:
        self.services = services
        self.runtimes = runtimes
        self.oauth_server = oauth_server
        self.lockout = lockout

    def _sign_in_lockout(self) -> Lockout:
        found = self.lockout() if self.lockout is not None else None
        if found is None:
            raise ConfigError(
                "Sign-in locks are kept by a running hub",
                hint="Use the running hub's API or a logged-in hub (`--hub <name>`).",
            )
        return found

    def _forget_oauth(self, workspace: str) -> None:
        if self.oauth_server is None:
            return
        server = self.oauth_server()
        if server is not None:
            server.forget_workspace(workspace)

    def _forget_oauth_client(self, client_id: str) -> None:
        if self.oauth_server is None:
            return
        server = self.oauth_server()
        if server is not None:
            server.forget_client(client_id)

    @property
    def hub(self) -> DatabasePlugin:
        """The hub's own database."""
        manager = self.services.hub
        return manager.database(manager.primary)

    @property
    def settings(self) -> Settings:
        return self.services.settings

    async def call(self, name: str, request: BaseModel) -> BaseModel:
        """Run the hub operation called `name`, with `request`, checking its hub rule."""
        from udl.audit.writer import (
            AUDIT_WRITE_SECONDS,
            audit_switch,
            check_audit,
            write_or_keep_small,
        )
        from udl.people.permissions import required_permission
        from udl.people.principals import current_principal

        op = hub_operations()[name]
        enabled, choices = await audit_switch(self.services.audit_state, self.settings.audit)
        if enabled:
            await self.services.start_checkpoint_loop()
        if name != "set_audit_enabled":
            await check_audit(
                self.services.audit_state,
                self.services.hub,
                "hub",
                read_only=op.hints.read_only,
                enabled=enabled,
                label="The hub's",
            )
        who = current_principal.get()
        outcome_error: BaseException | None = None
        result: BaseModel | None = None
        # (A renamed workspace is found by its old name; a refusal says the name that was asked
        # for, so nobody learns the new one.)
        asked = getattr(request, "workspace", None)
        request = await self._under_current_names(request)
        try:
            if op.hints.browser_only and not browser_caller(who):
                raise NotAllowed(
                    f"{name} is done in a browser",
                    hint=browser_hint(self.settings, name),
                )
            if who is not None:
                refuse_scopes(who, name, op.hints)
                if who.kind in (PrincipalKind.AGENT, PrincipalKind.CHAT):
                    if name != "get_me":
                        raise NotAllowed(
                            f"{name} is not one of the operations an agent or a chat may call",
                            hint="Only the person's own account operations are allowed here.",
                        )
                    rule = None

                else:
                    rule = op.hub_rule or "hub"
                if rule in ("own", "workspace") and who.kind not in (
                    PrincipalKind.OWNER,
                    PrincipalKind.USER,
                ):
                    raise NotAllowed(
                        f"{name} is only for a person's own account",
                        hint="Sign in as a person, or use the server's owner's key.",
                    )
                if who.workspaces is not None:
                    named = getattr(request, "workspace", None)
                    if isinstance(named, str) and named and named not in who.workspaces:
                        raise NotAllowed(
                            f"{name} is not allowed for workspace {asked!r}",
                            hint="This token is limited to other workspaces.",
                        )
                    if "workspaces" in type(request).model_fields:
                        wanted = getattr(request, "workspaces", None)
                        if wanted is None:
                            raise NotAllowed(
                                f"{name} cannot make a token for all of your workspaces",
                                hint="Name only the workspaces this token is limited to.",
                            )
                        if any(workspace not in who.workspaces for workspace in wanted):
                            raise NotAllowed(
                                f"{name} names a workspace outside this token's limit",
                                hint="Name only the workspaces this token is limited to.",
                            )
                if rule == "hub":
                    await self._require_hub(who, name)
                elif rule == "workspace":
                    workspace = getattr(request, "workspace", None)
                    if isinstance(workspace, str) and workspace:
                        if who.kind is PrincipalKind.USER and not who.is_hub_admin:
                            member = bool(
                                await self.hub.list_records(
                                    Membership,
                                    RecordQuery(
                                        where={"user": who.name, "workspace": workspace},
                                        limit=1,
                                    ),
                                )
                            )
                            if not member:
                                raise workspace_not_found(str(asked))
                        await self._require_on_workspace(who, workspace, required_permission(op))
                    else:
                        await self._require_hub(who, name)
                elif rule == "own":
                    target = getattr(request, "user", None)
                    if (
                        isinstance(target, str)
                        and target
                        and not (who.kind is PrincipalKind.USER and target == who.name)
                    ):
                        await self._require_hub(who, name)
                    if who.workspaces is not None and name != "get_me":
                        raise NotAllowed(
                            f"{name} is about your whole account, and this token is limited to "
                            f"{', '.join(sorted(who.workspaces))}",
                            hint="Use a session or a token that is not limited to a workspace.",
                        )
            if op.hints.browser_only and who is not None and who.kind is PrincipalKind.USER:
                session = None
                if who.credential is not None:
                    try:
                        session = await self.services.hub.get_record(
                            PersonSession, UUID(who.credential)
                        )
                    except ValueError:
                        session = None
                if session is None or not is_confirmed(session, self.services.clock.now()):
                    raise ConfirmationRequired(
                        "Confirm it's you first",
                        hint="Confirm with your password or a passkey.",
                    )
            if not isinstance(request, op.request):
                request = op.request.model_validate(request.model_dump())
            result = await op.method(self, request)
            return result

        except BaseException as error:
            outcome_error = error
            raise
        finally:
            if enabled:
                await write_or_keep_small(
                    state=self.services.audit_state,
                    db=self.services.hub,
                    log_name="hub",
                    audit=self.settings.audit,
                    enabled=True,
                    clock=self.services.clock,
                    op=op,
                    who=who,
                    request=request,
                    result=result,
                    error=outcome_error,
                    workspace=None,
                    key_store=self.services.base_store(),
                    keys_db=self.services.hub,
                    secret_store=self.services.base_store(),
                    choices=choices,
                    seconds=AUDIT_WRITE_SECONDS * 4,
                )

    async def _under_current_names(self, request: BaseModel) -> BaseModel:
        """`request` with the workspaces it names (`workspace`, `workspaces`) as they are called
        now."""
        hub = self.services.hub
        changed: dict[str, object] = {}
        workspace = getattr(request, "workspace", None)
        if isinstance(workspace, str) and workspace:
            changed["workspace"] = await current_name(hub, workspace)
        workspaces: list[str] | None = getattr(request, "workspaces", None)
        if workspaces is not None:
            names = [await current_name(hub, name) for name in workspaces]
            changed["workspaces"] = list(dict.fromkeys(names))
        if all(getattr(request, field) == value for field, value in changed.items()):
            return request
        return request.model_copy(update=changed)

    async def get_audit_status(self, request: GetAuditStatusRequest) -> AuditStatus:
        from udl.audit.switch import audit_status
        from udl.audit_choices import AuditChoices

        enabled, configured, signed, choices, configured_choices, warning = await audit_status(
            self.services.audit_state,
            self.settings,
            key_store=self.services.base_store(),
            keys_db=self.services.hub,
        )
        from udl.audit.keys import AuditAcceptedKey

        accepted = await self.services.hub.list_records(AuditAcceptedKey, RecordQuery())
        return AuditStatus(
            enabled=enabled,
            configured=configured,
            signed=signed,
            warning=warning,
            accepted=accepted,
            choices=choices,
            configured_choices=configured_choices,
            sets={
                "least": AuditChoices.least(),
                "standard": AuditChoices.standard(),
                "everything": AuditChoices.everything(),
            },
        )

    async def set_audit_choices(self, request: SetAuditChoicesRequest) -> AuditChoicesChanged:
        from udl.audit.switch import switch_audit_choices
        from udl.people.principals import current_principal

        choices, recorded, changed_on, changed_off = await switch_audit_choices(
            self.services.hub,
            "hub",
            state=self.services.audit_state,
            who=current_principal.get(),
            clock=self.services.clock,
            audit=self.settings.audit,
            request=request,
            key_store=self.services.base_store(),
        )
        return AuditChoicesChanged(
            choices=choices,
            recorded=recorded,
            changed_on=changed_on,
            changed_off=changed_off,
        )

    async def get_audit_entry(self, request: GetAuditEntryRequest) -> AuditEntryView:
        from udl.audit.contents import entry_view, may_see_entry_contents

        async def may_see(entry: AuditEntry) -> bool:
            return await may_see_entry_contents(
                None,
                entry,
                workspace=None,
                hub=self.services.hub,
                db=None,
                registry=self.services.registry,
            )

        found = await entry_view(self.services.hub, "hub", request.seq, may_see=may_see)
        if found is None:
            raise DoesNotExist(
                f"There is no audit entry {request.seq}",
                hint="The audit log's entries are numbered from 1.",
            )
        return found

    async def set_audit_enabled(self, request: SetAuditEnabledRequest) -> AuditEnabledChanged:
        from udl.audit.switch import switch_audit
        from udl.people.principals import current_principal

        recorded = await switch_audit(
            self.services.hub,
            "hub",
            state=self.services.audit_state,
            who=current_principal.get(),
            clock=self.services.clock,
            audit=self.settings.audit,
            enabled=request.enabled,
            key_store=self.services.base_store(),
            keys_db=self.services.hub,
        )
        if request.enabled:
            await self.services.start_checkpoint_loop()
        return AuditEnabledChanged(enabled=request.enabled, recorded=recorded)

    async def _require_hub(self, who: Principal, name: str) -> None:
        """Refuse `who` unless they hold hub.admin on the hub."""
        from udl.people.grants import statements_for
        from udl.people.policy import evaluate

        if who.workspaces is not None:
            raise NotAllowed(
                f"{name} needs the hub.admin permission, and a workspace-limited token cannot "
                "use it",
                hint="Use a session or a token that is not limited to one workspace.",
            )
        statements = await statements_for(
            who,
            None,
            hub=self.services.hub,
            db=None,
            registry=self.services.registry,
        )
        if not evaluate(statements, "hub.admin", "hub").allowed:
            raise NotAllowed(
                f"{name} needs the hub.admin permission",
                hint="Only a hub admin may do that.",
            )

    async def _require_on_workspace(self, who: Principal, workspace: str, permission: str) -> None:
        """Refuse `who` unless they hold `permission` on the workspace named in the request."""
        if not await self._holds(who, workspace, permission):
            raise NotAllowed(
                f"{permission} is needed here",
                hint="Ask a workspace owner or admin for access.",
            )

    async def _workspace(self, name: str) -> Workspace:
        found = await self.hub.list_records(Workspace, RecordQuery(where={"name": name}, limit=1))
        if not found:
            raise workspace_not_found(name)
        return found[0]

    @asynccontextmanager
    async def _access_context(self, workspace: str) -> AsyncGenerator[AccessContext]:
        """The access context for `workspace`: its own database for the apps' records (a
        temporary connection when the workspace is not running), the hub's for people and
        groups."""
        record = await self._workspace(workspace)
        async with self.services.read_database(record) as db:
            yield AccessContext(
                workspace=workspace,
                hub_db=self.services.hub,
                db=db,
                registry=self.services.registry,
            )

    def _memberships(self) -> Memberships:
        return Memberships(self.services.hub, on_removed=self._forget_person)

    async def _forget_person(self, user: UserHandle, workspace: WorkspaceName) -> None:
        await self._remove_person_from_groups(workspace, user)
        await self.services.forget_person(workspace, user)

    async def _remove_person_from_groups(self, workspace: str, user: str) -> None:
        """Take `user` out of the workspace's groups in the hub's database, without starting
        the workspace's service (it may be suspended or unable to start)."""

        async def changed(group: Group, added: list[str], removed: list[str]) -> None:
            await self.services.publish_group_changed(workspace, group.name, added, removed)

        groups = Groups(
            self.services.hub,
            hub=True,
            workspace=workspace,
            agent_exists=_no_agents,
            on_changed=changed,
        )
        await groups.remove_member_everywhere(f"user:{user}")

    async def _user(self, handle: str) -> User:
        found = await self.hub.list_records(User, RecordQuery(where={"handle": handle}, limit=1))
        if not found:
            raise DoesNotExist(
                f"No user called {handle!r}",
                hint="List the users with `udl users` (or GET /hub/users).",
            )
        return found[0]

    def _user_summary(
        self, user: User, role: Role | None = None, *, admin: bool = False
    ) -> UserSummary:
        return UserSummary(
            id=user.id,
            handle=user.handle,
            display_name=user.display_name,
            email=user.email if admin else None,
            status=user.status if admin else None,
            hub_admin=user.hub_admin if admin else None,
            role=role,
        )

    def _token_summary(self, record: AccessToken) -> TokenSummary:
        return TokenSummary(
            id=record.id,
            user=record.user,
            name=record.name,
            prefix=record.prefix,
            scopes=list(record.scopes),
            workspaces=list(record.workspaces) if record.workspaces is not None else None,
            created_at=record.created_at,
            expires_at=record.expires_at,
            last_used_at=record.last_used_at,
        )

    async def _target_user(self, who: Principal, user: UserHandle | None) -> User | None:
        if user is not None:
            return await self._user(user)
        if who.kind is PrincipalKind.USER:
            return await self._user(who.name)
        return None

    async def get_me(self, request: GetMeRequest) -> Me:
        from udl.people.principals import current_principal

        who = current_principal.get() or OWNER
        return Me(
            kind=who.kind,
            name=who.name,
            workspace=who.workspace,
            role=who.role,
            scopes=sorted(who.scopes) if who.scopes is not None else None,
            hub_admin=who.is_hub_admin,
            public_url=(
                str(self.settings.hub.public_url).rstrip("/")
                if self.settings.hub.public_url is not None
                else None
            ),
        )

    async def _holds(self, who: Principal, workspace: str, permission: str) -> bool:
        """Whether `who` holds `permission` on `workspace`."""
        if who.is_hub_admin:
            return True
        from udl.people.grants import statements_for
        from udl.people.policy import evaluate

        try:
            record = await self._workspace(workspace)
        except DoesNotExist:
            return False
        async with self.services.read_database(record) as db:
            statements = await statements_for(
                who,
                workspace,
                hub=self.services.hub,
                db=db,
                registry=self.services.registry,
            )
        return evaluate(statements, permission, "workspace").allowed

    async def _swap_retrying[R: Record](
        self,
        record: R,
        kind: type[R],
        change: Callable[[R], R],
        *,
        missing: str,
        missing_hint: str,
        conflict: str,
        conflict_hint: str,
    ) -> tuple[R, R]:
        """Swap a changed record, retrying when another request changed it first.
        Returns the record before the swap and the one stored after it."""
        for _ in range(5):
            updated = change(record)
            if await self.services.hub.swap_record(record, updated):
                return record, updated
            fresh = await self.hub.get_record(kind, record.id)
            if fresh is None:
                raise DoesNotExist(missing, hint=missing_hint)
            record = fresh
        raise AlreadyExists(conflict, hint=conflict_hint)

    async def _swap_user(self, user: User, **fields: object) -> tuple[User, User]:
        """Change a user's record with swap_record, retrying a lost race."""
        return await self._swap_retrying(
            user,
            User,
            lambda current: current.model_copy(update=fields),
            missing="No such user",
            missing_hint="List the users with `udl users`.",
            conflict="The user was changed by another request at the same time",
            conflict_hint="Try the command again.",
        )

    async def list_users(self, request: ListUsersRequest) -> UserList:
        from udl.people.principals import current_principal

        who = current_principal.get()
        if request.workspace is None:
            users = await self.hub.list_records(User, RecordQuery())
            summaries = [
                self._user_summary(user, admin=True)
                for user in sorted(users, key=lambda one: one.handle)
            ]
            return UserList(users=summaries)
        await self._workspace(request.workspace)
        admin_view = (
            who is None
            or who.is_hub_admin
            or await self._holds(who, request.workspace, "people.admin")
        )
        memberships = await self._memberships().for_workspace(request.workspace)
        users = await self.hub.list_records(User, RecordQuery())
        by_handle = {user.handle: user for user in users}
        summaries: list[UserSummary] = []
        for membership in sorted(memberships, key=lambda one: one.user):
            user = by_handle.get(membership.user)
            if user is not None:
                summaries.append(self._user_summary(user, membership.role, admin=admin_view))
        return UserList(users=summaries)

    async def get_user(self, request: GetUserRequest) -> UserSummary:
        user = await self._user(request.user)
        return self._user_summary(user, admin=True)

    async def _require_invite(
        self, who: Principal, workspace: str, role: Role, hub_admin: bool
    ) -> None:
        """Refuse `who` unless they may make this invitation now."""
        await self._require_on_workspace(who, workspace, "people.admin")
        if role is Role.OWNER:
            await self._require_on_workspace(who, workspace, "workspace.owners")
        if hub_admin:
            await self._require_hub(who, "invite_user")

    async def _sender_principal(
        self, handle: str, *, workspace: str | None = None
    ) -> Principal | None:
        """The sender named by a link, as a principal, or None when they are not active."""
        if handle == "owner":
            return OWNER
        found = await self.hub.list_records(User, RecordQuery(where={"handle": handle}, limit=1))
        if not found:
            return None
        user = found[0]
        if user.status is not UserStatus.ACTIVE:
            return None
        return Principal(
            kind=PrincipalKind.USER,
            name=user.handle,
            user_id=user.id,
            hub_admin=user.hub_admin,
            workspace=workspace,
        )

    async def invite_stands(
        self,
        invite: Invite,
        *,
        cache: dict[tuple[str, str, Role, bool], bool] | None = None,
    ) -> bool:
        """Whether the link still works: unused, unexpired, and its sender may still make it."""
        if invite.used_by is not None or invite.expires_at <= self.services.clock.now():
            return False
        if invite.created_by == "owner":
            return True
        key = (invite.workspace, invite.created_by, invite.role, invite.hub_admin)
        if cache is not None and key in cache:
            return cache[key]
        stands = await self._sender_stands(invite)
        if cache is not None:
            cache[key] = stands
        return stands

    async def _sender_stands(self, invite: Invite) -> bool:
        who = await self._sender_principal(invite.created_by, workspace=invite.workspace)
        if who is None:
            return False
        if who.is_owner:
            return True
        try:
            await self._require_invite(who, invite.workspace, invite.role, invite.hub_admin)
        except NotAllowed, DoesNotExist:
            return False
        return True

    async def invite_user(self, request: InviteUserRequest) -> InviteLink:
        from udl.people.principals import current_principal

        who = current_principal.get()
        await self._workspace(request.workspace)
        if who is not None:
            await self._require_invite(who, request.workspace, request.role, request.hub_admin)
        from udl.people.permissions import workspace_statements
        from udl.people.roles import ensure_may_change

        async with self._access_context(request.workspace) as context:
            await ensure_may_change(
                context,
                None,
                [],
                list(workspace_statements(request.role.value)),
                touches_owner=request.role is Role.OWNER,
            )
        email = request.email.strip().lower()
        if not email:
            raise ConfigError(
                "An invitation needs an email address",
                hint="Give the email address to invite.",
            )
        existing = await self.hub.list_records(User, RecordQuery(where={"email": email}, limit=1))
        if existing:
            raise AlreadyExists(
                "An account with that email already exists",
                hint="Add them to the workspace with set_membership instead.",
            )
        public_url = self.settings.hub.public_url
        if public_url is None:
            raise ConfigError(
                "An invitation needs the hub's public URL",
                hint="Set hub.public_url in the hub's config so the link is complete.",
            )
        base = str(public_url).rstrip("/")
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        created_by = who.name if who is not None and who.kind is PrincipalKind.USER else "owner"
        # (A second invitation for the same email and workspace replaces the first.)
        previous = await self.hub.list_records(
            Invite, RecordQuery(where={"email": email, "workspace": request.workspace})
        )
        for invite in previous:
            if invite.used_by is None:
                await self.hub.delete_record(Invite, invite.id)
        stored = await self.hub.upsert_record(
            Invite(
                workspace=request.workspace,
                role=request.role,
                email=email,
                token_hash=digest,
                expires_at=self.services.clock.now() + INVITE_LIFETIME,
                created_by=created_by,
                hub_admin=request.hub_admin,
            )
        )
        link = f"{base}/ui/invite#{token}"
        return InviteLink(
            id=stored.id,
            workspace=stored.workspace,
            email=stored.email,
            role=stored.role,
            hub_admin=stored.hub_admin,
            link=link,
            expires_at=stored.expires_at,
        )

    async def reset_stands(self, reset: SignInReset) -> bool:
        """Whether the reset link still works: unused, unexpired, and its sender may still
        reset a person's sign-in."""
        if reset.used or reset.expires_at <= self.services.clock.now():
            return False
        who = await self._sender_principal(reset.created_by)
        if who is None:
            return False
        if who.is_owner:
            return True
        try:
            await self._require_hub(who, "reset_sign_in")
        except NotAllowed, DoesNotExist:
            return False
        return True

    async def reset_sign_in(self, request: ResetSignInRequest) -> SignInResetLink:
        from udl.people.principals import current_principal

        who = current_principal.get()
        user = await self._user(request.user)
        if user.status is not UserStatus.ACTIVE:
            raise NotAllowed(
                "Only an active account can reset its sign-in",
                hint="Enable the account first.",
            )
        public_url = self.settings.hub.public_url
        if public_url is None:
            raise ConfigError(
                "A sign-in reset needs the hub's public URL",
                hint="Set hub.public_url in the hub's config so the link is complete.",
            )
        base = str(public_url).rstrip("/")
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        created_by = who.name if who is not None and who.kind is PrincipalKind.USER else "owner"
        # (A new reset link replaces every earlier one for the same person, used or not.)
        previous = await self.hub.list_records(
            SignInReset, RecordQuery(where={"user": user.handle})
        )
        for reset in previous:
            await self.hub.delete_record(SignInReset, reset.id)
        notice = make_access_notice(
            user=user.handle,
            user_id=user.id,
            what=AccessNoticeKind.SIGN_IN_RESET,
            by=who,
            at=self.services.clock.now(),
        )
        created = await self.services.hub.upsert_records(
            [
                SignInReset(
                    user=user.handle,
                    user_id=user.id,
                    token_hash=digest,
                    expires_at=self.services.clock.now() + RESET_LIFETIME,
                    created_by=created_by,
                ),
                *([notice] if notice is not None else []),
            ]
        )
        stored = created[0]
        if not isinstance(stored, SignInReset):
            raise RuntimeError("the created record is not a sign-in reset")
        link = f"{base}/ui/reset#{token}"
        return SignInResetLink(
            id=stored.id,
            user=stored.user,
            link=link,
            expires_at=stored.expires_at,
        )

    async def list_sign_in_locks(self, request: ListSignInLocksRequest) -> SignInLocks:
        locks = self._sign_in_lockout().locks()
        return SignInLocks(
            accounts=[LockedAccount(user=one.user, until=one.until) for one in locks.accounts],
            addresses=[
                LockedAddress(address=one.address, until=one.until) for one in locks.addresses
            ],
        )

    async def reset_sign_in_lock(self, request: ResetSignInLockRequest) -> SignInLockCleared:
        who = current_principal.get() or OWNER
        match (request.user, request.address):
            case (None, str(address)):
                self._sign_in_lockout().reset_address(address)
                log.info("%s cleared the sign-in lock for address %s", who.name, address)
                return SignInLockCleared(address=address)
            case (str(user), None):
                self._sign_in_lockout().reset_user(user)
                log.info("%s cleared the sign-in lock for account %s", who.name, user)
                return SignInLockCleared(user=user)
            case _:
                raise ConfigError("Name an account or an address, not both")

    async def list_invites(self, request: ListInvitesRequest) -> InviteList:
        await self._workspace(request.workspace)
        found = await self.hub.list_records(
            Invite, RecordQuery(where={"workspace": request.workspace})
        )
        found.sort(key=lambda invite: (invite.created_at, invite.id), reverse=True)
        summaries: list[InviteSummary] = []
        cache: dict[tuple[str, str, Role, bool], bool] = {}
        for invite in found:
            summaries.append(
                InviteSummary(
                    id=invite.id,
                    workspace=invite.workspace,
                    email=invite.email,
                    role=invite.role,
                    hub_admin=invite.hub_admin,
                    created_by=invite.created_by,
                    used_by=invite.used_by,
                    expires_at=invite.expires_at,
                    stands=await self.invite_stands(invite, cache=cache),
                )
            )
        return InviteList(invites=summaries)

    async def revoke_invite(self, request: RevokeInviteRequest) -> InviteRevoked:
        await self._workspace(request.workspace)
        invite = await self.hub.get_record(Invite, request.invite_id)
        if invite is None:
            raise DoesNotExist(
                "No such invitation for that workspace",
                hint="List the invitations with `udl users invites`.",
            )
        if invite.workspace != request.workspace:
            raise DoesNotExist(
                "No such invitation for that workspace",
                hint="List the invitations with `udl users invites`.",
                hidden=True,
            )
        from udl.people.permissions import workspace_statements
        from udl.people.roles import ensure_may_change

        async with self._access_context(invite.workspace) as context:
            await ensure_may_change(
                context,
                None,
                list(workspace_statements(invite.role.value)),
                [],
                touches_owner=invite.role is Role.OWNER,
            )
        return InviteRevoked(revoked=await self.hub.delete_record(Invite, invite.id))

    async def set_membership(self, request: SetMembershipRequest) -> Membership:
        from udl.people.principals import current_principal

        who = current_principal.get()
        await self._workspace(request.workspace)
        user = await self._user(request.user)
        memberships = self._memberships()
        existing = await memberships.get(request.user, request.workspace)
        if who is not None and (
            request.role is Role.OWNER or (existing is not None and existing.role is Role.OWNER)
        ):
            await self._require_on_workspace(who, request.workspace, "workspace.owners")
        from udl.people.permissions import workspace_statements
        from udl.people.roles import ensure_may_change

        before = list(workspace_statements(existing.role.value)) if existing is not None else []
        async with self._access_context(request.workspace) as context:
            await ensure_may_change(
                context,
                None,
                before,
                list(workspace_statements(request.role.value)),
                touches_owner=(
                    request.role is Role.OWNER
                    or (existing is not None and existing.role is Role.OWNER)
                ),
            )
        notice: AccessNotice | None = None
        if existing is None:
            notice = make_access_notice(
                user=user.handle,
                user_id=user.id,
                what=AccessNoticeKind.MEMBER_ADDED,
                workspace=request.workspace,
                at=self.services.clock.now(),
            )
        elif existing.role is not request.role:
            notice = make_access_notice(
                user=user.handle,
                user_id=user.id,
                what=AccessNoticeKind.ROLE_CHANGED,
                workspace=request.workspace,
                at=self.services.clock.now(),
            )
        return await memberships.set(
            request.user,
            request.workspace,
            request.role,
            also=[notice] if notice is not None else [],
        )

    async def remove_member(self, request: RemoveMemberRequest) -> MemberRemoved:
        from udl.people.principals import current_principal

        who = current_principal.get()
        await self._workspace(request.workspace)
        memberships = self._memberships()
        existing = await memberships.get(request.user, request.workspace)
        if existing is None:
            return MemberRemoved(removed=False)
        if who is not None and existing.role is Role.OWNER:
            await self._require_on_workspace(who, request.workspace, "workspace.owners")
        from udl.people.permissions import workspace_statements
        from udl.people.roles import ensure_may_change

        async with self._access_context(request.workspace) as context:
            await ensure_may_change(
                context,
                None,
                list(workspace_statements(existing.role.value)),
                [],
                touches_owner=existing.role is Role.OWNER,
            )
        user = await self._user(request.user)
        removed = await memberships.remove(request.user, request.workspace)
        if removed:
            try:
                await record_access_notice(
                    self.services.hub,
                    user=user.handle,
                    user_id=user.id,
                    what=AccessNoticeKind.MEMBER_REMOVED,
                    workspace=request.workspace,
                    at=self.services.clock.now(),
                )
            except Exception:
                log.exception("Writing an access notice for %r failed", user.handle)
        return MemberRemoved(removed=removed)

    async def disable_user(self, request: DisableUserRequest) -> UserSummary:
        from udl.people.principals import current_principal

        who = current_principal.get()
        if who is not None and who.kind is PrincipalKind.USER and who.name == request.user:
            raise NotAllowed(
                "You cannot disable your own account",
                hint="Ask another hub admin to disable it.",
            )
        user = await self._user(request.user)
        _, updated = await self._swap_user(user, status=UserStatus.DISABLED)
        await PersonSessions(self.services.hub, clock=self.services.clock).sign_out_everywhere(
            user.id
        )
        for reset in await self.hub.list_records(
            SignInReset, RecordQuery(where={"user": user.handle})
        ):
            await self.hub.delete_record(SignInReset, reset.id)
        tokens = AccessTokens(self.services.hub, clock=self.services.clock)
        for token in await tokens.list(user.handle):
            if token.user_id == user.id:
                await tokens.revoke(token.id)
        from udl.people.records import OAuthGrant

        for grant in await self.hub.list_records(
            OAuthGrant, RecordQuery(where={"user_id": user.id})
        ):
            await self.hub.delete_record(OAuthGrant, grant.id)
            notify_access_changed(user_id=grant.user_id, credential=grant.client_id)
        notify_access_changed(user_id=user.id)
        return self._user_summary(updated, admin=True)

    async def enable_user(self, request: EnableUserRequest) -> UserSummary:
        user = await self._user(request.user)
        _, updated = await self._swap_user(user, status=UserStatus.ACTIVE)
        return self._user_summary(updated, admin=True)

    async def set_hub_admin(self, request: SetHubAdminRequest) -> UserSummary:
        from udl.people.principals import current_principal

        who = current_principal.get()
        if who is not None and who.kind is PrincipalKind.USER and who.name == request.user:
            raise NotAllowed(
                "You cannot change your own hub admin rights",
                hint="Ask another hub admin to change them.",
            )
        user = await self._user(request.user)
        before, updated = await self._swap_user(user, hub_admin=request.hub_admin)
        if before.hub_admin != updated.hub_admin:
            notice = make_access_notice(
                user=user.handle,
                user_id=user.id,
                what=(
                    AccessNoticeKind.HUB_ADMIN_GIVEN
                    if updated.hub_admin
                    else AccessNoticeKind.HUB_ADMIN_TAKEN
                ),
                at=self.services.clock.now(),
            )
            if notice is not None:
                try:
                    await self.services.hub.upsert_record(notice)
                except Exception:
                    log.exception("Writing an access notice for %r failed", user.handle)

        notify_access_changed(user_id=user.id)
        return self._user_summary(updated, admin=True)

    async def list_my_sessions(self, request: ListMySessionsRequest) -> SessionList:
        from udl.people.account import list_sessions as list_account_sessions
        from udl.people.principals import current_principal

        who = current_principal.get()
        if who is None or who.kind is not PrincipalKind.USER or who.user_id is None:
            return SessionList(sessions=[])
        sessions = await list_account_sessions(
            self.services.hub, who.user_id, clock=self.services.clock
        )
        return SessionList(
            sessions=[
                SessionSummary(
                    id=session.id,
                    ip=session.ip,
                    user_agent=session.user_agent,
                    created_at=session.created_at,
                    last_seen_at=session.last_seen_at,
                    expires_at=session.expires_at,
                    current=who.credential == str(session.id),
                )
                for session in sessions
            ]
        )

    async def list_access_notices(self, request: ListAccessNoticesRequest) -> AccessNoticeList:
        from udl.people.notices import list_access_notices as list_notices
        from udl.people.principals import current_principal

        who = current_principal.get()
        if who is None or who.kind is not PrincipalKind.USER or who.user_id is None:
            return AccessNoticeList(notices=[], unseen=0)
        found = await list_notices(self.services.hub, who.user_id, now=self.services.clock.now())
        notices = [
            AccessNoticeSummary(
                id=notice.id,
                what=notice.what,
                workspace=notice.workspace,
                by=notice.by,
                at=notice.at,
                seen=notice.seen_at is not None,
            )
            for notice in found
        ]
        return AccessNoticeList(
            notices=notices, unseen=sum(1 for notice in found if notice.seen_at is None)
        )

    async def mark_access_notices_seen(
        self, request: MarkAccessNoticesSeenRequest
    ) -> AccessNoticesSeen:
        from udl.people.notices import list_access_notices as list_notices
        from udl.people.notices import mark_access_notices_seen as mark_seen
        from udl.people.principals import current_principal

        who = current_principal.get()
        if who is None or who.kind is not PrincipalKind.USER or who.user_id is None:
            return AccessNoticesSeen(marked=0, unseen=0)
        now = self.services.clock.now()
        marked = await mark_seen(self.services.hub, who.user_id, now=now, until=request.until)
        remaining = await list_notices(self.services.hub, who.user_id, now=now)
        return AccessNoticesSeen(
            marked=marked, unseen=sum(1 for notice in remaining if notice.seen_at is None)
        )

    async def revoke_session(self, request: RevokeSessionRequest) -> SessionRevoked:
        from udl.people.account import revoke_own_session
        from udl.people.principals import current_principal

        who = current_principal.get()
        if who is None or who.kind is not PrincipalKind.USER or who.user_id is None:
            raise DoesNotExist(
                "No such session",
                hint="List your sessions with `udl sessions` (or GET /hub/sessions).",
            )
        return SessionRevoked(
            revoked=await revoke_own_session(
                self.services.hub, who.user_id, request.session_id, clock=self.services.clock
            )
        )

    async def list_tokens(self, request: ListTokensRequest) -> TokenList:
        from udl.people.account import list_tokens as list_account_tokens
        from udl.people.principals import current_principal

        who = current_principal.get() or OWNER
        if request.user is None and who.kind is PrincipalKind.OWNER:
            tokens = await AccessTokens(self.services.hub, clock=self.services.clock).list()
            return TokenList(tokens=[self._token_summary(token) for token in tokens])
        target = await self._target_user(who, request.user)
        if target is None:
            return TokenList(tokens=[])
        tokens = await list_account_tokens(self.services.hub, target, clock=self.services.clock)
        return TokenList(tokens=[self._token_summary(token) for token in tokens])

    async def create_token(self, request: CreateTokenRequest) -> TokenIssued:
        from udl.people.account import issue_token as issue_account_token
        from udl.people.principals import current_principal

        who = current_principal.get() or OWNER
        target_handle = request.user
        if target_handle is None:
            if who.kind is PrincipalKind.USER:
                target_handle = who.name
            else:
                raise NotAllowed(
                    "The server's owner has no personal account to issue a token for",
                    hint="Name the user with user=... (--user).",
                )
        user = await self._user(target_handle)
        issued = await issue_account_token(
            self.services.hub,
            user,
            request.name,
            scopes=request.scopes,
            workspaces=request.workspaces,
            expires_at=request.expires_at,
            allow_long=who.is_hub_admin or user.hub_admin,
            clock=self.services.clock,
        )
        return TokenIssued(
            token=issued.token, access_token=self._token_summary(issued.access_token)
        )

    async def revoke_token(self, request: RevokeTokenRequest) -> TokenRevoked:
        from udl.people.account import revoke_own_token
        from udl.people.principals import current_principal

        who = current_principal.get() or OWNER
        tokens = AccessTokens(self.services.hub, clock=self.services.clock)
        found = await tokens.get(request.token_id)
        if found is None:
            raise DoesNotExist(
                "No such personal token",
                hint="List the tokens with `udl tokens` (or GET /hub/tokens).",
            )
        if request.user is not None and request.user != found.user:
            raise DoesNotExist(
                "No such personal token for that user",
                hint="List the user's tokens with `udl tokens --user`.",
                hidden=True,
            )
        if (
            who.kind is PrincipalKind.USER
            and (who.workspaces is not None or not who.is_hub_admin)
            and who.name != found.user
        ):
            raise DoesNotExist(
                "No such personal token",
                hint="List your tokens with `udl tokens` (or GET /hub/tokens).",
                hidden=True,
            )
        owner = await self._user(found.user)
        return TokenRevoked(
            revoked=await revoke_own_token(
                self.services.hub, owner, found.id, clock=self.services.clock
            )
        )

    def _oauth_grant_summary(
        self, grant: OAuthGrant, clients: Mapping[str, OAuthClient]
    ) -> OAuthGrantSummary:
        client = clients.get(grant.client_id)
        return OAuthGrantSummary(
            id=grant.id,
            client_id=grant.client_id,
            client_name=client.name if client is not None else "",
            workspace=grant.workspace,
            scopes=list(grant.scopes),
            resource=grant.resource,
            created_at=grant.created_at,
            access_expires_at=grant.access_expires_at,
            refresh_expires_at=grant.refresh_expires_at,
            last_used_at=grant.last_used_at,
        )

    def _oauth_client_summary(self, client: OAuthClient) -> OAuthClientSummary:
        return OAuthClientSummary(
            client_id=client.client_id,
            name=client.name,
            redirect_uris=list(client.redirect_uris),
            source=client.source,
            approved=client.approved,
            created_at=client.created_at,
            last_used_at=client.last_used_at,
        )

    async def list_oauth_grants(self, request: ListOAuthGrantsRequest) -> OAuthGrantList:
        from udl.people.principals import current_principal

        who = current_principal.get() or OWNER
        if who.kind is not PrincipalKind.USER or who.user_id is None:
            return OAuthGrantList(grants=[])
        grants = await self.hub.list_records(
            OAuthGrant, RecordQuery(where={"user_id": who.user_id})
        )
        clients = {
            client.client_id: client
            for client in await self.hub.list_records(OAuthClient, RecordQuery())
        }
        return OAuthGrantList(
            grants=[
                self._oauth_grant_summary(grant, clients)
                for grant in sorted(
                    grants, key=lambda found: (found.created_at, str(found.id)), reverse=True
                )
            ]
        )

    async def revoke_oauth_grant(self, request: RevokeOAuthGrantRequest) -> OAuthGrantRevoked:
        from udl.people.principals import current_principal

        who = current_principal.get() or OWNER
        grant = await self.hub.get_record(OAuthGrant, request.grant_id)
        if grant is None:
            raise DoesNotExist(
                "No such OAuth grant",
                hint="List your grants with `udl oauth grants` (or GET /hub/oauth/grants).",
            )
        if (
            who.kind is not PrincipalKind.USER
            or who.user_id is None
            or grant.user_id != who.user_id
        ):
            raise DoesNotExist(
                "No such OAuth grant",
                hint="List your grants with `udl oauth grants` (or GET /hub/oauth/grants).",
                hidden=True,
            )
        revoked = await self.hub.delete_record(OAuthGrant, grant.id)
        if revoked:
            notify_access_changed(user_id=grant.user_id, credential=grant.client_id)
        return OAuthGrantRevoked(revoked=revoked)

    async def list_oauth_clients(self, request: ListOAuthClientsRequest) -> OAuthClientList:
        clients = await self.hub.list_records(OAuthClient, RecordQuery())
        return OAuthClientList(
            clients=[
                self._oauth_client_summary(client)
                for client in sorted(clients, key=lambda found: (found.approved, found.client_id))
            ]
        )

    async def delete_oauth_client(self, request: DeleteOAuthClientRequest) -> OAuthClientDeleted:
        found = await self.hub.list_records(
            OAuthClient, RecordQuery(where={"client_id": request.client_id}, limit=1)
        )
        if not found:
            raise DoesNotExist(
                "No such OAuth client",
                hint="List the clients with `udl oauth clients` (or GET /hub/oauth/clients).",
            )
        for grant in await self.hub.list_records(
            OAuthGrant, RecordQuery(where={"client_id": request.client_id})
        ):
            await self.hub.delete_record(OAuthGrant, grant.id)
            notify_access_changed(user_id=grant.user_id, credential=grant.client_id)
        deleted = await self.hub.delete_record(OAuthClient, found[0].id)
        self._forget_oauth_client(request.client_id)
        return OAuthClientDeleted(deleted=deleted)

    async def set_oauth_client(self, request: SetOAuthClientRequest) -> OAuthClientSummary:
        found = await self.hub.list_records(
            OAuthClient, RecordQuery(where={"client_id": request.client_id}, limit=1)
        )
        if not found:
            raise DoesNotExist(
                "No such OAuth client",
                hint="List the clients with `udl oauth clients` (or GET /hub/oauth/clients).",
            )
        client = found[0]
        changes: dict[str, object] = {"approved": request.approved}
        if request.approved:
            # (An approval is a use: it keeps the client from the unused-client sweep.)
            changes["last_used_at"] = self.services.clock.now()
        _, client = await self._swap_retrying(
            client,
            OAuthClient,
            lambda current: current.model_copy(update=changes),
            missing="No such OAuth client",
            missing_hint="List the clients with `udl oauth clients` (or GET /hub/oauth/clients).",
            conflict="The OAuth client was changed by another request at the same time",
            conflict_hint="Try the command again.",
        )
        if not request.approved:
            for grant in await self.hub.list_records(
                OAuthGrant, RecordQuery(where={"client_id": request.client_id})
            ):
                await self.hub.delete_record(OAuthGrant, grant.id)
                notify_access_changed(user_id=grant.user_id, credential=grant.client_id)
        return self._oauth_client_summary(client)

    async def list_workspaces(self, request: ListWorkspacesRequest) -> WorkspaceList:
        found = await self.hub.list_records(Workspace, RecordQuery())
        return WorkspaceList(workspaces=sorted(found, key=lambda workspace: workspace.name))

    async def get_hub_status(self, request: HubStatusRequest) -> HubStatus:
        """The hub's own status: each workspace's runtime and any hub database error."""
        if self.runtimes is not None:
            workspaces, hub_error = await self.runtimes.status_report()
        else:
            workspaces, hub_error = await self.services.status_report()
        return HubStatus(workspaces=workspaces, hub_error=hub_error)

    async def get_workspace(self, request: WorkspaceRequest) -> Workspace:
        return await self._workspace(request.name)

    async def create_workspace(self, request: CreateWorkspaceRequest) -> Workspace:
        _check_name(request.name)
        existing = await self.hub.list_records(
            Workspace, RecordQuery(where={"name": request.name}, limit=1)
        )
        if existing:
            raise AlreadyExists(
                f"There already is a workspace called {request.name!r}",
                hint="Choose another name, or show it with `udl workspaces show`.",
            )
        await self._check_free(request.name)
        try:
            workspace = await self.hub.upsert_record(
                Workspace(
                    name=request.name,
                    title=request.title,
                    status=WorkspaceStatus.SUSPENDED,
                )
            )
        except DuplicateKey as e:
            raise AlreadyExists(
                f"There already is a workspace called {request.name!r}",
                hint="Choose another name, or show it with `udl workspaces show`.",
            ) from e
        try:
            from udl.people.principals import current_principal
            from udl.people.roles import ensure_may_change

            async with self._access_context(request.name) as context:
                await ensure_may_change(context, None, [], [])
            await forget_workspace(self.services.hub, request.name, self._forget_oauth)
            # (Without a membership its creator could open it, but not connect a program to it.
            # The server's key and the command line are nobody's account.)
            who = current_principal.get()
            if who is not None and who.is_user:
                await self._memberships().set(who.name, request.name, Role.OWNER)
            await self.hub.upsert_record(
                workspace.model_copy(update={"status": WorkspaceStatus.ACTIVE})
            )
            return await self._workspace(request.name)
        except Exception:
            await self._abandon_new_workspace(workspace, drop_storage=False)
            raise

    async def _check_free(self, name: str, workspace: Workspace | None = None) -> None:
        """Refuse `name` when another workspace than `workspace` has it, or had it before it was
        renamed: saved addresses, logins and tokens with that name would reach the wrong one."""
        found = await workspace_called(self.services.hub, name)
        if found is None or (workspace is not None and found.id == workspace.id):
            return
        if found.name == name:
            raise AlreadyExists(
                f"There already is a workspace called {name!r}",
                hint="Choose another name, or show it with `udl workspaces show`.",
            )
        raise AlreadyExists(
            f"{name!r} was the name of {found.name!r}, and still leads to it",
            hint="Choose another name, or delete that workspace first.",
        )

    async def rename_workspace(self, request: RenameWorkspaceRequest) -> Workspace:
        if re.fullmatch(WORKSPACE_NAME_PATTERN, request.new_name) is None:
            raise ConfigError(
                f"{request.new_name!r} is not a valid workspace name",
                hint="Use at most 40 lowercase letters, digits and hyphens, starting and ending "
                "with a letter or digit.",
            )
        async with self.services.renaming:
            return await self._rename(request.name, request.new_name)

    async def _rename(self, name: str, new_name: str) -> Workspace:
        hub = self.services.hub
        workspace = await workspace_called(hub, name)
        if workspace is None or workspace.name not in (name, new_name):
            # (An old name is only good for finishing the rename that gave it the new one.)
            raise workspace_not_found(name)
        if workspace.status is WorkspaceStatus.DELETING:
            raise NotAllowed(
                f"The workspace {workspace.name!r} is being deleted",
                hint="It cannot be renamed while it is being deleted.",
            )
        await self._check_free(new_name, workspace)
        from udl.people.roles import ensure_may_change

        async with self._access_context(workspace.name) as context:
            await ensure_may_change(context, None, [], [])
        for former in workspace.former_names:
            # (What a rename that stopped halfway left under an old name.)
            await follow_workspace(hub, former, workspace.name)
        if new_name == workspace.name:
            return workspace
        # (What a workspace deleted long ago may have left under the new name.)
        await forget_workspace(hub, new_name, self._forget_oauth)
        await self._write_new_name(workspace, new_name)
        self._forget_oauth(workspace.name)
        await follow_workspace(hub, workspace.name, new_name)
        return await self._workspace(new_name)

    async def _write_new_name(self, workspace: Workspace, new_name: str) -> None:
        """Store `workspace` under `new_name`, with nothing of it running meanwhile: suspended
        first, as `suspend_workspace` does it, and active again with its new name (or with its
        old one, when that could not be written)."""
        hub = self.services.hub
        paused = workspace
        if workspace.status is WorkspaceStatus.ACTIVE:
            paused = await hub.upsert_record(
                workspace.model_copy(update={"status": WorkspaceStatus.SUSPENDED})
            )
        try:
            if self.runtimes is not None:
                await self.runtimes.stop(workspace.name)
            await self.services.close(workspace.name)
            renamed = paused.called(new_name).model_copy(update={"status": workspace.status})
            if not await hub.swap_record(paused, renamed):
                raise AlreadyExists(
                    f"The workspace {workspace.name!r} was changed at the same time",
                    hint="Look at it with `udl workspaces show`, then try again.",
                )
        except BaseException:
            if workspace.status is WorkspaceStatus.ACTIVE:
                await hub.swap_record(
                    paused, paused.model_copy(update={"status": WorkspaceStatus.ACTIVE})
                )
            raise

    async def suspend_workspace(self, request: WorkspaceRequest) -> Workspace:
        workspace = await self._workspace(request.name)
        if workspace.status is WorkspaceStatus.SUSPENDED:
            return workspace
        if workspace.status is WorkspaceStatus.DELETING:
            raise NotAllowed(
                f"The workspace {request.name!r} is being deleted",
                hint="It cannot be suspended while it is being deleted.",
            )
        # (Mark it first: a reconcile between stopping the runtime and closing the service
        # must see it is suspended and not start its runtime again.)
        updated = await self.hub.upsert_record(
            workspace.model_copy(update={"status": WorkspaceStatus.SUSPENDED})
        )
        try:
            if self.runtimes is not None:
                await self.runtimes.stop(request.name)
        finally:
            await self.services.close(request.name)
        return updated

    async def resume_workspace(self, request: WorkspaceRequest) -> Workspace:
        workspace = await self._workspace(request.name)
        if workspace.status is WorkspaceStatus.DELETING:
            raise NotAllowed(
                f"The workspace {request.name!r} is being deleted",
                hint="Create a workspace with the same name once the deletion has finished.",
            )
        if workspace.status is WorkspaceStatus.ACTIVE:
            return workspace
        await self.services.resume(request.name)
        return await self._workspace(request.name)

    async def delete_workspace(self, request: DeleteWorkspaceRequest) -> Workspace:
        workspace = await self._workspace(request.name)
        if request.confirm != workspace.name:
            raise ConfigError(
                f"Deleting workspace {workspace.name!r} needs its name as confirmation",
                hint=f"Pass confirm={workspace.name!r} (--confirm {workspace.name}).",
            )
        if workspace.node_db:
            raise NotAllowed(
                f"The workspace {workspace.name!r} uses the node's own database and cannot be "
                "deleted",
                hint="Remove it from [hub.workspaces] in the config instead.",
            )
        if await self._shares_the_hubs_database(workspace):
            raise NotAllowed(
                f"The workspace {workspace.name!r} uses storage that another workspace or the "
                "node itself uses and cannot be deleted",
                hint="Remove it from [hub.workspaces] in the config instead.",
            )
        if await self._holds_workspace_records(workspace):
            raise NotAllowed(
                f"The workspace {workspace.name!r}'s database holds hub workspace records and "
                "cannot be deleted",
                hint="Remove those records by hand before deleting the workspace.",
            )
        self._ensure_droppable(workspace)
        # (Mark it first: every udl sees it is deleting and refuses to start it.)
        await self.hub.upsert_record(
            workspace.model_copy(update={"status": WorkspaceStatus.DELETING})
        )
        # (Anything that cannot be removed raises, leaving the workspace marked deleting so
        # the same command can be tried again.)
        if self.runtimes is not None:
            await self.runtimes.stop(workspace.name)
        await self.services.close(workspace.name)
        async with self.services.temporary(workspace) as service:
            await move_log(service.db, self.services.hub, str(workspace.id))
        from udl.people.roles import ensure_may_change

        async with self._access_context(workspace.name) as context:
            await ensure_may_change(context, None, [], [])
        await forget_workspace(self.services.hub, workspace.name, self._forget_oauth)
        await self._drop_secrets(workspace.stored_as)
        await self._drop_databases(workspace)
        await self.hub.delete_record(Workspace, workspace.id)
        return workspace.model_copy(update={"status": WorkspaceStatus.DELETING})

    def _check_path(self, path: Path, action: str) -> None:
        """Confine API and MCP export/import paths to the hub's exports folder."""
        if not checks_paths():
            return
        root = (data_dir() / "exports").resolve()
        target = path.resolve()
        if not target.is_relative_to(root):
            raise NotAllowed(
                f"The path {target} is not allowed ({action} files must be under {root})",
                hint=f"Choose a path under {root}.",
            )

    async def export_workspace(self, request: ExportWorkspaceRequest) -> ExportWorkspaceResponse:
        workspace = await self._workspace(request.name)
        if workspace.status is WorkspaceStatus.DELETING:
            raise NotAllowed(
                f"The workspace {request.name!r} is being deleted",
                hint="Wait for the deletion to finish.",
            )
        path = expand_path(request.file)
        self._check_path(path, "export")
        manifest_path = _manifest_path(path)
        if path.exists() or manifest_path.exists():
            raise AlreadyExists(
                f"{path} or its manifest already exists",
                hint="Choose a file that does not exist yet.",
            )
        if workspace.status is WorkspaceStatus.SUSPENDED:
            async with self.services.temporary(workspace) as service:
                return await self._write_export(workspace, path, manifest_path, service)
        service = await self.services.get(request.name)
        return await self._write_export(workspace, path, manifest_path, service)

    async def _write_export(
        self,
        workspace: Workspace,
        path: Path,
        manifest_path: Path,
        service: UDLService,
    ) -> ExportWorkspaceResponse:
        source = service.db.database(service.db.primary)
        keys_db = service.audit_keys_db or service.db
        logs = await _verified_logs(service.db, keys_db)
        log_keys = {log: await _log_keys_to_write(source, keys_db, log) for log in logs}
        secrets = list(await service.secrets.list())
        exported_at = self.services.clock.now()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            file_fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as e:
            raise AlreadyExists(
                f"{path} already exists", hint="Choose a file that does not exist yet."
            ) from e
        os.close(file_fd)
        try:
            try:
                manifest_fd = os.open(manifest_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError as e:
                raise AlreadyExists(
                    f"{manifest_path} already exists",
                    hint="Choose a file that does not exist yet.",
                ) from e
        except BaseException:
            _remove(path)
            raise
        target = _sqlite(self.services, "export", path)
        try:
            try:
                await target.connect()
                counts = await _copy_workspace(source, target)
                for log in logs:
                    await move_log(source, target, log)
                    keys_record = log_keys.get(log)
                    if keys_record is not None:
                        existing = await target.list_records(
                            AuditLogKeys, RecordQuery(where={"log": log}, limit=1)
                        )
                        if not existing:
                            await target.upsert_record(keys_record)
            finally:
                await target.close()
            manifest = WorkspaceExportManifest(
                workspace=workspace.name,
                title=workspace.title,
                exported_at=exported_at,
                sites=counts.sites,
                strategies=counts.strategies,
                downloads=counts.downloads,
                records=counts.records,
                secrets=secrets,
            )
            with os.fdopen(manifest_fd, "w") as stream:
                manifest_fd = -1
                stream.write(manifest.model_dump_json(indent=2))
        except BaseException:
            if manifest_fd != -1:
                os.close(manifest_fd)
            _remove(path)
            _remove(manifest_path)
            raise
        return ExportWorkspaceResponse(file=path, manifest=manifest)

    async def import_workspace(self, request: ImportWorkspaceRequest) -> Workspace:
        _check_name(request.name)
        existing = await self.hub.list_records(
            Workspace, RecordQuery(where={"name": request.name}, limit=1)
        )
        if existing:
            raise AlreadyExists(
                f"There already is a workspace called {request.name!r}",
                hint="Choose another name for the imported workspace.",
            )
        await self._check_free(request.name)
        path = expand_path(request.file)
        self._check_path(path, "import")
        if not path.is_file():
            raise DoesNotExist(
                f"The export file {path} does not exist",
                hint="Give the SQLite file an export wrote.",
            )
        manifest = _read_manifest(path)
        candidate = Workspace(name=request.name)
        self._ensure_droppable(candidate)
        if await self._shares_the_hubs_database(candidate):
            raise NotAllowed(
                f"The workspace {request.name!r} would use storage that another workspace or "
                "the node itself uses and cannot be imported there",
                hint="Change [hub] workspace_db so the new workspace has its own storage.",
            )
        if await self._storage_has_data(candidate):
            raise NotAllowed(
                f"The storage for workspace {request.name!r} already holds data and cannot be "
                "imported into",
                hint="Choose another workspace name, or remove that storage first.",
            )
        try:
            stored = await self.hub.upsert_record(
                Workspace(
                    name=request.name,
                    title=manifest.title if manifest is not None else "",
                    status=WorkspaceStatus.SUSPENDED,
                )
            )
        except DuplicateKey as e:
            raise AlreadyExists(
                f"There already is a workspace called {request.name!r}",
                hint="Choose another name for the imported workspace.",
            ) from e
        try:
            from udl.people.roles import ensure_may_change

            async with self._access_context(request.name) as context:
                await ensure_may_change(context, None, [], [])
            await forget_workspace(self.services.hub, request.name, self._forget_oauth)
            await self.hub.upsert_record(
                stored.model_copy(update={"status": WorkspaceStatus.ACTIVE})
            )
            # (Open a copy: connecting may migrate the export file, and the export must stay
            # exactly as it was.)
            with tempfile.TemporaryDirectory(prefix="udl-import-") as directory:
                copy = Path(directory) / path.name
                shutil.copyfile(path, copy)
                source = _sqlite(self.services, "import", copy)
                try:
                    service = await self.services.get(request.name)
                    target = service.db.database(service.db.primary)
                    await source.connect()
                    logs = await _verified_logs(source, own_keys=True)
                    await _check_imported_keys_allowed(self.hub, source, logs)
                    await _copy_workspace(source, target)
                    for log in logs:
                        await move_log(source, target, log)
                    who = current_principal.get()
                    await _accept_imported_keys(
                        self.hub,
                        source,
                        logs,
                        clock=self.services.clock,
                        by=who.name if who is not None else "owner",
                    )
                finally:
                    await source.close()
            return await self._workspace(request.name)
        except Exception:
            await self._abandon_new_workspace(stored, drop_storage=True)
            raise

    async def _abandon_new_workspace(self, workspace: Workspace, *, drop_storage: bool) -> None:
        """Clean up after a new workspace record was stored SUSPENDED and its operation failed.
        Every step is tried even if an earlier one fails; when one failed, the record is left
        DELETING so `udl workspaces delete` finishes it, otherwise it is deleted.

        `drop_storage` is true for an import (which checked the storage was empty and owns it);
        a create has written nothing but the record, so it never drops shared databases or
        secrets."""
        failed = False
        try:
            await self.services.close(workspace.name)
        except Exception:
            failed = True
            log.warning(
                "Could not close workspace %r after a failed operation",
                workspace.name,
                exc_info=True,
            )
        try:
            await forget_workspace(self.services.hub, workspace.name, self._forget_oauth)
        except Exception:
            failed = True
            log.warning(
                "Could not forget workspace %r after a failed operation",
                workspace.name,
                exc_info=True,
            )
        if drop_storage:
            try:
                await self._drop_secrets(workspace.stored_as)
            except Exception:
                failed = True
                log.warning(
                    "Could not drop workspace %r's secrets after a failed operation",
                    workspace.name,
                    exc_info=True,
                )
            try:
                await self._drop_databases(workspace)
            except Exception:
                failed = True
                log.warning(
                    "Could not drop workspace %r's databases after a failed operation",
                    workspace.name,
                    exc_info=True,
                )
        if not failed:
            try:
                await self.hub.delete_record(Workspace, workspace.id)
                return
            except Exception:
                log.warning(
                    "Could not delete workspace %r's record after a failed operation",
                    workspace.name,
                    exc_info=True,
                )
        try:
            await self.hub.upsert_record(
                workspace.model_copy(update={"status": WorkspaceStatus.DELETING})
            )
        except Exception:
            log.warning(
                "Could not mark workspace %r deleting after a failed operation",
                workspace.name,
                exc_info=True,
            )

    def _ensure_droppable(self, workspace: Workspace) -> None:
        """Refuse before marking or removing anything when a plugin cannot drop its storage
        at all."""
        for connection in connections_for(self.settings, workspace):
            plugin = _plugin(self.services, connection)
            if type(plugin).drop_storage is DatabasePlugin.drop_storage:
                raise NotAllowed(
                    f"The {connection.plugin!r} database plugin cannot drop storage, so "
                    f"workspace {workspace.name!r} cannot be deleted",
                    hint="Remove its data by hand, or use a database plugin that supports "
                    "dropping storage.",
                )

    async def _shares_the_hubs_database(self, workspace: Workspace) -> bool:
        """Whether `workspace`'s storage is also the hub's, the node's, or another
        workspace's: deleting it would destroy their data."""
        others: list[DBConnectionConfig] = [
            *self.settings.hub.db,
            *self.settings.db.connections,
        ]
        for other in await self.hub.list_records(Workspace, RecordQuery()):
            if other.name == workspace.name:
                continue
            others.extend(connections_for(self.settings, other))
        other_keys = [_storage_key(connection.url) for connection in others]
        return any(
            _storage_conflicts(_storage_key(connection.url), other_key)
            for connection in connections_for(self.settings, workspace)
            for other_key in other_keys
        )

    async def _holds_workspace_records(self, workspace: Workspace) -> bool:
        """Whether one of `workspace`'s databases already holds hub-level Workspace records
        (a database reused from elsewhere); deleting it would destroy the hub's records."""
        for connection in connections_for(self.settings, workspace):
            if not _sqlite_exists(connection):
                continue
            plugin = _plugin(self.services, connection)
            try:
                await plugin.connect()
                if await plugin.list_records(Workspace, RecordQuery(limit=1)):
                    return True
            finally:
                await plugin.close()
        return False

    async def _storage_has_data(self, workspace: Workspace) -> bool:
        """Whether any of `workspace`'s storage already holds anything (sites, downloads or
        records); an import must not overwrite or later drop what was already there."""
        for connection in connections_for(self.settings, workspace):
            if not _sqlite_exists(connection):
                continue
            plugin = _plugin(self.services, connection)
            try:
                await plugin.connect()
                if await plugin.list_sites(SiteQuery(limit=1)):
                    return True
                if await plugin.list_downloads(DownloadQuery(limit=1)):
                    return True
                for kind in record_kinds():
                    if await plugin.list_records(kind, RecordQuery(limit=1)):
                        return True
            finally:
                await plugin.close()
        return False

    async def _drop_secrets(self, name: str) -> None:
        """Empty the secrets kept under `name` (the store removes the `ws/<name>/` prefix)."""
        await self.services.delete_workspace_secrets(name)

    async def _drop_databases(self, workspace: Workspace) -> None:
        """Drop what udl owns in the workspace's databases (SQLite files, PostgreSQL schemas'
        udl tables and the empty schema, MongoDB's udl collections). A refusal leaves the
        workspace marked deleting for a later attempt."""
        for connection in connections_for(self.settings, workspace):
            plugin = _plugin(self.services, connection)
            try:
                await plugin.connect()
                await plugin.drop_storage()
            finally:
                await plugin.close()


def _check_name(name: str) -> None:
    if not valid_name(name):
        raise ConfigError(
            f"{name!r} is not a valid workspace name",
            hint="Use lowercase letters, digits and hyphens, starting with a letter or digit.",
        )


def _sqlite(services: WorkspaceServices, name: str, path: Path) -> DatabasePlugin:
    plugin = services.registry.get(DATABASES, "sqlite")
    return plugin(
        DBConnectionConfig(name=name, plugin="sqlite", url=f"sqlite:///{path}", primary=True)
    )


def _plugin(services: WorkspaceServices, connection: DBConnectionConfig) -> DatabasePlugin:
    plugin = services.registry.get(DATABASES, connection.plugin)
    return plugin(connection)


def _manifest_path(file: Path) -> Path:
    return file.with_name(file.name + ".manifest.json")


def _remove(path: Path) -> None:
    path.unlink(missing_ok=True)


def _read_manifest(file: Path) -> WorkspaceExportManifest | None:
    sidecar = _manifest_path(file)
    if not sidecar.is_file():
        return None
    try:
        return WorkspaceExportManifest.model_validate_json(sidecar.read_text())
    except OSError, ValidationError, UnicodeDecodeError:
        return None


_DEFAULT_PORTS = {"postgres": 5432, "mongodb": 27017}
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

type StorageKey = tuple[str, str | None, int | None, str | None, str | None]


def _sqlite_exists(connection: DBConnectionConfig) -> bool:
    """Whether a SQLite connection names a file that exists (other plugins always answer True:
    their storage may exist without udl having opened it)."""
    if connection.plugin != "sqlite":
        return True
    try:
        database = make_url(connection.url).database
    except ArgumentError, ValueError:
        return True
    if database in (None, "", ":memory:"):
        return False
    return expand_path(Path(database)).exists()


def _storage_key(url: str) -> StorageKey:
    """What identifies the storage a URL names, for refusing to delete shared storage."""
    try:
        parsed = make_url(url)
    except ArgumentError, ValueError:
        return ("url", url, None, None, None)
    backend = parsed.get_backend_name()
    if backend in ("postgresql", "postgres"):
        backend = "postgres"
    elif backend == "mongodb+srv":
        backend = "mongodb"
    database = parsed.database
    if backend == "sqlite":
        if database in (None, "", ":memory:"):
            database = ":memory:"
        else:
            database = str(expand_path(Path(database)).resolve())
    elif backend == "mongodb":
        database = database or "udl"
    schema = None
    if backend == "postgres":
        schema = parsed.query.get("udl_schema")
        if isinstance(schema, tuple):
            schema = schema[0] if schema else None
    host = parsed.host.lower() if isinstance(parsed.host, str) else None
    if host in (None, "") and backend in ("postgres", "mongodb"):
        host = "localhost"
    if host in _LOCAL_HOSTS:
        host = "localhost"
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is None:
        port = _DEFAULT_PORTS.get(backend)
    return (backend, host, port, database, schema)


def _storage_conflicts(first: StorageKey, second: StorageKey) -> bool:
    """Whether two storage keys name the same storage. A PostgreSQL database named without a
    schema conflicts with every schema in it; two different schemas of one database do not.
    In-memory storage is never shared: each connection has its own."""
    if first[0] == "memory" or second[0] == "memory":
        return False
    if (first[0] == "sqlite" and first[3] == ":memory:") or (
        second[0] == "sqlite" and second[3] == ":memory:"
    ):
        return False
    if first[:4] != second[:4]:
        return False
    if first[0] == "postgres":
        return first[4] is None or second[4] is None or first[4] == second[4]
    return True


async def _verified_logs(
    source: DBManager | DatabasePlugin,
    keys_db: DBManager | DatabasePlugin | None = None,
    *,
    own_keys: bool = False,
) -> list[str]:
    """Verify every audit log in `source` whole before anything is copied; return their names."""
    from udl.audit.chain import AuditGenesis, verify_database
    from udl.db.records import RecordQuery

    found = await source.list_records(AuditGenesis, RecordQuery())
    logs = sorted(one.log for one in found)
    for log in logs:
        report = await verify_database(source, log, keys_db=keys_db, own_keys=own_keys)
        if not report.ok:
            raise DatabaseError(
                f"The audit log {log!r} does not verify: {'; '.join(report.findings)}",
                hint="Keep the log that verifies.",
            )
    return logs


async def _source_log_keys(source: DBManager | DatabasePlugin, log: str) -> list[AuditPublicKey]:
    """The public keys that signed one log in an export file."""
    from udl.audit.chain import AuditGenesis, AuditLogKeys, AuditPublicKey
    from udl.db.records import RecordQuery

    found = await source.list_records(AuditLogKeys, RecordQuery(where={"log": log}, limit=1))
    keys: list[AuditPublicKey] = list(found[0].keys) if found else []
    if not keys:
        genesis = await source.list_records(AuditGenesis, RecordQuery(where={"log": log}, limit=1))
        if genesis and genesis[0].hub_key:
            keys = [AuditPublicKey(key=genesis[0].hub_key, since=genesis[0].started_at)]
    return keys


async def _check_imported_keys_allowed(
    hub: DBManager | DatabasePlugin,
    source: DBManager | DatabasePlugin,
    logs: list[str],
) -> None:
    """Refuse an import that brings a stranger's key for a log this hub owns."""
    from udl.audit.chain import AuditGenesis
    from udl.audit.keys import AuditAcceptedKey, AuditSigningKeys
    from udl.db.records import RecordQuery

    own_found = await hub.list_records(AuditSigningKeys, RecordQuery(limit=1))
    own_texts: set[str] = {one.key for one in own_found[0].keys} if own_found else set()
    workspaces = await hub.list_records(Workspace, RecordQuery())
    own_logs = {"hub", *(workspace.name for workspace in workspaces)}
    own_logs.update(str(workspace.id) for workspace in workspaces)
    geneses = await hub.list_records(AuditGenesis, RecordQuery())
    own_logs.update(genesis.log for genesis in geneses)
    accepted = await hub.list_records(AuditAcceptedKey, RecordQuery())
    accepted_pairs = {(one.log, one.key) for one in accepted}
    for log in logs:
        for key in await _source_log_keys(source, log):
            if key.key in own_texts or (log, key.key) in accepted_pairs:
                continue
            if log in own_logs:
                raise NotAllowed(
                    f"The import carries a key for this hub's own log {log!r}",
                    hint="Import only a workspace exported from another hub.",
                )


async def _accept_imported_keys(
    hub: DBManager | DatabasePlugin,
    source: DBManager | DatabasePlugin,
    logs: list[str],
    *,
    clock: Clock,
    by: str,
) -> None:
    """Record the public keys of imported logs as accepted by this hub, so a later verify
    trusts them for those logs and no others."""
    from udl.audit.keys import AuditAcceptedKey, AuditSigningKeys
    from udl.db.records import RecordQuery

    own_found = await hub.list_records(AuditSigningKeys, RecordQuery(limit=1))
    own_texts: set[str] = {one.key for one in own_found[0].keys} if own_found else set()
    existing = await hub.list_records(AuditAcceptedKey, RecordQuery())
    known = {(one.log, one.key) for one in existing}
    now = clock.now()
    for log in logs:
        for key in await _source_log_keys(source, log):
            if key.key in own_texts or (log, key.key) in known:
                continue
            await hub.upsert_record(
                AuditAcceptedKey(
                    log=log,
                    key=key.key,
                    since=key.since,
                    until=key.until,
                    at=now,
                    by=by,
                )
            )
            known.add((log, key.key))


async def _log_keys_to_write(
    source: DBManager | DatabasePlugin,
    keys_db: DBManager | DatabasePlugin,
    log: str,
) -> AuditLogKeys | None:
    """The public keys to put beside an exported log: its own list when it carries one,
    otherwise this hub's published keys."""
    from udl.audit.keys import AuditSigningKeys
    from udl.db.records import RecordQuery

    found = await source.list_records(AuditLogKeys, RecordQuery(where={"log": log}, limit=1))
    if found:
        return None
    keys_found = await keys_db.list_records(AuditSigningKeys, RecordQuery(limit=1))
    return AuditLogKeys(log=log, keys=keys_found[0].keys if keys_found else [])


async def _copy_workspace(source: DatabasePlugin, target: DatabasePlugin) -> _Counts:
    counts = _Counts()
    for site in await source.list_sites(SiteQuery()):
        await target.upsert_site(site)
        counts.sites += 1
        for strategy in await source.strategies_for(site.key):
            await target.upsert_strategy(strategy)
            counts.strategies += 1
    offset = 0
    seen_downloads: set[UUID] = set()
    while page := await source.list_downloads(DownloadQuery(limit=500, offset=offset)):
        offset += len(page)
        for download in page:
            if download.id in seen_downloads:
                continue
            seen_downloads.add(download.id)
            if await target.get_download(download.id) is None:
                await target.add_download(download)
            else:
                await target.update_download(download)
            counts.downloads += 1
    for kind in record_kinds():
        if kind.scope is RecordScope.HUB or kind.append_only:
            continue
        total = 0
        offset = 0
        seen_records: set[UUID] = set()
        while page := await source.list_records(kind, RecordQuery(limit=500, offset=offset)):
            offset += len(page)
            for record in page:
                if record.id in seen_records:
                    continue
                seen_records.add(record.id)
                await _store_record(target, record)
                total += 1
        if total:
            counts.records[kind.kind] = total
    return counts


async def _store_record(target: DatabasePlugin, record: Record) -> None:
    """Store `record` in `target`, replacing any record with one of its unique keys."""
    try:
        await target.upsert_record(record)
    except DuplicateKey:
        kind = type(record)
        for together in kind.unique:
            key = {name: getattr(record, name) for name in together}
            if None in key.values():
                continue
            for clash in await target.list_records(kind, RecordQuery(where=key)):
                if clash.id != record.id:
                    await target.delete_record(kind, clash.id)
        await target.upsert_record(record)


# ---------------------------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------------------------


def hub_operations() -> dict[str, Operation]:
    """The hub's own operations, by name."""
    global _hub_operations
    found = _hub_operations
    if found is None:
        found = _make_hub_operations()
        _hub_operations = found
    return found


_hub_operations: dict[str, Operation] | None = None


def _make_hub_operations() -> dict[str, Operation]:
    built = [
        Operation(
            name="list_workspaces",
            title="List the hub's workspaces",
            request=ListWorkspacesRequest,
            response=WorkspaceList,
            summary="List the hub's workspaces",
            description="Every workspace on this hub, with its status, title and database.",
            method=HubOperations.list_workspaces,
            api=APISpec("GET", "/hub/workspaces", status=200),
            hub_rule="hub",
            hints=OperationHints(read_only=True, idempotent=True, admin=True),
        ),
        Operation(
            name="get_hub_status",
            title="Show the hub's status",
            request=HubStatusRequest,
            response=HubStatus,
            summary="Show the hub's status",
            description="Each workspace's runtime on this hub, and any hub database error.",
            method=HubOperations.get_hub_status,
            api=APISpec("GET", "/hub/status", status=200),
            hub_rule="hub",
            hints=OperationHints(read_only=True, idempotent=True, admin=True),
        ),
        *audit_operations(
            HubOperations.get_audit_status,
            HubOperations.set_audit_enabled,
            HubOperations.get_audit_entry,
            HubOperations.set_audit_choices,
        ),
        Operation(
            name="get_workspace",
            title="Show one of the hub's workspaces",
            request=WorkspaceRequest,
            response=Workspace,
            summary="Show one of the hub's workspaces",
            description="A workspace's details, by name.",
            method=HubOperations.get_workspace,
            api=APISpec("GET", "/hub/workspaces/{name}", status=200),
            hub_rule="hub",
            hints=OperationHints(read_only=True, idempotent=True, admin=True),
        ),
        Operation(
            name="create_workspace",
            title="Create a workspace",
            request=CreateWorkspaceRequest,
            response=Workspace,
            summary="Create a workspace",
            description="Create a new workspace on the hub, with its own database.",
            method=HubOperations.create_workspace,
            api=APISpec("POST", "/hub/workspaces", status=201),
            hub_rule="hub",
            hints=OperationHints(admin=True),
        ),
        Operation(
            name="rename_workspace",
            title="Rename a workspace",
            request=RenameWorkspaceRequest,
            response=Workspace,
            summary="Rename a workspace",
            description=(
                "Rename a workspace. Its data, secrets and people stay with it, its old name "
                "still leads to it, and no other workspace can take that name."
            ),
            method=HubOperations.rename_workspace,
            api=APISpec("POST", "/hub/workspaces/{name}/rename", status=200),
            hub_rule="hub",
            hints=OperationHints(admin=True),
        ),
        Operation(
            name="suspend_workspace",
            title="Suspend a workspace",
            request=WorkspaceRequest,
            response=Workspace,
            summary="Suspend a workspace",
            description=(
                "Suspend a workspace: stop its service and refuse new work until it is resumed."
            ),
            method=HubOperations.suspend_workspace,
            api=APISpec("POST", "/hub/workspaces/{name}/suspend", status=200),
            hub_rule="hub",
            hints=OperationHints(idempotent=True, admin=True),
        ),
        Operation(
            name="resume_workspace",
            title="Resume a workspace",
            request=WorkspaceRequest,
            response=Workspace,
            summary="Resume a workspace",
            description="Resume a suspended workspace, starting its service again.",
            method=HubOperations.resume_workspace,
            api=APISpec("POST", "/hub/workspaces/{name}/resume", status=200),
            hub_rule="hub",
            hints=OperationHints(idempotent=True, admin=True),
        ),
        Operation(
            name="delete_workspace",
            title="Delete a workspace",
            request=DeleteWorkspaceRequest,
            response=Workspace,
            summary="Delete a workspace",
            description="Delete a workspace and its data, after confirming its name.",
            method=HubOperations.delete_workspace,
            api=APISpec("DELETE", "/hub/workspaces/{name}", status=200),
            hub_rule="hub",
            hints=OperationHints(destructive=True, admin=True),
        ),
        Operation(
            name="export_workspace",
            title="Export a workspace",
            request=ExportWorkspaceRequest,
            response=ExportWorkspaceResponse,
            summary="Export a workspace",
            description=(
                "Export a workspace's records to a SQLite file, with a manifest of what it holds."
            ),
            method=HubOperations.export_workspace,
            api=APISpec("POST", "/hub/workspaces/{name}/export", status=200),
            hub_rule="hub",
            hints=OperationHints(admin=True, sensitive=True),
        ),
        Operation(
            name="import_workspace",
            title="Import a workspace",
            request=ImportWorkspaceRequest,
            response=Workspace,
            summary="Import a workspace",
            description="Import a workspace from an export file, as a new workspace.",
            method=HubOperations.import_workspace,
            api=APISpec("POST", "/hub/workspaces/import", status=201),
            hub_rule="hub",
            hints=OperationHints(admin=True),
        ),
        Operation(
            name="get_me",
            title="Show who you are",
            request=GetMeRequest,
            response=Me,
            summary="Show who you are",
            description=(
                "Who the caller is: the server's owner, or a person with their workspace, "
                "role and scopes."
            ),
            method=HubOperations.get_me,
            api=APISpec("GET", "/hub/me", status=200),
            hints=OperationHints(read_only=True, idempotent=True),
            ui=UISpec(hidden=True),
            hub_rule="own",
        ),
        Operation(
            name="list_users",
            title="List a workspace's users",
            request=ListUsersRequest,
            response=UserList,
            summary="List the hub's users, or a workspace's members",
            description=(
                "The users who are members of a workspace, with their roles; without a "
                "workspace, every user on the hub (hub.admin only)."
            ),
            method=HubOperations.list_users,
            api=APISpec("GET", "/hub/users", status=200),
            hints=OperationHints(read_only=True, idempotent=True),
            hub_rule="workspace",
        ),
        Operation(
            name="get_user",
            title="Show a user",
            request=GetUserRequest,
            response=UserSummary,
            summary="Show a user",
            description="One user on the hub (hub.admin only).",
            method=HubOperations.get_user,
            api=APISpec("GET", "/hub/users/{user}", status=200),
            hints=OperationHints(read_only=True, idempotent=True, permission="hub.admin"),
            hub_rule="hub",
        ),
        Operation(
            name="invite_user",
            title="Invite somebody",
            request=InviteUserRequest,
            response=InviteLink,
            summary="Invite somebody",
            description="Invite an email address to a workspace; answers with the link to send.",
            method=HubOperations.invite_user,
            api=APISpec("POST", "/hub/invites", status=201),
            hints=OperationHints(admin=True, browser_only=True),
            hub_rule="workspace",
        ),
        Operation(
            name="list_invites",
            title="List a workspace's invitations",
            request=ListInvitesRequest,
            response=InviteList,
            summary="List a workspace's invitations",
            description="The invitations made for a workspace, newest first (never their secrets).",
            method=HubOperations.list_invites,
            api=APISpec("GET", "/hub/invites", status=200),
            hints=OperationHints(read_only=True, idempotent=True, admin=True),
            hub_rule="workspace",
        ),
        Operation(
            name="revoke_invite",
            title="Revoke an invitation",
            request=RevokeInviteRequest,
            response=InviteRevoked,
            summary="Revoke an invitation",
            description="Revoke an invitation so its link stops working.",
            method=HubOperations.revoke_invite,
            api=APISpec("DELETE", "/hub/invites/{invite_id}", status=200),
            hints=OperationHints(destructive=True, admin=True),
            hub_rule="workspace",
        ),
        Operation(
            name="reset_sign_in",
            title="Give a person a new way in",
            request=ResetSignInRequest,
            response=SignInResetLink,
            summary="Give a person a new way in",
            description=(
                "Make a one-use link that lets a person replace their sign-in methods and "
                "sign in again."
            ),
            method=HubOperations.reset_sign_in,
            api=APISpec("POST", "/hub/users/{user}/reset-sign-in", status=201),
            hints=OperationHints(admin=True, browser_only=True, permission="hub.admin"),
            hub_rule="hub",
        ),
        Operation(
            name="list_sign_in_locks",
            title="Show locked sign-ins",
            request=ListSignInLocksRequest,
            response=SignInLocks,
            summary="Show locked sign-ins",
            description="The accounts and client addresses whose sign-in is locked now.",
            method=HubOperations.list_sign_in_locks,
            api=APISpec("GET", "/hub/sign-in-locks", status=200),
            hints=OperationHints(
                read_only=True, idempotent=True, admin=True, permission="hub.admin"
            ),
            hub_rule="hub",
        ),
        Operation(
            name="reset_sign_in_lock",
            title="Reset a sign-in lock",
            request=ResetSignInLockRequest,
            response=SignInLockCleared,
            summary="Reset a sign-in lock",
            description="Clear one account's or one client address's sign-in failures and lock.",
            method=HubOperations.reset_sign_in_lock,
            api=APISpec("POST", "/hub/sign-in-locks/reset", status=200),
            hints=OperationHints(admin=True, permission="hub.admin", mcp=False),
            hub_rule="hub",
            ui=UISpec(hidden=True),
        ),
        Operation(
            name="set_membership",
            title="Give a user a role",
            request=SetMembershipRequest,
            response=Membership,
            summary="Give a user a role",
            description="Give a user a role in a workspace, creating or changing their membership.",
            method=HubOperations.set_membership,
            api=APISpec("PUT", "/hub/members/{user}", status=200),
            hints=OperationHints(idempotent=True, admin=True),
            hub_rule="workspace",
        ),
        Operation(
            name="remove_member",
            title="Remove a workspace member",
            request=RemoveMemberRequest,
            response=MemberRemoved,
            summary="Remove a workspace member",
            description="Remove a user from a workspace and forget their project roles there.",
            method=HubOperations.remove_member,
            api=APISpec("DELETE", "/hub/members/{user}", status=200),
            hints=OperationHints(destructive=True, admin=True),
            hub_rule="workspace",
        ),
        Operation(
            name="disable_user",
            title="Disable a user",
            request=DisableUserRequest,
            response=UserSummary,
            summary="Disable a user",
            description="Disable a user's account on the hub.",
            method=HubOperations.disable_user,
            api=APISpec("POST", "/hub/users/{user}/disable", status=200),
            hints=OperationHints(idempotent=True, admin=True, permission="hub.admin"),
            hub_rule="hub",
        ),
        Operation(
            name="enable_user",
            title="Enable a user",
            request=EnableUserRequest,
            response=UserSummary,
            summary="Enable a user",
            description="Enable a user's account on the hub.",
            method=HubOperations.enable_user,
            api=APISpec("POST", "/hub/users/{user}/enable", status=200),
            hints=OperationHints(
                idempotent=True, admin=True, browser_only=True, permission="hub.admin"
            ),
            hub_rule="hub",
        ),
        Operation(
            name="set_hub_admin",
            title="Set whether a user is a hub admin",
            request=SetHubAdminRequest,
            response=UserSummary,
            summary="Set whether a user is a hub admin",
            description="Make a user a hub admin, or take that away.",
            method=HubOperations.set_hub_admin,
            api=APISpec("PUT", "/hub/users/{user}/hub-admin", status=200),
            hints=OperationHints(
                idempotent=True, admin=True, browser_only=True, permission="hub.admin"
            ),
            hub_rule="hub",
        ),
        Operation(
            name="list_my_sessions",
            title="List your sessions",
            request=ListMySessionsRequest,
            response=SessionList,
            summary="List your sessions",
            description="The caller's own browser sessions, newest first.",
            method=HubOperations.list_my_sessions,
            api=APISpec("GET", "/hub/sessions", status=200),
            hints=OperationHints(read_only=True, idempotent=True),
            hub_rule="own",
        ),
        Operation(
            name="revoke_session",
            title="End one of your sessions",
            request=RevokeSessionRequest,
            response=SessionRevoked,
            summary="End one of your sessions",
            description="End one of the caller's own browser sessions.",
            method=HubOperations.revoke_session,
            api=APISpec("DELETE", "/hub/sessions/{session_id}", status=200),
            hints=OperationHints(destructive=True),
            hub_rule="own",
        ),
        Operation(
            name="list_access_notices",
            title="List changes to your access",
            request=ListAccessNoticesRequest,
            response=AccessNoticeList,
            summary="List changes to your access",
            description=(
                "Changes somebody else made to the caller's access: memberships, roles, "
                "hub admin rights, sign-in resets and passkeys, newest first."
            ),
            method=HubOperations.list_access_notices,
            api=APISpec("GET", "/hub/notices", status=200),
            hints=OperationHints(read_only=True, idempotent=True),
            hub_rule="own",
        ),
        Operation(
            name="mark_access_notices_seen",
            title="Mark changes to your access as seen",
            request=MarkAccessNoticesSeenRequest,
            response=AccessNoticesSeen,
            summary="Mark changes to your access as seen",
            description="Mark your unseen notices as seen: all of them, or those up to `until`.",
            method=HubOperations.mark_access_notices_seen,
            api=APISpec("POST", "/hub/notices/seen", status=200),
            hints=OperationHints(idempotent=True),
            hub_rule="own",
        ),
        Operation(
            name="list_tokens",
            title="List personal tokens",
            request=ListTokensRequest,
            response=TokenList,
            summary="List personal tokens",
            description=(
                "A person's personal access tokens: the caller's own, or another user's for a "
                "hub admin."
            ),
            method=HubOperations.list_tokens,
            api=APISpec("GET", "/hub/tokens", status=200),
            hints=OperationHints(read_only=True, idempotent=True, sensitive=True),
            hub_rule="own",
        ),
        Operation(
            name="create_token",
            title="Create a personal token",
            request=CreateTokenRequest,
            response=TokenIssued,
            summary="Create a personal token",
            description=(
                "Issue a personal access token, shown once. Only a browser session or the "
                "server's owner may create one."
            ),
            method=HubOperations.create_token,
            api=APISpec("POST", "/hub/tokens", status=201),
            hints=OperationHints(browser_only=True),
            hub_rule="own",
        ),
        Operation(
            name="revoke_token",
            title="Revoke a personal token",
            request=RevokeTokenRequest,
            response=TokenRevoked,
            summary="Revoke a personal token",
            description="Revoke a personal access token so it stops working at once.",
            method=HubOperations.revoke_token,
            api=APISpec("DELETE", "/hub/tokens/{token_id}", status=200),
            hints=OperationHints(destructive=True, browser_only=True),
            hub_rule="own",
        ),
        Operation(
            name="list_oauth_grants",
            title="List your OAuth grants",
            request=ListOAuthGrantsRequest,
            response=OAuthGrantList,
            summary="List your OAuth grants",
            description="The OAuth programs you have allowed, newest first.",
            method=HubOperations.list_oauth_grants,
            api=APISpec("GET", "/hub/oauth/grants", status=200),
            hints=OperationHints(read_only=True, idempotent=True),
            hub_rule="own",
        ),
        Operation(
            name="revoke_oauth_grant",
            title="Revoke an OAuth grant",
            request=RevokeOAuthGrantRequest,
            response=OAuthGrantRevoked,
            summary="Revoke an OAuth grant",
            description="Revoke one of your OAuth grants so its tokens stop working.",
            method=HubOperations.revoke_oauth_grant,
            api=APISpec("DELETE", "/hub/oauth/grants/{grant_id}", status=200),
            hints=OperationHints(destructive=True, browser_only=True),
            hub_rule="own",
        ),
        Operation(
            name="list_oauth_clients",
            title="List OAuth clients",
            request=ListOAuthClientsRequest,
            response=OAuthClientList,
            summary="List the hub's OAuth clients",
            description="Every OAuth client on the hub, by id (hub.admin only).",
            method=HubOperations.list_oauth_clients,
            api=APISpec("GET", "/hub/oauth/clients", status=200),
            hints=OperationHints(read_only=True, idempotent=True, admin=True),
            hub_rule="hub",
        ),
        Operation(
            name="delete_oauth_client",
            title="Delete an OAuth client",
            request=DeleteOAuthClientRequest,
            response=OAuthClientDeleted,
            summary="Delete an OAuth client",
            description="Delete an OAuth client and every grant it has (hub.admin only).",
            method=HubOperations.delete_oauth_client,
            api=APISpec("DELETE", "/hub/oauth/clients", status=200),
            hints=OperationHints(destructive=True, admin=True),
            hub_rule="hub",
        ),
        Operation(
            name="set_oauth_client",
            title="Approve or refuse an OAuth client",
            request=SetOAuthClientRequest,
            response=OAuthClientSummary,
            summary="Approve or refuse an OAuth client",
            description=(
                "Allow an OAuth program that waits for an admin, or take that back and delete "
                "its grants (hub.admin only)."
            ),
            method=HubOperations.set_oauth_client,
            api=APISpec("PATCH", "/hub/oauth/clients", status=200),
            hints=OperationHints(destructive=True, admin=True, idempotent=True),
            hub_rule="hub",
        ),
    ]
    return {op.name: op for op in built}
