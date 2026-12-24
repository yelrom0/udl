"""udl audit: turning the log on and off, and verifying its chain."""

# System Imports
from pathlib import Path

# Local Imports
from support.cli import CLI
from support.interfaces import Harness


def test_verify_passes_on_an_intact_log(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[audit]\nenabled = true\n")
    harness = Harness(tmp_path)
    result = CLI(harness)("--config", config, "audit", "verify", "--json")
    assert result.exit_code == 0, result.output
    assert '"ok":true' in result.stdout.replace(" ", "")


def test_verify_refuses_while_the_log_is_off(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    result = CLI(harness)("audit", "verify")
    assert result.exit_code != 0
    assert "The audit log is off" in result.output
    assert "udl audit on" in result.output
