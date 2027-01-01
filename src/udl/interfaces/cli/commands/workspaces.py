"""
---------------
- workspaces.py -
---------------

The hub's workspace commands (31.7): list, show, create, rename, suspend, resume, delete, export
and import. They run on the hub's own service (`run_hub`), not a workspace's.
"""

# System Imports
from pathlib import Path
from typing import Annotated

# Package Imports
import typer

# Local Imports
from udl.hub.operations import HubOperations, hub_operations
from udl.interfaces.cli import render
from udl.interfaces.cli.common import JsonOption, mark, parse, run_hub, show

app = typer.Typer(
    help="The hub's workspaces: list, show, create, rename, suspend, resume, delete, export and "
    "import.",
    no_args_is_help=False,
    invoke_without_command=True,
    rich_markup_mode="markdown",
)


def _call(ctx: typer.Context, name: str, fields: dict[str, object], as_json: bool) -> None:
    async def work(ops: HubOperations) -> None:
        request = parse(hub_operations()[name].request, **fields)
        response = await ops.call(name, request)
        show(response, as_json, render.model)

    run_hub(ctx, work)


@app.callback(invoke_without_command=True)
def list_workspaces(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """List the hub's workspaces."""
    if ctx.invoked_subcommand is None:
        _call(ctx, "list_workspaces", {}, as_json)


mark(list_workspaces, "list_workspaces")


@app.command("show")
def show_workspace(ctx: typer.Context, name: str, as_json: JsonOption = False) -> None:
    """Show one of the hub's workspaces."""
    _call(ctx, "get_workspace", {"name": name}, as_json)


mark(show_workspace, "get_workspace")


@app.command("create")
def create_workspace(
    ctx: typer.Context,
    name: str,
    title: Annotated[str, typer.Option(help="A title for people to read.")] = "",
    as_json: JsonOption = False,
) -> None:
    """Create a workspace on the hub."""
    _call(ctx, "create_workspace", {"name": name, "title": title}, as_json)


mark(create_workspace, "create_workspace")


@app.command("rename")
def rename_workspace(
    ctx: typer.Context, name: str, new_name: str, as_json: JsonOption = False
) -> None:
    """Rename a workspace. Its data and people stay with it, and its old name still leads to it."""
    _call(ctx, "rename_workspace", {"name": name, "new_name": new_name}, as_json)


mark(rename_workspace, "rename_workspace")


@app.command("suspend")
def suspend_workspace(ctx: typer.Context, name: str, as_json: JsonOption = False) -> None:
    """Suspend a workspace."""
    _call(ctx, "suspend_workspace", {"name": name}, as_json)


mark(suspend_workspace, "suspend_workspace")


@app.command("resume")
def resume_workspace(ctx: typer.Context, name: str, as_json: JsonOption = False) -> None:
    """Resume a suspended workspace."""
    _call(ctx, "resume_workspace", {"name": name}, as_json)


mark(resume_workspace, "resume_workspace")


@app.command("rm")
def delete_workspace(
    ctx: typer.Context,
    name: str,
    confirm: Annotated[str, typer.Option(help="The workspace's name again, to confirm.")] = "",
    as_json: JsonOption = False,
) -> None:
    """Delete a workspace and its data."""
    _call(ctx, "delete_workspace", {"name": name, "confirm": confirm}, as_json)


mark(delete_workspace, "delete_workspace")


@app.command("export")
def export_workspace(
    ctx: typer.Context, name: str, file: Path, as_json: JsonOption = False
) -> None:
    """Export a workspace's records to a SQLite file."""
    _call(ctx, "export_workspace", {"name": name, "file": file}, as_json)


mark(export_workspace, "export_workspace")


@app.command("import")
def import_workspace(
    ctx: typer.Context, file: Path, name: str, as_json: JsonOption = False
) -> None:
    """Import a workspace from an export file."""
    _call(ctx, "import_workspace", {"file": file, "name": name}, as_json)


mark(import_workspace, "import_workspace")
