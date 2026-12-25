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


def test_verify_works_while_the_log_is_off(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    result = CLI(harness)("audit", "verify", "--json")
    assert result.exit_code == 0, result.output
    assert '"ok":true' in result.stdout.replace(" ", "")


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


def test_record_shows_and_changes_the_choices(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    shown = CLI(harness)("audit", "record", "--json")
    assert shown.exit_code == 0, shown.output
    assert '"reads":false' in shown.stdout.replace(" ", "")
    changed = CLI(harness)("audit", "record", "--set", "least", "--json")
    assert changed.exit_code == 0, changed.output
    assert '"address":false' in changed.stdout.replace(" ", "")
    after = CLI(harness)("audit", "record", "--json")
    assert after.exit_code == 0, after.output
    assert '"ai_reads":false' in after.stdout.replace(" ", "")
    turned = CLI(harness)("audit", "record", "--on", "reads", "--json")
    assert turned.exit_code == 0, turned.output
    assert '"reads":true' in turned.stdout.replace(" ", "")
