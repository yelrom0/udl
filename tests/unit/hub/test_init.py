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
from udl.errors import ConfigError, PluginError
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
    assert workspace.node_db is True
    assert workspace.db is None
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


def test_config_lines_print_the_whole_hub_config(tmp_path: Path) -> None:
    hub = HubSettings.model_validate(
        {
            "enabled": True,
            "db": [
                {
                    "name": "hub",
                    "plugin": "sqlite",
                    "url": f"sqlite:///{tmp_path / 'hub.db'}",
                    "primary": True,
                },
                {
                    "name": "archive",
                    "plugin": "sqlite",
                    "url": f"sqlite:///{tmp_path / 'archive.db'}",
                    "priority": 2,
                    "read_only": True,
                },
            ],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
        }
    )

    text = config_lines(hub, ["default", "acme-corp"], local="default")
    lines = text.splitlines()

    assert "[hub]" in lines
    assert "enabled = true" in lines
    assert 'name = "hub"' in text
    assert 'name = "archive"' in text
    assert f'url = "sqlite:///{tmp_path / "archive.db"}"' in text
    assert "primary = true" in text
    assert "priority = 2" in text
    assert "read_only = true" in text
    assert f'workspace_db = "sqlite:///{tmp_path / "workspaces" / "{workspace}.db"}"' in lines
    assert lines.count("[hub.workspaces.default]") == 1
    assert lines.count("[hub.workspaces.acme-corp]") == 1
    assert "local = true" in lines
    assert "local = false" in lines
    comment = next(line for line in lines if line.startswith("# local = true"))
    assert "programs" in comment
    assert "false" in comment


def test_config_lines_use_the_configured_workspaces_when_none_are_given(
    tmp_path: Path,
) -> None:
    hub = HubSettings.model_validate(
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
            "workspaces": {"default": {"local": True}, "acme": {}},
        }
    )

    lines = config_lines(hub)

    assert "[hub.workspaces.default]" in lines
    assert "[hub.workspaces.acme]" in lines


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
    second = cli("--config", config, "hub", "init", "--workspace", "acme")
    both = cli("--config", config, "hub", "init")

    assert first.exit_code == 0, first.output
    assert "[hub]" in first.stdout
    assert "enabled = true" in first.stdout
    assert 'name = "hub"' in first.stdout
    assert f'url = "sqlite:///{tmp_path / "hub.db"}"' in first.stdout
    assert f'workspace_db = "sqlite:///{tmp_path / "workspaces" / "{workspace}.db"}"' in (
        first.stdout
    )
    assert "[hub.workspaces.default]" in first.stdout
    assert "local = true" in first.stdout
    assert config.read_text() == original
    assert again.exit_code == 0, again.output
    assert again.stdout == first.stdout
    assert second.exit_code == 0, second.output
    assert "[hub.workspaces.default]" in second.stdout
    assert "[hub.workspaces.acme]" in second.stdout
    assert both.exit_code == 0, both.output
    assert "[hub.workspaces.default]" in both.stdout
    assert "[hub.workspaces.acme]" in both.stdout


async def test_require_hub_ready_refuses_a_missing_hub_database(tmp_path: Path) -> None:
    config = sqlite_settings(tmp_path, hub_settings(tmp_path))

    with pytest.raises(ConfigError) as caught:
        await require_hub_ready(config, plugins())

    assert "udl hub init" in (caught.value.hint or "")


async def test_init_refuses_a_workspace_db_that_names_no_plugin(tmp_path: Path) -> None:
    hub = hub_settings(tmp_path).model_copy(
        update={"workspace_db": "http://example.com/{workspace}"}
    )
    config = sqlite_settings(tmp_path, hub)

    with pytest.raises(ConfigError) as caught:
        await init_hub(config, plugins(), clock=FakeClock())

    assert "no database plugin" in caught.value.message
    assert not (tmp_path / "hub.db").exists()


async def test_require_hub_ready_refuses_a_workspace_db_without_its_plugin(
    tmp_path: Path,
) -> None:
    hub = hub_settings(tmp_path).model_copy(update={"workspace_db": "postgresql://db/{workspace}"})
    config = sqlite_settings(tmp_path, hub)
    await init_hub(config, plugins(), clock=FakeClock())

    with pytest.raises(PluginError, match="postgres"):
        await require_hub_ready(config, plugins())


async def test_init_refuses_a_workspace_connection_named_like_a_hub_connection(
    tmp_path: Path,
) -> None:
    hub = HubSettings.model_validate(
        {
            "enabled": True,
            "db": [
                {
                    "name": "local",
                    "plugin": "sqlite",
                    "url": f"sqlite:///{tmp_path / 'hub.db'}",
                    "primary": True,
                }
            ],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
        }
    )
    config = sqlite_settings(tmp_path, hub)

    with pytest.raises(ConfigError) as caught:
        await init_hub(config, plugins(), clock=FakeClock())

    assert "local" in caught.value.message
    assert caught.value.hint
    assert not (tmp_path / "hub.db").exists()


async def test_require_hub_ready_refuses_a_workspace_repeating_a_hub_connection_name(
    tmp_path: Path,
) -> None:
    config = sqlite_settings(tmp_path, hub_settings(tmp_path))
    found = plugins()
    await init_hub(config, found, clock=FakeClock())
    async with hub_manager(config.hub, found, clock=FakeClock()) as hub:
        stored = (await hub.list_records(Workspace, RecordQuery(where={"name": "default"})))[0]
        await hub.upsert_record(
            stored.model_copy(
                update={
                    "node_db": False,
                    "db": [
                        DBConnectionConfig(
                            name="hub",
                            plugin="sqlite",
                            url=f"sqlite:///{tmp_path / 'other.db'}",
                            primary=True,
                        )
                    ],
                }
            )
        )

    with pytest.raises(ConfigError) as caught:
        await require_hub_ready(config, found)

    assert "hub" in caught.value.message
    assert caught.value.hint


def test_cli_init_fails_on_a_bad_workspace_db(tmp_path: Path) -> None:
    hub = hub_settings(tmp_path).model_copy(
        update={"workspace_db": "http://example.com/{workspace}"}
    )
    harness = Harness(tmp_path, hub=hub)
    harness.registry.register(DATABASES, SQLitePlugin)
    config = tmp_path / "config.toml"
    config.write_text(
        "[hub]\n"
        "enabled = true\n"
        "db = [\n"
        f'  {{ name = "hub", plugin = "sqlite", url = "sqlite:///{tmp_path / "hub.db"}", '
        "primary = true },\n"
        "]\n"
        'workspace_db = "http://example.com/{workspace}"\n'
    )

    result = CLI(harness)("--config", config, "hub", "init")

    assert result.exit_code != 0
    assert "no database plugin" in result.output


def test_cli_serve_leaves_the_hub_check_to_serve_api(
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

    assert result.exit_code == 0, result.output
    assert len(called) == 1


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
