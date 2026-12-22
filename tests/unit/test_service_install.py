"""
-----------------------
- test_service_install.py -
-----------------------

The launchd plist `udl service install` writes on macOS (35.1): a pure function, tested on every
platform.
"""

# System Imports
import plistlib
from pathlib import Path

# Local Imports
from udl.interfaces.cli.commands.service import launchd_plist

UDL = Path("/opt/udl/bin/udl")


def test_the_plist_runs_udl_serve_and_keeps_it_running() -> None:
    plist = plistlib.loads(launchd_plist(UDL, None))

    assert plist["Label"] == "dev.udl.serve"
    assert plist["ProgramArguments"] == [str(UDL), "serve"]
    assert plist["RunAtLoad"] is True
    assert plist["KeepAlive"] is True
    assert "EnvironmentVariables" not in plist


def test_the_plist_sets_udl_config_when_a_config_file_was_given() -> None:
    config = Path("/home/me/my config.toml")
    plist = plistlib.loads(launchd_plist(UDL, config))

    assert plist["EnvironmentVariables"] == {"UDL_CONFIG": str(config)}
