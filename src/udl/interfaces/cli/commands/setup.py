"""`udl setup`: the prompt and steps that connect an AI program to udl (65.3)."""

# System Imports
from __future__ import annotations

# Package Imports
import typer

# Local Imports
from udl.core.service import UDLService
from udl.interfaces.cli.common import JsonOption, Runtime, run
from udl.interfaces.remote import RemoteService
from udl.people.ai_setup import AISetup, setup_for


def setup(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """Print the prompt that connects an AI program to this udl, with the steps for each
    program. `--json` also gives the address, workspace, check operation and each program's
    steps and notes."""
    runtime = Runtime.of(ctx)

    async def work(service: object) -> AISetup:
        if isinstance(service, RemoteService):
            return setup_for(
                base_url=service.url,
                workspace=runtime.workspace or service.workspace or "default",
                hub=True,
            )
        if not isinstance(service, UDLService):
            raise TypeError("setup needs a local service or a remote hub")
        settings = service.settings
        if settings.hub.enabled:
            base = settings.public_url or f"http://{settings.api.host}:{settings.api.port}"
            return setup_for(
                base_url=base,
                workspace=runtime.workspace or "default",
                hub=True,
            )
        return setup_for(base_url=None, workspace="default", hub=False)

    result = run(ctx, work)
    if as_json:
        typer.echo(result.model_dump_json(indent=2))
    else:
        typer.echo(result.text)
