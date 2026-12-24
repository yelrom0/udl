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


def test_show_names_who_asked_and_what_came_back(tmp_path: Path) -> None:
    from udl.core.models import GetConfigRequest

    config = tmp_path / "config.toml"
    config.write_text("[audit]\nenabled = true\nreads = true\n")
    harness = Harness(tmp_path)

    from udl.config import Settings

    loaded = Settings.load(config)

    async def record() -> None:
        service = harness.service(loaded)
        await service.start()
        try:
            await service.call("get_config", GetConfigRequest())
        finally:
            await service.close()

    import asyncio

    asyncio.run(record())
    result = CLI(harness)("--config", config, "audit", "show", "2", "--json")
    assert result.exit_code == 0, result.output
    assert '"action":"get_config"' in result.stdout.replace(" ", "")
    assert '"asked_content"' in result.stdout.replace(" ", "")
