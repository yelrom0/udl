"""
-----------
- hub.py -
-----------

udl hub init: create the hub database and the default workspace, and print the config lines to
add (udl never writes the config file).
"""

# System Imports
from typing import Annotated

# Package Imports
import typer

# Local Imports
from udl.core.service import UDLService
from udl.db.records import RecordQuery
from udl.hub.init import config_lines, init_hub, require_hub_ready
from udl.hub.manager import hub_manager
from udl.hub.records import Workspace
from udl.interfaces.cli.common import Runtime, run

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

    async def work(service: UDLService) -> tuple[Workspace, list[str]]:
        found, _ = await init_hub(
            service.settings,
            service.registry,
            workspace=workspace,
            clock=service.clock,
        )
        await require_hub_ready(
            service.settings, service.registry, service.clock, require_workspace=True
        )
        db = hub_manager(service.settings.hub, service.registry, clock=service.clock)
        try:
            await db.connect()
            names = [one.name for one in await db.list_records(Workspace, RecordQuery())]
        finally:
            await db.close()
        return found, sorted(names)

    found, names = run(ctx, work)
    typer.echo(config_lines(runtime.settings.hub, names, local=found.name))
