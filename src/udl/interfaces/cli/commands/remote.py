"""
------------
- remote.py -
------------

udl login / udl logout: keep a hub's name and address in udl's own database and its personal
access token in the secret store (32.6).
"""

# System Imports
import os
import socket
import sys
import threading
import webbrowser
from contextlib import suppress
from datetime import timedelta
from typing import Annotated
from urllib.parse import SplitResult, urlsplit

# Package Imports
import httpx
import typer
from pydantic import BaseModel, ConfigDict, Field, SecretStr, TypeAdapter, ValidationError

# Local Imports
from udl.clock import Clock
from udl.db.records import Name
from udl.errors import ConfigError, DoesNotExist, NotAllowed, UDLError, Unauthorized
from udl.interfaces.cli.common import Runtime, fail, run_async, usage_error
from udl.interfaces.remote import (
    RemoteHub,
    RemoteService,
    default_hub_name,
    delete_hub,
    find_hub,
    hub_client,
    save_hub,
    token_ref,
    validate_hub_url,
)

_DEVICE_CLIENT = "udl-cli"
_DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
_JSON_OBJECT: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])


class _DeviceStart(BaseModel):
    model_config = ConfigDict(extra="ignore")

    device_code: str = Field(min_length=1)
    user_code: str = Field(min_length=1)
    verification_uri: str = Field(min_length=1)
    expires_in: int = Field(gt=0)
    interval: float = Field(gt=0)


class _DeviceToken(BaseModel):
    model_config = ConfigDict(extra="ignore")

    access_token: str = Field(min_length=1)
    workspace: Name | None = None


def _default_port(parts: SplitResult) -> int | None:
    if parts.scheme == "https":
        return 443
    if parts.scheme == "http":
        return 80
    return None


def _same_origin(candidate: str, hub_url: str, hub_name: str, what: str) -> str:
    """`candidate` when it is on the hub's own origin, else a plain error."""
    given = urlsplit(candidate)
    base = urlsplit(hub_url)
    try:
        same = (
            given.scheme in ("http", "https")
            and given.scheme == base.scheme
            and given.hostname == base.hostname
            and (given.port or _default_port(given)) == (base.port or _default_port(base))
            and given.username is None
            and given.password is None
        )
    except ValueError:
        same = False
    if not same:
        shown = (
            f"{given.scheme}://{given.netloc}"
            if given.scheme in ("http", "https") and given.netloc
            else candidate
        )
        raise UDLError(
            f"Hub {hub_name!r} gave an unexpected {what} address: {candidate}",
            hint=f"The hub gives itself the address {shown}; log in with that address instead.",
        )
    return candidate


def _can_open_browser() -> bool:
    """Whether a browser can be opened here (never a terminal browser over SSH)."""
    if sys.platform in ("darwin", "win32"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _open_browser(address: str) -> None:
    """Open the hub's page in a browser, in the background when this machine has a display."""
    if not _can_open_browser():
        return

    def open_it() -> None:
        with suppress(Exception):
            webbrowser.open(address)

    threading.Thread(target=open_it, daemon=True).start()


def _oauth_error(response: httpx.Response) -> str | None:
    try:
        body = _JSON_OBJECT.validate_json(response.text)
    except ValidationError:
        return None
    for key in ("error_description", "detail", "error"):
        value = body.get(key)
        if isinstance(value, str) and value:
            return value
    return None


async def _device_login(hub: RemoteHub, url: str, clock: Clock) -> tuple[str, str | None]:
    """Ask the hub for a device code, open the browser, and wait for the person's answer.

    Returns the access token and the workspace the person approved it for, when the hub says."""
    machine = (socket.gethostname() or "udl CLI").strip()[:80] or "udl CLI"
    client = hub_client(url)
    try:
        try:
            response = await client.post(
                f"{url}/oauth/device_authorization",
                data={"client_id": _DEVICE_CLIENT, "scope": "read write", "name": machine},
            )
        except httpx.HTTPError as e:
            raise UDLError(
                f"Could not reach hub {hub.name!r} at {url}: {e}",
                hint="Check that the hub is running and that the address is right.",
            ) from e
        if 300 <= response.status_code < 400:
            raise UDLError(
                f"Hub {hub.name!r} redirected the browser sign-in; udl does not follow redirects",
                hint="Log in to the hub's real address (https://... or a loopback address).",
            )
        if response.status_code == 404:
            raise UDLError(
                f"Hub {hub.name!r} does not offer browser sign-in",
                hint="Use `udl login <url> --token` with a personal access token.",
            )
        if response.status_code != 200:
            detail = _oauth_error(response) or f"it answered {response.status_code}"
            raise UDLError(
                f"Hub {hub.name!r} refused the browser sign-in: {detail}",
                hint="Check the hub's address and version, and try again.",
            )
        try:
            start = _DeviceStart.model_validate_json(response.text)
        except ValidationError as e:
            raise UDLError(
                f"Hub {hub.name!r} gave an unreadable browser sign-in answer",
                hint="Check the hub's address and version, and try again.",
            ) from e
        address = _same_origin(start.verification_uri, url, hub.name, "browser sign-in")
        typer.echo(f"Open {address} and enter this code: {start.user_code}")
        _open_browser(address)
        deadline = clock.now() + timedelta(seconds=start.expires_in)
        interval = float(start.interval)
        while True:
            remaining = (deadline - clock.now()).total_seconds()
            if remaining <= 0:
                raise UDLError(
                    "The sign-in code expired",
                    hint="Run `udl login` again for a new code.",
                )
            await clock.sleep(timedelta(seconds=min(interval, remaining)))
            if clock.now() >= deadline:
                raise UDLError(
                    "The sign-in code expired",
                    hint="Run `udl login` again for a new code.",
                )
            try:
                answer = await client.post(
                    f"{url}/oauth/token",
                    data={
                        "grant_type": _DEVICE_GRANT,
                        "device_code": start.device_code,
                        "client_id": _DEVICE_CLIENT,
                    },
                )
            except httpx.HTTPError as e:
                raise UDLError(
                    f"Could not reach hub {hub.name!r} at {url}: {e}",
                    hint="Check that the hub is running and that the address is right.",
                ) from e
            if 300 <= answer.status_code < 400:
                raise UDLError(
                    f"Hub {hub.name!r} redirected the browser sign-in; "
                    "udl does not follow redirects",
                    hint="Log in to the hub's real address (https://... or a loopback address).",
                )
            if answer.status_code == 200:
                try:
                    granted = _DeviceToken.model_validate_json(answer.text)
                    return granted.access_token, granted.workspace
                except ValidationError as e:
                    raise UDLError(
                        f"Hub {hub.name!r} gave an unreadable sign-in answer",
                        hint="Check the hub's address and version, and try again.",
                    ) from e
            try:
                body = _JSON_OBJECT.validate_json(answer.text)
            except ValidationError:
                body = None
            error = body.get("error") if body is not None else None
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                interval += 5
                continue
            if error == "access_denied":
                raise UDLError(
                    "The browser sign-in was refused",
                    hint="Run `udl login` again if you want to allow it.",
                )
            if error == "expired_token":
                raise UDLError(
                    "The sign-in code expired",
                    hint="Run `udl login` again for a new code.",
                )
            detail = _oauth_error(answer) or f"it answered {answer.status_code}"
            raise UDLError(
                f"Hub {hub.name!r} refused the browser sign-in: {detail}",
                hint="Run `udl login` again if you want to try again.",
            )
    finally:
        await client.aclose()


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
    token_from_stdin: Annotated[
        bool,
        typer.Option(
            "--token",
            help="Read a personal access token from stdin or a hidden prompt, not the browser.",
        ),
    ] = False,
) -> None:
    """Log in to a hub through the browser, or with a personal access token.

    By default udl asks the hub for a device code, opens the browser at the hub's device page,
    prints the address and code, and waits for approval. With `--token`, the token is asked for
    hidden or read from stdin when piped (what a script uses). udl asks the hub who the token
    is, then keeps the hub's name and address in its database and the token in its secret
    store."""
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
    if runtime.workspace is not None:
        try:
            RemoteHub(name=hub.name, url=hub.url, workspace=runtime.workspace)
        except ValidationError as e:
            problems = "; ".join(
                f"{'.'.join(map(str, problem['loc'])) or 'workspace'}: {problem['msg']}"
                for problem in e.errors()
            )
            usage_error(f"The workspace's name is not valid: {problems}")
    settings = runtime.settings

    async def work() -> None:
        local = runtime.make_service(settings)
        await local.db.connect()
        try:
            if token_from_stdin:
                token = _read_token()
                browser_workspace: str | None = None
            else:
                token, browser_workspace = await _device_login(hub, url, local.clock)
            workspace = runtime.workspace or browser_workspace or "default"
            try:
                stored_hub = RemoteHub(name=hub.name, url=hub.url, workspace=workspace)
            except ValidationError as e:
                problems = "; ".join(
                    f"{'.'.join(map(str, problem['loc'])) or 'workspace'}: {problem['msg']}"
                    for problem in e.errors()
                )
                usage_error(f"The workspace's name is not valid: {problems}")
            remote = RemoteService(
                stored_hub,
                SecretStr(token),
                workspace=workspace,
                operations=local.operations,
            )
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
            await save_hub(local.db, stored_hub)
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
