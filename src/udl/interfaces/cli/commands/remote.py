"""
------------
- remote.py -
------------

udl login / udl logout: keep a hub's name and address in udl's own database and its personal
access token in the secret store (32.6).
"""

# System Imports
import sys
from typing import Annotated

# Package Imports
import typer
from pydantic import SecretStr, ValidationError

# Local Imports
from udl.errors import ConfigError, DoesNotExist, NotAllowed, Unauthorized
from udl.interfaces.cli.common import Runtime, fail, run_async, usage_error
from udl.interfaces.remote import (
    RemoteHub,
    RemoteService,
    default_hub_name,
    delete_hub,
    find_hub,
    save_hub,
    token_ref,
    validate_hub_url,
)


def _read_token() -> str:
    """The personal access token: hidden when typed, or one line from a pipe (never an option)."""
    if sys.stdin.isatty():
        token = typer.prompt("Personal access token", hide_input=True, err=True)
    else:
        token = sys.stdin.readline()
    token = token.strip()
    if not token:
        usage_error("No personal access token was given: pipe one on stdin, or type it.")
    return token


def login(
    ctx: typer.Context,
    hub_url: Annotated[
        str,
        typer.Argument(metavar="HUB_URL", help="The hub's address, e.g. https://hub.example.com."),
    ],
    name: Annotated[
        str | None,
        typer.Option("--name", help="What to call the hub here (by default its host)."),
    ] = None,
) -> None:
    """Log in to a hub with a personal access token.

    The token is asked for hidden, or read from stdin when piped; never given as an option. udl
    asks the hub who the token is, then keeps the hub's name and address in its database and the
    token in its secret store."""
    runtime = Runtime.of(ctx)
    try:
        url = validate_hub_url(hub_url)
    except ConfigError as e:
        fail(e, 2)
    hub_name = name if name is not None else default_hub_name(url)
    try:
        hub = RemoteHub(name=hub_name, url=url)
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(map(str, problem['loc'])) or 'name'}: {problem['msg']}"
            for problem in e.errors()
        )
        usage_error(f"The hub's name is not valid: {problems}")
    token = _read_token()
    settings = runtime.settings

    async def work() -> None:
        local = runtime.make_service(settings)
        await local.db.connect()
        try:
            remote = RemoteService(hub, SecretStr(token), operations=local.operations)
            async with remote:
                try:
                    await remote.call("get_status", {})
                except Unauthorized:
                    raise
                except NotAllowed:
                    # (The hub knew the token and refused the operation: a valid token whose
                    # role, scopes or policy allow nothing yet (a plain member before 32.7).)
                    pass
            existing = await find_hub(local.db, hub.name)
            if existing is not None and existing.url != hub.url:
                await local.secrets.delete(token_ref(hub.name))
            await save_hub(local.db, hub)
            await local.secrets.set(token_ref(hub.name), SecretStr(token))
        finally:
            await local.db.close()
        typer.echo(f"Logged in to {hub.name} ({hub.url}).")

    run_async(work())


def logout(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(metavar="NAME", help="The hub's name here.")],
) -> None:
    """Forget a hub: its address in udl's database and its token in the secret store."""
    runtime = Runtime.of(ctx)
    settings = runtime.settings

    async def work() -> None:
        local = runtime.make_service(settings)
        await local.db.connect()
        try:
            hub = await find_hub(local.db, name)
            had_token = await local.secrets.delete(token_ref(name))
            forgotten = await delete_hub(local.db, name)
        finally:
            await local.db.close()
        if hub is None and not had_token and not forgotten:
            raise DoesNotExist(
                f"No hub named {name!r} is logged in",
                hint="`udl login <url> --name NAME` keeps one.",
            )
        typer.echo(f"Logged out of {name}.")

    run_async(work())
