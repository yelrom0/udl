"""
--------------
- servers.py -
--------------

udl serve and udl mcp: the other interfaces, served from the command line
"""

# System Imports
from dataclasses import replace
from typing import Annotated

# Package Imports
import typer

# Local Imports
from udl.core.service import UDLService
from udl.errors import ConfigError, UDLError
from udl.interfaces.cli.common import EXIT_USAGE, CLIService, Runtime, fail, run


def serve(
    ctx: typer.Context,
    host: Annotated[
        str | None,
        typer.Option(
            help="The address to listen on (by default api.host: 127.0.0.1, this machine only)."
        ),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option(min=1, max=65535, help="The port to listen on (by default api.port: 8765)."),
    ] = None,
) -> None:
    """Serve udl's HTTP API, with its MCP server at /mcp, until stopped (Ctrl-C).

    The API's docs are at /docs. To serve other machines, set an api.api_key (sent in the
    X-API-Key header) and allowed_output_roots."""
    # (Imported here: the other commands start faster without the API.)
    from udl.interfaces.api.serve import serve as serve_api

    runtime = Runtime.of(ctx)
    if runtime.workspace not in (None, "default"):
        fail(
            ConfigError(
                f"udl serve serves every workspace, so it cannot serve only {runtime.workspace!r}",
                hint="Leave --workspace out: udl serve serves every workspace of the hub.",
            ),
            EXIT_USAGE,
        )
    chosen = {"host": host, "port": port}
    api = runtime.settings.api.model_copy(
        update={name: value for name, value in chosen.items() if value is not None}
    )
    try:
        serve_api(runtime.settings.model_copy(update={"api": api}), verbosity=runtime.verbosity)
    except ConfigError as e:
        fail(e, EXIT_USAGE)
    except UDLError as e:
        fail(e)


def mcp(
    ctx: typer.Context,
    hub: Annotated[
        str | None,
        typer.Option(
            "--hub",
            envvar="UDL_HUB",
            help="Serve a logged-in hub's operations over MCP (udl login).",
            metavar="NAME",
        ),
    ] = None,
    workspace: Annotated[
        str | None,
        typer.Option(
            "--workspace",
            "-W",
            envvar="UDL_WORKSPACE",
            help="On a hub: the workspace to act on (by default $UDL_WORKSPACE, else default).",
            metavar="NAME",
        ),
    ] = None,
) -> None:
    """Serve udl's MCP server on stdin and stdout, for an AI agent to run.

    An agent's MCP config runs it as `{"command": "udl", "args": ["mcp"]}`. Its logs go to
    stderr. With `--hub NAME`, it serves a logged-in hub's operations as the token's user."""
    # (Imported here: the other commands start faster without the MCP SDK.)
    from udl.interfaces.mcp.server import create_server

    runtime = Runtime.of(ctx)
    if hub is not None or workspace is not None:
        ctx.obj = replace(
            runtime,
            hub=hub if hub is not None else runtime.hub,
            workspace=workspace if workspace is not None else runtime.workspace,
        )
    from udl.interfaces.remote import RemoteService

    async def serve(service: CLIService) -> None:
        if isinstance(service, RemoteService):
            await service.check_token()
            server = create_server(
                lambda: service,
                service.operations,
                lambda: service.hub_operations,
            )
        else:
            if not isinstance(service, UDLService):
                raise AssertionError("unknown service")
            server = create_server(lambda: service, service.operations)
        await server.run_stdio_async()

    run(ctx, serve)
