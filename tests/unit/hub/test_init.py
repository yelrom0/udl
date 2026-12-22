"""
----------------
- test_init.py -
----------------

`udl hub init` (31.5): creates the hub database and the workspace whose database is the node's
current [db] connections (no data moves), prints the config lines to add (it never writes the
config), and can run again without changing anything. `udl serve` with [hub] enabled and no
hub database stops with a hint naming `udl hub init`.
"""

# System Imports
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.cli import CLI
from support.clock import FakeClock
from support.engine import registry
from support.interfaces import Harness
from support.records import Note
from udl.config import DBConnectionConfig, DBSettings, Settings
from udl.db.records import RecordQuery
from udl.errors import ConfigError
from udl.hub.config import HubSettings
from udl.hub.init import config_lines, init_hub, require_hub_ready
from udl.hub.manager import hub_manager
from udl.hub.records import Workspace
from udl.hub.services import WorkspaceServices
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import DATABASES, PluginRegistry


def hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [
                {
                    "name": "hub",
                    "plugin": "sqlite",
                    "url": f"sqlite:///{tmp_path / 'hub.db'}",
                    "primary": True,
                }
            ],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
        }
    )


def sqlite_settings(tmp_path: Path, hub: HubSettings) -> Settings:
    return Settings(
        db=DBSettings(
            connections=[
                DBConnectionConfig(
                    name="local",
                    plugin="sqlite",
                    url=f"sqlite:///{tmp_path / 'udl.db'}",
                    primary=True,
                )
            ]
        ),
        hub=hub,
    )


def plugins() -> PluginRegistry:
    found = registry()
    found.register(DATABASES, SQLitePlugin)
    return found


async def test_init_creates_the_hub_database_and_default_workspace_with_current_db(
    tmp_path: Path,
) -> None:
    config = sqlite_settings(tmp_path, hub_settings(tmp_path))
    found = plugins()
    # (Seed the existing database with a record; init must not move or lose it.)
    from udl.db.manager import DBManager

    async with DBManager(config.db, found, clock=FakeClock()) as db:
        await db.upsert_record(Note(topic="t", slug="kept"))

    workspace, created = await init_hub(config, found, clock=FakeClock())

    assert created is True
    assert workspace.name == "default"
    assert workspace.db == config.db.connections
    assert (tmp_path / "hub.db").exists()
    async with hub_manager(config.hub, found, clock=FakeClock()) as hub:
        stored = await hub.list_records(Workspace, RecordQuery())
        assert [one.name for one in stored] == ["default"]
    services = WorkspaceServices(config, found, clock=FakeClock())
    try:
        service = await services.get("default")
        records = await service.db.list_records(Note, RecordQuery())
        assert [record.slug for record in records] == ["kept"]
    finally:
        await services.close_all()
        await services.hub.close()


async def test_running_init_twice_changes_nothing(tmp_path: Path) -> None:
    config = sqlite_settings(tmp_path, hub_settings(tmp_path))
    found = plugins()
    first, made = await init_hub(config, found, clock=FakeClock())
    again, made_again = await init_hub(config, found, clock=FakeClock())

    assert made is True
    assert made_again is False
    assert again.id == first.id
    assert again.updated_at == first.updated_at
    async with hub_manager(config.hub, found, clock=FakeClock()) as hub:
        assert len(await hub.list_records(Workspace, RecordQuery())) == 1


def test_config_lines_name_the_workspace_and_allow_local_work() -> None:
    lines = config_lines("default")

    assert "[hub]" in lines
    assert "enabled = true" in lines
    assert "[hub.workspaces.default]" in lines
    assert "local = true" in lines
    assert config_lines("acme-corp").count("[hub.workspaces.acme-corp]") == 1


def test_cli_init_prints_the_lines_and_never_writes_the_config(tmp_path: Path) -> None:
    hub = hub_settings(tmp_path)
    harness = Harness(tmp_path, hub=hub)
    harness.registry.register(DATABASES, SQLitePlugin)
    config = tmp_path / "config.toml"
    original = (
        "[hub]\n"
        "db = [\n"
        f'  {{ name = "hub", plugin = "sqlite", url = "sqlite:///{tmp_path / "hub.db"}", '
        "primary = true },\n"
        "]\n"
        f'workspace_db = "sqlite:///{tmp_path / "workspaces" / "{workspace}.db"}"\n'
    )
    config.write_text(original)
    cli = CLI(harness)

    first = cli("--config", config, "hub", "init")
    again = cli("--config", config, "hub", "init")

    assert first.exit_code == 0, first.output
    assert "[hub]" in first.stdout
    assert "enabled = true" in first.stdout
    assert "[hub.workspaces.default]" in first.stdout
    assert "local = true" in first.stdout
    assert config.read_text() == original
    assert again.exit_code == 0, again.output
    assert again.stdout == first.stdout


async def test_require_hub_ready_refuses_a_missing_hub_database(tmp_path: Path) -> None:
    config = sqlite_settings(tmp_path, hub_settings(tmp_path))

    with pytest.raises(ConfigError) as caught:
        await require_hub_ready(config, plugins())

    assert "udl hub init" in (caught.value.hint or "")


def test_serve_stops_with_a_hint_when_the_hub_database_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path)
    config = tmp_path / "config.toml"
    config.write_text("[hub]\nenabled = true\n")
    called: list[object] = []

    def fake_serve(*args: object, **kwargs: object) -> None:
        called.append((args, kwargs))

    monkeypatch.setattr("udl.interfaces.api.serve.serve", fake_serve)
    result = CLI(harness)("--config", config, "serve")

    assert result.exit_code != 0
    assert "udl hub init" in result.output
    assert called == []


def test_serve_api_refuses_a_missing_hub_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.interfaces.api.serve import serve

    config = sqlite_settings(tmp_path, hub_settings(tmp_path))
    called: list[object] = []

    def fake_granian(*args: object, **kwargs: object) -> None:
        called.append((args, kwargs))

    monkeypatch.setattr("udl.interfaces.api.serve.Granian", fake_granian)

    with pytest.raises(ConfigError) as caught:
        serve(config)

    assert "udl hub init" in (caught.value.hint or "")
    assert called == []
