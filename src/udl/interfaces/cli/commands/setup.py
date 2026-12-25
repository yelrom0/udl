"""`udl setup`: the prompt and steps that connect an AI program to udl (65.3)."""

# System Imports
from __future__ import annotations

# Package Imports
import typer

# Local Imports
from udl.core.service import UDLService
from udl.hub.operations import HubOperations
from udl.interfaces.cli.common import JsonOption, Runtime, run, run_hub
from udl.interfaces.remote import RemoteHubOperations
from udl.people.ai_setup import AISetup, setup_for
from udl.people.operations import GetMeRequest, Me
from udl.people.permissions import may_connect


def setup(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """Print the prompt that connects an AI program to this udl, with the steps for each
    program. `--json` also gives the address, workspace, check operation and each program's
    steps and notes."""
    runtime = Runtime.of(ctx)

    async def work_hub(ops: HubOperations | RemoteHubOperations) -> AISetup:
        answer = await ops.call("get_me", GetMeRequest())
        me = answer if isinstance(answer, Me) else Me.model_validate(answer.model_dump())
        remote = ops.remote if isinstance(ops, RemoteHubOperations) else None
        return setup_for(
            base_url=remote.url if remote is not None else runtime.settings.public_url,
            workspace=runtime.workspace
            or (remote.workspace if remote is not None else None)
            or "default",
            hub=True,
            allowed=may_connect(me.role, hub_admin=me.hub_admin),
        )

    async def work(service: UDLService) -> AISetup:
        settings = service.settings
        if settings.hub.enabled:
            return setup_for(
                base_url=settings.public_url,
                workspace=runtime.workspace or "default",
                hub=True,
            )
        return setup_for(base_url=None, workspace="default", hub=False)

    if runtime.hub is not None:  # noqa: SIM108
        result = run_hub(ctx, work_hub)
    else:
        result = run(ctx, work, local=True)
    if as_json:
        typer.echo(result.model_dump_json(indent=2))
    else:
        typer.echo(result.text)
