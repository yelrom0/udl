"""
--------------
- service.py -
--------------

udl service install / uninstall: keep `udl serve` running as a systemd user service, so a
machine's links stay up.
"""

# System Imports
import os
import shutil
import subprocess
import sys
import unicodedata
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


def _udl_executable() -> Path:
    """The absolute path of the `udl` command running now (its stable name, not a symlink's
    target, which may move with an update)."""
    here = Path(sys.argv[0])
    if here.name == "udl":
        return here.absolute()
    found = shutil.which("udl")
    if found is None:
        fail(
            UDLError(
                "udl was not found on PATH",
                hint="Run `udl service install` with the udl command installed (for example "
                "from the same environment as `udl serve`).",
            )
        )
    return Path(found).absolute()


def _explicit_config(ctx: typer.Context) -> Path | None:
    """The --config file given to `udl`, resolved, if one was given."""
    config = ctx.find_root().params.get("config")
    return Path(config).expanduser().resolve() if config is not None else None


def _config_root() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def systemd_unit_path() -> Path:
    return _config_root() / "systemd" / "user" / "udl.service"


def _quote_argument(text: str) -> str:
    if any(c.isspace() or c in '"\\' for c in text):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return text


def _escape_specifiers(text: str, *, dollars: bool = False) -> str:
    """Escape what systemd expands in a unit's values: % always, $ in ExecStart."""
    escaped = text.replace("%", "%%")
    if dollars:
        escaped = escaped.replace("$", "$$")
    return escaped


def systemd_unit(executable: Path, config: Path | None) -> str:
    """The systemd user unit for `udl serve`."""
    exec_path = _quote_argument(_escape_specifiers(str(executable), dollars=True))
    lines = [
        MANAGED,
        "[Unit]",
        "Description=udl serve",
        "",
        "[Service]",
        "Type=simple",
        f"ExecStart={exec_path} serve",
        "Restart=on-failure",
        "RestartSec=5",
    ]
    if config is not None:
        value = _escape_specifiers(str(config)).replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'Environment="UDL_CONFIG={value}"')
    lines += ["", "[Install]", "WantedBy=default.target", ""]
    return "\n".join(lines)


def _failure_message(argv: list[str], result: subprocess.CompletedProcess[str]) -> str:
    detail = (result.stderr or result.stdout).strip()
    return f"{' '.join(argv)} failed" + (f": {detail}" if detail else "")


def _run(argv: list[str]) -> None:
    try:
        # (A fixed argv of udl's own commands, never a shell.)
        result = subprocess.run(argv, check=False, capture_output=True, text=True)  # noqa: S603
    except FileNotFoundError:
        fail(UDLError(f"{argv[0]} was not found", hint=f"Install {argv[0]} first."))
    if result.returncode != 0:
        fail(UDLError(_failure_message(argv, result)))


def _try_run(argv: list[str]) -> str | None:
    """Run a command, returning its failure message instead of exiting."""
    try:
        result = subprocess.run(argv, check=False, capture_output=True, text=True)  # noqa: S603
    except FileNotFoundError:
        return f"{argv[0]} was not found"
    if result.returncode != 0:
        return _failure_message(argv, result)
    return None


def _is_active() -> bool:
    """Whether the user service is active (a missing or failing systemctl is not active)."""
    systemctl = shutil.which("systemctl")
    if systemctl is None:
        return False
    try:
        result = subprocess.run(  # noqa: S603
            [systemctl, "--user", "is-active", "--quiet", "udl"],
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return False
    return result.returncode == 0


def _refuse_control_characters(path: Path, what: str) -> None:
    if any(unicodedata.category(character) == "Cc" for character in str(path)):
        fail(
            UDLError(
                f"The {what} path contains a control character: {path!r}",
                hint="Use a path without newlines or other control characters.",
            )
        )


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
    if shutil.which("systemctl") is None:
        fail(
            UDLError(
                "systemctl was not found",
                hint="Install systemd (the systemctl command) first.",
            )
        )
    _refuse_control_characters(executable, "udl")
    if config is not None:
        _refuse_control_characters(config, "config")
    unit = systemd_unit_path()
    _check_unmanaged(unit, MANAGED)
    # (A user's own `udl-serve.service` may run `udl serve` too: installing ours beside it
    # would leave two services on the same port.)
    other = unit.with_name("udl-serve.service")
    if other.exists():
        fail(
            UDLError(
                f"{other} already runs udl serve",
                hint="`udl-serve.service` already runs udl serve; disable and remove it first.",
            )
        )
    existed = unit.exists()
    old_text = unit.read_text(errors="replace") if existed else None
    new_text = systemd_unit(executable, config)
    changed = old_text is not None and old_text != new_text
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(new_text)
    _run(["systemctl", "--user", "daemon-reload"])
    was_active = _is_active() if changed else False
    if now:
        _run(["systemctl", "--user", "enable", "--now", "udl"])
    if changed and was_active:
        if now:
            _run(["systemctl", "--user", "restart", "udl"])
        else:
            typer.echo(
                "The unit changed while udl is running: run "
                "`systemctl --user restart udl` to apply it"
            )
    typer.echo(f"Installed {unit}")
    typer.echo("To keep udl running while you are logged out: loginctl enable-linger $USER")


def _uninstall_systemd() -> None:
    unit = systemd_unit_path()
    if not unit.exists():
        typer.echo(f"No udl service is installed at {unit}")
        return
    if shutil.which("systemctl") is None:
        fail(
            UDLError(
                "systemctl was not found",
                hint="Install systemd (the systemctl command) first.",
            )
        )
    _check_unmanaged(unit, MANAGED)
    errors: list[str] = []
    error = _try_run(["systemctl", "--user", "disable", "--now", "udl"])
    if error is not None:
        errors.append(error)
    unit.unlink()
    error = _try_run(["systemctl", "--user", "daemon-reload"])
    if error is not None:
        errors.append(error)
    typer.echo(f"Removed {unit}")
    if errors:
        fail(UDLError("; ".join(errors)))


@app.command("install")
def install(
    ctx: typer.Context,
    now: Annotated[
        bool,
        typer.Option("--now", help="Enable and start the service now."),
    ] = False,
) -> None:
    """Install a user service that runs `udl serve` in the background.

    On Linux it writes `~/.config/systemd/user/udl.service` and reloads systemd. udl never
    overwrites a unit it didn't write."""
    if sys.platform == "darwin":
        fail(
            UDLError(
                "udl service install on macOS comes later (task 35.1)",
                hint="macOS service management is planned for 35.1.",
            )
        )
    executable = _udl_executable()
    config = _explicit_config(ctx)
    _install_systemd(executable, config, now)


@app.command("uninstall")
def uninstall() -> None:
    """Stop the user service and remove its unit."""
    if sys.platform == "darwin":
        fail(
            UDLError(
                "udl service uninstall on macOS comes later (task 35.1)",
                hint="macOS service management is planned for 35.1.",
            )
        )
    _uninstall_systemd()
