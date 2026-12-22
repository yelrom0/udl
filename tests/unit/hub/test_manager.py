"""
-------------------
- test_manager.py -
-------------------

The hub's databases: its own (RecordScope.HUB kinds only) and each workspace's (from the
workspace_db template, never hub-level kinds)
"""

# System Imports
from datetime import timedelta
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.records import HubNote, Note
from udl.config import DBConnectionConfig, DBSettings
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import ConfigError, DatabaseError
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager, workspace_connections, workspace_manager
from udl.plugins.registry import PluginRegistry


@pytest.fixture
def registry() -> PluginRegistry:
    return PluginRegistry.discover(builtin_only=True)


def hub_settings(**fields: object) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            **fields,
        }
    )


def workspace_settings(tmp_path: Path, **fields: object) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
            **fields,
        }
    )


async def test_a_standalone_manager_stores_every_scope(registry: PluginRegistry) -> None:
    settings = DBSettings(
        connections=[
            DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
        ]
    )
    async with DBManager(settings, registry) as db:
        note = await db.upsert_record(Note.example())
        hub_note = await db.upsert_record(HubNote.example())

        assert await db.list_records(Note, RecordQuery()) == [note]
        assert await db.list_records(HubNote, RecordQuery()) == [hub_note]


async def test_the_hub_database_stores_hub_level_records(registry: PluginRegistry) -> None:
    async with hub_manager(hub_settings(), registry) as db:
        record = await db.upsert_record(HubNote(name="acme", note="a workspace"))

        assert await db.get_record(HubNote, record.id) == record
        assert await db.list_records(HubNote, RecordQuery()) == [record]
        assert await db.delete_record(HubNote, record.id) is True
        assert await db.get_record(HubNote, record.id) is None


async def test_the_hub_database_refuses_workspace_records(registry: PluginRegistry) -> None:
    async with hub_manager(hub_settings(), registry) as db:
        record = Note.example()
        with pytest.raises(DatabaseError, match="hub"):
            await db.upsert_record(record)
        with pytest.raises(DatabaseError, match="hub"):
            await db.upsert_records([record])
        with pytest.raises(DatabaseError, match="hub"):
            await db.get_record(Note, record.id)
        with pytest.raises(DatabaseError, match="hub"):
            await db.list_records(Note, RecordQuery())
        with pytest.raises(DatabaseError, match="hub"):
            await db.delete_record(Note, record.id)
        with pytest.raises(DatabaseError, match="hub"):
            await db.prune_records(Note, record.created_at)


async def test_the_hub_database_refuses_leases(registry: PluginRegistry) -> None:
    async with hub_manager(hub_settings(), registry) as db:
        with pytest.raises(DatabaseError, match="hub"):
            await db.claim_lease("automations", "udl-1", timedelta(minutes=1))
        with pytest.raises(DatabaseError, match="hub"):
            await db.release_lease("automations", "udl-1")


async def test_a_workspace_database_stores_its_records_and_refuses_hub_records(
    registry: PluginRegistry, tmp_path: Path
) -> None:
    async with workspace_manager(workspace_settings(tmp_path), "acme-corp", registry) as db:
        record = await db.upsert_record(Note.example())

        assert await db.get_record(Note, record.id) == record
        assert (tmp_path / "workspaces" / "acme-corp.db").is_file()
        with pytest.raises(DatabaseError, match="workspace"):
            await db.upsert_record(HubNote.example())
        with pytest.raises(DatabaseError, match="workspace"):
            await db.get_record(HubNote, HubNote.example().id)
        with pytest.raises(DatabaseError, match="workspace"):
            await db.list_records(HubNote, RecordQuery())
        with pytest.raises(DatabaseError, match="workspace"):
            await db.delete_record(HubNote, HubNote.example().id)
        with pytest.raises(DatabaseError, match="workspace"):
            await db.prune_records(HubNote, record.created_at)


def test_workspace_connections_come_from_the_template(tmp_path: Path) -> None:
    sqlite = workspace_connections(workspace_settings(tmp_path), "acme")
    postgres = workspace_connections(
        hub_settings(workspace_db="postgresql://udl@db/udl?udl_schema=ws_{workspace}"), "acme-corp"
    )
    mongo = workspace_connections(hub_settings(workspace_db="mongodb://db/udl_{workspace}"), "acme")

    assert sqlite == [
        DBConnectionConfig(
            name="workspace",
            plugin="sqlite",
            url=f"sqlite:///{tmp_path / 'workspaces' / 'acme.db'}",
            primary=True,
        )
    ]
    assert postgres == [
        DBConnectionConfig(
            name="workspace",
            plugin="postgres",
            url="postgresql://udl@db/udl?udl_schema=ws_acme_corp",
            primary=True,
        )
    ]
    assert mongo == [
        DBConnectionConfig(
            name="workspace", plugin="mongodb", url="mongodb://db/udl_acme", primary=True
        )
    ]


def test_a_workspace_database_url_without_a_known_plugin_is_a_config_error() -> None:
    with pytest.raises(ConfigError, match="workspace_db"):
        workspace_connections(hub_settings(workspace_db="mysql://db/{workspace}"), "acme")


def test_a_workspace_database_url_that_is_not_a_url_is_a_config_error() -> None:
    with pytest.raises(ConfigError, match="workspace_db"):
        workspace_connections(hub_settings(workspace_db="not a url {workspace}"), "acme")
