"""
-----------
- web.py -
-----------

udl web: pair a browser with this udl (`pair`, `browsers`, `forget` are operations; `open` pairs
this machine's browser: the one-time link goes in a 0600 file that redirects to it, never in
argv, and is deleted when the code is spent or expires)
"""

# System Imports
import contextlib
import html
import os
import secrets
import tempfile
import webbrowser
from datetime import timedelta
from pathlib import Path
from typing import Annotated

# Package Imports
import typer

# Local Imports
from udl.core.models import (
    ForgetBrowserRequest,
    ListBrowsersRequest,
    PairBrowserRequest,
)
from udl.core.service import UDLService
from udl.interfaces.cli.common import (
    JsonOption,
    parse,
    run,
    runs,
    stderr,
    stdout,
)

app = typer.Typer(
    help="Pair browsers with this udl's web UI, and forget them.",
    no_args_is_help=True,
    rich_markup_mode="markdown",
)


@app.command("pair")
@runs("pair_browser")
def pair(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """Make a one-time link that pairs a browser with this udl (open it on the browser's
    machine; the code is in the fragment, never sent to a server)."""
    info = run(ctx, lambda service: service.pair_browser(PairBrowserRequest()))
    if as_json:
        stdout().print(info.model_dump_json())
        return
    for link in info.links:
        stdout().print(link)
    if info.expires_at is not None:
        stderr().print(f"The link works once, until {info.expires_at:%H:%M:%S} UTC.")


@app.command("browsers")
@runs("list_browsers")
def browsers(ctx: typer.Context, as_json: JsonOption = False) -> None:
    """List the browsers paired with this udl: label, when last seen, when the session expires."""
    listed = run(ctx, lambda service: service.list_browsers(ListBrowsersRequest()))
    if as_json:
        stdout().print(listed.model_dump_json())
        return
    for one in listed.browsers:
        stdout().print(f"{one.id}  {one.label}  last seen {one.last_seen_at:%Y-%m-%d %H:%M}")


@app.command("forget")
@runs("forget_browser")
def forget(
    ctx: typer.Context,
    browser_id: Annotated[str, typer.Argument(metavar="ID", help="The browser's id.")],
    as_json: JsonOption = False,
) -> None:
    """End a browser's session at once: it must pair again to use the web UI."""
    request = parse(ForgetBrowserRequest, id=browser_id)
    done = run(ctx, lambda service: service.forget_browser(request))
    if as_json:
        stdout().print(done.model_dump_json())
        return
    stdout().print("Forgotten." if done.deleted else "No such browser.")


def _runtime_dir() -> Path:
    """The user's runtime folder, where the short-lived pairing file goes."""
    base = os.environ.get("XDG_RUNTIME_DIR")
    root = Path(base) if base else Path(tempfile.gettempdir())
    folder = root / f"udl-{os.getuid()}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        folder.chmod(0o700)
    return folder


def _write_pair_file(link: str) -> Path:
    """A 0600 HTML file under the runtime folder that redirects to `link`."""
    path = _runtime_dir() / f"udl-pair-{secrets.token_hex(8)}.html"
    body = (
        '<!doctype html><meta charset="utf-8">'
        f'<meta http-equiv="refresh" content="0;url={html.escape(link)}">'
        "<title>Pairing udl</title>"
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(body)
    except BaseException:
        with contextlib.suppress(OSError):
            path.unlink()
        raise
    return path


@app.command("open")
def open_browser(ctx: typer.Context) -> None:
    """Pair this machine's browser and open the web UI: no API key to type."""
    run(ctx, _open_browser)


async def _open_browser(service: UDLService) -> None:
    info = await service.pair_browser(PairBrowserRequest())
    link = info.links[0]
    if "#" not in link:
        base = f"http://127.0.0.1:{service.settings.api.port}"
        url = link if link.startswith("http") else f"{base}{link}"
        if not webbrowser.open(url):
            stdout().print(url)
        return
    path = _write_pair_file(link)
    code = link.split("#", 1)[1]
    try:
        opened = webbrowser.open(path.as_uri())
        if not opened:
            stdout().print(link)
            return
        while await service.sessions.pairing_live(code):
            await service.clock.sleep(timedelta(seconds=0.25))
    finally:
        with contextlib.suppress(OSError):
            path.unlink()
