"""
--------------
- service.py -
--------------

udl service install / uninstall: keep `udl serve` running as a systemd user service (a launchd
agent on macOS), so a machine's links stay up.
"""

# System Imports
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Annotated

# Package Imports
import typer

# Local Imports
from udl.errors import UDLError
from udl.interfaces.cli.common import fail

app = typer.Typer(
    help="udl's background service: keep `udl serve` running while you are logged out.",
    no_args_is_help=True,
    rich_markup_mode="markdown",
)

MANAGED = "# Managed by udl service install; do not edit."
"""The marker of a systemd unit udl wrote (never overwrite one without it)."""
MANAGED_PLIST = "<!-- Managed by udl service install -->"
PLIST_LABEL = "dev.udl.serve"


def _udl_executable() -> Path:
    """The absolute path of the `udl` command running now."""
    here = Path(sys.argv[0])
    if here.name == "udl":
        return here.resolve()
    found = shutil.which("udl")
    return Path(found).resolve() if found else here.resolve()


def _explicit_config(ctx: typer.Context) -> Path | None:
    """The --config file given to `udl`, resolved, if one was given."""
    config = ctx.find_root().params.get("config")
    return Path(config).expanduser().resolve() if config is not None else None


def _config_root() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def systemd_unit_path() -> Path:
    return _config_root() / "systemd" / "user" / "udl.service"


def launchd_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{PLIST_LABEL}.plist"


def _quote_argument(text: str) -> str:
    if any(c.isspace() or c in '"\\' for c in text):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return text


def systemd_unit(executable: Path, config: Path | None) -> str:
    """The systemd user unit for `udl serve`."""
    lines = [
        MANAGED,
        "[Unit]",
        "Description=udl serve",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        f"ExecStart={_quote_argument(str(executable))} serve",
        "Restart=on-failure",
        "RestartSec=5",
    ]
    if config is not None:
        escaped = str(config).replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'Environment="UDL_CONFIG={escaped}"')
    lines += ["", "[Install]", "WantedBy=default.target", ""]
    return "\n".join(lines)


def launchd_plist(executable: Path, config: Path | None) -> bytes:
    """The launchd agent for `udl serve` on macOS."""
    payload: dict[str, object] = {
        "Label": PLIST_LABEL,
        "ProgramArguments": [str(executable), "serve"],
        "RunAtLoad": True,
        "KeepAlive": True,
    }
    if config is not None:
        payload["EnvironmentVariables"] = {"UDL_CONFIG": str(config)}
    data = plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=False)
    declaration = b'<?xml version="1.0" encoding="UTF-8"?>\n'
    if data.startswith(declaration):
        return declaration + MANAGED_PLIST.encode() + b"\n" + data[len(declaration) :]
    return data


def _run(argv: list[str]) -> None:
    try:
        # (A fixed argv of udl's own commands, never a shell.)
        result = subprocess.run(argv, check=False, capture_output=True, text=True)  # noqa: S603
    except FileNotFoundError:
        fail(UDLError(f"{argv[0]} was not found", hint=f"Install {argv[0]} first."))
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        message = f"{' '.join(argv)} failed" + (f": {detail}" if detail else "")
        fail(UDLError(message))


def _refuse_unmanaged(path: Path) -> None:
    fail(
        UDLError(
            f"{path} already exists and was not written by udl",
            hint="Remove or move that unit first: udl never overwrites a unit it didn't write.",
        )
    )


def _check_unmanaged(path: Path, marker: str) -> None:
    if path.exists() and marker not in path.read_text(errors="replace"):
        _refuse_unmanaged(path)


def _install_systemd(executable: Path, config: Path | None, now: bool) -> None:
    unit = systemd_unit_path()
    _check_unmanaged(unit, MANAGED)
    _check_unmanaged(unit.with_name("udl-serve.service"), MANAGED)
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(systemd_unit(executable, config))
    _run(["systemctl", "--user", "daemon-reload"])
    if now:
        _run(["systemctl", "--user", "enable", "--now", "udl"])
    typer.echo(f"Installed {unit}")
    typer.echo("To keep udl running while you are logged out: loginctl enable-linger $USER")


def _uninstall_systemd() -> None:
    unit = systemd_unit_path()
    if not unit.exists():
        typer.echo(f"No udl service is installed at {unit}")
        return
    _check_unmanaged(unit, MANAGED)
    _run(["systemctl", "--user", "disable", "--now", "udl"])
    unit.unlink()
    _run(["systemctl", "--user", "daemon-reload"])
    typer.echo(f"Removed {unit}")


def _install_launchd(executable: Path, config: Path | None) -> None:
    plist = launchd_plist_path()
    _check_unmanaged(plist, MANAGED_PLIST)
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_bytes(launchd_plist(executable, config))
    _run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)])
    typer.echo(f"Installed {plist}")


def _uninstall_launchd() -> None:
    plist = launchd_plist_path()
    if not plist.exists():
        typer.echo(f"No udl service is installed at {plist}")
        return
    _check_unmanaged(plist, MANAGED_PLIST)
    _run(["launchctl", "bootout", f"gui/{os.getuid()}/{PLIST_LABEL}"])
    plist.unlink()
    typer.echo(f"Removed {plist}")


@app.command("install")
def install(
    ctx: typer.Context,
    now: Annotated[
        bool,
        typer.Option("--now", help="Enable and start the service now."),
    ] = False,
) -> None:
    """Install a user service that runs `udl serve` in the background.

    On Linux it writes `~/.config/systemd/user/udl.service` and reloads systemd; on macOS it
    writes `~/Library/LaunchAgents/dev.udl.serve.plist` and loads it. udl never overwrites a
    unit it didn't write."""
    executable = _udl_executable()
    config = _explicit_config(ctx)
    if sys.platform == "darwin":
        _install_launchd(executable, config)
    else:
        _install_systemd(executable, config, now)


@app.command("uninstall")
def uninstall() -> None:
    """Stop the user service and remove its unit or agent."""
    if sys.platform == "darwin":
        _uninstall_launchd()
    else:
        _uninstall_systemd()
