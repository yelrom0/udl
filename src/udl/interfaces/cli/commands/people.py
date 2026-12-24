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

# Local Imports
from udl.hub.operations import HubOperations, hub_operations
from udl.interfaces.cli import render
from udl.interfaces.cli.common import (
    JsonOption,
    Runtime,
    mark,
    parse,
    run_hub,
    show,
    usage_error,
)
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
oauth = typer.Typer(
    help="OAuth programs you have allowed, and the hub's OAuth clients.",
    no_args_is_help=False,
    invoke_without_command=True,
    rich_markup_mode="markdown",
)
groups = typer.Typer(
    help="Groups of people and agents.",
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


def _workspace(ctx: typer.Context, workspace: str | None) -> str:
    if workspace is not None:
        return workspace
    runtime = Runtime.of(ctx)
    return runtime.workspace or "default"


def _call(ctx: typer.Context, name: str, fields: dict[str, object], as_json: bool) -> None:
    async def work(ops: HubOperations) -> None:
        request = parse(hub_operations()[name].request, **fields)
        response = await ops.call(name, request)
        show(response, as_json, render.model)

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
        target = None if all_workspaces else _workspace(ctx, workspace)
        _call(ctx, "list_users", {"workspace": target}, as_json)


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


@groups.callback(invoke_without_command=True)
def list_groups(
    ctx: typer.Context,
    workspace: WorkspaceOption = None,
    as_json: JsonOption = False,
) -> None:
    """List a workspace's groups."""
    if ctx.invoked_subcommand is None:
        _call(ctx, "list_groups", {"workspace": _workspace(ctx, workspace)}, as_json)


mark(list_groups, "list_groups")


@groups.command("show")
def get_group(
    ctx: typer.Context,
    slug: str,
    workspace: WorkspaceOption = None,
    as_json: JsonOption = False,
) -> None:
    """Show a group and its members."""
    _call(
        ctx,
        "get_group",
        {"workspace": _workspace(ctx, workspace), "slug": slug},
        as_json,
    )


mark(get_group, "get_group")


@groups.command("set")
def set_group(
    ctx: typer.Context,
    slug: str,
    title: Annotated[str | None, typer.Option(help="The group's title.")] = None,
    description: Annotated[str | None, typer.Option(help="What the group is for.")] = None,
    managed_by: Annotated[
        str, typer.Option("--managed-by", help="Who manages it: people or provider:<name>.")
    ] = "people",
    workspace: WorkspaceOption = None,
    as_json: JsonOption = False,
) -> None:
    """Create a group, or change its title and description."""
    _call(
        ctx,
        "set_group",
        {
            "workspace": _workspace(ctx, workspace),
            "slug": slug,
            "title": title,
            "description": description,
            "managed_by": managed_by,
        },
        as_json,
    )


mark(set_group, "set_group")


@groups.command("rm")
def delete_group(
    ctx: typer.Context,
    slug: str,
    force: Annotated[
        bool, typer.Option("--force", help="Remove the role bindings that name the group too.")
    ] = False,
    workspace: WorkspaceOption = None,
    as_json: JsonOption = False,
) -> None:
    """Delete a group and its memberships."""
    _call(
        ctx,
        "delete_group",
        {"workspace": _workspace(ctx, workspace), "slug": slug, "force": force},
        as_json,
    )


mark(delete_group, "delete_group")


@groups.command("add")
def add_to_group(
    ctx: typer.Context,
    slug: str,
    member: str,
    workspace: WorkspaceOption = None,
    as_json: JsonOption = False,
) -> None:
    """Add a person (user:<handle>) or agent (agent:<name>) to a group."""
    _call(
        ctx,
        "add_to_group",
        {"workspace": _workspace(ctx, workspace), "slug": slug, "member": member},
        as_json,
    )


mark(add_to_group, "add_to_group")


@groups.command("remove")
def remove_from_group(
    ctx: typer.Context,
    slug: str,
    member: str,
    workspace: WorkspaceOption = None,
    as_json: JsonOption = False,
) -> None:
    """Remove a person or agent from a group."""
    _call(
        ctx,
        "remove_from_group",
        {"workspace": _workspace(ctx, workspace), "slug": slug, "member": member},
        as_json,
    )


mark(remove_from_group, "remove_from_group")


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
