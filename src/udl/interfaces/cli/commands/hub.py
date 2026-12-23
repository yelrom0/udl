"""
----------
- hub.py -
----------

udl hub init: create the hub database and the default workspace, and print the config lines to
add (udl never writes the config file); udl hub status: each workspace's runtime and any hub
database error.
"""

# System Imports
from typing import Annotated

# Package Imports
import typer

# Local Imports
from udl.core.service import UDLService
from udl.errors import ConfigError
from udl.hub.init import config_lines, init_hub
from udl.hub.operations import HubOperations, HubStatusRequest
from udl.hub.records import Workspace
from udl.interfaces.cli import render
from udl.interfaces.cli.common import (
    EXIT_USAGE,
    JsonOption,
    Runtime,
    fail,
    mark,
    run,
    run_hub,
    show,
)

app = typer.Typer(
    help="The hub: serving many workspaces from one udl.",
    no_args_is_help=True,
    rich_markup_mode="markdown",
)


@app.command("init")
def init(
    ctx: typer.Context,
    workspace: Annotated[
        str,
        typer.Option(
            "--workspace",
            help="What to call the workspace holding this node's current databases "
            "(default: default).",
        ),
    ] = "default",
) -> None:
    """Create the hub database and the workspace holding this node's current [db] connections.

    No data moves: the workspace points at the current [db] connections. Prints the [hub] and
    [hub.workspaces.<name>] lines to add to the config; udl never writes the config file."""
    runtime = Runtime.of(ctx)
    if runtime.hub_explicit:
        fail(
            ConfigError(
                "udl hub init runs on this machine, not on a hub",
                hint="Run it without --hub or $UDL_HUB.",
            ),
            EXIT_USAGE,
        )

    async def work(service: UDLService) -> tuple[Workspace, list[str]]:
        found, _, names = await init_hub(
            service.settings,
            service.registry,
            workspace=workspace,
            clock=service.clock,
        )
        return found, names

    found, names = run(ctx, work, node=True, local=True)
    typer.echo(config_lines(runtime.settings.hub, names, local=found.name))


@app.command("status")
def status(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """Show the hub's own status: each workspace's runtime and any hub database error."""

    async def work(ops: HubOperations) -> None:
        response = await ops.get_hub_status(HubStatusRequest())
        show(response, as_json, render.hub_status)

    run_hub(ctx, work)


mark(status, "get_hub_status")
