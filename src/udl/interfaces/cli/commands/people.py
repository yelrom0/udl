"""
--------------
- people.py -
--------------

The hub's people commands (32.10): who you are, a workspace's users and invitations, your
sessions, and personal tokens. They run on the hub's own service (`run_hub`), so they work
locally on a hub and through `udl --hub`.
"""

# System Imports
from typing import Annotated

# Package Imports
import typer

from udl.core.service import UDLService

# Local Imports
from udl.hub.operations import HubOperations, hub_operations
from udl.interfaces.cli import render
from udl.interfaces.cli.common import (
    JsonOption,
    Runtime,
    mark,
    parse,
    run,
    run_hub,
    show,
    usage_error,
)
from udl.interfaces.remote import RemoteHubOperations
from udl.people.records import Role

users = typer.Typer(
    help="The hub's users and invitations.",
    no_args_is_help=False,
    invoke_without_command=True,
    rich_markup_mode="markdown",
)
tokens = typer.Typer(
    help="Personal access tokens.",
    no_args_is_help=False,
    invoke_without_command=True,
    rich_markup_mode="markdown",
)
sessions = typer.Typer(
    help="Your browser sessions.",
    no_args_is_help=False,
    invoke_without_command=True,
    rich_markup_mode="markdown",
)
notices = typer.Typer(
    help="Changes other people made to your access.",
    no_args_is_help=False,
    invoke_without_command=True,
    rich_markup_mode="markdown",
)
oauth = typer.Typer(
    help="OAuth programs you have allowed, and the hub's OAuth clients.",
    no_args_is_help=False,
    invoke_without_command=True,
    rich_markup_mode="markdown",
)
WorkspaceOption = Annotated[
    str | None,
    typer.Option(
        "--workspace",
        "-W",
        help="The workspace (default: this command's --workspace, else default).",
        metavar="NAME",
    ),
]


def _workspace(ctx: typer.Context, workspace: str | None) -> str | None:
    if workspace is not None:
        return workspace
    return Runtime.of(ctx).workspace


def _call(ctx: typer.Context, name: str, fields: dict[str, object], as_json: bool) -> None:
    async def work(ops: HubOperations) -> None:
        resolved = dict(fields)
        if "workspace" in resolved and resolved["workspace"] is None:
            resolved["workspace"] = (
                ops.workspace or "default" if isinstance(ops, RemoteHubOperations) else "default"
            )
        request = parse(hub_operations()[name].request, **resolved)
        response = await ops.call(name, request)
        show(response, as_json, render.model)

    if name in (
        "get_audit_status",
        "set_audit_enabled",
        "set_audit_choices",
        "get_audit_entry",
    ):
        runtime = Runtime.of(ctx)
        if runtime.hub is None and not runtime.settings.hub.enabled:
            request = parse(hub_operations()[name].request, **fields)

            async def local(service: UDLService) -> None:
                from udl.audit.models import GetAuditEntryRequest
                from udl.people.operations import (
                    GetAuditStatusRequest,
                    SetAuditChoicesRequest,
                    SetAuditEnabledRequest,
                )

                if isinstance(request, SetAuditEnabledRequest):
                    show(await service.set_audit_enabled(request), as_json, render.model)
                elif isinstance(request, SetAuditChoicesRequest):
                    show(await service.set_audit_choices(request), as_json, render.model)
                elif isinstance(request, GetAuditEntryRequest):
                    view = await service.get_audit_entry(request)
                    show(view, as_json, render.model)
                else:
                    status = await service.audit_status(GetAuditStatusRequest())
                    show(status, as_json, render.model)

            run(ctx, local, local=True)
            return
    run_hub(ctx, work)


def me(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """Show who you are on this hub."""
    _call(ctx, "get_me", {}, as_json)


mark(me, "get_me")


@users.callback(invoke_without_command=True)
def list_users(
    ctx: typer.Context,
    workspace: WorkspaceOption = None,
    all_workspaces: Annotated[
        bool,
        typer.Option("--all", help="List every user on the hub (hub admins only)."),
    ] = False,
    as_json: JsonOption = False,
) -> None:
    """List a workspace's users, or every user on the hub (--all, hub admins)."""
    if ctx.invoked_subcommand is None:
        if all_workspaces and workspace is not None:
            usage_error("--all and --workspace cannot be used together")
        fields: dict[str, object] = (
            {} if all_workspaces else {"workspace": _workspace(ctx, workspace)}
        )
        _call(ctx, "list_users", fields, as_json)


mark(list_users, "list_users")


@users.command("show")
def show_user(
    ctx: typer.Context,
    user: str,
    as_json: JsonOption = False,
) -> None:
    """Show one user on the hub."""
    _call(ctx, "get_user", {"user": user}, as_json)


mark(show_user, "get_user")


@users.command("invite")
def invite_user(
    ctx: typer.Context,
    email: str,
    workspace: WorkspaceOption = None,
    role: Annotated[Role, typer.Option(help="Their role in the workspace.")] = Role.MEMBER,
    hub_admin: Annotated[
        bool, typer.Option("--hub-admin", help="Whether they become a hub admin.")
    ] = False,
    as_json: JsonOption = False,
) -> None:
    """Invite an email address to a workspace; prints the link to send."""
    _call(
        ctx,
        "invite_user",
        {
            "workspace": _workspace(ctx, workspace),
            "email": email,
            "role": role,
            "hub_admin": hub_admin,
        },
        as_json,
    )


mark(invite_user, "invite_user")


@users.command("invites")
def list_invites(
    ctx: typer.Context,
    workspace: WorkspaceOption = None,
    as_json: JsonOption = False,
) -> None:
    """List a workspace's invitations."""
    _call(ctx, "list_invites", {"workspace": _workspace(ctx, workspace)}, as_json)


mark(list_invites, "list_invites")


@users.command("revoke-invite")
def revoke_invite(
    ctx: typer.Context,
    invite_id: str,
    workspace: WorkspaceOption = None,
    as_json: JsonOption = False,
) -> None:
    """Revoke an invitation."""
    _call(
        ctx,
        "revoke_invite",
        {"workspace": _workspace(ctx, workspace), "invite_id": invite_id},
        as_json,
    )


mark(revoke_invite, "revoke_invite")


@users.command("set-role")
def set_membership(
    ctx: typer.Context,
    user: str,
    role: Role,
    workspace: WorkspaceOption = None,
    as_json: JsonOption = False,
) -> None:
    """Give a user a role in a workspace."""
    _call(
        ctx,
        "set_membership",
        {"workspace": _workspace(ctx, workspace), "user": user, "role": role},
        as_json,
    )


mark(set_membership, "set_membership")


@users.command("rm")
def remove_member(
    ctx: typer.Context,
    user: str,
    workspace: WorkspaceOption = None,
    as_json: JsonOption = False,
) -> None:
    """Remove a user from a workspace."""
    _call(
        ctx,
        "remove_member",
        {"workspace": _workspace(ctx, workspace), "user": user},
        as_json,
    )


mark(remove_member, "remove_member")


@users.command("disable")
def disable_user(
    ctx: typer.Context,
    user: str,
    as_json: JsonOption = False,
) -> None:
    """Disable a user's account on the hub."""
    _call(ctx, "disable_user", {"user": user}, as_json)


mark(disable_user, "disable_user")


@users.command("enable")
def enable_user(
    ctx: typer.Context,
    user: str,
    as_json: JsonOption = False,
) -> None:
    """Enable a user's account on the hub."""
    _call(ctx, "enable_user", {"user": user}, as_json)


mark(enable_user, "enable_user")


@users.command("reset-sign-in")
def reset_sign_in(
    ctx: typer.Context,
    user: str,
    as_json: JsonOption = False,
) -> None:
    """Give a person a new way in: prints a one-use link to send them."""
    _call(ctx, "reset_sign_in", {"user": user}, as_json)


mark(reset_sign_in, "reset_sign_in")


@users.command("locks")
def list_sign_in_locks(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """List the accounts and client addresses whose sign-in is locked now."""
    _call(ctx, "list_sign_in_locks", {}, as_json)


mark(list_sign_in_locks, "list_sign_in_locks")


@users.command("unlock")
def reset_sign_in_lock(
    ctx: typer.Context,
    user: Annotated[
        str | None,
        typer.Option("--user", help="The account whose sign-in lock to clear."),
    ] = None,
    address: Annotated[
        str | None,
        typer.Option("--address", help="The client address whose sign-in lock to clear."),
    ] = None,
    as_json: JsonOption = False,
) -> None:
    """Clear one account's or one client address's sign-in failures and lock."""
    if (user is None) == (address is None):
        usage_error("Name --user or --address, not both")
    _call(ctx, "reset_sign_in_lock", {"user": user, "address": address}, as_json)


mark(reset_sign_in_lock, "reset_sign_in_lock")


@users.command("hub-admin")
def set_hub_admin(
    ctx: typer.Context,
    user: str,
    hub_admin: Annotated[
        bool,
        typer.Option("--hub-admin/--no-hub-admin", help="Whether they are a hub admin."),
    ],
    as_json: JsonOption = False,
) -> None:
    """Make a user a hub admin, or take it away."""
    _call(ctx, "set_hub_admin", {"user": user, "hub_admin": hub_admin}, as_json)


mark(set_hub_admin, "set_hub_admin")


HELPS = {"groups": "Groups of people and agents."}


@sessions.callback(invoke_without_command=True)
def list_my_sessions(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """List your own browser sessions."""
    if ctx.invoked_subcommand is None:
        _call(ctx, "list_my_sessions", {}, as_json)


mark(list_my_sessions, "list_my_sessions")


@sessions.command("revoke")
def revoke_session(
    ctx: typer.Context,
    session_id: str,
    as_json: JsonOption = False,
) -> None:
    """End one of your own browser sessions."""
    _call(ctx, "revoke_session", {"session_id": session_id}, as_json)


mark(revoke_session, "revoke_session")


@tokens.callback(invoke_without_command=True)
def list_tokens(
    ctx: typer.Context,
    user: Annotated[
        str | None,
        typer.Option("--user", help="Another user (a hub admin only)."),
    ] = None,
    as_json: JsonOption = False,
) -> None:
    """List personal access tokens."""
    if ctx.invoked_subcommand is None:
        _call(ctx, "list_tokens", {"user": user}, as_json)


mark(list_tokens, "list_tokens")


@tokens.command("create")
def create_token(
    ctx: typer.Context,
    name: str,
    scope: Annotated[
        list[str] | None,
        typer.Option("--scope", help="A scope: read, write or admin (repeatable; default read)."),
    ] = None,
    workspaces: Annotated[
        list[str] | None,
        typer.Option("--workspaces", help="Limit the token to a workspace (repeatable)."),
    ] = None,
    expires_at: Annotated[
        str | None,
        typer.Option(
            "--expires-at", help="When it stops working (ISO datetime, e.g. 2027-01-01T00:00:00Z)."
        ),
    ] = None,
    user: Annotated[
        str | None,
        typer.Option("--user", help="Another user (a hub admin only)."),
    ] = None,
    as_json: JsonOption = False,
) -> None:
    """Create a personal access token; the token is shown once."""
    _call(
        ctx,
        "create_token",
        {
            "name": name,
            "scopes": scope or ["read"],
            "workspaces": workspaces,
            "expires_at": expires_at,
            "user": user,
        },
        as_json,
    )


mark(create_token, "create_token")


@tokens.command("rm")
def revoke_token(
    ctx: typer.Context,
    token_id: str,
    user: Annotated[
        str | None,
        typer.Option("--user", help="The user it belongs to (a hub admin only)."),
    ] = None,
    as_json: JsonOption = False,
) -> None:
    """Revoke a personal access token."""
    _call(ctx, "revoke_token", {"token_id": token_id, "user": user}, as_json)


mark(revoke_token, "revoke_token")


def _notices_need_a_person(ctx: typer.Context) -> None:
    if Runtime.of(ctx).hub is None:
        usage_error(
            "Notices are your own: run this through a running hub with your own sign-in "
            "(`udl --hub <name> …`)"
        )


@notices.callback(invoke_without_command=True)
def list_access_notices(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """List changes other people made to your access."""
    if ctx.invoked_subcommand is None:
        _notices_need_a_person(ctx)
        _call(ctx, "list_access_notices", {}, as_json)


mark(list_access_notices, "list_access_notices")


@notices.command("seen")
def mark_access_notices_seen(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """Mark every unseen change to your access as seen."""
    _notices_need_a_person(ctx)
    _call(ctx, "mark_access_notices_seen", {}, as_json)


mark(mark_access_notices_seen, "mark_access_notices_seen")


@oauth.callback(invoke_without_command=True)
def list_oauth_grants(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """List your OAuth grants."""
    if ctx.invoked_subcommand is None:
        _call(ctx, "list_oauth_grants", {}, as_json)


mark(list_oauth_grants, "list_oauth_grants")


@oauth.command("revoke-grant")
def revoke_oauth_grant(
    ctx: typer.Context,
    grant_id: str,
    as_json: JsonOption = False,
) -> None:
    """Revoke one of your OAuth grants."""
    _call(ctx, "revoke_oauth_grant", {"grant_id": grant_id}, as_json)


mark(revoke_oauth_grant, "revoke_oauth_grant")


@oauth.command("clients")
def list_oauth_clients(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """List the hub's OAuth clients (hub admins)."""
    _call(ctx, "list_oauth_clients", {}, as_json)


mark(list_oauth_clients, "list_oauth_clients")


@oauth.command("delete-client")
def delete_oauth_client(
    ctx: typer.Context,
    client_id: str,
    as_json: JsonOption = False,
) -> None:
    """Delete an OAuth client and its grants (hub admins)."""
    _call(ctx, "delete_oauth_client", {"client_id": client_id}, as_json)


mark(delete_oauth_client, "delete_oauth_client")


@oauth.command("approve")
def approve_oauth_client(
    ctx: typer.Context,
    client_id: str,
    as_json: JsonOption = False,
) -> None:
    """Approve an OAuth client that waits for an admin (hub admins)."""
    _call(ctx, "set_oauth_client", {"client_id": client_id, "approved": True}, as_json)


mark(approve_oauth_client, "set_oauth_client")


@oauth.command("refuse")
def refuse_oauth_client(
    ctx: typer.Context,
    client_id: str,
    as_json: JsonOption = False,
) -> None:
    """Refuse an OAuth client and delete its grants (hub admins)."""
    _call(ctx, "set_oauth_client", {"client_id": client_id, "approved": False}, as_json)


mark(refuse_oauth_client, "set_oauth_client")


audit = typer.Typer(
    help="The audit log's switch.",
    no_args_is_help=False,
    invoke_without_command=True,
    rich_markup_mode="markdown",
)


@audit.callback(invoke_without_command=True)
def audit_status(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """Show whether the audit log is on."""
    if ctx.invoked_subcommand is None:
        _call(ctx, "get_audit_status", {}, as_json)


mark(audit_status, "get_audit_status")


@audit.command("on")
def audit_on(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """Turn the audit log on."""
    _call(ctx, "set_audit_enabled", {"enabled": True}, as_json)


mark(audit_on, "set_audit_enabled")


@audit.command("off")
def audit_off(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """Turn the audit log off."""
    _call(ctx, "set_audit_enabled", {"enabled": False}, as_json)


mark(audit_off, "set_audit_enabled")


@audit.command("record")
def audit_record(
    ctx: typer.Context,
    preset: Annotated[
        str | None,
        typer.Option("--set", help="Start from a set: least, standard or everything."),
    ] = None,
    on: Annotated[
        list[str] | None,
        typer.Option("--on", help="A choice to turn on (repeatable)."),
    ] = None,
    off: Annotated[
        list[str] | None,
        typer.Option("--off", help="A choice to turn off (repeatable)."),
    ] = None,
    as_json: JsonOption = False,
) -> None:
    """Show or change what the audit log records."""
    from udl.audit_choices import DETAILS, RECORD_KINDS

    names = (*RECORD_KINDS, *(name for name in DETAILS if name != "changed"))
    if preset is None and not on and not off:
        _call(ctx, "get_audit_status", {}, as_json)
        return
    fields: dict[str, object] = {}
    if preset is not None:
        if preset not in ("least", "standard", "everything"):
            usage_error("--set must be least, standard or everything")
        fields["set"] = preset
    for name in on or []:
        if name not in names:
            usage_error(f"Unknown choice {name!r}; choose from {', '.join(names)}")
        fields[name] = True
    for name in off or []:
        if name not in names:
            usage_error(f"Unknown choice {name!r}; choose from {', '.join(names)}")
        fields[name] = False
    _call(ctx, "set_audit_choices", fields, as_json)


mark(audit_record, "set_audit_choices")


@audit.command("show")
def audit_show(
    ctx: typer.Context, seq: int = typer.Argument(..., min=1), as_json: JsonOption = False
) -> None:
    """Show one audit entry: who, through what, for whom, what was asked and what came back."""
    _call(ctx, "get_audit_entry", {"seq": seq}, as_json)


mark(audit_show, "get_audit_entry")


@audit.command("verify")
def audit_verify(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """Check the audit log's chain and checkpoints, naming the first bad entry."""
    from udl.audit.chain import verify_database

    async def work(service: UDLService) -> None:
        report = await verify_database(
            service.db,
            service.audit_log,
            keys_db=service.audit_keys_db or service.hub_db or service.db,
        )
        show(report, as_json, render.model)
        if not report.ok:
            if not as_json:
                for finding in report.findings:
                    typer.echo(finding)
            raise typer.Exit(code=1)

    run(ctx, work, local=True)
